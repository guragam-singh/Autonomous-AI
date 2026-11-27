from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from conductor.checks import check_zone
from conductor.config import get_sim_delay
from conductor.gitops import ensure_inside
from conductor.planner import get_plan
from conductor.stop import get_stop_state

_VALID_SCENARIOS = {"clean", "test_failure", "scope_violation"}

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


@dataclass
class WorkerResult:
    status: str
    message: str


class WorkerAdapter(Protocol):
    name: str

    async def run(self, job: Job) -> WorkerResult: ...


def write_worktree_file(worktree: Path, rel_path: str, content: str) -> Path:
    """Write content with LF endings inside worktree, rejecting path escapes."""
    target = ensure_inside(worktree / rel_path, worktree)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content.encode("utf-8"))
    return target


def _append_worktree_line(worktree: Path, rel_path: str, line: str) -> Path:
    target = ensure_inside(worktree / rel_path, worktree)
    target.parent.mkdir(parents=True, exist_ok=True)
    existing = target.read_text(encoding="utf-8") if target.exists() else ""
    if existing and not existing.endswith("\n"):
        existing += "\n"
    target.write_bytes((existing + line + "\n").encode("utf-8"))
    return target


def _task_zones_for_job(job: Job) -> list[str]:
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
    """Deterministic scripted worker for Batch 3 testing (no AI)."""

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

        if job.task_id == "T1":
            write_worktree_file(job.worktree, "api/__init__.py", "")
            use_buggy = self.scenario == "test_failure" and job.attempt == 1
            write_worktree_file(
                job.worktree,
                "api/tasks.py",
                _T1_API_TASKS_BUGGY if use_buggy else _T1_API_TASKS_CLEAN,
            )
            write_worktree_file(
                job.worktree, "api/test_tasks.py", _T1_API_TEST_TASKS
            )
        elif job.task_id == "T2":
            write_worktree_file(job.worktree, "web/index.html", _T2_WEB_INDEX)
            if self.scenario == "scope_violation" and job.attempt == 1:
                _append_worktree_line(
                    job.worktree, "api/tasks.py", "# modified by T2"
                )
        elif job.task_id == "T3":
            write_worktree_file(job.worktree, "docs/README.md", _T3_DOCS_README)
        else:
            rel_path = f"docs/{job.task_id}.md"
            ensure_inside(job.worktree / rel_path, job.worktree)
            zones = _task_zones_for_job(job)
            if zones and not check_zone([rel_path], zones):
                write_worktree_file(
                    job.worktree,
                    rel_path,
                    f"Mock output for {job.task_id}\n",
                )

        return WorkerResult("ok", "mock work written")
