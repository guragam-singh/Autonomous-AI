from __future__ import annotations

from pathlib import Path

from conductor.events import record_event
from conductor.gitops import git
from conductor.planner import get_plan
from conductor.runs import get_run
from conductor.sandbox import repo_dir, run_dir
from conductor.trace import read_records, utc_now_iso, validate_run_id, verify_trace


def report_path(run_id: str) -> Path:
    validate_run_id(run_id)
    return run_dir(run_id) / "report.md"


def get_report(run_id: str) -> str:
    """Return the generated Markdown report or raise LookupError if missing."""
    path = report_path(run_id)
    if not path.is_file():
        raise LookupError("No report yet")
    return path.read_text(encoding="utf-8")


async def write_report(run_id: str) -> None:
    """Generate runs/<run_id>/report.md and record a report_written event."""
    run = get_run(run_id)
    plan = get_plan(run_id)
    records = read_records(run_id)

    started_events = [r for r in records if r.get("type") == "execution_started"]
    latest_start = started_events[-1] if started_events else {}
    start_data = latest_start.get("data", {})
    worker_name = start_data.get("worker", "mock")
    scenario = start_data.get("scenario", "unknown")
    started_ts = latest_start.get("ts", "")
    finished_ts = utc_now_iso()
    result_status = run.get("status", "failed")

    log_lines: list[str] = []
    tree_lines: list[str] = []
    repo = repo_dir(run_id)
    if (repo / ".git").exists():
        log_res = await git(
            run_id,
            ["log", "--oneline", "-n", "20", "integration"],
            cwd=repo,
        )
        if log_res.returncode == 0:
            log_lines = [
                line.strip()
                for line in log_res.stdout.splitlines()
                if line.strip()
            ]

        tree_res = await git(
            run_id,
            ["ls-tree", "-r", "--name-only", "integration"],
            cwd=repo,
        )
        if tree_res.returncode == 0:
            tree_lines = [
                line.strip()
                for line in tree_res.stdout.splitlines()
                if line.strip()
                and not line.strip().startswith(".hub/")
                and line.strip() != ".hub"
            ]

    zone_failed = sum(
        1
        for r in records
        if r.get("type") == "zone_check" and r.get("data", {}).get("ok") is False
    )
    secret_failed = sum(
        1
        for r in records
        if r.get("type") == "secret_scan" and r.get("data", {}).get("ok") is False
    )
    rollbacks = sum(
        1 for r in records if r.get("type") == "merge_rolled_back"
    )
    test_events = [r for r in records if r.get("type") == "tests_finished"]
    tests_total = len(test_events)
    tests_passed = sum(
        1 for r in test_events if r.get("data", {}).get("passed") is True
    )
    tests_failed = sum(
        1 for r in test_events if r.get("data", {}).get("passed") is False
    )
    rate_limits = sum(
        1 for r in records if r.get("type") == "worker_rate_limited"
    )
    reviews_rejected = sum(
        1
        for r in records
        if r.get("type") == "review_finished"
        and r.get("data", {}).get("verdict") == "changes"
    )
    reviews_skipped = sum(
        1 for r in records if r.get("type") == "review_skipped"
    )
    questions_answered = sum(
        1 for r in records if r.get("type") == "question_answered"
    )
    worker_failovers = sum(
        1 for r in records if r.get("type") == "worker_failover"
    )
    llm_calls = [r for r in records if r.get("type") == "llm_call"]
    llm_call_count = len(llm_calls)
    llm_prompt_tokens = sum(
        v
        for r in llm_calls
        if isinstance((v := r.get("data", {}).get("prompt_tokens")), int)
        and not isinstance(v, bool)
    )
    llm_completion_tokens = sum(
        v
        for r in llm_calls
        if isinstance((v := r.get("data", {}).get("completion_tokens")), int)
        and not isinstance(v, bool)
    )
    brain_calls = [r for r in records if r.get("type") == "brain_call"]
    brain_call_count = len(brain_calls)
    brain_backends = sorted(
        {
            str(r.get("data", {}).get("backend"))
            for r in brain_calls
            if r.get("data", {}).get("backend")
        }
    )

    approval_events = [r for r in records if r.get("type") == "approval_granted"]
    budget_events = [r for r in records if r.get("type") == "budget_status"]

    workers_used_list: list[str] = []
    for cand in [
        *(t.agent for t in plan.tasks if t.agent),
        *(
            str(r.get("data", {}).get("worker"))
            for r in records
            if r.get("type") in ("execution_started", "task_attempt_started", "worker_finished")
            and r.get("data", {}).get("worker")
        ),
        *(
            str(r.get("data", {}).get("to"))
            for r in records
            if r.get("type") == "worker_failover" and r.get("data", {}).get("to")
        ),
        worker_name,
    ]:
        if cand and cand not in workers_used_list:
            workers_used_list.append(str(cand))

    verification = verify_trace(run_id)
    valid_text = "yes" if verification["valid"] else "no"

    worker_line = (
        f"- Worker: {worker_name} (scenario: {scenario})"
        if worker_name == "mock"
        else f"- Worker: {worker_name}"
    )

    lines: list[str] = [
        f"# Run report: {run['title']}",
        f"- Run: {run_id}",
        f"- Plan version: {plan.version}",
        worker_line,
        f"- Workers: {', '.join(workers_used_list) if workers_used_list else worker_name}",
        f"- Result: {result_status}",
        f"- Started: {started_ts}   Finished: {finished_ts}",
        f"- Project folder: {repo_dir(run_id)}",
        "",
        "## Tasks",
        "| ID | Title | Role | Agent | Attempts | Status |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for task in plan.tasks:
        lines.append(
            f"| {task.id} | {task.title} | {task.role} | {task.agent or worker_name} | {task.attempts} | {task.status.value} |"
        )

    lines.extend(["", "## Integration branch"])
    if log_lines:
        lines.extend(f"- {entry}" for entry in log_lines)
    else:
        lines.append("- none")

    lines.extend(["", "## Files on integration"])
    if tree_lines:
        lines.extend(f"- {entry}" for entry in tree_lines)
    else:
        lines.append("- none")

    flags_str = ", ".join(plan.flags) if plan.flags else "none"
    if budget_events:
        b = budget_events[-1].get("data", {})
        budget_str = (
            f"attempts {b.get('attempts_used', 0)}/{b.get('attempts_max', 0)}, "
            f"seconds {b.get('seconds_used', 0)}/{b.get('seconds_max', 0)}"
        )
    else:
        budget_str = "n/a"

    lines.extend(
        [
            "",
            "## Events",
            f"- zone checks failed: {zone_failed}",
            f"- secret scans failed: {secret_failed}",
            f"- merges rolled back: {rollbacks}",
            f"- test runs: {tests_total} (passed {tests_passed}, failed {tests_failed})",
            f"- worker rate limits: {rate_limits}",
            f"- reviews rejected: {reviews_rejected}",
            f"- reviews skipped: {reviews_skipped}",
            f"- questions answered: {questions_answered}",
            f"- worker failovers: {worker_failovers}",
            f"- Brain calls: {brain_call_count}"
            + (f" ({', '.join(brain_backends)})" if brain_backends else ""),
            f"- LLM calls: {llm_call_count} (prompt tokens {llm_prompt_tokens}, completion tokens {llm_completion_tokens})",
            "",
            "## Policy",
            f"- Injection scan flags: {flags_str}",
        ]
    )

    if approval_events:
        lines.append("- Approvals:")
        for ev in approval_events:
            d = ev.get("data", {})
            lines.append(
                f"  - {d.get('gate')} v{d.get('version')} by {ev.get('actor')} at {ev.get('ts')}"
            )
    else:
        lines.append("- Approvals: none")

    lines.append(f"- Budget (last status): {budget_str}")

    lines.extend(
        [
            "",
            "## Audit trail",
            f"Chain valid: {valid_text} ({verification['records']} records)",
        ]
    )

    report_path(run_id).write_bytes(("\n".join(lines) + "\n").encode("utf-8"))
    record_event(
        run_id,
        "report_written",
        "system",
        {"result": result_status},
    )
