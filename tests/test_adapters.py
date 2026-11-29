from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

import conductor.adapters as adapters
import conductor.config as config
from conductor.adapters import (
    AGENT_SPECS,
    AgentSpec,
    CliWorker,
    all_specs,
    build_model_args,
    clear_agent_cache,
    clear_model_cache,
    detect_agents,
    get_spec,
    get_worker,
    list_models,
    resolve_model,
    scan_path,
    validate_custom_agent,
)
from conductor.planner import create_plan
from conductor.runs import create_run
from conductor.sandbox import ensure_sandbox, ensure_task_worktree
from conductor.settings import add_custom_agent, load_settings, remove_custom_agent, update_settings
from conductor.stop import clear_stop, request_stop
from conductor.workers import Job
from tests.helpers import fake_spec, pid_alive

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


def _make_job(
    run_id: str,
    wt: Path,
    task_id: str = "T1",
    attempt: int = 1,
    failure: str | None = None,
    spec: str = "Build Task Tracker",
    timeout: float = 10.0,
) -> Job:
    contract_path = wt / ".hub" / "contracts" / f"{task_id}.md"
    contract_path.parent.mkdir(parents=True, exist_ok=True)
    if not contract_path.exists():
        contract_path.write_text("# Contract: T1\n", encoding="utf-8")
    return Job(
        run_id=run_id,
        task_id=task_id,
        title="Task",
        worktree=wt,
        contract_path=contract_path,
        attempt=attempt,
        failure=failure,
        timeout=timeout,
        spec=spec,
    )


def test_detect_agents_found_cached_and_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(adapters, "AGENT_SPECS", {"fake": fake_spec()})
    first = asyncio.run(detect_agents())
    assert len(first) == 1
    assert first[0]["name"] == "fake"
    assert first[0]["found"] is True
    assert first[0]["version"].startswith("Python")

    # Mutate AGENT_SPECS; cached result must still be returned.
    monkeypatch.setattr(
        adapters,
        "AGENT_SPECS",
        {
            "missing": AgentSpec(
                "missing",
                "definitely_nonexistent_cli_xyz_123",
                (),
                (),
                ("--version",),
            )
        },
    )
    cached = asyncio.run(detect_agents())
    assert cached[0]["name"] == "fake"

    clear_agent_cache()
    missing = asyncio.run(detect_agents())
    assert missing[0]["found"] is False
    assert missing[0]["version"] is None


