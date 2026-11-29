from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

from conductor.config import OUTPUT_TAIL_CHARS, TEST_TIMEOUT_SECONDS
from conductor.gitops import ensure_inside, git
from conductor.proc import run_command, safe_env
from conductor.redact import redact
from conductor.trace import validate_run_id
from conductor.workspace import get_workspace


def _normalize_rel_path(path: str) -> str:
    norm = path.replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    return norm


def check_zone(changed_paths: list[str], zone: list[str]) -> list[str]:
    """Return changed paths that fall outside the allowed zone entries."""
    violations: list[str] = []
    for raw in changed_paths:
        norm = _normalize_rel_path(raw)
        if not norm:
            violations.append(norm)
            continue
        if norm.startswith("/") or ".." in norm.split("/"):
            violations.append(norm)
            continue
        if norm.startswith(".hub/") or norm == ".hub" or norm.startswith(".git"):
            violations.append(norm)
            continue
        if not any(norm.startswith(entry) for entry in zone):
            violations.append(norm)
    return violations


async def changed_files(run_id: str, worktree: Path, base_sha: str) -> list[str]:
    """Return paths changed between base_sha and HEAD in a task worktree."""
    res = await git(
        run_id,
        ["diff", "--name-only", "-z", base_sha, "HEAD"],
        cwd=worktree,
    )
    if res.timed_out or res.returncode != 0:
        raise RuntimeError(
            f"git diff failed ({res.returncode}): {res.output.strip()}"
        )
    return [entry for entry in res.stdout.split("\0") if entry]


async def symlinks(run_id: str, worktree: Path) -> list[str]:
    """Return tracked symlink paths (git mode 120000) in a worktree."""
    res = await git(run_id, ["ls-files", "-s", "-z"], cwd=worktree)
    if res.timed_out or res.returncode != 0:
        raise RuntimeError(
            f"git ls-files failed ({res.returncode}): {res.output.strip()}"
        )
    found: list[str] = []
    for entry in res.stdout.split("\0"):
        if not entry or "\t" not in entry:
            continue
        meta, path = entry.split("\t", 1)
        mode = meta.split(" ", 1)[0]
        if mode == "120000":
            found.append(path)
    return found


async def current_branch(run_id: str, worktree: Path) -> str:
    """Return the checked-out branch name in a worktree."""
    res = await git(
        run_id,
        ["rev-parse", "--abbrev-ref", "HEAD"],
        cwd=worktree,
    )
    if res.timed_out or res.returncode != 0:
        raise RuntimeError(
            f"git rev-parse failed ({res.returncode}): {res.output.strip()}"
        )
    return res.stdout.strip()


@dataclass
class TestResult:
    passed: bool
    exit_code: int
    output_tail: str
    summary: str


async def run_tests(run_id: str, worktree: Path) -> TestResult:
    """Run pytest inside the sandbox worktree and return capped, redacted output."""
    validate_run_id(run_id)
    ensure_inside(worktree, get_workspace(run_id))

    res = await run_command(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-c",
            "pytest.ini",
            "-p",
            "no:cacheprovider",
        ],
        cwd=worktree,
        timeout=TEST_TIMEOUT_SECONDS,
        env=safe_env(),
    )

    combined = res.output
    output_tail = str(redact(combined[-OUTPUT_TAIL_CHARS:]))

    if res.timed_out:
        return TestResult(
            passed=False,
            exit_code=-1,
            output_tail=output_tail,
            summary="timeout",
        )

    passed = res.returncode in (0, 5)
    lines = [line.strip() for line in combined.splitlines() if line.strip()]
    summary = (
        str(redact(lines[-1]))[:200]
        if lines
        else f"exit code {res.returncode}"
    )
    return TestResult(
        passed=passed,
        exit_code=res.returncode,
        output_tail=output_tail,
        summary=summary,
    )
