from __future__ import annotations

import asyncio
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import conductor.config as config
from conductor.engine import execute_plan
from conductor.planner import create_plan, get_plan
from conductor.report import get_report, report_path
from conductor.runs import create_run, get_run
from conductor.sandbox import (
    get_good_sha,
    integration_worktree,
    repo_dir,
    sandbox_json_path,
    worktrees_dir,
)
from conductor.stop import clear_stop, request_stop
from conductor.tasks import TaskState
from conductor.trace import read_records, verify_trace
from conductor.workers import Job, MockWorker, WorkerResult, write_worktree_file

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


class AlwaysBuggyWorker:
    name: str = "mock"

    async def run(self, job: Job) -> WorkerResult:
        await MockWorker("test_failure").run(
            Job(
                run_id=job.run_id,
                task_id=job.task_id,
                title=job.title,
                worktree=job.worktree,
                contract_path=job.contract_path,
                attempt=1,
                failure=job.failure,
                timeout=job.timeout,
            )
        )
        return WorkerResult("ok", "wrote buggy attempt")


@requires_git
def test_engine_clean_run() -> None:
    run = create_run("Clean demo", "Build task tracker")
    run_id = run["id"]
    create_plan(run_id, None)

    asyncio.run(execute_plan(run_id, MockWorker("clean"), "clean"))

    final_run = get_run(run_id)
    assert final_run["status"] == "completed"
    final_plan = get_plan(run_id)
    assert all(t.status == TaskState.MERGED for t in final_plan.tasks)

    repo = repo_dir(run_id)
    integ_files = subprocess.check_output(
        ["git", "ls-tree", "-r", "--name-only", "integration"],
        cwd=repo,
        text=True,
    ).splitlines()
    assert "api/tasks.py" in integ_files
    assert "web/index.html" in integ_files
    assert "docs/README.md" in integ_files

    main_files = subprocess.check_output(
        ["git", "ls-tree", "-r", "--name-only", "main"],
        cwd=repo,
        text=True,
    ).splitlines()
    assert "api/tasks.py" not in main_files
    assert "web/index.html" not in main_files
    assert "docs/README.md" not in main_files

    assert report_path(run_id).is_file()
    report_text = get_report(run_id)
    assert "Result: completed" in report_text
    assert verify_trace(run_id)["valid"] is True

    records = read_records(run_id)
    t1_merged_seq = next(
        r["seq"]
        for r in records
        if r["type"] == "task_merged" and r["data"]["task_id"] == "T1"
    )
    t2_attempt_seq = next(
        r["seq"]
        for r in records
        if r["type"] == "task_attempt_started" and r["data"]["task_id"] == "T2"
    )
    assert t1_merged_seq < t2_attempt_seq


@requires_git
def test_engine_test_failure_recovers_on_second_attempt() -> None:
    run = create_run("Test failure demo", "Fix bug on retry")
    run_id = run["id"]
    create_plan(run_id, None)

    asyncio.run(execute_plan(run_id, MockWorker("test_failure"), "test_failure"))

    assert get_run(run_id)["status"] == "completed"
    plan = get_plan(run_id)
    t1 = next(t for t in plan.tasks if t.id == "T1")
    assert t1.attempts == 2

    records = read_records(run_id)
    types = [
        (r["type"], r["data"].get("passed"))
        for r in records
        if r["type"] in ("tests_finished", "merge_rolled_back")
    ]
    assert ("tests_finished", False) in types
    assert ("merge_rolled_back", None) in types
    assert ("tests_finished", True) in types
    idx_fail = types.index(("tests_finished", False))
    idx_rollback = types.index(("merge_rolled_back", None))
    idx_pass = types.index(("tests_finished", True))
    assert idx_fail < idx_rollback < idx_pass

    integ = integration_worktree(run_id)
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-c", "pytest.ini"],
        cwd=integ,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0


