"""14-day rolling usage counters and rate-limit cooldown tracking per agent."""

from __future__ import annotations

import re
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from conductor.config import get_data_dir
from conductor.redact import redact
from conductor.runs import write_json_atomic
from conductor.trace import utc_now_iso

_MAX_DAYS = 14
_DEFAULT_COOLDOWN_SECONDS = 300
_MAX_COOLDOWN_SECONDS = 30 * 24 * 3600

_usage_lock = threading.RLock()

_REL_RETRY_RE = re.compile(
    r"(?:retry[-_\s]*after|try\s+again\s+in|wait)\s*[:=]?\s*(\d+)\s*"
    r"(seconds?|secs?|s|minutes?|mins?|m|hours?|hrs?|h)?\b",
    re.IGNORECASE,
)
_AT_DATE_RE = re.compile(
    r"try\s+again\s+at\s+([A-Za-z]{3,9}\s+\d{1,2}(?:st|nd|rd|th)?,?\s+\d{4}(?:\s+\d{1,2}:\d{2}\s*(?:AM|PM)?)?)",
    re.IGNORECASE,
)


def _usage_path() -> Path:
    return get_data_dir() / "usage.json"


def _utc_today(now: datetime | None = None) -> str:
    dt = now if now is not None else datetime.now(timezone.utc)
    return dt.date().isoformat()


def _parse_iso_utc(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        normalized = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
        dt = datetime.fromisoformat(normalized)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def parse_retry_after(
    text: str, *, now: datetime | None = None
) -> datetime | None:
    """Parse relative cooldown or date/time reset hints into a UTC datetime."""
    if not text:
        return None
    base = now if now is not None else datetime.now(timezone.utc)
    if base.tzinfo is None:
        base = base.replace(tzinfo=timezone.utc)

    rel_match = _REL_RETRY_RE.search(text)
    if rel_match:
        amount = int(rel_match.group(1))
        unit = (rel_match.group(2) or "s").lower()
        if unit.startswith("h"):
            secs = amount * 3600
        elif unit.startswith("m"):
            secs = amount * 60
        else:
            secs = amount
        secs = max(1, min(secs, _MAX_COOLDOWN_SECONDS))
        return base + timedelta(seconds=secs)

    date_match = _AT_DATE_RE.search(text)
    if date_match:
        cleaned = re.sub(r"(\d+)(?:st|nd|rd|th)\b", r"\1", date_match.group(1), flags=re.IGNORECASE)
        cleaned = re.sub(r"\s+", " ", cleaned.replace(",", ", ")).strip()
        for fmt in ("%b %d, %Y %I:%M %p", "%B %d, %Y %I:%M %p", "%b %d %Y %I:%M %p", "%b %d, %Y"):
            try:
                parsed = datetime.strptime(cleaned, fmt).replace(tzinfo=timezone.utc)
                if parsed > base:
                    if (parsed - base).total_seconds() > _MAX_COOLDOWN_SECONDS:
                        return base + timedelta(seconds=_MAX_COOLDOWN_SECONDS)
                    return parsed
                return base + timedelta(seconds=_DEFAULT_COOLDOWN_SECONDS)
            except ValueError:
                continue

    return None


def _prune_unlocked(raw: dict[str, Any], now: datetime) -> dict[str, Any]:
    cutoff = (now.date() - timedelta(days=_MAX_DAYS - 1)).isoformat()
    agents_in = raw.get("agents")
    cleaned_agents: dict[str, Any] = {}
    if isinstance(agents_in, dict):
        for agent_name, entry in agents_in.items():
            if not isinstance(entry, dict):
                continue
            by_day_in = entry.get("by_day")
            kept_days: dict[str, dict[str, Any]] = {}
            if isinstance(by_day_in, dict):
                for day_key, bucket in by_day_in.items():
                    if isinstance(day_key, str) and day_key >= cutoff and isinstance(bucket, dict):
                        kept_days[day_key] = dict(bucket)
            new_entry = {
                "by_day": kept_days,
                "last_rate_limit_at": entry.get("last_rate_limit_at"),
                "retry_after_until": entry.get("retry_after_until"),
                "last_error": entry.get("last_error"),
            }
            cleaned_agents[str(agent_name)] = new_entry
    return {"agents": cleaned_agents}


def _load_unlocked(now: datetime) -> dict[str, Any]:
    import json

    path = _usage_path()
    if not path.is_file():
        return {"agents": {}}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"agents": {}}
    if not isinstance(raw, dict):
        return {"agents": {}}
    return _prune_unlocked(raw, now)


def _save_unlocked(data: dict[str, Any]) -> None:
    write_json_atomic(_usage_path(), data)


def _ensure_bucket(data: dict[str, Any], agent_name: str, day_key: str) -> dict[str, Any]:
    agents = data.setdefault("agents", {})
    agent_entry = agents.setdefault(
        agent_name,
        {
            "by_day": {},
            "last_rate_limit_at": None,
            "retry_after_until": None,
            "last_error": None,
        },
    )
    by_day = agent_entry.setdefault("by_day", {})
    bucket = by_day.setdefault(
        day_key,
        {
            "tasks_ok": 0,
            "tasks_fail": 0,
            "brain_calls": 0,
            "brain_fail": 0,
            "rate_limits": 0,
            "seconds": 0.0,
        },
    )
    return bucket


