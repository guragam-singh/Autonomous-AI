from __future__ import annotations

import asyncio
import os
import platform
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
from collections import deque
from pathlib import Path
from typing import Any

import conductor.brain as brain
import conductor.keys as keys
from conductor import __version__
from conductor.adapters import clear_agent_cache, clear_model_cache, detect_agents
from conductor.config import GIT_TIMEOUT_SECONDS, get_data_dir
from conductor.engine import execute_plan
from conductor.planner_ai import chat_turn, generate_plan
from conductor.policy import grant_approval
from conductor.proc import run_command, safe_env
from conductor.redact import redact, shorten_home
from conductor.report import report_path
from conductor.runs import create_run, get_run
from conductor.sandbox import release_to_main, repo_dir
from conductor.settings import load_settings, update_settings
from conductor.stop import clear_stop
from conductor.trace import utc_now_iso, verify_trace
from conductor.workers import MockWorker

_errors_lock = threading.Lock()
_recent_errors: deque[dict[str, Any]] = deque(maxlen=50)


def clear_recent_errors() -> None:
    """Clear in-memory recent error ring buffer (used in tests)."""
    with _errors_lock:
        _recent_errors.clear()


def record_error(
    *,
    kind: str,
    method: str = "",
    path: str = "",
    exc_type: str = "",
    message: str = "",
    traceback_text: str = "",
    source: str = "",
    line: int | None = None,
) -> dict[str, Any]:
    """Redact, shorten home paths, keep in memory, and append to server-errors.log."""
    err_id = secrets.token_hex(4)
    if kind == "client":
        raw_entry: dict[str, Any] = {
            "ts": utc_now_iso(),
            "kind": "client",
            "id": err_id,
            "message": str(message)[:500],
            "source": str(source)[:500],
            "line": line,
            "stack": str(traceback_text)[:2000],
        }
    else:
        raw_entry = {
            "ts": utc_now_iso(),
            "kind": "server",
            "id": err_id,
            "method": str(method)[:16],
            "path": str(path)[:300],
            "type": str(exc_type)[:120],
            "message": str(message)[:500],
            "traceback": str(traceback_text)[:4000],
        }

    clean_entry = shorten_home(redact(raw_entry))
    with _errors_lock:
        _recent_errors.append(clean_entry)
        try:
            log_path = get_data_dir() / "logs" / "server-errors.log"
            log_path.parent.mkdir(parents=True, exist_ok=True)
            import json

            with log_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(clean_entry, ensure_ascii=False) + "\n")
        except OSError:
            pass
    return clean_entry


def get_recent_errors(limit: int = 20) -> list[dict[str, Any]]:
    """Return the most recent in-memory server/client errors."""
    with _errors_lock:
        items = list(_recent_errors)
    if limit > 0:
        return items[-limit:]
    return items


async def collect_diagnostics() -> dict[str, Any]:
    """Collect a secret-free diagnostics snapshot of environment, settings, agents, keys, and errors."""
    data_dir = get_data_dir()
    writable = False
    probe = data_dir / ".conductor-diag-write"
    try:
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        writable = True
    except OSError:
        writable = False

    git_version: str | None = None
    git_path = shutil.which("git")
    if git_path is not None:
        res = await run_command(
            [git_path, "--version"],
            cwd=data_dir,
            timeout=GIT_TIMEOUT_SECONDS,
            env=safe_env(),
        )
        if res.returncode == 0 and not res.timed_out:
            git_version = res.output.strip().splitlines()[0]

    agents = await detect_agents()
    key_views = [
        {k: (v if k == "key_hint" else redact(v)) for k, v in keys.public_view(entry).items()}
        for entry in keys.load_entries()
    ]
    payload: dict[str, Any] = {
        "conductor_version": __version__,
        "python": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro} ({sys.executable})",
        "platform": platform.platform(),
        "git_version": git_version,
        "data_dir_writable": writable,
        "settings": redact(load_settings()),
        "agents": redact(agents),
        "brain": redact(brain.describe()),
        "keys": key_views,
        "recent_errors": redact(get_recent_errors(20)),
    }
    return shorten_home(payload)


def _git_sync(args: list[str], cwd: Path) -> str:
    res = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    if res.returncode != 0:
        raise RuntimeError(res.stderr.strip() or res.stdout.strip() or f"git exit {res.returncode}")
    return res.stdout.strip()


