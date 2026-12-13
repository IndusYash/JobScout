"""Integration tests for DAG execution, checkpointing, crash recovery, and approval gates."""

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import update

from framework.recovery.manager import RecoveryManager
from framework.runtime.engine import AgentRuntime, RuntimeContext
from framework.state.models import TaskORM
from framework.state.store import StateStore
from framework.tasks.models import SessionSpec, TaskOutcome, TaskRecord, TaskSpec
from framework.tasks.state_machine import SessionStatus, TaskStatus


@pytest.fixture
async def store(tmp_path: Path) -> StateStore:
    db_file = tmp_path / "test_harness.db"
    state_store = StateStore(f"sqlite+aiosqlite:///{db_file.as_posix()}")
    await state_store.init_db()
    yield state_store
    await state_store.close()


async def test_dag_execution_and_dynamic_task_spawning(store: StateStore) -> None:
    runtime = AgentRuntime(store)
    execution_order: list[str] = []

    async def plan_handler(task: TaskRecord, _ctx: RuntimeContext) -> TaskOutcome:
        execution_order.append(task.title)
        dynamic_child = TaskSpec(
            title="dynamic_step",
            task_type="leaf",
            parent_task_id=task.id,
            priority=10,
        )
        return TaskOutcome(result_data={"planned": True}, spawn_tasks=[dynamic_child])

    async def leaf_handler(task: TaskRecord, _ctx: RuntimeContext) -> TaskOutcome:
        execution_order.append(task.title)
        return TaskOutcome(result_data={"done": task.title})

    runtime.register_handler("plan", plan_handler)
    runtime.register_handler("leaf", leaf_handler)

    plan_task = TaskSpec(title="plan_step", task_type="plan", priority=5)
    final_task = TaskSpec(
        title="final_step", task_type="leaf", depends_on=[plan_task.id], priority=1
    )

    session = await runtime.create_session(
        SessionSpec(app_name="test-app", objective="Test DAG and dynamic spawning"),
        initial_tasks=[final_task, plan_task],
    )
    completed = await runtime.run_session(session.id)

    assert completed.status == SessionStatus.COMPLETED
    assert execution_order[0] == "plan_step"
    assert set(execution_order[1:]) == {"dynamic_step", "final_step"}
    # dynamic_step has higher priority (10) than final_step (1)
    assert execution_order == ["plan_step", "dynamic_step", "final_step"]

    traces = await store.list_traces(session.id)
    assert len(traces) >= 6


async def test_crash_recovery_resumes_from_checkpoint_without_rerunning_completed(
    store: StateStore,
) -> None:
    calls: dict[str, int] = {"step1": 0, "step2": 0}

    async def step1_handler(_task: TaskRecord, _ctx: RuntimeContext) -> TaskOutcome:
        calls["step1"] += 1
        return TaskOutcome(result_data={"step1": "ok"})

    async def step2_handler(task: TaskRecord, ctx: RuntimeContext) -> TaskOutcome:
        calls["step2"] += 1
        # Resume from checkpoint if present
        processed = list(task.checkpoint_data.get("processed", []))
        if "item_a" not in processed:
            processed.append("item_a")
            await ctx.checkpoint({"processed": processed})
        if "item_b" not in processed:
            processed.append("item_b")
            await ctx.checkpoint({"processed": processed})
        return TaskOutcome(result_data={"processed": processed})

    runtime = AgentRuntime(store)
    runtime.register_handler("step1", step1_handler)
    runtime.register_handler("step2", step2_handler)

    t1 = TaskSpec(title="step1", task_type="step1", idempotent=True)
    t2 = TaskSpec(title="step2", task_type="step2", depends_on=[t1.id], idempotent=True)

    session = await runtime.create_session(
        SessionSpec(app_name="test-app", objective="Crash recovery test"),
        initial_tasks=[t1, t2],
    )

    # Simulate step1 completed, and step2 crashed mid-flight with an expired lease & checkpoint
    await store.transition_session(session.id, SessionStatus.RUNNING)
    claimed_t1 = await store.claim_ready_task(session.id, "dead-worker", lease_seconds=60)
    assert claimed_t1 is not None
    await store.transition_task(claimed_t1.id, TaskStatus.COMPLETED, result_data={"step1": "ok"})

    claimed_t2 = await store.claim_ready_task(session.id, "dead-worker", lease_seconds=60)
    assert claimed_t2 is not None
    await store.save_checkpoint(claimed_t2.id, {"processed": ["item_a"]})

    # Force lease expiration in DB to simulate worker crash
    expired_time = datetime.now(timezone.utc) - timedelta(minutes=5)
    async with store.session_factory() as db:
        await db.execute(
            update(TaskORM).where(TaskORM.id == claimed_t2.id).values(lease_expires_at=expired_time)
        )
        await db.commit()

    # Restart runtime and resume session
    recovered_session = await runtime.run_session(session.id)
    assert recovered_session.status == SessionStatus.COMPLETED
    assert calls["step1"] == 0  # step1 was NOT re-executed
    assert calls["step2"] == 1  # step2 resumed from checkpoint

    final_t2 = await store.get_task(t2.id)
    assert final_t2 is not None
    assert final_t2.retry_count == 1
    assert final_t2.result_data == {"processed": ["item_a", "item_b"]}


