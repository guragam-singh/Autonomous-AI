from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from conductor.planner import create_plan, get_plan
from conductor.runs import create_run, get_run
from conductor.simulate import execute_plan
from conductor.stop import clear_stop, request_stop
from conductor.tasks import TaskState
from conductor.trace import read_records, verify_trace


@pytest.fixture(autouse=True)
def _env_setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONDUCTOR_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("CONDUCTOR_SIM_DELAY", "0.01")
    clear_stop()
    yield
    clear_stop()


def test_full_simulated_run() -> None:
    run = create_run("Task Tracker", "Build a task tracker")
    run_id = run["id"]
    create_plan(run_id, None)

    asyncio.run(execute_plan(run_id))

    final_run = get_run(run_id)
    assert final_run["status"] == "completed"

    final_plan = get_plan(run_id)
    assert all(task.status == TaskState.MERGED for task in final_plan.tasks)

    records = read_records(run_id)
    state_events = [
        (r["seq"], r["data"]["task_id"], r["data"]["to"])
        for r in records
        if r["type"] == "task_state_changed"
    ]

    seq_of = {(tid, to): seq for seq, tid, to in state_events}
    assert seq_of[("T1", "merged")] < seq_of[("T2", "running")]
    assert seq_of[("T2", "merged")] < seq_of[("T3", "running")]

    assert verify_trace(run_id)["valid"] is True


def test_stop_mid_run_and_resume_to_completion(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONDUCTOR_SIM_DELAY", "0.05")
    run = create_run("Interruptible run", "Test stop mid-run")
    run_id = run["id"]
    create_plan(run_id, None)

    async def _run_and_stop() -> None:
        task = asyncio.create_task(execute_plan(run_id))
        await asyncio.sleep(0.05)
        request_stop("test")
        await task

    asyncio.run(_run_and_stop())

    stopped_run = get_run(run_id)
    assert stopped_run["status"] == "stopped"

    plan_after_stop = get_plan(run_id)
    assert all(
        task.status in (TaskState.PLANNED, TaskState.MERGED)
        for task in plan_after_stop.tasks
    )
    assert any(task.status == TaskState.PLANNED for task in plan_after_stop.tasks)

    records = read_records(run_id)
    cancel_seqs = [r["seq"] for r in records if r["type"] == "execution_cancelled"]
    assert len(cancel_seqs) == 1
    cancel_seq = cancel_seqs[0]
    merged_after_cancel = [
        r
        for r in records
        if r["type"] == "task_state_changed"
        and r["data"].get("to") == "merged"
        and r["seq"] > cancel_seq
    ]
    assert merged_after_cancel == []
    assert verify_trace(run_id)["valid"] is True

    clear_stop()
    monkeypatch.setenv("CONDUCTOR_SIM_DELAY", "0.01")
    asyncio.run(execute_plan(run_id))

    completed_run = get_run(run_id)
    assert completed_run["status"] == "completed"
    completed_plan = get_plan(run_id)
    assert all(task.status == TaskState.MERGED for task in completed_plan.tasks)
    assert verify_trace(run_id)["valid"] is True
