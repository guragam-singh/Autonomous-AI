from __future__ import annotations

import copy
import json
import re
import threading
from pathlib import Path
from typing import Any

from conductor.config import get_data_dir
from conductor.runs import write_json_atomic
from conductor.trace import utc_now_iso

_MODEL_NAME_RE = re.compile(r"^[A-Za-z0-9._:/\-]{1,80}$")
_CLI_BRAIN_RE = re.compile(r"^cli:([a-z][a-z0-9_-]{1,20})$")
_VALID_TIERS = {"cheap", "standard", "strong"}
_VALID_EFFORTS = {"minimal", "low", "medium", "high", "xhigh", "max", "ultra"}
_ALLOWED_PATCH_KEYS = {
    "setup_complete",
    "brain",
    "efficient_mode",
    "default_parent_dir",
    "model_profiles",
    "max_parallel",
    "role_preferences",
}

_DEFAULTS: dict[str, Any] = {
    "setup_complete": False,
    "brain": "auto",
    "efficient_mode": True,
    "default_parent_dir": None,
    "max_parallel": 1,
    "role_preferences": {},
    "custom_agents": [],
    "agent_tests": {},
    "model_profiles": {},
}

_settings_lock = threading.RLock()


def _settings_path() -> Path:
    return get_data_dir() / "settings.json"


def _load_unlocked() -> dict[str, Any]:
    result = copy.deepcopy(_DEFAULTS)
    path = _settings_path()
    if not path.is_file():
        return result
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return result
    if not isinstance(raw, dict):
        return result
    for key in _DEFAULTS:
        if key in raw:
            result[key] = raw[key]

    profiles = result.get("model_profiles")
    if isinstance(profiles, dict) and profiles:
        from conductor.adapters import get_cached_model_ids

        cleaned_profiles = copy.deepcopy(profiles)
        for agent_name, tiers_raw in list(cleaned_profiles.items()):
            if not isinstance(tiers_raw, dict):
                continue
            cached_ids = get_cached_model_ids(str(agent_name))
            if cached_ids is None:
                continue
            for tier, entry in list(tiers_raw.items()):
                if isinstance(entry, dict):
                    model_val = entry.get("model")
                    if isinstance(model_val, str) and model_val and model_val not in cached_ids:
                        entry["model"] = None
        result["model_profiles"] = cleaned_profiles

    return result


def load_settings() -> dict[str, Any]:
    """Read settings.json merged over defaults (unknown keys dropped)."""
    with _settings_lock:
        return _load_unlocked()


