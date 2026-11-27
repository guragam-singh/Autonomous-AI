"""TEMPORARY self-test runner for Batch 1. Replaced in Batch 2."""

from __future__ import annotations

import asyncio

from conductor.config import get_selftest_delay
from conductor.events import record_event
from conductor.runs import update_status
from conductor.stop import get_stop_state, unregister_task


async def selftest(run_id: str) -> None:
    """Run a 12-step simulated workload that respects global stop."""
    update_status(run_id, "running")
    record_event(run_id, "selftest_started", "selftest", {})

    try:
        for i in range(1, 13):
            stop_state = get_stop_state()
            if stop_state["stop_requested"]:
                record_event(
                    run_id,
                    "selftest_cancelled",
                    "selftest",
                    {"step": i, "reason": "stop requested"},
                )
                update_status(run_id, "stopped")
                return

            record_event(
                run_id,
                "selftest_step",
                "selftest",
                {
                    "step": i,
                    "of": 12,
                    "message": f"Working on step {i} of 12",
                },
            )
            await asyncio.sleep(get_selftest_delay())

        record_event(run_id, "selftest_finished", "selftest", {})
        update_status(run_id, "completed")
    except asyncio.CancelledError:
        record_event(
            run_id,
            "selftest_cancelled",
            "selftest",
            {"reason": "task cancelled"},
        )
        update_status(run_id, "stopped")
        raise
    finally:
        unregister_task(run_id)
