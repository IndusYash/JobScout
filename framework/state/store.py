"""Async dual-backend (SQLite + PostgreSQL) persistence store."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import event, inspect, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from framework.state.models import (
    ApprovalRequestORM,
    Base,
    ExecutionSessionORM,
    TaskORM,
    TraceEventORM,
    UserORM,
    utc_now,
)
from framework.tasks.models import SessionRecord, SessionSpec, TaskRecord, TaskSpec
from framework.tasks.state_machine import (
    TERMINAL_SESSION_STATES,
    TERMINAL_TASK_STATES,
    SessionStatus,
    TaskStatus,
    validate_session_transition,
    validate_task_transition,
)


def _ensure_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _to_session_record(row: ExecutionSessionORM) -> SessionRecord:
    return SessionRecord(
        id=row.id,
        owner_id=row.owner_id,
        app_name=row.app_name,
        objective=row.objective,
        status=SessionStatus(row.status),
        budget_config=row.budget_config or {},
        budget_used=row.budget_used or {},
        metadata=row.metadata_json or {},
        created_at=_ensure_utc(row.created_at) or utc_now(),
        updated_at=_ensure_utc(row.updated_at) or utc_now(),
        completed_at=_ensure_utc(row.completed_at),
    )


def _to_task_record(row: TaskORM) -> TaskRecord:
    return TaskRecord(
        id=row.id,
        session_id=row.session_id,
        parent_task_id=row.parent_task_id,
        title=row.title,
        task_type=row.task_type,
        status=TaskStatus(row.status),
        priority=row.priority,
        depends_on=list(row.depends_on or []),
        idempotent=row.idempotent,
        retry_count=row.retry_count,
        max_retries=row.max_retries,
        lease_owner=row.lease_owner,
        lease_expires_at=_ensure_utc(row.lease_expires_at),
        input_data=row.input_data or {},
        checkpoint_data=row.checkpoint_data or {},
        result_data=row.result_data,
        error=row.error,
        metadata=row.metadata_json or {},
        deadline_at=_ensure_utc(row.deadline_at),
        created_at=_ensure_utc(row.created_at) or utc_now(),
        updated_at=_ensure_utc(row.updated_at) or utc_now(),
        completed_at=_ensure_utc(row.completed_at),
    )


def normalize_database_url(database_url: str) -> tuple[str, dict[str, Any]]:
    """Normalize SQLite/PostgreSQL/Supabase URLs for SQLAlchemy async + asyncpg."""
    url_str = database_url.strip()
    connect_args: dict[str, Any] = {}

    if url_str.startswith("postgres://"):
        url_str = "postgresql+asyncpg://" + url_str[len("postgres://") :]
    elif url_str.startswith("postgresql://"):
        url_str = "postgresql+asyncpg://" + url_str[len("postgresql://") :]

    if url_str.startswith("postgresql+asyncpg://"):
        parsed = make_url(url_str)
        query = dict(parsed.query)
        sslmode = query.pop("sslmode", None)
        if sslmode and str(sslmode).lower() in ("require", "verify-ca", "verify-full"):
            connect_args["ssl"] = "require"
        # Supabase / PgBouncer transaction poolers break asyncpg prepared statement caching
        host = (parsed.host or "").lower()
        if "pooler.supabase.com" in host or parsed.port == 6543:
            connect_args["statement_cache_size"] = 0
        url_str = parsed.set(query=query).render_as_string(hide_password=False)

    return url_str, connect_args


class StateStore:
    """Manages durable execution state, task leases, checkpoints, and traces."""

    def __init__(self, database_url: str, default_owner_id: str = "local-default-user") -> None:
        normalized_url, connect_args = normalize_database_url(database_url)
        self.database_url = normalized_url
        self.default_owner_id = default_owner_id
        self._is_sqlite = normalized_url.startswith("sqlite")

        if self._is_sqlite:
            url = make_url(normalized_url)
            if url.database and url.database != ":memory:":
                Path(url.database).parent.mkdir(parents=True, exist_ok=True)
            self.engine: AsyncEngine = create_async_engine(normalized_url, future=True)
        else:
            self.engine = create_async_engine(
                normalized_url,
                future=True,
                pool_pre_ping=True,
                connect_args=connect_args,
            )
        if self._is_sqlite:
            @event.listens_for(self.engine.sync_engine, "connect")
            def _set_sqlite_pragmas(dbapi_conn: Any, _conn_record: Any) -> None:
                cursor = dbapi_conn.cursor()
                cursor.execute("PRAGMA foreign_keys=ON")
                cursor.execute("PRAGMA journal_mode=WAL")
                cursor.close()

        self.session_factory: async_sessionmaker[AsyncSession] = async_sessionmaker(
            self.engine, expire_on_commit=False
        )

    async def init_db(self) -> None:
        """Create schema tables if absent and ensure the default local user exists."""
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            await conn.run_sync(self._apply_lightweight_migrations)
        await self.ensure_default_user()

    @staticmethod
    def _apply_lightweight_migrations(sync_conn: Any) -> None:
        """Add backward-compatible columns to existing local databases."""
        insp = inspect(sync_conn)
        if insp.has_table("users"):
            user_cols = {c["name"] for c in insp.get_columns("users")}
            if "password_hash" not in user_cols:
                sync_conn.execute(
                    text("ALTER TABLE users ADD COLUMN password_hash VARCHAR(255)")
                )
        if insp.has_table("candidate_profiles"):
            cols = {c["name"] for c in insp.get_columns("candidate_profiles")}
            if "experience_years" not in cols:
                sync_conn.execute(
                    text(
                        "ALTER TABLE candidate_profiles "
                        "ADD COLUMN experience_years INTEGER NOT NULL DEFAULT 0"
                    )
                )
        if insp.has_table("application_vaults"):
            vcols = {c["name"] for c in insp.get_columns("application_vaults")}
            if "resume_content_b64" not in vcols:
                sync_conn.execute(
                    text(
                        "ALTER TABLE application_vaults "
                        "ADD COLUMN resume_content_b64 TEXT NOT NULL DEFAULT ''"
                    )
                )

    async def close(self) -> None:
        """Dispose database engine connections."""
        await self.engine.dispose()

    async def ensure_default_user(self) -> None:
        """Ensure a default local user row exists for single-user mode."""
        async with self.session_factory() as db:
            existing = await db.get(UserORM, self.default_owner_id)
            if existing is None:
                db.add(
                    UserORM(
                        id=self.default_owner_id,
                        email=f"{self.default_owner_id}@local.harness",
                        display_name="Local User",
                        role="admin",
                    )
                )
                await db.commit()

    async def register_user(
        self, *, email: str, display_name: str, password_hash: str
    ) -> dict[str, str]:
        """Register a new user account, raising ValueError if email already exists."""
        norm_email = email.strip().lower()
        async with self.session_factory() as db:
            existing = (
                await db.execute(select(UserORM).where(UserORM.email == norm_email))
            ).scalar_one_or_none()
            if existing is not None:
                raise ValueError("An account with this email already exists.")
            user = UserORM(
                email=norm_email,
                display_name=display_name.strip() or norm_email.split("@")[0],
                password_hash=password_hash,
                role="user",
            )
            db.add(user)
            await db.commit()
            await db.refresh(user)
            return {
                "id": user.id,
                "email": user.email,
                "display_name": user.display_name,
                "role": user.role,
            }

    async def get_user_by_email(self, email: str) -> dict[str, Any] | None:
        """Fetch user record (including password_hash) by email."""
        norm_email = email.strip().lower()
        async with self.session_factory() as db:
            row = (
                await db.execute(select(UserORM).where(UserORM.email == norm_email))
            ).scalar_one_or_none()
            if row is None:
                return None
            return {
                "id": row.id,
                "email": row.email,
                "display_name": row.display_name,
                "password_hash": row.password_hash,
                "role": row.role,
            }

    async def get_user_by_id(self, user_id: str) -> dict[str, str] | None:
        """Fetch public user profile fields by ID."""
        async with self.session_factory() as db:
            row = await db.get(UserORM, user_id)
            if row is None:
                return None
            return {
                "id": row.id,
                "email": row.email,
                "display_name": row.display_name,
                "role": row.role,
            }

    async def create_session(self, spec: SessionSpec) -> SessionRecord:
        """Create and persist a new execution session in CREATED state."""
        owner_id = spec.owner_id or self.default_owner_id
        async with self.session_factory() as db:
            row = ExecutionSessionORM(
                owner_id=owner_id,
                app_name=spec.app_name,
                objective=spec.objective,
                status=SessionStatus.CREATED.value,
                budget_config=spec.budget_config,
                budget_used={},
                metadata_json=spec.metadata,
            )
            db.add(row)
            await db.flush()
            db.add(
                TraceEventORM(
                    session_id=row.id,
                    event_type="session_created",
                    to_state=SessionStatus.CREATED.value,
                    payload={"app_name": spec.app_name, "objective": spec.objective},
                )
            )
            await db.commit()
            await db.refresh(row)
            return _to_session_record(row)

    async def get_session(self, session_id: str) -> SessionRecord | None:
        """Fetch an execution session by ID."""
        async with self.session_factory() as db:
            row = await db.get(ExecutionSessionORM, session_id)
            return _to_session_record(row) if row else None

    async def list_sessions(
        self, owner_id: str | None = None, limit: int = 50
    ) -> list[SessionRecord]:
        """List recent execution sessions, optionally filtered by owner_id."""
        async with self.session_factory() as db:
            stmt = (
                select(ExecutionSessionORM)
                .order_by(ExecutionSessionORM.created_at.desc())
                .limit(limit)
            )
            if owner_id is not None:
                stmt = stmt.where(ExecutionSessionORM.owner_id == owner_id)
            rows = (await db.execute(stmt)).scalars().all()
            return [_to_session_record(r) for r in rows]

    async def transition_session(
        self,
        session_id: str,
        target: SessionStatus,
        reason: str | None = None,
    ) -> SessionRecord:
        """Validate and atomically persist a session state transition."""
        async with self.session_factory() as db:
            row = await db.get(ExecutionSessionORM, session_id)
            if row is None:
                raise KeyError(f"Session not found: {session_id}")
            current = SessionStatus(row.status)
            validate_session_transition(current, target)
            now = utc_now()
            row.status = target.value
            row.updated_at = now
            if target in TERMINAL_SESSION_STATES:
                row.completed_at = now
            db.add(
                TraceEventORM(
                    session_id=session_id,
                    event_type="session_state_transition",
                    from_state=current.value,
                    to_state=target.value,
                    payload={"reason": reason} if reason else {},
                )
            )
            await db.commit()
            await db.refresh(row)
            return _to_session_record(row)

    async def create_tasks(
        self,
        session_id: str,
        specs: list[TaskSpec],
        initial_status: TaskStatus = TaskStatus.READY,
    ) -> list[TaskRecord]:
        """Insert one or more tasks into a session's DAG."""
        async with self.session_factory() as db:
            rows: list[TaskORM] = []
            for spec in specs:
                row = TaskORM(
                    id=spec.id,
                    session_id=session_id,
                    parent_task_id=spec.parent_task_id,
                    title=spec.title,
                    task_type=spec.task_type,
                    status=initial_status.value,
                    priority=spec.priority,
                    depends_on=list(spec.depends_on),
                    idempotent=spec.idempotent,
                    max_retries=spec.max_retries,
                    input_data=spec.input_data,
                    metadata_json=spec.metadata,
                    deadline_at=spec.deadline_at,
                )
                db.add(row)
                rows.append(row)
                db.add(
                    TraceEventORM(
                        session_id=session_id,
                        task_id=row.id,
                        event_type="task_created",
                        to_state=initial_status.value,
                        payload={"title": spec.title, "task_type": spec.task_type},
                    )
                )
            await db.commit()
            for row in rows:
                await db.refresh(row)
            return [_to_task_record(r) for r in rows]

    async def get_task(self, task_id: str) -> TaskRecord | None:
        """Fetch a task by ID."""
        async with self.session_factory() as db:
            row = await db.get(TaskORM, task_id)
            return _to_task_record(row) if row else None

    async def list_tasks(self, session_id: str) -> list[TaskRecord]:
        """List all tasks belonging to a session."""
        async with self.session_factory() as db:
            stmt = (
                select(TaskORM)
                .where(TaskORM.session_id == session_id)
                .order_by(TaskORM.created_at.asc())
            )
            result = await db.execute(stmt)
            return [_to_task_record(r) for r in result.scalars().all()]

    async def transition_task(
        self,
        task_id: str,
        target: TaskStatus,
        *,
        result_data: dict[str, Any] | None = None,
        checkpoint_data: dict[str, Any] | None = None,
        error: str | None = None,
        increment_retry: bool = False,
        clear_lease: bool = False,
        payload: dict[str, Any] | None = None,
    ) -> TaskRecord:
        """Validate and persist a task state transition with optional checkpoint/result updates."""
        async with self.session_factory() as db:
            row = await db.get(TaskORM, task_id)
            if row is None:
                raise KeyError(f"Task not found: {task_id}")
            current = TaskStatus(row.status)
            validate_task_transition(current, target)
            now = utc_now()
            row.status = target.value
            row.updated_at = now
            if result_data is not None:
                row.result_data = result_data
            if checkpoint_data is not None:
                row.checkpoint_data = checkpoint_data
            if error is not None:
                row.error = error
            if increment_retry:
                row.retry_count += 1
            if clear_lease or target in TERMINAL_TASK_STATES:
                row.lease_owner = None
                row.lease_expires_at = None
            if target in TERMINAL_TASK_STATES:
                row.completed_at = now

            db.add(
                TraceEventORM(
                    session_id=row.session_id,
                    task_id=row.id,
                    event_type="task_state_transition",
                    from_state=current.value,
                    to_state=target.value,
                    payload=payload or ({"error": error} if error else {}),
                )
            )
            await db.commit()
            await db.refresh(row)
            return _to_task_record(row)

    async def save_checkpoint(self, task_id: str, checkpoint_data: dict[str, Any]) -> TaskRecord:
        """Persist incremental checkpoint data for a running task."""
        async with self.session_factory() as db:
            row = await db.get(TaskORM, task_id)
            if row is None:
                raise KeyError(f"Task not found: {task_id}")
            row.checkpoint_data = checkpoint_data
            row.updated_at = utc_now()
            db.add(
                TraceEventORM(
                    session_id=row.session_id,
                    task_id=row.id,
                    event_type="checkpoint_saved",
                    payload={"keys": sorted(checkpoint_data.keys())},
                )
            )
            await db.commit()
            await db.refresh(row)
            return _to_task_record(row)

    async def claim_ready_task(
        self, session_id: str, worker_id: str, lease_seconds: int = 60
    ) -> TaskRecord | None:
        """Claim the highest-priority READY task whose dependencies are all COMPLETED."""
        async with self.session_factory() as db:
            stmt = (
                select(TaskORM)
                .where(TaskORM.session_id == session_id)
                .order_by(TaskORM.priority.desc(), TaskORM.created_at.asc())
            )
            if not self._is_sqlite:
                stmt = stmt.with_for_update(skip_locked=True)

            all_tasks = list((await db.execute(stmt)).scalars().all())
            completed_ids = {t.id for t in all_tasks if t.status == TaskStatus.COMPLETED.value}

            candidate: TaskORM | None = None
            for task in all_tasks:
                if task.status != TaskStatus.READY.value:
                    continue
                deps = task.depends_on or []
                if all(dep_id in completed_ids for dep_id in deps):
                    candidate = task
                    break

            if candidate is None:
                return None

            now = utc_now()
            lease_expires = now + timedelta(seconds=lease_seconds)
            claim_stmt = (
                update(TaskORM)
                .where(TaskORM.id == candidate.id, TaskORM.status == TaskStatus.READY.value)
                .values(
                    status=TaskStatus.RUNNING.value,
                    lease_owner=worker_id,
                    lease_expires_at=lease_expires,
                    updated_at=now,
                )
            )
            res = await db.execute(claim_stmt)
            if res.rowcount == 0:
                await db.rollback()
                return None

            db.add(
                TraceEventORM(
                    session_id=session_id,
                    task_id=candidate.id,
                    event_type="task_claimed",
                    from_state=TaskStatus.READY.value,
                    to_state=TaskStatus.RUNNING.value,
                    payload={"worker_id": worker_id},
                )
            )
            await db.commit()
            refreshed = await db.get(TaskORM, candidate.id)
            return _to_task_record(refreshed) if refreshed else None

    async def list_expired_leased_tasks(self, session_id: str | None = None) -> list[TaskRecord]:
        """Find RUNNING or WAITING_FOR_TOOL tasks whose worker lease has expired."""
        now = utc_now()
        async with self.session_factory() as db:
            stmt = select(TaskORM).where(
                TaskORM.status.in_(
                    [TaskStatus.RUNNING.value, TaskStatus.WAITING_FOR_TOOL.value]
                )
            )
            if session_id is not None:
                stmt = stmt.where(TaskORM.session_id == session_id)
            rows = (await db.execute(stmt)).scalars().all()
            expired: list[TaskRecord] = []
            for row in rows:
                exp = _ensure_utc(row.lease_expires_at)
                if exp is not None and exp <= now:
                    expired.append(_to_task_record(row))
            return expired

    async def list_traces(self, session_id: str) -> list[dict[str, Any]]:
        """Return ordered trace events for a session."""
        async with self.session_factory() as db:
            stmt = (
                select(TraceEventORM)
                .where(TraceEventORM.session_id == session_id)
                .order_by(TraceEventORM.created_at.asc())
            )
            rows = (await db.execute(stmt)).scalars().all()
            return [
                {
                    "id": r.id,
                    "session_id": r.session_id,
                    "task_id": r.task_id,
                    "agent_id": r.agent_id,
                    "event_type": r.event_type,
                    "from_state": r.from_state,
                    "to_state": r.to_state,
                    "payload": r.payload,
                    "created_at": (_ensure_utc(r.created_at) or utc_now()).isoformat(),
                }
                for r in rows
            ]

    async def create_approval_request(
        self,
        session_id: str,
        task_id: str,
        tool_id: str,
        action_type: str,
        payload: dict[str, Any],
    ) -> str:
        """Create a PENDING approval request and return its ID."""
        async with self.session_factory() as db:
            req = ApprovalRequestORM(
                session_id=session_id,
                task_id=task_id,
                tool_id=tool_id,
                action_type=action_type,
                payload=payload,
                status="PENDING",
            )
            db.add(req)
            await db.flush()
            db.add(
                TraceEventORM(
                    session_id=session_id,
                    task_id=task_id,
                    event_type="approval_requested",
                    payload={"approval_id": req.id, "tool_id": tool_id, "action_type": action_type},
                )
            )
            await db.commit()
            return req.id

    async def list_approval_requests(
        self, session_id: str | None = None, status: str | None = None
    ) -> list[dict[str, Any]]:
        """List approval requests, optionally filtered by session_id and/or status."""
        async with self.session_factory() as db:
            stmt = select(ApprovalRequestORM).order_by(ApprovalRequestORM.created_at.asc())
            if session_id is not None:
                stmt = stmt.where(ApprovalRequestORM.session_id == session_id)
            if status is not None:
                stmt = stmt.where(ApprovalRequestORM.status == status)
            rows = (await db.execute(stmt)).scalars().all()
            return [
                {
                    "id": r.id,
                    "session_id": r.session_id,
                    "task_id": r.task_id,
                    "tool_id": r.tool_id,
                    "action_type": r.action_type,
                    "payload": r.payload,
                    "status": r.status,
                    "decided_by": r.decided_by,
                    "decision_note": r.decision_note,
                    "created_at": (_ensure_utc(r.created_at) or utc_now()).isoformat(),
                    "decided_at": _ensure_utc(r.decided_at).isoformat() if r.decided_at else None,
                }
                for r in rows
            ]

    async def decide_approval_request(
        self,
        approval_id: str,
        *,
        approved: bool,
        decided_by: str = "human",
        note: str | None = None,
    ) -> TaskRecord:
        """Approve or reject a pending approval request and transition the linked task."""
        async with self.session_factory() as db:
            req = await db.get(ApprovalRequestORM, approval_id)
            if req is None:
                raise KeyError(f"Approval request not found: {approval_id}")
            if req.status != "PENDING":
                raise ValueError(f"Approval request {approval_id} already decided: {req.status}")

            now = utc_now()
            req.status = "APPROVED" if approved else "REJECTED"
            req.decided_by = decided_by
            req.decision_note = note
            req.decided_at = now

            task = await db.get(TaskORM, req.task_id)
            if task is None:
                raise KeyError(f"Linked task not found: {req.task_id}")
            current = TaskStatus(task.status)
            target = TaskStatus.READY if approved else TaskStatus.CANCELLED
            validate_task_transition(current, target)
            task.status = target.value
            task.updated_at = now
            if approved:
                meta = dict(task.metadata_json or {})
                approved_tools = list(meta.get("approved_tools", []))
                if req.tool_id not in approved_tools:
                    approved_tools.append(req.tool_id)
                meta["approved_tools"] = approved_tools
                task.metadata_json = meta
            else:
                task.error = note or "Rejected by human reviewer"
                task.completed_at = now

            db.add(
                TraceEventORM(
                    session_id=req.session_id,
                    task_id=req.task_id,
                    event_type="approval_decided",
                    from_state=current.value,
                    to_state=target.value,
                    payload={
                        "approval_id": approval_id,
                        "approved": approved,
                        "decided_by": decided_by,
                        "tool_id": req.tool_id,
                    },
                )
            )
            await db.commit()
            await db.refresh(task)
            return _to_task_record(task)
