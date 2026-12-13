"""Stateful, checkpointed DAG execution runtime."""

from collections.abc import Awaitable, Callable, Iterable
from typing import Any

from framework.budgets.manager import BudgetExceededError, BudgetManager
from framework.observability.tracer import TraceLogger
from framework.policies.engine import ExecutionPolicyEngine
from framework.recovery.manager import RecoveryManager
from framework.state.store import StateStore
from framework.tasks.models import SessionRecord, SessionSpec, TaskOutcome, TaskRecord, TaskSpec
from framework.tasks.state_machine import (
    TERMINAL_SESSION_STATES,
    TERMINAL_TASK_STATES,
    SessionStatus,
    TaskStatus,
)
from framework.tools.contracts import ApprovalRequiredError, ToolInvocationResult
from framework.tools.executor import ToolExecutionEngine


class RuntimeContext:
    """Context passed to task handlers for checkpointing, tool invocation, and metadata access."""

    def __init__(
        self,
        store: StateStore,
        session: SessionRecord,
        task: TaskRecord,
        *,
        tool_engine: ToolExecutionEngine | None = None,
        budget_manager: BudgetManager | None = None,
        policy_engine: ExecutionPolicyEngine | None = None,
    ) -> None:
        self._store = store
        self.session = session
        self.task = task
        self.tool_engine = tool_engine
        self.budget_manager = budget_manager
        self.policy_engine = policy_engine

    async def checkpoint(self, data: dict[str, Any]) -> TaskRecord:
        """Persist incremental checkpoint data for the currently executing task."""
        updated = await self._store.save_checkpoint(self.task.id, data)
        self.task = updated
        return updated

    async def invoke_tool(
        self,
        tool_id: str,
        raw_args: dict[str, Any],
        *,
        granted_permissions: Iterable[str] = (),
        agent_id: str | None = None,
    ) -> ToolInvocationResult:
        """Invoke a registered tool with policy/budget tracking and approval enforcement."""
        if self.tool_engine is None:
            raise RuntimeError("No ToolExecutionEngine configured on AgentRuntime.")
        approved_tools = self.task.metadata.get("approved_tools", [])
        result = await self.tool_engine.invoke(
            tool_id,
            raw_args,
            session_id=self.session.id,
            task_id=self.task.id,
            agent_id=agent_id,
            granted_permissions=granted_permissions,
            approved_tools=approved_tools,
        )
        if self.budget_manager is not None:
            await self.budget_manager.record_tool_call(
                result.execution_mode,
                duration_seconds=result.duration_ms / 1000.0,
                session_id=self.session.id,
                agent_id=agent_id,
                task_id=self.task.id,
            )
        return result


TaskHandler = Callable[[TaskRecord, RuntimeContext], Awaitable[TaskOutcome]]


