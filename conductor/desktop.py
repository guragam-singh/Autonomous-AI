"""Windowed desktop launcher with pythonw log redirection, single-instance guard, and heartbeat auto-exit."""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any

import uvicorn

from conductor.config import DEFAULT_PORT, HOST, get_data_dir
from conductor.server import (
    is_desktop_mode,
    last_heartbeat,
    reset_heartbeat,
    set_desktop_mode,
)

HEARTBEAT_GRACE_SECONDS = 60.0


def _desktop_lock_path() -> Path:
    return get_data_dir() / "desktop.lock.json"


def _redirect_windowless_streams() -> None:
    """Redirect stdout/stderr to a log file when launched under pythonw.exe (headless stdio)."""
    needs_out = sys.stdout is None
    needs_err = sys.stderr is None
    if not (needs_out or needs_err):
        return
    log_dir = get_data_dir() / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = (log_dir / "desktop.log").open("a", encoding="utf-8", errors="replace")
    if needs_out:
        sys.stdout = log_file  # type: ignore[assignment]
    if needs_err:
        sys.stderr = log_file  # type: ignore[assignment]


def pick_available_port(preferred: int = DEFAULT_PORT) -> int:
    """Return preferred loopback port if bindable, otherwise an ephemeral free port."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind((HOST, preferred))
            return int(s.getsockname()[1])
        except OSError:
            pass
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((HOST, 0))
        return int(s.getsockname()[1])


def find_existing_instance() -> str | None:
    """Return running Conductor desktop URL if lockfile points to an active health endpoint."""
    lock_path = _desktop_lock_path()
    if not lock_path.is_file():
        return None
    try:
        info = json.loads(lock_path.read_text(encoding="utf-8"))
        url = str(info.get("url") or "")
        if not url.startswith(f"http://{HOST}:"):
            return None
        with urllib.request.urlopen(f"{url}/api/health", timeout=0.6) as resp:
            if resp.status == 200:
                return url
    except Exception:
        return None
    return None


def find_app_browser() -> Path | None:
    """Locate Microsoft Edge or Chrome executable for Chromium app-window mode."""
    candidates: list[Path] = []
    for env_key in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        root = os.environ.get(env_key)
        if not root:
            continue
        base = Path(root)
        candidates.extend(
            [
                base / "Microsoft" / "Edge" / "Application" / "msedge.exe",
                base / "Google" / "Chrome" / "Application" / "chrome.exe",
            ]
        )
    for exe_name in ("msedge", "chrome", "google-chrome"):
        found = shutil.which(exe_name)
        if found:
            candidates.append(Path(found))

    for p in candidates:
        if p.is_file():
            return p
    return None


def launch_browser_window(url: str) -> None:
    """Open url in Edge/Chrome app mode if installed, falling back to default browser."""
    browser = find_app_browser()
    if browser is not None:
        profile_dir = get_data_dir() / "desktop-profile"
        profile_dir.mkdir(parents=True, exist_ok=True)
        try:
            subprocess.Popen(
                [
                    str(browser),
                    f"--app={url}",
                    f"--user-data-dir={profile_dir}",
                    "--no-first-run",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return
        except OSError:
            pass
    webbrowser.open(url)


def should_auto_shutdown(
    first_hb_seen: bool,
    last_hb: float | None,
    now_monotonic: float,
    timeout_seconds: float = HEARTBEAT_GRACE_SECONDS,
) -> bool:
    """Pure decision helper for desktop heartbeat timeout after initial client connection."""
    if not first_hb_seen or last_hb is None:
        return False
    return (now_monotonic - last_hb) > timeout_seconds


def run_desktop(
    *,
    port: int = DEFAULT_PORT,
    open_browser: bool = True,
    heartbeat_timeout: float = HEARTBEAT_GRACE_SECONDS,
) -> int:
    """Start Conductor in desktop app mode with heartbeat shutdown watchdog."""
    _redirect_windowless_streams()

    existing_url = find_existing_instance()
    if existing_url is not None:
        if open_browser:
            launch_browser_window(existing_url)
        return 0

    chosen_port = pick_available_port(port)
    url = f"http://{HOST}:{chosen_port}"
    lock_path = _desktop_lock_path()
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path.write_text(
        json.dumps({"pid": os.getpid(), "port": chosen_port, "url": url}),
        encoding="utf-8",
    )

    reset_heartbeat()
    config = uvicorn.Config("conductor.server:app", host=HOST, port=chosen_port, log_level="warning")
    server = uvicorn.Server(config)

    def _trigger_exit() -> None:
        server.should_exit = True

    set_desktop_mode(True, on_shutdown=_trigger_exit)
    stop_watchdog = threading.Event()

    def _open_and_watch() -> None:
        deadline = time.monotonic() + 15.0
        ready = False
        while time.monotonic() < deadline and not stop_watchdog.is_set():
            try:
                with socket.create_connection((HOST, chosen_port), timeout=0.3):
                    ready = True
                    break
            except OSError:
                time.sleep(0.1)

        if ready and open_browser:
            launch_browser_window(url)

        seen_hb = False
        while not stop_watchdog.is_set() and not server.should_exit:
            hb = last_heartbeat()
            if hb is not None:
                seen_hb = True
            if should_auto_shutdown(seen_hb, hb, time.monotonic(), heartbeat_timeout):
                server.should_exit = True
                break
            stop_watchdog.wait(2.0)

    threading.Thread(target=_open_and_watch, daemon=True).start()
    try:
        server.run()
    finally:
        stop_watchdog.set()
        set_desktop_mode(False, None)
        try:
            if lock_path.is_file():
                data: dict[str, Any] = json.loads(lock_path.read_text(encoding="utf-8"))
                if data.get("pid") == os.getpid():
                    lock_path.unlink(missing_ok=True)
        except Exception:
            lock_path.unlink(missing_ok=True)
    return 0
