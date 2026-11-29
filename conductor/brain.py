from __future__ import annotations

import json
import re
import secrets
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import conductor.adapters as adapters
import conductor.keys as keys
import conductor.llm as llm
import conductor.usage as usage_store
from conductor.config import (
    GIT_TIMEOUT_SECONDS,
    OUTPUT_TAIL_CHARS,
    get_brain_timeout,
    get_data_dir,
)
from conductor.events import record_event
from conductor.gitops import ensure_inside
from conductor.proc import run_command, safe_env
from conductor.redact import redact
from conductor.settings import load_settings
from conductor.stop import get_stop_state

TIER_FOR_PURPOSE: dict[str, str] = {
    "ask": "cheap",
    "research": "standard",
    "planner_chat": "standard",
    "plan_generate": "strong",
    "plan_extend": "strong",
    "question_answer": "standard",
    "review": "standard",
}


@dataclass
class BrainResult:
    text: str
    backend: str
    model: str
    tier: str
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    elapsed: float = 0.0

    @property
    def provider(self) -> str:
        return self.backend


class BrainFailure(RuntimeError):
    """Raised when all attempted brain backends fail."""

    def __init__(
        self,
        message: str,
        attempts: list[dict[str, Any]] | None = None,
    ) -> None:
        self.attempts: list[dict[str, Any]] = list(attempts or [])
        super().__init__(message)


class BrainUnavailable(BrainFailure):
    """Raised when no usable AI brain backend is configured."""


_brain_override: ContextVar[str | None] = ContextVar(
    "conductor_brain_override",
    default=None,
)


@contextmanager
def override(mode: str | None) -> Iterator[None]:
    """Temporarily override active brain mode for the current async/thread context."""
    token = _brain_override.set(mode)
    try:
        yield
    finally:
        _brain_override.reset(token)


def _has_usable_api_key() -> bool:
    return any(keys.usable(entry) for entry in keys.load_entries())


def resolve_backends(settings: dict[str, Any] | None = None) -> list[str]:
    """Return ordered list of usable brain backend ids for the current settings."""
    cfg = settings if settings is not None else load_settings()
    override_mode = _brain_override.get()
    mode = str(override_mode if override_mode is not None else cfg.get("brain", "auto"))

    if mode == "mock":
        return ["mock"]

    if mode == "api":
        return ["api"] if _has_usable_api_key() else []

    if mode.startswith("cli:"):
        agent_name = mode.split(":", 1)[1]
        spec = adapters.get_spec(agent_name)
        if spec is not None and adapters.find_executable(spec.executable) is not None:
            return [mode]
        return []

    # auto mode: non-cooling tested-ok CLIs -> API key pool -> cooling-down tested-ok CLIs -> untested CLIs
    specs = adapters.all_specs()
    tests = cfg.get("agent_tests") or {}
    tested_ready: list[str] = []
    tested_cooling: list[str] = []
    untested: list[str] = []

    for name, spec in specs.items():
        if adapters.find_executable(spec.executable) is None:
            continue
        t_info = tests.get(name)
        if isinstance(t_info, dict) and t_info.get("ok") is True:
            if usage_store.is_cooling_down(name):
                tested_cooling.append(f"cli:{name}")
            else:
                tested_ready.append(f"cli:{name}")
        elif not (isinstance(t_info, dict) and t_info.get("ok") is False):
            untested.append(f"cli:{name}")

    ordered: list[str] = [*tested_ready]
    if _has_usable_api_key():
        ordered.append("api")
    ordered.extend(tested_cooling)
    ordered.extend(untested)
    return ordered


def available(settings: dict[str, Any] | None = None) -> bool:
    """Return True if at least one brain backend is currently usable."""
    return bool(resolve_backends(settings))


