from __future__ import annotations

import os
from pathlib import Path

HOST: str = "127.0.0.1"
DEFAULT_PORT: int = 8765

MAX_ATTEMPTS: int = 3
WORKER_TIMEOUT_SECONDS: int = 600
TEST_TIMEOUT_SECONDS: int = 120
GIT_TIMEOUT_SECONDS: int = 60
OUTPUT_TAIL_CHARS: int = 1500
FAILURE_CONTEXT_CHARS: int = 4000


def get_data_dir() -> Path:
    """Return the configured data directory, creating it if needed."""
    raw = os.environ.get("CONDUCTOR_DATA_DIR", "").strip()
    data_dir = Path(raw) if raw else Path.cwd() / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir


def get_sim_delay() -> float:
    """Return the per-step delay in seconds for simulated execution."""
    raw = os.environ.get("CONDUCTOR_SIM_DELAY", "").strip()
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