@requires_git
def test_cli_worker_write_prompt_and_ignored_in_sandbox(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FAKE_MODE", "write")
    monkeypatch.setenv("FAKE_SCENARIO", "clean")

    run = create_run("Adapter write", "Build Task Tracker")
    run_id = run["id"]
    plan = create_plan(run_id, None)
    asyncio.run(ensure_sandbox(run_id, plan))
    wt = asyncio.run(ensure_task_worktree(run_id, "T1"))

    worker = CliWorker(fake_spec())
    job = _make_job(
        run_id,
        wt,
        task_id="T1",
        attempt=1,
        failure="previous error detail",
        spec="Custom project spec",
    )
    res = asyncio.run(worker.run(job))
    assert res.status == "ok"
    assert (wt / "api" / "tasks.py").is_file()

    prompt_text = (wt / ".hub" / "runtime" / "T1-prompt.md").read_text(
        encoding="utf-8"
    )
    assert "Attempt: 1 of 3" in prompt_text
    assert "Custom project spec" in prompt_text
    assert "Backend API" in prompt_text
    assert "previous error detail" in prompt_text
    assert "-question.md" in prompt_text

    status_out = subprocess.check_output(
        ["git", "status", "--porcelain"],
        cwd=wt,
        text=True,
    )
    assert "T1-prompt.md" not in status_out
    assert ".hub/" not in status_out


def test_cli_worker_rate_limit_and_fail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wt = tmp_path / "wt"
    wt.mkdir()
    run_id = "run_20261128-000000_0001"
    worker = CliWorker(fake_spec())

    monkeypatch.setenv("FAKE_MODE", "rate_limit")
    rl = asyncio.run(worker.run(_make_job(run_id, wt)))
    assert rl.status == "rate_limited"
    assert "429" in rl.message

    monkeypatch.setenv("FAKE_MODE", "fail")
    err = asyncio.run(worker.run(_make_job(run_id, wt, attempt=2)))
    assert err.status == "error"
    assert "3" in err.message


def test_cli_worker_env_filtering(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wt = tmp_path / "wt"
    wt.mkdir()
    run_id = "run_20261128-000000_0002"
    monkeypatch.setenv("FAKE_MODE", "env")
    monkeypatch.setenv("FAKE_SECRET_TOKEN", "top-secret-value")

    asyncio.run(CliWorker(fake_spec()).run(_make_job(run_id, wt)))
    env_names_1 = (wt / "env.txt").read_text(encoding="utf-8").splitlines()
    assert "FAKE_SECRET_TOKEN" not in env_names_1

    asyncio.run(
        CliWorker(fake_spec(env_allow=("FAKE_SECRET_TOKEN",))).run(
            _make_job(run_id, wt, attempt=2)
        )
    )
    env_names_2 = (wt / "env.txt").read_text(encoding="utf-8").splitlines()
    assert "FAKE_SECRET_TOKEN" in env_names_2


def _wait_pid_dead(pid: int, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not pid_alive(pid):
            return True
        time.sleep(0.1)
    return not pid_alive(pid)


def test_cli_worker_timeout_and_stop_kill_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wt = tmp_path / "wt"
    wt.mkdir()
    run_id = "run_20261128-000000_0003"
    monkeypatch.setenv("FAKE_MODE", "child")
    worker = CliWorker(fake_spec())

    res_to = asyncio.run(worker.run(_make_job(run_id, wt, timeout=0.6)))
    assert res_to.status == "timeout"
    child_pid_1 = int((wt / "child.pid").read_text(encoding="utf-8").strip())
    assert _wait_pid_dead(child_pid_1) is True

    (wt / "child.pid").unlink(missing_ok=True)

    async def _run_and_stop():
        task = asyncio.create_task(
            worker.run(_make_job(run_id, wt, attempt=2, timeout=20.0))
        )
        deadline = time.monotonic() + 3.0
        while not (wt / "child.pid").is_file() and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        request_stop("abort")
        return await task

    res_stop = asyncio.run(_run_and_stop())
    assert res_stop.status == "error"
    assert res_stop.message == "stop requested"
    child_pid_2 = int((wt / "child.pid").read_text(encoding="utf-8").strip())
    assert _wait_pid_dead(child_pid_2) is True


def test_cli_worker_log_redacted_and_capped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wt = tmp_path / "wt"
    wt.mkdir()
    run_id = "run_20261128-000000_0004"
    secret = "AI" + "za" + "S" + "y" + "D" + "x" * 32
    monkeypatch.setattr(adapters, "LOG_CAP_BYTES", 120)

    script = wt / "noisy_agent.py"
    script.write_text(
        f"print('secret=' + {secret!r})\nprint('A' * 500)\n",
        encoding="utf-8",
    )
    spec = AgentSpec("noisy", sys.executable, (str(script),), (), ("--version",))
    res = asyncio.run(CliWorker(spec).run(_make_job(run_id, wt)))
    assert res.status == "ok"
    assert res.log is not None

    log_file = config.get_data_dir() / res.log
    assert log_file.is_file()
    raw_bytes = log_file.read_bytes()
    assert len(raw_bytes) <= 120
    text = raw_bytes.decode("utf-8", errors="replace")
    assert secret not in text
    assert "[REDACTED]" in text


def test_known_six_agents_custom_registry_and_scan_path(tmp_path: Path) -> None:
    assert {"codex", "cursor", "antigravity", "claude", "gemini", "opencode"} <= set(
        AGENT_SPECS.keys()
    )

    with pytest.raises(ValueError):
        validate_custom_agent({"name": "codex", "executable": "codex"})
    with pytest.raises(ValueError):
        validate_custom_agent({"name": "bad name", "executable": "foo"})
    with pytest.raises(ValueError):
        validate_custom_agent({"name": "mycli", "executable": "foo;rm -rf"})

    added = add_custom_agent(
        {
            "name": "mycli",
            "display_name": "My Custom CLI",
            "executable": sys.executable,
            "base_args": [str(Path(__file__).resolve().parent / "fake_agent.py")],
            "version_args": ["--version"],
            "model_flag": "--model",
            "effort_flag": "--effort",
        }
    )
    assert added["name"] == "mycli"
    assert "mycli" in all_specs()
    assert get_spec("mycli").custom is True
    assert isinstance(get_worker("mycli"), CliWorker)

    agents = asyncio.run(detect_agents())
    my_entry = next(a for a in agents if a["name"] == "mycli")
    assert my_entry["found"] is True
    assert my_entry["custom"] is True
    assert my_entry["display_name"] == "My Custom CLI"

    remove_custom_agent("mycli")
    assert "mycli" not in all_specs()

    scanned = scan_path(limit=50)
    assert isinstance(scanned, list)
    assert len(scanned) <= 50


def test_model_tier_resolution_and_cli_worker_flags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = fake_spec(
        model_flag="--model",
        effort_flag="--effort",
        efforts=("minimal", "low", "medium", "high"),
        list_models_args=(str(Path(__file__).resolve().parent / "fake_agent.py"), "--list-models"),
    )
    monkeypatch.setattr(adapters, "AGENT_SPECS", {"fake": spec})
    assert resolve_model("fake", "cheap") == (None, None)

    update_settings(
        {
            "model_profiles": {
                "fake": {
                    "cheap": {"model": "custom-mini", "effort": "minimal"},
                    "strong": {"model": "custom-pro", "effort": "high"},
                }
            }
        }
    )
    assert resolve_model("fake", "cheap") == ("custom-mini", "minimal")
    assert resolve_model("fake", "strong") == ("custom-pro", "high")
    assert build_model_args(spec, "custom-mini", "minimal") == [
        "--model",
        "custom-mini",
        "--effort",
        "minimal",
    ]
    # Effort not in spec.efforts is omitted
    assert build_model_args(spec, "custom-mini", "ultra") == ["--model", "custom-mini"]

    # Codex style effort_args
    codex_spec = AgentSpec(
        "codex",
        "codex",
        ("exec",),
        (),
        ("--version",),
        model_flag="-m",
        effort_args=("-c", "model_reasoning_effort={effort}"),
        efforts=("low", "medium", "high", "xhigh", "max", "ultra"),
    )
    assert build_model_args(codex_spec, "luna-test", "high") == [
        "-m",
        "luna-test",
        "-c",
        "model_reasoning_effort=high",
    ]

    # CliWorker passes resolved model/effort before prompt arg
    wt = tmp_path / "wt"
    wt.mkdir()
    monkeypatch.setenv("FAKE_MODE", "argv")
    job = _make_job("run_20261128-000000_0005", wt)
    job.tier = "cheap"
    res = asyncio.run(CliWorker(spec).run(job))
    assert res.status == "ok"
    assert res.tier == "cheap"
    assert res.model == "custom-mini"
    passed = json.loads((wt / "argv.json").read_text(encoding="utf-8"))
    assert "--model" in passed and "custom-mini" in passed
    assert "--effort" in passed and "minimal" in passed
    assert passed[-1].startswith("Read the file .hub/runtime/T1-prompt.md")

    # Disabling efficient_mode omits tier model flags
    update_settings({"efficient_mode": False})
    assert resolve_model("fake", "cheap") == (None, None)

    catalog = asyncio.run(list_models("fake"))
    ids = [m["id"] for m in catalog["models"]]
    assert "fake-mini" in ids and "fake-pro" in ids
