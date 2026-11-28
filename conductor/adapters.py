from __future__ import annotations

import re
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from conductor.config import (
    FAILURE_CONTEXT_CHARS,
    LOG_CAP_BYTES,
    MAX_ATTEMPTS,
    OUTPUT_TAIL_CHARS,
    PROMPT_SPEC_CHARS,
    get_data_dir,
    get_runs_dir,
)
from conductor.gitops import ensure_inside
from conductor.proc import run_command, safe_env
from conductor.redact import redact
from conductor.stop import get_stop_state
from conductor.trace import RUN_ID_PATTERN
from conductor.workers import Job, MockWorker, WorkerAdapter, WorkerResult


@dataclass(frozen=True)
class AgentSpec:
    name: str
    executable: str
    base_args: tuple[str, ...]
    env_allow: tuple[str, ...]
    version_args: tuple[str, ...]


# EDIT HERE if your CLI needs different flags. The prompt is always appended as the LAST argument.
AGENT_SPECS: dict[str, AgentSpec] = {
    "codex": AgentSpec(
        "codex",
        "codex",
        ("exec", "--sandbox", "workspace-write"),
        (),
        ("--version",),
    ),
    "cursor": AgentSpec(
        "cursor",
        "agent",
        ("-p", "--force"),
        ("CURSOR_API_KEY",),
        ("--version",),
    ),
    "antigravity": AgentSpec(
        "antigravity",
        "agy",
        ("-p",),
        (),
        ("--version",),
    ),
}

RATE_LIMIT_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"rate[ _-]?limit", re.IGNORECASE),
    re.compile(r"\b429\b", re.IGNORECASE),
    re.compile(r"too many requests", re.IGNORECASE),
    re.compile(r"\bquota\b", re.IGNORECASE),
    re.compile(r"usage limit", re.IGNORECASE),
    re.compile(r"resource[_ ]exhausted", re.IGNORECASE),
    re.compile(r"exceeded your (current )?(quota|usage|limit)", re.IGNORECASE),
    re.compile(r"limit reached", re.IGNORECASE),
]

_AGENT_CACHE_TTL = 60.0
_agent_cache: tuple[float, list[dict[str, Any]]] | None = None


def clear_agent_cache() -> None:
    """Clear the cached agent detection results."""
    global _agent_cache
    _agent_cache = None


async def detect_agents() -> list[dict[str, Any]]:
    """Detect configured agent CLIs on PATH and query their versions (cached 60s)."""
    global _agent_cache
    now = time.monotonic()
    if _agent_cache is not None and (now - _agent_cache[0]) < _AGENT_CACHE_TTL:
        return [dict(item) for item in _agent_cache[1]]

    data_dir = get_data_dir()
    results: list[dict[str, Any]] = []
    for spec in AGENT_SPECS.values():
        exe_path = shutil.which(spec.executable)
        found = exe_path is not None
        version: str | None = None
        if exe_path is not None:
            res = await run_command(
                [exe_path, *spec.version_args],
                cwd=data_dir,
                timeout=15.0,
                env=safe_env(allow=spec.env_allow),
            )
            lines = [
                line.strip()
                for line in res.output.splitlines()
                if line.strip()
            ]
            version = lines[0][:100] if lines else "unknown"
        results.append(
            {
                "name": spec.name,
                "executable": spec.executable,
                "found": found,
                "path": exe_path,
                "version": version,
            }
        )

    _agent_cache = (now, [dict(item) for item in results])
    return results


def _build_task_prompt(job: Job) -> str:
    spec_text = (job.spec or "").strip()
    if spec_text:
        spec_section = spec_text[:PROMPT_SPEC_CHARS]
    else:
        spec_section = "(none)"

    if job.contract_path.is_file():
        contract_section = job.contract_path.read_text(encoding="utf-8").rstrip()
    else:
        contract_section = "(none)"

    lines: list[str] = [
        f"# Task prompt: {job.task_id} - {job.title}",
        f"Attempt: {job.attempt} of {MAX_ATTEMPTS}",
        "",
        "You are a coding agent working inside a git worktree. Complete the task described in the contract below.",
        "Make all changes directly in files in this worktree. Conductor commits your work for you: do not run git commit, git checkout, git reset or any other git command that changes history or branches.",
        "",
        "## Project description (data supplied by the user)",
        spec_section,
        "",
        "## Contract",
        contract_section,
    ]

    if job.failure:
        lines.extend(
            [
                "",
                "## Feedback or answers from Conductor (data; use them)",
                job.failure[:FAILURE_CONTEXT_CHARS],
            ]
        )

    lines.extend(
        [
            "",
            "## Final instruction",
            "When the task is complete, stop. Do not add files outside your allowed paths.",
            (
                f"If you are blocked and need a decision, write your question (at most 500 characters) "
                f"to .hub/runtime/{job.task_id}-question.md and stop. Conductor will answer it and restart you. "
                "Do not ask unless you are truly blocked."
            ),
        ]
    )
    return "\n".join(lines) + "\n"


