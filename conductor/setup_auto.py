from __future__ import annotations

import asyncio
import copy
import threading
from typing import Any

import conductor.adapters as adapters
import conductor.agent_test as agent_test
import conductor.settings as settings_store
from conductor.trace import utc_now_iso

_TIERS = ("cheap", "standard", "strong")

_lock = threading.Lock()
_running = False
_steps: list[dict[str, Any]] = []
_finished_at: str | None = None
_bg_task: asyncio.Task[None] | None = None


def reset_auto_setup() -> None:
    """Reset in-memory auto-configure job state (used in tests)."""
    global _running, _steps, _finished_at, _bg_task
    with _lock:
        _running = False
        _steps = []
        _finished_at = None
        _bg_task = None


def get_auto_setup_state() -> dict[str, Any]:
    """Return a JSON-safe snapshot of the auto-configure job state."""
    with _lock:
        return {
            "running": _running,
            "steps": copy.deepcopy(_steps),
            "finished_at": _finished_at,
        }


def _set_step(
    agent: str | None,
    step: str,
    status: str,
    detail: str = "",
) -> None:
    with _lock:
        for item in _steps:
            if item.get("agent") == agent and item.get("step") == step:
                item["status"] = status
                item["detail"] = detail
                return
        _steps.append(
            {
                "agent": agent,
                "step": step,
                "status": status,
                "detail": detail,
            }
        )


async def run_auto_setup_job() -> dict[str, Any]:
    """Run live model discovery, default smoke tests, profile suggestions, and brain selection."""
    global _running, _finished_at
    specs = adapters.all_specs()
    found_agents = [
        name
        for name, spec in specs.items()
        if adapters.find_executable(spec.executable) is not None
    ]

    with _lock:
        _running = True
        _finished_at = None
        _steps.clear()
        for name in found_agents:
            for step_name in ("models", "test", "profiles"):
                _steps.append(
                    {
                        "agent": name,
                        "step": step_name,
                        "status": "pending",
                        "detail": "",
                    }
                )
        _steps.append(
            {
                "agent": None,
                "step": "brain",
                "status": "pending",
                "detail": "",
            }
        )

    first_brain_ok: str | None = None
    try:
        for name in found_agents:
            spec = specs[name]
            _set_step(name, "models", "running", "Fetching live models...")
            catalog: dict[str, Any] = {"models": [], "parsed": False, "error": None}
            if spec.list_models_args:
                catalog = await adapters.list_models(name, refresh=True)
                models = catalog.get("models") or []
                if catalog.get("parsed"):
                    _set_step(name, "models", "ok", f"{len(models)} models")
                else:
                    _set_step(
                        name,
                        "models",
                        "failed",
                        str(catalog.get("error") or "No models returned"),
                    )
            else:
                _set_step(name, "models", "skipped", "CLI has no model list command")

            _set_step(name, "test", "running", "Running smoke test...")
            test_res = await agent_test.run_agent_test(
                name,
                use_profile=False,
                brain=True,
            )
            if test_res.get("ok"):
                if first_brain_ok is None and test_res.get("brain_ok") is True:
                    first_brain_ok = name
                brain_note = (
                    "planner OK"
                    if test_res.get("brain_ok") is True
                    else "planner FAIL"
                )
                _set_step(
                    name,
                    "test",
                    "ok",
                    f"build OK ({brain_note}) in {test_res.get('seconds')}s",
                )
            else:
                _set_step(
                    name,
                    "test",
                    "failed",
                    f"{test_res.get('reason')}: {test_res.get('hint')}",
                )
                _set_step(name, "profiles", "skipped", "Build test failed")
                continue

            models = catalog.get("models") or []
            suggestions = adapters.suggest_tiers(models)
            current = settings_store.load_settings()
            existing_profiles = current.get("model_profiles") or {}
            agent_prof = copy.deepcopy(existing_profiles.get(name) or {})
            applied: list[str] = []
            for tier in _TIERS:
                tier_entry = dict(agent_prof.get(tier) or {})
                cur_model = tier_entry.get("model")
                sug_model = suggestions.get(tier)
                if (cur_model is None or cur_model == "") and sug_model:
                    tier_entry["model"] = sug_model
                    if "effort" not in tier_entry:
                        tier_entry["effort"] = None
                    agent_prof[tier] = tier_entry
                    applied.append(f"{tier}={sug_model}")

            if applied:
                settings_store.update_settings({"model_profiles": {name: agent_prof}})
                _set_step(name, "profiles", "ok", ", ".join(applied))
            else:
                _set_step(
                    name,
                    "profiles",
                    "skipped",
                    "No empty tiers to fill" if models else "No live model suggestions",
                )

        cur_settings = settings_store.load_settings()
        if cur_settings.get("brain") == "auto" and first_brain_ok is not None:
            new_brain = f"cli:{first_brain_ok}"
            settings_store.update_settings({"brain": new_brain})
            _set_step(None, "brain", "ok", f"Brain set to {new_brain}")
        else:
            _set_step(None, "brain", "skipped", "Brain setting unchanged")
    finally:
        with _lock:
            _running = False
            _finished_at = utc_now_iso()

    return get_auto_setup_state()


def start_auto_setup() -> bool:
    """Start the background auto-configure job; return False if already running."""
    global _running, _bg_task
    with _lock:
        if _running:
            return False
        _running = True

    async def _runner() -> None:
        global _bg_task
        try:
            await run_auto_setup_job()
        finally:
            with _lock:
                _bg_task = None

    _bg_task = asyncio.create_task(_runner())
    return True
