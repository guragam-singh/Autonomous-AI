from __future__ import annotations

from pathlib import Path

from conductor.config import GIT_TIMEOUT_SECONDS, get_runs_dir
from conductor.proc import CommandResult, run_command, safe_env
from conductor.trace import validate_run_id

_DISALLOWED_SUBCOMMANDS = {"push", "pull", "fetch", "remote", "clone"}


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
) -> CommandResult:
    """Run git inside a run's sandbox directory, blocking network/remote commands."""
    validate_run_id(run_id)
    run_root = get_runs_dir() / run_id
    ensure_inside(cwd, run_root)

    if not args or args[0] in _DISALLOWED_SUBCOMMANDS:
        cmd_name = args[0] if args else "<empty>"
        raise ValueError(f"Disallowed git subcommand: {cmd_name}")

    return await run_command(
        ["git", "-c", "core.quotepath=off", *args],
        cwd=cwd,
        timeout=timeout,
        env=safe_env(),
    )
