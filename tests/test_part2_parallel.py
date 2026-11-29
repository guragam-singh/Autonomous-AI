from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conductor.assign import assign_agents, eligible_agents
from conductor.engine import execute_plan
from conductor.plan import PlanInput, TaskInput
from conductor.planner import create_plan, get_plan
from conductor.policy import grant_approval
from conductor.report import get_report
from conductor.runs import create_run, get_run
from conductor.server import app
from conductor.settings import load_settings, record_agent_test, update_settings
from conductor.stop import clear_stop
from conductor.tasks import TaskState
from conductor.trace import read_records, verify_trace
from conductor.usage import (
    is_cooling_down,
    load_usage,
    parse_retry_after,
    record_brain,
    record_rate_limit,
    record_worker,
)
from conductor.workers import Job, WorkerResult, mock_files, write_worktree_file


class _FakeNamedWorker:
    def __init__(
        self,
        name: str,
        *,
        delay: float = 0.05,
        fail_tasks: set[str] | None = None,
        rate_limit_tasks: set[str] | None = None,
        tracker: dict[str, int] | None = None,
        active_by_agent: dict[str, int] | None = None,
        max_by_agent: dict[str, int] | None = None,
    ) -> None:
        self.name = name
        self.delay = delay
        self.fail_tasks = set(fail_tasks or ())
        self.rate_limit_tasks = set(rate_limit_tasks or ())
        self.tracker = tracker
        self.active_by_agent = active_by_agent
        self.max_by_agent = max_by_agent

    async def run(self, job: Job) -> WorkerResult:
        if self.tracker is not None:
            self.tracker["active"] = self.tracker.get("active", 0) + 1
            self.tracker["max_active"] = max(
                self.tracker.get("max_active", 0), self.tracker["active"]
            )
        if self.active_by_agent is not None and self.max_by_agent is not None:
            cur = self.active_by_agent.get(self.name, 0) + 1
            self.active_by_agent[self.name] = cur
            self.max_by_agent[self.name] = max(self.max_by_agent.get(self.name, 0), cur)

        try:
            await asyncio.sleep(self.delay)
            if job.task_id in self.rate_limit_tasks:
                return WorkerResult("rate_limited", "429 rate limited; try again in 30s")
            if job.task_id in self.fail_tasks:
                return WorkerResult("error", "intentional failure")
            files = mock_files(job.task_id, job.attempt, "clean", zone=job.zone)
            for rel, content in files.items():
                write_worktree_file(job.worktree, rel, content)
            return WorkerResult("ok", f"{self.name} completed {job.task_id}")
        finally:
            if self.tracker is not None:
                self.tracker["active"] = max(0, self.tracker.get("active", 1) - 1)
            if self.active_by_agent is not None:
                self.active_by_agent[self.name] = max(0, self.active_by_agent.get(self.name, 1) - 1)


def _parallel_plan_input() -> PlanInput:
    return PlanInput(
        tasks=[
            TaskInput(
                id="T1",
                title="API module",
                role="backend",
                tier="standard",
                depends_on=[],
                zone=["api/"],
                definition_of_done=["API works"],
            ),
            TaskInput(
                id="T2",
                title="Web dashboard",
                role="frontend",
                tier="cheap",
                depends_on=[],
                zone=["web/"],
                definition_of_done=["HTML renders"],
            ),
            TaskInput(
                id="T3",
                title="Docs guide",
                role="docs",
                tier="cheap",
                depends_on=["T1", "T2"],
                zone=["docs/"],
                definition_of_done=["README clear"],
            ),
        ]
    )


