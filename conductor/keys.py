"""API key store and runtime failover state for Conductor.

File-backed keys are stored UNENCRYPTED in the git-ignored data folder
(<data>/keys.json). Environment variables and .env keys are read at call time.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import secrets
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from conductor.config import get_keys_path
from conductor.redact import redact
from conductor.runs import write_json_atomic
from conductor.trace import utc_now_iso

# Model names change often. They are plain editable strings. Never validate them against a list.
PROVIDERS: dict[str, dict[str, str]] = {
    "gemini": {
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "default_model": "gemini-2.5-flash",
        "env_var": "GEMINI_API_KEY",
    },
    "groq": {
        "base_url": "https://api.groq.com/openai/v1",
        "default_model": "openai/gpt-oss-120b",
        "env_var": "GROQ_API_KEY",
    },
    "openrouter": {
        "base_url": "https://openrouter.ai/api/v1",
        "default_model": "openai/gpt-oss-120b:free",
        "env_var": "OPENROUTER_API_KEY",
    },
    "cerebras": {
        "base_url": "https://api.cerebras.ai/v1",
        "default_model": "gpt-oss-120b",
        "env_var": "CEREBRAS_API_KEY",
    },
}

KEY_ID_PATTERN = re.compile(r"^key_[0-9a-f]{6}$")

_state_lock = threading.Lock()
_runtime_state: dict[str, dict[str, Any]] = {}


@dataclass
class Entry:
    id: str
    provider: str
    label: str
    model: str
    key: str = field(repr=False)
    source: str
    created_at: str


def validate_key_id(key_id: str) -> str:
    if not isinstance(key_id, str) or not KEY_ID_PATTERN.match(key_id):
        raise ValueError(f"Invalid key_id: {key_id!r}")
    return key_id


def _default_runtime_state() -> dict[str, Any]:
    return {
        "state": "ok",
        "until": None,
        "last_error": None,
        "calls": 0,
        "prompt_tokens": 0,
        "completion_tokens": 0,
    }


def _get_state_unlocked(key_id: str) -> dict[str, Any]:
    st = _runtime_state.get(key_id)
    if st is None:
        st = _default_runtime_state()
        _runtime_state[key_id] = st
    return st


def reset_state() -> None:
    """Clear all in-memory key runtime state (for tests)."""
    with _state_lock:
        _runtime_state.clear()


def record_success(
    key_id: str,
    prompt_tokens: int,
    completion_tokens: int,
) -> None:
    with _state_lock:
        st = _get_state_unlocked(key_id)
        st["state"] = "ok"
        st["until"] = None
        st["last_error"] = None
        st["calls"] += 1
        st["prompt_tokens"] += max(0, int(prompt_tokens))
        st["completion_tokens"] += max(0, int(completion_tokens))


def record_failure(
    key_id: str,
    *,
    state: str | None = None,
    until: float | None = None,
    last_error: str | None = None,
) -> None:
    with _state_lock:
        st = _get_state_unlocked(key_id)
        if state is not None:
            st["state"] = state
            st["until"] = until
        if last_error is not None:
            st["last_error"] = str(redact(last_error))[:120]


def _read_dotenv(dotenv_path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not dotenv_path.is_file():
        return values
    for raw_line in dotenv_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        key_name = k.strip()
        val = v.strip()
        if len(val) >= 2 and (
            (val[0] == '"' and val[-1] == '"')
            or (val[0] == "'" and val[-1] == "'")
        ):
            val = val[1:-1]
        if key_name:
            values[key_name] = val
    return values


def _load_file_records() -> list[dict[str, Any]]:
    path = get_keys_path()
    if not path.is_file():
        return []
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, dict)]


def _save_file_records(records: list[dict[str, Any]]) -> None:
    path = get_keys_path()
    write_json_atomic(path, records)


def load_entries() -> list[Entry]:
    """Return file keys in file order followed by env/.env keys."""
    entries: list[Entry] = []
    for item in _load_file_records():
        provider = str(item.get("provider", ""))
        if provider not in PROVIDERS:
            continue
        entries.append(
            Entry(
                id=str(item["id"]),
                provider=provider,
                label=str(item.get("label", "")),
                model=str(item.get("model", PROVIDERS[provider]["default_model"])),
                key=str(item["key"]),
                source="file",
                created_at=str(item.get("created_at", "")),
            )
        )

    dotenv_vals = _read_dotenv(Path.cwd() / ".env")
    for provider, cfg in PROVIDERS.items():
        env_var = cfg["env_var"]
        raw_val = os.environ.get(env_var)
        if raw_val is None or not raw_val.strip():
            raw_val = dotenv_vals.get(env_var, "")
        clean_val = raw_val.strip()
        if not clean_val:
            continue
        digest = hashlib.sha256(f"env:{provider}".encode("utf-8")).hexdigest()[:6]
        entries.append(
            Entry(
                id=f"key_{digest}",
                provider=provider,
                label=f"{provider} (env)",
                model=cfg["default_model"],
                key=clean_val,
                source="env",
                created_at="",
            )
        )

    return entries


def add_key(
    provider: str,
    key: str,
    label: str = "",
    model: str = "",
) -> Entry:
    """Validate and persist a new API key in <data>/keys.json."""
    if provider not in PROVIDERS:
        raise ValueError(f"Unknown provider: {provider!r}")

    if not isinstance(key, str):
        raise ValueError("key must be a string")
    clean_key = key.strip()
    if not (8 <= len(clean_key) <= 400):
        raise ValueError("key must be 8 to 400 characters")
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in clean_key):
        raise ValueError("key must not contain whitespace or control characters")

    clean_label = (label or "").strip()
    if len(clean_label) > 40:
        raise ValueError("label must be at most 40 characters")

    clean_model = (model or "").strip()
    if not clean_model:
        clean_model = PROVIDERS[provider]["default_model"]
    if not (1 <= len(clean_model) <= 100):
        raise ValueError("model must be 1 to 100 characters")

    records = _load_file_records()
    if not clean_label:
        same_provider = sum(1 for r in records if r.get("provider") == provider)
        clean_label = f"{provider} {same_provider + 1}"

    existing_ids = {str(r.get("id")) for r in records}
    key_id = f"key_{secrets.token_hex(3)}"
    while key_id in existing_ids:
        key_id = f"key_{secrets.token_hex(3)}"

    created_at = utc_now_iso()
    record = {
        "id": key_id,
        "provider": provider,
        "label": clean_label,
        "model": clean_model,
        "key": clean_key,
        "created_at": created_at,
    }
    records.append(record)
    _save_file_records(records)

    return Entry(
        id=key_id,
        provider=provider,
        label=clean_label,
        model=clean_model,
        key=clean_key,
        source="file",
        created_at=created_at,
    )


def get_entry(key_id: str) -> Entry:
    """Return an Entry by key_id or raise LookupError if absent."""
    validate_key_id(key_id)
    for entry in load_entries():
        if entry.id == key_id:
            return entry
    raise LookupError(f"Key not found: {key_id}")


def delete_key(key_id: str) -> None:
    """Delete a file-backed key; raises ValueError for env keys or LookupError if missing."""
    entry = get_entry(key_id)
    if entry.source == "env":
        raise ValueError("Key comes from the environment")

    records = _load_file_records()
    remaining = [r for r in records if r.get("id") != key_id]
    if len(remaining) == len(records):
        raise LookupError(f"Key not found: {key_id}")
    _save_file_records(remaining)

    with _state_lock:
        _runtime_state.pop(key_id, None)


def effective_state(entry: Entry) -> str:
    """Return the effective state of an entry, expiring cooldown/exhausted windows."""
    with _state_lock:
        st = _runtime_state.get(entry.id)
        if st is None:
            return "ok"
        state = str(st["state"])
        until = st["until"]
        if state in ("cooldown", "exhausted") and until is not None:
            if time.time() >= float(until):
                return "ok"
        return state


def usable(entry: Entry) -> bool:
    """Return True if the entry can be used for a request right now."""
    return effective_state(entry) == "ok"


def public_view(entry: Entry) -> dict[str, Any]:
    """Return a secret-free view of a key entry for API responses and the UI."""
    now = time.time()
    with _state_lock:
        st = dict(_runtime_state.get(entry.id) or _default_runtime_state())

    state = str(st["state"])
    until = st["until"]
    seconds_left = 0
    if state in ("cooldown", "exhausted") and until is not None:
        diff = float(until) - now
        if diff <= 0:
            state = "ok"
            seconds_left = 0
        else:
            seconds_left = int(math.ceil(diff))

    hint = "..." + entry.key[-4:] if len(entry.key) >= 4 else "..." + entry.key
    return {
        "id": entry.id,
        "provider": entry.provider,
        "label": entry.label,
        "model": entry.model,
        "source": entry.source,
        "key_hint": hint,
        "state": state,
        "seconds_left": seconds_left,
        "calls": int(st["calls"]),
        "prompt_tokens": int(st["prompt_tokens"]),
        "completion_tokens": int(st["completion_tokens"]),
        "last_error": st["last_error"],
    }
