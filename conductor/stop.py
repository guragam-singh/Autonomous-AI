from __future__ import annotations

import asyncio
import json
import threading
from typing import Any

from conductor.config import get_stop_file
from conductor.trace import utc_now_iso

_state_lock = threading.Lock()
_stop_requested = False
_stop_reason: str | None = None

_tasks_lock = threading.Lock()
_running_tasks: dict[str, asyncio.Task[Any]] = {}


def request_stop(reason: str = "Stop requested") -> dict[str, Any]:
    """Activate the global stop flag and write the STOP file."""
    clean_reason = (reason or "Stop requested").strip() or "Stop requested"
    payload = {"reason": clean_reason, "ts": utc_now_iso()}

    with _state_lock:
        global _stop_requested, _stop_reason
        _stop_requested = True
        _stop_reason = clean_reason
        stop_file = get_stop_file()
        stop_file.parent.mkdir(parents=True, exist_ok=True)
        stop_file.write_text(
            json.dumps(payload, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    return get_stop_state()


def clear_stop() -> dict[str, Any]:
    """Clear the in-process stop flag and remove the STOP file."""
    with _state_lock:
        global _stop_requested, _stop_reason
        _stop_requested = False
        _stop_reason = None
        get_stop_file().unlink(missing_ok=True)

    return get_stop_state()


def _read_stop_file_reason(text: str) -> str | None:
    stripped = text.strip()
    if not stripped:
        return None
    try:
        parsed = json.loads(stripped)
        if isinstance(parsed, dict) and parsed.get("reason"):
            return str(parsed["reason"])
    except json.JSONDecodeError:
        pass
    return stripped.splitlines()[0].strip() or None


def get_stop_state() -> dict[str, Any]:
    """Return whether global stop is active and the reason, checking the STOP file."""
    with _state_lock:
        stop_file = get_stop_file()
        if stop_file.exists():
            try:
                content = stop_file.read_text(encoding="utf-8")
            except OSError:
                content = ""
            file_reason = _read_stop_file_reason(content)
            reason = file_reason or _stop_reason or "STOP file present"
            return {"stop_requested": True, "reason": reason}

        if _stop_requested:
            return {"stop_requested": True, "reason": _stop_reason}

        return {"stop_requested": False, "reason": None}


def register_task(run_id: str, task: asyncio.Task[Any]) -> None:
    """Register an active asyncio task for a running run."""
    with _tasks_lock:
        _running_tasks[run_id] = task


def unregister_task(run_id: str) -> None:
    """Unregister a run's asyncio task."""
    with _tasks_lock:
        _running_tasks.pop(run_id, None)


def running_run_ids() -> list[str]:
    """Return run_ids with currently registered tasks."""
    with _tasks_lock:
        return [
            run_id
            for run_id, task in _running_tasks.items()
            if not task.done()
        ]


def get_running_tasks() -> list[asyncio.Task[Any]]:
    """Return active registered asyncio tasks."""
    with _tasks_lock:
        return [task for task in _running_tasks.values() if not task.done()]


def cancel_all() -> list[str]:
    """Cancel all registered running tasks and return their run_ids."""
    cancelled: list[str] = []
    with _tasks_lock:
        items = list(_running_tasks.items())
    for run_id, task in items:
        if not task.done():
            task.cancel()
            cancelled.append(run_id)
    return cancelled
