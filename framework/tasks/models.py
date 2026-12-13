"""Typed Pydantic contracts for sessions, tasks, and task outcomes."""

from datetime import datetime
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field

from framework.tasks.state_machine import SessionStatus, TaskStatus


def _new_id() -> str:
    return str(uuid4())


class TaskSpec(BaseModel):
    """Specification for creating a task in an execution session."""

    id: str = Field(default_factory=_new_id)
    title: str
    task_type: str = "generic"
    parent_task_id: str | None = None
    priority: int = 0
    depends_on: list[str] = Field(default_factory=list)
    idempotent: bool = True
    max_retries: int = 2
    input_data: dict[str, Any] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)
    deadline_at: datetime | None = None


class TaskRecord(BaseModel):
    """Persisted representation of a task."""

    id: str
    session_id: str
    parent_task_id: str | None = None
    title: str
    task_type: str
    status: TaskStatus
    priority: int
    depends_on: list[str]
    idempotent: bool
    retry_count: int
    max_retries: int
    lease_owner: str | None = None
    lease_expires_at: datetime | None = None
    input_data: dict[str, Any]
    checkpoint_data: dict[str, Any]
    result_data: dict[str, Any] | None = None
    error: str | None = None
    metadata: dict[str, Any]
    deadline_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
    completed_at: datetime | None = None


class SessionSpec(BaseModel):
    """Specification for creating a new execution session."""

    owner_id: str | None = None
    app_name: str
    objective: str
    budget_config: dict[str, Any] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)


class SessionRecord(BaseModel):
    """Persisted representation of an execution session."""

    id: str
    owner_id: str
    app_name: str
    objective: str
    status: SessionStatus
    budget_config: dict[str, Any]
    budget_used: dict[str, Any]
    metadata: dict[str, Any]
    created_at: datetime
    updated_at: datetime
    completed_at: datetime | None = None


class TaskOutcome(BaseModel):
    """Structured result returned by a task handler to the runtime."""

    status: TaskStatus = TaskStatus.COMPLETED
    result_data: dict[str, Any] = Field(default_factory=dict)
    checkpoint_data: dict[str, Any] | None = None
    spawn_tasks: list[TaskSpec] = Field(default_factory=list)
    error: str | None = None
