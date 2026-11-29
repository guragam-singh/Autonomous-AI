from __future__ import annotations

import hashlib
import json
import os
import secrets
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from conductor.config import get_runs_dir
from conductor.events import record_event
from conductor.trace import utc_now_iso, validate_run_id

VALID_STATUSES = {"created", "planned", "running", "completed", "stopped", "failed"}


def _run_dir(run_id: str) -> Path:
    validate_run_id(run_id)
    return get_runs_dir() / run_id


def _state_path(run_id: str) -> Path:
    return _run_dir(run_id) / "state.json"


def write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2, ensure_ascii=False)
            f.write("\n")
            f.flush()
        os.replace(tmp_path, path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def _generate_run_id() -> str:
    runs_dir = get_runs_dir()
    for _ in range(16):
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        candidate = f"run_{stamp}_{secrets.token_hex(2)}"
        if not (runs_dir / candidate).exists():
            return candidate
    raise RuntimeError("Failed to generate a unique run_id")


def create_run(
    title: str,
    spec: str,
    parent_dir: str | None = None,
) -> dict[str, Any]:
    """Create a new run folder, state.json, and initial trace record."""
    if not isinstance(title, str) or not isinstance(spec, str):
        raise ValueError("title and spec must be strings")

    title_clean = title.strip()
    if not (1 <= len(title_clean) <= 100):
        raise ValueError("title must be 1 to 100 non-whitespace characters")

    spec_stripped = spec.strip()
    if not spec_stripped or not (1 <= len(spec) <= 20000):
        raise ValueError("spec must be non-empty and at most 20000 characters")

    from conductor.settings import load_settings
    from conductor.workspace import plan_project_folder

    effective_parent: str | None = None
    if parent_dir is not None and str(parent_dir).strip():
        effective_parent = str(parent_dir).strip()
    else:
        default_parent = load_settings().get("default_parent_dir")
        if isinstance(default_parent, str) and default_parent.strip():
            effective_parent = default_parent.strip()

    workspace_path: str | None = None
    folder_name: str | None = None
    if effective_parent is not None:
        planned_ws = plan_project_folder(effective_parent, title_clean)
        workspace_path = str(planned_ws)
        folder_name = planned_ws.name

    run_id = _generate_run_id()
    now = utc_now_iso()
    run: dict[str, Any] = {
        "id": run_id,
        "title": title_clean,
        "spec": spec,
        "status": "created",
        "workspace": workspace_path,
        "created_at": now,
        "updated_at": now,
    }

    write_json_atomic(_state_path(run_id), run)
    record_event(
        run_id,
        "run_created",
        "user",
        {
            "title": title_clean,
            "spec_chars": len(spec),
            "spec_sha256": hashlib.sha256(spec.encode("utf-8")).hexdigest(),
        },
    )
    if workspace_path is not None:
        record_event(
            run_id,
            "workspace_set",
            "user",
            {"custom": True, "folder_name": folder_name},
        )
    return run


def list_runs() -> list[dict[str, Any]]:
    """Return all runs ordered newest first."""
    runs_dir = get_runs_dir()
    runs: list[dict[str, Any]] = []
    for entry in runs_dir.iterdir():
        if not entry.is_dir():
            continue
        try:
            validate_run_id(entry.name)
        except ValueError:
            continue
        state_file = entry / "state.json"
        if not state_file.is_file():
            continue
        runs.append(json.loads(state_file.read_text(encoding="utf-8")))

    runs.sort(key=lambda r: (r.get("created_at", ""), r.get("id", "")), reverse=True)
    return runs


def get_run(run_id: str) -> dict[str, Any]:
    """Return a single run by id, or raise LookupError if missing."""
    state_file = _state_path(run_id)
    if not state_file.is_file():
        raise LookupError(f"Run not found: {run_id}")
    return json.loads(state_file.read_text(encoding="utf-8"))


def update_status(run_id: str, status: str) -> dict[str, Any]:
    """Update a run's status atomically and return the updated record."""
    if status not in VALID_STATUSES:
        raise ValueError(f"Invalid status: {status!r}")
    run = get_run(run_id)
    run["status"] = status
    run["updated_at"] = utc_now_iso()
    write_json_atomic(_state_path(run_id), run)
    return run
