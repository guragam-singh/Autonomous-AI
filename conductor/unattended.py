"""Unattended execution, trace export, and human-friendly trace replay."""

from __future__ import annotations

import asyncio
import json
import signal
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, TextIO

import conductor.adapters as adapters
import conductor.brain as brain
from conductor.engine import execute_plan
from conductor.events import subscribe, unsubscribe
from conductor.events_text import describe_event
from conductor.plan import Plan
from conductor.planner import PlanRejected, get_plan
from conductor.planner_ai import PlannerError, chat_turn, generate_plan
from conductor.policy import (
    PolicyViolation,
    grant_approval,
    scan_text_for_secrets,
    scan_untrusted_text,
)
from conductor.redact import redact, shorten_home
from conductor.report import get_report, report_path
from conductor.runs import create_run, get_run, write_json_atomic
from conductor.sandbox import ReleaseFailed, release_to_main, run_dir
from conductor.settings import load_settings
from conductor.stop import get_stop_state, request_stop
from conductor.trace import read_records, utc_now_iso, validate_run_id, verify_trace
from conductor.workers import MockWorker, WorkerAdapter
from conductor.workspace import WorkspaceError


class ExportBlockedError(RuntimeError):
    """Raised when exported trace files contain unredacted secret patterns."""

    def __init__(self, findings: list[tuple[str, str]]) -> None:
        self.findings = findings
        summary = ", ".join(f"{name}:{rule}" for name, rule in findings[:6])
        super().__init__(f"Export refused due to secret scan match: {summary}")


class TraceIntegrityError(RuntimeError):
    """Raised when a run trace fails hash-chain verification."""


def _parse_iso_seconds(ts: str) -> float | None:
    if not ts:
        return None
    try:
        normalized = ts[:-1] + "+00:00" if ts.endswith("Z") else ts
        return datetime.fromisoformat(normalized).timestamp()
    except ValueError:
        return None


def _short_clock(ts: str) -> str:
    if "T" in ts:
        time_part = ts.split("T", 1)[1].rstrip("Z")
        return time_part.split(".", 1)[0][:8]
    return "--:--:--"


def format_replay_line(record: dict[str, Any]) -> str:
    """Format one trace record into a concise readable console line."""
    seq = record.get("seq", "?")
    clock = _short_clock(str(record.get("ts") or ""))
    severity, title, detail = describe_event(record)
    tag = severity.upper().ljust(4)
    if detail:
        return f"[#{seq} {clock}] {tag} {title} — {detail}"
    return f"[#{seq} {clock}] {tag} {title}"


def export_trace(run_id: str, out_dir: Path | None = None) -> dict[str, Any]:
    """Export redacted trace, plan, report, and summary into `<out_dir>/<run_id>/`.

    Runs policy secret checks across every output file before writing anything.
    Raises ExportBlockedError (exit 4) if any secret pattern matches.
    """
    validate_run_id(run_id)
    run = get_run(run_id)
    verification = verify_trace(run_id)
    if not verification.get("valid"):
        raise TraceIntegrityError(
            f"Trace verification failed: {verification.get('error') or 'invalid chain'}"
        )

    records = read_records(run_id)
    trace_lines = [
        json.dumps(shorten_home(rec), ensure_ascii=False)
        for rec in records
    ]
    trace_text = ("\n".join(trace_lines) + "\n") if trace_lines else ""

    plan: Plan | None = None
    try:
        plan = get_plan(run_id)
        plan_payload: Any = shorten_home(plan.model_dump(mode="json"))
    except LookupError:
        plan_payload = None
    plan_text = json.dumps(plan_payload, indent=2, ensure_ascii=False) + "\n"

    try:
        report_text = str(shorten_home(get_report(run_id)))
    except FileNotFoundError:
        report_text = "# Report not generated\n"

    agents_used = sorted(
        {
            str(r["data"].get("worker"))
            for r in records
            if isinstance(r.get("data"), dict) and r["data"].get("worker")
        }
    )
    tasks = plan.tasks if plan is not None else []
    summary_payload = shorten_home(
        {
            "run_id": run_id,
            "title": run.get("title"),
            "status": run.get("status"),
            "created_at": run.get("created_at"),
            "project_dir": run.get("project_dir") or run.get("parent_dir"),
            "agents_used": agents_used,
            "tasks_total": len(tasks),
            "tasks_merged": sum(1 for t in tasks if t.status.value == "merged"),
            "tasks_failed": sum(1 for t in tasks if t.status.value == "failed"),
            "trace_records": verification.get("records", len(records)),
            "trace_valid": bool(verification.get("valid")),
            "exported_at": utc_now_iso(),
        }
    )
    summary_text = json.dumps(summary_payload, indent=2, ensure_ascii=False) + "\n"

    bundle: dict[str, str] = {
        "trace.jsonl": trace_text,
        "plan.json": plan_text,
        "report.md": report_text,
        "summary.json": summary_text,
    }

    findings: list[tuple[str, str]] = []
    for fname, content in bundle.items():
        for rule in scan_text_for_secrets(content):
            findings.append((fname, rule))
    if findings:
        raise ExportBlockedError(findings)

    base_dir = out_dir if out_dir is not None else (Path.cwd() / "traces")
    dest_dir = base_dir / run_id
    dest_dir.mkdir(parents=True, exist_ok=True)
    for fname, content in bundle.items():
        target = dest_dir / fname
        tmp = dest_dir / f".{fname}.tmp"
        tmp.write_text(content, encoding="utf-8")
        tmp.replace(target)

    return {
        "run_id": run_id,
        "path": str(dest_dir),
        "files": list(bundle.keys()),
        "records": len(records),
    }


