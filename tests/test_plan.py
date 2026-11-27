from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from conductor.plan import PlanInput, TaskInput, validate_plan
from conductor.planner import mock_plan
from conductor.stop import clear_stop


@pytest.fixture(autouse=True)
def _env_setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONDUCTOR_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("CONDUCTOR_SIM_DELAY", "0.01")
    clear_stop()
    yield
    clear_stop()


def _task(
    task_id: str,
    depends_on: list[str] | None = None,
    zone: list[str] | None = None,
) -> TaskInput:
    return TaskInput(
        id=task_id,
        title=f"Task {task_id}",
        role="dev",
        depends_on=depends_on or [],
        zone=zone or [f"{task_id.lower()}/"],
        definition_of_done=["Done"],
    )


def test_mock_plan_is_valid() -> None:
    assert validate_plan(mock_plan()) == []


def test_duplicate_task_id_rejected() -> None:
    plan = PlanInput(tasks=[_task("T1", zone=["a/"]), _task("T1", zone=["b/"])])
    errors = validate_plan(plan)
    assert any("T1" in err and "duplicate" in err.lower() for err in errors)


def test_unknown_dependency_rejected() -> None:
    plan = PlanInput(tasks=[_task("T1", depends_on=["T99"])])
    errors = validate_plan(plan)
    assert any("T1" in err and "T99" in err for err in errors)


def test_self_dependency_rejected() -> None:
    plan = PlanInput(tasks=[_task("T1", depends_on=["T1"])])
    errors = validate_plan(plan)
    assert any("T1" in err for err in errors)


def test_cycle_rejected() -> None:
    plan = PlanInput(
        tasks=[
            _task("T1", depends_on=["T2"], zone=["a/"]),
            _task("T2", depends_on=["T1"], zone=["b/"]),
        ]
    )
    errors = validate_plan(plan)
    assert any("T1" in err and "T2" in err and "cycle" in err.lower() for err in errors)


@pytest.mark.parametrize(
    "bad_zone",
    [
        "api",
        "/api/",
        "api/../secret/",
        "api\\routes/",
        "C:/api/",
    ],
)
def test_invalid_zone_rejected(bad_zone: str) -> None:
    plan = PlanInput(tasks=[_task("T2", zone=[bad_zone])])
    errors = validate_plan(plan)
    assert any(err.startswith("T2:") for err in errors)


def test_overlapping_zones_rejected() -> None:
    plan = PlanInput(
        tasks=[
            _task("T1", zone=["api/"]),
            _task("T2", zone=["api/routes/"]),
        ]
    )
    errors = validate_plan(plan)
    assert any("T1" in err and "T2" in err and "overlap" in err.lower() for err in errors)


def test_extra_field_rejected_by_pydantic() -> None:
    with pytest.raises(ValidationError):
        TaskInput(
            id="T1",
            title="Test",
            role="dev",
            zone=["api/"],
            definition_of_done=["Done"],
            status="merged",
        )
