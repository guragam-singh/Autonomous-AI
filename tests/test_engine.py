from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import conductor.config as config
import conductor.policy as policy
from conductor.adapters import CliWorker, clear_agent_cache
from conductor.config import get_runs_dir
from conductor.engine import execute_plan
from conductor.keys import add_key, reset_state
from conductor.plan import PlanInput, TaskInput
from conductor.planner import create_plan, get_plan
from conductor.policy import PolicyViolation, grant_approval
from conductor.report import get_report, report_path
from conductor.runs import create_run, get_run
from conductor.sandbox import (
    get_good_sha,
    integration_worktree,
    repo_dir,
    sandbox_json_path,
    worktrees_dir,
)
from conductor.stop import clear_stop, request_stop
from conductor.tasks import TaskState
from conductor.trace import read_records, verify_trace
from conductor.workers import Job, MockWorker, WorkerResult, write_worktree_file
from tests.fake_llm import FakeLLM, configure_fake_providers
from tests.helpers import fake_spec

requires_git = pytest.mark.skipif(
    shutil.which("git") is None,
    reason="git not installed",
)


@pytest.fixture(autouse=True)
def _env_setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONDUCTOR_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("CONDUCTOR_SIM_DELAY", "0.01")
    monkeypatch.setattr("conductor.adapters.AGENT_SPECS", {})
    clear_stop()
    clear_agent_cache()
    reset_state()
    yield
    clear_stop()
    clear_agent_cache()
    reset_state()


class AlwaysBuggyWorker:
    name: str = "mock"

    async def run(self, job: Job) -> WorkerResult:
        await MockWorker("test_failure").run(
            Job(
                run_id=job.run_id,
                task_id=job.task_id,
                title=job.title,
                worktree=job.worktree,
                contract_path=job.contract_path,
                attempt=1,
                failure=job.failure,
                timeout=job.timeout,
            )
        )
        return WorkerResult("ok", "wrote buggy attempt")


class RateLimitedWorker:
    name: str = "mock"

    async def run(self, job: Job) -> WorkerResult:
        return WorkerResult("rate_limited", "429 too many requests")


@requires_git
def test_engine_clean_run_and_main_protection() -> None:
    run = create_run("Clean demo", "Build task tracker")
    run_id = run["id"]
    plan = create_plan(run_id, None)
    grant_approval(run_id, "plan", plan.version, "user")

    asyncio.run(execute_plan(run_id, MockWorker("clean"), "clean"))

    final_run = get_run(run_id)
    assert final_run["status"] == "completed"
    final_plan = get_plan(run_id)
    assert all(t.status == TaskState.MERGED for t in final_plan.tasks)

    repo = repo_dir(run_id)
    integ_files = subprocess.check_output(
        ["git", "ls-tree", "-r", "--name-only", "integration"],
        cwd=repo,
        text=True,
    ).splitlines()
    assert "api/tasks.py" in integ_files
    assert "web/index.html" in integ_files
    assert "docs/README.md" in integ_files

    main_files = subprocess.check_output(
        ["git", "ls-tree", "-r", "--name-only", "main"],
        cwd=repo,
        text=True,
    ).splitlines()
    assert "api/tasks.py" not in main_files
    assert "web/index.html" not in main_files
    assert "docs/README.md" not in main_files

    main_commits = subprocess.check_output(
        ["git", "log", "--oneline", "main"],
        cwd=repo,
        text=True,
    ).splitlines()
    assert len(main_commits) == 1
    assert "Conductor: initial sandbox" in main_commits[0]

    assert report_path(run_id).is_file()
    report_text = get_report(run_id)
    assert "Result: completed" in report_text
    assert verify_trace(run_id)["valid"] is True

    records = read_records(run_id)
    t1_merged_seq = next(
        r["seq"]
        for r in records
        if r["type"] == "task_merged" and r["data"]["task_id"] == "T1"
    )
    t2_attempt_seq = next(
        r["seq"]
        for r in records
        if r["type"] == "task_attempt_started" and r["data"]["task_id"] == "T2"
    )
    assert t1_merged_seq < t2_attempt_seq


