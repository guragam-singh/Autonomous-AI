"""Role-aware multi-agent assignment based on availability, preferences, and 14-day usage."""

from __future__ import annotations

from typing import Any

import conductor.adapters as adapters
import conductor.usage as usage_store
from conductor.plan import Plan
from conductor.settings import load_settings


def eligible_agents(
    settings: dict[str, Any] | None = None,
    usage_data: dict[str, Any] | None = None,
    *,
    candidates: list[str] | None = None,
) -> list[str]:
    """Return ordered list of installed, non-cooling-down coding agents.

    Priority: tested_ok (not cooling down) -> untested found (not cooling down).
    """
    cfg = settings if settings is not None else load_settings()
    u_data = usage_data if usage_data is not None else usage_store.load_usage()
    tests = cfg.get("agent_tests") or {}

    if candidates is not None:
        pool = list(dict.fromkeys(str(c).strip().lower() for c in candidates if str(c).strip()))
    else:
        pool = [
            name
            for name, spec in adapters.all_specs().items()
            if adapters.find_executable(spec.executable) is not None
        ]

    ready_ok: list[str] = []
    ready_untested: list[str] = []
    for name in pool:
        if usage_store.is_cooling_down(name, u_data):
            continue
        t_info = tests.get(name)
        if isinstance(t_info, dict):
            if t_info.get("ok"):
                ready_ok.append(name)
            # If last test explicitly failed, skip automatic selection when candidates wasn't explicit;
            # still allow explicit candidates passed in by caller.
            elif candidates is not None:
                ready_untested.append(name)
        else:
            ready_untested.append(name)

    return [*ready_ok, *ready_untested]


def _pick_role_pref(
    role: str,
    pool: list[str],
    role_preferences: dict[str, list[str]],
    u_data: dict[str, Any],
) -> str | None:
    r_low = role.strip().lower()
    if not r_low or not role_preferences:
        return None
    # Exact key match first, then substring match
    keys = [r_low] if r_low in role_preferences else []
    for k in role_preferences:
        if k != r_low and (k in r_low or r_low in k):
            keys.append(k)
    for k in keys:
        for preferred in role_preferences.get(k) or []:
            if preferred in pool and not usage_store.is_cooling_down(preferred, u_data):
                return preferred
    return None


def _score_candidate(
    name: str,
    role_low: str,
    load_count: int,
    u_data: dict[str, Any],
) -> tuple[int, int, int, str]:
    info = (u_data.get("agents") or {}).get(name) or {}
    cooling = 1 if usage_store.is_cooling_down(name, u_data) else 0
    rate_limits = int(info.get("rate_limits", 0))
    # Mild default specialization affinity if distinct workers exist
    affinity = 0
    if any(tok in role_low for tok in ("front", "web", "ui", "doc")):
        if name in ("cursor", "antigravity"):
            affinity = -1
    elif any(tok in role_low for tok in ("back", "api", "test", "core")):
        if name in ("codex", "antigravity"):
            affinity = -1
    return (cooling, load_count, rate_limits + affinity, name)


def assign_agents(
    plan: Plan,
    *,
    workers: list[str] | None = None,
    default_worker: str | None = None,
    settings: dict[str, Any] | None = None,
    usage_data: dict[str, Any] | None = None,
) -> dict[str, str]:
    """Compute `{task_id: agent_name}` assignment across available workers."""
    cfg = settings if settings is not None else load_settings()
    u_data = usage_data if usage_data is not None else usage_store.load_usage()
    role_prefs: dict[str, list[str]] = cfg.get("role_preferences") or {}

    if workers is not None and len(workers) > 0:
        raw_pool = list(dict.fromkeys(str(w).strip().lower() for w in workers if str(w).strip()))
        pool = [w for w in raw_pool if not usage_store.is_cooling_down(w, u_data)] or raw_pool
    else:
        pool = eligible_agents(cfg, u_data)
        if not pool:
            if default_worker:
                pool = [default_worker]
            else:
                pool = ["mock"]

    counts: dict[str, int] = {name: 0 for name in pool}
    assignments: dict[str, str] = {}

    for task in plan.tasks:
        # 1. Explicit pin on task takes priority if valid in pool (or explicit default)
        if task.agent and task.agent in counts:
            chosen = task.agent
        else:
            # 2. Settings role_preferences
            chosen = _pick_role_pref(task.role, pool, role_prefs, u_data)
            # 3. Balanced / least-loaded non-cooling agent
            if chosen is None:
                role_low = task.role.lower()
                chosen = min(
                    pool,
                    key=lambda ag: _score_candidate(ag, role_low, counts[ag], u_data),
                )
        assignments[task.id] = chosen
        counts[chosen] = counts.get(chosen, 0) + 1

    return assignments
