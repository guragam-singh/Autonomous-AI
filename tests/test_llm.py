from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from conductor.adapters import clear_agent_cache
from conductor.config import get_keys_path, get_runs_dir
from conductor.keys import (
    add_key,
    effective_state,
    load_entries,
    public_view,
    reset_state,
)
import conductor.llm as llm
from conductor.llm import AllKeysFailed, complete, parse_json_object
from conductor.runs import create_run
from conductor.stop import clear_stop
from conductor.trace import read_records
from tests.fake_llm import FakeLLM, configure_fake_providers


@pytest.fixture(autouse=True)
def _env_setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONDUCTOR_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("CONDUCTOR_SIM_DELAY", "0.01")
    for var in ("GEMINI_API_KEY", "GROQ_API_KEY", "OPENROUTER_API_KEY", "CEREBRAS_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(tmp_path)
    clear_stop()
    clear_agent_cache()
    reset_state()
    yield
    clear_stop()
    clear_agent_cache()
    reset_state()


def test_complete_success_and_trace_metadata_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with FakeLLM() as fake:
        configure_fake_providers(monkeypatch, fake.url)
        fake.set_responder(lambda _m, _msgs: "DISTINCTIVE_RESPONSE_WORD")
        k1 = add_key("gemini", "good-0001")
        run = create_run("LLM trace test", "Spec")
        run_id = run["id"]

        res = asyncio.run(
            complete(
                [{"role": "user", "content": "DISTINCTIVE_PROMPT_WORD"}],
                purpose="unit_test",
                run_id=run_id,
            )
        )
        assert res.text == "DISTINCTIVE_RESPONSE_WORD"
        assert res.key_id == k1.id
        assert res.prompt_tokens == 11
        assert res.completion_tokens == 7

        view = public_view(k1)
        assert view["calls"] == 1
        assert view["prompt_tokens"] == 11
        assert view["completion_tokens"] == 7

        records = read_records(run_id)
        llm_calls = [r for r in records if r["type"] == "llm_call"]
        assert len(llm_calls) == 1
        assert llm_calls[0]["data"]["ok"] is True

        trace_text = (get_runs_dir() / run_id / "trace.jsonl").read_text(
            encoding="utf-8"
        )
        assert "DISTINCTIVE_PROMPT_WORD" not in trace_text
        assert "DISTINCTIVE_RESPONSE_WORD" not in trace_text


def test_failover_statuses_and_cooldown_skip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with FakeLLM() as fake:
        configure_fake_providers(monkeypatch, fake.url)
        run = create_run("Failover test", "Spec")
        run_id = run["id"]

        # [ratelimit429, good]
        k_rl = add_key("gemini", "ratelimit429-01")
        k_good = add_key("groq", "good-0001")
        res = asyncio.run(
            complete([{"role": "user", "content": "hi"}], purpose="t", run_id=run_id)
        )
        assert res.key_id == k_good.id
        v_rl = public_view(k_rl)
        assert v_rl["state"] == "cooldown"
        assert 100 <= v_rl["seconds_left"] <= 120
        assert any(r["type"] == "llm_failover" for r in read_records(run_id))

        # Next call skips cooling key
        calls_before = len(fake.calls)
        asyncio.run(complete([{"role": "user", "content": "hi2"}], purpose="t"))
        new_calls = fake.calls[calls_before:]
        assert len(new_calls) == 1
        assert new_calls[0]["token"] == "good-0001"

        # [daily, good] -> exhausted
        reset_state()
        get_keys_path().unlink(missing_ok=True)
        k_daily = add_key("gemini", "daily-0001")
        add_key("groq", "good-0002")
        asyncio.run(complete([{"role": "user", "content": "hi"}], purpose="t"))
        assert effective_state(k_daily) == "exhausted"

        # [badauth, good] -> invalid
        reset_state()
        get_keys_path().unlink(missing_ok=True)
        k_auth = add_key("gemini", "badauth-01")
        add_key("groq", "good-0003")
        asyncio.run(complete([{"role": "user", "content": "hi"}], purpose="t"))
        assert effective_state(k_auth) == "invalid"

        # [boom, good] -> cooldown
        reset_state()
        get_keys_path().unlink(missing_ok=True)
        k_boom = add_key("gemini", "boom-0001")
        add_key("groq", "good-0004")
        asyncio.run(complete([{"role": "user", "content": "hi"}], purpose="t"))
        assert effective_state(k_boom) == "cooldown"

        # [badrequest, good] -> badrequest keeps key ok
        reset_state()
        get_keys_path().unlink(missing_ok=True)
        k_badreq = add_key("gemini", "badrequest-01")
        add_key("groq", "good-0005")
        asyncio.run(complete([{"role": "user", "content": "hi"}], purpose="t"))
        assert effective_state(k_badreq) == "ok"

        # [garbage, good] -> second used
        reset_state()
        get_keys_path().unlink(missing_ok=True)
        add_key("gemini", "garbage-01")
        k_g6 = add_key("groq", "good-0006")
        res_g = asyncio.run(complete([{"role": "user", "content": "hi"}], purpose="t"))
        assert res_g.key_id == k_g6.id


def test_all_keys_failed_and_no_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    with FakeLLM() as fake:
        configure_fake_providers(monkeypatch, fake.url)
        with pytest.raises(AllKeysFailed) as empty_exc:
            asyncio.run(complete([{"role": "user", "content": "hi"}], purpose="t"))
        assert empty_exc.value.attempts == []

        k1 = add_key("gemini", "badauth-01")
        k2 = add_key("groq", "boom-0001")
        with pytest.raises(AllKeysFailed) as fail_exc:
            asyncio.run(complete([{"role": "user", "content": "hi"}], purpose="t"))
        assert [a["key_id"] for a in fail_exc.value.attempts] == [k1.id, k2.id]


def test_key_recovery_and_allow_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    with FakeLLM() as fake:
        configure_fake_providers(monkeypatch, fake.url)
        k1 = add_key("gemini", "badauth-01")
        res1 = asyncio.run(llm.test_key(k1.id))
        assert res1["ok"] is False
        assert res1["state"] == "invalid"

        # Replace stored key token while keeping same id to simulate fixing key
        raw = json.loads(get_keys_path().read_text(encoding="utf-8"))
        raw[0]["key"] = "good-0001"
        get_keys_path().write_text(json.dumps(raw), encoding="utf-8")

        res2 = asyncio.run(llm.test_key(k1.id))
        assert res2["ok"] is True
        assert res2["state"] == "ok"

        k2 = add_key("groq", "empty-0001")
        res3 = asyncio.run(llm.test_key(k2.id))
        assert res3["ok"] is True
        assert res3["state"] == "ok"


def test_parse_json_object_cases() -> None:
    assert parse_json_object('{"a": 1}') == {"a": 1}
    assert parse_json_object('```json\n{"a": 2}\n```') == {"a": 2}
    assert parse_json_object('Here is it:\n{"a": 3}\nThanks!') == {"a": 3}

    with pytest.raises(ValueError):
        parse_json_object("not json at all")

    with pytest.raises(ValueError):
        parse_json_object("[1, 2, 3]")
