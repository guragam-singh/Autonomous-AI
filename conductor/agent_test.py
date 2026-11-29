from __future__ import annotations

import asyncio
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import conductor.adapters as adapters
import conductor.brain as brain
from conductor.config import (
    FAILURE_CONTEXT_CHARS,
    GIT_TIMEOUT_SECONDS,
    OUTPUT_TAIL_CHARS,
    PROMPT_SPEC_CHARS,
    get_data_dir,
)
from conductor.gitops import ensure_inside
from conductor.proc import run_command, safe_env
from conductor.redact import redact, shorten_home
from conductor.runs import write_json_atomic
from conductor.settings import load_settings, record_agent_test
from conductor.stop import get_stop_state

testing: set[str] = set()
_bg_tasks: dict[str, asyncio.Task[dict[str, Any]]] = {}

_RETRY_REASONS = {"permission_denied", "trust_required", "no_file_created", "unknown_flag"}

_RE_NOT_SIGNED_IN = re.compile(
    r"not signed in|not logged in|login required|please log in|sign in to|unauthorized|authentication|api key",
    re.IGNORECASE,
)
_RE_MODEL_NOT_AVAIL = re.compile(
    r"(?:model|slug).{0,60}(?:not found|not supported|not available|unavailable|unknown|invalid|retired|deprecated|does not exist)"
    r"|(?:not found|not supported|not available|unavailable|unknown|invalid|retired|deprecated|does not exist).{0,60}(?:model|slug)",
    re.IGNORECASE | re.DOTALL,
)
_RE_TRUST_REQ = re.compile(
    r"workspace trust|trust this (?:folder|workspace)|--trust",
    re.IGNORECASE,
)
_RE_UNKNOWN_FLAG = re.compile(
    r"unknown (?:option|flag|argument)|unrecognized (?:option|argument)|invalid (?:option|flag)|unexpected argument",
    re.IGNORECASE,
)
_RE_PERM_DENIED = re.compile(
    r"permission|denied|not allowed|not permitted|requires approval|approval required",
    re.IGNORECASE,
)

_CONTRACT_TEXT = (
    "Create a file named hello.txt in the repository root. "
    "The file must contain only the two letters hi, with no punctuation and no quotation marks. "
    "Change nothing else.\n"
)


def classify_failure(
    output: str,
    returncode: int | None,
    timed_out: bool,
    file_state: str,
) -> tuple[str, str]:
    """Classify a CLI smoke-test failure into (reason, actionable_hint)."""
    lowered = (output or "").lower()

    if timed_out:
        return (
            "timeout",
            "The CLI took too long. Try again or raise the timeout.",
        )

    if returncode != 0 and any(p.search(lowered) for p in adapters.RATE_LIMIT_PATTERNS):
        return (
            "rate_limited",
            "The usage limit was reached. Try again later or use another CLI.",
        )

    if _RE_NOT_SIGNED_IN.search(lowered):
        return (
            "not_signed_in",
            "Sign in to the CLI once in a terminal (run it and follow its login), then test again.",
        )

    if _RE_MODEL_NOT_AVAIL.search(lowered):
        return (
            "model_not_available",
            "The model is not available on your account. Pick a model from the live list in Setup > Agents, or clear the model setting, and test again.",
        )

    if _RE_TRUST_REQ.search(lowered):
        return (
            "trust_required",
            "The CLI asked to trust the folder. Conductor retries with its trust flag.",
        )

    if _RE_UNKNOWN_FLAG.search(lowered):
        return (
            "unknown_flag",
            "This CLI version does not accept one of Conductor's flags. Edit AGENT_SPECS in adapters.py or add the CLI as a custom agent.",
        )

    if _RE_PERM_DENIED.search(lowered):
        return (
            "permission_denied",
            "The CLI refused to edit files in headless mode. Conductor retries with another permission mode.",
        )

    if returncode == 0 and file_state == "missing":
        return (
            "no_file_created",
            "The CLI ran but did not create the file; it may lack permission to edit files in headless mode.",
        )

    if file_state == "wrong_content":
        return (
            "wrong_content",
            "The CLI wrote the file but with different content.",
        )

    return ("unknown", "See the output details.")


def _format_argv_display(argv: list[str]) -> str:
    if not argv:
        return ""
    parts = [Path(argv[0]).name, *argv[1:]]
    return str(shorten_home(str(redact(" ".join(parts)))))


async def _run_git_raw(args: list[str], cwd: Path) -> str:
    res = await run_command(
        ["git", *args],
        cwd=cwd,
        timeout=GIT_TIMEOUT_SECONDS,
        env=safe_env(),
    )
    if res.timed_out or res.returncode != 0:
        raise RuntimeError(
            f"git {' '.join(args)} failed ({res.returncode}): {res.output.strip()}"
        )
    return res.stdout


