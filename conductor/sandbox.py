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
from conductor.runs import write_json_atomic
from conductor.trace import validate_run_id


def run_dir(run_id: str) -> Path:
    validate_run_id(run_id)
    return get_runs_dir() / run_id


def repo_dir(run_id: str) -> Path:
    return run_dir(run_id) / "repo"


def worktrees_dir(run_id: str) -> Path:
    return run_dir(run_id) / "worktrees"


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
    """Remove repo/, worktrees/, and sandbox.json inside the run folder only."""
    root = run_dir(run_id)
    for target in (worktrees_dir(run_id), repo_dir(run_id)):
        ensure_inside(target, root)
        if target.exists():
            shutil.rmtree(target, onerror=_handle_remove_readonly)

    sb_path = sandbox_json_path(run_id)
    ensure_inside(sb_path, root)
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
        b"__pycache__/\n.pytest_cache/\n*.pyc\n"
    )
    (repo / "pytest.ini").write_bytes(b"[pytest]\ntestpaths = api\n")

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


async def restore_integration(run_id: str) -> None:
    """Abort any in-progress merge and hard-reset integration to the last good sha."""
    integ_wt = integration_worktree(run_id)
    good_sha = get_good_sha(run_id)
    await git(run_id, ["merge", "--abort"], cwd=integ_wt)
    await _git_checked(run_id, ["reset", "--hard", good_sha], cwd=integ_wt)