def test_engine_requires_plan_approval() -> None:
    run = create_run("Unapproved", "Spec")
    run_id = run["id"]
    create_plan(run_id, None)

    asyncio.run(execute_plan(run_id, MockWorker("clean"), "clean"))
    assert get_run(run_id)["status"] == "planned"
    violations = [
        r for r in read_records(run_id) if r["type"] == "policy_violation"
    ]
    assert len(violations) == 1
    assert violations[0]["data"]["rule"] == "plan_approval"


@requires_git
def test_engine_test_failure_recovers_on_second_attempt() -> None:
    run = create_run("Test failure demo", "Fix bug on retry")
    run_id = run["id"]
    plan = create_plan(run_id, None)
    grant_approval(run_id, "plan", plan.version, "user")

    asyncio.run(execute_plan(run_id, MockWorker("test_failure"), "test_failure"))

    assert get_run(run_id)["status"] == "completed"
    plan = get_plan(run_id)
    t1 = next(t for t in plan.tasks if t.id == "T1")
    assert t1.attempts == 2

    records = read_records(run_id)
    types = [
        (r["type"], r["data"].get("passed"))
        for r in records
        if r["type"] in ("tests_finished", "merge_rolled_back")
    ]
    assert ("tests_finished", False) in types
    assert ("merge_rolled_back", None) in types
    assert ("tests_finished", True) in types
    idx_fail = types.index(("tests_finished", False))
    idx_rollback = types.index(("merge_rolled_back", None))
    idx_pass = types.index(("tests_finished", True))
    assert idx_fail < idx_rollback < idx_pass

    integ = integration_worktree(run_id)
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-c", "pytest.ini"],
        cwd=integ,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0


@requires_git
def test_engine_scope_violation_recovers_on_second_attempt() -> None:
    run = create_run("Scope violation demo", "Enforce file zones")
    run_id = run["id"]
    plan = create_plan(run_id, None)
    grant_approval(run_id, "plan", plan.version, "user")

    asyncio.run(
        execute_plan(run_id, MockWorker("scope_violation"), "scope_violation")
    )

    assert get_run(run_id)["status"] == "completed"
    plan = get_plan(run_id)
    t2 = next(t for t in plan.tasks if t.id == "T2")
    assert t2.attempts == 2

    records = read_records(run_id)
    zone_events = [
        r["data"]
        for r in records
        if r["type"] == "zone_check" and r["data"]["task_id"] == "T2"
    ]
    assert zone_events[0]["ok"] is False
    assert "api/tasks.py" in zone_events[0]["violations"]
    assert zone_events[1]["ok"] is True

    integ_api = (integration_worktree(run_id) / "api" / "tasks.py").read_text(
        encoding="utf-8"
    )
    assert "# modified by T2" not in integ_api


@requires_git
def test_engine_secret_leak_blocked_and_recovers() -> None:
    run = create_run("Secret leak demo", "Detect leaked secret")
    run_id = run["id"]
    plan = create_plan(run_id, None)
    grant_approval(run_id, "plan", plan.version, "user")

    asyncio.run(execute_plan(run_id, MockWorker("secret_leak"), "secret_leak"))

    assert get_run(run_id)["status"] == "completed"
    t1 = next(t for t in get_plan(run_id).tasks if t.id == "T1")
    assert t1.attempts == 2

    records = read_records(run_id)
    secret_events = [r["data"] for r in records if r["type"] == "secret_scan"]
    assert secret_events[0]["ok"] is False
    assert secret_events[0]["findings"][0]["rule"] == "google_api_key"
    assert secret_events[1]["ok"] is True

    assert not (integration_worktree(run_id) / "api" / "config.py").exists()
    fake_key = "AI" + "za" + "S" + "y" + "D" + "x" * 32
    trace_raw = (get_runs_dir() / run_id / "trace.jsonl").read_text(
        encoding="utf-8"
    )
    assert fake_key not in trace_raw