@requires_git
def test_engine_scope_violation_recovers_on_second_attempt() -> None:
    run = create_run("Scope violation demo", "Enforce file zones")
    run_id = run["id"]
    create_plan(run_id, None)

    asyncio.run(
        execute_plan(run_id, MockWorker("scope_violation"), "scope_violation")
    )

    assert get_run(run_id)["status"] == "completed"
    plan = get_plan(run_id)
    t2 = next(t for t in plan.tasks if t.id == "T2")
    assert t2.attempts == 2

    records = read_records(run_id)
    zone_events = [
        r["data"]
        for r in records
        if r["type"] == "zone_check" and r["data"]["task_id"] == "T2"
    ]
    assert zone_events[0]["ok"] is False
    assert "api/tasks.py" in zone_events[0]["violations"]
    assert zone_events[1]["ok"] is True

    integ_api = (integration_worktree(run_id) / "api" / "tasks.py").read_text(
        encoding="utf-8"
    )
    assert "# modified by T2" not in integ_api


@requires_git
def test_engine_attempt_exhaustion_fails_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(config, "MAX_ATTEMPTS", 2)
    run = create_run("Exhaustion demo", "Fail after max attempts")
    run_id = run["id"]
    create_plan(run_id, None)

    asyncio.run(execute_plan(run_id, AlwaysBuggyWorker(), "test_failure"))

    assert get_run(run_id)["status"] == "failed"
    plan = get_plan(run_id)
    by_id = {t.id: t for t in plan.tasks}
    assert by_id["T1"].status == TaskState.FAILED
    assert by_id["T1"].attempts == 2
    assert by_id["T2"].status == TaskState.PLANNED
    assert by_id["T3"].status == TaskState.PLANNED

    records = read_records(run_id)
    assert any(r["type"] == "execution_failed" for r in records)
    assert "Result: failed" in get_report(run_id)


@requires_git
def test_engine_stop_mid_run_and_resume(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CONDUCTOR_SIM_DELAY", "0.3")
    run = create_run("Stop mid-run", "Stop safely")
    run_id = run["id"]
    create_plan(run_id, None)

    async def _run_and_stop() -> None:
        task = asyncio.create_task(
            execute_plan(run_id, MockWorker("clean"), "clean")
        )
        await asyncio.sleep(0.1)
        request_stop("test")
        await task

    asyncio.run(_run_and_stop())

    assert get_run(run_id)["status"] == "stopped"
    plan = get_plan(run_id)
    assert all(t.status == TaskState.PLANNED for t in plan.tasks)
    assert not any(t.status == TaskState.MERGED for t in plan.tasks)

    integ_head = subprocess.check_output(
        ["git", "rev-parse", "HEAD"],
        cwd=integration_worktree(run_id),
        text=True,
    ).strip()
    assert integ_head == get_good_sha(run_id)
    assert verify_trace(run_id)["valid"] is True

    clear_stop()
    monkeypatch.setenv("CONDUCTOR_SIM_DELAY", "0.01")
    asyncio.run(execute_plan(run_id, MockWorker("clean"), "clean"))

    assert get_run(run_id)["status"] == "completed"
    assert all(t.status == TaskState.MERGED for t in get_plan(run_id).tasks)
    assert verify_trace(run_id)["valid"] is True


@requires_git
def test_replan_clears_sandbox_and_report() -> None:
    run = create_run("Replan demo", "Replan cleans up")
    run_id = run["id"]
    create_plan(run_id, None)

    asyncio.run(execute_plan(run_id, MockWorker("clean"), "clean"))
    assert repo_dir(run_id).exists()
    assert report_path(run_id).is_file()

    new_plan = create_plan(run_id, None)
    assert new_plan.version == 2
    assert get_run(run_id)["status"] == "planned"
    assert not repo_dir(run_id).exists()
    assert not worktrees_dir(run_id).exists()
    assert not sandbox_json_path(run_id).exists()
    assert not report_path(run_id).exists()
