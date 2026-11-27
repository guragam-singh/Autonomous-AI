from __future__ import annotations

from enum import Enum
from typing import Protocol


class TaskState(str, Enum):
    PLANNED = "planned"
    RUNNING = "running"
    REVIEW = "review"
    MERGED = "merged"
    FAILED = "failed"


ALLOWED_TRANSITIONS: dict[TaskState, set[TaskState]] = {
    TaskState.PLANNED: {TaskState.RUNNING},
    TaskState.RUNNING: {TaskState.REVIEW, TaskState.PLANNED, TaskState.FAILED},
    TaskState.REVIEW: {TaskState.MERGED, TaskState.PLANNED, TaskState.FAILED, TaskState.RUNNING},
    TaskState.MERGED: set(),
    TaskState.FAILED: set(),
}


class InvalidTransition(ValueError):
    """Raised when a task state transition is not permitted."""


class _HasTaskStatus(Protocol):
    id: str
    status: TaskState


def transition(task: _HasTaskStatus, new_state: TaskState | str, reason: str) -> TaskState:
    """Validate and apply a task state transition, returning the previous state."""
    try:
        target = new_state if isinstance(new_state, TaskState) else TaskState(new_state)
    except ValueError as exc:
        raise InvalidTransition(f"{task.id}: unknown target state {new_state!r}") from exc

    old = task.status if isinstance(task.status, TaskState) else TaskState(task.status)
    allowed = ALLOWED_TRANSITIONS.get(old, set())
    if target not in allowed:
        raise InvalidTransition(
            f"{task.id}: cannot transition from {old.value} to {target.value} ({reason})"
        )

    task.status = target
    return old
