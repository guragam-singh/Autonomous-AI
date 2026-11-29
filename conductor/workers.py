from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from conductor.checks import check_zone
from conductor.config import get_sim_delay
from conductor.gitops import ensure_inside
from conductor.planner import get_plan
from conductor.stop import get_stop_state

_VALID_SCENARIOS = {
    "clean",
    "test_failure",
    "scope_violation",
    "secret_leak",
    "ask_question",
    "rate_limit",
}

_T1_API_TASKS_CLEAN = '''"""In-memory task store for the Task Tracker demo."""
from dataclasses import dataclass


@dataclass
class Task:
    id: int
    title: str
    done: bool = False


class TaskStore:
    def __init__(self) -> None:
        self._tasks: list[Task] = []
        self._next_id = 1

    def create(self, title: str) -> Task:
        title = title.strip()
        if not title:
            raise ValueError("title must not be empty")
        task = Task(id=self._next_id, title=title)
        self._next_id += 1
        self._tasks.append(task)
        return task

    def list_tasks(self) -> list[Task]:
        return list(self._tasks)
'''

_T1_API_TASKS_BUGGY = '''"""In-memory task store for the Task Tracker demo."""
from dataclasses import dataclass


@dataclass
class Task:
    id: int
    title: str
    done: bool = False


class TaskStore:
    def __init__(self) -> None:
        self._tasks: list[Task] = []
        self._next_id = 1

    def create(self, title: str) -> Task:
        title = title.strip()
        if not title:
            raise ValueError("title must not be empty")
        task = Task(id=self._next_id, title=title)
        self._next_id += 1
        self._tasks.append(task)
        return task

    def list_tasks(self) -> list[Task]:
        return list(reversed(self._tasks))
'''

_T1_API_TEST_TASKS = '''import pytest

from api.tasks import TaskStore


def test_create_assigns_incrementing_ids():
    store = TaskStore()
    assert store.create("first").id == 1
    assert store.create("second").id == 2


def test_list_returns_tasks_in_creation_order():
    store = TaskStore()
    store.create("first")
    store.create("second")
    assert [t.title for t in store.list_tasks()] == ["first", "second"]


def test_empty_title_is_rejected():
    store = TaskStore()
    with pytest.raises(ValueError):
        store.create("   ")
'''

_T2_WEB_INDEX = '''<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Task Tracker</title>
</head>
<body>
  <h1>Task Tracker</h1>
  <ul id="tasks"></ul>
  <script>
    fetch("/api/tasks")
      .then((r) => r.json())
      .then((tasks) => {
        const list = document.getElementById("tasks");
        for (const t of tasks) {
          const li = document.createElement("li");
          li.textContent = t.title;
          list.appendChild(li);
        }
      });
  </script>
</body>
</html>
'''

_T3_DOCS_README = '''# Task Tracker (demo app)

A tiny demo app produced by Conductor's mock workers.

## Run the tests

    python -m pytest -q -c pytest.ini
'''


@dataclass
class Job:
    run_id: str
    task_id: str
    title: str
    worktree: Path
    contract_path: Path
    attempt: int
    failure: str | None
    timeout: float
    spec: str = ""
    zone: list[str] = field(default_factory=list)
    tier: str = "standard"


@dataclass
class WorkerResult:
    status: str
    message: str
    output_tail: str = ""
    log: str | None = None
    tier: str | None = None
    model: str | None = None


class WorkerAdapter(Protocol):
    name: str

    async def run(self, job: Job) -> WorkerResult: ...


def write_worktree_file(worktree: Path, rel_path: str, content: str) -> Path:
    """Write content with LF endings inside worktree, rejecting path escapes."""
    target = ensure_inside(worktree / rel_path, worktree)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content.encode("utf-8"))
    return target


def _generic_mock_file(task_id: str, zone: list[str] | None) -> dict[str, str]:
    if not zone:
        return {}
    return {f"{zone[0]}mock_{task_id}.txt": f"Mock output for {task_id}\n"}


