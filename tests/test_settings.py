from __future__ import annotations

import json
from pathlib import Path

import pytest

from conductor.config import get_data_dir
from conductor.settings import load_settings, record_agent_test, update_settings


@pytest.fixture(autouse=True)
def _env_setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONDUCTOR_DATA_DIR", str(tmp_path / "data"))


def test_load_defaults_and_fallback_on_corrupt_file() -> None:
    defaults = load_settings()
    assert defaults == {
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

    settings_path = get_data_dir() / "settings.json"
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.write_text("{bad json", encoding="utf-8")
    assert load_settings() == defaults

    settings_path.write_text(json.dumps(["not", "a", "dict"]), encoding="utf-8")
    assert load_settings() == defaults


def test_update_settings_valid_and_validation_errors(tmp_path: Path) -> None:
    parent = tmp_path / "projects"
    parent.mkdir()

    updated = update_settings(
        {
            "setup_complete": True,
            "brain": "mock",
            "efficient_mode": False,
            "default_parent_dir": str(parent),
        }
    )
    assert updated["setup_complete"] is True
    assert updated["brain"] == "mock"
    assert updated["efficient_mode"] is False
    assert updated["default_parent_dir"] == str(parent.resolve())
    assert load_settings() == updated

    cleared = update_settings({"default_parent_dir": ""})
    assert cleared["default_parent_dir"] is None

    with pytest.raises(ValueError, match="Unknown settings keys"):
        update_settings({"bogus": 1})

    with pytest.raises(ValueError):
        update_settings({"setup_complete": "yes"})

    with pytest.raises(ValueError):
        update_settings({"efficient_mode": 1})

    with pytest.raises(ValueError):
        update_settings({"brain": "unknown-brain"})

    with pytest.raises(ValueError):
        update_settings({"default_parent_dir": str(tmp_path / "does-not-exist")})

    # cli:<agent> brain + model_profiles validation
    cli_updated = update_settings(
        {
            "brain": "cli:codex",
            "model_profiles": {
                "codex": {"cheap": {"model": "gpt-5.1-codex-mini", "effort": "low"}}
            },
        }
    )
    assert cli_updated["brain"] == "cli:codex"
    assert cli_updated["model_profiles"]["codex"]["cheap"]["effort"] == "low"

    with pytest.raises(ValueError):
        update_settings({"brain": "cli:nonexistent_agent"})

    with pytest.raises(ValueError):
        update_settings({"model_profiles": {"codex": {"badtier": {"model": "x"}}}})


def test_record_agent_test_persists_entry() -> None:
    record_agent_test("codex", True, 1.26)
    data = load_settings()
    entry = data["agent_tests"]["codex"]
    assert entry["ok"] is True
    assert entry["seconds"] == 1.3
    assert isinstance(entry["at"], str) and len(entry["at"]) > 10
