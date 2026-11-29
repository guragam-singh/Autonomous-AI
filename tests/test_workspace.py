from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
from pathlib import Path

import pytest

import conductor.workspace as workspace
from conductor.config import get_runs_dir
from conductor.planner import create_plan
from conductor.policy import PolicyViolation
from conductor.runs import create_run, get_run, update_status
from conductor.sandbox import ensure_sandbox, remove_sandbox, sandbox_json_path
from conductor.settings import update_settings
from conductor.stop import clear_stop

requires_git = pytest.mark.skipif(
    shutil.which("git") is None,
    reason="git not installed",
)


@pytest.fixture(autouse=True)
def _env_setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONDUCTOR_DATA_DIR", str(tmp_path / "data"))
    clear_stop()


def test_slugify_rules() -> None:
    assert workspace.slugify("Hello World App!") == "hello-world-app"
    assert workspace.slugify("   ---   ") == "project"
    long_title = "a" * 35 + " " + "b" * 20
    slug = workspace.slugify(long_title)
    assert len(slug) <= 40
    assert not slug.endswith("-")


def test_validate_parent_rejects_unsafe_paths(tmp_path: Path) -> None:
    missing = tmp_path / "missing"
    with pytest.raises(workspace.WorkspaceError):
        workspace.validate_parent(str(missing))

    a_file = tmp_path / "file.txt"
    a_file.write_text("hi", encoding="utf-8")
    with pytest.raises(workspace.WorkspaceError):
        workspace.validate_parent(str(a_file))

    with pytest.raises(workspace.WorkspaceError):
        workspace.validate_parent("relative/path")

    with pytest.raises(workspace.WorkspaceError):
        workspace.validate_parent(str(workspace.REPO_ROOT))

    with pytest.raises(workspace.WorkspaceError):
        workspace.validate_parent(str(workspace.REPO_ROOT / "conductor"))

    root_anchor = Path(tmp_path.resolve().anchor)
    with pytest.raises(workspace.WorkspaceError):
        workspace.validate_parent(str(root_anchor))

    if os.name == "nt":
        with pytest.raises(workspace.WorkspaceError):
            workspace.validate_parent(r"\\server\share\dir")
        sys_root = os.environ.get("SystemRoot", "")
        if sys_root:
            with pytest.raises(workspace.WorkspaceError):
                workspace.validate_parent(sys_root)

    git_repo = tmp_path / "existing-repo"
    nested = git_repo / "sub"
    nested.mkdir(parents=True)
    (git_repo / ".git").mkdir()
    with pytest.raises(workspace.WorkspaceError, match="existing git"):
        workspace.validate_parent(str(nested))

    clean_parent = tmp_path / "projects"
    clean_parent.mkdir()
    assert workspace.validate_parent(str(clean_parent)) == clean_parent.resolve()


def test_plan_project_folder_suffixes_and_reuse(tmp_path: Path) -> None:
    parent = tmp_path / "projects"
    parent.mkdir()

    first = workspace.plan_project_folder(str(parent), "Demo App")
    assert first == parent.resolve() / "demo-app"

    (first / "notes.txt").parent.mkdir(parents=True, exist_ok=True)
    (first / "notes.txt").write_text("busy", encoding="utf-8")
    second = workspace.plan_project_folder(str(parent), "Demo App")
    assert second == parent.resolve() / "demo-app-2"

    # Directory containing only matching marker is reusable
    (second).mkdir(parents=True, exist_ok=True)
    (second / ".conductor-workspace").write_text("run_20260101-000000_abcd\n", encoding="utf-8")
    reused = workspace.plan_project_folder(
        str(parent), "Demo App", run_id="run_20260101-000000_abcd"
    )
    assert reused == second

    for idx in range(2, 10):
        d = parent / f"demo-app-{idx}"
        d.mkdir(exist_ok=True)
        (d / "file.txt").write_text("x", encoding="utf-8")
    with pytest.raises(workspace.WorkspaceError, match="No free folder"):
        workspace.plan_project_folder(str(parent), "Demo App")


def test_create_run_default_parent_and_set_workspace(tmp_path: Path) -> None:
    default_parent = tmp_path / "default_projects"
    other_parent = tmp_path / "other_projects"
    default_parent.mkdir()
    other_parent.mkdir()

    update_settings({"default_parent_dir": str(default_parent)})
    run = create_run("My Demo", "Build something")
    run_id = run["id"]
    assert Path(run["workspace"]) == default_parent.resolve() / "my-demo"
    assert workspace.is_custom(run_id) is True

    changed = workspace.set_workspace(run_id, str(other_parent))
    assert changed["custom"] is True
    assert Path(changed["folder"]) == other_parent.resolve() / "my-demo"
    assert workspace.get_workspace(run_id) == other_parent.resolve() / "my-demo"

    cleared = workspace.set_workspace(run_id, None)
    assert cleared["custom"] is False
    assert Path(cleared["folder"]) == (get_runs_dir() / run_id).resolve()
    assert workspace.is_custom(run_id) is False

    update_status(run_id, "running")
    with pytest.raises(workspace.WorkspaceError):
        workspace.set_workspace(run_id, str(other_parent))

    run2 = create_run("Second", "Spec", parent_dir=str(other_parent))
    assert Path(run2["workspace"]) == other_parent.resolve() / "second"
    assert get_run(run2["id"])["workspace"] == str(other_parent.resolve() / "second")


@requires_git
def test_marker_enforced_by_remove_sandbox(tmp_path: Path) -> None:
    parent = tmp_path / "ws_parent"
    parent.mkdir()
    run = create_run("Marker Check", "Spec", parent_dir=str(parent))
    run_id = run["id"]
    ws = workspace.get_workspace(run_id)
    plan = create_plan(run_id, None)

    asyncio.run(ensure_sandbox(run_id, plan))
    assert workspace.marker_ok(run_id) is True
    assert workspace.repo_dir(run_id).is_dir()

    # Sabotage marker -> remove_sandbox refuses
    workspace.marker_path(run_id).write_text("wrong_run_id\n", encoding="utf-8")
    with pytest.raises(PolicyViolation) as exc_info:
        remove_sandbox(run_id)
    assert exc_info.value.rule == "workspace_marker"
    assert workspace.repo_dir(run_id).is_dir()

    # Restore valid marker -> remove_sandbox deletes repo/worktrees/sandbox.json only
    workspace.write_marker(run_id)
    keep_note = ws / "keep.txt"
    keep_note.write_text("user note", encoding="utf-8")

    # Also verify git operations don't leak inside REPO_ROOT
    res = subprocess.run(
        ["git", "-C", str(workspace.repo_dir(run_id)), "rev-parse", "--is-inside-work-tree"],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0 and res.stdout.strip() == "true"

    remove_sandbox(run_id)
    assert not workspace.repo_dir(run_id).exists()
    assert not workspace.worktrees_dir(run_id).exists()
    assert not sandbox_json_path(run_id).exists()
    assert keep_note.read_text(encoding="utf-8") == "user note"