def mock_files(
    task_id: str,
    attempt: int,
    scenario: str,
    zone: list[str] | None = None,
) -> dict[str, str]:
    """Return relative-path -> content map for the mock worker and fake agent."""
    if scenario not in _VALID_SCENARIOS:
        raise ValueError(f"Unknown scenario: {scenario!r}")

    if scenario == "ask_question" and task_id == "T1" and attempt == 1:
        return {
            ".hub/runtime/T1-question.md": (
                "Which Python version should the API target?\n"
            )
        }

    if task_id == "T1":
        use_buggy = scenario == "test_failure" and attempt == 1
        fixed: dict[str, str] = {
            "api/__init__.py": "",
            "api/tasks.py": (
                _T1_API_TASKS_BUGGY if use_buggy else _T1_API_TASKS_CLEAN
            ),
            "api/test_tasks.py": _T1_API_TEST_TASKS,
        }
        if scenario == "secret_leak" and attempt == 1:
            fake_key = "AI" + "za" + "S" + "y" + "D" + "x" * 32
            fixed["api/config.py"] = f'API_KEY = "{fake_key}"\n'
        if zone is not None and check_zone(list(fixed.keys()), zone):
            return _generic_mock_file(task_id, zone)
        return fixed

    if task_id == "T2":
        if zone is not None and check_zone(["web/index.html"], zone):
            return _generic_mock_file(task_id, zone)
        fixed = {"web/index.html": _T2_WEB_INDEX}
        if scenario == "scope_violation" and attempt == 1:
            fixed["api/tasks.py"] = (
                _T1_API_TASKS_CLEAN + "\n# modified by T2\n"
            )
        return fixed

    if task_id == "T3":
        fixed = {"docs/README.md": _T3_DOCS_README}
        if zone is not None and check_zone(list(fixed.keys()), zone):
            return _generic_mock_file(task_id, zone)
        return fixed

    return _generic_mock_file(task_id, zone)


def _task_zones_for_job(job: Job) -> list[str]:
    if job.zone:
        return list(job.zone)

    try:
        plan = get_plan(job.run_id)
        for task in plan.tasks:
            if task.id == job.task_id:
                return list(task.zone)
    except (LookupError, ValueError):
        pass

    if job.contract_path.is_file():
        zones: list[str] = []
        in_zone_section = False
        for raw_line in job.contract_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if line == "## You may change ONLY these paths":
                in_zone_section = True
                continue
            if line.startswith("## "):
                in_zone_section = False
                continue
            if in_zone_section and line.startswith("- "):
                zones.append(line[2:].strip())
        return zones

    return []


class MockWorker:
    """Deterministic scripted worker for testing (no AI)."""

    name: str = "mock"

    def __init__(self, scenario: str = "clean") -> None:
        if scenario not in _VALID_SCENARIOS:
            raise ValueError(f"Unknown scenario: {scenario!r}")
        self.scenario = scenario

    async def run(self, job: Job) -> WorkerResult:
        remaining = get_sim_delay()
        if get_stop_state()["stop_requested"]:
            return WorkerResult("error", "stop requested")
        while remaining > 0:
            step = min(0.05, remaining)
            await asyncio.sleep(step)
            remaining -= step
            if get_stop_state()["stop_requested"]:
                return WorkerResult("error", "stop requested")

        if self.scenario == "rate_limit" and job.task_id == "T1" and job.attempt == 1:
            return WorkerResult("rate_limited", "429 mock rate limit")

        zones = _task_zones_for_job(job)
        zone_arg: list[str] | None = zones if zones else (
            None if job.task_id in ("T1", "T2", "T3") else []
        )
        effective_attempt = job.attempt
        if self.scenario == "ask_question" and job.failure:
            effective_attempt = max(2, job.attempt + 1)
        files = mock_files(job.task_id, effective_attempt, self.scenario, zone_arg)
        for rel_path, content in files.items():
            write_worktree_file(job.worktree, rel_path, content)

        return WorkerResult("ok", "mock work written")
