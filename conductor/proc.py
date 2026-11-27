from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass
from pathlib import Path

_SENSITIVE_ENV_PARTS = ("KEY", "TOKEN", "SECRET", "PASSWORD", "CREDENTIAL")


def safe_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Return a sanitized copy of os.environ for child processes."""
    env: dict[str, str] = {}
    for name, value in os.environ.items():
        upper = name.upper()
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


@dataclass
class CommandResult:
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool

    @property
    def output(self) -> str:
        return self.stdout + self.stderr


async def _kill_and_wait(proc: asyncio.subprocess.Process) -> tuple[bytes, bytes]:
    try:
        proc.kill()
    except ProcessLookupError:
        pass
    try:
        return await proc.communicate()
    except Exception:
        await proc.wait()
        return b"", b""


async def run_command(
    argv: list[str],
    cwd: Path,
    timeout: float,
    env: dict[str, str] | None = None,
) -> CommandResult:
    """Run an executable without a shell, capturing output with timeout handling."""
    proc = await asyncio.create_subprocess_exec(
        *argv,
        cwd=str(cwd),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env if env is not None else safe_env(),
    )
    try:
        stdout_b, stderr_b = await asyncio.wait_for(
            proc.communicate(),
            timeout=timeout,
        )
        return CommandResult(
            returncode=proc.returncode if proc.returncode is not None else 0,
            stdout=stdout_b.decode("utf-8", errors="replace"),
            stderr=stderr_b.decode("utf-8", errors="replace"),
            timed_out=False,
        )
    except asyncio.TimeoutError:
        stdout_b, stderr_b = await _kill_and_wait(proc)
        return CommandResult(
            returncode=-1,
            stdout=stdout_b.decode("utf-8", errors="replace"),
            stderr=stderr_b.decode("utf-8", errors="replace"),
            timed_out=True,
        )
    except asyncio.CancelledError:
        await _kill_and_wait(proc)
        raise