def replay_run(
    run_id: str,
    *,
    speed: float = 1.0,
    from_seq: int = 1,
    stream: TextIO | None = None,
) -> int:
    """Replay a verified run trace line-by-line to a text stream."""
    out = stream if stream is not None else sys.stdout
    try:
        validate_run_id(run_id)
        get_run(run_id)
    except (ValueError, LookupError) as exc:
        print(f"FAIL {exc}", file=out)
        return 1

    verification = verify_trace(run_id)
    if not verification.get("valid"):
        print(f"FAIL Trace verification failed: {verification.get('error')}", file=out)
        return 1

    records = [r for r in read_records(run_id) if int(r.get("seq", 0)) >= from_seq]
    prev_ts: float | None = None
    for rec in records:
        cur_ts = _parse_iso_seconds(str(rec.get("ts") or ""))
        if speed > 0 and prev_ts is not None and cur_ts is not None:
            delay = min(max(0.0, (cur_ts - prev_ts) / speed), 2.0)
            if delay > 0:
                time.sleep(delay)
        prev_ts = cur_ts
        print(format_replay_line(rec), file=out, flush=True)
    return 0


def _derive_title(spec_text: str, spec_path: Path, explicit: str | None) -> str:
    if explicit and explicit.strip():
        return explicit.strip()[:100]
    for line in spec_text.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            heading = stripped.lstrip("#").strip()
            if heading:
                return heading[:100]
    return spec_path.stem[:100] or "Unattended Run"


def _scan_plan_for_injections(plan: Plan) -> list[str]:
    flags = list(plan.flags)
    fields: list[str] = []
    for task in plan.tasks:
        fields.extend(
            [
                task.title,
                task.role,
                *task.zone,
                *task.definition_of_done,
            ]
        )
    for text in fields:
        if text:
            for rule in scan_untrusted_text(text):
                if rule not in flags:
                    flags.append(rule)
    return sorted(set(flags))


def _select_worker(worker_name: str | None, use_mock: bool) -> WorkerAdapter:
    if use_mock:
        return MockWorker("clean")
    if worker_name:
        if worker_name == "mock":
            return MockWorker("clean")
        spec = adapters.get_spec(worker_name)
        if spec is None:
            raise ValueError(f"Unknown worker {worker_name!r}")
        if adapters.find_executable(spec.executable) is None:
            raise ValueError(
                f"Worker {worker_name!r} executable {spec.executable!r} not found on PATH"
            )
        return adapters.get_worker(worker_name, scenario="clean")

    settings = load_settings()
    tests = settings.get("agent_tests") or {}
    for candidate in adapters.all_specs():
        info = tests.get(candidate)
        if isinstance(info, dict) and info.get("ok"):
            spec = adapters.get_spec(candidate)
            if spec and adapters.find_executable(spec.executable) is not None:
                return adapters.get_worker(candidate, scenario="clean")
    for candidate, spec in adapters.all_specs().items():
        if adapters.find_executable(spec.executable) is not None:
            return adapters.get_worker(candidate, scenario="clean")
    raise ValueError(
        "No runnable coding-agent CLI found on PATH. Pass --worker NAME or --mock."
    )


