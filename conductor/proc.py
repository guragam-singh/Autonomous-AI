from __future__ import annotations

import asyncio
import os
import signal
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

_SENSITIVE_ENV_PARTS = ("KEY", "TOKEN", "SECRET", "PASSWORD", "CREDENTIAL")
_CMD_UNSAFE_CHARS = set('&|<>^%"\n\r')


def safe_env(
    extra: dict[str, str] | None = None,
    allow: Iterable[str] = (),
) -> dict[str, str]:
    """Return a sanitized copy of os.environ for child processes."""
    allowed_names = {name.upper() for name in allow}
    env: dict[str, str] = {}
    for name, value in os.environ.items():
        upper = name.upper()
        if upper in allowed_names:
            env[name] = value
            continue
        if upper == "PYTHONPATH":
            continue
        if upper.startswith("GIT_"):
            continue
        if any(part in upper for part in _SENSITIVE_ENV_PARTS):
            continue
        env[name] = value

    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["LC_ALL"] = "C"
    if extra:
        env.update(extra)
    return env


def assert_safe_args(argv: list[str]) -> None:
    """Reject NUL bytes and shell metacharacters when invoking .cmd/.bat wrappers."""
    if not argv:
        raise ValueError("argv must not be empty")
    for arg in argv:
        if "\x00" in arg:
            raise ValueError("argv must not contain NUL characters")
    exe_lower = argv[0].lower()
    if exe_lower.endswith(".cmd") or exe_lower.endswith(".bat"):
        for arg in argv[1:]:
            if any(ch in _CMD_UNSAFE_CHARS for ch in arg):
                raise ValueError(
                    "Unsafe character in argument for .cmd/.bat executable"
                )


@dataclass
class CommandResult:
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool
    stopped: bool = False

    @property
    def output(self) -> str:
        return self.stdout + self.stderr


async def kill_tree(pid: int) -> None:
    """Terminate a process and all of its descendants."""
    if pid <= 0:
        return
    if os.name == "nt":
        try:
            proc = await asyncio.create_subprocess_exec(
                "taskkill",
                "/PID",
                str(pid),
                "/T",
                "/F",
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await asyncio.wait_for(proc.wait(), timeout=5.0)
        except Exception:
            pass
        return

    try:
        pgid = os.getpgid(pid)
        os.killpg(pgid, signal.SIGKILL)
    except ProcessLookupError:
        return
    except Exception:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except Exception:
            pass


async def _finish_after_kill(
    comm_task: asyncio.Task[tuple[bytes, bytes]],
    proc: asyncio.subprocess.Process,
) -> tuple[bytes, bytes]:
    done, _ = await asyncio.wait({comm_task}, timeout=5.0)
    if comm_task in done:
        try:
            return comm_task.result()
        except Exception:
            return b"", b""
    comm_task.cancel()
    try:
        await asyncio.wait_for(proc.wait(), timeout=5.0)
    except Exception:
        pass
    return b"", b""


async def run_command(
    argv: list[str],
    cwd: Path,
    timeout: float,
    env: dict[str, str] | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> CommandResult:
    """Run an executable without a shell, polling stop and killing the process tree."""
    assert_safe_args(argv)

    spawn_kwargs: dict[str, object] = {}
    if os.name != "nt":
        spawn_kwargs["start_new_session"] = True

    proc = await asyncio.create_subprocess_exec(
        *argv,
        cwd=str(cwd),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env if env is not None else safe_env(),
        **spawn_kwargs,
    )
    comm_task: asyncio.Task[tuple[bytes, bytes]] = asyncio.create_task(
        proc.communicate()
    )
    deadline = time.monotonic() + timeout

    try:
        while True:
            if should_stop is not None and should_stop():
                await kill_tree(proc.pid)
                stdout_b, stderr_b = await _finish_after_kill(comm_task, proc)
                return CommandResult(
                    returncode=-1,
                    stdout=stdout_b.decode("utf-8", errors="replace"),
                    stderr=stderr_b.decode("utf-8", errors="replace"),
                    timed_out=False,
                    stopped=True,
                )

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                await kill_tree(proc.pid)
                stdout_b, stderr_b = await _finish_after_kill(comm_task, proc)
                return CommandResult(
                    returncode=-1,
                    stdout=stdout_b.decode("utf-8", errors="replace"),
                    stderr=stderr_b.decode("utf-8", errors="replace"),
                    timed_out=True,
                    stopped=False,
                )

            step = min(0.5, remaining)
            done, _ = await asyncio.wait({comm_task}, timeout=step)
            if comm_task in done:
                stdout_b, stderr_b = comm_task.result()
                return CommandResult(
                    returncode=proc.returncode if proc.returncode is not None else 0,
                    stdout=stdout_b.decode("utf-8", errors="replace"),
                    stderr=stderr_b.decode("utf-8", errors="replace"),
                    timed_out=False,
                    stopped=False,
                )
    except asyncio.CancelledError:
        await kill_tree(proc.pid)
        await _finish_after_kill(comm_task, proc)
        raise
