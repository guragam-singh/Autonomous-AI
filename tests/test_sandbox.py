from __future__ import annotations

import asyncio
import shutil
import subprocess
from pathlib import Path

import pytest

from conductor.planner import create_plan, get_plan
from conductor.runs import create_run
from conductor.sandbox import (
    ensure_sandbox,
    ensure_task_worktree,
    get_base_sha,
    remove_sandbox,
    repo_dir,
    run_dir,
    sandbox_json_path,
    worktrees_dir,
)
from conductor.stop import clear_stop
from conductor.trace import read_records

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


@requires_git
def test_sandbox_lifecycle(tmp_path: Path) -> None:
    run = create_run("Sandbox test", "Build demo app")
    run_id = run["id"]
    plan = create_plan(run_id, None)

    asyncio.run(ensure_sandbox(run_id, plan))

    repo = repo_dir(run_id)
    branches = subprocess.check_output(
        ["git", "branch", "--list", "--format=%(refname:short)"],
        cwd=repo,
        text=True,
    ).splitlines()
    assert "main" in branches
    assert "integration" in branches

    main_files = subprocess.check_output(
        ["git", "ls-tree", "-r", "--name-only", "main"],
        cwd=repo,
        text=True,
    ).splitlines()
    assert ".hub/contracts/T1.md" in main_files
    gitignore_text = (repo / ".gitignore").read_text(encoding="utf-8")
    assert ".hub/runtime/" in gitignore_text

    wt_t1 = asyncio.run(ensure_task_worktree(run_id, "T1"))
    assert wt_t1.exists()
    wt_branch = subprocess.check_output(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
        cwd=wt_t1,
        text=True,
    ).strip()
    assert wt_branch == "agent/T1"
    assert get_base_sha(run_id, "T1")

    records_before = len(read_records(run_id))
    asyncio.run(ensure_sandbox(run_id, get_plan(run_id)))
    assert len(read_records(run_id)) == records_before

    remove_sandbox(run_id)
    assert not repo.exists()
    assert not worktrees_dir(run_id).exists()
    assert not sandbox_json_path(run_id).exists()
    assert (run_dir(run_id) / "state.json").is_file()
    assert (run_dir(run_id) / "trace.jsonl").is_file()
