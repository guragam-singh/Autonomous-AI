from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any

from conductor.config import get_data_dir, get_runs_dir
from conductor.events import record_event
from conductor.proc import run_command
from conductor.runs import get_run, write_json_atomic
from conductor.trace import utc_now_iso, validate_run_id

REPO_ROOT: Path = Path(__file__).resolve().parent.parent

PICKER_CODE = """import sys
try:
    import tkinter
    from tkinter import filedialog
except Exception:
    sys.exit(3)
root = tkinter.Tk()
root.withdraw()
root.attributes("-topmost", True)
print(filedialog.askdirectory(title="Choose a folder for your project", mustexist=True) or "")
"""

_MARKER_FILENAME = ".conductor-workspace"
_RUN_ID_RE = re.compile(r"^run_[0-9]{8}-[0-9]{6}_[0-9a-f]{4}$")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


class WorkspaceError(Exception):
    """Raised when a project workspace folder is invalid or unusable."""


def slugify(title: str) -> str:
    """Convert a run title into a safe lowercase folder slug (max 40 chars)."""
    slug = _NON_ALNUM_RE.sub("-", title.lower()).strip("-")
    slug = slug[:40].strip("-")
    return slug or "project"


def _protected_system_roots() -> list[Path]:
    if os.name == "nt":
        roots: list[Path] = []
        for var in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData"):
            val = os.environ.get(var, "").strip()
            if val:
                roots.append(Path(val).resolve())
        return roots
    return [
        Path(p).resolve()
        for p in ("/etc", "/bin", "/sbin", "/usr", "/var", "/sys", "/proc", "/boot", "/dev")
    ]


def validate_parent(path_str: str) -> Path:
    """Validate a user-chosen parent folder against safety, git, and write rules."""
    if (
        not isinstance(path_str, str)
        or not path_str.strip()
        or len(path_str) > 240
        or "\x00" in path_str
        or "\n" in path_str
        or "\r" in path_str
    ):
        raise WorkspaceError("Invalid folder path")

    if os.name == "nt":
        if path_str.startswith("\\\\") or path_str.startswith("//"):
            raise WorkspaceError("UNC network paths are not allowed")
        if not re.match(r"^[A-Za-z]:[\\/]", path_str):
            raise WorkspaceError("Path must be an absolute path with a drive letter")
    else:
        if not Path(path_str).is_absolute():
            raise WorkspaceError("Path must be absolute")

    resolved = Path(path_str).resolve()
    if not resolved.exists() or not resolved.is_dir():
        raise WorkspaceError("Folder does not exist or is not a directory")

    if str(resolved) == resolved.anchor:
        raise WorkspaceError("Cannot use a drive root or filesystem root")

    norm_resolved = Path(os.path.normcase(str(resolved)))
    for prot in _protected_system_roots():
        norm_prot = Path(os.path.normcase(str(prot)))
        if norm_resolved == norm_prot or norm_resolved.is_relative_to(norm_prot):
            raise WorkspaceError("Cannot use a protected system folder")

    norm_repo = Path(os.path.normcase(str(REPO_ROOT.resolve())))
    if norm_resolved == norm_repo or norm_resolved.is_relative_to(norm_repo):
        raise WorkspaceError("Cannot use a folder inside the Conductor repository")

    for ancestor in (resolved, *resolved.parents):
        if (ancestor / ".git").exists():
            raise WorkspaceError("That folder is inside an existing git repository")

    probe = resolved / ".conductor-write-test"
    try:
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
    except OSError as exc:
        raise WorkspaceError(f"Folder is not writable: {exc}") from exc

    return resolved


def _is_empty_or_marker_only(path: Path, run_id: str | None = None) -> bool:
    if not path.exists():
        return True
    if not path.is_dir():
        return False
    children = list(path.iterdir())
    if not children:
        return True
    if len(children) == 1 and children[0].name == _MARKER_FILENAME and children[0].is_file():
        content = children[0].read_text(encoding="utf-8", errors="replace").strip()
        if run_id is not None:
            return content in ("", run_id)
        return content == "" or bool(_RUN_ID_RE.match(content))
    return False


