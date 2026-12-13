"""Integration tests for M2 governance approvals, tool tracing, and budget pauses."""

from pathlib import Path

import pytest
from pydantic import BaseModel

from framework.budgets.manager import BudgetConfig, BudgetManager
from framework.observability.redactor import REDACTED
from framework.observability.tracer import TraceLogger
from framework.runtime.engine import AgentRuntime, RuntimeContext
from framework.state.store import StateStore
from framework.tasks.models import SessionSpec, TaskOutcome, TaskRecord, TaskSpec
from framework.tasks.state_machine import SessionStatus, TaskStatus
from framework.tools.contracts import ToolSpec
from framework.tools.executor import ToolExecutionEngine
from framework.tools.registry import ToolRegistry


class SubmitInput(BaseModel):
    target_url: str
    api_key: str


class SubmitOutput(BaseModel):
    submitted: bool


@pytest.fixture
async def store(tmp_path: Path) -> StateStore:
    db_file = tmp_path / "test_m2.db"
    state_store = StateStore(f"sqlite+aiosqlite:///{db_file.as_posix()}")
    await state_store.init_db()
    yield state_store
    await state_store.close()


async def test_tool_approval_gate_and_secret_redacted_trace(store: StateStore) -> None:
    registry = ToolRegistry()

    async def submit_app(args: SubmitInput) -> SubmitOutput:
        return SubmitOutput(submitted=bool(args.target_url))

    registry.register(
        ToolSpec(
            tool_id="app.submit",
            name="Submit Application",
            description="Submit an application externally",
            input_schema=SubmitInput,
            output_schema=SubmitOutput,
            requires_approval=True,
            idempotent=False,
        ),
        submit_app,
    )

    tracer = TraceLogger(store)
    tool_engine = ToolExecutionEngine(registry, tracer=tracer)
    budget_manager = BudgetManager()
    runtime = AgentRuntime(
        store,
        tool_engine=tool_engine,
        budget_manager=budget_manager,
        tracer=tracer,
    )

    async def apply_handler(task: TaskRecord, ctx: RuntimeContext) -> TaskOutcome:
        res = await ctx.invoke_tool("app.submit", task.input_data)
        return TaskOutcome(result_data=res.output.model_dump())

    runtime.register_handler("apply", apply_handler)

    task = TaskSpec(
        title="submit_to_acme",
        task_type="apply",
        idempotent=False,
        input_data={"target_url": "https://example.com/apply", "api_key": "secret-123"},
    )
    session = await runtime.create_session(
        SessionSpec(app_name="jobscout", objective="Submit application"),
        initial_tasks=[task],
    )

    # First run pauses for human approval
    suspended = await runtime.run_session(session.id)
    assert suspended.status == SessionStatus.WAITING_FOR_APPROVAL

    pending = await store.list_approval_requests(session_id=session.id, status="PENDING")
    assert len(pending) == 1
    assert pending[0]["tool_id"] == "app.submit"

    # Human approves
    await store.decide_approval_request(pending[0]["id"], approved=True, decided_by="yash")

    # Resuming completes the task
    completed = await runtime.run_session(session.id)
    assert completed.status == SessionStatus.COMPLETED

    traces = await store.list_traces(session.id)
    tool_traces = [t for t in traces if t["event_type"] == "tool_invoked"]
    assert len(tool_traces) == 1
    assert tool_traces[0]["payload"]["input"]["api_key"] == REDACTED


async def test_tool_budget_exhaustion_pauses_session(store: StateStore) -> None:
    registry = ToolRegistry()

    async def ping_handler(_args: SubmitInput) -> SubmitOutput:
        return SubmitOutput(submitted=True)

    registry.register(
        ToolSpec(
            tool_id="net.ping",
            name="Ping",
            description="Ping URL",
            input_schema=SubmitInput,
            output_schema=SubmitOutput,
        ),
        ping_handler,
    )

    budget_manager = BudgetManager()
    tool_engine = ToolExecutionEngine(registry)
    runtime = AgentRuntime(store, tool_engine=tool_engine, budget_manager=budget_manager)

    async def double_call(task: TaskRecord, ctx: RuntimeContext) -> TaskOutcome:
        await ctx.invoke_tool("net.ping", task.input_data)
        await ctx.invoke_tool("net.ping", task.input_data)
        return TaskOutcome(result_data={"ok": True})

    runtime.register_handler("double", double_call)
    t1 = TaskSpec(
        title="double_ping",
        task_type="double",
        input_data={"target_url": "https://example.com", "api_key": "none"},
    )
    session = await runtime.create_session(
        SessionSpec(app_name="test", objective="Budget cap test"),
        initial_tasks=[t1],
    )
    budget_manager.configure(f"session:{session.id}", BudgetConfig(max_tool_calls=1))

    paused = await runtime.run_session(session.id)
    assert paused.status == SessionStatus.PAUSED
    t1_rec = await store.get_task(t1.id)
    assert t1_rec is not None and t1_rec.status == TaskStatus.PAUSED
