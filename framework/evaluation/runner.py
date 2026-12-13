"""Standalone benchmark suite for evaluating the Agentic Harness independently of any app."""

import time
from datetime import datetime, timedelta, timezone

from pydantic import BaseModel, Field
from sqlalchemy import update

from framework.budgets.manager import BudgetManager
from framework.models.contracts import ModelMessage, ModelRequest, ProviderError
from framework.models.gateway import ModelGateway
from framework.models.providers import MockProvider
from framework.observability.tracer import TraceLogger
from framework.policies.engine import ExecutionPolicyEngine, TaskPolicyRequest
from framework.runtime.engine import AgentRuntime, RuntimeContext
from framework.state.models import TaskORM
from framework.state.store import StateStore
from framework.tasks.models import SessionSpec, TaskOutcome, TaskRecord, TaskSpec
from framework.tasks.state_machine import SessionStatus
from framework.tools.contracts import ExecutionMode, ToolSpec, ToolValidationError
from framework.tools.executor import ToolExecutionEngine
from framework.tools.registry import ToolRegistry


class BenchmarkScenarioResult(BaseModel):
    """Result of a single standalone harness benchmark scenario."""

    name: str
    passed: bool
    duration_ms: float
    llm_calls: int = 0
    tokens_used: int = 0
    deterministic_calls: int = 0
    total_tool_calls: int = 0
    invalid_tool_args: int = 0
    provider_fallback_used: bool = False
    checkpoint_restored: bool = False
    details: str = ""


class BenchmarkReport(BaseModel):
    """Aggregated evaluation metrics across all harness benchmark scenarios."""

    scenarios: list[BenchmarkScenarioResult] = Field(default_factory=list)
    task_completion_rate: float = 0.0
    recovery_success_rate: float = 0.0
    checkpoint_restoration_success: float = 0.0
    provider_fallback_success: float = 0.0
    average_execution_duration_ms: float = 0.0
    llm_calls_per_task: float = 0.0
    token_consumption: int = 0
    deterministic_execution_pct: float = 0.0
    invalid_tool_arguments: int = 0


class _EchoIn(BaseModel):
    text: str


class _EchoOut(BaseModel):
    upper: str