class AgentRuntime:
    """Central runtime controlling execution session and task DAG lifecycles."""

    def __init__(
        self,
        store: StateStore,
        worker_id: str = "runtime-worker-1",
        lease_seconds: int = 60,
        *,
        tool_engine: ToolExecutionEngine | None = None,
        budget_manager: BudgetManager | None = None,
        policy_engine: ExecutionPolicyEngine | None = None,
        tracer: TraceLogger | None = None,
    ) -> None:
        self.store = store
        self.worker_id = worker_id
        self.lease_seconds = lease_seconds
        self.tool_engine = tool_engine
        self.budget_manager = budget_manager
        self.policy_engine = policy_engine
        self.tracer = tracer
        self.recovery = RecoveryManager(store)
        self._handlers: dict[str, TaskHandler] = {}

    def register_handler(self, task_type: str, handler: TaskHandler) -> None:
        """Register an async handler for a given task_type."""
        self._handlers[task_type] = handler

    async def create_session(
        self, spec: SessionSpec, initial_tasks: list[TaskSpec] | None = None
    ) -> SessionRecord:
        """Create a new execution session and optionally seed initial DAG tasks."""
        session = await self.store.create_session(spec)
        if initial_tasks:
            await self.store.create_tasks(session.id, initial_tasks, initial_status=TaskStatus.READY)
        return session

    async def run_session(self, session_id: str) -> SessionRecord:
        """Run or resume a session until completion, failure, pause, or approval gate."""
        session = await self.store.get_session(session_id)
        if session is None:
            raise KeyError(f"Session not found: {session_id}")
        if session.status in TERMINAL_SESSION_STATES:
            return session

        await self.recovery.recover_expired_tasks(session_id=session_id)

        if session.status != SessionStatus.RUNNING:
            session = await self.store.transition_session(session_id, SessionStatus.RUNNING)

        while True:
            task = await self.store.claim_ready_task(
                session_id, worker_id=self.worker_id, lease_seconds=self.lease_seconds
            )
            if task is None:
                break
            await self._execute_claimed_task(session, task)

        return await self._finalize_or_suspend_session(session_id)

    async def _execute_claimed_task(self, session: SessionRecord, task: TaskRecord) -> None:
        handler = self._handlers.get(task.task_type)
        if handler is None:
            await self.store.transition_task(
                task.id,
                TaskStatus.FAILED,
                error=f"No handler registered for task_type '{task.task_type}'",
            )
            return

        ctx = RuntimeContext(
            self.store,
            session,
            task,
            tool_engine=self.tool_engine,
            budget_manager=self.budget_manager,
            policy_engine=self.policy_engine,
        )
        try:
            outcome = await handler(task, ctx)
        except ApprovalRequiredError as exc:
            await self.store.create_approval_request(
                session_id=session.id,
                task_id=task.id,
                tool_id=exc.tool_id,
                action_type=exc.action_type,
                payload=exc.payload,
            )
            await self.store.transition_task(
                task.id,
                TaskStatus.WAITING_FOR_APPROVAL,
                clear_lease=True,
                payload={"tool_id": exc.tool_id, "action_type": exc.action_type},
            )
            return
        except BudgetExceededError as exc:
            await self.store.transition_task(
                task.id,
                TaskStatus.PAUSED,
                error=str(exc),
                clear_lease=True,
                payload={"budget_scope": exc.scope, "dimension": exc.dimension},
            )
            return
        except Exception as exc:  # noqa: BLE001 - runtime boundary catches arbitrary handler failures
            await self._handle_task_exception(task, exc)
            return

        if outcome.spawn_tasks:
            await self.store.create_tasks(
                session.id, outcome.spawn_tasks, initial_status=TaskStatus.READY
            )

        if outcome.status == TaskStatus.RETRYING:
            if task.retry_count < task.max_retries:
                await self.store.transition_task(
                    task.id,
                    TaskStatus.RETRYING,
                    checkpoint_data=outcome.checkpoint_data,
                    error=outcome.error,
                    increment_retry=True,
                    clear_lease=True,
                )
                await self.store.transition_task(task.id, TaskStatus.READY)
            else:
                await self.store.transition_task(
                    task.id,
                    TaskStatus.FAILED,
                    checkpoint_data=outcome.checkpoint_data,
                    error=outcome.error or "Max retries exceeded",
                    clear_lease=True,
                )
            return

        await self.store.transition_task(
            task.id,
            outcome.status,
            result_data=outcome.result_data,
            checkpoint_data=outcome.checkpoint_data,
            error=outcome.error,
            clear_lease=True,
        )

    async def _handle_task_exception(self, task: TaskRecord, exc: Exception) -> None:
        if task.idempotent and task.retry_count < task.max_retries:
            await self.store.transition_task(
                task.id,
                TaskStatus.RETRYING,
                error=str(exc),
                increment_retry=True,
                clear_lease=True,
            )
            await self.store.transition_task(task.id, TaskStatus.READY)
        else:
            await self.store.transition_task(
                task.id,
                TaskStatus.FAILED,
                error=str(exc),
                clear_lease=True,
            )

    async def _finalize_or_suspend_session(self, session_id: str) -> SessionRecord:
        tasks = await self.store.list_tasks(session_id)

        # Cancel READY tasks whose upstream dependencies permanently failed or cancelled.
        failed_or_cancelled = {
            t.id for t in tasks if t.status in {TaskStatus.FAILED, TaskStatus.CANCELLED}
        }
        changed = True
        while changed:
            changed = False
            for t in tasks:
                if (
                    t.id not in failed_or_cancelled
                    and t.status == TaskStatus.READY
                    and any(dep in failed_or_cancelled for dep in t.depends_on)
                ):
                    await self.store.transition_task(
                        t.id,
                        TaskStatus.CANCELLED,
                        error="Upstream dependency failed or was cancelled.",
                    )
                    failed_or_cancelled.add(t.id)
                    changed = True

        tasks = await self.store.list_tasks(session_id)
        statuses = {t.status for t in tasks}

        if TaskStatus.WAITING_FOR_APPROVAL in statuses:
            return await self.store.transition_session(
                session_id, SessionStatus.WAITING_FOR_APPROVAL, reason="Task awaiting approval"
            )
        if TaskStatus.PAUSED in statuses:
            return await self.store.transition_session(
                session_id, SessionStatus.PAUSED, reason="Task paused"
            )
        if TaskStatus.FAILED in statuses:
            return await self.store.transition_session(
                session_id, SessionStatus.FAILED, reason="One or more tasks failed"
            )
        return await self.store.transition_session(session_id, SessionStatus.COMPLETED)

    async def cancel_session(
        self, session_id: str, reason: str = "Cancelled by user"
    ) -> SessionRecord:
        """Cancel all non-terminal tasks and transition the session to CANCELLED."""
        tasks = await self.store.list_tasks(session_id)
        for task in tasks:
            if task.status not in TERMINAL_TASK_STATES:
                await self.store.transition_task(
                    task.id, TaskStatus.CANCELLED, error=reason, clear_lease=True
                )
        return await self.store.transition_session(
            session_id, SessionStatus.CANCELLED, reason=reason
        )