def record_worker(agent_name: str, ok: bool, seconds: float = 0.0) -> None:
    """Record a worker task attempt outcome."""
    now = datetime.now(timezone.utc)
    with _usage_lock:
        data = _load_unlocked(now)
        bucket = _ensure_bucket(data, str(agent_name), _utc_today(now))
        if ok:
            bucket["tasks_ok"] = int(bucket.get("tasks_ok", 0)) + 1
        else:
            bucket["tasks_fail"] = int(bucket.get("tasks_fail", 0)) + 1
        bucket["seconds"] = round(float(bucket.get("seconds", 0.0)) + max(0.0, float(seconds)), 2)
        _save_unlocked(data)


def record_brain(agent_name: str, ok: bool = True) -> None:
    """Record a CLI brain invocation outcome."""
    now = datetime.now(timezone.utc)
    with _usage_lock:
        data = _load_unlocked(now)
        bucket = _ensure_bucket(data, str(agent_name), _utc_today(now))
        if ok:
            bucket["brain_calls"] = int(bucket.get("brain_calls", 0)) + 1
        else:
            bucket["brain_fail"] = int(bucket.get("brain_fail", 0)) + 1
        _save_unlocked(data)


def record_rate_limit(agent_name: str, hint: str = "") -> str | None:
    """Record a rate limit event and set retry_after_until cooldown timestamp."""
    now = datetime.now(timezone.utc)
    parsed = parse_retry_after(hint, now=now)
    until_dt = parsed if parsed is not None else (now + timedelta(seconds=_DEFAULT_COOLDOWN_SECONDS))
    until_iso = until_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    with _usage_lock:
        data = _load_unlocked(now)
        bucket = _ensure_bucket(data, str(agent_name), _utc_today(now))
        bucket["rate_limits"] = int(bucket.get("rate_limits", 0)) + 1
        entry = data["agents"][str(agent_name)]
        entry["last_rate_limit_at"] = utc_now_iso()
        entry["retry_after_until"] = until_iso
        entry["last_error"] = str(redact(hint or "rate limited"))[:160]
        _save_unlocked(data)
    return until_iso


def is_cooling_down(
    agent_name: str, usage_data: dict[str, Any] | None = None, *, now: datetime | None = None
) -> bool:
    """Return True when agent has an active future retry_after_until timestamp."""
    cur = now if now is not None else datetime.now(timezone.utc)
    if cur.tzinfo is None:
        cur = cur.replace(tzinfo=timezone.utc)
    summary = usage_data if usage_data is not None else load_usage()
    agent_info = (summary.get("agents") or {}).get(agent_name)
    if not isinstance(agent_info, dict):
        return False
    until_dt = _parse_iso_utc(agent_info.get("retry_after_until"))
    return until_dt is not None and until_dt > cur


def load_usage(days: int = _MAX_DAYS) -> dict[str, Any]:
    """Return aggregated 14-day usage counters and active cooldown status."""
    now = datetime.now(timezone.utc)
    days_clamped = max(1, min(int(days), _MAX_DAYS))
    cutoff = (now.date() - timedelta(days=days_clamped - 1)).isoformat()

    with _usage_lock:
        raw = _load_unlocked(now)

    agents_out: dict[str, Any] = {}
    totals = {
        "tasks_ok": 0,
        "tasks_fail": 0,
        "brain_calls": 0,
        "brain_fail": 0,
        "rate_limits": 0,
        "cooling_down": 0,
    }
    for name, entry in (raw.get("agents") or {}).items():
        by_day = {
            d: b
            for d, b in (entry.get("by_day") or {}).items()
            if d >= cutoff
        }
        tasks_ok = sum(int(b.get("tasks_ok", 0)) for b in by_day.values())
        tasks_fail = sum(int(b.get("tasks_fail", 0)) for b in by_day.values())
        brain_calls = sum(int(b.get("brain_calls", 0)) for b in by_day.values())
        brain_fail = sum(int(b.get("brain_fail", 0)) for b in by_day.values())
        rate_limits = sum(int(b.get("rate_limits", 0)) for b in by_day.values())
        seconds = round(sum(float(b.get("seconds", 0.0)) for b in by_day.values()), 2)
        until_dt = _parse_iso_utc(entry.get("retry_after_until"))
        cooling = until_dt is not None and until_dt > now

        agents_out[name] = {
            "tasks_ok": tasks_ok,
            "tasks_fail": tasks_fail,
            "brain_calls": brain_calls,
            "brain_fail": brain_fail,
            "rate_limits": rate_limits,
            "seconds": seconds,
            "cooling_down": cooling,
            "retry_after_until": entry.get("retry_after_until"),
            "last_rate_limit_at": entry.get("last_rate_limit_at"),
            "last_error": entry.get("last_error"),
            "by_day": by_day,
        }
        totals["tasks_ok"] += tasks_ok
        totals["tasks_fail"] += tasks_fail
        totals["brain_calls"] += brain_calls
        totals["brain_fail"] += brain_fail
        totals["rate_limits"] += rate_limits
        if cooling:
            totals["cooling_down"] += 1

    return {
        "days": days_clamped,
        "agents": agents_out,
        "totals": totals,
    }