def plan_project_folder(
    parent: str,
    title: str,
    run_id: str | None = None,
) -> Path:
    """Pick a free <parent>/<slug> project folder for a run."""
    parent_path = validate_parent(parent)
    base_slug = slugify(title)
    suffixes: list[int | None] = [None, 2, 3, 4, 5, 6, 7, 8, 9]
    for suffix in suffixes:
        name = base_slug if suffix is None else f"{base_slug}-{suffix}"
        candidate = parent_path / name
        if _is_empty_or_marker_only(candidate, run_id=run_id):
            return candidate
    raise WorkspaceError("No free folder name for this project in that folder")


def get_workspace(run_id: str) -> Path:
    """Return the project workspace path for run_id (custom folder or run folder)."""
    validate_run_id(run_id)
    run_folder = get_runs_dir() / run_id
    state_file = run_folder / "state.json"
    if state_file.is_file():
        try:
            data = json.loads(state_file.read_text(encoding="utf-8"))
            ws = data.get("workspace")
            if isinstance(ws, str) and ws.strip():
                return Path(ws)
        except (OSError, json.JSONDecodeError):
            pass
    return run_folder


workspace_root = get_workspace


def repo_dir(run_id: str) -> Path:
    return get_workspace(run_id) / "repo"


def worktrees_dir(run_id: str) -> Path:
    return get_workspace(run_id) / "worktrees"


def is_custom(run_id: str) -> bool:
    validate_run_id(run_id)
    return get_workspace(run_id).resolve() != (get_runs_dir() / run_id).resolve()


def marker_path(run_id: str) -> Path:
    return get_workspace(run_id) / _MARKER_FILENAME


def write_marker(run_id: str) -> None:
    path = marker_path(run_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"{run_id}\n", encoding="utf-8")


def marker_ok(run_id: str) -> bool:
    """Return True if default workspace, or marker matches run_id."""
    if not is_custom(run_id):
        return True
    path = marker_path(run_id)
    if not path.is_file():
        return False
    return path.read_text(encoding="utf-8", errors="replace").strip() == run_id


def check_usable(run_id: str) -> None:
    """Verify a custom workspace and its parent are still safe and clean before first sandbox creation."""
    if not is_custom(run_id):
        return
    ws = get_workspace(run_id)
    validate_parent(str(ws.parent))
    if not _is_empty_or_marker_only(ws, run_id=run_id):
        raise WorkspaceError("Project folder is not empty")


def set_workspace(
    run_id: str,
    parent: str | None,
    title: str | None = None,
) -> dict[str, Any]:
    """Update a run's workspace before the first sandbox is created."""
    run = get_run(run_id)
    sandbox_file = get_runs_dir() / run_id / "sandbox.json"
    if run.get("status") == "running" or sandbox_file.exists():
        raise WorkspaceError(
            "The project folder can only be changed before the first execution"
        )

    if parent is None or (isinstance(parent, str) and not parent.strip()):
        run["workspace"] = None
        custom = False
        folder_name: str | None = None
    else:
        target = plan_project_folder(
            parent,
            title if title is not None else str(run["title"]),
            run_id=run_id,
        )
        run["workspace"] = str(target)
        custom = True
        folder_name = target.name

    run["updated_at"] = utc_now_iso()
    write_json_atomic(get_runs_dir() / run_id / "state.json", run)
    record_event(
        run_id,
        "workspace_set",
        "user",
        {"custom": custom, "folder_name": folder_name},
    )
    return {"folder": str(get_workspace(run_id)), "custom": custom}


async def pick_folder() -> str | None:
    """Open a native OS folder picker dialog in a subprocess."""
    res = await run_command(
        [sys.executable, "-c", PICKER_CODE],
        cwd=get_data_dir(),
        timeout=300.0,
    )
    if res.returncode == 3 or res.timed_out or res.returncode != 0:
        raise WorkspaceError("Folder dialog not available; type the path instead")
    chosen = res.stdout.strip()
    if not chosen:
        return None
    return os.path.normpath(chosen)