async def _run_selfcheck_async(quiet: bool = False) -> int:
    clear_stop()
    clear_agent_cache()
    clear_model_cache()
    keys.reset_state()

    steps: list[tuple[str, Any]] = []
    ctx: dict[str, Any] = {}

    async def _step_create_run() -> None:
        update_settings({"brain": "mock", "setup_complete": True})
        run = create_run("Selfcheck App", "Build tiny task tracker")
        ctx["run_id"] = run["id"]

    async def _step_chat() -> None:
        res = await chat_turn(ctx["run_id"], "Build task tracker with REST API and HTML page")
        if not res.get("ready"):
            raise RuntimeError("mock brain chat did not mark ready")

    async def _step_plan() -> None:
        plan = await generate_plan(ctx["run_id"])
        if not plan.tasks:
            raise RuntimeError("plan has no tasks")
        ctx["version"] = plan.version

    async def _step_approve() -> None:
        grant_approval(ctx["run_id"], "plan", ctx["version"], "user")

    async def _step_execute() -> None:
        await execute_plan(ctx["run_id"], MockWorker("clean"), "clean")
        st = get_run(ctx["run_id"])["status"]
        if st != "completed":
            raise RuntimeError(f"execution ended with status={st}")

    async def _step_verify() -> None:
        run_id = ctx["run_id"]
        if not report_path(run_id).is_file():
            raise RuntimeError("report.md missing")
        repo = repo_dir(run_id)
        integ_files = _git_sync(["ls-tree", "-r", "--name-only", "integration"], repo).splitlines()
        for expected in ("api/tasks.py", "web/index.html", "docs/README.md"):
            if expected not in integ_files:
                raise RuntimeError(f"missing {expected} on integration")
        main_count = _git_sync(["rev-list", "--count", "main"], repo)
        if main_count != "1":
            raise RuntimeError(f"expected 1 commit on main, got {main_count}")
        trace = verify_trace(run_id)
        if not trace.get("valid"):
            raise RuntimeError(f"invalid trace: {trace.get('error')}")

    async def _step_release() -> None:
        run_id = ctx["run_id"]
        grant_approval(run_id, "release", ctx["version"], "user")
        await release_to_main(run_id)
        repo = repo_dir(run_id)
        sha_main = _git_sync(["rev-parse", "main"], repo)
        sha_integ = _git_sync(["rev-parse", "integration"], repo)
        if sha_main != sha_integ:
            raise RuntimeError("main does not equal integration after release")

    steps = [
        ("create_run", _step_create_run),
        ("chat_turn", _step_chat),
        ("generate_plan", _step_plan),
        ("approve_plan", _step_approve),
        ("execute", _step_execute),
        ("verify_outputs", _step_verify),
        ("release", _step_release),
    ]

    exit_code = 0
    for name, fn in steps:
        try:
            await fn()
            if not quiet:
                print(f"PASS {name}", flush=True)
        except Exception as exc:
            exit_code = 1
            if not quiet:
                print(f"FAIL {name}: {exc}", flush=True)
            break
    return exit_code


async def run_selfcheck_async(quiet: bool = False) -> int:
    """Async offline end-to-end self-verification in a temporary data directory."""
    tmp_dir = Path(tempfile.mkdtemp(prefix="conductor-selfcheck-"))
    prev_data = os.environ.get("CONDUCTOR_DATA_DIR")
    prev_delay = os.environ.get("CONDUCTOR_SIM_DELAY")
    os.environ["CONDUCTOR_DATA_DIR"] = str(tmp_dir)
    os.environ["CONDUCTOR_SIM_DELAY"] = "0.0"
    try:
        return await _run_selfcheck_async(quiet=quiet)
    finally:
        clear_stop()
        clear_agent_cache()
        clear_model_cache()
        keys.reset_state()
        if prev_data is None:
            os.environ.pop("CONDUCTOR_DATA_DIR", None)
        else:
            os.environ["CONDUCTOR_DATA_DIR"] = prev_data
        if prev_delay is None:
            os.environ.pop("CONDUCTOR_SIM_DELAY", None)
        else:
            os.environ["CONDUCTOR_SIM_DELAY"] = prev_delay
        shutil.rmtree(tmp_dir, ignore_errors=True)


def run_selfcheck() -> int:
    """Run offline end-to-end self-verification in a temporary data directory."""
    return asyncio.run(run_selfcheck_async(quiet=False))
