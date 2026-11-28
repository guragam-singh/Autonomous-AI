from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

import pytest

from conductor.proc import assert_safe_args, run_command, safe_env
from conductor.stop import clear_stop
from tests.helpers import pid_alive

FAKE_AGENT = Path(__file__).resolve().parent / "fake_agent.py"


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


def test_safe_env_allow_preserves_selected_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MY_TEST_TOKEN", "keep-value")
    monkeypatch.setenv("OTHER_SECRET", "drop-value")

    env = safe_env(allow=("MY_TEST_TOKEN",))
    assert env["MY_TEST_TOKEN"] == "keep-value"
    assert "OTHER_SECRET" not in env


def test_assert_safe_args() -> None:
    with pytest.raises(ValueError):
        assert_safe_args(["python", "bad\x00arg"])

    for bad in ("a&b", "a|b", "a<b", "a>b", "a^b", "a%b", 'a"b', "a\nb", "a\rb"):
        with pytest.raises(ValueError):
            assert_safe_args(["C:\\tools\\codex.cmd", bad])
        assert_safe_args(["python", bad])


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
    assert res.stopped is False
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
    assert res.stopped is False
    assert res.returncode == -1


def test_run_command_should_stop(tmp_path: Path) -> None:
    start = time.monotonic()

    def should_stop() -> bool:
        return (time.monotonic() - start) >= 0.15

    res = asyncio.run(
        run_command(
            [sys.executable, "-c", "import time; time.sleep(10)"],
            cwd=tmp_path,
            timeout=10.0,
            should_stop=should_stop,
        )
    )
    assert res.stopped is True
    assert res.timed_out is False
    assert (time.monotonic() - start) < 5.0


def _wait_child_pid(pid_file: Path, timeout: float = 3.0) -> int:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pid_file.is_file():
            raw = pid_file.read_text(encoding="utf-8").strip()
            if raw:
                return int(raw)
        time.sleep(0.05)
    raise AssertionError("child.pid was not written in time")


def _wait_pid_dead(pid: int, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not pid_alive(pid):
            return True
        time.sleep(0.1)
    return not pid_alive(pid)


def test_timeout_kills_child_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_MODE", "child")
    res = asyncio.run(
        run_command(
            [sys.executable, str(FAKE_AGENT), "Read .hub/runtime/T1-prompt.md"],
            cwd=tmp_path,
            timeout=0.6,
        )
    )
    assert res.timed_out is True
    child_pid = int((tmp_path / "child.pid").read_text(encoding="utf-8").strip())
    assert _wait_pid_dead(child_pid) is True


def test_cancel_kills_child_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_MODE", "child")

    async def _run_and_cancel() -> int:
        task = asyncio.create_task(
            run_command(
                [sys.executable, str(FAKE_AGENT), "Read .hub/runtime/T1-prompt.md"],
                cwd=tmp_path,
                timeout=30.0,
            )
        )
        child_pid = await asyncio.to_thread(_wait_child_pid, tmp_path / "child.pid")
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return child_pid

    child_pid = asyncio.run(_run_and_cancel())
    assert _wait_pid_dead(child_pid) is True
