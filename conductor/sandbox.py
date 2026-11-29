from __future__ import annotations

import json
import os
import shutil
import stat
from pathlib import Path
from typing import Any

from conductor.config import get_runs_dir
from conductor.contracts import render_contract
from conductor.events import record_event
from conductor.gitops import ensure_inside, git
from conductor.plan import Plan
from conductor.policy import PolicyViolation, is_approved
from conductor.runs import get_run, write_json_atomic
from conductor.trace import validate_run_id
from conductor.workspace import (
    check_usable,
    get_workspace,
    marker_ok,
    repo_dir,
    worktrees_dir,
    write_marker,
)


class AlreadyReleased(Exception):
    """Raised when main already points to the integration branch head."""


class ReleaseFailed(Exception):
    """Raised when fast-forwarding main to integration fails."""


def run_dir(run_id: str) -> Path:
    validate_run_id(run_id)
    return get_runs_dir() / run_id


def integration_worktree(run_id: str) -> Path:
    return worktrees_dir(run_id) / "integration"


def task_worktree(run_id: str, task_id: str) -> Path:
    wt = worktrees_dir(run_id) / task_id
    ensure_inside(wt, worktrees_dir(run_id))
    return wt


def sandbox_json_path(run_id: str) -> Path:
    return run_dir(run_id) / "sandbox.json"


def _load_sandbox_json(run_id: str) -> dict[str, Any]:
    path = sandbox_json_path(run_id)
    if not path.is_file():
        raise LookupError("sandbox.json missing")
    return json.loads(path.read_text(encoding="utf-8"))


def _save_sandbox_json(run_id: str, data: dict[str, Any]) -> None:
    write_json_atomic(sandbox_json_path(run_id), data)


async def _git_checked(run_id: str, args: list[str], cwd: Path) -> str:
    res = await git(run_id, args, cwd=cwd)
    if res.timed_out or res.returncode != 0:
        raise RuntimeError(
            f"git {' '.join(args)} failed ({res.returncode}): {res.output.strip()}"
        )
    return res.stdout.strip()


def _handle_remove_readonly(func: Any, path: str, _exc_info: Any) -> None:
    os.chmod(path, stat.S_IWRITE)
    func(path)


def remove_sandbox(run_id: str) -> None:
    """Remove repo/ and worktrees/ in workspace (if marker matches) and sandbox.json."""
    wt_root = worktrees_dir(run_id)
    repo = repo_dir(run_id)
    sb_path = sandbox_json_path(run_id)
    if not wt_root.exists() and not repo.exists() and not sb_path.exists():
        return
    if not marker_ok(run_id):
        raise PolicyViolation(
            "workspace_marker",
            "Refusing to remove sandbox: workspace marker missing or mismatched",
        )
    ws_root = get_workspace(run_id)
    for target in (wt_root, repo):
        ensure_inside(target, ws_root)
        if target.exists():
            shutil.rmtree(target, onerror=_handle_remove_readonly)

    ensure_inside(sb_path, run_dir(run_id))
    sb_path.unlink(missing_ok=True)


async def ensure_sandbox(run_id: str, plan: Plan) -> None:
    """Create or reuse the isolated per-run git repository and integration worktree."""
    repo = repo_dir(run_id)
    sb_path = sandbox_json_path(run_id)
    if (repo / ".git").exists() and sb_path.is_file():
        try:
            existing = _load_sandbox_json(run_id)
            if existing.get("plan_version") == plan.version:
                return
        except (OSError, json.JSONDecodeError, LookupError):
            pass

    remove_sandbox(run_id)
    check_usable(run_id)
    get_workspace(run_id).mkdir(parents=True, exist_ok=True)
    write_marker(run_id)
    repo.mkdir(parents=True, exist_ok=True)

    await _git_checked(run_id, ["init"], cwd=repo)
    await _git_checked(run_id, ["symbolic-ref", "HEAD", "refs/heads/main"], cwd=repo)

    git_configs = [
        ("user.name", "Conductor"),
        ("user.email", "conductor@localhost"),
        ("commit.gpgsign", "false"),
        ("core.autocrlf", "false"),
        ("core.longpaths", "true"),
    ]
    for key, val in git_configs:
        await _git_checked(run_id, ["config", key, val], cwd=repo)

    (repo / ".gitignore").write_bytes(
        b"__pycache__/\n.pytest_cache/\n*.pyc\n.hub/runtime/\n"
    )
    (repo / "pytest.ini").write_bytes(
        b"[pytest]\nnorecursedirs = .hub .git node_modules venv .venv\n"
    )

    contracts_dir = repo / ".hub" / "contracts"
    contracts_dir.mkdir(parents=True, exist_ok=True)
    for task in plan.tasks:
        contract_file = contracts_dir / f"{task.id}.md"
        ensure_inside(contract_file, repo)
        contract_file.write_bytes(render_contract(task, plan).encode("utf-8"))

    await _git_checked(run_id, ["add", "-A"], cwd=repo)
    await _git_checked(
        run_id, ["commit", "-m", "Conductor: initial sandbox"], cwd=repo
    )
    await _git_checked(run_id, ["branch", "integration"], cwd=repo)

    wt_root = worktrees_dir(run_id)
    wt_root.mkdir(parents=True, exist_ok=True)
    integ_wt = integration_worktree(run_id)
    await _git_checked(
        run_id,
        ["worktree", "add", str(integ_wt), "integration"],
        cwd=repo,
    )

    good_sha = await _git_checked(run_id, ["rev-parse", "HEAD"], cwd=integ_wt)
    _save_sandbox_json(
        run_id,
        {
            "plan_version": plan.version,
            "good_integration_sha": good_sha,
            "tasks": {},
        },
    )

    record_event(
        run_id,
        "sandbox_ready",
        "system",
        {
            "plan_version": plan.version,
            "branches": ["main", "integration"],
        },
    )


