from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

import conductor.adapters as adapters
from conductor.adapters import clear_agent_cache
from conductor.cli import main as cli_main
from conductor.keys import add_key, reset_state
from conductor.stop import clear_stop
from conductor.system_check import run_checks
from tests.helpers import fake_spec


@pytest.fixture(autouse=True)
def _env_setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONDUCTOR_DATA_DIR", str(tmp_path / "data"))
    clear_stop()
    clear_agent_cache()
    reset_state()
    yield
    clear_stop()
    clear_agent_cache()
    reset_state()


def test_run_checks_and_cli_check_command(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(adapters, "AGENT_SPECS", {"fake": fake_spec()})
    add_key("gemini", "AIzaSy" + "x" * 33, label="g1")

    res = asyncio.run(run_checks())
    assert res["ok"] is True
    ids = {item["id"]: item for item in res["checks"]}
    assert ids["python"]["ok"] is True
    assert ids["data_dir"]["ok"] is True
    assert ids["pytest"]["ok"] is True
    assert "fake" in res["found_agents"]
    assert res["active_keys"] == 1
    assert res["ready_to_build"] is True

    exit_code = cli_main(["check"])
    assert exit_code == 0
    captured = capsys.readouterr().out
    assert "Found agent CLIs: fake" in captured

    exit_agents = cli_main(["agents"])
    assert exit_agents == 0
    captured_agents = capsys.readouterr().out
    assert "fake: found=yes" in captured_agents
