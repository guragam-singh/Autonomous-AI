from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

import pytest

import conductor.adapters as adapters
from conductor.adapters import clear_agent_cache
from conductor.agent_test import run_agent_test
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
    yield
    clear_stop()
    clear_agent_cache()


@requires_git
def test_agent_test_ok_fail_and_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(adapters, "AGENT_SPECS", {"fake": fake_spec()})

    monkeypatch.setenv("FAKE_MODE", "hello")
    ok_res = asyncio.run(run_agent_test("fake"))
    assert ok_res["ok"] is True
    assert ok_res["folder"].startswith("agent-tests/fake-")

    monkeypatch.setenv("FAKE_MODE", "fail")
    fail_res = asyncio.run(run_agent_test("fake"))
    assert fail_res["ok"] is False

    with pytest.raises(ValueError):
        asyncio.run(run_agent_test("unknown-agent"))
