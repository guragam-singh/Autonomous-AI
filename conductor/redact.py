from __future__ import annotations

import re
from typing import Any

REDACTED = "[REDACTED]"

_SENSITIVE_KEY_PARTS = ("key", "token", "secret", "password", "authorization")

_SECRET_PATTERN = re.compile(
    r"AIza[0-9A-Za-z_\-]{35}"
    r"|sk-[A-Za-z0-9_\-]{20,}"
    r"|gsk_[A-Za-z0-9]{20,}"
    r"|ghp_[A-Za-z0-9]{30,}"
    r"|github_pat_[A-Za-z0-9_]{20,}"
    r"|crsr_[A-Za-z0-9]{20,}"
    r"|Bearer\s+[A-Za-z0-9._\-]{20,}"
)


def _is_sensitive_key(key: Any) -> bool:
    lowered = str(key).lower()
    return any(part in lowered for part in _SENSITIVE_KEY_PARTS)


def _redact_string(value: str) -> str:
    return _SECRET_PATTERN.sub(REDACTED, value)


def redact(obj: Any) -> Any:
    """Return a deep copy of obj with secret keys and token patterns masked."""
    if isinstance(obj, dict):
        result: dict[Any, Any] = {}
        for k, v in obj.items():
            if _is_sensitive_key(k):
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
