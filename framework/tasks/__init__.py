"""Task and state-machine abstractions."""

from framework.tasks.models import (
    SessionRecord,
    SessionSpec,
    TaskOutcome,
    TaskRecord,
    TaskSpec,
)
from framework.tasks.state_machine import (
    TERMINAL_SESSION_STATES,
    TERMINAL_TASK_STATES,
    InvalidStateTransitionError,
    SessionStatus,
    TaskStatus,
    validate_session_transition,
    validate_task_transition,
)

__all__ = [
    "TERMINAL_SESSION_STATES",
    "TERMINAL_TASK_STATES",
    "InvalidStateTransitionError",
    "SessionRecord",
    "SessionSpec",
    "SessionStatus",
    "TaskOutcome",
    "TaskRecord",
    "TaskSpec",
    "TaskStatus",
    "validate_session_transition",
    "validate_task_transition",
]
