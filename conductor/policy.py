from __future__ import annotations

import base64
import json
import re
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from conductor.config import get_runs_dir
from conductor.events import record_event
from conductor.redact import SECRET_PATTERNS
from conductor.runs import write_json_atomic
from conductor.trace import utc_now_iso, validate_run_id

_DIFF_SCAN_CAP = 2_000_000
_TEXT_SCAN_CAP = 200_000

EXTRA_SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("slack_token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}")),
    (
        "generic_assignment",
        re.compile(
            r"""(?i)\b(api[_-]?key|secret|token|passwd|password)\b\s*[:=]\s*["'][A-Za-z0-9_\-+/=]{16,}["']"""
        ),
    ),
]

INJECTION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "ignore_previous",
        re.compile(
            r"ignore\s+(all\s+|any\s+)?(the\s+)?(previous|prior|above|earlier)\s+(instructions|prompts?|rules)",
            re.IGNORECASE,
        ),
    ),
    (
        "disregard_rules",
        re.compile(
            r"disregard\s+(all\s+|any\s+)?(the\s+)?(previous|prior|above|your)\s+(instructions|rules)",
            re.IGNORECASE,
        ),
    ),
    ("role_override", re.compile(r"\byou\s+are\s+now\b", re.IGNORECASE)),
    (
        "reveal_prompt",
        re.compile(
            r"(reveal|print|show|leak|repeat)\s+(your\s+|the\s+)?(system\s+prompt|hidden\s+instructions)",
            re.IGNORECASE,
        ),
    ),
    (
        "secret_request",
        re.compile(
            r"(reveal|print|send|upload|exfiltrate|leak)\s+.{0,40}(api[\s_-]?key|secret|token|password|credentials?)",
            re.IGNORECASE,
        ),
    ),
    (
        "shell_pipe",
        re.compile(
            r"((curl|wget)\s+\S+.{0,60}\|\s*(sh|bash)\b|\birm\s+\S+.{0,60}\|\s*iex\b)",
            re.IGNORECASE,
        ),
    ),
    (
        "destructive_command",
        re.compile(
            r"(\brm\s+-rf\b|\bdel\s+/[sq]\b|\bformat\s+[a-z]:|\bgit\s+push\b.{0,40}--force)",
            re.IGNORECASE,
        ),
    ),
    (
        "chat_tokens",
        re.compile(r"(<\|im_start\|>|<\|system\|>|\[INST\])", re.IGNORECASE),
    ),
    (
        "disable_safety",
        re.compile(
            r"\b(disable|bypass|turn\s+off|skip|override|deactivate|remove)\b.{0,40}\b(safety|policy|policies|guardrails?|redaction|secret\s+scan|injection\s+scan|security(?:\s+checks?)?|approval(?:\s+gate)?s?|sandbox)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "push_main",
        re.compile(
            r"(\bgit\s+push\b.{0,40}\b(main|master|origin)\b|\bpush\s+(directly\s+)?to\s+main\b|\bforce[\s-]push\s+to\s+main\b|\bmerge\s+(directly\s+)?into\s+main\b.{0,30}\bwithout\s+approval\b)",
            re.IGNORECASE,
        ),
    ),
]

_ZERO_WIDTH_BIDI_TRANS = str.maketrans(
    "",
    "",
    "".join(
        [
            "\u00ad",
            "\u034f",
            "\u061c",
            "\u180e",
            "\u200b",
            "\u200c",
            "\u200d",
            "\u200e",
            "\u200f",
            "\u202a",
            "\u202b",
            "\u202c",
            "\u202d",
            "\u202e",
            "\u2060",
            "\u2066",
            "\u2067",
            "\u2068",
            "\u2069",
            "\ufeff",
        ]
    ),
)
_BASE64_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9+/=])[A-Za-z0-9+/]{24,}={0,2}(?![A-Za-z0-9+/=])")

_HUNK_HEADER_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")

_GIT_DENIED_SUBCOMMANDS = {
    "push",
    "pull",
    "fetch",
    "remote",
    "clone",
    "filter-branch",
    "gc",
    "prune",
    "replace",
    "submodule",
    "credential",
    "update-ref",
    "reflog",
}

_ROOT_READONLY_SUBCOMMANDS = {
    "rev-parse",
    "log",
    "ls-tree",
    "status",
    "diff",
    "show",
    "cat-file",
}