def describe(settings: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return a summary of brain configuration and resolved backend order."""
    cfg = settings if settings is not None else load_settings()
    backends = resolve_backends(cfg)
    return {
        "setting": cfg.get("brain", "auto"),
        "active": backends[0] if backends else None,
        "backends": backends,
        "available": bool(backends),
        "efficient_mode": bool(cfg.get("efficient_mode", True)),
        "tiers": dict(TIER_FOR_PURPOSE),
    }


async def _ensure_scratch_git() -> Path:
    """Ensure an isolated empty git repo exists in <data>/brain-scratch for CLI brain calls."""
    scratch = get_data_dir() / "brain-scratch"
    scratch.mkdir(parents=True, exist_ok=True)
    if (scratch / ".git").exists():
        return scratch

    async def _git(args: list[str]) -> None:
        res = await run_command(
            ["git", *args],
            cwd=scratch,
            timeout=GIT_TIMEOUT_SECONDS,
            env=safe_env(),
        )
        if res.timed_out or res.returncode != 0:
            raise BrainFailure(
                f"Failed to initialize brain scratch git repo: {res.output[:200]}"
            )

    await _git(["init"])
    await _git(["symbolic-ref", "HEAD", "refs/heads/main"])
    await _git(["config", "user.name", "Conductor"])
    await _git(["config", "user.email", "conductor@localhost"])
    await _git(["config", "commit.gpgsign", "false"])
    (scratch / ".gitignore").write_bytes(b".hub/\n")
    await _git(["add", "-A"])
    await _git(["commit", "-m", "brain scratch init"])
    return scratch


def _format_cli_prompt(messages: list[dict[str, str]]) -> str:
    parts: list[str] = [
        "# Conductor Brain Request",
        "",
        "Respond directly with ONLY the exact output requested below.",
        "Do NOT modify files in this repository or run destructive commands.",
        "",
    ]
    for msg in messages:
        role = str(msg.get("role", "user")).upper()
        content = str(msg.get("content", "")).strip()
        parts.append(f"## {role}")
        parts.append(content)
        parts.append("")
    return "\n".join(parts)


async def _call_cli_brain(
    agent_name: str,
    messages: list[dict[str, str]],
    *,
    tier: str,
    cwd: Path | None,
    timeout: float | None,
) -> BrainResult:
    spec = adapters.get_spec(agent_name)
    if spec is None:
        raise BrainFailure(f"Unknown CLI brain agent: {agent_name!r}")

    exe_path = adapters.find_executable(spec.executable)
    if exe_path is None:
        raise BrainFailure(f"CLI brain executable not found: {spec.executable}")

    workdir = cwd if (cwd is not None and cwd.is_dir()) else await _ensure_scratch_git()
    rel_prompt = Path(".hub") / "runtime" / f"brain-{secrets.token_hex(6)}.md"
    prompt_file = ensure_inside(workdir / rel_prompt, workdir)
    prompt_file.parent.mkdir(parents=True, exist_ok=True)
    prompt_file.write_bytes(_format_cli_prompt(messages).encode("utf-8"))

    model, effort = adapters.resolve_model(agent_name, tier)
    extra_args = adapters.build_model_args(spec, model, effort)
    base_args = adapters.effective_base_args(spec)
    rel_posix = rel_prompt.as_posix()
    fixed_prompt = (
        f"Read the file {rel_posix} and follow its instructions exactly. "
        "Print ONLY the requested output and do not modify files."
    )
    argv = adapters.build_cli_argv(exe_path, spec, base_args, extra_args, fixed_prompt)
    eff_timeout = timeout if timeout is not None else get_brain_timeout()

    started = time.monotonic()
    try:
        res = await run_command(
            argv,
            cwd=workdir,
            timeout=eff_timeout,
            env=safe_env(allow=spec.env_allow),
            should_stop=lambda: get_stop_state()["stop_requested"],
        )
        if (
            res.returncode != 0
            and not res.stopped
            and not res.timed_out
            and adapters.is_model_unavailable_output(res.output)
        ):
            failed_model = model
            alt_model = (
                await adapters.find_included_live_model(
                    agent_name, res.output, failed_model
                )
                if spec.model_flag
                else None
            )
            fallback_args: list[str] | None = None
            if alt_model:
                model = alt_model
                fallback_args = adapters.build_model_args(spec, alt_model, None)
            elif extra_args:
                model = None
                fallback_args = []

            if fallback_args is not None:
                retry_argv = adapters.build_cli_argv(
                    exe_path, spec, base_args, fallback_args, fixed_prompt
                )
                res = await run_command(
                    retry_argv,
                    cwd=workdir,
                    timeout=eff_timeout,
                    env=safe_env(allow=spec.env_allow),
                    should_stop=lambda: get_stop_state()["stop_requested"],
                )
    finally:
        prompt_file.unlink(missing_ok=True)

    elapsed = round(time.monotonic() - started, 2)
    if res.stopped:
        raise BrainFailure("stop requested")
    if res.timed_out:
        usage_store.record_brain(agent_name, False)
        raise BrainFailure(f"{agent_name} timed out after {int(eff_timeout)}s")

    rate_line = adapters._find_rate_limit_line(res.output)
    if rate_line is not None and (res.returncode != 0 or not res.stdout.strip()):
        usage_store.record_rate_limit(agent_name, str(redact(rate_line)))
        usage_store.record_brain(agent_name, False)
        raise BrainFailure(str(redact(rate_line))[:200])

    if res.returncode != 0:
        usage_store.record_brain(agent_name, False)
        tail = str(redact(res.output[-OUTPUT_TAIL_CHARS:])).strip()
        raise BrainFailure(f"{agent_name} exited {res.returncode}: {tail[:200]}")

    text = res.stdout.strip() or res.output.strip()
    if not text:
        usage_store.record_brain(agent_name, False)
        raise BrainFailure(f"{agent_name} produced empty output")

    usage_store.record_brain(agent_name, True)
    return BrainResult(
        text=text,
        backend=f"cli:{agent_name}",
        model=model or agent_name,
        tier=tier,
        elapsed=elapsed,
    )


async def test_cli_pong(
    agent_name: str,
    *,
    use_profile: bool = False,
    cwd: Path | None = None,
    timeout: float = 60.0,
) -> dict[str, Any]:
    """Run a single PING/PONG smoke prompt directly against one CLI agent."""
    spec = adapters.get_spec(agent_name)
    if spec is None:
        raise ValueError(f"Unknown agent: {agent_name!r}")

    exe_path = adapters.find_executable(spec.executable)
    if exe_path is None:
        return {
            "ok": False,
            "returncode": -1,
            "stdout": "",
            "stderr": f"{agent_name} CLI not found on PATH",
            "timed_out": False,
            "seconds": 0.0,
            "argv": [],
            "answer_chars": 0,
        }

    workdir = cwd if (cwd is not None and cwd.is_dir()) else await _ensure_scratch_git()
    rel_prompt = Path(".hub") / "runtime" / f"brain-ping-{secrets.token_hex(4)}.md"
    prompt_file = ensure_inside(workdir / rel_prompt, workdir)
    prompt_file.parent.mkdir(parents=True, exist_ok=True)
    messages = [
        {
            "role": "system",
            "content": "Reply with exactly the single word PONG and nothing else.",
        },
        {"role": "user", "content": "ping"},
    ]
    prompt_file.write_bytes(_format_cli_prompt(messages).encode("utf-8"))

    extra_args: list[str] = []
    if use_profile:
        model, effort = adapters.resolve_model(agent_name, "standard", ignore_efficient=True)
        if model is None and effort is None:
            model, effort = adapters.resolve_model(agent_name, "cheap", ignore_efficient=True)
        extra_args = adapters.build_model_args(spec, model, effort)

    base_args = adapters.effective_base_args(spec)
    rel_posix = rel_prompt.as_posix()
    fixed_prompt = (
        f"Read the file {rel_posix} and follow its instructions exactly. "
        "Print ONLY the requested output and do not modify files."
    )
    argv = adapters.build_cli_argv(exe_path, spec, base_args, extra_args, fixed_prompt)

    started = time.monotonic()
    try:
        res = await run_command(
            argv,
            cwd=workdir,
            timeout=timeout,
            env=safe_env(allow=spec.env_allow),
            should_stop=lambda: get_stop_state()["stop_requested"],
        )
    finally:
        prompt_file.unlink(missing_ok=True)

    elapsed = round(time.monotonic() - started, 2)
    raw_answer = res.stdout.strip() or res.output.strip()
    normalized = re.sub(r"[^A-Z]", "", raw_answer.upper())
    ok = (res.returncode == 0) and (not res.timed_out) and (not res.stopped) and ("PONG" in normalized)
    return {
        "ok": ok,
        "returncode": res.returncode,
        "stdout": res.stdout,
        "stderr": res.stderr,
        "timed_out": res.timed_out,
        "seconds": elapsed,
        "argv": argv,
        "answer_chars": len(raw_answer),
    }


def mock_answer(messages: list[dict[str, str]], *, purpose: str = "ask") -> str:
    """Deterministic offline response for judge evaluation without CLIs or API keys."""
    last_user = ""
    for msg in reversed(messages):
        if msg.get("role") == "user":
            last_user = str(msg.get("content", "")).strip()
            break

    if purpose == "planner_chat":
        snippet = last_user.splitlines()[-1][:200] if last_user else "Demo project"
        return json.dumps(
            {
                "reply": (
                    "Understood (mock brain). All project details are captured "
                    "and ready—click Generate plan to continue."
                ),
                "brief": f"Python backend with pytest tests and static HTML/CSS/JS frontend. Details: {snippet}"[:1500],
                "checklist": {
                    "purpose": True,
                    "users": True,
                    "core_features": True,
                    "tech_stack": True,
                    "data": True,
                    "demo_scope": True,
                    "constraints": True,
                },
            }
        )

    if purpose == "plan_generate":
        return json.dumps(
            {
                "tasks": [
                    {
                        "id": "T1",
                        "title": "Backend API and tests",
                        "role": "backend",
                        "tier": "standard",
                        "depends_on": [],
                        "zone": ["api/"],
                        "definition_of_done": [
                            "Backend endpoints implemented",
                            "pytest tests in api/ pass",
                        ],
                    },
                    {
                        "id": "T2",
                        "title": "Static web frontend",
                        "role": "frontend",
                        "tier": "standard",
                        "depends_on": ["T1"],
                        "zone": ["web/"],
                        "definition_of_done": [
                            "HTML/CSS/JS UI connects to backend",
                        ],
                    },
                    {
                        "id": "T3",
                        "title": "Documentation",
                        "role": "docs",
                        "tier": "cheap",
                        "depends_on": ["T1", "T2"],
                        "zone": ["docs/"],
                        "definition_of_done": [
                            "README documents setup and test execution",
                        ],
                    },
                ]
            }
        )

    if purpose == "plan_extend":
        existing_ids = [int(m) for m in re.findall(r"\bT(\d+)\b", last_user)]
        next_num = (max(existing_ids) + 1) if existing_ids else 4
        return json.dumps(
            {
                "brief": "Extended plan with requested mock feature.",
                "tasks": [
                    {
                        "id": f"T{next_num}",
                        "title": "Requested extension feature",
                        "role": "backend",
                        "tier": "standard",
                        "depends_on": [],
                        "zone": [f"feature_{next_num}/"],
                        "definition_of_done": [
                            "Extension feature implemented and tested",
                        ],
                    }
                ],
            }
        )

    if purpose == "review":
        return json.dumps({"verdict": "approve", "issues": []})

    if purpose == "question_answer":
        return (
            "Follow standard Python 3.11+ patterns matching the task zone "
            "and definition of done. (mock brain assumption)"
        )

    if purpose == "research":
        preview = last_user[:160].replace("\n", " ")
        return f"Mock research summary based on local run context ({preview})."

    preview = last_user[:200].replace("\n", " ")
    return f"Mock brain answer: {preview}" if preview else "Mock brain ready."


def _record_brain_call(run_id: str | None, result: BrainResult, purpose: str) -> None:
    if not run_id:
        return
    record_event(
        run_id,
        "brain_call",
        "system",
        {
            "purpose": purpose,
            "backend": result.backend,
            "model": result.model,
            "tier": result.tier,
            "elapsed": result.elapsed,
        },
    )


async def ask(
    messages: list[dict[str, str]],
    *,
    purpose: str = "ask",
    run_id: str | None = None,
    max_tokens: int = 2000,
    cwd: Path | None = None,
    timeout: float | None = None,
) -> BrainResult:
    """Execute an AI brain request via CLI, API key pool, or mock backend with failover."""
    tier = TIER_FOR_PURPOSE.get(purpose, "standard")
    backends = resolve_backends()
    if not backends:
        raise BrainUnavailable(
            "No usable API key or AI brain configured. Enable an agent CLI, add an API key, or select Mock brain in Setup."
        )

    attempts: list[dict[str, Any]] = []
    for backend in backends:
        if backend == "mock":
            started = time.monotonic()
            text = mock_answer(messages, purpose=purpose)
            res = BrainResult(
                text=text,
                backend="mock",
                model="mock",
                tier=tier,
                elapsed=round(time.monotonic() - started, 3),
            )
            _record_brain_call(run_id, res, purpose)
            return res

        if backend == "api":
            started = time.monotonic()
            try:
                llm_res = await llm.complete(
                    messages,
                    purpose=purpose,
                    run_id=run_id,
                    max_tokens=max_tokens,
                )
                res = BrainResult(
                    text=llm_res.text,
                    backend=f"api:{llm_res.provider}",
                    model=llm_res.model,
                    tier=tier,
                    prompt_tokens=llm_res.prompt_tokens,
                    completion_tokens=llm_res.completion_tokens,
                    elapsed=round(time.monotonic() - started, 2),
                )
                _record_brain_call(run_id, res, purpose)
                return res
            except (llm.AllKeysFailed, llm.LLMError) as exc:
                attempts.append({"backend": "api", "error": str(exc)[:200]})
                continue

        if backend.startswith("cli:"):
            agent_name = backend.split(":", 1)[1]
            try:
                res = await _call_cli_brain(
                    agent_name,
                    messages,
                    tier=tier,
                    cwd=cwd,
                    timeout=timeout,
                )
                _record_brain_call(run_id, res, purpose)
                return res
            except BrainFailure as exc:
                attempts.append({"backend": backend, "error": str(exc)[:200]})
                continue

    if all(a.get("backend") == "api" for a in attempts) and attempts:
        # Distinguish empty key error vs failed attempts cleanly for API consumers
        raise BrainFailure("All AI brain backends failed", attempts)
    raise BrainFailure("All AI brain backends failed", attempts)
