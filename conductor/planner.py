from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import ValidationError

from conductor.config import get_runs_dir
from conductor.events import record_event
from conductor.plan import (
    Plan,
    PlanInput,
    Task,
    format_pydantic_errors,
    validate_plan,
)
from conductor.policy import clear_approvals, scan_untrusted_text
from conductor.runs import get_run, update_status, write_json_atomic
from conductor.sandbox import remove_sandbox, run_dir
from conductor.tasks import TaskState
from conductor.trace import utc_now_iso, validate_run_id


class PlanRejected(ValueError):
    """Raised when a plan fails schema or semantic validation."""

    def __init__(self, errors: list[str]) -> None:
        self.errors = list(errors)
        super().__init__("; ".join(self.errors))


class RunBusy(RuntimeError):
    """Raised when attempting to modify a plan while the run is active."""


def _plan_path(run_id: str) -> Path:
    validate_run_id(run_id)
    return get_runs_dir() / run_id / "plan.json"


def mock_plan() -> PlanInput:
    """Return the fixed demo plan for the Task Tracker fixture app."""
    return PlanInput.model_validate(
        {
            "tasks": [
                {
                    "id": "T1",
                    "title": "Backend API",
                    "role": "backend",
                    "depends_on": [],
                    "zone": ["api/"],
                    "definition_of_done": [
                        "Endpoints for creating and listing tasks exist",
                        "API tests pass",
                    ],
                },
                {
                    "id": "T2",
                    "title": "Frontend page",
                    "role": "frontend",
                    "depends_on": ["T1"],
                    "zone": ["web/"],
                    "definition_of_done": [
                        "Page lists tasks from the API",
                    ],
                },
                {
                    "id": "T3",
                    "title": "README and setup notes",
                    "role": "docs",
                    "depends_on": ["T1", "T2"],
                    "zone": ["docs/"],
                    "definition_of_done": [
                        "README explains how to run the app",
                    ],
                },
            ]
        }
    )


def get_plan(run_id: str) -> Plan:
    """Load the saved plan for a run or raise LookupError if absent."""
    path = _plan_path(run_id)
    if not path.is_file():
        raise LookupError("No plan yet")
    return Plan.model_validate_json(path.read_text(encoding="utf-8"))


def save_plan(run_id: str, plan: Plan) -> None:
    """Persist a plan atomically to runs/<run_id>/plan.json."""
    write_json_atomic(_plan_path(run_id), plan.model_dump(mode="json"))


def create_plan(
    run_id: str,
    plan_input: PlanInput | dict[str, Any] | None,
) -> Plan:
    """Validate and store a plan for an existing run."""
    run = get_run(run_id)
    if run.get("status") == "running":
        raise RunBusy("Run is already running")

    if plan_input is None:
        parsed = mock_plan()
    elif isinstance(plan_input, dict):
        try:
            parsed = PlanInput.model_validate(plan_input)
        except ValidationError as exc:
            errors = format_pydantic_errors(exc, plan_input)
            record_event(run_id, "plan_rejected", "system", {"errors": errors})
            raise PlanRejected(errors) from exc
    else:
        parsed = plan_input

    errors = validate_plan(parsed)
    if errors:
        record_event(run_id, "plan_rejected", "system", {"errors": errors})
        raise PlanRejected(errors)

    try:
        version = get_plan(run_id).version + 1
    except LookupError:
        version = 1

    clear_approvals(run_id)

    spec_flags = [f"spec:{name}" for name in scan_untrusted_text(run.get("spec", ""))]
    plan_chunks: list[str] = []
    for task in parsed.tasks:
        plan_chunks.extend([task.title, task.role, *task.zone, *task.definition_of_done])
    plan_flags = [
        f"plan:{name}" for name in scan_untrusted_text("\n".join(plan_chunks))
    ]
    flags = [*spec_flags, *plan_flags]

    plan = Plan(
        version=version,
        created_at=utc_now_iso(),
        tasks=[
            Task(**task.model_dump(), status=TaskState.PLANNED)
            for task in parsed.tasks
        ],
        flags=flags,
    )

    save_plan(run_id, plan)
    remove_sandbox(run_id)
    (run_dir(run_id) / "report.md").unlink(missing_ok=True)
    update_status(run_id, "planned")
    record_event(
        run_id,
        "injection_scan",
        "system",
        {"flagged": bool(flags), "flags": flags},
    )
    record_event(
        run_id,
        "plan_created",
        "system",
        {
            "version": plan.version,
            "task_ids": [task.id for task in plan.tasks],
        },
    )
    return plan
