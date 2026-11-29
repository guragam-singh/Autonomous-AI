from __future__ import annotations

import copy
import json
import os
import re
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from conductor.config import (
    FAILURE_CONTEXT_CHARS,
    LOG_CAP_BYTES,
    MAX_ATTEMPTS,
    OUTPUT_TAIL_CHARS,
    PROMPT_SPEC_CHARS,
    get_data_dir,
    get_runs_dir,
)
from conductor.gitops import ensure_inside
from conductor.proc import run_command, safe_env
from conductor.redact import redact
from conductor.settings import load_settings
from conductor.stop import get_stop_state
from conductor.trace import RUN_ID_PATTERN, utc_now_iso
from conductor.workers import Job, MockWorker, WorkerAdapter, WorkerResult

_AGENT_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{1,20}$")
_FLAG_RE = re.compile(r"^--?[A-Za-z0-9][A-Za-z0-9_-]{0,30}$")
_ENV_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
_MODEL_TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/\-]{0,79}$")
_VALID_TIERS = ("cheap", "standard", "strong")
_VALID_EFFORTS = {"minimal", "low", "medium", "high", "xhigh", "max", "ultra"}
_RESERVED_AGENT_NAMES = {"mock", "auto", "api", "all"}

# Heuristic only: model names change; the user always confirms
CHEAP_WORDS = ("luna", "hydrogen", "mini", "nano", "flash", "lite", "fast", "haiku", "spark", "small")
STRONG_WORDS = ("astra", "neon", "carbon", "opus", "ultra", "max", "heavy", "pro")
STANDARD_WORDS = ("sol", "sonnet", "standard", "grok")

_RULE_LINE_RE = re.compile(r"^[\s\-=_|+─│┌┐└┘├┤┬┴┼]+$")
_BULLET_PREFIX_RE = re.compile(r"^(?:[-*•>]\s+|\d+[.)]\s+)")
_RETIRED_WORDS = ("retired", "deprecated", "legacy", "unavailable", "leaving", "not available")
_MODELS_CACHE_TTL = 600.0
_models_cache: dict[str, tuple[float, dict[str, Any]]] = {}


@dataclass(frozen=True)
class AgentSpec:
    name: str
    executable: str
    base_args: tuple[str, ...]
    env_allow: tuple[str, ...]
    version_args: tuple[str, ...]
    display_name: str = ""
    model_flag: str | None = None
    effort_flag: str | None = None
    effort_format: str | None = None
    effort_args: tuple[str, ...] = ()
    efforts: tuple[str, ...] = ()
    arg_variants: tuple[tuple[str, ...], ...] = ()
    list_models_args: tuple[str, ...] | None = None
    custom: bool = False


# EDIT HERE if your CLI needs different flags.
AGENT_SPECS: dict[str, AgentSpec] = {
    "codex": AgentSpec(
        "codex",
        "codex",
        ("exec", "--sandbox", "workspace-write"),
        ("OPENAI_API_KEY",),
        ("--version",),
        display_name="Codex CLI",
        model_flag="-m",
        effort_flag="-c",
        effort_format="model_reasoning_effort={effort}",
        effort_args=("-c", "model_reasoning_effort={effort}"),
        efforts=("low", "medium", "high", "xhigh", "max", "ultra"),
        list_models_args=("debug", "models"),
    ),
    "cursor": AgentSpec(
        "cursor",
        "agent",
        ("-p", "--force", "--trust"),
        ("CURSOR_API_KEY",),
        ("--version",),
        display_name="Cursor CLI",
        model_flag="--model",
        arg_variants=(("-p", "--force"),),
        list_models_args=("models",),
    ),
    "antigravity": AgentSpec(
        "antigravity",
        "agy",
        ("--dangerously-skip-permissions", "-p"),
        (),
        ("--version",),
        display_name="Antigravity CLI",
        model_flag="--model",
        effort_flag="--effort",
        effort_args=("--effort", "{effort}"),
        efforts=("low", "medium", "high", "xhigh", "max"),
        arg_variants=(("--mode", "accept-edits", "-p"),),
        list_models_args=("models",),
    ),
    "claude": AgentSpec(
        "claude",
        "claude",
        ("-p", "--dangerously-skip-permissions"),
        ("ANTHROPIC_API_KEY",),
        ("--version",),
        display_name="Claude Code",
        model_flag="--model",
        effort_flag="--effort",
    ),
    "gemini": AgentSpec(
        "gemini",
        "gemini",
        ("-p", "--yolo"),
        ("GEMINI_API_KEY",),
        ("--version",),
        display_name="Gemini CLI",
        model_flag="-m",
    ),
    "opencode": AgentSpec(
        "opencode",
        "opencode",
        ("run",),
        ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY"),
        ("--version",),
        display_name="OpenCode CLI",
        model_flag="-m",
    ),
}

