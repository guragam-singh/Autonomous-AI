"""Human-friendly descriptions for Conductor trace events."""

from __future__ import annotations

from typing import Any

from conductor.redact import redact

EVENT_TYPES: set[str] = {
    "run_created",
    "workspace_set",
    "run_interrupted",
    "chat_message",
    "injection_scan",
    "plan_generated",
    "plan_created",
    "plan_extended",
    "plan_rejected",
    "approval_granted",
    "agent_assigned",
    "execution_started",
    "sandbox_ready",
    "task_attempt_started",
    "task_state_changed",
    "worker_finished",
    "worker_rate_limited",
    "worker_failover",
    "question_asked",
    "question_answered",
    "question_ignored",
    "zone_check",
    "secret_scan",
    "review_finished",
    "review_skipped",
    "merge_failed",
    "tests_finished",
    "merge_rolled_back",
    "task_merged",
    "task_failed",
    "budget_status",
    "budget_exceeded",
    "policy_violation",
    "execution_finished",
    "execution_failed",
    "execution_cancelled",
    "stop_requested",
    "report_written",
    "release_done",
    "app_launched",
    "app_launch_failed",
    "brain_call",
    "llm_call",
    "llm_failover",
}


def describe_event(record: dict[str, Any]) -> tuple[str, str, str]:
    """Translate a trace record into (severity, short_title, detail).

    Severity is one of: 'info', 'ok', 'warn', 'bad'.
    All text outputs are passed through redact().
    """
    etype = str(record.get("type", "event"))
    actor = str(record.get("actor", "system"))
    raw_data = record.get("data")
    data: dict[str, Any] = raw_data if isinstance(raw_data, dict) else {}

    task_id = data.get("task_id")
    task_prefix = f"{task_id}: " if task_id else ""
    worker_name = data.get("worker") or data.get("agent")
    worker_suffix = f" ({worker_name})" if worker_name else ""

    severity = "info"
    title = etype.replace("_", " ").title()
    detail = ""

    if etype == "run_created":
        severity = "info"
        title = "Run created"
        detail = str(data.get("title") or "")
    elif etype == "workspace_set":
        severity = "info"
        title = "Project folder set"
        detail = str(data.get("project_dir") or data.get("parent_dir") or "")
    elif etype == "run_interrupted":
        severity = "warn"
        title = "Previous run interrupted"
        detail = str(data.get("reason") or "server restarted")
    elif etype == "chat_message":
        severity = "info"
        role = str(data.get("role") or actor)
        title = "User message" if role == "user" else "Planner reply"
        detail = str(data.get("content") or data.get("preview") or "")[:160]
    elif etype == "injection_scan":
        flags = data.get("flags") or data.get("matched") or []
        if flags:
            severity = "bad"
            title = "Prompt injection flagged"
            detail = f"{data.get('source', 'input')}: {', '.join(map(str, flags))}"
        else:
            severity = "ok"
            title = "Injection scan clean"
            detail = str(data.get("source") or "input")
    elif etype == "plan_generated":
        severity = "ok"
        title = "AI plan generated"
        detail = f"v{data.get('version', 1)} with {data.get('task_count', '?')} task(s)"
    elif etype == "plan_created":
        severity = "ok"
        title = "Plan saved"
        tids = data.get("task_ids") or []
        detail = f"v{data.get('version', 1)}: {', '.join(map(str, tids))}" if tids else f"v{data.get('version', 1)}"
    elif etype == "plan_extended":
        severity = "info"
        title = "Plan extended"
        added = data.get("added") or []
        detail = f"Added {', '.join(map(str, added))}" if added else f"v{data.get('version', '')}"
    elif etype == "plan_rejected":
        severity = "bad"
        title = "Plan rejected"
        errs = data.get("errors") or []
        detail = "; ".join(map(str, errs))[:200]
    elif etype == "approval_granted":
        severity = "ok"
        gate = data.get("gate", "plan")
        title = f"{str(gate).capitalize()} approved"
        detail = f"v{data.get('version', 1)} by {actor}"
    elif etype == "agent_assigned":
        severity = "info"
        title = "Agents assigned"
        detail = str(data.get("assignments") or "")
    elif etype == "execution_started":
        severity = "info"
        title = "Execution started"
        detail = f"{data.get('tasks', '?')} task(s){worker_suffix}"
    elif etype == "sandbox_ready":
        severity = "ok"
        title = "Git sandbox ready"
        detail = str(data.get("repo_dir") or "integration branch prepared")
    elif etype == "task_attempt_started":
        severity = "info"
        title = f"{task_prefix}Attempt #{data.get('attempt', '?')} started{worker_suffix}"
        detail = f"tier={data.get('tier', 'standard')}"
    elif etype == "task_state_changed":
        to_state = str(data.get("to") or "")
        severity = "ok" if to_state == "merged" else ("bad" if to_state == "failed" else "info")
        title = f"{task_prefix}State -> {to_state}"
        detail = str(data.get("reason") or "")
    elif etype == "worker_finished":
        w_status = str(data.get("status") or "")
        severity = "ok" if w_status == "ok" else "warn"
        title = f"{task_prefix}Worker finished ({w_status}){worker_suffix}"
        detail = str(data.get("note") or data.get("summary") or "")
    elif etype == "worker_rate_limited":
        severity = "warn"
        title = f"{task_prefix}Worker rate limited{worker_suffix}"
        detail = str(data.get("reason") or "Usage quota reached")
    elif etype == "worker_failover":
        severity = "warn"
        title = f"{task_prefix}Worker failover"
        detail = f"{data.get('from', '?')} -> {data.get('to', '?')}"
    elif etype == "question_asked":
        severity = "info"
        title = f"{task_prefix}Worker asked a question{worker_suffix}"
        detail = str(data.get("question") or "")[:180]
    elif etype == "question_answered":
        severity = "ok"
        title = f"{task_prefix}Brain answered worker"
        detail = str(data.get("answer") or "")[:180]
    elif etype == "question_ignored":
        severity = "warn"
        title = f"{task_prefix}Question ignored"
        detail = str(data.get("reason") or "")
    elif etype == "zone_check":
        passed = bool(data.get("ok") if "ok" in data else data.get("passed", False))
        severity = "ok" if passed else "bad"
        title = f"{task_prefix}File-zone check {'passed' if passed else 'blocked'}"
        outside = data.get("violations") or data.get("outside") or []
        detail = f"outside zone: {', '.join(map(str, outside))}" if outside else f"{data.get('files_changed', data.get('changed_count', len(data.get('files', []))))} file(s) in zone"
    elif etype == "secret_scan":
        passed = bool(data.get("ok") if "ok" in data else data.get("passed", False))
        severity = "ok" if passed else "bad"
        title = f"{task_prefix}Secret scan {'clean' if passed else 'blocked'}"
        findings = data.get("findings") or []
        detail = f"{len(findings)} finding(s)" if findings else "No secret patterns detected"
    elif etype == "review_finished":
        verdict = str(data.get("verdict") or "")
        severity = "ok" if verdict == "approve" else "warn"
        title = f"{task_prefix}AI review: {verdict or 'done'}"
        issues = data.get("issues") or []
        detail = "; ".join(map(str, issues))[:180] if issues else "Diff approved"
    elif etype == "review_skipped":
        severity = "info"
        title = f"{task_prefix}AI review skipped"
        detail = str(data.get("reason") or "")
    elif etype == "merge_failed":
        severity = "bad"
        title = f"{task_prefix}Merge into integration failed"
        detail = str(data.get("reason") or "")
    elif etype == "tests_finished":
        passed = bool(data.get("passed", False))
        severity = "ok" if passed else "warn"
        title = f"{task_prefix}Tests {'passed' if passed else 'failed'}"
        detail = f"exit={data.get('returncode', '?')}"
    elif etype == "merge_rolled_back":
        severity = "warn"
        title = f"{task_prefix}Integration rolled back"
        detail = str(data.get("reason") or "tests failed")
    elif etype == "task_merged":
        severity = "ok"
        title = f"{task_prefix}Task merged{worker_suffix}"
        detail = str(data.get("sha") or "")[:12]
    elif etype == "task_failed":
        severity = "bad"
        title = f"{task_prefix}Task failed{worker_suffix}"
        detail = str(data.get("reason") or "")
    elif etype == "budget_status":
        severity = "info"
        title = "Budget update"
        detail = f"attempts {data.get('attempts_used', '?')}/{data.get('attempts_max', '?')}, {data.get('seconds_used', '?')}s/{data.get('seconds_max', '?')}s"
    elif etype == "budget_exceeded":
        severity = "bad"
        title = "Budget limit reached"
        detail = str(data.get("kind") or "budget exhausted")
    elif etype == "policy_violation":
        severity = "bad"
        title = f"Safety policy blocked: {data.get('rule', 'policy')}"
        detail = str(data.get("detail") or data.get("args") or "")
    elif etype == "execution_finished":
        severity = "ok"
        title = "Execution complete"
        detail = f"{data.get('merged', 0)}/{data.get('total', '?')} task(s) merged"
    elif etype == "execution_failed":
        severity = "bad"
        title = "Execution failed"
        detail = str(data.get("reason") or "")
    elif etype == "execution_cancelled":
        severity = "warn"
        title = "Execution stopped"
        detail = str(data.get("reason") or "stop requested")
    elif etype == "stop_requested":
        severity = "warn"
        title = "Global Stop activated"
        detail = str(data.get("reason") or "")
    elif etype == "report_written":
        severity = "ok"
        title = "Report generated"
        detail = str(data.get("path") or "report.md")
    elif etype == "release_done":
        severity = "ok"
        title = "Released to main"
        detail = f"commit {data.get('commit', '')}"
    elif etype == "app_launched":
        severity = "ok"
        title = "Built app launched"
        detail = str(data.get("url") or "")
    elif etype == "app_launch_failed":
        severity = "warn"
        title = "Auto-launch skipped"
        detail = str(data.get("error") or "")
    elif etype == "brain_call":
        severity = "info"
        title = f"Brain call ({data.get('purpose', 'ask')})"
        detail = f"{data.get('backend', '')} model={data.get('model', '')}"
    elif etype == "llm_call":
        severity = "info"
        title = f"LLM call ({data.get('provider', '')})"
        detail = f"status={data.get('status', '')} model={data.get('model', '')}"
    elif etype == "llm_failover":
        severity = "warn"
        title = "API key failover"
        detail = f"{data.get('from', '')} -> {data.get('to', '')}"
    else:
        detail = ", ".join(f"{k}={v}" for k, v in list(data.items())[:4])

    return severity, str(redact(title)), str(redact(detail))
