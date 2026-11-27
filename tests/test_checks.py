from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

import pytest

from conductor.checks import check_zone, run_tests
from conductor.planner import create_plan
from conductor.runs import create_run
from conductor.sandbox import ensure_sandbox, ensure_task_worktree
from conductor.stop import clear_stop
from conductor.workers import Job, MockWorker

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


def test_check_zone_rules() -> None:
    zone = ["api/"]
    assert check_zone(["api/tasks.py", "api\\sub\\x.py", "./api/a.py"], zone) == []
    assert check_zone(["web/index.html"], zone) == ["web/index.html"]
    assert check_zone([".hub/contracts/T1.md"], zone) == [".hub/contracts/T1.md"]
    assert check_zone([".git/config"], zone) == [".git/config"]
    assert check_zone(["api/../secret.py"], zone) == ["api/../secret.py"]
    assert check_zone(["/abs/path.py"], zone) == ["/abs/path.py"]


@requires_git
def test_run_tests_passes_and_fails_in_worktree() -> None:
    run = create_run("Checks test", "Spec")
    run_id = run["id"]
    plan = create_plan(run_id, None)
    asyncio.run(ensure_sandbox(run_id, plan))
    wt = asyncio.run(ensure_task_worktree(run_id, "T1"))

    buggy_worker = MockWorker("test_failure")
    job_fail = Job(
        run_id=run_id,
        task_id="T1",
        title="Backend API",
        worktree=wt,
        contract_path=wt / ".hub" / "contracts" / "T1.md",
        attempt=1,
        failure=None,
        timeout=10.0,
    )
    asyncio.run(buggy_worker.run(job_fail))
    fail_res = asyncio.run(run_tests(run_id, wt))
    assert fail_res.passed is False
    assert fail_res.exit_code != 0

    clean_worker = MockWorker("clean")
    job_pass = Job(
        run_id=run_id,
        task_id="T1",
        title="Backend API",
        worktree=wt,
        contract_path=wt / ".hub" / "contracts" / "T1.md",
        attempt=2,
        failure=None,
        timeout=10.0,
    )
    asyncio.run(clean_worker.run(job_pass))
    pass_res = asyncio.run(run_tests(run_id, wt))
    assert pass_res.passed is True
    assert pass_res.exit_code == 0
