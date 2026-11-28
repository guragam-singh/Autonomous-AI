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


async def git(
    run_id: str,
    args: list[str],
    cwd: Path,
    timeout: float = GIT_TIMEOUT_SECONDS,
    allow_main_update: bool = False,
) -> CommandResult:
    """Run git inside a run's sandbox directory, enforcing git policy."""
    validate_run_id(run_id)
    run_root = get_runs_dir() / run_id
    resolved_cwd = ensure_inside(cwd, run_root)

    repo_root = (run_root / "repo").resolve()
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
