from __future__ import annotations

from pathlib import Path

import conductor.policy as policy
from conductor.config import GIT_TIMEOUT_SECONDS, get_runs_dir
from conductor.events import record_event
from conductor.policy import PolicyViolation
from conductor.proc import CommandResult, run_command, safe_env
from conductor.trace import validate_run_id


def ensure_inside(path: Path, root: Path) -> Path:
    """Resolve both paths and raise ValueError if path is outside root."""
    resolved_path = path.resolve()
    resolved_root = root.resolve()
    if resolved_path != resolved_root and not resolved_path.is_relative_to(resolved_root):
        raise ValueError(f"Path {resolved_path} must be inside {resolved_root}")
    return resolved_path


def _is_inside(path: Path, root: Path) -> bool:
    resolved_path = path.resolve()
    resolved_root = root.resolve()
    return resolved_path == resolved_root or resolved_path.is_relative_to(resolved_root)


async def git(
    run_id: str,
    args: list[str],
    cwd: Path,
    timeout: float = GIT_TIMEOUT_SECONDS,
    allow_main_update: bool = False,
) -> CommandResult:
    """Run git inside the run's workspace or planner scratch folder, enforcing policy."""
    from conductor.workspace import get_workspace, repo_dir

    validate_run_id(run_id)
    run_root = get_runs_dir() / run_id
    ws_root = get_workspace(run_id)
    planner_root = run_root / "planner"

    resolved_cwd = cwd.resolve()
    if not (_is_inside(resolved_cwd, ws_root) or _is_inside(resolved_cwd, planner_root)):
        raise ValueError(
            f"Path {resolved_cwd} must be inside {ws_root.resolve()} or {planner_root.resolve()}"
        )

    repo_root = repo_dir(run_id).resolve()
    role = "root" if resolved_cwd == repo_root else "worktree"
    sandbox_ready = (run_root / "sandbox.json").is_file()

    try:
        policy.check_git(
            args,
            role=role,
            sandbox_ready=sandbox_ready,
            allow_main_update=allow_main_update,
        )
    except PolicyViolation as exc:
        record_event(
            run_id,
            "policy_violation",
            "system",
            {"rule": exc.rule, "detail": str(exc)[:200]},
        )
        raise

    return await run_command(
        ["git", "-c", "core.quotepath=off", *args],
        cwd=resolved_cwd,
        timeout=timeout,
        env=safe_env(),
    )