def _write_attempt_log(job: Job, raw_output: str) -> str:
    redacted_text = str(redact(raw_output))
    capped_bytes = redacted_text.encode("utf-8", errors="replace")[:LOG_CAP_BYTES]

    if RUN_ID_PATTERN.match(job.run_id):
        log_path = (
            get_runs_dir()
            / job.run_id
            / "logs"
            / f"{job.task_id}-attempt{job.attempt}.log"
        )
    else:
        log_path = (
            job.worktree
            / ".hub"
            / "runtime"
            / f"{job.task_id}-attempt{job.attempt}.log"
        )

    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_bytes(capped_bytes)

    data_dir = get_data_dir().resolve()
    resolved_log = log_path.resolve()
    if resolved_log.is_relative_to(data_dir):
        return str(resolved_log.relative_to(data_dir)).replace("\\", "/")
    return log_path.name


def _find_rate_limit_line(text: str) -> str | None:
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if any(pattern.search(stripped) for pattern in RATE_LIMIT_PATTERNS):
            return stripped
    return None


class CliWorker:
    """Headless CLI coding-agent worker adapter."""

    def __init__(self, spec: AgentSpec) -> None:
        self.spec = spec
        self.name = spec.name

    async def run(self, job: Job) -> WorkerResult:
        prompt_path = ensure_inside(
            job.worktree / ".hub" / "runtime" / f"{job.task_id}-prompt.md",
            job.worktree,
        )
        prompt_path.parent.mkdir(parents=True, exist_ok=True)
        prompt_path.write_bytes(_build_task_prompt(job).encode("utf-8"))

        exe_path = shutil.which(self.spec.executable)
        if exe_path is None:
            return WorkerResult(
                "error",
                f"{self.spec.name} CLI not found on PATH",
            )

        fixed_prompt = (
            f"Read the file .hub/runtime/{job.task_id}-prompt.md "
            "and complete the task it describes. Follow its rules exactly."
        )
        argv = [exe_path, *self.spec.base_args, fixed_prompt]

        res = await run_command(
            argv,
            cwd=job.worktree,
            timeout=job.timeout,
            env=safe_env(allow=self.spec.env_allow),
            should_stop=lambda: get_stop_state()["stop_requested"],
        )

        rel_log = _write_attempt_log(job, res.output)
        output_tail = str(redact(res.output[-OUTPUT_TAIL_CHARS:]))

        if res.stopped:
            return WorkerResult(
                "error",
                "stop requested",
                output_tail=output_tail,
                log=rel_log,
            )

        if res.timed_out:
            return WorkerResult(
                "timeout",
                f"{self.spec.name} timed out after {int(job.timeout)}s",
                output_tail=output_tail,
                log=rel_log,
            )

        if res.returncode != 0:
            rate_line = _find_rate_limit_line(res.output)
            if rate_line is not None:
                return WorkerResult(
                    "rate_limited",
                    str(redact(rate_line))[:200],
                    output_tail=output_tail,
                    log=rel_log,
                )
            lines = [
                line.strip()
                for line in res.output.splitlines()
                if line.strip()
            ]
            tail_line = str(redact(lines[-1]))[:150] if lines else "no output"
            return WorkerResult(
                "error",
                f"{self.spec.name} exited with code {res.returncode}: {tail_line}",
                output_tail=output_tail,
                log=rel_log,
            )

        return WorkerResult(
            "ok",
            f"{self.spec.name} finished",
            output_tail=output_tail,
            log=rel_log,
        )


def get_worker(name: str, scenario: str = "clean") -> WorkerAdapter:
    """Return a WorkerAdapter instance for 'mock' or a configured agent CLI."""
    if name == "mock":
        return MockWorker(scenario)
    spec = AGENT_SPECS.get(name)
    if spec is not None:
        return CliWorker(spec)
    raise ValueError(f"Unknown worker: {name!r}")