def _validate_brain(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("brain must be a string")
    if value in ("auto", "api", "mock"):
        return value
    match = _CLI_BRAIN_RE.match(value)
    if not match:
        raise ValueError(f"Invalid brain setting: {value!r}")
    agent_name = match.group(1)
    from conductor.adapters import all_specs

    if agent_name not in all_specs():
        raise ValueError(f"Unknown CLI brain agent: {agent_name!r}")
    return value


def _validate_model_profiles(
    raw: Any,
    existing: dict[str, Any],
) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("model_profiles must be an object")

    from conductor.adapters import all_specs

    specs = all_specs()
    merged = copy.deepcopy(existing)

    for agent_name, tiers_raw in raw.items():
        if agent_name not in specs:
            raise ValueError(f"Unknown agent in model_profiles: {agent_name!r}")
        if not isinstance(tiers_raw, dict):
            raise ValueError(
                f"model_profiles[{agent_name!r}] must be an object"
            )
        agent_profile: dict[str, dict[str, str | None]] = {}
        for tier, entry in tiers_raw.items():
            if tier not in _VALID_TIERS:
                raise ValueError(
                    f"Invalid tier {tier!r} for {agent_name!r}"
                )
            if not isinstance(entry, dict):
                raise ValueError(
                    f"model_profiles[{agent_name!r}][{tier!r}] must be an object"
                )
            extra = set(entry.keys()) - {"model", "effort"}
            if extra:
                raise ValueError(
                    f"Unexpected keys in model profile: {sorted(extra)}"
                )
            raw_model = entry.get("model")
            if raw_model is None or raw_model == "":
                model_val: str | None = None
            elif isinstance(raw_model, str) and _MODEL_NAME_RE.match(raw_model):
                model_val = raw_model
            else:
                raise ValueError(
                    f"Invalid model name for {agent_name}.{tier}: {raw_model!r}"
                )

            raw_effort = entry.get("effort")
            if raw_effort is None or raw_effort == "":
                effort_val: str | None = None
            elif isinstance(raw_effort, str) and raw_effort in _VALID_EFFORTS:
                effort_val = raw_effort
            else:
                raise ValueError(
                    f"Invalid effort for {agent_name}.{tier}: {raw_effort!r}"
                )

            agent_profile[tier] = {"model": model_val, "effort": effort_val}
        merged[agent_name] = agent_profile

    return merged


def update_settings(patch: dict[str, Any]) -> dict[str, Any]:
    """Validate and apply a settings patch atomically."""
    if not isinstance(patch, dict):
        raise ValueError("patch must be an object")
    unknown = set(patch.keys()) - _ALLOWED_PATCH_KEYS
    if unknown:
        raise ValueError(f"Unknown settings keys: {', '.join(sorted(unknown))}")

    from conductor.workspace import WorkspaceError, validate_parent

    with _settings_lock:
        current = _load_unlocked()

        if "setup_complete" in patch:
            if not isinstance(patch["setup_complete"], bool):
                raise ValueError("setup_complete must be a boolean")
            current["setup_complete"] = patch["setup_complete"]

        if "efficient_mode" in patch:
            if not isinstance(patch["efficient_mode"], bool):
                raise ValueError("efficient_mode must be a boolean")
            current["efficient_mode"] = patch["efficient_mode"]

        if "brain" in patch:
            current["brain"] = _validate_brain(patch["brain"])

        if "default_parent_dir" in patch:
            raw_parent = patch["default_parent_dir"]
            if raw_parent is None or (
                isinstance(raw_parent, str) and not raw_parent.strip()
            ):
                current["default_parent_dir"] = None
            else:
                try:
                    resolved = validate_parent(raw_parent)
                except WorkspaceError as exc:
                    raise ValueError(str(exc)) from exc
                current["default_parent_dir"] = str(resolved)

        if "model_profiles" in patch:
            current["model_profiles"] = _validate_model_profiles(
                patch["model_profiles"],
                current.get("model_profiles", {}),
            )

        if "max_parallel" in patch:
            mp = patch["max_parallel"]
            if not isinstance(mp, int) or isinstance(mp, bool) or not (1 <= mp <= 4):
                raise ValueError("max_parallel must be an integer between 1 and 4")
            current["max_parallel"] = mp

        if "role_preferences" in patch:
            rp = patch["role_preferences"]
            if not isinstance(rp, dict):
                raise ValueError("role_preferences must be an object")
            cleaned_rp: dict[str, list[str]] = {}
            for role_key, raw_agents in rp.items():
                rkey = str(role_key).strip().lower()
                if not rkey or len(rkey) > 30:
                    raise ValueError(f"Invalid role key in role_preferences: {role_key!r}")
                items = [raw_agents] if isinstance(raw_agents, str) else raw_agents
                if not isinstance(items, list):
                    raise ValueError(f"role_preferences[{role_key!r}] must be a list of agent names")
                cleaned_list: list[str] = []
                for ag in items:
                    if not isinstance(ag, str) or not ag.strip():
                        raise ValueError(f"Invalid agent name in role_preferences[{role_key!r}]")
                    cleaned_list.append(ag.strip().lower())
                if cleaned_list:
                    cleaned_rp[rkey] = cleaned_list
            current["role_preferences"] = cleaned_rp

        write_json_atomic(_settings_path(), current)
        return copy.deepcopy(current)


def record_agent_test(
    name: str,
    ok: bool,
    seconds: float,
    *,
    brain_ok: bool | None = None,
    variant: int = 0,
    reason: str | None = None,
) -> None:
    """Persist the latest smoke-test result for an agent."""
    with _settings_lock:
        current = _load_unlocked()
        tests = dict(current.get("agent_tests") or {})
        tests[name] = {
            "ok": bool(ok),
            "brain_ok": brain_ok,
            "variant": int(variant),
            "reason": reason,
            "at": utc_now_iso(),
            "seconds": round(float(seconds), 1),
        }
        current["agent_tests"] = tests
        write_json_atomic(_settings_path(), current)


def add_custom_agent(entry: dict[str, Any]) -> dict[str, Any]:
    """Validate and append a custom agent entry in settings.json."""
    from conductor.adapters import clear_agent_cache, validate_custom_agent

    with _settings_lock:
        current = _load_unlocked()
        cleaned = validate_custom_agent(entry)
        custom_list = list(current.get("custom_agents") or [])
        custom_list.append(cleaned)
        current["custom_agents"] = custom_list
        write_json_atomic(_settings_path(), current)
        clear_agent_cache()
        return copy.deepcopy(cleaned)


def remove_custom_agent(name: str) -> None:
    """Remove a custom agent and clean up its tests, profile, and brain selection."""
    from conductor.adapters import clear_agent_cache

    with _settings_lock:
        current = _load_unlocked()
        custom_list = list(current.get("custom_agents") or [])
        remaining = [item for item in custom_list if item.get("name") != name]
        if len(remaining) == len(custom_list):
            raise LookupError(f"Custom agent not found: {name}")

        current["custom_agents"] = remaining
        tests = dict(current.get("agent_tests") or {})
        tests.pop(name, None)
        current["agent_tests"] = tests

        profiles = dict(current.get("model_profiles") or {})
        profiles.pop(name, None)
        current["model_profiles"] = profiles

        if current.get("brain") == f"cli:{name}":
            current["brain"] = "auto"

        write_json_atomic(_settings_path(), current)
        clear_agent_cache()
