"""Sequential and opt-in parallel execution engine with multi-agent failover and safety gates."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from dataclasses import dataclass, field
import os
import time
from typing import Literal

import conductor.adapters as adapters
import conductor.app_runner as app_runner
import conductor.brain as brain
import conductor.config as config
import conductor.llm as llm
import conductor.planner_ai as planner_ai
import conductor.policy as policy
import conductor.usage as usage_store
import conductor.workspace as workspace
from conductor.checks import (
    changed_files,
    check_zone,
    current_branch,
    run_tests,
    symlinks,
)
from conductor.events import record_event
from conductor.gitops import git
from conductor.plan import Plan, Task
from conductor.planner import get_plan, save_plan
from conductor.report import write_report
from conductor.runs import get_run, update_status
from conductor.sandbox import (
    ensure_sandbox,
    ensure_task_worktree,
    get_base_sha,
    integration_worktree,
    repo_dir,
    restore_integration,
    sandbox_json_path,
    set_good_sha,
    task_worktree,
)
from conductor.stop import get_stop_state, register_task, unregister_task
from conductor.tasks import TaskState, transition
from conductor.workers import Job, MockWorker, WorkerAdapter, WorkerResult


@dataclass
class _ExecOutcome:
    kind: Literal["merged", "failed", "stopped", "budget", "policy"]
    reason: str = ""
    actor: str = "system"


@dataclass
class _ExecContext:
    run_id: str
    plan: Plan
    scenario: str
    review: bool
    budget: policy.Budget
    worker_map: dict[str, WorkerAdapter]
    default_worker: WorkerAdapter
    shared_fallbacks: list[WorkerAdapter]
    assignment: dict[str, str]
    plan_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    worktree_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    integration_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    agent_locks: dict[str, asyncio.Lock] = field(default_factory=dict)
    abort_event: asyncio.Event = field(default_factory=asyncio.Event)


def _task_sort_key(task: Task) -> tuple[int, str]:
    return (int(task.id[1:]), task.id)


def _record_transition_unlocked(
    run_id: str,
    plan: Plan,
    task: Task,
    target: TaskState,
    reason: str,
) -> None:
    old = transition(task, target, reason)
    save_plan(run_id, plan)
    record_event(
        run_id,
        "task_state_changed",
        "system",
        {
            "task_id": task.id,
            "from": old.value,
            "to": target.value,
            "reason": reason,
            "simulated": False,
        },
    )


async def _revert_interrupted_tasks(
    run_id: str,
    plan: Plan,
    *,
    mid_attempt_ids: set[str],
) -> None:
    for task in plan.tasks:
        if task.status in (TaskState.RUNNING, TaskState.REVIEW):
            wt = task_worktree(run_id, task.id)
            if wt.exists():
                st = await git(run_id, ["status", "--porcelain"], cwd=wt)
                if st.returncode == 0 and st.stdout.strip():
                    await git(run_id, ["add", "-A"], cwd=wt)
                    await git(
                        run_id,
                        ["commit", "-m", f"{task.id} WIP (stopped)"],
                        cwd=wt,
                    )
            old = transition(task, TaskState.PLANNED, "interrupted")
            if task.id in mid_attempt_ids:
                task.attempts = max(0, task.attempts - 1)
            save_plan(run_id, plan)
            record_event(
                run_id,
                "task_state_changed",
                "system",
                {
                    "task_id": task.id,
                    "from": old.value,
                    "to": TaskState.PLANNED.value,
                    "reason": "interrupted",
                    "simulated": False,
                },
            )


async def _cancel_execution(
    run_id: str,
    plan: Plan | None,
    active_tasks: Iterable[Task],
    reason: str,
    actor: str,
    mid_attempt_ids: set[str] | None = None,
) -> None:
    ids = set(mid_attempt_ids or set())
    if plan is not None:
        if not ids:
            ids = {t.id for t in active_tasks if t.status in (TaskState.RUNNING, TaskState.REVIEW)}
        await _revert_interrupted_tasks(run_id, plan, mid_attempt_ids=ids)

    if (repo_dir(run_id) / ".git").exists() and sandbox_json_path(run_id).is_file():
        await restore_integration(run_id)

    record_event(run_id, "execution_cancelled", actor, {"reason": reason})
    update_status(run_id, "stopped")


def _select_next_fallback(
    ctx: _ExecContext,
    task: Task,
    current_worker: WorkerAdapter,
    tried_ids: set[int],
    tried_names: set[str],
    attempt_num: int,
    hint: str,
) -> WorkerAdapter | None:
    usage_store.record_rate_limit(current_worker.name, hint)
    usage_store.record_worker(current_worker.name, False)
    record_event(
        ctx.run_id,
        "worker_rate_limited",
        "system",
        {
            "worker": current_worker.name,
            "task_id": task.id,
            "attempt": attempt_num,
            "hint": hint[:200],
        },
    )

    next_worker: WorkerAdapter | None = None
    while ctx.shared_fallbacks:
        cand = ctx.shared_fallbacks.pop(0)
        if id(cand) not in tried_ids:
            next_worker = cand
            break

    if next_worker is None:
        for name, cand in ctx.worker_map.items():
            if name not in tried_names and id(cand) not in tried_ids and not usage_store.is_cooling_down(name):
                next_worker = cand
                break

    if next_worker is not None:
        tried_ids.add(id(next_worker))
        tried_names.add(next_worker.name)
        record_event(
            ctx.run_id,
            "worker_failover",
            "system",
            {
                "task_id": task.id,
                "from": current_worker.name,
                "to": next_worker.name,
            },
        )
        task.attempts = max(0, task.attempts - 1)
        task.agent = next_worker.name
        save_plan(ctx.run_id, ctx.plan)
        return next_worker

    return None


def _initial_worker_for_task(ctx: _ExecContext, task: Task) -> WorkerAdapter:
    chosen_name = ctx.assignment.get(task.id) or task.agent
    if chosen_name and chosen_name in ctx.worker_map:
        return ctx.worker_map[chosen_name]
    return ctx.default_worker


async def _run_task_lifecycle(ctx: _ExecContext, task: Task) -> _ExecOutcome:
    run_id = ctx.run_id
    plan = ctx.plan
    worker = _initial_worker_for_task(ctx, task)
    tried_ids: set[int] = {id(worker)}
    tried_names: set[str] = {worker.name}

    async with ctx.plan_lock:
        if task.agent != worker.name:
            task.agent = worker.name
            save_plan(run_id, plan)

    failure = ""
    max_attempts = config.MAX_ATTEMPTS

    while task.attempts < max_attempts:
        if ctx.abort_event.is_set() or get_stop_state()["stop_requested"]:
            return _ExecOutcome("stopped", "stop requested", "user")

        async with ctx.plan_lock:
            budget_exceeded = ctx.budget.check()
            if budget_exceeded is not None:
                record_event(
                    run_id,
                    "budget_exceeded",
                    "system",
                    {"budget": budget_exceeded, **ctx.budget.snapshot()},
                )
                return _ExecOutcome("budget", f"budget exceeded: {budget_exceeded}", "system")

            task.attempts += 1
            attempt_num = task.attempts
            task.agent = worker.name
            if task.status == TaskState.PLANNED:
                _record_transition_unlocked(run_id, plan, task, TaskState.RUNNING, "started")
            elif task.status == TaskState.REVIEW:
                _record_transition_unlocked(
                    run_id, plan, task, TaskState.RUNNING, f"fix attempt {attempt_num}"
                )
            else:
                save_plan(run_id, plan)

            ctx.budget.record_attempt()
            record_event(
                run_id,
                "task_attempt_started",
                "system",
                {
                    "task_id": task.id,
                    "attempt": attempt_num,
                    "tier": task.tier,
                    "worker": worker.name,
                },
            )

        async with ctx.worktree_lock:
            wt = await ensure_task_worktree(run_id, task.id)
            start_sha_res = await git(run_id, ["rev-parse", "HEAD"], cwd=wt)
            start_sha = start_sha_res.stdout.strip()

        contract_path = wt / ".hub" / "contracts" / f"{task.id}.md"
        worker_timeout = config.get_worker_timeout()
        job = Job(
            run_id=run_id,
            task_id=task.id,
            title=task.title,
            worktree=wt,
            contract_path=contract_path,
            attempt=attempt_num,
            failure=failure or None,
            timeout=worker_timeout,
            spec=planner_ai.get_project_context(run_id),
            zone=list(task.zone),
            tier=task.tier,
        )

        agent_lock = ctx.agent_locks.setdefault(worker.name, asyncio.Lock())
        started_t = time.monotonic()
        async with agent_lock:
            try:
                w_result = await asyncio.wait_for(
                    worker.run(job),
                    timeout=worker_timeout + 30.0,
                )
            except asyncio.TimeoutError:
                w_result = WorkerResult("timeout", "worker timed out")
        elapsed_w = time.monotonic() - started_t

        if w_result.status != "rate_limited":
            usage_store.record_worker(worker.name, w_result.status == "ok", elapsed_w)

        async with ctx.plan_lock:
            record_event(
                run_id,
                "worker_finished",
                "system",
                {
                    "task_id": task.id,
                    "attempt": attempt_num,
                    "worker": worker.name,
                    "status": w_result.status,
                    "message": w_result.message,
                    "output_tail": w_result.output_tail,
                    "log": w_result.log,
                    "tier": w_result.tier or task.tier,
                    "model": w_result.model,
                },
            )
            record_event(
                run_id,
                "budget_status",
                "system",
                ctx.budget.snapshot(),
            )

        if w_result.status == "rate_limited":
            async with ctx.plan_lock:
                next_worker = _select_next_fallback(
                    ctx,
                    task,
                    worker,
                    tried_ids,
                    tried_names,
                    attempt_num,
                    w_result.message,
                )
            if next_worker is None:
                return _ExecOutcome("stopped", f"worker rate limited: {worker.name}", "system")
            worker = next_worker
            continue

        if ctx.abort_event.is_set() or get_stop_state()["stop_requested"]:
            return _ExecOutcome("stopped", "stop requested", "user")

        if w_result.status != "ok":
            failure = w_result.message
            continue

        question_file = wt / ".hub" / "runtime" / f"{task.id}-question.md"
        if question_file.is_file():
            question_text = question_file.read_text(encoding="utf-8", errors="replace")[:1000]
            question_file.unlink(missing_ok=True)
            async with ctx.plan_lock:
                if task.questions >= config.MAX_QUESTIONS_PER_TASK:
                    record_event(
                        run_id,
                        "question_ignored",
                        "system",
                        {"task_id": task.id, "attempt": attempt_num},
                    )
                    q_answered = False
                else:
                    task.questions += 1
                    save_plan(run_id, plan)
                    record_event(
                        run_id,
                        "question_asked",
                        "system",
                        {
                            "task_id": task.id,
                            "attempt": attempt_num,
                            "worker": worker.name,
                            "chars": len(question_text),
                        },
                    )
                    q_answered = True
            if q_answered:
                try:
                    answer_text, answered_by = await planner_ai.answer_question(
                        run_id, task, question_text
                    )
                except Exception:
                    answer_text = (
                        "No planner is available. Make the most reasonable "
                        "assumption, state it in a code comment, and continue."
                    )
                    answered_by = "fallback"
                async with ctx.plan_lock:
                    record_event(
                        run_id,
                        "question_answered",
                        "system",
                        {
                            "task_id": task.id,
                            "answered_by": answered_by,
                            "chars": len(answer_text),
                        },
                    )
                    failure = (
                        f"Your question was: {question_text[:500]}\n"
                        f"Answer from the project lead: {answer_text}"
                    )
                    task.attempts = max(0, task.attempts - 1)
                    save_plan(run_id, plan)
                continue

        branch = await current_branch(run_id, wt)
        expected_branch = f"agent/{task.id}"
        base_sha = get_base_sha(run_id, task.id)
        if branch != expected_branch:
            await git(run_id, ["checkout", "--force", expected_branch], cwd=wt)
            await git(run_id, ["reset", "--hard", base_sha], cwd=wt)
            await git(run_id, ["clean", "-fd"], cwd=wt)
            record_event(
                run_id,
                "zone_check",
                "system",
                {
                    "task_id": task.id,
                    "attempt": attempt_num,
                    "ok": False,
                    "files_changed": 0,
                    "violations": [f"branch changed: {branch[:100]}"],
                },
            )
            failure = "worker switched branches"
            continue

        await git(run_id, ["add", "-A"], cwd=wt)
        st_res = await git(run_id, ["status", "--porcelain"], cwd=wt)
        if st_res.stdout.strip():
            commit_res = await git(
                run_id,
                ["commit", "-m", f"{task.id} attempt {attempt_num}"],
                cwd=wt,
            )
            if commit_res.returncode != 0:
                failure = f"git commit failed: {commit_res.output[:200]}"
                continue

        now_head = (await git(run_id, ["rev-parse", "HEAD"], cwd=wt)).stdout.strip()
        if now_head == start_sha:
            rl_hint = adapters._find_rate_limit_line(w_result.output_tail)
            if rl_hint is not None:
                async with ctx.plan_lock:
                    next_worker = _select_next_fallback(
                        ctx,
                        task,
                        worker,
                        tried_ids,
                        tried_names,
                        attempt_num,
                        rl_hint,
                    )
                if next_worker is None:
                    return _ExecOutcome("stopped", f"worker rate limited: {worker.name}", "system")
                worker = next_worker
                continue

        if now_head == base_sha:
            failure = "worker produced no changes"
            continue

        files = await changed_files(run_id, wt, base_sha)
        sym_paths = await symlinks(run_id, wt)
        violations = check_zone(files, task.zone) + [f"symlink: {path}" for path in sym_paths]
        zone_ok = len(violations) == 0

        record_event(
            run_id,
            "zone_check",
            "system",
            {
                "task_id": task.id,
                "attempt": attempt_num,
                "ok": zone_ok,
                "files_changed": len(files),
                "violations": [v[:200] for v in violations[:20]],
            },
        )
        if not zone_ok:
            await git(run_id, ["reset", "--hard", base_sha], cwd=wt)
            await git(run_id, ["clean", "-fd"], cwd=wt)
            failure = (
                "files outside your zone were changed: " + ", ".join(violations)
            )[: config.FAILURE_CONTEXT_CHARS]
            continue

        findings = await policy.scan_task_diff(run_id, wt, base_sha)
        record_event(
            run_id,
            "secret_scan",
            "system",
            {
                "task_id": task.id,
                "attempt": attempt_num,
                "ok": len(findings) == 0,
                "findings": [
                    {"path": f.path, "line": f.line, "rule": f.rule}
                    for f in findings[:10]
                ],
            },
        )
        if findings:
            await git(run_id, ["reset", "--hard", base_sha], cwd=wt)
            await git(run_id, ["clean", "-fd"], cwd=wt)
            finding_items = [f"{f.path}:{f.line} ({f.rule})" for f in findings]
            failure = (
                "secret-like content found (values hidden): " + ", ".join(finding_items)
            )[: config.FAILURE_CONTEXT_CHARS]
            continue

        async with ctx.plan_lock:
            _record_transition_unlocked(run_id, plan, task, TaskState.REVIEW, "ready to merge")

        if ctx.abort_event.is_set() or get_stop_state()["stop_requested"]:
            return _ExecOutcome("stopped", "stop requested", "user")

        if ctx.review:
            diff_res = await git(run_id, ["diff", "--no-color", base_sha, "HEAD"], cwd=wt)
            try:
                rev = await planner_ai.review_diff(run_id, task, diff_res.stdout)
            except (brain.BrainUnavailable, brain.BrainFailure, llm.AllKeysFailed) as exc:
                skip_reason = (
                    "no usable brain"
                    if isinstance(exc, brain.BrainUnavailable) or not exc.attempts
                    else "all brain backends failed"
                )
                record_event(
                    run_id,
                    "review_skipped",
                    "system",
                    {"task_id": task.id, "attempt": attempt_num, "reason": skip_reason},
                )
            except (ValueError, llm.LLMError):
                record_event(
                    run_id,
                    "review_skipped",
                    "system",
                    {"task_id": task.id, "attempt": attempt_num, "reason": "invalid answer"},
                )
            else:
                record_event(
                    run_id,
                    "review_finished",
                    "system",
                    {
                        "task_id": task.id,
                        "attempt": attempt_num,
                        "verdict": rev["verdict"],
                        "blockers": len(rev["blockers"]),
                        "minors": len(rev["minors"]),
                        "model": rev["model"],
                    },
                )
                if rev["verdict"] == "changes":
                    failure = (
                        "Review found blocking problems: " + "; ".join(rev["blockers"])
                    )[: config.FAILURE_CONTEXT_CHARS]
                    continue

        async with ctx.integration_lock:
            if ctx.abort_event.is_set() or get_stop_state()["stop_requested"]:
                return _ExecOutcome("stopped", "stop requested", "user")

            integ_wt = integration_worktree(run_id)
            merge_res = await git(
                run_id,
                ["merge", "--no-ff", "--no-edit", "-m", f"Merge {task.id}", f"agent/{task.id}"],
                cwd=integ_wt,
            )
            if merge_res.timed_out or merge_res.returncode != 0:
                abort_res = await git(run_id, ["merge", "--abort"], cwd=integ_wt)
                if abort_res.returncode != 0:
                    await restore_integration(run_id)
                record_event(
                    run_id,
                    "merge_failed",
                    "system",
                    {
                        "task_id": task.id,
                        "attempt": attempt_num,
                        "message": merge_res.output[:200],
                    },
                )
                failure = "merge conflict or merge error"
                continue

            test_res = await run_tests(run_id, integ_wt)
            record_event(
                run_id,
                "tests_finished",
                "system",
                {
                    "task_id": task.id,
                    "attempt": attempt_num,
                    "passed": test_res.passed,
                    "exit_code": test_res.exit_code,
                    "summary": test_res.summary,
                    "output_tail": test_res.output_tail,
                },
            )
            if not test_res.passed:
                await restore_integration(run_id)
                record_event(
                    run_id,
                    "merge_rolled_back",
                    "system",
                    {"task_id": task.id, "attempt": attempt_num},
                )
                failure = test_res.output_tail[: config.FAILURE_CONTEXT_CHARS]
                continue

            new_sha = (await git(run_id, ["rev-parse", "HEAD"], cwd=integ_wt)).stdout.strip()
            set_good_sha(run_id, new_sha)
            async with ctx.plan_lock:
                _record_transition_unlocked(
                    run_id, plan, task, TaskState.MERGED, "merged and tests passed"
                )
                record_event(
                    run_id,
                    "task_merged",
                    "system",
                    {
                        "task_id": task.id,
                        "attempt": attempt_num,
                        "worker": worker.name,
                        "commit": new_sha[:8],
                    },
                )
            return _ExecOutcome("merged")

    async with ctx.plan_lock:
        _record_transition_unlocked(run_id, plan, task, TaskState.FAILED, "attempts exhausted")
        record_event(
            run_id,
            "task_failed",
            "system",
            {
                "task_id": task.id,
                "attempts": task.attempts,
                "worker": worker.name,
                "reason": failure[:200],
            },
        )
    return _ExecOutcome(
        "failed", f"task {task.id} failed after {max_attempts} attempts"
    )


async def execute_plan(
    run_id: str,
    worker: WorkerAdapter | None = None,
    scenario: str = "clean",
    review: bool = False,
    fallbacks: Iterable[WorkerAdapter] = (),
    max_seconds: float | None = None,
    workers: dict[str, WorkerAdapter] | None = None,
    assignment: dict[str, str] | None = None,
    max_parallel: int = 1,
) -> None:
    """Execute a run's plan sequentially or up to max_parallel concurrent task lanes."""
    plan = get_plan(run_id)
    get_run(run_id)

    try:
        workspace.check_usable(run_id)
    except workspace.WorkspaceError as exc:
        record_event(
            run_id,
            "policy_violation",
            "system",
            {"rule": "workspace", "detail": str(exc)[:200]},
        )
        return

    if not policy.is_approved(run_id, "plan", plan.version):
        record_event(
            run_id,
            "policy_violation",
            "system",
            {"rule": "plan_approval", "detail": "plan not approved"},
        )
        return

    fallbacks_queue = list(fallbacks)
    worker_map: dict[str, WorkerAdapter] = {}
    if workers:
        for k, w in workers.items():
            worker_map[str(k)] = w
    if worker is not None:
        worker_map.setdefault(worker.name, worker)
    for fb in fallbacks_queue:
        worker_map.setdefault(fb.name, fb)

    if worker is not None:
        default_worker = worker
    elif worker_map:
        default_worker = next(iter(worker_map.values()))
    else:
        default_worker = MockWorker(scenario)
        worker_map[default_worker.name] = default_worker

    effective_parallel = max(1, min(int(max_parallel), 4))

    current_asyncio_task = asyncio.current_task()
    if current_asyncio_task is not None:
        register_task(run_id, current_asyncio_task)

    budget = policy.Budget(
        config.get_max_run_attempts(),
        max_seconds if max_seconds is not None else config.get_max_run_seconds(),
    )
    ctx = _ExecContext(
        run_id=run_id,
        plan=plan,
        scenario=scenario,
        review=review,
        budget=budget,
        worker_map=worker_map,
        default_worker=default_worker,
        shared_fallbacks=fallbacks_queue,
        assignment=dict(assignment or {}),
    )
    in_flight: dict[str, asyncio.Task[_ExecOutcome]] = {}

    async def _abort_remaining() -> set[str]:
        ctx.abort_event.set()
        pending = [t for t in in_flight.values() if not t.done()]
        for p in pending:
            p.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        in_flight.clear()
        return {
            t.id
            for t in plan.tasks
            if t.status in (TaskState.RUNNING, TaskState.REVIEW)
        }

    try:
        update_status(run_id, "running")
        record_event(
            run_id,
            "execution_started",
            "system",
            {
                "tasks": len(plan.tasks),
                "worker": default_worker.name,
                "workers": sorted(worker_map.keys()),
                "scenario": scenario,
                "fallbacks": [fb.name for fb in fallbacks_queue],
                "review": review,
                "max_parallel": effective_parallel,
            },
        )

        await ensure_sandbox(run_id, plan)

        while True:
            if get_stop_state()["stop_requested"]:
                active_ids = await _abort_remaining()
                await _cancel_execution(
                    run_id,
                    plan,
                    [],
                    "stop requested",
                    "user",
                    mid_attempt_ids=active_ids,
                )
                return

            planned_tasks = [t for t in plan.tasks if t.status == TaskState.PLANNED]
            if not planned_tasks and not in_flight:
                merged_count = sum(1 for t in plan.tasks if t.status == TaskState.MERGED)
                record_event(
                    run_id,
                    "execution_finished",
                    "system",
                    {"merged": merged_count},
                )
                update_status(run_id, "completed")
                await write_report(run_id)
                if (
                    os.environ.get("CONDUCTOR_TESTING") != "1"
                    and default_worker.name != "mock"
                ):
                    try:
                        await app_runner.launch_project_app(run_id, open_browser=True)
                    except Exception as exc:
                        record_event(
                            run_id,
                            "app_launch_failed",
                            "system",
                            {"error": str(exc)[:200]},
                        )
                return

            merged_ids = {t.id for t in plan.tasks if t.status == TaskState.MERGED}
            ready_tasks = sorted(
                (
                    t
                    for t in planned_tasks
                    if t.id not in in_flight and all(dep in merged_ids for dep in t.depends_on)
                ),
                key=_task_sort_key,
            )

            if not ready_tasks and not in_flight:
                record_event(
                    run_id,
                    "execution_failed",
                    "system",
                    {"reason": "no ready tasks"},
                )
                update_status(run_id, "failed")
                await write_report(run_id)
                return

            slots = effective_parallel - len(in_flight)
            for t in ready_tasks[: max(0, slots)]:
                in_flight[t.id] = asyncio.create_task(_run_task_lifecycle(ctx, t))

            done, _ = await asyncio.wait(
                list(in_flight.values()),
                return_when=asyncio.FIRST_COMPLETED,
            )

            finished_outcomes: list[_ExecOutcome] = []
            for d_task in done:
                finished_id = next(
                    (tid for tid, at in in_flight.items() if at is d_task),
                    None,
                )
                if finished_id is not None:
                    in_flight.pop(finished_id, None)
                finished_outcomes.append(d_task.result())

            for outcome in finished_outcomes:
                if outcome.kind == "merged":
                    continue
                active_ids = await _abort_remaining()
                if outcome.kind in ("stopped", "budget"):
                    await _cancel_execution(
                        run_id,
                        plan,
                        [],
                        outcome.reason,
                        outcome.actor,
                        mid_attempt_ids=active_ids,
                    )
                    return
                if outcome.kind == "failed":
                    await _revert_interrupted_tasks(run_id, plan, mid_attempt_ids=active_ids)
                    record_event(
                        run_id,
                        "execution_failed",
                        "system",
                        {"reason": outcome.reason},
                    )
                    update_status(run_id, "failed")
                    await write_report(run_id)
                    return

    except policy.PolicyViolation as exc:
        active_ids = await _abort_remaining()
        await _revert_interrupted_tasks(run_id, plan, mid_attempt_ids=active_ids)
        record_event(
            run_id,
            "execution_failed",
            "system",
            {"reason": f"policy violation: {exc.rule}"},
        )
        update_status(run_id, "failed")
        await write_report(run_id)
        return
    except asyncio.CancelledError:
        active_ids = await _abort_remaining()
        await _cancel_execution(
            run_id,
            plan,
            [],
            "task cancelled",
            "system",
            mid_attempt_ids=active_ids,
        )
        raise
    finally:
        unregister_task(run_id)