def test_settings_max_parallel_and_role_preferences(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CONDUCTOR_DATA_DIR", str(tmp_path))

    s0 = load_settings()
    assert s0["max_parallel"] == 1
    assert s0["role_preferences"] == {}

    s1 = update_settings(
        {
            "max_parallel": 3,
            "role_preferences": {"frontend": ["cursor", "codex"], "backend": "codex"},
        }
    )
    assert s1["max_parallel"] == 3
    assert s1["role_preferences"] == {
        "frontend": ["cursor", "codex"],
        "backend": ["codex"],
    }

    for bad in (0, 5, True, "2"):
        with pytest.raises(ValueError):
            update_settings({"max_parallel": bad})

    with pytest.raises(ValueError):
        update_settings({"role_preferences": ["not-a-dict"]})


def test_usage_counters_pruning_and_retry_after(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CONDUCTOR_DATA_DIR", str(tmp_path))

    fixed_now = datetime(2026, 11, 29, 12, 0, 0, tzinfo=timezone.utc)
    dt_rel = parse_retry_after("Rate limit hit. Try again in 15m.", now=fixed_now)
    assert dt_rel == fixed_now + timedelta(minutes=15)

    dt_date = parse_retry_after("try again at Dec 28th, 2026 7:38 PM", now=fixed_now)
    assert dt_date == datetime(2026, 12, 28, 19, 38, tzinfo=timezone.utc)

    # Seed stale day bucket (>14 days old)
    stale_day = (datetime.now(timezone.utc).date() - timedelta(days=20)).isoformat()
    today = datetime.now(timezone.utc).date().isoformat()
    (tmp_path / "usage.json").write_text(
        json.dumps(
            {
                "agents": {
                    "old_cli": {
                        "by_day": {
                            stale_day: {"tasks_ok": 99, "rate_limits": 1},
                            today: {"tasks_ok": 2},
                        }
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    record_worker("codex", True, 1.5)
    record_worker("codex", False, 0.5)
    record_brain("codex", True)
    until = record_rate_limit("cursor", "try again in 120s")
    assert until is not None

    summary = load_usage()
    assert summary["agents"]["old_cli"]["tasks_ok"] == 2
    assert summary["agents"]["codex"]["tasks_ok"] == 1
    assert summary["agents"]["codex"]["tasks_fail"] == 1
    assert summary["agents"]["codex"]["brain_calls"] == 1
    assert summary["agents"]["cursor"]["rate_limits"] == 1
    assert is_cooling_down("cursor", summary) is True
    assert is_cooling_down("codex", summary) is False


def test_assign_agents_respects_pins_preferences_and_cooldowns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CONDUCTOR_DATA_DIR", str(tmp_path))
    monkeypatch.chdir(tmp_path)

    update_settings(
        {
            "role_preferences": {"frontend": ["cursor", "antigravity"], "backend": ["codex"]},
        }
    )
    record_agent_test("codex", True, 0.1)
    record_agent_test("cursor", True, 0.1)
    record_agent_test("antigravity", True, 0.1)

    run = create_run("Assign test", "Build app")
    plan = create_plan(run["id"], _parallel_plan_input())

    # Normal assignment without cooldowns
    a1 = assign_agents(plan, workers=["codex", "cursor", "antigravity"])
    assert a1["T1"] == "codex"
    assert a1["T2"] == "cursor"

    # Pin overrides preference
    plan.tasks[0].agent = "antigravity"
    a2 = assign_agents(plan, workers=["codex", "cursor", "antigravity"])
    assert a2["T1"] == "antigravity"

    # Cooling down cursor falls back to antigravity for frontend
    record_rate_limit("cursor", "try again in 10m")
    plan.tasks[0].agent = None
    a3 = assign_agents(plan, workers=["codex", "cursor", "antigravity"])
    assert a3["T2"] == "antigravity"
    assert "cursor" not in eligible_agents(candidates=["codex", "cursor", "antigravity"])


def test_parallel_execution_per_agent_mutex_failover_and_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CONDUCTOR_DATA_DIR", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    clear_stop()

    # 1. Parallel across two different named workers (T1 + T2 concurrently, then T3)
    run = create_run("Parallel app", "Build parallel tracker")
    rid = run["id"]
    plan = create_plan(rid, _parallel_plan_input())
    grant_approval(rid, "plan", plan.version, "user")

    tracker: dict[str, int] = {}
    w_a = _FakeNamedWorker("alpha", delay=0.8, tracker=tracker)
    w_b = _FakeNamedWorker("beta", delay=0.8, tracker=tracker)

    asyncio.run(
        execute_plan(
            rid,
            worker=w_a,
            workers={"alpha": w_a, "beta": w_b},
            assignment={"T1": "alpha", "T2": "beta", "T3": "alpha"},
            max_parallel=2,
        )
    )

    assert get_run(rid)["status"] == "completed"
    assert tracker["max_active"] == 2
    final_plan = get_plan(rid)
    assert all(t.status == TaskState.MERGED for t in final_plan.tasks)
    assert final_plan.tasks[0].agent == "alpha"
    assert final_plan.tasks[1].agent == "beta"
    assert verify_trace(rid)["valid"] is True

    rep = get_report(rid)
    assert "- Workers:" in rep
    assert "| Agent |" in rep
    assert "| alpha |" in rep
    assert "| beta |" in rep

    # 2. Per-agent mutex: two ready tasks assigned to SAME worker serialize on that worker
    run2 = create_run("Mutex check", "Same agent mutex")
    rid2 = run2["id"]
    p2 = create_plan(rid2, _parallel_plan_input())
    grant_approval(rid2, "plan", p2.version, "user")

    active_by_ag: dict[str, int] = {}
    max_by_ag: dict[str, int] = {}
    w_shared = _FakeNamedWorker(
        "solo_cli",
        delay=0.05,
        active_by_agent=active_by_ag,
        max_by_agent=max_by_ag,
    )
    asyncio.run(
        execute_plan(
            rid2,
            worker=w_shared,
            workers={"solo_cli": w_shared},
            assignment={"T1": "solo_cli", "T2": "solo_cli", "T3": "solo_cli"},
            max_parallel=3,
        )
    )
    assert get_run(rid2)["status"] == "completed"
    assert max_by_ag["solo_cli"] == 1

    # 3. Per-task failover on rate limit while parallel run continues cleanly
    run3 = create_run("Parallel failover", "Rate limit failover")
    rid3 = run3["id"]
    p3 = create_plan(rid3, _parallel_plan_input())
    grant_approval(rid3, "plan", p3.version, "user")
    w_rl = _FakeNamedWorker("flaky_cli", delay=0.02, rate_limit_tasks={"T1"})
    w_backup = _FakeNamedWorker("backup_cli", delay=0.02)
    asyncio.run(
        execute_plan(
            rid3,
            worker=w_rl,
            workers={"flaky_cli": w_rl, "backup_cli": w_backup},
            assignment={"T1": "flaky_cli", "T2": "backup_cli", "T3": "backup_cli"},
            max_parallel=2,
        )
    )
    assert get_run(rid3)["status"] == "completed"
    recs3 = read_records(rid3)
    assert any(r["type"] == "worker_failover" and r["data"]["to"] == "backup_cli" for r in recs3)
    assert get_plan(rid3).tasks[0].agent == "backup_cli"


def test_part2_api_endpoints(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONDUCTOR_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("CONDUCTOR_SIM_DELAY", "0.0")
    monkeypatch.chdir(tmp_path)
    clear_stop()

    with TestClient(app, headers={"X-Conductor": "1"}) as client:
        r_upd = client.patch(
            "/api/settings",
            json={"max_parallel": 2, "role_preferences": {"docs": ["mock"]}},
        )
        assert r_upd.status_code == 200
        assert r_upd.json()["max_parallel"] == 2

        run = client.post("/api/runs", json={"title": "API Part 2", "spec": "Build task tracker"}).json()
        rid = run["id"]
        plan_resp = client.post(f"/api/runs/{rid}/plan")
        assert plan_resp.status_code == 201

        prev_resp = client.post(
            f"/api/runs/{rid}/assignment-preview",
            json={"workers": ["mock"]},
        )
        assert prev_resp.status_code == 200
        assert prev_resp.json()["assignment"]["T1"] == "mock"

        pin_resp = client.put(
            f"/api/runs/{rid}/tasks/T1/agent",
            json={"agent": "mock"},
        )
        assert pin_resp.status_code == 200
        assert pin_resp.json()["agent"] == "mock"

        usage_resp = client.get("/api/usage")
        assert usage_resp.status_code == 200
        assert "agents" in usage_resp.json()
