from __future__ import annotations

import asyncio
import shutil
import sys
from pathlib import Path

import pytest

import conductor.adapters as adapters
import conductor.setup_auto as setup_auto
from conductor.adapters import AgentSpec, clear_agent_cache, clear_model_cache
from conductor.settings import load_settings, update_settings
from conductor.stop import clear_stop
from tests.helpers import fake_spec

requires_git = pytest.mark.skipif(
    shutil.which("git") is None,
    reason="git not installed",
)


@pytest.fixture(autouse=True)
def _env_setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONDUCTOR_DATA_DIR", str(tmp_path / "data"))
    clear_stop()
    clear_agent_cache()
    clear_model_cache()
    setup_auto.reset_auto_setup()
    yield
    clear_stop()
    clear_agent_cache()
    clear_model_cache()
    setup_auto.reset_auto_setup()


@requires_git
def test_auto_setup_success_empty_tiers_and_refuses_double_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script = str(Path(__file__).resolve().parent / "fake_agent.py")
    spec = fake_spec(
        name="fake",
        model_flag="--model",
        list_models_args=(script, "debug", "models"),
    )
    # Note: models_json prints alpha-1, beta-mini, hidden-x (beta-mini -> cheap)
    # And hello/pong: build passes in hello, pong passes in pong; test auto job with hello+model
    monkeypatch.setattr(adapters, "AGENT_SPECS", {"fake": spec})

    # Pre-fill standard tier only -> auto-configure should apply only empty cheap tier
    update_settings({"model_profiles": {"fake": {"standard": {"model": "user-kept", "effort": None}}}})

    async def _fake_list_models(name: str, refresh: bool = False):
        return {
            "models": [
                {"id": "luna-1", "label": "Luna", "hidden": False, "note": "", "efforts": []},
                {"id": "sol-2", "label": "Sol", "hidden": False, "note": "", "efforts": []},
                {"id": "astra-3", "label": "Astra", "hidden": False, "note": "", "efforts": []},
            ],
            "raw": "",
            "fetched_at": "2026-01-01T00:00:00Z",
            "error": None,
            "parsed": True,
        }

    async def _fake_test(name: str, *, use_profile: bool = False, brain: bool = True, timeout: float = 180.0):
        return {
            "name": name,
            "ok": True,
            "brain_ok": True,
            "variant": 0,
            "status": "ok",
            "reason": None,
            "hint": None,
            "seconds": 0.1,
        }

    monkeypatch.setattr(adapters, "list_models", _fake_list_models)
    monkeypatch.setattr("conductor.agent_test.run_agent_test", _fake_test)

    res = asyncio.run(setup_auto.run_auto_setup_job())
    assert res["running"] is False
    assert res["finished_at"] is not None
    step_pairs = [(s["agent"], s["step"], s["status"]) for s in res["steps"]]
    assert ("fake", "models", "ok") in step_pairs
    assert ("fake", "test", "ok") in step_pairs
    assert ("fake", "profiles", "ok") in step_pairs
    assert (None, "brain", "ok") in step_pairs

    saved = load_settings()
    assert saved["brain"] == "cli:fake"
    assert saved["model_profiles"]["fake"]["cheap"]["model"] == "luna-1"
    assert saved["model_profiles"]["fake"]["standard"]["model"] == "user-kept"
    assert saved["model_profiles"]["fake"]["strong"]["model"] == "astra-3"


def test_auto_setup_refuses_concurrent_run_and_skips_profiles_on_build_fail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spec = fake_spec(name="fake")
    monkeypatch.setattr(adapters, "AGENT_SPECS", {"fake": spec})

    async def _slow_test(name: str, *, use_profile: bool = False, brain: bool = True, timeout: float = 180.0):
        await asyncio.sleep(0.05)
        return {
            "name": name,
            "ok": False,
            "brain_ok": False,
            "variant": 0,
            "status": "error",
            "reason": "permission_denied",
            "hint": "denied",
            "seconds": 0.1,
        }

    monkeypatch.setattr("conductor.agent_test.run_agent_test", _slow_test)

    async def _exercise():
        started_1 = setup_auto.start_auto_setup()
        started_2 = setup_auto.start_auto_setup()
        assert started_1 is True
        assert started_2 is False
        while setup_auto.get_auto_setup_state()["running"]:
            await asyncio.sleep(0.02)
        return setup_auto.get_auto_setup_state()

    res = asyncio.run(_exercise())
    assert ("fake", "profiles", "skipped") in [
        (s["agent"], s["step"], s["status"]) for s in res["steps"]
    ]
    assert load_settings()["brain"] == "auto"


def test_auto_setup_http_routes(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi.testclient import TestClient
    from conductor.server import app

    monkeypatch.setattr(adapters, "AGENT_SPECS", {})
    with TestClient(app, headers={"X-Conductor": "1"}) as client:
        st0 = client.get("/api/setup/auto")
        assert st0.status_code == 200
        assert st0.json()["running"] is False

        start_res = client.post("/api/setup/auto")
        assert start_res.status_code == 202

        monkeypatch.setattr(setup_auto, "_running", True)
        conflict = client.post("/api/setup/auto")
        assert conflict.status_code == 409
        assert conflict.json()["detail"] == "Already running"
        monkeypatch.setattr(setup_auto, "_running", False)
