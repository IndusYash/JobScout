"""Explicit state machines and transition validation for sessions and tasks."""

from enum import Enum


class InvalidStateTransitionError(ValueError):
    """Raised when an invalid task or session state transition is attempted."""


class TaskStatus(str, Enum):
    """Lifecycle states for a single unit of work inside an execution session."""

    CREATED = "CREATED"
    PLANNED = "PLANNED"
    READY = "READY"
    RUNNING = "RUNNING"
    WAITING_FOR_TOOL = "WAITING_FOR_TOOL"
    WAITING_FOR_APPROVAL = "WAITING_FOR_APPROVAL"
    RETRYING = "RETRYING"
    PAUSED = "PAUSED"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class SessionStatus(str, Enum):
    """Lifecycle states for an overall execution session."""

    CREATED = "CREATED"
    RUNNING = "RUNNING"
    WAITING_FOR_APPROVAL = "WAITING_FOR_APPROVAL"
    PAUSED = "PAUSED"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


TERMINAL_TASK_STATES: frozenset[TaskStatus] = frozenset(
    {TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED}
)

TERMINAL_SESSION_STATES: frozenset[SessionStatus] = frozenset(
    {SessionStatus.COMPLETED, SessionStatus.FAILED, SessionStatus.CANCELLED}
)

VALID_TASK_TRANSITIONS: dict[TaskStatus, frozenset[TaskStatus]] = {
    TaskStatus.CREATED: frozenset({TaskStatus.PLANNED, TaskStatus.READY, TaskStatus.CANCELLED}),
    TaskStatus.PLANNED: frozenset({TaskStatus.READY, TaskStatus.PAUSED, TaskStatus.CANCELLED}),
    TaskStatus.READY: frozenset(
        {TaskStatus.RUNNING, TaskStatus.WAITING_FOR_APPROVAL, TaskStatus.PAUSED, TaskStatus.CANCELLED}
    ),
    TaskStatus.RUNNING: frozenset(
        {
            TaskStatus.WAITING_FOR_TOOL,
            TaskStatus.WAITING_FOR_APPROVAL,
            TaskStatus.RETRYING,
            TaskStatus.PAUSED,
            TaskStatus.COMPLETED,
            TaskStatus.FAILED,
            TaskStatus.CANCELLED,
        }
    ),
    TaskStatus.WAITING_FOR_TOOL: frozenset(
        {
            TaskStatus.RUNNING,
            TaskStatus.RETRYING,
            TaskStatus.PAUSED,
            TaskStatus.FAILED,
            TaskStatus.CANCELLED,
        }
    ),
    TaskStatus.WAITING_FOR_APPROVAL: frozenset(
        {TaskStatus.READY, TaskStatus.PAUSED, TaskStatus.CANCELLED}
    ),
    TaskStatus.RETRYING: frozenset(
        {TaskStatus.READY, TaskStatus.FAILED, TaskStatus.PAUSED, TaskStatus.CANCELLED}
    ),
    TaskStatus.PAUSED: frozenset({TaskStatus.READY, TaskStatus.CANCELLED}),
    TaskStatus.COMPLETED: frozenset(),
    TaskStatus.FAILED: frozenset(),
    TaskStatus.CANCELLED: frozenset(),
}

VALID_SESSION_TRANSITIONS: dict[SessionStatus, frozenset[SessionStatus]] = {
    SessionStatus.CREATED: frozenset(
        {SessionStatus.RUNNING, SessionStatus.PAUSED, SessionStatus.CANCELLED}
    ),
    SessionStatus.RUNNING: frozenset(
        {
            SessionStatus.WAITING_FOR_APPROVAL,
            SessionStatus.PAUSED,
            SessionStatus.COMPLETED,
            SessionStatus.FAILED,
            SessionStatus.CANCELLED,
        }
    ),
    SessionStatus.WAITING_FOR_APPROVAL: frozenset(
        {SessionStatus.RUNNING, SessionStatus.PAUSED, SessionStatus.CANCELLED}
    ),
    SessionStatus.PAUSED: frozenset({SessionStatus.RUNNING, SessionStatus.CANCELLED}),
    SessionStatus.COMPLETED: frozenset(),
    SessionStatus.FAILED: frozenset(),
    SessionStatus.CANCELLED: frozenset(),
}


def validate_task_transition(current: TaskStatus, target: TaskStatus) -> None:
    """Validate a task state transition, raising InvalidStateTransitionError if disallowed."""
    if target not in VALID_TASK_TRANSITIONS[current]:
        raise InvalidStateTransitionError(
            f"Invalid task state transition: {current.value} -> {target.value}"
        )


def validate_session_transition(current: SessionStatus, target: SessionStatus) -> None:
    """Validate a session state transition, raising InvalidStateTransitionError if disallowed."""
    if target not in VALID_SESSION_TRANSITIONS[current]:
        raise InvalidStateTransitionError(
            f"Invalid session state transition: {current.value} -> {target.value}"
        )
