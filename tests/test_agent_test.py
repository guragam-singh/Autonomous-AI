from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

import pytest

import conductor.adapters as adapters
import conductor.agent_test as agent_test
from conductor.adapters import clear_agent_cache, clear_model_cache
from conductor.agent_test import run_agent_test, run_agent_test_background
from conductor.settings import load_settings
from conductor.stop import clear_stop
from tests.helpers import fake_spec

requires_git = pytest.mark.skipif(
    shutil.which("git") is None,
    reason="git not installed",
)


@pytest.fixture(autouse=True)
def _env_setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONDUCTOR_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("CONDUCTOR_SIM_DELAY", "0.01")
    clear_stop()
    clear_agent_cache()
    clear_model_cache()
    yield
    clear_stop()
    clear_agent_cache()
    clear_model_cache()


@requires_git
def test_agent_test_ok_fail_and_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(adapters, "AGENT_SPECS", {"fake": fake_spec()})

    monkeypatch.setenv("FAKE_MODE", "hello")
    ok_res = asyncio.run(run_agent_test("fake", brain=False))
    assert ok_res["ok"] is True
    assert ok_res["brain_ok"] is None
    assert ok_res["folder"].startswith("agent-tests/fake-")
    saved = load_settings()["agent_tests"]["fake"]
    assert saved["ok"] is True

    monkeypatch.setenv("FAKE_MODE", "fail")
    fail_res = asyncio.run(run_agent_test("fake", brain=False))
    assert fail_res["ok"] is False
    assert load_settings()["agent_tests"]["fake"]["ok"] is False

    with pytest.raises(ValueError):
        asyncio.run(run_agent_test("unknown-agent"))


@requires_git
def test_agent_test_background_lifecycle(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(adapters, "AGENT_SPECS", {"fake": fake_spec()})
    monkeypatch.setenv("FAKE_MODE", "hello")

    async def _exercise() -> None:
        started = run_agent_test_background("fake", brain=False)
        assert started is True
        assert "fake" in agent_test.testing
        assert run_agent_test_background("fake") is False
        while "fake" in agent_test.testing:
            await asyncio.sleep(0.05)

    asyncio.run(_exercise())
    assert "fake" not in agent_test.testing
    assert load_settings()["agent_tests"]["fake"]["ok"] is True