RATE_LIMIT_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"rate[ _-]?limit", re.IGNORECASE),
    re.compile(r"\b429\b", re.IGNORECASE),
    re.compile(r"too many requests", re.IGNORECASE),
    re.compile(r"\bquota\b", re.IGNORECASE),
    re.compile(r"usage limit", re.IGNORECASE),
    re.compile(r"resource[_ ]exhausted", re.IGNORECASE),
    re.compile(r"exceeded your (current )?(quota|usage|limit)", re.IGNORECASE),
    re.compile(r"limit reached", re.IGNORECASE),
]

_AGENT_CACHE_TTL = 60.0
_agent_cache: tuple[float, list[dict[str, Any]]] | None = None


def clear_agent_cache() -> None:
    """Clear the cached agent detection results."""
    global _agent_cache
    _agent_cache = None


def clear_model_cache() -> None:
    """Clear cached live model catalogs for all agents."""
    _models_cache.clear()


def get_cached_model_ids(name: str) -> set[str] | None:
    """Return cached non-empty model ids for an agent without invoking any CLI, or None."""
    entry = _models_cache.get(name)
    if entry is None:
        return None
    ts, data = entry
    if (time.monotonic() - ts) >= _MODELS_CACHE_TTL:
        return None
    if not data.get("parsed"):
        return None
    models = data.get("models") or []
    if not models:
        return None
    return {str(m["id"]) for m in models if isinstance(m, dict) and m.get("id")}