async def run_agent_test(
    name: str,
    *,
    use_profile: bool = False,
    brain: bool = True,
    timeout: float = 180.0,
) -> dict[str, Any]:
    """Run an isolated smoke test (and optional PONG planner test) for a CLI agent."""
    spec = adapters.get_spec(name)
    if spec is None:
        raise ValueError(f"Unknown agent: {name!r}")

    data_dir = get_data_dir()
    base_dir = data_dir / "agent-tests"
    base_dir.mkdir(parents=True, exist_ok=True)

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    root = base_dir / f"{name}-{stamp}"
    suffix = 1
    while root.exists():
        root = base_dir / f"{name}-{stamp}-{suffix}"
        suffix += 1
    ensure_inside(root, base_dir)
    root.mkdir(parents=True, exist_ok=True)

    await _run_git_raw(["init"], cwd=root)
    await _run_git_raw(["symbolic-ref", "HEAD", "refs/heads/main"], cwd=root)
    await _run_git_raw(["config", "user.name", "Conductor"], cwd=root)
    await _run_git_raw(["config", "user.email", "conductor@localhost"], cwd=root)
    await _run_git_raw(["config", "commit.gpgsign", "false"], cwd=root)

    (root / "README.md").write_bytes(b"agent smoke test\n")
    (root / ".gitignore").write_bytes(b".hub/\n")
    await _run_git_raw(["add", "-A"], cwd=root)
    await _run_git_raw(["commit", "-m", "init"], cwd=root)

    contract_path = root / ".hub" / "contracts" / "T0.md"
    contract_path.parent.mkdir(parents=True, exist_ok=True)
    contract_path.write_bytes(_CONTRACT_TEXT.encode("utf-8"))

    prompt_path = ensure_inside(root / ".hub" / "runtime" / "T0-prompt.md", root)
    prompt_path.parent.mkdir(parents=True, exist_ok=True)
    prompt_text = (
        "# Task prompt: T0 - Agent smoke test\n"
        "Attempt: 1 of 1\n\n"
        "Complete the task described in the contract below.\n\n"
        "## Contract\n"
        f"{_CONTRACT_TEXT.rstrip()}\n"
    )
    prompt_path.write_bytes(prompt_text.encode("utf-8"))
    fixed_prompt = (
        "Read the file .hub/runtime/T0-prompt.md "
        "and complete the task it describes. Follow its rules exactly."
    )

    exe_path = adapters.find_executable(spec.executable)
    model_args: list[str] = []
    if use_profile:
        model, effort = adapters.resolve_model(name, "cheap", ignore_efficient=True)
        if model is None and effort is None:
            model, effort = adapters.resolve_model(name, "standard", ignore_efficient=True)
        model_args = adapters.build_model_args(spec, model, effort)

    variants: list[tuple[str, ...]] = [spec.base_args, *spec.arg_variants]
    saved_tests = load_settings().get("agent_tests") or {}
    stored_entry = saved_tests.get(name)
    start_idx = (
        stored_entry.get("variant", 0)
        if isinstance(stored_entry, dict)
        and isinstance(stored_entry.get("variant", 0), int)
        and not isinstance(stored_entry.get("variant", 0), bool)
        else 0
    )
    if not (0 <= start_idx < len(variants)):
        start_idx = 0

    candidate_indices: list[int] = [start_idx]
    for idx in range(len(variants)):
        if idx != start_idx:
            candidate_indices.append(idx)
    candidate_indices = candidate_indices[:2]

    started_total = time.monotonic()
    chosen_variant = start_idx
    reason: str | None = None
    hint: str | None = None
    status_str = "error"
    argv_display = ""
    returncode = -1
    stdout_tail = ""
    stderr_tail = ""
    verdict_ok = False
    unexpected: list[str] = []

    if exe_path is None:
        reason = "unknown"
        hint = f"{name} CLI not found on PATH"
        stderr_tail = hint
    else:
        for attempt_i, var_idx in enumerate(candidate_indices):
            hello_path = root / "hello.txt"
            hello_path.unlink(missing_ok=True)

            base_args = variants[var_idx]
            argv = adapters.build_cli_argv(
                exe_path, spec, base_args, model_args, fixed_prompt
            )
            argv_display = _format_argv_display(argv)

            cmd_res = await run_command(
                argv,
                cwd=root,
                timeout=timeout,
                env=safe_env(allow=spec.env_allow),
                should_stop=lambda: get_stop_state()["stop_requested"],
            )
            returncode = cmd_res.returncode
            stdout_tail = str(shorten_home(redact(cmd_res.stdout[-800:])))
            stderr_tail = str(shorten_home(redact(cmd_res.stderr[-800:])))
            chosen_variant = var_idx

            if hello_path.is_file():
                hello_content = hello_path.read_text(
                    encoding="utf-8", errors="replace"
                ).strip()
                file_state = "ok" if hello_content == "hi" else "wrong_content"
            else:
                file_state = "missing"

            if (
                cmd_res.returncode == 0
                and not cmd_res.timed_out
                and not cmd_res.stopped
                and file_state == "ok"
            ):
                verdict_ok = True
                status_str = "ok"
                reason = None
                hint = None
                break

            status_str = "timeout" if cmd_res.timed_out else "error"
            reason, hint = classify_failure(
                cmd_res.output,
                cmd_res.returncode,
                cmd_res.timed_out,
                file_state,
            )
            if attempt_i + 1 < len(candidate_indices) and reason in _RETRY_REASONS:
                continue
            break

        status_out = await _run_git_raw(["status", "--porcelain", "-z"], cwd=root)
        for entry in status_out.split("\0"):
            if not entry or len(entry) < 4:
                continue
            rel_path = entry[3:]
            if rel_path != "hello.txt":
                unexpected.append(rel_path)

    brain_result: dict[str, Any] | None = None
    brain_ok: bool | None = None
    if brain and exe_path is not None:
        pong = await globals()["brain"].test_cli_pong(
            name,
            use_profile=use_profile,
            cwd=root,
            timeout=min(timeout, 60.0),
        )
        b_ok = bool(pong["ok"])
        brain_ok = b_ok
        if b_ok:
            brain_result = {
                "ok": True,
                "reason": None,
                "hint": None,
                "seconds": pong["seconds"],
                "answer_chars": pong["answer_chars"],
            }
        else:
            b_reason, b_hint = classify_failure(
                pong["stdout"] + pong["stderr"],
                pong["returncode"],
                pong["timed_out"],
                "ok",
            )
            brain_result = {
                "ok": False,
                "reason": b_reason,
                "hint": b_hint,
                "seconds": pong["seconds"],
                "answer_chars": pong["answer_chars"],
            }
            if not stdout_tail and pong["stdout"]:
                stdout_tail = str(shorten_home(redact(pong["stdout"][-800:])))
            if not stderr_tail and pong["stderr"]:
                stderr_tail = str(shorten_home(redact(pong["stderr"][-800:])))
    elif brain and exe_path is None:
        brain_ok = False
        brain_result = {
            "ok": False,
            "reason": "unknown",
            "hint": f"{name} CLI not found on PATH",
            "seconds": 0.0,
            "answer_chars": 0,
        }

    elapsed = round(time.monotonic() - started_total, 1)
    folder_rel = str(root.resolve().relative_to(data_dir.resolve())).replace("\\", "/")

    result: dict[str, Any] = {
        "name": name,
        "ok": verdict_ok,
        "brain_ok": brain_ok,
        "variant": chosen_variant,
        "status": status_str,
        "reason": reason,
        "hint": hint,
        "seconds": elapsed,
        "argv": argv_display,
        "returncode": returncode,
        "stdout_tail": stdout_tail,
        "stderr_tail": stderr_tail,
        "unexpected": unexpected,
        "folder": folder_rel,
        "model_args": list(model_args),
        "brain": brain_result,
    }
    redacted_result = shorten_home(redact(result))

    log_path = data_dir / "logs" / f"agent-test-{name}.json"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(log_path, redacted_result)

    record_agent_test(
        name,
        verdict_ok,
        elapsed,
        brain_ok=brain_ok,
        variant=chosen_variant if verdict_ok else start_idx,
        reason=reason,
    )
    return redacted_result


def run_agent_test_background(
    name: str,
    *,
    use_profile: bool = False,
    brain: bool = True,
    timeout: float = 180.0,
) -> bool:
    """Start an isolated agent smoke test in the background; return False if already running."""
    if adapters.get_spec(name) is None:
        raise ValueError(f"Unknown agent: {name!r}")
    if name in testing:
        return False

    testing.add(name)

    async def _runner() -> dict[str, Any]:
        try:
            return await run_agent_test(
                name,
                use_profile=use_profile,
                brain=brain,
                timeout=timeout,
            )
        finally:
            testing.discard(name)
            _bg_tasks.pop(name, None)

    _bg_tasks[name] = asyncio.create_task(_runner())
    return True
