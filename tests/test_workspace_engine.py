from __future__ import annotations

import asyncio
import shutil
import subprocess
from pathlib import Path

import pytest

import conductor.workspace as workspace
from conductor.config import get_runs_dir
from conductor.engine import execute_plan
from conductor.planner import create_plan
from conductor.policy import grant_approval
from conductor.report import get_report
from conductor.runs import create_run, get_run
from conductor.sandbox import integration_worktree, remove_sandbox, sandbox_json_path
from conductor.stop import clear_stop
from conductor.trace import read_records
from conductor.workers import MockWorker

requires_git = pytest.mark.skipif(
    shutil.which("git") is None,
    reason="git not installed",
)


@pytest.fixture(autouse=True)
def _env_setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONDUCTOR_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CONDUCTOR_SIM_DELAY", "0.01")
    clear_stop()


@requires_git
def test_execute_plan_in_custom_workspace_and_cleanup(tmp_path: Path) -> None:
    parent = tmp_path / "user_projects"
    parent.mkdir()

    run = create_run("Custom Workspace App", "Create widget", parent_dir=str(parent))
    run_id = run["id"]
    ws = workspace.get_workspace(run_id)
    assert ws == parent.resolve() / "custom-workspace-app"

    plan = create_plan(run_id, None)
    grant_approval(run_id, "plan", plan.version, "user")

    asyncio.run(execute_plan(run_id, MockWorker("clean"), "clean"))

    updated = get_run(run_id)
    assert updated["status"] == "completed"
    assert workspace.marker_ok(run_id) is True
    assert workspace.repo_dir(run_id).is_dir()
    assert (integration_worktree(run_id) / "api" / "tasks.py").exists()
    assert not (get_runs_dir() / run_id / "repo").exists()

    integ_files = subprocess.check_output(
        ["git", "ls-tree", "-r", "--name-only", "integration"],
        cwd=workspace.repo_dir(run_id),
        text=True,
    ).splitlines()
    assert "api/tasks.py" in integ_files

    report_md = get_report(run_id)
    assert f"Project folder: {workspace.repo_dir(run_id)}" in report_md

    remove_sandbox(run_id)
    assert not workspace.repo_dir(run_id).exists()
    assert not sandbox_json_path(run_id).exists()
    assert (get_runs_dir() / run_id / "report.md").exists()


@requires_git
def test_execute_plan_blocks_non_empty_custom_workspace(tmp_path: Path) -> None:
    parent = tmp_path / "user_projects"
    parent.mkdir()

    run = create_run("Blocked App", "Create widget", parent_dir=str(parent))
    run_id = run["id"]
    ws = workspace.get_workspace(run_id)
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "existing.txt").write_text("do not overwrite", encoding="utf-8")

    plan = create_plan(run_id, None)
    grant_approval(run_id, "plan", plan.version, "user")

    asyncio.run(execute_plan(run_id, MockWorker("clean"), "clean"))

    assert get_run(run_id)["status"] == "planned"
    records = read_records(run_id)
    violations = [r for r in records if r["type"] == "policy_violation"]
    assert any(v["data"].get("rule") == "workspace" for v in violations)
    assert not sandbox_json_path(run_id).exists()