def validate_custom_agent(entry: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize a user-defined CLI agent specification."""
    if not isinstance(entry, dict):
        raise ValueError("Custom agent entry must be an object")

    raw_name = entry.get("name")
    if not isinstance(raw_name, str) or not _AGENT_NAME_RE.match(raw_name):
        raise ValueError(
            "Agent name must be 2-21 chars matching ^[a-z][a-z0-9_-]{1,20}$"
        )
    if raw_name in _RESERVED_AGENT_NAMES or raw_name in AGENT_SPECS:
        raise ValueError(f"Agent name {raw_name!r} is reserved")

    existing_custom = load_settings().get("custom_agents") or []
    if any(item.get("name") == raw_name for item in existing_custom):
        raise ValueError(f"Custom agent {raw_name!r} already exists")

    raw_exe = entry.get("executable")
    if not isinstance(raw_exe, str) or not raw_exe.strip():
        raise ValueError("executable is required")
    executable = raw_exe.strip()
    if (
        len(executable) > 200
        or any(c in executable for c in ("\x00", "\n", "\r"))
        or any(c in executable for c in ("&", "|", ";", ">", "<", "`", "$"))
    ):
        raise ValueError("executable contains invalid characters")

    def _clean_arg_list(val: Any, field_name: str, default: list[str], limit: int) -> list[str]:
        if val is None:
            return list(default)
        if not isinstance(val, list) or len(val) > limit:
            raise ValueError(f"{field_name} must be a list of at most {limit} strings")
        out: list[str] = []
        for item in val:
            if not isinstance(item, str) or not item or len(item) > 80:
                raise ValueError(f"Each entry in {field_name} must be 1-80 chars")
            if any(c in item for c in ("\x00", "\n", "\r")):
                raise ValueError(f"{field_name} entries cannot contain newlines or NUL")
            out.append(item)
        return out

    base_args = _clean_arg_list(entry.get("base_args"), "base_args", [], 12)
    version_args = _clean_arg_list(
        entry.get("version_args"), "version_args", ["--version"], 6
    )

    raw_env = entry.get("env_allow")
    if raw_env is None:
        env_allow: list[str] = []
    else:
        if not isinstance(raw_env, list) or len(raw_env) > 10:
            raise ValueError("env_allow must be a list of at most 10 variable names")
        env_allow = []
        for var in raw_env:
            if not isinstance(var, str) or not _ENV_NAME_RE.match(var):
                raise ValueError(f"Invalid env var name in env_allow: {var!r}")
            env_allow.append(var)

    def _clean_flag(val: Any, field_name: str) -> str | None:
        if val is None or val == "":
            return None
        if not isinstance(val, str) or not _FLAG_RE.match(val.strip()):
            raise ValueError(f"Invalid CLI flag for {field_name}: {val!r}")
        return val.strip()

    model_flag = _clean_flag(entry.get("model_flag"), "model_flag")
    effort_flag = _clean_flag(entry.get("effort_flag"), "effort_flag")

    raw_display = entry.get("display_name")
    if raw_display is None or (isinstance(raw_display, str) and not raw_display.strip()):
        display_name = raw_name
    elif isinstance(raw_display, str) and len(raw_display.strip()) <= 60:
        display_name = raw_display.strip()
    else:
        raise ValueError("display_name must be at most 60 characters")

    return {
        "name": raw_name,
        "display_name": display_name,
        "executable": executable,
        "base_args": base_args,
        "env_allow": env_allow,
        "version_args": version_args,
        "model_flag": model_flag,
        "effort_flag": effort_flag,
    }


def _spec_from_custom(entry: dict[str, Any]) -> AgentSpec:
    return AgentSpec(
        name=entry["name"],
        executable=entry["executable"],
        base_args=tuple(entry.get("base_args") or ()),
        env_allow=tuple(entry.get("env_allow") or ()),
        version_args=tuple(entry.get("version_args") or ("--version",)),
        display_name=str(entry.get("display_name") or entry["name"]),
        model_flag=entry.get("model_flag"),
        effort_flag=entry.get("effort_flag"),
        custom=True,
    )


def all_specs() -> dict[str, AgentSpec]:
    """Return built-in AGENT_SPECS merged with valid user-defined custom agents."""
    specs = dict(AGENT_SPECS)
    custom_list = load_settings().get("custom_agents") or []
    for entry in custom_list:
        if isinstance(entry, dict) and isinstance(entry.get("name"), str):
            name = entry["name"]
            if name not in specs:
                specs[name] = _spec_from_custom(entry)
    return specs


def get_spec(name: str) -> AgentSpec | None:
    """Return the AgentSpec for a built-in or custom agent name, if any."""
    return all_specs().get(name)


def effective_base_args(
    spec: AgentSpec,
    settings: dict[str, Any] | None = None,
) -> tuple[str, ...]:
    """Return the stored passing variant of base_args for spec, falling back to spec.base_args."""
    cfg = settings if settings is not None else load_settings()
    tests = cfg.get("agent_tests") or {}
    entry = tests.get(spec.name)
    idx = entry.get("variant", 0) if isinstance(entry, dict) else 0
    variants: list[tuple[str, ...]] = [spec.base_args, *spec.arg_variants]
    if isinstance(idx, int) and not isinstance(idx, bool) and 0 <= idx < len(variants):
        return variants[idx]
    return spec.base_args


def build_cli_argv(
    exe_path: str,
    spec: AgentSpec,
    base_args: tuple[str, ...],
    model_args: list[str],
    prompt_text: str,
) -> list[str]:
    """Build final CLI argument list with -p immediately preceding prompt when applicable."""
    if base_args and base_args[-1] == "-p" and spec.name in ("antigravity", "gemini"):
        return [exe_path, *base_args[:-1], *model_args, "-p", prompt_text]
    return [exe_path, *base_args, *model_args, prompt_text]


def find_executable(executable: str) -> str | None:
    """Locate an executable on PATH or common user CLI directories."""
    if not executable:
        return None
    direct = shutil.which(executable)
    if direct is not None:
        return direct

    candidate_path = Path(executable)
    if candidate_path.is_file():
        return str(candidate_path)

    if os.name == "nt":
        appdata = os.environ.get("APPDATA", "")
        userprofile = os.environ.get("USERPROFILE", "")
        localappdata = os.environ.get("LOCALAPPDATA", "")
        search_dirs = [
            Path(appdata) / "npm" if appdata else None,
            Path(userprofile) / ".local" / "bin" if userprofile else None,
            Path(localappdata) / "Programs" if localappdata else None,
        ]
        extensions = ("", ".exe", ".cmd", ".bat")
        for base in search_dirs:
            if base is None or not base.is_dir():
                continue
            for ext in extensions:
                probe = base / f"{executable}{ext}"
                if probe.is_file():
                    return str(probe)
    return None


def _read_agent_test_log(name: str) -> dict[str, Any] | None:
    log_file = get_data_dir() / "logs" / f"agent-test-{name}.json"
    if not log_file.is_file():
        return None
    try:
        data = json.loads(log_file.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def _overlay_agent_metadata(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    agent_tests = load_settings().get("agent_tests") or {}
    out: list[dict[str, Any]] = []
    for item in items:
        merged = dict(item)
        name = str(item["name"])
        log_data = _read_agent_test_log(name)
        test_info = agent_tests.get(name)
        merged["last_test"] = log_data
        if isinstance(test_info, dict):
            merged["tested"] = bool(test_info.get("ok"))
            merged["brain_ok"] = test_info.get("brain_ok")
        elif isinstance(log_data, dict):
            merged["tested"] = bool(log_data.get("ok"))
            merged["brain_ok"] = log_data.get("brain_ok")
        else:
            merged["tested"] = False
            merged["brain_ok"] = None
        out.append(merged)
    return out


async def detect_agents() -> list[dict[str, Any]]:
    """Detect configured built-in and custom agent CLIs and query their versions (cached 60s)."""
    global _agent_cache
    now = time.monotonic()
    if _agent_cache is not None and (now - _agent_cache[0]) < _AGENT_CACHE_TTL:
        return _overlay_agent_metadata(_agent_cache[1])

    data_dir = get_data_dir()
    results: list[dict[str, Any]] = []
    for spec in all_specs().values():
        exe_path = find_executable(spec.executable)
        found = exe_path is not None
        version: str | None = None
        if exe_path is not None:
            res = await run_command(
                [exe_path, *spec.version_args],
                cwd=data_dir,
                timeout=15.0,
                env=safe_env(allow=spec.env_allow),
            )
            lines = [
                line.strip()
                for line in res.output.splitlines()
                if line.strip()
            ]
            version = lines[0][:100] if lines else "unknown"
        results.append(
            {
                "name": spec.name,
                "display_name": spec.display_name or spec.name,
                "executable": spec.executable,
                "found": found,
                "path": exe_path,
                "version": version,
                "custom": spec.custom,
                "experimental": spec.name in ("cursor", "antigravity", "claude", "gemini", "opencode"),
                "model_flag": spec.model_flag,
                "effort_flag": spec.effort_flag,
                "efforts": list(spec.efforts),
                "supports_list_models": bool(spec.list_models_args),
            }
        )

    _agent_cache = (now, [dict(item) for item in results])
    return _overlay_agent_metadata(results)


def scan_path(limit: int = 200) -> list[dict[str, Any]]:
    """Scan PATH directories for executable files so users can discover CLIs."""
    specs = all_specs()
    exe_to_spec = {spec.executable.lower(): spec.name for spec in specs.values()}

    path_env = os.environ.get("PATH", "")
    seen_names: set[str] = set()
    entries: list[dict[str, Any]] = []
    win_exts = {".exe", ".cmd", ".bat"} if os.name == "nt" else None

    for raw_dir in path_env.split(os.pathsep):
        if not raw_dir.strip():
            continue
        directory = Path(raw_dir)
        if not directory.is_dir():
            continue
        try:
            children = list(directory.iterdir())
        except OSError:
            continue
        for child in children:
            if not child.is_file():
                continue
            if win_exts is not None:
                if child.suffix.lower() not in win_exts:
                    continue
                cmd_name = child.stem.lower()
            else:
                if not os.access(child, os.X_OK):
                    continue
                cmd_name = child.name
            if cmd_name in seen_names:
                continue
            seen_names.add(cmd_name)
            entries.append(
                {
                    "name": child.stem if win_exts is not None else child.name,
                    "path": str(child),
                    "known_as": exe_to_spec.get(cmd_name),
                }
            )
            if len(entries) >= limit:
                return sorted(entries, key=lambda item: item["name"].lower())

    return sorted(entries, key=lambda item: item["name"].lower())


def _find_model_dict_list(obj: Any, depth: int = 0) -> list[dict[str, Any]] | None:
    if depth > 3:
        return None
    if isinstance(obj, list):
        if obj and all(isinstance(x, dict) for x in obj):
            if any(any(k in x for k in ("slug", "id", "model")) for x in obj):
                return obj
        for item in obj:
            found = _find_model_dict_list(item, depth + 1)
            if found is not None:
                return found
    elif isinstance(obj, dict):
        for val in obj.values():
            found = _find_model_dict_list(val, depth + 1)
            if found is not None:
                return found
    return None


def _parse_models_json(raw_stdout: str) -> list[dict[str, Any]] | None:
    stripped = raw_stdout.strip()
    if not (stripped.startswith("{") or stripped.startswith("[")):
        return None
    data = json.loads(stripped)
    raw_list = _find_model_dict_list(data)
    if raw_list is None:
        return []

    has_all_priority = all(
        isinstance(item.get("priority"), (int, float))
        and not isinstance(item.get("priority"), bool)
        for item in raw_list
        if any(k in item for k in ("slug", "id", "model"))
    )
    ordered_items = (
        sorted(raw_list, key=lambda item: float(item.get("priority", 0)))
        if has_all_priority
        else raw_list
    )

    models: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for item in ordered_items:
        raw_id = item.get("slug") or item.get("id") or item.get("model")
        if not isinstance(raw_id, str):
            continue
        model_id = raw_id.strip()
        if not _MODEL_TOKEN_RE.match(model_id) or model_id in seen_ids:
            continue
        seen_ids.add(model_id)

        label_val = None
        for lk in ("display_name", "displayName", "name", "title"):
            cand = item.get(lk)
            if isinstance(cand, str) and cand.strip():
                label_val = cand.strip()
                break
        label = label_val or model_id
        hidden = ("visibility" in item) and (item.get("visibility") != "list")

        efforts: list[str] = []
        for k, v in item.items():
            kl = str(k).lower()
            if ("reasoning" in kl or "effort" in kl) and isinstance(v, list):
                for entry in v:
                    if isinstance(entry, str) and entry.strip():
                        if entry.strip() not in efforts:
                            efforts.append(entry.strip())
                    elif isinstance(entry, dict):
                        ev = entry.get("effort") or entry.get("level")
                        if isinstance(ev, str) and ev.strip() and ev.strip() not in efforts:
                            efforts.append(ev.strip())

        note_raw = item.get("description")
        note = str(note_raw).strip()[:120] if isinstance(note_raw, str) else ""

        models.append(
            {
                "id": model_id,
                "label": label,
                "hidden": hidden,
                "note": note,
                "efforts": efforts,
            }
        )
        if len(models) >= 120:
            break
    return models


def _parse_models_text(raw_text: str) -> list[dict[str, Any]]:
    models: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for raw_line in raw_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if _RULE_LINE_RE.match(line):
            continue
        if line.startswith("("):
            continue
        lower = line.lower()
        if "available models" in lower or "model id" in lower:
            continue

        cleaned = _BULLET_PREFIX_RE.sub("", line).strip()
        if not cleaned:
            continue

        if "|" in cleaned:
            cells = [c.strip() for c in cleaned.split("|") if c.strip()]
            if not cells:
                continue
            if (
                len(cells) >= 2
                and cells[0].lower() in ("id", "slug", "model")
                and cells[1].lower() in ("name", "label", "title", "description", "notes")
            ):
                continue
            model_id = cells[0]
            label = " ".join(cells[1:]).strip()
        else:
            parts = re.split(r"\s+", cleaned, maxsplit=1)
            model_id = parts[0].strip()
            rem = parts[1].strip() if len(parts) > 1 else ""
            label = rem.lstrip("-:–— \t").strip()

        if model_id.endswith(":"):
            continue
        if not _MODEL_TOKEN_RE.match(model_id):
            continue
        if model_id in seen_ids:
            continue
        seen_ids.add(model_id)

        if not label:
            label = model_id
        hidden = any(w in lower for w in _RETIRED_WORDS)
        models.append(
            {
                "id": model_id,
                "label": label,
                "hidden": hidden,
                "note": "",
                "efforts": [],
            }
        )
        if len(models) >= 120:
            break
    return models


async def list_models(name: str, refresh: bool = False) -> dict[str, Any]:
    """Fetch and parse live model catalog from an agent CLI (cached 600s)."""
    spec = get_spec(name)
    if spec is None:
        raise ValueError(f"Unknown agent: {name!r}")

    now = time.monotonic()
    if not refresh and name in _models_cache:
        ts, cached = _models_cache[name]
        if (now - ts) < _MODELS_CACHE_TTL:
            return copy.deepcopy(cached)

    fetched_at = utc_now_iso()
    if not spec.list_models_args:
        result: dict[str, Any] = {
            "models": [],
            "raw": "",
            "fetched_at": fetched_at,
            "error": None,
            "parsed": False,
        }
        _models_cache[name] = (now, copy.deepcopy(result))
        return result

    exe_path = find_executable(spec.executable)
    if exe_path is None:
        return {
            "models": [],
            "raw": "",
            "fetched_at": fetched_at,
            "error": f"{spec.name} CLI not found on PATH",
            "parsed": False,
        }

    res = await run_command(
        [exe_path, *spec.list_models_args],
        cwd=get_data_dir(),
        timeout=45.0,
        env=safe_env(allow=spec.env_allow),
    )
    raw_redacted = str(redact(res.output))[:3000]

    if res.timed_out:
        return {
            "models": [],
            "raw": raw_redacted,
            "fetched_at": fetched_at,
            "error": f"{spec.name} timed out listing models",
            "parsed": False,
        }

    if res.returncode != 0:
        lines = [ln.strip() for ln in res.output.splitlines() if ln.strip()]
        msg = str(redact(lines[-1]))[:200] if lines else f"exit code {res.returncode}"
        return {
            "models": [],
            "raw": raw_redacted,
            "fetched_at": fetched_at,
            "error": msg,
            "parsed": False,
        }

    models: list[dict[str, Any]] | None = None
    try:
        models = _parse_models_json(res.stdout)
    except (json.JSONDecodeError, ValueError):
        models = None

    if models is None:
        models = _parse_models_text(res.output)

    parsed = bool(models)
    result = {
        "models": models,
        "raw": raw_redacted,
        "fetched_at": fetched_at,
        "error": None if parsed else "No models found in CLI output",
        "parsed": parsed,
    }
    _models_cache[name] = (now, copy.deepcopy(result))
    return result


def suggest_tiers(models: list[dict[str, Any]]) -> dict[str, str | None]:
    """Heuristically suggest cheap, standard, and strong model ids from non-hidden models."""
    visible = [m for m in models if isinstance(m, dict) and not m.get("hidden") and m.get("id")]
    taken: set[str] = set()
    chosen: dict[str, str | None] = {"cheap": None, "standard": None, "strong": None}

    tier_keywords = (
        ("cheap", CHEAP_WORDS),
        ("strong", STRONG_WORDS),
        ("standard", STANDARD_WORDS),
    )
    for tier, words in tier_keywords:
        for item in visible:
            mid = str(item["id"])
            if mid in taken:
                continue
            hay = f"{mid} {item.get('label', '')}".lower()
            if any(w in hay for w in words):
                chosen[tier] = mid
                taken.add(mid)
                break
    return chosen


def resolve_model(
    agent_name: str,
    tier: str = "standard",
    settings: dict[str, Any] | None = None,
    *,
    ignore_efficient: bool = False,
) -> tuple[str | None, str | None]:
    """Resolve (model, effort) from user's saved model_profiles for an agent and tier."""
    if tier not in _VALID_TIERS:
        tier = "standard"

    cfg = settings if settings is not None else load_settings()
    if not ignore_efficient and not cfg.get("efficient_mode", True):
        return (None, None)

    profiles = cfg.get("model_profiles") or {}
    agent_profile = profiles.get(agent_name)
    if isinstance(agent_profile, dict):
        entry = agent_profile.get(tier)
        if isinstance(entry, dict):
            model_val = entry.get("model")
            effort_val = entry.get("effort")
            return (
                model_val.strip() if isinstance(model_val, str) and model_val.strip() else None,
                effort_val.strip() if isinstance(effort_val, str) and effort_val.strip() else None,
            )

    return (None, None)


def build_model_args(
    spec: AgentSpec,
    model: str | None,
    effort: str | None,
) -> list[str]:
    """Turn validated model/effort into CLI flags according to spec."""
    args: list[str] = []
    if isinstance(model, str) and model.strip() and spec.model_flag:
        clean_model = model.strip()
        if _MODEL_TOKEN_RE.match(clean_model):
            args.extend([spec.model_flag, clean_model])
    if (
        isinstance(effort, str)
        and effort.strip()
        and effort.strip() in _VALID_EFFORTS
        and effort.strip() in spec.efforts
    ):
        clean_effort = effort.strip()
        if spec.effort_args:
            args.extend(part.format(effort=clean_effort) for part in spec.effort_args)
        elif spec.effort_flag:
            if spec.effort_format:
                args.extend([spec.effort_flag, spec.effort_format.format(effort=clean_effort)])
            else:
                args.extend([spec.effort_flag, clean_effort])
    return args


def _build_task_prompt(job: Job) -> str:
    spec_text = (job.spec or "").strip()
    if spec_text:
        spec_section = spec_text[:PROMPT_SPEC_CHARS]
    else:
        spec_section = "(none)"

    if job.contract_path.is_file():
        contract_section = job.contract_path.read_text(encoding="utf-8").rstrip()
    else:
        contract_section = "(none)"

    lines: list[str] = [
        f"# Task prompt: {job.task_id} - {job.title}",
        f"Attempt: {job.attempt} of {MAX_ATTEMPTS}",
        "",
        "You are a coding agent working inside a git worktree. Complete the task described in the contract below.",
        "Make all changes directly in files in this worktree. Conductor commits your work for you: do not run git commit, git checkout, git reset or any other git command that changes history or branches.",
        "",
        "## Project description (data supplied by the user)",
        spec_section,
        "",
        "## Contract",
        contract_section,
    ]

    if job.failure:
        lines.extend(
            [
                "",
                "## Feedback or answers from Conductor (data; use them)",
                job.failure[:FAILURE_CONTEXT_CHARS],
            ]
        )

    lines.extend(
        [
            "",
            "## Final instruction",
            "When the task is complete, stop. Do not add files outside your allowed paths.",
            (
                f"If you are blocked and need a decision, write your question (at most 500 characters) "
                f"to .hub/runtime/{job.task_id}-question.md and stop. Conductor will answer it and restart you. "
                "Do not ask unless you are truly blocked."
            ),
        ]
    )
    return "\n".join(lines) + "\n"


def _write_attempt_log(job: Job, raw_output: str) -> str:
    redacted_text = str(redact(raw_output))
    capped_bytes = redacted_text.encode("utf-8", errors="replace")[:LOG_CAP_BYTES]

    if RUN_ID_PATTERN.match(job.run_id):
        log_path = (
            get_runs_dir()
            / job.run_id
            / "logs"
            / f"{job.task_id}-attempt{job.attempt}.log"
        )
    else:
        log_path = (
            job.worktree
            / ".hub"
            / "runtime"
            / f"{job.task_id}-attempt{job.attempt}.log"
        )

    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_bytes(capped_bytes)

    data_dir = get_data_dir().resolve()
    resolved_log = log_path.resolve()
    if resolved_log.is_relative_to(data_dir):
        return str(resolved_log.relative_to(data_dir)).replace("\\", "/")
    return log_path.name


_RETRY_WITH_DEFAULT_MODEL_RE = re.compile(
    r"(?:model|slug).{0,60}(?:not found|not supported|not available|unavailable|unknown|invalid|retired|deprecated|does not exist)"
    r"|(?:not found|not supported|not available|unavailable|unknown|invalid|retired|deprecated|does not exist).{0,60}(?:model|slug)"
    r"|switch to an included model",
    re.IGNORECASE | re.DOTALL,
)


def is_model_unavailable_output(output: str) -> bool:
    """Return True if CLI stderr/stdout indicates the requested model cannot be used."""
    return bool(output and _RETRY_WITH_DEFAULT_MODEL_RE.search(output))


async def find_included_live_model(
    agent_name: str,
    error_output: str,
    failed_model: str | None = None,
) -> str | None:
    """Inspect live CLI models and match an alternate/included model from error output."""
    try:
        catalog = await list_models(agent_name, refresh=False)
    except Exception:
        return None
    models = [
        m
        for m in (catalog.get("models") or [])
        if isinstance(m, dict) and m.get("id") and not m.get("hidden")
    ]
    if not models:
        return None

    low_err = (error_output or "").lower()
    # Prefer live models whose id or label appears directly in the CLI's error hint (e.g. 'includes ... and Auto').
    candidates: list[str] = []
    for item in models:
        mid = str(item["id"])
        if failed_model and mid == failed_model:
            continue
        label = str(item.get("label") or "").lower()
        clean_label = re.sub(r"\s*\(.*?\)\s*", "", label).strip()
        if mid.lower() == "auto" and "auto" in low_err:
            candidates.insert(0, mid)
        elif clean_label and len(clean_label) >= 3 and clean_label in low_err:
            candidates.append(mid)

    if candidates:
        return candidates[0]
    for item in models:
        mid = str(item["id"])
        if mid.lower() == "auto" and mid != failed_model:
            return mid
    return None


def _find_rate_limit_line(text: str) -> str | None:
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if any(pattern.search(stripped) for pattern in RATE_LIMIT_PATTERNS):
            return stripped
    return None


class CliWorker:
    """Headless CLI coding-agent worker adapter."""

    def __init__(self, spec: AgentSpec) -> None:
        self.spec = spec
        self.name = spec.name

    async def run(self, job: Job) -> WorkerResult:
        prompt_path = ensure_inside(
            job.worktree / ".hub" / "runtime" / f"{job.task_id}-prompt.md",
            job.worktree,
        )
        prompt_path.parent.mkdir(parents=True, exist_ok=True)
        prompt_path.write_bytes(_build_task_prompt(job).encode("utf-8"))

        exe_path = find_executable(self.spec.executable)
        if exe_path is None:
            return WorkerResult(
                "error",
                f"{self.spec.name} CLI not found on PATH",
                tier=job.tier,
            )

        tier = job.tier if job.tier in _VALID_TIERS else "standard"
        model, effort = resolve_model(self.spec.name, tier)
        extra_args = build_model_args(self.spec, model, effort)
        base_args = effective_base_args(self.spec)

        fixed_prompt = (
            f"Read the file .hub/runtime/{job.task_id}-prompt.md "
            "and complete the task it describes. Follow its rules exactly."
        )
        argv = build_cli_argv(exe_path, self.spec, base_args, extra_args, fixed_prompt)

        res = await run_command(
            argv,
            cwd=job.worktree,
            timeout=job.timeout,
            env=safe_env(allow=self.spec.env_allow),
            should_stop=lambda: get_stop_state()["stop_requested"],
        )

        if (
            res.returncode != 0
            and not res.stopped
            and not res.timed_out
            and is_model_unavailable_output(res.output)
        ):
            failed_model = model
            alt_model = (
                await find_included_live_model(
                    self.spec.name, res.output, failed_model
                )
                if self.spec.model_flag
                else None
            )
            fallback_args: list[str] | None = None
            if alt_model:
                model = alt_model
                fallback_args = build_model_args(self.spec, alt_model, None)
            elif extra_args:
                model = None
                fallback_args = []

            if fallback_args is not None:
                retry_argv = build_cli_argv(
                    exe_path, self.spec, base_args, fallback_args, fixed_prompt
                )
                res = await run_command(
                    retry_argv,
                    cwd=job.worktree,
                    timeout=job.timeout,
                    env=safe_env(allow=self.spec.env_allow),
                    should_stop=lambda: get_stop_state()["stop_requested"],
                )

        rel_log = _write_attempt_log(job, res.output)
        output_tail = str(redact(res.output[-OUTPUT_TAIL_CHARS:]))

        if res.stopped:
            return WorkerResult(
                "error",
                "stop requested",
                output_tail=output_tail,
                log=rel_log,
                tier=tier,
                model=model,
            )

        if res.timed_out:
            return WorkerResult(
                "timeout",
                f"{self.spec.name} timed out after {int(job.timeout)}s",
                output_tail=output_tail,
                log=rel_log,
                tier=tier,
                model=model,
            )

        if res.returncode != 0:
            rate_line = _find_rate_limit_line(res.output)
            if rate_line is not None:
                return WorkerResult(
                    "rate_limited",
                    str(redact(rate_line))[:200],
                    output_tail=output_tail,
                    log=rel_log,
                    tier=tier,
                    model=model,
                )
            lines = [
                line.strip()
                for line in res.output.splitlines()
                if line.strip()
            ]
            tail_line = str(redact(lines[-1]))[:150] if lines else "no output"
            return WorkerResult(
                "error",
                f"{self.spec.name} exited with code {res.returncode}: {tail_line}",
                output_tail=output_tail,
                log=rel_log,
                tier=tier,
                model=model,
            )

        return WorkerResult(
            "ok",
            f"{self.spec.name} finished",
            output_tail=output_tail,
            log=rel_log,
            tier=tier,
            model=model,
        )


def get_worker(name: str, scenario: str = "clean") -> WorkerAdapter:
    """Return a WorkerAdapter instance for 'mock' or a configured agent CLI."""
    if name == "mock":
        return MockWorker(scenario)
    spec = get_spec(name)
    if spec is not None:
        return CliWorker(spec)
    raise ValueError(f"Unknown worker: {name!r}")