@requires_git
def test_engine_budget_exceeded_stops_and_resumes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CONDUCTOR_MAX_RUN_ATTEMPTS", "2")
    run = create_run("Budget demo", "Stop at 2 attempts")
    run_id = run["id"]
    plan = create_plan(run_id, None)
    grant_approval(run_id, "plan", plan.version, "user")

    asyncio.run(execute_plan(run_id, MockWorker("test_failure"), "test_failure"))

    assert get_run(run_id)["status"] == "stopped"
    by_id = {t.id: t for t in get_plan(run_id).tasks}
    assert by_id["T1"].status == TaskState.MERGED
    assert by_id["T2"].status == TaskState.PLANNED
    assert by_id["T2"].attempts == 0
    assert by_id["T3"].status == TaskState.PLANNED
    assert any(r["type"] == "budget_exceeded" for r in read_records(run_id))

    monkeypatch.delenv("CONDUCTOR_MAX_RUN_ATTEMPTS", raising=False)
    asyncio.run(execute_plan(run_id, MockWorker("clean"), "clean"))
    assert get_run(run_id)["status"] == "completed"


@requires_git
def test_engine_rate_limit_cancels_cleanly() -> None:
    run = create_run("Rate limit demo", "Handle 429")
    run_id = run["id"]
    plan = create_plan(run_id, None)
    grant_approval(run_id, "plan", plan.version, "user")

    asyncio.run(execute_plan(run_id, RateLimitedWorker(), "clean"))

    assert get_run(run_id)["status"] == "stopped"
    t1 = next(t for t in get_plan(run_id).tasks if t.id == "T1")
    assert t1.status == TaskState.PLANNED
    assert t1.attempts == 0
    assert all(t.status != TaskState.FAILED for t in get_plan(run_id).tasks)
    types = [r["type"] for r in read_records(run_id)]
    assert "worker_rate_limited" in types
    assert "execution_cancelled" in types


