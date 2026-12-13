"""Handles lease-expiration recovery, idempotency-aware retries, and manual resumes."""

from framework.state.store import StateStore
from framework.tasks.models import TaskRecord
from framework.tasks.state_machine import TaskStatus


class RecoveryManager:
    """Recovers interrupted tasks without blindly re-running non-idempotent side effects."""

    def __init__(self, store: StateStore) -> None:
        self.store = store

    async def recover_expired_tasks(self, session_id: str | None = None) -> list[TaskRecord]:
        """Inspect expired-lease tasks and transition them safely based on idempotency."""
        expired = await self.store.list_expired_leased_tasks(session_id=session_id)
        recovered: list[TaskRecord] = []

        for task in expired:
            if not task.idempotent:
                updated = await self.store.transition_task(
                    task.id,
                    TaskStatus.PAUSED,
                    error="Non-idempotent task interrupted; manual inspection required.",
                    clear_lease=True,
                    payload={"recovery_reason": "non_idempotent_interruption"},
                )
                recovered.append(updated)
                continue

            if task.retry_count < task.max_retries:
                await self.store.transition_task(
                    task.id,
                    TaskStatus.RETRYING,
                    increment_retry=True,
                    clear_lease=True,
                    payload={"recovery_reason": "lease_expired"},
                )
                updated = await self.store.transition_task(
                    task.id,
                    TaskStatus.READY,
                    payload={"recovery_reason": "requeued_after_lease_expiry"},
                )
                recovered.append(updated)
            else:
                updated = await self.store.transition_task(
                    task.id,
                    TaskStatus.FAILED,
                    error="Max retries exceeded after lease expiration.",
                    clear_lease=True,
                    payload={"recovery_reason": "max_retries_exceeded"},
                )
                recovered.append(updated)

        return recovered

    async def resume_paused_task(self, task_id: str) -> TaskRecord:
        """Explicitly resume a PAUSED task back to READY."""
        return await self.store.transition_task(
            task_id, TaskStatus.READY, payload={"recovery_reason": "manual_resume"}
        )

    async def approve_task(self, task_id: str) -> TaskRecord:
        """Approve a task in WAITING_FOR_APPROVAL and move it to READY."""
        return await self.store.transition_task(
            task_id, TaskStatus.READY, payload={"recovery_reason": "human_approved"}
        )
