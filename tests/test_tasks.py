from __future__ import annotations

from pathlib import Path

import pytest

from conductor.plan import Task
from conductor.stop import clear_stop
from conductor.tasks import InvalidTransition, TaskState, transition


@pytest.fixture(autouse=True)
def _env_setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONDUCTOR_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("CONDUCTOR_SIM_DELAY", "0.01")
    clear_stop()
    yield
    clear_stop()


def _make_task(status: TaskState = TaskState.PLANNED) -> Task:
    return Task(
        id="T1",
        title="Task 1",
        role="backend",
        depends_on=[],
        zone=["api/"],
        definition_of_done=["Tests pass"],
        status=status,
    )


def test_allowed_transitions_succeed() -> None:
    t = _make_task(TaskState.PLANNED)
    assert transition(t, TaskState.RUNNING, "start") == TaskState.PLANNED
    assert t.status == TaskState.RUNNING

    assert transition(t, TaskState.PLANNED, "interrupted") == TaskState.RUNNING
    assert t.status == TaskState.PLANNED

    assert transition(t, TaskState.RUNNING, "retry") == TaskState.PLANNED
    assert transition(t, TaskState.REVIEW, "review") == TaskState.RUNNING
    assert transition(t, TaskState.PLANNED, "interrupted") == TaskState.REVIEW

    assert transition(t, TaskState.RUNNING, "retry") == TaskState.PLANNED
    assert transition(t, TaskState.REVIEW, "review") == TaskState.RUNNING
    assert transition(t, TaskState.RUNNING, "fix attempt") == TaskState.REVIEW
    assert transition(t, TaskState.REVIEW, "review again") == TaskState.RUNNING
    assert transition(t, TaskState.MERGED, "merge") == TaskState.REVIEW
    assert t.status == TaskState.MERGED

    t_fail_from_running = _make_task(TaskState.RUNNING)
    assert transition(t_fail_from_running, TaskState.FAILED, "err") == TaskState.RUNNING
    assert t_fail_from_running.status == TaskState.FAILED

    t_fail_from_review = _make_task(TaskState.REVIEW)
    assert transition(t_fail_from_review, TaskState.FAILED, "err") == TaskState.REVIEW
    assert t_fail_from_review.status == TaskState.FAILED


def test_planned_to_merged_raises() -> None:
    t = _make_task(TaskState.PLANNED)
    with pytest.raises(InvalidTransition):
        transition(t, TaskState.MERGED, "skip")


def test_merged_to_anything_raises() -> None:
    for target in TaskState:
        t = _make_task(TaskState.MERGED)
        with pytest.raises(InvalidTransition):
            transition(t, target, "invalid")
