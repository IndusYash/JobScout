"""Structured trace logger backed by StateStore."""

from collections.abc import Iterable
from typing import Any

from framework.observability.redactor import redact_payload
from framework.state.models import TraceEventORM
from framework.state.store import StateStore


class TraceLogger:
    """Writes secret-redacted execution trace events to persistent storage."""

    def __init__(self, store: StateStore) -> None:
        self.store = store

    async def record(
        self,
        session_id: str,
        event_type: str,
        *,
        task_id: str | None = None,
        agent_id: str | None = None,
        from_state: str | None = None,
        to_state: str | None = None,
        payload: dict[str, Any] | None = None,
        secret_fields: Iterable[str] = (),
    ) -> None:
        """Persist a redacted trace event."""
        safe_payload = redact_payload(payload or {}, extra_secret_keys=secret_fields)
        async with self.store.session_factory() as db:
            db.add(
                TraceEventORM(
                    session_id=session_id,
                    task_id=task_id,
                    agent_id=agent_id,
                    event_type=event_type,
                    from_state=from_state,
                    to_state=to_state,
                    payload=safe_payload,
                )
            )
            await db.commit()
