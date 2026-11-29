from __future__ import annotations

import asyncio
import json
import shutil
from pathlib import Path

import pytest

import conductor.adapters as adapters
import conductor.doctor as doctor
from conductor.adapters import CliWorker, clear_agent_cache, clear_model_cache
from conductor.cli import main as cli_main
from conductor.keys import reset_state
from conductor.plan import PlanInput, TaskInput
from conductor.planner import create_plan
from conductor.runs import create_run
from conductor.sandbox import ensure_sandbox, ensure_task_worktree
from conductor.settings import update_settings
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
    monkeypatch.setattr(adapters, "AGENT_SPECS", {})
    clear_stop()
    clear_agent_cache()
    clear_model_cache()
    reset_state()
    yield
    clear_stop()
    clear_agent_cache()
    clear_model_cache()
    reset_state()


def test_doctor_no_write_and_models_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_script = str(Path(__file__).resolve().parent / "fake_agent.py")
    spec = fake_spec(
        name="fake",
        model_flag="--model",
        effort_flag="--effort",
        efforts=("low", "medium", "high"),
        list_models_args=(fake_script, "debug", "models"),
    )
    monkeypatch.setattr(adapters, "AGENT_SPECS", {"fake": spec})
    monkeypatch.setenv("FAKE_MODE", "models_json")
    update_settings(
        {
            "brain": "mock",
            "model_profiles": {
                "fake": {
                    "cheap": {"model": "beta-mini", "effort": "low"},
                    "strong": {"model": "alpha-1", "effort": "high"},
                }
            },
        }
    )

    m_code = cli_main(["models"])
    assert m_code == 0
    m_out = capsys.readouterr().out
    assert "fake: models=3" in m_out
    assert "cheap: model=beta-mini effort=low flags=['--model', 'beta-mini', '--effort', 'low']" in m_out
    assert "strong: model=alpha-1 effort=high flags=['--model', 'alpha-1', '--effort', 'high']" in m_out

    # Test doctor --no-write in a fake repo root so doctor-report.md isn't touched and LICENSE can be tested cleanly
    fake_repo = tmp_path / "repo"
    fake_repo.mkdir()
    (fake_repo / "LICENSE").write_text("MIT License\n", encoding="utf-8")
    (fake_repo / ".gitignore").write_text("data/\n.env\n.venv/\ndist/\n", encoding="utf-8")
    (fake_repo / "README.md").write_text("# Demo\n", encoding="utf-8")
    (fake_repo / "AGENT.md").write_text("# Agent\n", encoding="utf-8")
    (fake_repo / "SAFETY.md").write_text("# Safety\n", encoding="utf-8")
    (fake_repo / "DEMO.md").write_text("# Demo\n", encoding="utf-8")
    (fake_repo / ".env.example").write_text("GEMINI_API_KEY=\n", encoding="utf-8")
    monkeypatch.setattr(doctor, "REPO_ROOT", fake_repo)

    d_code, rows = asyncio.run(doctor.run_doctor(write_report=False))
    assert d_code == 0
    assert not (fake_repo / "doctor-report.md").exists()
    by_name = {r["name"]: r for r in rows}
    assert by_name["system_check"]["status"] in ("PASS", "WARN")
    assert by_name["tier_mapping"]["status"] == "PASS"
    assert by_name["selfcheck"]["status"] == "PASS"
    assert by_name["policy_battery"]["status"] == "PASS"
    assert by_name["static_web"]["status"] == "PASS"
    assert by_name["api_smoke"]["status"] == "PASS"
    assert by_name["repo_hygiene"]["status"] == "WARN"  # traces/ missing


@requires_git
def test_tier_model_flags_reach_cli_worker_argv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    args_file = tmp_path / "worker_argv.json"
    monkeypatch.setenv("FAKE_ARGS_FILE", str(args_file))
    monkeypatch.setenv("FAKE_MODE", "write")
    monkeypatch.setenv("FAKE_SCENARIO", "clean")

    spec = fake_spec(
        name="fake",
        model_flag="-m",
        effort_flag="--effort",
        efforts=("low", "medium", "high"),
    )
    monkeypatch.setattr(adapters, "AGENT_SPECS", {"fake": spec})
    update_settings(
        {
            "efficient_mode": True,
            "model_profiles": {
                "fake": {
                    "cheap": {"model": "tier-cheap-m", "effort": "low"},
                    "strong": {"model": "tier-strong-m", "effort": "high"},
                }
            },
        }
    )

    run = create_run("Tier CLI args", "Spec")
    plan = create_plan(
        run["id"],
        PlanInput(
            tasks=[
                TaskInput(
                    id="T1",
                    title="Cheap docs task",
                    role="docs",
                    tier="cheap",
                    zone=["docs/"],
                    definition_of_done=["Done"],
                )
            ]
        ),
    )
    asyncio.run(ensure_sandbox(run["id"], plan))
    wt = asyncio.run(ensure_task_worktree(run["id"], "T1"))
    res = asyncio.run(
        CliWorker(spec).run(
            Job(run["id"], "T1", "Cheap docs task", wt, wt / ".hub" / "contracts" / "T1.md", 1, None, 10.0, tier="cheap")
        )
    )
    assert res.status == "ok"
    passed = json.loads(args_file.read_text(encoding="utf-8"))
    assert passed[0:4] == ["-m", "tier-cheap-m", "--effort", "low"]
