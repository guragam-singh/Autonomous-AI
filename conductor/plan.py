from __future__ import annotations

import re
from collections import deque
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from conductor.tasks import TaskState

TASK_ID_PATTERN = re.compile(r"^T[0-9]{1,3}$")
TierType = Literal["cheap", "standard", "strong"]


class TaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^T[0-9]{1,3}$")
    title: str
    role: str
    tier: TierType = "standard"
    agent: str | None = None
    depends_on: list[Annotated[str, Field(pattern=r"^T[0-9]{1,3}$")]] = Field(
        default_factory=list
    )
    zone: list[str] = Field(min_length=1, max_length=10)
    definition_of_done: list[str] = Field(min_length=1, max_length=5)

    @field_validator("agent")
    @classmethod
    def validate_agent(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip().lower()
        if not cleaned:
            return None
        if not re.match(r"^[a-z][a-z0-9_-]{1,20}$", cleaned):
            raise ValueError(f"invalid agent name: {value!r}")
        return cleaned

    @field_validator("title")
    @classmethod
    def validate_title(cls, value: str) -> str:
        cleaned = value.strip()
        if not (1 <= len(cleaned) <= 100):
            raise ValueError("must be 1 to 100 characters after strip")
        return cleaned

    @field_validator("role")
    @classmethod
    def validate_role(cls, value: str) -> str:
        cleaned = value.strip()
        if not (1 <= len(cleaned) <= 30):
            raise ValueError("must be 1 to 30 characters")
        return cleaned

    @field_validator("definition_of_done")
    @classmethod
    def validate_dod(cls, values: list[str]) -> list[str]:
        for item in values:
            if not item.strip() or len(item) > 200:
                raise ValueError("each item must be 1 to 200 characters")
        return values


class PlanInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tasks: list[TaskInput] = Field(min_length=1, max_length=20)


class Task(TaskInput):
    status: TaskState = TaskState.PLANNED
    attempts: int = 0
    questions: int = 0


class Plan(BaseModel):
    version: int
    created_at: str
    tasks: list[Task]
    flags: list[str] = Field(default_factory=list)


def format_pydantic_errors(exc: ValidationError, raw_data: Any) -> list[str]:
    """Convert Pydantic ValidationError into task-prefixed plain error strings."""
    tasks_raw = raw_data.get("tasks") if isinstance(raw_data, dict) else None
    messages: list[str] = []
    for err in exc.errors():
        loc = err.get("loc", ())
        msg = err.get("msg", "validation error")
        if (
            len(loc) >= 2
            and loc[0] == "tasks"
            and isinstance(loc[1], int)
            and isinstance(tasks_raw, list)
            and 0 <= loc[1] < len(tasks_raw)
        ):
            item = tasks_raw[loc[1]]
            task_id = (
                str(item["id"])
                if isinstance(item, dict) and item.get("id")
                else f"tasks[{loc[1]}]"
            )
            sub_loc = ".".join(str(part) for part in loc[2:])
            if sub_loc:
                messages.append(f"{task_id}: {sub_loc}: {msg}")
            else:
                messages.append(f"{task_id}: {msg}")
        else:
            field_path = ".".join(str(part) for part in loc)
            if field_path:
                messages.append(f"{field_path}: {msg}")
            else:
                messages.append(msg)
    return messages


def _validate_zone_entry(task_id: str, zone: str) -> list[str]:
    errs: list[str] = []
    if not zone:
        errs.append(f"{task_id}: zone: must not be empty")
        return errs
    if len(zone) > 100:
        errs.append(f"{task_id}: zone '{zone}' exceeds 100 characters")
    if zone == "/":
        errs.append(f"{task_id}: zone '{zone}' must not be '/'")
    if zone.startswith("/") or zone.startswith("\\"):
        errs.append(f"{task_id}: zone '{zone}' must not start with '/' or '\\'")
    if "\\" in zone:
        errs.append(f"{task_id}: zone '{zone}' must not contain '\\'")
    if ".." in zone:
        errs.append(f"{task_id}: zone '{zone}' must not contain '..'")
    if ":" in zone:
        errs.append(f"{task_id}: zone '{zone}' must not contain ':'")
    if not zone.endswith("/"):
        errs.append(f"{task_id}: zone '{zone}' must end with '/'")
    return errs


def _find_cycle_ids(tasks: list[TaskInput], unique_ids: set[str]) -> list[str]:
    """Use Kahn's algorithm to detect cycles and return the task ids involved."""
    dependents: dict[str, list[str]] = {tid: [] for tid in unique_ids}
    in_degree: dict[str, int] = {tid: 0 for tid in unique_ids}
    seen_ids: set[str] = set()

    for task in tasks:
        if task.id in seen_ids:
            continue
        seen_ids.add(task.id)
        for dep in dict.fromkeys(task.depends_on):
            if dep in unique_ids and dep != task.id:
                dependents[dep].append(task.id)
                in_degree[task.id] += 1

    queue: deque[str] = deque(
        tid for tid, deg in in_degree.items() if deg == 0
    )
    visited: set[str] = set()
    while queue:
        curr = queue.popleft()
        visited.add(curr)
        for nxt in dependents[curr]:
            in_degree[nxt] -= 1
            if in_degree[nxt] == 0:
                queue.append(nxt)

    remaining = {tid for tid in unique_ids if tid not in visited}
    if not remaining:
        return []

    # Prune downstream tasks that only depend on a cycle so only cycle participants remain.
    out_degree = {
        tid: sum(1 for nxt in dependents[tid] if nxt in remaining)
        for tid in remaining
    }
    reverse_deps: dict[str, list[str]] = {tid: [] for tid in remaining}
    for src in remaining:
        for dst in dependents[src]:
            if dst in remaining:
                reverse_deps[dst].append(src)

    sink_queue = deque(tid for tid, deg in out_degree.items() if deg == 0)
    while sink_queue:
        curr = sink_queue.popleft()
        remaining.discard(curr)
        for prev in reverse_deps[curr]:
            if prev in remaining:
                out_degree[prev] -= 1
                if out_degree[prev] == 0:
                    sink_queue.append(prev)

    return sorted(remaining)


def validate_plan(
    plan_input: PlanInput | dict[str, Any],
    frozen: frozenset[str] = frozenset(),
) -> list[str]:
    """Validate a plan against all structural, graph, and zone rules."""
    if isinstance(plan_input, dict):
        try:
            parsed = PlanInput.model_validate(plan_input)
        except ValidationError as exc:
            return format_pydantic_errors(exc, plan_input)
    else:
        parsed = plan_input

    errors: list[str] = []
    tasks = parsed.tasks

    seen_ids: set[str] = set()
    for task in tasks:
        if task.id in seen_ids:
            errors.append(f"{task.id}: duplicate task id")
        else:
            seen_ids.add(task.id)

    for task in tasks:
        for dep in task.depends_on:
            if dep == task.id:
                errors.append(f"{task.id}: cannot depend on itself")
            elif dep not in seen_ids:
                errors.append(f"{task.id}: unknown dependency '{dep}'")

    cycle_ids = _find_cycle_ids(tasks, seen_ids)
    if cycle_ids:
        errors.append(
            f"{cycle_ids[0]}: dependency cycle involving {', '.join(cycle_ids)}"
        )

    for task in tasks:
        for zone in task.zone:
            errors.extend(_validate_zone_entry(task.id, zone))

    for idx, task_a in enumerate(tasks):
        for task_b in tasks[idx + 1 :]:
            if task_a.id == task_b.id:
                continue
            if task_a.id in frozen or task_b.id in frozen:
                continue
            for za in task_a.zone:
                for zb in task_b.zone:
                    if za and zb and (za == zb or za.startswith(zb) or zb.startswith(za)):
                        errors.append(
                            f"{task_a.id}: zone '{za}' overlaps with {task_b.id} zone '{zb}'"
                        )

    return errors
