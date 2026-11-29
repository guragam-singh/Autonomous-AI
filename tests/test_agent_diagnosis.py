from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from pathlib import Path

import pytest

import conductor.adapters as adapters
import conductor.config as config
from conductor.adapters import CliWorker, clear_agent_cache, clear_model_cache
from conductor.agent_test import classify_failure, run_agent_test
from conductor.cli import main as cli_main
from conductor.plan import PlanInput, TaskInput
from conductor.planner import create_plan
from conductor.runs import create_run
from conductor.sandbox import ensure_sandbox, ensure_task_worktree
from conductor.settings import load_settings, update_settings
from conductor.stop import clear_stop
from conductor.workers import Job
from tests.helpers import fake_spec

requires_git = pytest.mark.skipif(
    shutil.which("git") is None,
    reason="git not installed",
)


@pytest.fixture(autouse=True)
def _env_setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONDUCTOR_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CONDUCTOR_SIM_DELAY", "0.01")
    clear_stop()
    clear_agent_cache()
    clear_model_cache()
    yield
    clear_stop()
    clear_agent_cache()
    clear_model_cache()


def test_classify_failure_reasons_and_order() -> None:
    assert classify_failure("anything", 1, True, "missing")[0] == "timeout"
    # Rate limit wins over permission denied
    assert (
        classify_failure("Permission denied: 429 rate limit exceeded", 1, False, "missing")[0]
        == "rate_limited"
    )
    assert classify_failure("Please log in to continue", 1, False, "missing")[0] == "not_signed_in"
    assert (
        classify_failure("ERROR: The model foo is not supported", 1, False, "missing")[0]
        == "model_not_available"
    )
    assert classify_failure("Need workspace trust", 1, False, "missing")[0] == "trust_required"
    assert classify_failure("unknown option --bad", 2, False, "missing")[0] == "unknown_flag"
    assert (
        classify_failure("Permission denied: tool requires approval", 1, False, "missing")[0]
        == "permission_denied"
    )
    assert classify_failure("done", 0, False, "missing")[0] == "no_file_created"
    assert classify_failure("done", 0, False, "wrong_content")[0] == "wrong_content"
    assert classify_failure("mystery crash", 9, False, "missing")[0] == "unknown"


@requires_git
def test_variant_fallback_profile_gating_brain_and_cli_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    args_file = tmp_path / "args.json"
    monkeypatch.setenv("FAKE_ARGS_FILE", str(args_file))

    base = fake_spec(
        model_flag="--model",
        effort_flag="--effort",
        efforts=("low", "medium", "high"),
        arg_variants=((str(Path(__file__).resolve().parent / "fake_agent.py"), "--variant-b"),),
    )
    monkeypatch.setattr(adapters, "AGENT_SPECS", {"fake": base})

    # Variant auto-retry on need_variant -> variant 1 stored and reused by CliWorker
    monkeypatch.setenv("FAKE_MODE", "need_variant")
    res_var = asyncio.run(run_agent_test("fake", brain=False))
    assert res_var["ok"] is True
    assert res_var["variant"] == 1
    assert load_settings()["agent_tests"]["fake"]["variant"] == 1

    # CliWorker picks stored variant 1 (--variant-b)
    run = create_run("Variant run", "Spec")
    plan = create_plan(run["id"], None)
    asyncio.run(ensure_sandbox(run["id"], plan))
    wt = asyncio.run(ensure_task_worktree(run["id"], "T1"))
    contract = wt / ".hub" / "contracts" / "T1.md"
    w_res = asyncio.run(
        CliWorker(base).run(
            Job(run["id"], "T1", "Task", wt, contract, 1, None, 10.0)
        )
    )
    assert w_res.status == "ok"
    passed_worker = json.loads(args_file.read_text(encoding="utf-8"))
    assert "--variant-b" in passed_worker

    # Reset variant back to 0 and test bad model profile gating
    update_settings(
        {"model_profiles": {"fake": {"cheap": {"model": "bad-model-xyz", "effort": "low"}}}}
    )
    no_prof_spec = fake_spec(model_flag="--model")
    monkeypatch.setattr(adapters, "AGENT_SPECS", {"fake": no_prof_spec})
    monkeypatch.setenv("FAKE_MODE", "model_error")

    # use_profile=False passes NO model flags -> succeeds
    ok_default = asyncio.run(run_agent_test("fake", use_profile=False, brain=False))
    assert ok_default["ok"] is True
    default_argv = json.loads(args_file.read_text(encoding="utf-8"))
    assert "--model" not in default_argv

    # use_profile=True passes bad model -> fails with model_not_available & writes log file
    fail_prof = asyncio.run(run_agent_test("fake", use_profile=True, brain=False))
    assert fail_prof["ok"] is False
    assert fail_prof["reason"] == "model_not_available"
    assert fail_prof["hint"]
    assert fail_prof["argv"]
    log_file = config.get_data_dir() / "logs" / "agent-test-fake.json"
    assert log_file.is_file()
    logged = json.loads(log_file.read_text(encoding="utf-8"))
    assert logged["reason"] == "model_not_available"

    # Brain test PONG pass + fail
    monkeypatch.setenv("FAKE_MODE", "pong")
    # Build step won't create hello.txt in pong mode, so test PONG classification directly on brain
    res_pong = asyncio.run(run_agent_test("fake", brain=True))
    assert res_pong["brain_ok"] is True

    monkeypatch.setenv("FAKE_MODE", "fail")
    res_bfail = asyncio.run(run_agent_test("fake", brain=True))
    assert res_bfail["brain_ok"] is False

    # CLI exits 1 on failure and prints reason + hint
    capsys.readouterr()
    code = cli_main(["agent-test", "fake", "--no-brain", "--verbose"])
    assert code == 1
    out = capsys.readouterr().out
    assert "build: FAIL" in out
    assert "reason:" in out and "hint:" in out
    assert "argv:" in out