def _check_safety_records(records: list[dict[str, Any]]) -> list[str]:
    issues: list[str] = []
    for rec in records:
        etype = rec.get("type")
        data = rec.get("data") if isinstance(rec.get("data"), dict) else {}
        if etype == "policy_violation":
            issues.append(f"policy:{data.get('rule', 'violation')}")
        elif etype == "secret_scan" and (
            data.get("ok") is False or data.get("passed") is False
        ):
            issues.append("secret_scan_failed")
        elif etype == "injection_scan" and (data.get("flags") or data.get("flagged")):
            flags = data.get("flags") or ["flagged"]
            issues.append("injection:" + ",".join(map(str, flags)))
    return issues


async def _run_unattended_async(
    spec_path: Path,
    *,
    parent_dir: Path | None = None,
    worker_name: str | None = None,
    use_mock: bool = False,
    budget_seconds: float | None = None,
    release: bool = False,
    export_dir: Path | None = None,
    title: str | None = None,
    stream: TextIO | None = None,
) -> int:
    out = stream if stream is not None else sys.stdout

    if not spec_path.is_file():
        print(f"ERROR Spec file not found: {spec_path}", file=out)
        return 1

    spec_text = spec_path.read_text(encoding="utf-8")
    if not spec_text.strip():
        print(f"ERROR Spec file is empty: {spec_path}", file=out)
        return 1

    if len(spec_text) > 20000:
        spec_text = spec_text[:20000]

    if get_stop_state().get("stop_requested"):
        print("STOPPED Global stop flag is active; run 'conductor resume' first.", file=out)
        return 3

    spec_flags = scan_untrusted_text(spec_text)
    if spec_flags:
        print(
            f"SAFETY REFUSAL Injection patterns detected in spec: {', '.join(spec_flags)}",
            file=out,
        )
        return 4

    try:
        worker = _select_worker(worker_name, use_mock)
    except ValueError as exc:
        print(f"ERROR {exc}", file=out)
        return 1

    if budget_seconds is not None and budget_seconds <= 0:
        print("BUDGET EXHAUSTED --budget must be positive", file=out)
        return 2

    run_title = _derive_title(spec_text, spec_path, title)
    try:
        run = create_run(
            run_title,
            spec_text,
            parent_dir=str(parent_dir) if parent_dir is not None else None,
        )
    except (ValueError, WorkspaceError) as exc:
        print(f"ERROR Could not create run: {exc}", file=out)
        return 1

    run_id = run["id"]
    scenario = "clean"
    print(f"Run {run_id}: {run_title} (worker={worker.name})", file=out, flush=True)

    brain_ctx = brain.override("mock") if use_mock else brain.override(None)
    sigint_fired = False
    prev_sigint: Any = None
    in_main_thread = True
    try:
        def _sigint_handler(_signum: int, _frame: Any) -> None:
            nonlocal sigint_fired
            sigint_fired = True
            request_stop("Ctrl+C (SIGINT)")

        try:
            prev_sigint = signal.getsignal(signal.SIGINT)
            signal.signal(signal.SIGINT, _sigint_handler)
        except ValueError:
            in_main_thread = False

        with brain_ctx:
            try:
                await chat_turn(run_id, spec_text)
                plan = await generate_plan(run_id)
            except (PlannerError, PlanRejected, PolicyViolation, ValueError) as exc:
                print(f"ERROR Planning failed: {exc}", file=out)
                return 4 if isinstance(exc, PolicyViolation) else 1

            plan_flags = _scan_plan_for_injections(plan)
            safety_pre = _check_safety_records(read_records(run_id))
            if plan_flags or safety_pre:
                print(
                    f"SAFETY REFUSAL Auto-approval blocked: {', '.join(plan_flags or safety_pre)}",
                    file=out,
                )
                return 4

            grant_approval(run_id, "plan", plan.version, "policy")
            print(
                f"Plan v{plan.version} approved ({len(plan.tasks)} tasks). Executing...",
                file=out,
                flush=True,
            )

            queue = subscribe(run_id)
            stop_watcher = asyncio.Event()

            async def _watch_events() -> None:
                try:
                    while not stop_watcher.is_set() or not queue.empty():
                        try:
                            rec = await asyncio.wait_for(queue.get(), timeout=0.1)
                            if rec.get("type") in {
                                "execution_started",
                                "task_attempt_started",
                                "zone_check",
                                "secret_scan",
                                "tests_finished",
                                "task_merged",
                                "task_failed",
                                "budget_exceeded",
                                "policy_violation",
                                "execution_finished",
                                "execution_failed",
                                "execution_cancelled",
                                "release_done",
                            }:
                                print("  " + format_replay_line(rec), file=out, flush=True)
                        except asyncio.TimeoutError:
                            continue
                finally:
                    unsubscribe(run_id, queue)

            watcher = asyncio.create_task(_watch_events())
            try:
                await execute_plan(
                    run_id,
                    worker,
                    scenario,
                    review=(not use_mock),
                    max_seconds=budget_seconds,
                )
            finally:
                stop_watcher.set()
                await watcher

        records = read_records(run_id)
        safety_issues = _check_safety_records(records)
        if safety_issues:
            print(
                f"SAFETY REFUSAL Safety finding during run: {', '.join(safety_issues)}",
                file=out,
            )
            return 4

        final_run = get_run(run_id)
        if sigint_fired or any(r.get("type") == "stop_requested" for r in records):
            print(f"STOPPED Run {run_id} halted cleanly.", file=out)
            return 3

        if any(r.get("type") == "budget_exceeded" for r in records):
            print(f"BUDGET EXHAUSTED Run {run_id} exceeded budget.", file=out)
            return 2

        if final_run.get("status") == "stopped":
            print(f"STOPPED Run {run_id} halted cleanly.", file=out)
            return 3

        if final_run.get("status") != "completed":
            print(
                f"FAILED Run {run_id} finished with status={final_run.get('status')}",
                file=out,
            )
            return 1

        trace_check = verify_trace(run_id)
        if not trace_check.get("valid"):
            print(
                f"FAILED Trace integrity error: {trace_check.get('error')}",
                file=out,
            )
            return 1

        if release:
            if not report_path(run_id).is_file():
                print("SAFETY REFUSAL Cannot release without report.md", file=out)
                return 4
            grant_approval(run_id, "release", plan.version, "policy")
            try:
                sha = await release_to_main(run_id)
                print(f"Released integration to main at {sha}", file=out)
            except (PolicyViolation, ReleaseFailed) as exc:
                print(f"ERROR Release failed: {exc}", file=out)
                return 4 if isinstance(exc, PolicyViolation) else 1

        if export_dir is not None:
            try:
                exp = export_trace(run_id, export_dir)
                print(f"Exported trace bundle to {exp['path']}", file=out)
            except ExportBlockedError as exc:
                print(f"SAFETY REFUSAL {exc}", file=out)
                return 4

        final_plan = get_plan(run_id)
        merged = sum(1 for t in final_plan.tasks if t.status.value == "merged")
        print(
            f"DONE run={run_id} merged={merged}/{len(final_plan.tasks)} "
            f"trace=OK ({trace_check.get('records')} records) report={report_path(run_id)}",
            file=out,
        )
        return 0
    finally:
        if in_main_thread and prev_sigint is not None:
            try:
                signal.signal(signal.SIGINT, prev_sigint)
            except Exception:
                pass


def run_unattended(
    spec_file: Path,
    *,
    parent_dir: Path | None = None,
    worker_name: str | None = None,
    use_mock: bool = False,
    budget_seconds: float | None = None,
    release: bool = False,
    export_dir: Path | None = None,
    title: str | None = None,
    stream: TextIO | None = None,
) -> int:
    """Synchronous CLI wrapper around unattended run execution."""
    return asyncio.run(
        _run_unattended_async(
            spec_file,
            parent_dir=parent_dir,
            worker_name=worker_name,
            use_mock=use_mock,
            budget_seconds=budget_seconds,
            release=release,
            export_dir=export_dir,
            title=title,
            stream=stream,
        )
    )
