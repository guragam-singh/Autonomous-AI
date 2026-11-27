from __future__ import annotations

import asyncio
import threading
from typing import Any

from conductor.trace import append_record

_Subscriber = tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]]

_lock = threading.Lock()
_subscribers: dict[str, list[_Subscriber]] = {}


def subscribe(run_id: str) -> asyncio.Queue[dict[str, Any]]:
    """Subscribe to live trace records for a run."""
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    with _lock:
        _subscribers.setdefault(run_id, []).append((loop, queue))
    return queue


def unsubscribe(run_id: str, queue: asyncio.Queue[dict[str, Any]]) -> None:
    """Remove a subscriber queue for a run."""
    with _lock:
        subs = _subscribers.get(run_id)
        if not subs:
            return
        remaining = [(loop, q) for loop, q in subs if q is not queue]
        if remaining:
            _subscribers[run_id] = remaining
        else:
            _subscribers.pop(run_id, None)


def publish(run_id: str, record: dict[str, Any]) -> None:
    """Publish a trace record to all active subscribers of a run."""
    with _lock:
        subs = list(_subscribers.get(run_id, []))

    for loop, queue in subs:
        if loop.is_closed():
            continue
        try:
            # Dispatch via call_soon_threadsafe so sync callers in worker threads are safe.
            loop.call_soon_threadsafe(queue.put_nowait, record)
        except RuntimeError:
            pass


def record_event(
    run_id: str,
    type: str,
    actor: str,
    data: dict[str, Any],
) -> dict[str, Any]:
    """Append a trace record and publish that same record to subscribers."""
    record = append_record(run_id, type, actor, data)
    publish(run_id, record)
    return record
