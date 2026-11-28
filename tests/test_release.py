from __future__ import annotations

import asyncio
import shutil
import subprocess
from pathlib import Path

import pytest

from conductor.adapters import clear_agent_cache
from conductor.engine import execute_plan
from conductor.planner import create_plan
from conductor.policy import PolicyViolation, grant_approval
from conductor.runs import create_run
from conductor.sandbox import AlreadyReleased, release_to_main, repo_dir
from conductor.stop import clear_stop
from conductor.trace import read_records, verify_trace
from conductor.workers import MockWorker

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
def test_release_to_main_requires_approval_and_fast_forwards() -> None:
    run = create_run("Release test", "Build and release")
    run_id = run["id"]
    plan = create_plan(run_id, None)
    grant_approval(run_id, "plan", plan.version, "user")

    asyncio.run(execute_plan(run_id, MockWorker("clean"), "clean"))

    with pytest.raises(PolicyViolation) as exc_info:
        asyncio.run(release_to_main(run_id))
    assert exc_info.value.rule == "release_approval"

    grant_approval(run_id, "release", plan.version, "user")
    short_sha = asyncio.run(release_to_main(run_id))
    assert len(short_sha) == 8

    repo = repo_dir(run_id)
    main_head = subprocess.check_output(
        ["git", "rev-parse", "main"], cwd=repo, text=True
    ).strip()
    integ_head = subprocess.check_output(
        ["git", "rev-parse", "integration"], cwd=repo, text=True
    ).strip()
    assert main_head == integ_head

    with pytest.raises(AlreadyReleased):
        asyncio.run(release_to_main(run_id))

    assert any(r["type"] == "release_done" for r in read_records(run_id))
    assert verify_trace(run_id)["valid"] is True
