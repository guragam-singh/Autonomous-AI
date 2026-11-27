from __future__ import annotations

import os
from pathlib import Path

HOST: str = "127.0.0.1"
DEFAULT_PORT: int = 8765


def get_data_dir() -> Path:
    """Return the configured data directory, creating it if needed."""
    raw = os.environ.get("CONDUCTOR_DATA_DIR", "").strip()
    data_dir = Path(raw) if raw else Path.cwd() / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir


def get_selftest_delay() -> float:
    """Return the per-step delay in seconds for the temporary self-test."""
    raw = os.environ.get("CONDUCTOR_SELFTEST_DELAY", "").strip()
    if not raw:
        return 1.0
    return float(raw)


def get_runs_dir() -> Path:
    """Return the runs directory inside the data directory."""
    runs_dir = get_data_dir() / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    return runs_dir


def get_stop_file() -> Path:
    """Return the path to the global STOP file."""
    return get_data_dir() / "STOP"
