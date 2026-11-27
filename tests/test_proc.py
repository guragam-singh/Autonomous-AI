from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

from conductor.proc import run_command, safe_env
from conductor.stop import clear_stop


@pytest.fixture(autouse=True)
def _env_setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONDUCTOR_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("CONDUCTOR_SIM_DELAY", "0.01")
    clear_stop()
    yield
    clear_stop()


def test_safe_env_filters_secrets_and_git_vars(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret")
    monkeypatch.setenv("GH_TOKEN", "tok")
    monkeypatch.setenv("MY_SECRET_VAL", "sec")
    monkeypatch.setenv("DB_PASSWORD", "pw")
    monkeypatch.setenv("AWS_CREDENTIAL_FILE", "cred")
    monkeypatch.setenv("GIT_DIR", "/tmp/evil")
    monkeypatch.setenv("PYTHONPATH", "/tmp/py")

    env = safe_env()
    assert "OPENAI_API_KEY" not in env
    assert "GH_TOKEN" not in env
    assert "MY_SECRET_VAL" not in env
    assert "DB_PASSWORD" not in env
    assert "AWS_CREDENTIAL_FILE" not in env
    assert "GIT_DIR" not in env
    assert "PYTHONPATH" not in env
    assert "PATH" in env or "Path" in env
    assert env["PYTHONDONTWRITEBYTECODE"] == "1"
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["LC_ALL"] == "C"


def test_run_command_captures_output(tmp_path: Path) -> None:
    res = asyncio.run(
        run_command(
            [sys.executable, "-c", "print('hi')"],
            cwd=tmp_path,
            timeout=10.0,
        )
    )
    assert res.returncode == 0
    assert res.timed_out is False
    assert res.stdout.strip() == "hi"
    assert "hi" in res.output


def test_run_command_timeout(tmp_path: Path) -> None:
    res = asyncio.run(
        run_command(
            [sys.executable, "-c", "import time; time.sleep(5)"],
            cwd=tmp_path,
            timeout=0.1,
        )
    )
    assert res.timed_out is True
    assert res.returncode == -1
