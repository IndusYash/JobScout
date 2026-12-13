"""Unit tests for task and session state machines."""

import pytest

from framework.tasks.state_machine import (
    InvalidStateTransitionError,
    SessionStatus,
    TaskStatus,
    validate_session_transition,
    validate_task_transition,
)


def test_valid_task_transitions() -> None:
    validate_task_transition(TaskStatus.CREATED, TaskStatus.PLANNED)
    validate_task_transition(TaskStatus.PLANNED, TaskStatus.READY)
    validate_task_transition(TaskStatus.READY, TaskStatus.RUNNING)
    validate_task_transition(TaskStatus.RUNNING, TaskStatus.WAITING_FOR_TOOL)
    validate_task_transition(TaskStatus.WAITING_FOR_TOOL, TaskStatus.RUNNING)
    validate_task_transition(TaskStatus.RUNNING, TaskStatus.WAITING_FOR_APPROVAL)
    validate_task_transition(TaskStatus.WAITING_FOR_APPROVAL, TaskStatus.READY)
    validate_task_transition(TaskStatus.RUNNING, TaskStatus.RETRYING)
    validate_task_transition(TaskStatus.RETRYING, TaskStatus.READY)
    validate_task_transition(TaskStatus.RUNNING, TaskStatus.COMPLETED)


def test_terminal_task_states_are_immutable() -> None:
    for terminal in (TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED):
        for target in TaskStatus:
            with pytest.raises(InvalidStateTransitionError):
                validate_task_transition(terminal, target)


def test_invalid_task_transition_rejected() -> None:
    with pytest.raises(InvalidStateTransitionError):
        validate_task_transition(TaskStatus.CREATED, TaskStatus.COMPLETED)
    with pytest.raises(InvalidStateTransitionError):
        validate_task_transition(TaskStatus.READY, TaskStatus.COMPLETED)


def test_session_state_transitions() -> None:
    validate_session_transition(SessionStatus.CREATED, SessionStatus.RUNNING)
    validate_session_transition(SessionStatus.RUNNING, SessionStatus.WAITING_FOR_APPROVAL)
    validate_session_transition(SessionStatus.WAITING_FOR_APPROVAL, SessionStatus.RUNNING)
    validate_session_transition(SessionStatus.RUNNING, SessionStatus.COMPLETED)

    with pytest.raises(InvalidStateTransitionError):
        validate_session_transition(SessionStatus.COMPLETED, SessionStatus.RUNNING)
