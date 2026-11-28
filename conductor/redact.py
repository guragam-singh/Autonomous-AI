from __future__ import annotations

import re
from typing import Any

REDACTED = "[REDACTED]"

_SENSITIVE_KEY_PARTS = ("key", "token", "secret", "password", "authorization")

SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("google_api_key", re.compile(r"AIza[0-9A-Za-z_\-]{35}")),
    ("openai_style_key", re.compile(r"sk-[A-Za-z0-9_\-]{20,}")),
    ("groq_key", re.compile(r"gsk_[A-Za-z0-9]{20,}")),
    ("github_token", re.compile(r"ghp_[A-Za-z0-9]{30,}")),
    ("github_pat", re.compile(r"github_pat_[A-Za-z0-9_]{20,}")),
    ("cursor_key", re.compile(r"crsr_[A-Za-z0-9]{20,}")),
    ("bearer_token", re.compile(r"Bearer\s+[A-Za-z0-9._\-]{20,}")),
]


def _is_sensitive_key(key: Any, value: Any) -> bool:
    lowered = str(key).lower()
    if (
        lowered in ("prompt_tokens", "completion_tokens")
        and isinstance(value, int)
        and not isinstance(value, bool)
    ):
        return False
    return any(part in lowered for part in _SENSITIVE_KEY_PARTS)


def _redact_string(value: str) -> str:
    result = value
    for _name, pattern in SECRET_PATTERNS:
        result = pattern.sub(REDACTED, result)
    return result


def redact(obj: Any) -> Any:
    """Return a deep copy of obj with secret keys and token patterns masked."""
    if isinstance(obj, dict):
        result: dict[Any, Any] = {}
        for k, v in obj.items():
            if _is_sensitive_key(k, v):
                result[k] = REDACTED
            else:
                result[k] = redact(v)
        return result
    if isinstance(obj, list):
        return [redact(item) for item in obj]
    if isinstance(obj, tuple):
        return tuple(redact(item) for item in obj)
    if isinstance(obj, str):
        return _redact_string(obj)
    return obj
