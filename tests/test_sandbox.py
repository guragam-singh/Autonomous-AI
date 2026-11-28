from __future__ import annotations

import asyncio
import shutil
import subprocess
from pathlib import Path

import pytest

from conductor.adapters import clear_agent_cache
from conductor.keys import reset_state
from conductor.plan import Task, TaskInput
from conductor.planner import create_plan, get_plan
from conductor.runs import create_run
from conductor.sandbox import (
    add_task_contracts,
    ensure_sandbox,
    ensure_task_worktree,
    get_base_sha,
    get_good_sha,
    remove_sandbox,
    repo_dir,
    run_dir,
    sandbox_json_path,
    worktrees_dir,
)
from conductor.stop import clear_stop
from conductor.tasks import TaskState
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
    clear_agent_cache()
    reset_state()
    yield
    clear_stop()
    clear_agent_cache()
    reset_state()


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
    pytest_ini_text = (repo / "pytest.ini").read_text(encoding="utf-8")
    assert "norecursedirs = .hub .git node_modules venv .venv" in pytest_ini_text
    assert "testpaths = api" not in pytest_ini_text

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


@requires_git
def test_add_task_contracts_commits_on_integration_only() -> None:
    run = create_run("Contracts test", "Spec")
    run_id = run["id"]
    plan = create_plan(run_id, None)
    asyncio.run(ensure_sandbox(run_id, plan))

    repo = repo_dir(run_id)
    main_before = subprocess.check_output(
        ["git", "rev-parse", "main"], cwd=repo, text=True
    ).strip()
    good_before = get_good_sha(run_id)

    t4 = Task(
        **TaskInput(
            id="T4",
            title="New feature",
            role="backend",
            depends_on=["T3"],
            zone=["api/"],
            definition_of_done=["Works"],
        ).model_dump(),
        status=TaskState.PLANNED,
    )
    plan.tasks.append(t4)
    plan.version = 2
    asyncio.run(add_task_contracts(run_id, plan, ["T4"]))

    main_after = subprocess.check_output(
        ["git", "rev-parse", "main"], cwd=repo, text=True
    ).strip()
    assert main_after == main_before
    good_after = get_good_sha(run_id)
    assert good_after != good_before

    contract_content = subprocess.check_output(
        ["git", "show", "integration:.hub/contracts/T4.md"],
        cwd=repo,
        text=True,
    )
    assert "New feature" in contract_content