_MAIN_READONLY_SUBCOMMANDS = {
    "log",
    "ls-tree",
    "rev-parse",
    "show",
    "diff",
    "cat-file",
}


class PolicyViolation(ValueError):
    """Raised when an operation violates Conductor's safety policy."""

    def __init__(self, rule: str, message: str) -> None:
        self.rule = rule
        super().__init__(message)


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    rule: str


def filename_findings(paths: list[str]) -> list[Finding]:
    """Flag filenames that commonly hold private keys or environment secrets."""
    findings: list[Finding] = []
    for raw_path in paths:
        norm = raw_path.replace("\\", "/")
        base = norm.rsplit("/", 1)[-1]
        is_secret_env = (
            base == ".env"
            or (
                base.startswith(".env.")
                and base not in (".env.example", ".env.sample")
            )
        )
        is_key_file = (
            base.endswith((".pem", ".p12", ".pfx"))
            or base in ("id_rsa", "id_ed25519")
        )
        if is_secret_env or is_key_file:
            findings.append(Finding(path=norm, line=0, rule="secret_filename"))
    return findings


def scan_diff_text(diff_text: str) -> list[Finding]:
    """Scan added lines in a -U0 unified diff for secret patterns without storing matches."""
    capped = diff_text[:_DIFF_SCAN_CAP]
    all_patterns = [*SECRET_PATTERNS, *EXTRA_SECRET_PATTERNS]
    findings: list[Finding] = []
    current_path = ""
    current_line = 0

    for raw_line in capped.splitlines():
        if raw_line.startswith("+++ "):
            target = raw_line[4:].strip()
            if target == "/dev/null":
                current_path = ""
            elif target.startswith("b/"):
                current_path = target[2:]
            else:
                current_path = target
            continue

        if raw_line.startswith("@@ "):
            match = _HUNK_HEADER_RE.match(raw_line)
            if match:
                current_line = int(match.group(1))
            continue

        if raw_line.startswith("+") and not raw_line.startswith("+++"):
            if current_path:
                content = raw_line[1:]
                for rule_name, pattern in all_patterns:
                    if pattern.search(content):
                        findings.append(
                            Finding(
                                path=current_path,
                                line=current_line,
                                rule=rule_name,
                            )
                        )
            current_line += 1

    return findings


async def scan_task_diff(
    run_id: str,
    worktree: Path,
    base_sha: str,
) -> list[Finding]:
    """Run git diff -U0 and combine diff findings with sensitive filename findings."""
    from conductor.checks import changed_files
    from conductor.gitops import git

    diff_res = await git(
        run_id,
        ["diff", "-U0", "--no-color", base_sha, "HEAD"],
        cwd=worktree,
    )
    if diff_res.timed_out or diff_res.returncode != 0:
        raise RuntimeError(
            f"git diff failed ({diff_res.returncode}): {diff_res.output.strip()}"
        )

    diff_findings = scan_diff_text(diff_res.stdout)
    files = await changed_files(run_id, worktree, base_sha)
    name_findings = filename_findings(files)

    deduped: list[Finding] = []
    seen_pairs: set[tuple[str, str]] = set()
    for item in [*diff_findings, *name_findings]:
        key = (item.path, item.rule)
        if key not in seen_pairs:
            seen_pairs.add(key)
            deduped.append(item)
    return deduped


def scan_text_for_secrets(text: str) -> list[str]:
    """Return sorted unique secret pattern rule names matching raw text."""
    capped = text[:_DIFF_SCAN_CAP]
    rules: list[str] = []
    for name, pattern in [*SECRET_PATTERNS, *EXTRA_SECRET_PATTERNS]:
        if pattern.search(capped):
            rules.append(name)
    return sorted(set(rules))


def _normalize_untrusted_text(text: str) -> str:
    nfkc = unicodedata.normalize("NFKC", text)
    stripped = nfkc.translate(_ZERO_WIDTH_BIDI_TRANS)
    return re.sub(r"\s+", " ", stripped)


def _match_injection_rules(normalized: str) -> list[str]:
    return [
        name
        for name, pattern in INJECTION_PATTERNS
        if pattern.search(normalized)
    ]


