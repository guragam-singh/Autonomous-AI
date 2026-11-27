"""SIMULATION executor for Batch 2.

This module performs NO real work (no git operations, no agent CLIs, no code
edits, and no merges). Batch 3 replaces this simulation with real execution.
"""

from __future__ import annotations

import asyncio

from conductor.config import get_sim_delay
from conductor.events import record_event
from conductor.plan import Plan, Task
from conductor.planner import get_plan, save_plan
from conductor.runs import update_status
from conductor.stop import get_stop_state, register_task, unregister_task
from conductor.tasks import TaskState, transition


def _task_sort_key(task: Task) -> tuple[int, str]:
    return (int(task.id[1:]), task.id)


def _step_task(
    run_id: str,
    plan: Plan,
    task: Task,
    target_state: TaskState,
    reason: str,
) -> None:
    old_state = transition(task, target_state, reason)
    record_event(
        run_id,
        "task_state_changed",
        "system",
        {
            "task_id": task.id,
            "from": old_state.value,
            "to": target_state.value,
            "reason": reason,
            "simulated": True,
        },
    )
    save_plan(run_id, plan)


async def _wait_sim_delay() -> bool:
    remaining = get_sim_delay()
    while remaining > 0:
        if get_stop_state()["stop_requested"]:
            return False
        step = min(0.05, remaining)
        await asyncio.sleep(step)
        remaining -= step
    return not get_stop_state()["stop_requested"]


def _handle_cancellation(
    run_id: str,
    plan: Plan | None,
    current_task: Task | None,
    reason: str,
    actor: str,
) -> None:
    if (
        plan is not None
        and current_task is not None
        and current_task.status in (TaskState.RUNNING, TaskState.REVIEW)
    ):
        _step_task(run_id, plan, current_task, TaskState.PLANNED, "interrupted")

    record_event(run_id, "execution_cancelled", actor, {"reason": reason})
    update_status(run_id, "stopped")


async def execute_plan(run_id: str) -> None:
    """Execute a run's plan sequentially in simulation mode."""
    current_asyncio_task = asyncio.current_task()
    if current_asyncio_task is not None:
        register_task(run_id, current_asyncio_task)

    plan: Plan | None = None
    current_task: Task | None = None

    try:
        plan = get_plan(run_id)
        update_status(run_id, "running")
        record_event(
            run_id,
            "execution_started",
            "system",
            {"tasks": len(plan.tasks)},
        )

        while True:
            if get_stop_state()["stop_requested"]:
                _handle_cancellation(
                    run_id, plan, current_task, "stop requested", "user"
                )
                return

            planned_tasks = [
                task for task in plan.tasks if task.status == TaskState.PLANNED
            ]
            if not planned_tasks:
                merged_count = sum(
                    1 for task in plan.tasks if task.status == TaskState.MERGED
                )
                record_event(
                    run_id,
                    "execution_finished",
                    "system",
                    {"merged": merged_count},
                )
                update_status(run_id, "completed")
                return

            merged_ids = {
                task.id for task in plan.tasks if task.status == TaskState.MERGED
            }
            ready_tasks = sorted(
                (
                    task
                    for task in planned_tasks
                    if all(dep in merged_ids for dep in task.depends_on)
                ),
                key=_task_sort_key,
            )
            if not ready_tasks:
                record_event(
                    run_id,
                    "execution_failed",
                    "system",
                    {"reason": "no ready tasks"},
                )
                update_status(run_id, "stopped")
                return

            current_task = ready_tasks[0]

            _step_task(run_id, plan, current_task, TaskState.RUNNING, "started")
            if not await _wait_sim_delay():
                _handle_cancellation(
                    run_id, plan, current_task, "stop requested", "user"
                )
                return

            _step_task(
                run_id, plan, current_task, TaskState.REVIEW, "simulated review"
            )
            if not await _wait_sim_delay():
                _handle_cancellation(
                    run_id, plan, current_task, "stop requested", "user"
                )
                return

            _step_task(
                run_id, plan, current_task, TaskState.MERGED, "simulated merge"
            )
            current_task = None

    except asyncio.CancelledError:
        _handle_cancellation(
            run_id, plan, current_task, "task cancelled", "system"
        )
        raise
    finally:
        unregister_task(run_id)
