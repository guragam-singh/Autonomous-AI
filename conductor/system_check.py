from __future__ import annotations

import shutil
import sys
from pathlib import Path
from typing import Any

import conductor.keys as keys
from conductor.adapters import detect_agents
from conductor.config import get_data_dir
from conductor.proc import run_command, safe_env
from conductor.settings import load_settings


async def run_checks() -> dict[str, Any]:
    """Run offline environment, tooling, data-dir, key, and CLI agent checks."""
    checks: list[dict[str, Any]] = []

    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    py_ok = sys.version_info >= (3, 11)
    checks.append(
        {
            "id": "python",
            "label": "Python >= 3.11",
            "ok": py_ok,
            "detail": f"{py_ver} ({sys.executable})",
        }
    )

    data_dir = get_data_dir()
    writable = False
    write_detail = str(data_dir)
    probe = data_dir / ".conductor-check-write"
    try:
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        writable = True
    except OSError as exc:
        write_detail = f"{data_dir}: {exc}"
    checks.append(
        {
            "id": "data_dir",
            "label": "Data folder writable",
            "ok": writable,
            "detail": write_detail,
        }
    )

    git_path = shutil.which("git")
    git_ok = False
    git_detail = "git not found on PATH"
    if git_path is not None:
        git_res = await run_command(
            [git_path, "--version"],
            cwd=data_dir,
            timeout=10.0,
            env=safe_env(),
        )
        if git_res.returncode == 0 and not git_res.timed_out:
            git_ok = True
            git_detail = git_res.output.strip().splitlines()[0]
        else:
            git_detail = f"git error ({git_res.returncode})"
    checks.append(
        {
            "id": "git",
            "label": "Git CLI",
            "ok": git_ok,
            "detail": git_detail,
        }
    )

    pytest_ok = False
    pytest_detail = "pytest unavailable"
    pytest_res = await run_command(
        [sys.executable, "-m", "pytest", "--version"],
        cwd=data_dir,
        timeout=10.0,
        env=safe_env(),
    )
    if pytest_res.returncode == 0 and not pytest_res.timed_out:
        lines = [ln.strip() for ln in pytest_res.output.splitlines() if ln.strip()]
        pytest_ok = True
        pytest_detail = lines[0] if lines else "pytest available"
    checks.append(
        {
            "id": "pytest",
            "label": "Pytest runner",
            "ok": pytest_ok,
            "detail": pytest_detail,
        }
    )

    agents = await detect_agents()
    found_agents = [a["name"] for a in agents if a.get("found")]
    tested_ok_agents = [
        a["name"]
        for a in agents
        if a.get("last_test") and a["last_test"].get("ok") is True
    ]
    entries = keys.load_entries()
    active_keys = sum(1 for entry in entries if keys.usable(entry))
    settings = load_settings()

    core_ok = all(item["ok"] for item in checks)
    return {
        "ok": core_ok,
        "checks": checks,
        "agents": agents,
        "found_agents": found_agents,
        "tested_ok_agents": tested_ok_agents,
        "active_keys": active_keys,
        "settings": settings,
        "ready_to_build": core_ok and bool(found_agents),
    }