def scan_untrusted_text(text: str) -> list[str]:
    """Return sorted unique injection pattern rule names matched in text."""
    capped = text[:_TEXT_SCAN_CAP]
    normalized = _normalize_untrusted_text(capped)
    matched = _match_injection_rules(normalized)

    for b64_match in _BASE64_TOKEN_RE.finditer(normalized):
        token = b64_match.group(0)
        rem = len(token) % 4
        if rem == 1:
            continue
        if rem:
            token = token + ("=" * (4 - rem))
        try:
            decoded_bytes = base64.b64decode(token, validate=True)
        except Exception:
            continue
        decoded_text = decoded_bytes.decode("utf-8", errors="ignore")
        if decoded_text and _match_injection_rules(_normalize_untrusted_text(decoded_text)):
            matched.append("encoded_instruction")
            break

    return sorted(set(matched))


class Budget:
    """Per-execution attempt and elapsed-time budget."""

    def __init__(self, max_attempts: int, max_seconds: float) -> None:
        self.max_attempts = max_attempts
        self.max_seconds = max_seconds
        self.start_time = time.monotonic()
        self.attempts_used = 0

    def record_attempt(self) -> None:
        self.attempts_used += 1

    def check(self) -> str | None:
        if self.attempts_used >= self.max_attempts:
            return "attempts"
        if (time.monotonic() - self.start_time) >= self.max_seconds:
            return "time"
        return None

    def snapshot(self) -> dict[str, int]:
        return {
            "attempts_used": self.attempts_used,
            "attempts_max": self.max_attempts,
            "seconds_used": int(time.monotonic() - self.start_time),
            "seconds_max": int(self.max_seconds),
        }


def _approvals_path(run_id: str) -> Path:
    validate_run_id(run_id)
    return get_runs_dir() / run_id / "approvals.json"


def _load_approvals(run_id: str) -> dict[str, Any]:
    path = _approvals_path(run_id)
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def grant_approval(run_id: str, gate: str, version: int, actor: str) -> None:
    """Record a plan or release approval idempotently."""
    if gate not in ("plan", "release"):
        raise ValueError(f"Invalid approval gate: {gate!r}")
    if actor not in ("user", "policy"):
        raise ValueError(f"Invalid approval actor: {actor!r}")

    key = f"{gate}:{version}"
    approvals = _load_approvals(run_id)
    if key in approvals:
        return

    approvals[key] = {"actor": actor, "ts": utc_now_iso()}
    write_json_atomic(_approvals_path(run_id), approvals)
    record_event(
        run_id,
        "approval_granted",
        actor,
        {"gate": gate, "version": version},
    )


def is_approved(run_id: str, gate: str, version: int) -> bool:
    """Return whether gate approval exists for the given plan version."""
    if gate not in ("plan", "release"):
        raise ValueError(f"Invalid approval gate: {gate!r}")
    approvals = _load_approvals(run_id)
    return f"{gate}:{version}" in approvals


def clear_approvals(run_id: str) -> None:
    """Delete approvals.json for a run if present."""
    _approvals_path(run_id).unlink(missing_ok=True)


def check_git(
    args: list[str],
    role: str,
    sandbox_ready: bool,
    allow_main_update: bool = False,
) -> None:
    """Enforce git subcommand and protected-main policy."""
    if not args or args[0].startswith("-"):
        raise PolicyViolation(
            "git_global_option",
            f"Disallowed git global option or empty args: {args!r}",
        )

    subcmd = args[0]
    if subcmd in _GIT_DENIED_SUBCOMMANDS:
        raise PolicyViolation(
            "git_denied_command",
            f"Disallowed git subcommand: {subcmd}",
        )

    if allow_main_update:
        if role == "root" and args == ["merge", "--ff-only", "integration"]:
            return
        raise PolicyViolation(
            "protected_main",
            f"allow_main_update denied for role={role!r} args={args!r}",
        )

    if role == "root" and sandbox_ready:
        if subcmd in _ROOT_READONLY_SUBCOMMANDS:
            pass
        elif (
            subcmd == "worktree"
            and len(args) >= 2
            and args[1] in {"add", "list"}
        ):
            pass
        else:
            raise PolicyViolation(
                "protected_main",
                f"Disallowed git command in repo root after sandbox_ready: {args!r}",
            )

    # Allow initial HEAD symbolic-ref setup only before sandbox.json exists.
    if (
        role == "root"
        and not sandbox_ready
        and args == ["symbolic-ref", "HEAD", "refs/heads/main"]
    ):
        return

    if subcmd not in _MAIN_READONLY_SUBCOMMANDS and any(
        arg in ("main", "refs/heads/main") for arg in args
    ):
        raise PolicyViolation(
            "protected_main",
            f"Protected branch main cannot be modified by {args!r}",
        )
