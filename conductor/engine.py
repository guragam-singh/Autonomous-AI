"""Sequential execution engine with AI review, question loop, and failover."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable

import conductor.config as config
import conductor.llm as llm
import conductor.planner_ai as planner_ai
import conductor.policy as policy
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
from conductor.workers import Job, WorkerAdapter, WorkerResult


def _task_sort_key(task: Task) -> tuple[int, str]:
    return (int(task.id[1:]), task.id)


def _record_transition(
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


async def _cancel_execution(
    run_id: str,
    plan: Plan | None,
    active_task: Task | None,
    reason: str,
    actor: str,
    mid_attempt: bool,
) -> None:
    if (
        plan is not None
        and active_task is not None
        and active_task.status in (TaskState.RUNNING, TaskState.REVIEW)
    ):
        wt = task_worktree(run_id, active_task.id)
        if wt.exists():
            st = await git(run_id, ["status", "--porcelain"], cwd=wt)
            if st.returncode == 0 and st.stdout.strip():
                await git(run_id, ["add", "-A"], cwd=wt)
                await git(
                    run_id,
                    ["commit", "-m", f"{active_task.id} WIP (stopped)"],
                    cwd=wt,
                )

        old = transition(active_task, TaskState.PLANNED, "interrupted")
        if mid_attempt:
            active_task.attempts = max(0, active_task.attempts - 1)
        save_plan(run_id, plan)
        record_event(
            run_id,
            "task_state_changed",
            "system",
            {
                "task_id": active_task.id,
                "from": old.value,
                "to": TaskState.PLANNED.value,
                "reason": "interrupted",
                "simulated": False,
            },
        )

    if (repo_dir(run_id) / ".git").exists() and sandbox_json_path(run_id).is_file():
        await restore_integration(run_id)

    record_event(run_id, "execution_cancelled", actor, {"reason": reason})
    update_status(run_id, "stopped")


async def execute_plan(
    run_id: str,
    worker: WorkerAdapter,
    scenario: str,
    review: bool = False,
    fallbacks: Iterable[WorkerAdapter] = (),
) -> None:
    """Execute a run's plan sequentially using isolated task worktrees."""
    plan = get_plan(run_id)
    get_run(run_id)

    if not policy.is_approved(run_id, "plan", plan.version):
        record_event(
            run_id,
            "policy_violation",
            "system",
            {"rule": "plan_approval", "detail": "plan not approved"},
        )
        return

    current_asyncio_task = asyncio.current_task()
    if current_asyncio_task is not None:
        register_task(run_id, current_asyncio_task)

    fallbacks_queue = list(fallbacks)
    budget = policy.Budget(
        config.get_max_run_attempts(),
        config.get_max_run_seconds(),
    )
    active_task: Task | None = None

    try:
        update_status(run_id, "running")
        record_event(
            run_id,
            "execution_started",
            "system",
            {
                "tasks": len(plan.tasks),
                "worker": worker.name,
                "scenario": scenario,
                "fallbacks": [fb.name for fb in fallbacks_queue],
                "review": review,
            },
        )

        await ensure_sandbox(run_id, plan)

        while True:
            if get_stop_state()["stop_requested"]:
                await _cancel_execution(
                    run_id,
                    plan,
                    active_task,
                    "stop requested",
                    "user",
                    mid_attempt=False,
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
                await write_report(run_id)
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
                update_status(run_id, "failed")
                await write_report(run_id)
                return

            task = ready_tasks[0]
            active_task = task
            failure = ""
            max_attempts = config.MAX_ATTEMPTS

            while task.attempts < max_attempts:
                if get_stop_state()["stop_requested"]:
                    await _cancel_execution(
                        run_id,
                        plan,
                        active_task,
                        "stop requested",
                        "user",
                        mid_attempt=False,
                    )
                    return

                budget_exceeded = budget.check()
                if budget_exceeded is not None:
                    record_event(
                        run_id,
                        "budget_exceeded",
                        "system",
                        {"budget": budget_exceeded, **budget.snapshot()},
                    )
                    await _cancel_execution(
                        run_id,
                        plan,
                        active_task,
                        f"budget exceeded: {budget_exceeded}",
                        "system",
                        mid_attempt=False,
                    )
                    return

                task.attempts += 1
                attempt_num = task.attempts
                if task.status == TaskState.PLANNED:
                    _record_transition(
                        run_id, plan, task, TaskState.RUNNING, "started"
                    )
                elif task.status == TaskState.REVIEW:
                    _record_transition(
                        run_id,
                        plan,
                        task,
                        TaskState.RUNNING,
                        f"fix attempt {attempt_num}",
                    )
                else:
                    save_plan(run_id, plan)

                budget.record_attempt()
                record_event(
                    run_id,
                    "task_attempt_started",
                    "system",
                    {"task_id": task.id, "attempt": attempt_num},
                )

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
                )

                try:
                    w_result = await asyncio.wait_for(
                        worker.run(job),
                        timeout=worker_timeout + 30.0,
                    )
                except asyncio.TimeoutError:
                    w_result = WorkerResult("timeout", "worker timed out")

                record_event(
                    run_id,
                    "worker_finished",
                    "system",
                    {
                        "task_id": task.id,
                        "attempt": attempt_num,
                        "status": w_result.status,
                        "message": w_result.message,
                        "output_tail": w_result.output_tail,
                        "log": w_result.log,
                    },
                )
                record_event(
                    run_id,
                    "budget_status",
                    "system",
                    budget.snapshot(),
                )

                if w_result.status == "rate_limited":
                    record_event(
                        run_id,
                        "worker_rate_limited",
                        "system",
                        {
                            "worker": worker.name,
                            "task_id": task.id,
                            "attempt": attempt_num,
                            "hint": w_result.message[:200],
                        },
                    )
                    if fallbacks_queue:
                        next_worker = fallbacks_queue.pop(0)
                        record_event(
                            run_id,
                            "worker_failover",
                            "system",
                            {
                                "task_id": task.id,
                                "from": worker.name,
                                "to": next_worker.name,
                            },
                        )
                        worker = next_worker
                        task.attempts = max(0, task.attempts - 1)
                        save_plan(run_id, plan)
                        continue

                    await _cancel_execution(
                        run_id,
                        plan,
                        active_task,
                        f"worker rate limited: {worker.name}",
                        "system",
                        mid_attempt=True,
                    )
                    return

                if get_stop_state()["stop_requested"]:
                    await _cancel_execution(
                        run_id,
                        plan,
                        active_task,
                        "stop requested",
                        "user",
                        mid_attempt=True,
                    )
                    return

                if w_result.status != "ok":
                    failure = w_result.message
                    continue

                question_file = wt / ".hub" / "runtime" / f"{task.id}-question.md"
                if question_file.is_file():
                    question_text = question_file.read_text(
                        encoding="utf-8", errors="replace"
                    )[:1000]
                    question_file.unlink(missing_ok=True)
                    if task.questions >= config.MAX_QUESTIONS_PER_TASK:
                        record_event(
                            run_id,
                            "question_ignored",
                            "system",
                            {"task_id": task.id, "attempt": attempt_num},
                        )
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
                                "chars": len(question_text),
                            },
                        )
                        try:
                            answer_text, answered_by = (
                                await planner_ai.answer_question(
                                    run_id, task, question_text
                                )
                            )
                        except Exception:
                            answer_text = (
                                "No planner is available. Make the most reasonable "
                                "assumption, state it in a code comment, and continue."
                            )
                            answered_by = "fallback"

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
                    await git(
                        run_id,
                        ["checkout", "--force", expected_branch],
                        cwd=wt,
                    )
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

                now_head_res = await git(run_id, ["rev-parse", "HEAD"], cwd=wt)
                if now_head_res.stdout.strip() == base_sha:
                    failure = "worker produced no changes"
                    continue

                files = await changed_files(run_id, wt, base_sha)
                sym_paths = await symlinks(run_id, wt)
                violations = check_zone(files, task.zone) + [
                    f"symlink: {path}" for path in sym_paths
                ]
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
                        "files outside your zone were changed: "
                        + ", ".join(violations)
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
                    finding_items = [
                        f"{f.path}:{f.line} ({f.rule})" for f in findings
                    ]
                    failure = (
                        "secret-like content found (values hidden): "
                        + ", ".join(finding_items)
                    )[: config.FAILURE_CONTEXT_CHARS]
                    continue

                _record_transition(
                    run_id, plan, task, TaskState.REVIEW, "ready to merge"
                )
                if get_stop_state()["stop_requested"]:
                    await _cancel_execution(
                        run_id,
                        plan,
                        active_task,
                        "stop requested",
                        "user",
                        mid_attempt=True,
                    )
                    return

                if review:
                    diff_res = await git(
                        run_id,
                        ["diff", "--no-color", base_sha, "HEAD"],
                        cwd=wt,
                    )
                    try:
                        rev = await planner_ai.review_diff(
                            run_id, task, diff_res.stdout
                        )
                    except llm.AllKeysFailed as exc:
                        skip_reason = (
                            "no usable key"
                            if not exc.attempts
                            else "all keys failed"
                        )
                        record_event(
                            run_id,
                            "review_skipped",
                            "system",
                            {
                                "task_id": task.id,
                                "attempt": attempt_num,
                                "reason": skip_reason,
                            },
                        )
                    except (ValueError, llm.LLMError):
                        record_event(
                            run_id,
                            "review_skipped",
                            "system",
                            {
                                "task_id": task.id,
                                "attempt": attempt_num,
                                "reason": "invalid answer",
                            },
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
                                "Review found blocking problems: "
                                + "; ".join(rev["blockers"])
                            )[: config.FAILURE_CONTEXT_CHARS]
                            continue

                integ_wt = integration_worktree(run_id)
                merge_res = await git(
                    run_id,
                    [
                        "merge",
                        "--no-ff",
                        "--no-edit",
                        "-m",
                        f"Merge {task.id}",
                        f"agent/{task.id}",
                    ],
                    cwd=integ_wt,
                )
                if merge_res.timed_out or merge_res.returncode != 0:
                    abort_res = await git(
                        run_id, ["merge", "--abort"], cwd=integ_wt
                    )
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

                head_res = await git(run_id, ["rev-parse", "HEAD"], cwd=integ_wt)
                new_sha = head_res.stdout.strip()
                set_good_sha(run_id, new_sha)
                _record_transition(
                    run_id,
                    plan,
                    task,
                    TaskState.MERGED,
                    "merged and tests passed",
                )
                record_event(
                    run_id,
                    "task_merged",
                    "system",
                    {
                        "task_id": task.id,
                        "attempt": attempt_num,
                        "commit": new_sha[:8],
                    },
                )
                active_task = None
                break
            else:
                _record_transition(
                    run_id, plan, task, TaskState.FAILED, "attempts exhausted"
                )
                record_event(
                    run_id,
                    "task_failed",
                    "system",
                    {
                        "task_id": task.id,
                        "attempts": task.attempts,
                        "reason": failure[:200],
                    },
                )
                record_event(
                    run_id,
                    "execution_failed",
                    "system",
                    {
                        "reason": f"task {task.id} failed after {max_attempts} attempts"
                    },
                )
                update_status(run_id, "failed")
                await write_report(run_id)
                return

    except policy.PolicyViolation as exc:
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
        await _cancel_execution(
            run_id,
            plan,
            active_task,
            "task cancelled",
            "system",
            mid_attempt=True,
        )
        raise
    finally:
        unregister_task(run_id)