async def ensure_task_worktree(run_id: str, task_id: str) -> Path:
    """Return an existing task worktree or create one off integration."""
    wt = task_worktree(run_id, task_id)
    if wt.exists():
        return wt

    repo = repo_dir(run_id)
    worktrees_dir(run_id).mkdir(parents=True, exist_ok=True)
    await _git_checked(
        run_id,
        ["worktree", "add", "-b", f"agent/{task_id}", str(wt), "integration"],
        cwd=repo,
    )
    base_sha = await _git_checked(run_id, ["rev-parse", "HEAD"], cwd=wt)

    sb = _load_sandbox_json(run_id)
    sb.setdefault("tasks", {})[task_id] = {"base_sha": base_sha}
    _save_sandbox_json(run_id, sb)
    return wt


def get_base_sha(run_id: str, task_id: str) -> str:
    sb = _load_sandbox_json(run_id)
    return str(sb["tasks"][task_id]["base_sha"])


def get_good_sha(run_id: str) -> str:
    sb = _load_sandbox_json(run_id)
    return str(sb["good_integration_sha"])


def set_good_sha(run_id: str, sha: str) -> None:
    sb = _load_sandbox_json(run_id)
    sb["good_integration_sha"] = sha
    _save_sandbox_json(run_id, sb)


def set_plan_version(run_id: str, version: int) -> None:
    """Update plan_version in sandbox.json if the sandbox exists."""
    sb_path = sandbox_json_path(run_id)
    if not sb_path.is_file():
        return
    sb = _load_sandbox_json(run_id)
    sb["plan_version"] = version
    _save_sandbox_json(run_id, sb)


async def add_task_contracts(
    run_id: str,
    plan: Plan,
    task_ids: list[str],
) -> None:
    """Write new task contracts to the integration worktree and commit them."""
    repo = repo_dir(run_id)
    sb_path = sandbox_json_path(run_id)
    integ_wt = integration_worktree(run_id)
    if (
        not (repo / ".git").exists()
        or not sb_path.is_file()
        or not integ_wt.exists()
    ):
        raise LookupError("Sandbox does not exist")

    contracts_dir = integ_wt / ".hub" / "contracts"
    contracts_dir.mkdir(parents=True, exist_ok=True)
    by_id = {task.id: task for task in plan.tasks}
    for task_id in task_ids:
        task = by_id.get(task_id)
        if task is None:
            continue
        contract_file = contracts_dir / f"{task_id}.md"
        ensure_inside(contract_file, integ_wt)
        contract_file.write_bytes(render_contract(task, plan).encode("utf-8"))

    await _git_checked(run_id, ["add", "-A"], cwd=integ_wt)
    st = await git(run_id, ["status", "--porcelain"], cwd=integ_wt)
    if st.stdout.strip():
        msg = f"Conductor: contracts for {' '.join(task_ids)}"
        await _git_checked(run_id, ["commit", "-m", msg], cwd=integ_wt)
        new_sha = await _git_checked(run_id, ["rev-parse", "HEAD"], cwd=integ_wt)
        set_good_sha(run_id, new_sha)


async def restore_integration(run_id: str) -> None:
    """Abort any in-progress merge and hard-reset integration to the last good sha."""
    integ_wt = integration_worktree(run_id)
    good_sha = get_good_sha(run_id)
    await git(run_id, ["merge", "--abort"], cwd=integ_wt)
    await _git_checked(run_id, ["reset", "--hard", good_sha], cwd=integ_wt)


async def release_to_main(run_id: str) -> str:
    """Fast-forward main to integration after completion and release approval."""
    from conductor.planner import get_plan

    repo = repo_dir(run_id)
    sb_path = sandbox_json_path(run_id)
    if not (repo / ".git").exists() or not sb_path.is_file():
        raise LookupError("Sandbox does not exist")

    run = get_run(run_id)
    if run.get("status") != "completed":
        raise PolicyViolation("release_approval", "Run is not completed")

    plan = get_plan(run_id)
    if not is_approved(run_id, "release", plan.version):
        raise PolicyViolation("release_approval", "Release not approved")

    main_sha = await _git_checked(run_id, ["rev-parse", "main"], cwd=repo)
    integ_sha = await _git_checked(run_id, ["rev-parse", "integration"], cwd=repo)
    if main_sha == integ_sha:
        raise AlreadyReleased("Already released")

    res = await git(
        run_id,
        ["merge", "--ff-only", "integration"],
        cwd=repo,
        allow_main_update=True,
    )
    if res.timed_out or res.returncode != 0:
        raise ReleaseFailed(res.output[:200] or "git merge --ff-only failed")

    new_main_sha = await _git_checked(run_id, ["rev-parse", "main"], cwd=repo)
    short_sha = new_main_sha[:8]
    record_event(run_id, "release_done", "user", {"commit": short_sha})
    return short_sha
