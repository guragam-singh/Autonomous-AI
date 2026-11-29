from __future__ import annotations

import os
from pathlib import Path

HOST: str = "127.0.0.1"
DEFAULT_PORT: int = 8765

MAX_ATTEMPTS: int = 3
TEST_TIMEOUT_SECONDS: int = 120
GIT_TIMEOUT_SECONDS: int = 60
OUTPUT_TAIL_CHARS: int = 1500
FAILURE_CONTEXT_CHARS: int = 4000
PROMPT_SPEC_CHARS: int = 4000
LOG_CAP_BYTES: int = 200000
LLM_TIMEOUT_SECONDS: int = 60
CHAT_HISTORY_MESSAGES: int = 6
MAX_QUESTIONS_PER_TASK: int = 2
REVIEW_DIFF_CHARS: int = 12000
MAX_PLAN_REPAIRS: int = 2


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


def get_worker_timeout() -> float:
    """Return the worker timeout in seconds from CONDUCTOR_WORKER_TIMEOUT."""
    raw = os.environ.get("CONDUCTOR_WORKER_TIMEOUT", "").strip()
    if not raw:
        return 600.0
    return float(raw)


def get_brain_timeout() -> float:
    """Return the brain CLI call timeout in seconds from CONDUCTOR_BRAIN_TIMEOUT."""
    raw = os.environ.get("CONDUCTOR_BRAIN_TIMEOUT", "").strip()
    if not raw:
        return 180.0
    return float(raw)


def get_max_run_attempts() -> int:
    """Return max worker attempts per execution from CONDUCTOR_MAX_RUN_ATTEMPTS."""
    raw = os.environ.get("CONDUCTOR_MAX_RUN_ATTEMPTS", "").strip()
    if not raw:
        return 12
    return int(raw)


def get_max_run_seconds() -> float:
    """Return max run duration in seconds from CONDUCTOR_MAX_RUN_SECONDS."""
    raw = os.environ.get("CONDUCTOR_MAX_RUN_SECONDS", "").strip()
    if not raw:
        return 3600.0
    return float(raw)


def get_runs_dir() -> Path:
    """Return the runs directory inside the data directory."""
    runs_dir = get_data_dir() / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    return runs_dir


def get_stop_file() -> Path:
    """Return the path to the global STOP file."""
    return get_data_dir() / "STOP"


def get_keys_path() -> Path:
    """Return the path to the API keys file inside the data directory."""
    return get_data_dir() / "keys.json"
