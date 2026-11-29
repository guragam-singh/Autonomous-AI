from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def pid_alive(pid: int) -> bool:
    """Return True if a process with the given PID is currently running."""
    if pid <= 0:
        return False
    if os.name == "nt":
        proc = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
            capture_output=True,
            text=True,
        )
        return str(pid) in proc.stdout
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def fake_spec(
    env_allow: tuple[str, ...] = (),
    *,
    name: str = "fake",
    model_flag: str | None = None,
    effort_flag: str | None = None,
    effort_format: str | None = None,
    effort_args: tuple[str, ...] = (),
    efforts: tuple[str, ...] = (),
    arg_variants: tuple[tuple[str, ...], ...] = (),
    list_models_args: tuple[str, ...] | None = None,
):
    """Return an AgentSpec pointing at tests/fake_agent.py."""
    from conductor.adapters import AgentSpec

    agent_script = Path(__file__).resolve().parent / "fake_agent.py"
    return AgentSpec(
        name=name,
        executable=sys.executable,
        base_args=(str(agent_script),),
        env_allow=env_allow,
        version_args=("--version",),
        model_flag=model_flag,
        effort_flag=effort_flag,
        effort_format=effort_format,
        effort_args=effort_args,
        efforts=efforts,
        arg_variants=arg_variants,
        list_models_args=list_models_args,
    )