async def test_non_idempotent_interrupted_task_pauses_instead_of_rerunning(
    store: StateStore,
) -> None:
    runtime = AgentRuntime(store)
    t1 = TaskSpec(title="submit_form", task_type="submit", idempotent=False)
    session = await runtime.create_session(
        SessionSpec(app_name="test-app", objective="Non-idempotent recovery"),
        initial_tasks=[t1],
    )
    await store.transition_session(session.id, SessionStatus.RUNNING)
    claimed = await store.claim_ready_task(session.id, "dead-worker", lease_seconds=60)
    assert claimed is not None

    expired_time = datetime.now(timezone.utc) - timedelta(minutes=5)
    async with store.session_factory() as db:
        await db.execute(
            update(TaskORM).where(TaskORM.id == claimed.id).values(lease_expires_at=expired_time)
        )
        await db.commit()

    runtime = AgentRuntime(store)
    runtime.register_handler("submit", lambda _t, _c: TaskOutcome())  # should not be called
    paused_session = await runtime.run_session(session.id)

    assert paused_session.status == SessionStatus.PAUSED
    paused_task = await store.get_task(t1.id)
    assert paused_task is not None
    assert paused_task.status == TaskStatus.PAUSED


async def test_approval_gate_and_resume(store: StateStore) -> None:
    runtime = AgentRuntime(store)
    approved_once = {"flag": False}

    async def gated_handler(_task: TaskRecord, _ctx: RuntimeContext) -> TaskOutcome:
        if not approved_once["flag"]:
            approved_once["flag"] = True
            return TaskOutcome(status=TaskStatus.WAITING_FOR_APPROVAL)
        return TaskOutcome(result_data={"submitted": True})

    runtime.register_handler("gated", gated_handler)
    t1 = TaskSpec(title="gated_action", task_type="gated")
    session = await runtime.create_session(
        SessionSpec(app_name="test-app", objective="Approval gate test"),
        initial_tasks=[t1],
    )

    suspended = await runtime.run_session(session.id)
    assert suspended.status == SessionStatus.WAITING_FOR_APPROVAL

    await RecoveryManager(store).approve_task(t1.id)
    resumed = await runtime.run_session(session.id)
    assert resumed.status == SessionStatus.COMPLETED


async def test_upstream_failure_cancels_downstream_tasks(store: StateStore) -> None:
    runtime = AgentRuntime(store)

    async def failing_handler(_task: TaskRecord, _ctx: RuntimeContext) -> TaskOutcome:
        raise RuntimeError("boom")

    async def downstream_handler(_task: TaskRecord, _ctx: RuntimeContext) -> TaskOutcome:
        return TaskOutcome(result_data={"should_not_run": True})

    runtime.register_handler("fail", failing_handler)
    runtime.register_handler("ok", downstream_handler)

    t1 = TaskSpec(title="upstream", task_type="fail", max_retries=0)
    t2 = TaskSpec(title="downstream", task_type="ok", depends_on=[t1.id])

    session = await runtime.create_session(
        SessionSpec(app_name="test-app", objective="Upstream failure cascade"),
        initial_tasks=[t1, t2],
    )
    failed_session = await runtime.run_session(session.id)
    assert failed_session.status == SessionStatus.FAILED

    t1_rec = await store.get_task(t1.id)
    t2_rec = await store.get_task(t2.id)
    assert t1_rec is not None and t1_rec.status == TaskStatus.FAILED
    assert t2_rec is not None and t2_rec.status == TaskStatus.CANCELLED
