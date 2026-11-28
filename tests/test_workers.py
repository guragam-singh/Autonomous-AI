from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

import pytest

from conductor.planner import create_plan
from conductor.runs import create_run
from conductor.sandbox import ensure_sandbox, ensure_task_worktree
from conductor.stop import clear_stop
from conductor.workers import Job, MockWorker, mock_files, write_worktree_file

requires_git = pytest.mark.skipif(
    shutil.which("git") is None,
    reason="git not installed",
)


@pytest.fixture(autouse=True)
def _env_setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONDUCTOR_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("CONDUCTOR_SIM_DELAY", "0.01")
    clear_stop()
    yield
    clear_stop()


def _job(run_id: str, task_id: str, wt: Path, attempt: int = 1) -> Job:
    return Job(
        run_id=run_id,
        task_id=task_id,
        title=f"Task {task_id}",
        worktree=wt,
        contract_path=wt / ".hub" / "contracts" / f"{task_id}.md",
        attempt=attempt,
        failure=None,
        timeout=10.0,
    )


def test_mock_worker_clean_writes_expected_files(tmp_path: Path) -> None:
    wt = tmp_path / "wt"
    wt.mkdir()
    worker = MockWorker("clean")

    res1 = asyncio.run(worker.run(_job("run_20261128-000000_0001", "T1", wt)))
    assert res1.status == "ok"
    assert (wt / "api" / "__init__.py").is_file()
    assert (wt / "api" / "tasks.py").is_file()
    assert (wt / "api" / "test_tasks.py").is_file()
    assert "return list(self._tasks)" in (wt / "api" / "tasks.py").read_text(
        encoding="utf-8"
    )

    res2 = asyncio.run(worker.run(_job("run_20261128-000000_0001", "T2", wt)))
    assert res2.status == "ok"
    assert (wt / "web" / "index.html").is_file()

    res3 = asyncio.run(worker.run(_job("run_20261128-000000_0001", "T3", wt)))
    assert res3.status == "ok"
    assert (wt / "docs" / "README.md").is_file()


def test_mock_worker_test_failure_attempts(tmp_path: Path) -> None:
    wt = tmp_path / "wt"
    wt.mkdir()
    worker = MockWorker("test_failure")

    asyncio.run(worker.run(_job("run_20261128-000000_0001", "T1", wt, attempt=1)))
    assert "reversed(self._tasks)" in (wt / "api" / "tasks.py").read_text(
        encoding="utf-8"
    )

    asyncio.run(worker.run(_job("run_20261128-000000_0001", "T1", wt, attempt=2)))
    assert "return list(self._tasks)" in (wt / "api" / "tasks.py").read_text(
        encoding="utf-8"
    )


def test_mock_worker_scope_violation_t2(tmp_path: Path) -> None:
    wt = tmp_path / "wt"
    wt.mkdir()
    worker = MockWorker("scope_violation")

    asyncio.run(worker.run(_job("run_20261128-000000_0001", "T2", wt, attempt=1)))
    assert "# modified by T2" in (wt / "api" / "tasks.py").read_text(
        encoding="utf-8"
    )


def test_write_escaping_worktree_raises_value_error(tmp_path: Path) -> None:
    wt = tmp_path / "wt"
    wt.mkdir()
    with pytest.raises(ValueError):
        write_worktree_file(wt, "../outside.txt", "nope")


@requires_git
def test_mock_worker_other_task_id_respects_zone() -> None:
    run = create_run("Other task", "Spec")
    run_id = run["id"]
    plan = create_plan(
        run_id,
        {
            "tasks": [
                {
                    "id": "T4",
                    "title": "Extra docs",
                    "role": "docs",
                    "depends_on": [],
                    "zone": ["docs/"],
                    "definition_of_done": ["Doc written"],
                },
                {
                    "id": "T5",
                    "title": "Other dir",
                    "role": "web",
                    "depends_on": [],
                    "zone": ["web/"],
                    "definition_of_done": ["Web written"],
                },
            ]
        },
    )
    asyncio.run(ensure_sandbox(run_id, plan))
    wt4 = asyncio.run(ensure_task_worktree(run_id, "T4"))
    wt5 = asyncio.run(ensure_task_worktree(run_id, "T5"))

    worker = MockWorker("clean")
    asyncio.run(worker.run(_job(run_id, "T4", wt4)))
    asyncio.run(worker.run(_job(run_id, "T5", wt5)))

    assert (wt4 / "docs" / "mock_T4.txt").read_text(encoding="utf-8").strip() == "Mock output for T4"
    assert (wt5 / "web" / "mock_T5.txt").read_text(encoding="utf-8").strip() == "Mock output for T5"


def test_mock_files_zone_matching_and_new_scenarios(tmp_path: Path) -> None:
    fixed = mock_files("T1", 1, "clean", ["api/"])
    assert "api/tasks.py" in fixed

    generic = mock_files("T1", 1, "clean", ["backend/"])
    assert generic == {"backend/mock_T1.txt": "Mock output for T1\n"}

    q_files = mock_files("T1", 1, "ask_question", ["api/"])
    assert list(q_files.keys()) == [".hub/runtime/T1-question.md"]

    wt = tmp_path / "wt_rl"
    wt.mkdir()
    rl_worker = MockWorker("rate_limit")
    rl_res = asyncio.run(rl_worker.run(_job("run_20261128-000000_0001", "T1", wt, attempt=1)))
    assert rl_res.status == "rate_limited"
    ok_res = asyncio.run(rl_worker.run(_job("run_20261128-000000_0001", "T1", wt, attempt=2)))
    assert ok_res.status == "ok"
    assert (wt / "api" / "tasks.py").is_file()


def test_mock_files_secret_leak_scenario() -> None:
    files_1 = mock_files("T1", 1, "secret_leak")
    assert "api/config.py" in files_1
    files_2 = mock_files("T1", 2, "secret_leak")
    assert "api/config.py" not in files_2
