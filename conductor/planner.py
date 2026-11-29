from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from conductor.config import get_runs_dir
from conductor.events import record_event
from conductor.plan import (
    Plan,
    PlanInput,
    Task,
    TaskInput,
    format_pydantic_errors,
    validate_plan,
)
from conductor.policy import clear_approvals, scan_untrusted_text
from conductor.runs import get_run, update_status, write_json_atomic
from conductor.sandbox import (
    add_task_contracts,
    remove_sandbox,
    repo_dir,
    run_dir,
    sandbox_json_path,
    set_plan_version,
)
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


def _read_chat_flags(run_id: str) -> list[str]:
    chat_path = run_dir(run_id) / "chat.json"
    if not chat_path.is_file():
        return []
    try:
        data = json.loads(chat_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    raw_flags = data.get("flags", [])
    if not isinstance(raw_flags, list):
        return []
    return [str(item) for item in raw_flags]


def _compute_plan_flags(
    run_id: str,
    run: dict[str, Any],
    tasks: list[TaskInput],
) -> list[str]:
    spec_flags = [
        f"spec:{name}" for name in scan_untrusted_text(str(run.get("spec", "")))
    ]
    chat_flags = [f"chat:{name}" for name in _read_chat_flags(run_id)]
    plan_chunks: list[str] = []
    for task in tasks:
        plan_chunks.extend(
            [task.title, task.role, *task.zone, *task.definition_of_done]
        )
    plan_flags = [
        f"plan:{name}" for name in scan_untrusted_text("\n".join(plan_chunks))
    ]
    return [*spec_flags, *chat_flags, *plan_flags]


def mock_plan() -> PlanInput:
    """Return the fixed demo plan for the Task Tracker fixture app."""
    return PlanInput.model_validate(
        {
            "tasks": [
                {
                    "id": "T1",
                    "title": "Backend API",
                    "role": "backend",
                    "tier": "standard",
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
                    "tier": "standard",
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
                    "tier": "cheap",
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
    flags = _compute_plan_flags(run_id, run, list(parsed.tasks))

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


async def append_tasks(run_id: str, new_tasks: list[TaskInput]) -> Plan:
    """Append validated tasks to an existing plan and update sandbox contracts."""
    run = get_run(run_id)
    if run.get("status") == "running":
        raise RunBusy("Run is already running")
    if run.get("status") not in ("planned", "stopped", "completed"):
        raise ValueError(
            f"Cannot extend plan when status is {run.get('status')!r}"
        )

    existing = get_plan(run_id)
    existing_inputs = [
        TaskInput(
            id=t.id,
            title=t.title,
            role=t.role,
            tier=t.tier,
            depends_on=t.depends_on,
            zone=t.zone,
            definition_of_done=t.definition_of_done,
        )
        for t in existing.tasks
    ]
    frozen = frozenset(
        t.id for t in existing.tasks if t.status == TaskState.MERGED
    )
    combined = PlanInput(tasks=[*existing_inputs, *new_tasks])
    errors = validate_plan(combined, frozen=frozen)
    if errors:
        record_event(run_id, "plan_rejected", "system", {"errors": errors})
        raise PlanRejected(errors)

    version = existing.version + 1
    appended = [
        Task(
            **t.model_dump(),
            status=TaskState.PLANNED,
            attempts=0,
            questions=0,
        )
        for t in new_tasks
    ]
    all_tasks = [*existing.tasks, *appended]
    flags = _compute_plan_flags(run_id, run, list(combined.tasks))

    new_plan = Plan(
        version=version,
        created_at=utc_now_iso(),
        tasks=all_tasks,
        flags=flags,
    )
    save_plan(run_id, new_plan)
    if run.get("status") == "completed":
        update_status(run_id, "planned")

    set_plan_version(run_id, version)
    if (repo_dir(run_id) / ".git").exists() and sandbox_json_path(
        run_id
    ).is_file():
        await add_task_contracts(
            run_id, new_plan, [t.id for t in new_tasks]
        )

    record_event(
        run_id,
        "injection_scan",
        "system",
        {"flagged": bool(flags), "flags": flags},
    )
    record_event(
        run_id,
        "plan_extended",
        "system",
        {
            "version": version,
            "new_task_ids": [t.id for t in new_tasks],
        },
    )
    return new_plan
