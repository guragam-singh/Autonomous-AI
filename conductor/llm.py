from __future__ import annotations

import asyncio
import json
import socket
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

import conductor.keys as keys
from conductor.config import LLM_TIMEOUT_SECONDS
from conductor.events import record_event
from conductor.redact import redact


class LLMError(Exception):
    """Error from an LLM HTTP attempt (never contains secret key values)."""

    def __init__(self, kind: str, status: int | None, message: str) -> None:
        self.kind = kind
        self.status = status
        clean = str(redact(message))[:200]
        self.message = clean
        super().__init__(clean)


class AllKeysFailed(Exception):
    """Raised when no usable key succeeded for an LLM completion call."""

    def __init__(self, attempts: list[dict[str, Any]]) -> None:
        self.attempts = list(attempts)
        kinds = ", ".join(str(a.get("kind", "error")) for a in self.attempts)
        msg = (
            "No usable API keys available"
            if not self.attempts
            else f"All API keys failed: {kinds}"
        )
        super().__init__(msg)


@dataclass
class LLMResult:
    text: str
    key_id: str
    provider: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    seconds: float


def _post(
    url: str,
    headers: dict[str, str],
    body_bytes: bytes,
    timeout: float,
) -> tuple[int, dict[str, str], str]:
    req = urllib.request.Request(
        url,
        data=body_bytes,
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status_code = int(getattr(resp, "status", 200))
            resp_headers = {
                k.lower(): v for k, v in resp.headers.items()
            }
            text = resp.read().decode("utf-8", errors="replace")
            return status_code, resp_headers, text
    except urllib.error.HTTPError as err:
        resp_headers = (
            {k.lower(): v for k, v in err.headers.items()}
            if err.headers is not None
            else {}
        )
        body_text = ""
        try:
            body_text = err.read().decode("utf-8", errors="replace")
        except Exception:
            pass
        return int(err.code), resp_headers, body_text
    except (urllib.error.URLError, TimeoutError, socket.timeout, OSError) as err:
        raise LLMError("network", None, str(err)) from err


def _seconds_until_utc_midnight() -> float:
    now = datetime.now(timezone.utc)
    tomorrow = (now + timedelta(days=1)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    return max(1.0, (tomorrow - now).total_seconds())


def _parse_retry_after(headers: dict[str, str]) -> float | None:
    raw = headers.get("retry-after")
    if raw is None:
        return None
    try:
        val = float(raw.strip())
    except ValueError:
        return None
    if val <= 0:
        return None
    return min(3600.0, val)


def parse_json_object(text: str) -> dict[str, Any]:
    """Strip markdown fences if present and parse a JSON object from text."""
    stripped = text.strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if lines and lines[0].lstrip().startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        stripped = "\n".join(lines).strip()

    start = stripped.find("{")
    end = stripped.rfind("}")
    if start == -1 or end == -1 or end < start:
        raise ValueError("No JSON object found in model output")

    parsed = json.loads(stripped[start : end + 1])
    if not isinstance(parsed, dict):
        raise ValueError("Expected JSON object")
    return parsed


def _record_llm_metadata(
    run_id: str | None,
    *,
    purpose: str,
    entry: keys.Entry,
    ok: bool,
    kind: str | None,
    status_code: int | None,
    seconds: float,
    prompt_tokens: int,
    completion_tokens: int,
) -> None:
    if not run_id:
        return
    record_event(
        run_id,
        "llm_call",
        "system",
        {
            "purpose": purpose,
            "provider": entry.provider,
            "model": entry.model,
            "key_id": entry.id,
            "label": entry.label,
            "ok": ok,
            "kind": kind,
            "status": status_code,
            "seconds": round(seconds, 2),
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
        },
    )


async def complete(
    messages: list[dict[str, str]],
    *,
    purpose: str,
    run_id: str | None = None,
    max_tokens: int = 1500,
    temperature: float = 0.2,
    only_key: str | None = None,
    allow_empty: bool = False,
) -> LLMResult:
    """Call chat/completions across usable keys with automatic failover."""
    if only_key is not None:
        candidates = [keys.get_entry(only_key)]
    else:
        candidates = [e for e in keys.load_entries() if keys.usable(e)]
        if not candidates:
            raise AllKeysFailed([])

    attempts: list[dict[str, Any]] = []
    for idx, entry in enumerate(candidates):
        base_url = keys.PROVIDERS[entry.provider]["base_url"].rstrip("/")
        url = f"{base_url}/chat/completions"
        payload = {
            "model": entry.model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        body_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {
            "Authorization": f"Bearer {entry.key}",
            "Content-Type": "application/json",
            "User-Agent": "conductor/0.1",
        }

        t0 = time.monotonic()
        status_code: int | None = None
        resp_headers: dict[str, str] = {}
        resp_text = ""
        network_err: LLMError | None = None

        try:
            status_code, resp_headers, resp_text = await asyncio.to_thread(
                _post,
                url,
                headers,
                body_bytes,
                float(LLM_TIMEOUT_SECONDS),
            )
        except LLMError as exc:
            network_err = exc

        elapsed = time.monotonic() - t0

        if network_err is not None:
            kind = "network"
            keys.record_failure(
                entry.id,
                state="cooldown",
                until=time.time() + 30.0,
                last_error=f"network: {network_err.message}",
            )
        elif status_code == 200:
            content: Any = None
            prompt_tok = 0
            comp_tok = 0
            parsed_ok = False
            try:
                data = json.loads(resp_text)
                choices = data.get("choices") or []
                content = choices[0]["message"]["content"]
                usage = data.get("usage") or {}
                prompt_tok = int(usage.get("prompt_tokens", 0) or 0)
                comp_tok = int(usage.get("completion_tokens", 0) or 0)
                if isinstance(content, str) and (content != "" or allow_empty):
                    parsed_ok = True
            except Exception:
                parsed_ok = False

            if parsed_ok:
                keys.record_success(entry.id, prompt_tok, comp_tok)
                _record_llm_metadata(
                    run_id,
                    purpose=purpose,
                    entry=entry,
                    ok=True,
                    kind=None,
                    status_code=200,
                    seconds=elapsed,
                    prompt_tokens=prompt_tok,
                    completion_tokens=comp_tok,
                )
                return LLMResult(
                    text=str(content),
                    key_id=entry.id,
                    provider=entry.provider,
                    model=entry.model,
                    prompt_tokens=prompt_tok,
                    completion_tokens=comp_tok,
                    seconds=round(elapsed, 2),
                )

            kind = "parse"
        elif status_code in (401, 403):
            kind = "auth"
            keys.record_failure(
                entry.id,
                state="invalid",
                until=None,
                last_error=f"HTTP {status_code}: auth",
            )
        elif status_code == 429:
            retry_after = _parse_retry_after(resp_headers)
            lower_body = resp_text.lower()
            if retry_after is not None:
                kind = "rate_limit"
                keys.record_failure(
                    entry.id,
                    state="cooldown",
                    until=time.time() + retry_after,
                    last_error="HTTP 429: rate_limit",
                )
            elif any(w in lower_body for w in ("per day", "daily", "quota")):
                kind = "daily_quota"
                keys.record_failure(
                    entry.id,
                    state="exhausted",
                    until=time.time() + _seconds_until_utc_midnight(),
                    last_error="HTTP 429: daily_quota",
                )
            else:
                kind = "rate_limit"
                keys.record_failure(
                    entry.id,
                    state="cooldown",
                    until=time.time() + 60.0,
                    last_error="HTTP 429: rate_limit",
                )
        elif status_code is not None and status_code >= 500:
            kind = "server"
            keys.record_failure(
                entry.id,
                state="cooldown",
                until=time.time() + 30.0,
                last_error=f"HTTP {status_code}: server",
            )
        else:
            kind = "bad_request"

        attempts.append(
            {"key_id": entry.id, "kind": kind, "status": status_code}
        )
        _record_llm_metadata(
            run_id,
            purpose=purpose,
            entry=entry,
            ok=False,
            kind=kind,
            status_code=status_code,
            seconds=elapsed,
            prompt_tokens=0,
            completion_tokens=0,
        )
        if idx + 1 < len(candidates) and run_id:
            record_event(
                run_id,
                "llm_failover",
                "system",
                {
                    "purpose": purpose,
                    "from_key": entry.id,
                    "reason": kind,
                },
            )

    raise AllKeysFailed(attempts)


async def test_key(key_id: str) -> dict[str, Any]:
    """Test a single API key (even if invalid or cooling down) with a tiny prompt."""
    t0 = time.monotonic()
    ok = False
    message = ""
    try:
        res = await complete(
            [{"role": "user", "content": "Reply with the single word OK."}],
            purpose="key_test",
            max_tokens=64,
            only_key=key_id,
            allow_empty=True,
        )
        ok = True
        message = f"OK ({res.provider}/{res.model})"
    except AllKeysFailed as exc:
        first_kind = exc.attempts[0]["kind"] if exc.attempts else "failed"
        first_status = exc.attempts[0]["status"] if exc.attempts else None
        message = (
            f"Failed: {first_kind} (HTTP {first_status})"
            if first_status is not None
            else f"Failed: {first_kind}"
        )
    except LLMError as exc:
        message = exc.message

    elapsed = round(time.monotonic() - t0, 2)
    entry = keys.get_entry(key_id)
    view = keys.public_view(entry)
    return {
        "ok": ok,
        "state": view["state"],
        "message": str(redact(message))[:200],
        "seconds": elapsed,
    }
