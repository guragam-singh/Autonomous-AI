from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

import conductor.adapters as adapters
from conductor.adapters import (
    AgentSpec,
    clear_agent_cache,
    clear_model_cache,
    list_models,
    suggest_tiers,
)
from conductor.settings import load_settings, update_settings
from conductor.stop import clear_stop
from tests.helpers import fake_spec


@pytest.fixture(autouse=True)
def _env_setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONDUCTOR_DATA_DIR", str(tmp_path / "data"))
    clear_stop()
    clear_agent_cache()
    clear_model_cache()
    yield
    clear_stop()
    clear_agent_cache()
    clear_model_cache()


def test_models_json_parsing_sorting_efforts_and_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script = str(Path(__file__).resolve().parent / "fake_agent.py")
    spec = AgentSpec(
        "codexfake",
        sys.executable,
        (script,),
        (),
        ("--version",),
        list_models_args=(script, "debug", "models"),
    )
    monkeypatch.setattr(adapters, "AGENT_SPECS", {"codexfake": spec})
    monkeypatch.setenv("FAKE_MODE", "models_json")

    res = asyncio.run(list_models("codexfake"))
    assert res["parsed"] is True
    assert res["error"] is None
    models = res["models"]
    # Priority 0, 1, 2 sorted ascending
    assert [m["id"] for m in models] == ["hidden-x", "beta-mini", "alpha-1"]
    assert models[0]["hidden"] is True
    assert models[1]["hidden"] is False

    # Cache hit skips re-running CLI even when FAKE_MODE fails
    monkeypatch.setenv("FAKE_MODE", "fail")
    cached = asyncio.run(list_models("codexfake", refresh=False))
    assert cached["parsed"] is True and len(cached["models"]) == 3

    # refresh=True bypasses cache -> returns parsed False + error + raw
    refreshed = asyncio.run(list_models("codexfake", refresh=True))
    assert refreshed["parsed"] is False
    assert refreshed["models"] == []
    assert refreshed["error"]
    assert "boom" in refreshed["raw"]


def test_models_table_line_parsing_and_cleanup() -> None:
    text = (
        "Available models\n"
        "| id | name |\n"
        "|----|------|\n"
        "| fast-1 | Fast One |\n"
        "| fast-1 | Duplicate ignored |\n"
        "sol-2 - Sol Two\n"
        "| old-2 | Old Two (retired) |\n"
        "!bad-id invalid line\n"
        "--------\n"
    )
    parsed = adapters._parse_models_text(text)
    ids = [m["id"] for m in parsed]
    assert ids == ["fast-1", "sol-2", "old-2"]
    assert parsed[1]["label"] == "Sol Two"
    assert parsed[2]["hidden"] is True


def test_json_models_without_priority_and_with_efforts() -> None:
    raw = (
        '{"models": ['
        '{"id": "z-first", "displayName": "Z", "supported_reasoning_levels": [{"effort": "low"}, {"effort": "xhigh"}]},'
        '{"id": "a-second", "name": "A"}'
        "]}"
    )
    parsed = adapters._parse_models_json(raw)
    assert [m["id"] for m in parsed] == ["z-first", "a-second"]
    assert parsed[0]["efforts"] == ["low", "xhigh"]


def test_suggest_tiers_and_effort_validation_and_b7_cleanup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    suggested = suggest_tiers(
        [
            {"id": "hidden-luna", "label": "Hidden Luna", "hidden": True},
            {"id": "luna-1", "label": "Luna 1", "hidden": False},
            {"id": "sol-2", "label": "Sol 2", "hidden": False},
            {"id": "astra-3", "label": "Astra 3", "hidden": False},
        ]
    )
    assert suggested == {"cheap": "luna-1", "standard": "sol-2", "strong": "astra-3"}

    none_match = suggest_tiers([{"id": "xyz-9", "label": "XYZ", "hidden": False}])
    assert none_match == {"cheap": None, "standard": None, "strong": None}

    # Effort validation accepts xhigh/max/ultra and rejects turbo
    spec = fake_spec(efforts=("low", "medium", "high", "xhigh", "max", "ultra"))
    monkeypatch.setattr(adapters, "AGENT_SPECS", {"fake": spec})
    updated = update_settings(
        {
            "model_profiles": {
                "fake": {
                    "cheap": {"model": "luna-1", "effort": "xhigh"},
                    "standard": {"model": "sol-2", "effort": "max"},
                    "strong": {"model": "astra-3", "effort": "ultra"},
                }
            }
        }
    )
    assert updated["model_profiles"]["fake"]["strong"]["effort"] == "ultra"

    with pytest.raises(ValueError):
        update_settings(
            {"model_profiles": {"fake": {"cheap": {"model": "luna-1", "effort": "turbo"}}}}
        )

    # B7: cached live models drop stale non-null model ids on load_settings()
    script = str(Path(__file__).resolve().parent / "fake_agent.py")
    spec_tbl = fake_spec(list_models_args=(script, "models"))
    monkeypatch.setattr(adapters, "AGENT_SPECS", {"fake": spec_tbl})
    monkeypatch.setenv("FAKE_MODE", "models_table")
    asyncio.run(list_models("fake"))  # populates cache with fast-1, old-2

    update_settings(
        {"model_profiles": {"fake": {"cheap": {"model": "stale-old-model", "effort": "low"}}}}
    )
    loaded = load_settings()
    assert loaded["model_profiles"]["fake"]["cheap"]["model"] is None


def test_no_hardcoded_model_names_in_conductor_package() -> None:
    banned = (
        "gpt-5",
        "gpt-4",
        "gemini-2",
        "gemini-3",
        "claude-3",
        "claude-4",
        "claude-opus-4",
        "claude-sonnet-4",
        "o3-",
        "o4-",
    )
    conductor_dir = Path(__file__).resolve().parent.parent / "conductor"
    hits: list[str] = []
    for path in conductor_dir.rglob("*"):
        if not path.is_file() or path.suffix.lower() not in (".py", ".js", ".html", ".css"):
            continue
        text = path.read_text(encoding="utf-8", errors="replace").lower()
        for word in banned:
            if word in text:
                hits.append(f"{path.relative_to(conductor_dir)}: {word}")
    assert hits == []
