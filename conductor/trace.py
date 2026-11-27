from __future__ import annotations

import hashlib
import json
import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from conductor.config import get_runs_dir
from conductor.redact import redact

RUN_ID_PATTERN = re.compile(r"^run_[0-9]{8}-[0-9]{6}_[0-9a-f]{4}$")
GENESIS_PREV_HASH = "0" * 64

_locks_guard = threading.Lock()
_run_locks: dict[str, threading.Lock] = {}


def validate_run_id(run_id: str) -> str:
    """Validate run_id format to prevent path traversal."""
    if not isinstance(run_id, str) or not RUN_ID_PATTERN.match(run_id):
        raise ValueError(f"Invalid run_id: {run_id!r}")
    return run_id


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format with milliseconds and Z."""
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def _trace_path(run_id: str) -> Path:
    validate_run_id(run_id)
    return get_runs_dir() / run_id / "trace.jsonl"


def _get_lock(path: Path) -> threading.Lock:
    key = os.path.normcase(os.path.abspath(path))
    with _locks_guard:
        lock = _run_locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _run_locks[key] = lock
        return lock


def _compute_hash(record_without_hash: dict[str, Any]) -> str:
    canonical = json.dumps(
        record_without_hash,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _read_last_record(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    last_line = ""
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            stripped = line.strip()
            if stripped:
                last_line = stripped
    if not last_line:
        return None
    return json.loads(last_line)


def append_record(
    run_id: str,
    type: str,
    actor: str,
    data: dict[str, Any],
) -> dict[str, Any]:
    """Append a redacted, hash-chained record to the run's trace.jsonl."""
    path = _trace_path(run_id)
    lock = _get_lock(path)
    clean_data = redact(data if data is not None else {})

    with lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        last = _read_last_record(path)
        if last is None:
            seq = 1
            prev_hash = GENESIS_PREV_HASH
        else:
            seq = int(last["seq"]) + 1
            prev_hash = str(last["hash"])

        record_base: dict[str, Any] = {
            "seq": seq,
            "ts": utc_now_iso(),
            "run_id": run_id,
            "type": type,
            "actor": actor,
            "data": clean_data,
            "prev_hash": prev_hash,
        }
        record_hash = _compute_hash(record_base)
        record = {**record_base, "hash": record_hash}

        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
            f.flush()

    return record


def read_records(run_id: str) -> list[dict[str, Any]]:
    """Read all trace records for a run."""
    path = _trace_path(run_id)
    if not path.exists():
        return []
    records: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            stripped = line.strip()
            if stripped:
                records.append(json.loads(stripped))
    return records


def verify_trace(run_id: str) -> dict[str, Any]:
    """Verify sequence continuity, prev_hash links, and SHA-256 hashes."""
    path = _trace_path(run_id)
    if not path.exists():
        return {"valid": False, "records": 0, "error": "trace file missing"}

    lines: list[str] = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            stripped = line.strip()
            if stripped:
                lines.append(stripped)

    expected_prev_hash = GENESIS_PREV_HASH
    for expected_seq, raw in enumerate(lines, start=1):
        try:
            rec = json.loads(raw)
        except json.JSONDecodeError:
            return {
                "valid": False,
                "records": expected_seq - 1,
                "error": f"seq {expected_seq}: invalid JSON",
            }

        if not isinstance(rec, dict) or rec.get("seq") != expected_seq:
            got_seq = rec.get("seq") if isinstance(rec, dict) else None
            return {
                "valid": False,
                "records": expected_seq - 1,
                "error": f"seq {expected_seq}: expected seq {expected_seq}, got {got_seq}",
            }

        if rec.get("prev_hash") != expected_prev_hash:
            return {
                "valid": False,
                "records": expected_seq - 1,
                "error": f"seq {expected_seq}: prev_hash mismatch",
            }

        body = {k: v for k, v in rec.items() if k != "hash"}
        if rec.get("hash") != _compute_hash(body):
            return {
                "valid": False,
                "records": expected_seq - 1,
                "error": f"seq {expected_seq}: hash mismatch",
            }

        expected_prev_hash = rec["hash"]

    return {"valid": True, "records": len(lines), "error": None}
