from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

import conductor.adapters as adapters
import conductor.brain as brain
from conductor.adapters import AgentSpec, clear_agent_cache
from conductor.keys import add_key, reset_state
from conductor.planner_ai import ask_messages, chat_turn, extend_plan, generate_plan, research
from conductor.runs import create_run
from conductor.settings import record_agent_test, update_settings
from conductor.stop import clear_stop
from conductor.trace import read_records
from tests.fake_llm import FakeLLM, configure_fake_providers
from tests.helpers import fake_spec


@pytest.fixture(autouse=True)
def _env_setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONDUCTOR_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(adapters, "AGENT_SPECS", {})
    clear_stop()
    clear_agent_cache()
    reset_state()
    yield
    clear_stop()
    clear_agent_cache()
    reset_state()


def test_resolve_backends_priority_and_describe(monkeypatch: pytest.MonkeyPatch) -> None:
    # Empty when nothing configured
    assert brain.resolve_backends() == []
    assert brain.available() is False

    spec = fake_spec(name="fake")
    monkeypatch.setattr(adapters, "AGENT_SPECS", {"fake": spec})
    add_key("gemini", "good-key-0001")

    # Untested CLI falls after usable API key
    assert brain.resolve_backends() == ["api", "cli:fake"]

    # Tested-OK CLI comes before API key in auto mode
    record_agent_test("fake", True, 0.5)
    assert brain.resolve_backends() == ["cli:fake", "api"]

    # Explicit mode selection
    update_settings({"brain": "api"})
    assert brain.resolve_backends() == ["api"]

    update_settings({"brain": "cli:fake"})
    assert brain.resolve_backends() == ["cli:fake"]

    update_settings({"brain": "mock"})
    assert brain.resolve_backends() == ["mock"]
    desc = brain.describe()
    assert desc["active"] == "mock"
    assert desc["available"] is True


def test_mock_brain_full_planner_chat_generate_extend_ask_research() -> None:
    update_settings({"brain": "mock"})
    run = create_run("Mock Brain Run", "Build tiny calculator")
    run_id = run["id"]

    chat = asyncio.run(chat_turn(run_id, "Make a REST API and static frontend"))
    assert chat["ready"] is True

    plan = asyncio.run(generate_plan(run_id))
    assert plan.version == 1
    assert len(plan.tasks) == 3

    extended = asyncio.run(extend_plan(run_id, "Add export endpoint"))
    assert extended.version == 2
    assert len(extended.tasks) == 4

    ans = asyncio.run(ask_messages("What testing tool does this use?", run_id=run_id))
    assert "Mock brain answer" in ans["answer"]
    assert ans["backend"] == "mock"

    res = asyncio.run(research(run_id, "Summarize current project layout"))
    assert "Mock research summary" in res["answer"]
    assert res["backend"] == "mock"

    brain_events = [r for r in read_records(run_id) if r["type"] == "brain_call"]
    assert len(brain_events) >= 4


def test_cli_brain_invocation_tiers_and_failover(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    argv_out = tmp_path / "brain_argv.json"
    spec = fake_spec(
        name="fake",
        model_flag="--model",
        effort_flag="--effort",
        efforts=("low", "medium", "high"),
    )
    monkeypatch.setattr(adapters, "AGENT_SPECS", {"fake": spec})
    update_settings(
        {
            "brain": "cli:fake",
            "model_profiles": {
                "fake": {
                    "cheap": {"model": "mini-m", "effort": "low"},
                    "standard": {"model": "std-m", "effort": "medium"},
                    "strong": {"model": "pro-m", "effort": "high"},
                }
            },
        }
    )
    monkeypatch.setenv("FAKE_MODE", "brain")
    monkeypatch.setenv("FAKE_BRAIN_ARGV_OUT", str(argv_out))
    monkeypatch.setenv("FAKE_BRAIN_TEXT", "42 is the answer")

    res = asyncio.run(
        brain.ask(
            [{"role": "user", "content": "What is the answer?"}],
            purpose="plan_generate",
        )
    )
    assert res.backend == "cli:fake"
    assert res.model == "pro-m"
    assert res.tier == "strong"
    assert res.text == "42 is the answer"

    passed_args = json.loads(argv_out.read_text(encoding="utf-8"))
    assert "--model" in passed_args and "pro-m" in passed_args
    assert "--effort" in passed_args and "high" in passed_args
    assert passed_args[-1].startswith("Read the file .hub/runtime/brain-")

    # Failover from broken CLI brain to FakeLLM API pool in auto mode
    bad_spec = AgentSpec("bad", spec.executable, ("nonexistent_script_xyz.py",), (), ("--version",))
    monkeypatch.setattr(adapters, "AGENT_SPECS", {"bad": bad_spec})
    record_agent_test("bad", True, 0.2)
    update_settings({"brain": "auto"})

    with FakeLLM() as fake:
        configure_fake_providers(monkeypatch, fake.url)
        add_key("gemini", "good-key-fallback")
        fake.set_responder(lambda _m, _msgs: "api fallback answer")
        fb = asyncio.run(
            brain.ask([{"role": "user", "content": "Help"}], purpose="ask")
        )
        assert fb.backend == "api:gemini"
        assert fb.text == "api fallback answer"


def test_cli_brain_retries_default_model_when_profiled_model_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CONDUCTOR_DATA_DIR", str(tmp_path / "data"))
    spec = fake_spec("fake", model_flag="--model")
    monkeypatch.setattr(adapters, "AGENT_SPECS", {"fake": spec})
    update_settings(
        {
            "brain": "cli:fake",
            "model_profiles": {"fake": {"standard": {"model": "blocked-model", "effort": None}}},
        }
    )

    from conductor.proc import CommandResult
    from conductor.server import _handle_planner_exception

    seen_argvs: list[list[str]] = []

    async def _fake_run_command(argv, **kwargs):
        seen_argvs.append(list(argv))
        if "blocked-model" in argv:
            return CommandResult(
                returncode=1,
                stdout="",
                stderr="ActionRequiredError: Model unavailable on Free. Switch to an included model.",
                timed_out=False,
                stopped=False,
            )
        return CommandResult(
            returncode=0,
            stdout="fallback default answer",
            stderr="",
            timed_out=False,
            stopped=False,
        )

    monkeypatch.setattr(brain, "run_command", _fake_run_command)
    res = asyncio.run(
        brain.ask([{"role": "user", "content": "hi"}], purpose="planner_chat", cwd=tmp_path)
    )
    assert res.text == "fallback default answer"
    assert res.model == "fake"
    assert len(seen_argvs) == 2
    assert "blocked-model" in seen_argvs[0]
    assert "blocked-model" not in seen_argvs[1]

    http_exc = _handle_planner_exception(
        brain.BrainFailure(
            "All AI brain backends failed",
            [{"backend": "cli:antigravity", "error": "Individual quota reached"}],
        )
    )
    assert "cli:antigravity" in str(http_exc.detail)
    assert "Individual quota reached" in str(http_exc.detail)