class HarnessBenchmarkRunner:
    """Runs core harness benchmarks using in-memory/temp SQLite + MockProvider."""

    def __init__(self, database_url: str = "sqlite+aiosqlite:///:memory:") -> None:
        self.database_url = database_url

    async def run_all(self) -> BenchmarkReport:
        """Execute all standalone harness benchmark scenarios and compute aggregate metrics."""
        results = [
            await self._scenario_deterministic_dag(),
            await self._scenario_provider_fallback(),
            await self._scenario_checkpoint_recovery(),
            await self._scenario_approval_gate(),
        ]
        total = len(results)
        passed = sum(1 for r in results if r.passed)
        total_tool_calls = sum(r.total_tool_calls for r in results)
        total_det_calls = sum(r.deterministic_calls for r in results)
        total_llm_calls = sum(r.llm_calls for r in results)
        total_tokens = sum(r.tokens_used for r in results)
        recovery_scenarios = [r for r in results if "recovery" in r.name]
        fallback_scenarios = [r for r in results if "fallback" in r.name]

        return BenchmarkReport(
            scenarios=results,
            task_completion_rate=passed / total if total else 0.0,
            recovery_success_rate=(
                sum(1 for r in recovery_scenarios if r.passed) / len(recovery_scenarios)
                if recovery_scenarios
                else 0.0
            ),
            checkpoint_restoration_success=(
                sum(1 for r in recovery_scenarios if r.checkpoint_restored)
                / len(recovery_scenarios)
                if recovery_scenarios
                else 0.0
            ),
            provider_fallback_success=(
                sum(1 for r in fallback_scenarios if r.provider_fallback_used and r.passed)
                / len(fallback_scenarios)
                if fallback_scenarios
                else 0.0
            ),
            average_execution_duration_ms=sum(r.duration_ms for r in results) / total
            if total
            else 0.0,
            llm_calls_per_task=total_llm_calls / max(1, total),
            token_consumption=total_tokens,
            deterministic_execution_pct=(
                (total_det_calls / total_tool_calls) * 100.0 if total_tool_calls else 100.0
            ),
            invalid_tool_arguments=sum(r.invalid_tool_args for r in results),
        )

    async def _scenario_deterministic_dag(self) -> BenchmarkScenarioResult:
        started = time.perf_counter()
        store = StateStore(self.database_url)
        await store.init_db()
        try:
            registry = ToolRegistry()

            async def upper_tool(args: _EchoIn) -> _EchoOut:
                return _EchoOut(upper=args.text.upper())

            registry.register(
                ToolSpec(
                    tool_id="str.upper",
                    name="Upper",
                    description="Uppercase text",
                    input_schema=_EchoIn,
                    output_schema=_EchoOut,
                    execution_mode=ExecutionMode.DETERMINISTIC,
                ),
                upper_tool,
            )
            bm = BudgetManager()
            policy = ExecutionPolicyEngine(budget_manager=bm)
            tracer = TraceLogger(store)
            runtime = AgentRuntime(
                store,
                tool_engine=ToolExecutionEngine(registry, tracer=tracer),
                budget_manager=bm,
                policy_engine=policy,
                tracer=tracer,
            )
            invalid_args = 0

            async def step(task: TaskRecord, ctx: RuntimeContext) -> TaskOutcome:
                nonlocal invalid_args
                decision = await policy.evaluate(
                    TaskPolicyRequest(
                        task_type="str_transform",
                        session_id=ctx.session.id,
                        task_id=task.id,
                        deterministic_available=True,
                    )
                )
                assert decision.selected_mode == ExecutionMode.DETERMINISTIC
                try:
                    await ctx.invoke_tool("str.upper", {"wrong": 1})
                except ToolValidationError:
                    invalid_args += 1
                res = await ctx.invoke_tool("str.upper", {"text": "harness"})
                return TaskOutcome(result_data=res.output.model_dump())

            runtime.register_handler("step", step)
            session = await runtime.create_session(
                SessionSpec(app_name="benchmark", objective="Deterministic DAG"),
                initial_tasks=[TaskSpec(title="t1", task_type="step")],
            )
            final = await runtime.run_session(session.id)
            usage = bm.get_usage(f"session:{session.id}")
            return BenchmarkScenarioResult(
                name="deterministic_dag",
                passed=final.status == SessionStatus.COMPLETED,
                duration_ms=(time.perf_counter() - started) * 1000.0,
                deterministic_calls=usage.deterministic_calls,
                total_tool_calls=usage.tool_calls,
                invalid_tool_args=invalid_args,
            )
        finally:
            await store.close()

    async def _scenario_provider_fallback(self) -> BenchmarkScenarioResult:
        started = time.perf_counter()
        bm = BudgetManager()
        gw = ModelGateway(budget_manager=bm, max_retries_per_provider=0, failure_threshold=1)
        gw.register_provider(
            MockProvider(
                name="primary_groq",
                scripted_responses=[
                    ProviderError("primary_groq", "429", status_code=429, is_rate_limit=True)
                ],
            )
        )
        gw.register_provider(
            MockProvider(name="backup_openrouter", scripted_responses=['{"answer": "ok"}'])
        )

        resp = await gw.generate(
            ModelRequest(messages=[ModelMessage(role="user", content="ping")]),
            session_id="bench-fallback",
        )
        usage = bm.get_usage("session:bench-fallback")
        return BenchmarkScenarioResult(
            name="provider_fallback",
            passed=resp.provider == "backup_openrouter",
            duration_ms=(time.perf_counter() - started) * 1000.0,
            llm_calls=usage.llm_calls,
            tokens_used=usage.tokens,
            provider_fallback_used=resp.provider == "backup_openrouter",
        )

    async def _scenario_checkpoint_recovery(self) -> BenchmarkScenarioResult:
        started = time.perf_counter()
        store = StateStore(self.database_url)
        await store.init_db()
        try:
            runtime = AgentRuntime(store)

            async def resumable(task: TaskRecord, ctx: RuntimeContext) -> TaskOutcome:
                step = task.checkpoint_data.get("step", 0)
                if step < 2:
                    await ctx.checkpoint({"step": 2})
                return TaskOutcome(result_data={"resumed_from": step})

            runtime.register_handler("resumable", resumable)
            t1 = TaskSpec(title="resumable_task", task_type="resumable", idempotent=True)
            session = await runtime.create_session(
                SessionSpec(app_name="benchmark", objective="Checkpoint recovery"),
                initial_tasks=[t1],
            )
            await store.transition_session(session.id, SessionStatus.RUNNING)
            claimed = await store.claim_ready_task(session.id, "dead-worker", lease_seconds=60)
            assert claimed is not None
            await store.save_checkpoint(claimed.id, {"step": 1})
            expired = datetime.now(timezone.utc) - timedelta(minutes=5)
            async with store.session_factory() as db:
                await db.execute(
                    update(TaskORM).where(TaskORM.id == claimed.id).values(lease_expires_at=expired)
                )
                await db.commit()

            final = await runtime.run_session(session.id)
            t1_rec = await store.get_task(t1.id)
            restored = bool(t1_rec and t1_rec.result_data == {"resumed_from": 1})
            return BenchmarkScenarioResult(
                name="checkpoint_recovery",
                passed=final.status == SessionStatus.COMPLETED and restored,
                duration_ms=(time.perf_counter() - started) * 1000.0,
                checkpoint_restored=restored,
            )
        finally:
            await store.close()

    async def _scenario_approval_gate(self) -> BenchmarkScenarioResult:
        started = time.perf_counter()
        store = StateStore(self.database_url)
        await store.init_db()
        try:
            registry = ToolRegistry()

            async def sensitive(args: _EchoIn) -> _EchoOut:
                return _EchoOut(upper=args.text)

            registry.register(
                ToolSpec(
                    tool_id="sec.action",
                    name="Sensitive Action",
                    description="Requires approval",
                    input_schema=_EchoIn,
                    output_schema=_EchoOut,
                    requires_approval=True,
                ),
                sensitive,
            )
            runtime = AgentRuntime(store, tool_engine=ToolExecutionEngine(registry))

            async def gated(task: TaskRecord, ctx: RuntimeContext) -> TaskOutcome:
                res = await ctx.invoke_tool("sec.action", {"text": "approved"})
                return TaskOutcome(result_data=res.output.model_dump())

            runtime.register_handler("gated", gated)
            session = await runtime.create_session(
                SessionSpec(app_name="benchmark", objective="Approval gate"),
                initial_tasks=[TaskSpec(title="gated", task_type="gated")],
            )
            paused = await runtime.run_session(session.id)
            pending = await store.list_approval_requests(session_id=session.id, status="PENDING")
            await store.decide_approval_request(pending[0]["id"], approved=True)
            final = await runtime.run_session(session.id)
            return BenchmarkScenarioResult(
                name="approval_gate",
                passed=(
                    paused.status == SessionStatus.WAITING_FOR_APPROVAL
                    and final.status == SessionStatus.COMPLETED
                ),
                duration_ms=(time.perf_counter() - started) * 1000.0,
                deterministic_calls=1,
                total_tool_calls=1,
            )
        finally:
            await store.close()
