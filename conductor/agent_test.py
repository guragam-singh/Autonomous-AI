from __future__ import annotations

import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import conductor.adapters as adapters
from conductor.config import GIT_TIMEOUT_SECONDS, get_data_dir
from conductor.gitops import ensure_inside
from conductor.proc import run_command, safe_env
from conductor.workers import Job


async def _run_git_raw(args: list[str], cwd: Path) -> str:
    res = await run_command(
        ["git", *args],
        cwd=cwd,
        timeout=GIT_TIMEOUT_SECONDS,
        env=safe_env(),
    )
    if res.timed_out or res.returncode != 0:
        raise RuntimeError(
            f"git {' '.join(args)} failed ({res.returncode}): {res.output.strip()}"
        )
    return res.stdout


async def run_agent_test(name: str, timeout: float = 180.0) -> dict[str, Any]:
    """Run an isolated smoke test for a configured CLI coding agent."""
    if name not in adapters.AGENT_SPECS:
        raise ValueError(f"Unknown agent: {name!r}")

    data_dir = get_data_dir()
    base_dir = data_dir / "agent-tests"
    base_dir.mkdir(parents=True, exist_ok=True)

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    root = base_dir / f"{name}-{stamp}"
    suffix = 1
    while root.exists():
        root = base_dir / f"{name}-{stamp}-{suffix}"
        suffix += 1
    ensure_inside(root, base_dir)
    root.mkdir(parents=True, exist_ok=True)

    await _run_git_raw(["init"], cwd=root)
    await _run_git_raw(["symbolic-ref", "HEAD", "refs/heads/main"], cwd=root)
    await _run_git_raw(["config", "user.name", "Conductor"], cwd=root)
    await _run_git_raw(["config", "user.email", "conductor@localhost"], cwd=root)
    await _run_git_raw(["config", "commit.gpgsign", "false"], cwd=root)

    (root / "README.md").write_bytes(b"agent smoke test\n")
    (root / ".gitignore").write_bytes(b".hub/\n")
    await _run_git_raw(["add", "-A"], cwd=root)
    await _run_git_raw(["commit", "-m", "init"], cwd=root)

    contract_path = root / ".hub" / "contracts" / "T0.md"
    contract_path.parent.mkdir(parents=True, exist_ok=True)
    contract_path.write_bytes(
        b"Create a file named hello.txt in the repository root. The file must contain only the two letters hi, with no punctuation and no quotation marks. Change nothing else.\n"
    )

    job = Job(
        run_id="agent-test",
        task_id="T0",
        title="Agent smoke test",
        worktree=root,
        contract_path=contract_path,
        attempt=1,
        failure=None,
        timeout=timeout,
        spec="",
    )

    started = time.monotonic()
    result = await adapters.get_worker(name, "clean").run(job)
    elapsed = round(time.monotonic() - started, 1)

    hello_path = root / "hello.txt"
    hello_ok = (
        hello_path.is_file()
        and hello_path.read_text(encoding="utf-8").strip() == "hi"
    )

    status_out = await _run_git_raw(["status", "--porcelain", "-z"], cwd=root)
    unexpected: list[str] = []
    for entry in status_out.split("\0"):
        if not entry or len(entry) < 4:
            continue
        rel_path = entry[3:]
        if rel_path != "hello.txt":
            unexpected.append(rel_path)

    verdict_ok = (result.status == "ok") and hello_ok
    folder_rel = str(root.resolve().relative_to(data_dir.resolve())).replace(
        "\\", "/"
    )

    return {
        "name": name,
        "ok": verdict_ok,
        "status": result.status,
        "message": result.message,
        "seconds": elapsed,
        "unexpected": unexpected,
        "output_tail": result.output_tail[-500:],
        "folder": folder_rel,
    }