@requires_git
def test_engine_cli_worker_end_to_end(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_MODE", "write")
    monkeypatch.setenv("FAKE_SCENARIO", "clean")

    run = create_run("CLI worker demo", "Build with fake CLI")
    run_id = run["id"]
    plan = create_plan(run_id, None)
    grant_approval(run_id, "plan", plan.version, "user")

    asyncio.run(execute_plan(run_id, CliWorker(fake_spec()), "clean"))

    assert get_run(run_id)["status"] == "completed"
    integ_files = subprocess.check_output(
        ["git", "ls-tree", "-r", "--name-only", "integration"],
        cwd=repo_dir(run_id),
        text=True,
    ).splitlines()
    assert "api/tasks.py" in integ_files
    assert "web/index.html" in integ_files
    assert "docs/README.md" in integ_files
    assert (get_runs_dir() / run_id / "logs" / "T1-attempt1.log").is_file()


@requires_git
def test_engine_policy_violation_fails_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = create_run("Policy fail demo", "Trigger policy violation")
    run_id = run["id"]
    plan = create_plan(run_id, None)
    grant_approval(run_id, "plan", plan.version, "user")

    def boom(*_args, **_kwargs) -> None:
        raise PolicyViolation("git_denied_command", "blocked in test")

    monkeypatch.setattr(policy, "check_git", boom)
    asyncio.run(execute_plan(run_id, MockWorker("clean"), "clean"))

    assert get_run(run_id)["status"] == "failed"
    types = [r["type"] for r in read_records(run_id)]
    assert "policy_violation" in types
    assert "execution_failed" in types


@requires_git
def test_engine_attempt_exhaustion_fails_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(config, "MAX_ATTEMPTS", 2)
    run = create_run("Exhaustion demo", "Fail after max attempts")
    run_id = run["id"]
    plan = create_plan(run_id, None)
    grant_approval(run_id, "plan", plan.version, "user")

    asyncio.run(execute_plan(run_id, AlwaysBuggyWorker(), "test_failure"))

    assert get_run(run_id)["status"] == "failed"
    plan = get_plan(run_id)
    by_id = {t.id: t for t in plan.tasks}
    assert by_id["T1"].status == TaskState.FAILED
    assert by_id["T1"].attempts == 2
    assert by_id["T2"].status == TaskState.PLANNED
    assert by_id["T3"].status == TaskState.PLANNED

    records = read_records(run_id)
    assert any(r["type"] == "execution_failed" for r in records)
    assert "Result: failed" in get_report(run_id)


@requires_git
def test_engine_stop_mid_run_and_resume(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CONDUCTOR_SIM_DELAY", "0.3")
    run = create_run("Stop mid-run", "Stop safely")
    run_id = run["id"]
    plan = create_plan(run_id, None)
    grant_approval(run_id, "plan", plan.version, "user")

    async def _run_and_stop() -> None:
        task = asyncio.create_task(
            execute_plan(run_id, MockWorker("clean"), "clean")
        )
        await asyncio.sleep(0.1)
        request_stop("test")
        await task

    asyncio.run(_run_and_stop())

    assert get_run(run_id)["status"] == "stopped"
    plan = get_plan(run_id)
    assert all(t.status == TaskState.PLANNED for t in plan.tasks)
    assert not any(t.status == TaskState.MERGED for t in plan.tasks)

    integ_head = subprocess.check_output(
        ["git", "rev-parse", "HEAD"],
        cwd=integration_worktree(run_id),
        text=True,
    ).strip()
    assert integ_head == get_good_sha(run_id)
    assert verify_trace(run_id)["valid"] is True

    clear_stop()
    monkeypatch.setenv("CONDUCTOR_SIM_DELAY", "0.01")
    asyncio.run(execute_plan(run_id, MockWorker("clean"), "clean"))

    assert get_run(run_id)["status"] == "completed"
    assert all(t.status == TaskState.MERGED for t in get_plan(run_id).tasks)
    assert verify_trace(run_id)["valid"] is True


@requires_git
def test_replan_clears_sandbox_and_report() -> None:
    run = create_run("Replan demo", "Replan cleans up")
    run_id = run["id"]
    plan = create_plan(run_id, None)
    grant_approval(run_id, "plan", plan.version, "user")

    asyncio.run(execute_plan(run_id, MockWorker("clean"), "clean"))
    assert repo_dir(run_id).exists()
    assert report_path(run_id).is_file()

    new_plan = create_plan(run_id, None)
    assert new_plan.version == 2
    assert get_run(run_id)["status"] == "planned"
    assert not repo_dir(run_id).exists()
    assert not worktrees_dir(run_id).exists()
    assert not sandbox_json_path(run_id).exists()
    assert not report_path(run_id).exists()


@requires_git
def test_engine_ask_question_fallback_and_with_llm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # No keys -> fallback answer
    run = create_run("Question fallback", "Spec")
    run_id = run["id"]
    plan = create_plan(run_id, None)
    grant_approval(run_id, "plan", plan.version, "user")

    asyncio.run(execute_plan(run_id, MockWorker("ask_question"), "ask_question"))
    assert get_run(run_id)["status"] == "completed"
    t1 = next(t for t in get_plan(run_id).tasks if t.id == "T1")
    assert t1.attempts == 1
    assert t1.questions == 1
    records = read_records(run_id)
    q_ans = next(r for r in records if r["type"] == "question_answered")
    assert q_ans["data"]["answered_by"] == "fallback"
    assert not (integration_worktree(run_id) / ".hub" / "runtime" / "T1-question.md").exists()

    # With FakeLLM configured
    with FakeLLM() as fake:
        configure_fake_providers(monkeypatch, fake.url)
        add_key("gemini", "good-0001")
        fake.set_responder(lambda _m, _msgs: "Target Python 3.12.")

        run2 = create_run("Question LLM", "Spec")
        run_id2 = run2["id"]
        plan2 = create_plan(run_id2, None)
        grant_approval(run_id2, "plan", plan2.version, "user")
        asyncio.run(execute_plan(run_id2, MockWorker("ask_question"), "ask_question"))

        assert get_run(run_id2)["status"] == "completed"
        q_ans2 = next(
            r for r in read_records(run_id2) if r["type"] == "question_answered"
        )
        assert q_ans2["data"]["answered_by"].startswith("gemini/")


class AlwaysAskingWorker:
    name: str = "mock"

    async def run(self, job: Job) -> WorkerResult:
        await MockWorker("clean").run(job)
        write_worktree_file(
            job.worktree,
            f".hub/runtime/{job.task_id}-question.md",
            "Question again?\n",
        )
        return WorkerResult("ok", "wrote files and question")


@requires_git
def test_engine_question_cap_ignores_third_question() -> None:
    run = create_run("Question cap", "Spec")
    run_id = run["id"]
    plan = create_plan(run_id, None)
    grant_approval(run_id, "plan", plan.version, "user")

    asyncio.run(execute_plan(run_id, AlwaysAskingWorker(), "clean"))
    assert get_run(run_id)["status"] == "completed"
    t1 = next(t for t in get_plan(run_id).tasks if t.id == "T1")
    assert t1.attempts == 1
    assert t1.questions == 2
    assert any(r["type"] == "question_ignored" for r in read_records(run_id))


@requires_git
def test_engine_rate_limit_failover_and_without_fallback() -> None:
    # With fallback
    run = create_run("Failover run", "Spec")
    run_id = run["id"]
    plan = create_plan(run_id, None)
    grant_approval(run_id, "plan", plan.version, "user")

    asyncio.run(
        execute_plan(
            run_id,
            MockWorker("rate_limit"),
            "rate_limit",
            fallbacks=[MockWorker("clean")],
        )
    )
    assert get_run(run_id)["status"] == "completed"
    t1 = next(t for t in get_plan(run_id).tasks if t.id == "T1")
    assert t1.attempts == 1
    failovers = [
        r for r in read_records(run_id) if r["type"] == "worker_failover"
    ]
    assert len(failovers) == 1
    assert failovers[0]["data"]["from"] == "mock"
    assert failovers[0]["data"]["to"] == "mock"

    # Without fallback -> stopped, attempts 0
    run2 = create_run("No fallback", "Spec")
    run_id2 = run2["id"]
    plan2 = create_plan(run_id2, None)
    grant_approval(run_id2, "plan", plan2.version, "user")

    asyncio.run(execute_plan(run_id2, MockWorker("rate_limit"), "rate_limit"))
    assert get_run(run_id2)["status"] == "stopped"
    t1_2 = next(t for t in get_plan(run_id2).tasks if t.id == "T1")
    assert t1_2.status == TaskState.PLANNED
    assert t1_2.attempts == 0


@requires_git
def test_engine_ai_review_paths_and_report_lines(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Blocker on first review then approve
    with FakeLLM() as fake:
        configure_fake_providers(monkeypatch, fake.url)
        add_key("gemini", "good-0001")
        calls = {"n": 0}

        def rev_responder(_m, _msgs):
            calls["n"] += 1
            if calls["n"] == 1:
                return json.dumps(
                    {
                        "verdict": "changes",
                        "issues": [{"severity": "blocker", "text": "Fix bug"}],
                    }
                )
            return json.dumps({"verdict": "approve", "issues": []})

        fake.set_responder(rev_responder)
        run1 = create_run("Review reject then ok", "Spec")
        rid1 = run1["id"]
        p1 = create_plan(rid1, None)
        grant_approval(rid1, "plan", p1.version, "user")
        asyncio.run(execute_plan(rid1, MockWorker("clean"), "clean", review=True))

        assert get_run(rid1)["status"] == "completed"
        t1 = next(t for t in get_plan(rid1).tasks if t.id == "T1")
        assert t1.attempts == 2
        t1_reviews = [
            r
            for r in read_records(rid1)
            if r["type"] == "review_finished" and r["data"]["task_id"] == "T1"
        ]
        assert len(t1_reviews) == 2

        report_txt = get_report(rid1)
        assert "- reviews rejected: 1" in report_txt
        assert "- reviews skipped: 0" in report_txt
        assert "- questions answered: 0" in report_txt
        assert "- worker failovers: 0" in report_txt
        assert "- LLM calls:" in report_txt

        # 2. Approve every time -> attempts == 1
        fake.set_responder(
            lambda _m, _msgs: json.dumps({"verdict": "approve", "issues": []})
        )
        run2 = create_run("Review approve", "Spec")
        rid2 = run2["id"]
        p2 = create_plan(rid2, None)
        grant_approval(rid2, "plan", p2.version, "user")
        asyncio.run(execute_plan(rid2, MockWorker("clean"), "clean", review=True))
        assert next(t for t in get_plan(rid2).tasks if t.id == "T1").attempts == 1

        # 3. Invalid JSON from reviewer -> review_skipped
        fake.set_responder(lambda _m, _msgs: "not json")
        run3 = create_run("Review invalid json", "Spec")
        rid3 = run3["id"]
        p3 = create_plan(rid3, None)
        grant_approval(rid3, "plan", p3.version, "user")
        asyncio.run(execute_plan(rid3, MockWorker("clean"), "clean", review=True))
        assert get_run(rid3)["status"] == "completed"
        assert any(r["type"] == "review_skipped" for r in read_records(rid3))

    # 4. No keys -> review_skipped for each task
    reset_state()
    run4 = create_run("Review no keys", "Spec")
    rid4 = run4["id"]
    p4 = create_plan(rid4, None)
    grant_approval(rid4, "plan", p4.version, "user")
    asyncio.run(execute_plan(rid4, MockWorker("clean"), "clean", review=True))
    assert get_run(rid4)["status"] == "completed"
    skips = [r for r in read_records(rid4) if r["type"] == "review_skipped"]
    assert len(skips) == 3


@requires_git
def test_engine_generated_plan_with_generic_mock_files() -> None:
    run = create_run("Custom zones", "Spec")
    run_id = run["id"]
    plan = create_plan(
        run_id,
        PlanInput(
            tasks=[
                TaskInput(
                    id="T1",
                    title="Backend",
                    role="backend",
                    depends_on=[],
                    zone=["backend/"],
                    definition_of_done=["Backend done"],
                ),
                TaskInput(
                    id="T2",
                    title="Frontend",
                    role="frontend",
                    depends_on=["T1"],
                    zone=["frontend/"],
                    definition_of_done=["Frontend done"],
                ),
            ]
        ),
    )
    grant_approval(run_id, "plan", plan.version, "user")
    asyncio.run(execute_plan(run_id, MockWorker("clean"), "clean"))
    assert get_run(run_id)["status"] == "completed"
    integ = integration_worktree(run_id)
    assert (integ / "backend" / "mock_T1.txt").is_file()
    assert (integ / "frontend" / "mock_T2.txt").is_file()


@requires_git
def test_engine_exit_zero_rate_limit_triggers_failover(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = fake_spec(name="fake")
    monkeypatch.setattr("conductor.adapters.AGENT_SPECS", {"fake": spec})
    monkeypatch.setenv("FAKE_MODE", "rate_limit_zero")

    run = create_run("Exit 0 rate limit", "Build demo app")
    run_id = run["id"]
    plan = create_plan(run_id, None)
    grant_approval(run_id, "plan", plan.version, "user")

    asyncio.run(
        execute_plan(
            run_id,
            CliWorker(spec),
            "clean",
            fallbacks=[MockWorker("clean")],
        )
    )
    assert get_run(run_id)["status"] == "completed"
    records = read_records(run_id)
    assert any(r["type"] == "worker_rate_limited" for r in records)
    assert any(r["type"] == "worker_failover" for r in records)
    attempt_events = [r for r in records if r["type"] == "task_attempt_started"]
    assert all("tier" in r["data"] for r in attempt_events)
    finished_events = [r for r in records if r["type"] == "worker_finished"]
    assert all("tier" in r["data"] and "model" in r["data"] for r in finished_events)
