from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from conductor.config import get_runs_dir
from conductor.gitops import git
from conductor.stop import clear_stop

RUN_ID = "run_20261128-120000_abcd"


@pytest.fixture(autouse=True)
def _env_setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONDUCTOR_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("CONDUCTOR_SIM_DELAY", "0.01")
    clear_stop()
    yield
    clear_stop()


def test_git_rejects_push(tmp_path: Path) -> None:
    run_root = get_runs_dir() / RUN_ID
    run_root.mkdir(parents=True, exist_ok=True)
    with pytest.raises(ValueError, match="Disallowed git subcommand"):
        asyncio.run(git(RUN_ID, ["push"], cwd=run_root))


def test_git_rejects_cwd_outside_run_folder(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir(parents=True, exist_ok=True)
    with pytest.raises(ValueError, match="must be inside"):
        asyncio.run(git(RUN_ID, ["status"], cwd=outside))


def test_git_rejects_invalid_run_id(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="Invalid run_id"):
        asyncio.run(git("../escape", ["status"], cwd=tmp_path))
