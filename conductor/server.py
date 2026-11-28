from __future__ import annotations

import asyncio
import json
import shutil
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

from fastapi import Body, FastAPI, HTTPException, Request, Response, status
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, field_validator

import conductor.keys as keys
import conductor.llm as llm
import conductor.planner_ai as planner_ai
from conductor import __version__
from conductor.adapters import AGENT_SPECS, detect_agents, get_worker
from conductor.engine import execute_plan
from conductor.events import record_event, subscribe, unsubscribe
from conductor.llm import AllKeysFailed
from conductor.planner import PlanRejected, RunBusy, create_plan, get_plan, save_plan
from conductor.planner_ai import PlannerBusy, PlannerError, PlannerNotReady
from conductor.policy import PolicyViolation, grant_approval, is_approved
from conductor.report import get_report
from conductor.runs import create_run, get_run, list_runs, update_status
from conductor.sandbox import (
    AlreadyReleased,
    ReleaseFailed,
    release_to_main,
    repo_dir,
    restore_integration,
    sandbox_json_path,
)
from conductor.stop import (
    cancel_all,
    clear_stop,
    get_running_tasks,
    get_stop_state,
    register_task,
    request_stop,
    running_run_ids,
)
from conductor.tasks import TaskState, transition
from conductor.trace import read_records, verify_trace

WEB_DIR = Path(__file__).resolve().parent / "web"


class CreateRunRequest(BaseModel):
    title: str
    spec: str

    @field_validator("title")
    @classmethod
    def validate_title(cls, value: str) -> str:
        cleaned = value.strip()
        if not (1 <= len(cleaned) <= 100):
            raise ValueError("title must be 1 to 100 characters after strip")
        return value

    @field_validator("spec")
    @classmethod
    def validate_spec(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("spec must not be empty")
        if len(value) > 20000:
            raise ValueError("spec must be at most 20000 characters")
        return value


class StopRequest(BaseModel):
    reason: str = Field(default="Stop button", max_length=200)


class ExecuteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scenario: Literal[
        "clean",
        "test_failure",
        "scope_violation",
        "secret_leak",
        "ask_question",
        "rate_limit",
    ] = "clean"
    worker: str = "mock"
    auto_approve: bool = False
    review: bool = False
    fallback_workers: list[str] = Field(default_factory=list)

    @field_validator("worker")
    @classmethod
    def validate_worker(cls, value: str) -> str:
        if value != "mock" and value not in AGENT_SPECS:
            raise ValueError(f"Unknown worker: {value!r}")
        return value

    @field_validator("fallback_workers")
    @classmethod
    def validate_fallbacks(cls, values: list[str]) -> list[str]:
        seen: set[str] = set()
        for name in values:
            if name != "mock" and name not in AGENT_SPECS:
                raise ValueError(f"Unknown fallback worker: {name!r}")
            if name in seen:
                raise ValueError(f"Duplicate fallback worker: {name!r}")
            seen.add(name)
        return values


class ApproveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    gate: Literal["plan", "release"]


class AddKeyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: str
    key: str
    label: str = ""
    model: str = ""


class ChatMessageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str


class GeneratePlanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    force: bool = False


class ExtendPlanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request: str


@asynccontextmanager
async def lifespan(_app: FastAPI):
    for run in list_runs():
        if run.get("status") == "running":
            run_id = run["id"]
            update_status(run_id, "stopped")
            record_event(
                run_id,
                "run_interrupted",
                "system",
                {"reason": "server restarted"},
            )
            try:
                plan = get_plan(run_id)
            except LookupError:
                plan = None
            if plan is not None:
                changed = False
                for task in plan.tasks:
                    if task.status in (TaskState.RUNNING, TaskState.REVIEW):
                        old_state = transition(
                            task, TaskState.PLANNED, "server restarted"
                        )
                        task.attempts = max(0, task.attempts - 1)
                        record_event(
                            run_id,
                            "task_state_changed",
                            "system",
                            {
                                "task_id": task.id,
                                "from": old_state.value,
                                "to": TaskState.PLANNED.value,
                                "reason": "server restarted",
                                "simulated": False,
                            },
                        )
                        changed = True
                if changed:
                    save_plan(run_id, plan)
            if (repo_dir(run_id) / ".git").exists() and sandbox_json_path(
                run_id
            ).is_file():
                try:
                    await restore_integration(run_id)
                except Exception:
                    pass
    yield
    tasks = get_running_tasks()
    if tasks:
        cancel_all()
        await asyncio.gather(*tasks, return_exceptions=True)


app = FastAPI(title="Conductor", version=__version__, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")


def _get_run_or_404(run_id: str) -> dict[str, Any]:
    try:
        return get_run(run_id)
    except (ValueError, LookupError) as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Run not found",
        ) from exc


@app.get("/")
def index() -> FileResponse:
    return FileResponse(WEB_DIR / "index.html")


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok", "version": __version__}


@app.get("/api/status")
def api_status() -> dict[str, Any]:
    return get_stop_state()


@app.get("/api/agents")
async def api_agents() -> list[dict[str, Any]]:
    return await detect_agents()


@app.get("/api/keys")
def api_list_keys() -> list[dict[str, Any]]:
    return [keys.public_view(entry) for entry in keys.load_entries()]


@app.post("/api/keys", status_code=status.HTTP_201_CREATED)
def api_add_key(payload: AddKeyRequest) -> dict[str, Any]:
    try:
        entry = keys.add_key(
            payload.provider,
            payload.key,
            payload.label,
            payload.model,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
    return keys.public_view(entry)


@app.post("/api/keys/{key_id}/test")
async def api_test_key(key_id: str) -> dict[str, Any]:
    try:
        keys.get_entry(key_id)
    except (ValueError, LookupError) as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Key not found",
        ) from exc
    return await llm.test_key(key_id)


@app.delete("/api/keys/{key_id}", status_code=status.HTTP_204_NO_CONTENT)
def api_delete_key(key_id: str) -> Response:
    try:
        entry = keys.get_entry(key_id)
    except (ValueError, LookupError) as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Key not found",
        ) from exc

    if entry.source == "env":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Key comes from the environment",
        )

    try:
        keys.delete_key(key_id)
    except LookupError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Key not found",
        ) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.post("/api/runs", status_code=status.HTTP_201_CREATED)
def api_create_run(payload: CreateRunRequest) -> dict[str, Any]:
    try:
        return create_run(payload.title, payload.spec)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc


@app.get("/api/runs")
def api_list_runs() -> list[dict[str, Any]]:
    return [
        {k: v for k, v in run.items() if k != "spec"}
        for run in list_runs()
    ]


@app.get("/api/runs/{run_id}")
def api_get_run(run_id: str) -> dict[str, Any]:
    return _get_run_or_404(run_id)


@app.post("/api/runs/{run_id}/plan", status_code=status.HTTP_201_CREATED)
def api_create_plan(
    run_id: str,
    body: dict[str, Any] | None = Body(default=None),
) -> dict[str, Any]:
    run = _get_run_or_404(run_id)

    if get_stop_state()["stop_requested"]:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Stop is active; resume first",
        )

    if run.get("status") == "running" or run_id in running_run_ids():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Run is already running",
        )

    raw_plan: dict[str, Any] | None = None
    if body is not None:
        extra_keys = sorted(set(body.keys()) - {"plan"})
        if extra_keys:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={
                    "message": "Plan rejected",
                    "errors": [f"Unexpected field: {key}" for key in extra_keys],
                },
            )
        plan_val = body.get("plan")
        if plan_val is not None:
            if not isinstance(plan_val, dict):
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail={
                        "message": "Plan rejected",
                        "errors": ["plan must be an object"],
                    },
                )
            raw_plan = plan_val

    try:
        plan = create_plan(run_id, raw_plan)
    except PlanRejected as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"message": "Plan rejected", "errors": exc.errors},
        ) from exc
    except RunBusy as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc

    return plan.model_dump(mode="json")


@app.get("/api/runs/{run_id}/plan")
def api_get_plan(run_id: str) -> dict[str, Any]:
    _get_run_or_404(run_id)
    try:
        plan = get_plan(run_id)
    except LookupError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No plan yet",
        ) from exc
    return plan.model_dump(mode="json")


def _ensure_planner_can_run(run_id: str) -> None:
    run = _get_run_or_404(run_id)
    if get_stop_state()["stop_requested"]:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Stop is active; resume first",
        )
    if run.get("status") == "running" or run_id in running_run_ids():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Run is already running",
        )


def _handle_planner_exception(exc: Exception) -> HTTPException:
    if isinstance(exc, PlannerBusy):
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Planner is busy",
        )
    if isinstance(exc, RunBusy):
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Run is already running",
        )
    if isinstance(exc, PlannerNotReady):
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"message": "Planner is not ready", "unknown": exc.unknown},
        )
    if isinstance(exc, PlanRejected):
        return HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"message": "Plan rejected", "errors": exc.errors},
        )
    if isinstance(exc, AllKeysFailed):
        if not exc.attempts:
            return HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="No usable API key. Add one in the API keys panel.",
            )
        kinds = ", ".join(str(a.get("kind", "error")) for a in exc.attempts)
        return HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"All API keys failed: {kinds}",
        )
    if isinstance(exc, PlannerError):
        msg = str(exc)
        if (
            msg in ("No plan to extend", "Run is running", "Execution failed; create a new plan")
            or msg.startswith("Cannot extend plan")
        ):
            return HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=msg,
            )
        return HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=msg,
        )
    if isinstance(exc, ValueError):
        return HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        )
    return HTTPException(
        status_code=status.HTTP_502_BAD_GATEWAY,
        detail="Planner failed",
    )


@app.get("/api/runs/{run_id}/chat")
def api_get_chat(run_id: str) -> dict[str, Any]:
    _get_run_or_404(run_id)
    return planner_ai.get_chat(run_id)


@app.post("/api/runs/{run_id}/chat")
async def api_post_chat(
    run_id: str,
    payload: ChatMessageRequest,
) -> dict[str, Any]:
    _ensure_planner_can_run(run_id)
    try:
        return await planner_ai.chat_turn(run_id, payload.message)
    except Exception as exc:
        raise _handle_planner_exception(exc) from exc


@app.post("/api/runs/{run_id}/plan/generate", status_code=status.HTTP_201_CREATED)
async def api_generate_plan(
    run_id: str,
    payload: GeneratePlanRequest | None = Body(default=None),
) -> dict[str, Any]:
    _ensure_planner_can_run(run_id)
    force = payload.force if payload is not None else False
    try:
        plan = await planner_ai.generate_plan(run_id, force=force)
    except Exception as exc:
        raise _handle_planner_exception(exc) from exc
    return plan.model_dump(mode="json")


@app.post("/api/runs/{run_id}/plan/extend", status_code=status.HTTP_201_CREATED)
async def api_extend_plan(
    run_id: str,
    payload: ExtendPlanRequest,
) -> dict[str, Any]:
    _ensure_planner_can_run(run_id)
    try:
        plan = await planner_ai.extend_plan(run_id, payload.request)
    except Exception as exc:
        raise _handle_planner_exception(exc) from exc
    return plan.model_dump(mode="json")


@app.post("/api/runs/{run_id}/execute", status_code=status.HTTP_202_ACCEPTED)
async def api_execute_plan(
    run_id: str,
    body: dict[str, Any] | None = Body(default=None),
) -> dict[str, Any]:
    run = _get_run_or_404(run_id)

    try:
        parsed = ExecuteRequest.model_validate(body if body is not None else {})
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc

    worker_name = parsed.worker
    scenario = parsed.scenario
    auto_approve = parsed.auto_approve
    review = parsed.review
    fallback_names = parsed.fallback_workers

    if worker_name in fallback_names:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Fallback worker must not equal the main worker",
        )

    if worker_name != "mock" and scenario != "clean":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="scenario only applies to the mock worker",
        )

    if shutil.which("git") is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Git is not installed or not on PATH",
        )

    if get_stop_state()["stop_requested"]:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Stop is active; resume first",
        )

    if run.get("status") == "running" or run_id in running_run_ids():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Run is already running",
        )

    try:
        plan = get_plan(run_id)
    except LookupError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Create a plan first",
        ) from exc

    if run.get("status") == "completed":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Plan already completed; create a new plan",
        )

    if run.get("status") == "failed":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Execution failed; create a new plan",
        )

    if worker_name != "mock":
        spec = AGENT_SPECS[worker_name]
        if shutil.which(spec.executable) is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"{worker_name} CLI not found on PATH",
            )

    for fb_name in fallback_names:
        if fb_name != "mock":
            fb_spec = AGENT_SPECS[fb_name]
            if shutil.which(fb_spec.executable) is None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"{fb_name} CLI not found on PATH",
                )

    if review and not any(keys.usable(e) for e in keys.load_entries()):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="AI review needs at least one usable API key",
        )

    if not is_approved(run_id, "plan", plan.version):
        if auto_approve and plan.flags:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    "Auto-approve refused: the spec or plan was flagged by "
                    "the injection scan; approve manually"
                ),
            )
        if auto_approve:
            grant_approval(run_id, "plan", plan.version, "policy")
        else:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Plan not approved",
            )

    fallback_workers = [get_worker(fb_name, "clean") for fb_name in fallback_names]
    task = asyncio.create_task(
        execute_plan(
            run_id,
            get_worker(worker_name, scenario),
            scenario,
            review=review,
            fallbacks=fallback_workers,
        )
    )
    register_task(run_id, task)
    # Yield once so the task enters its try/except block before any immediate stop.
    await asyncio.sleep(0)
    return {"started": True, "worker": worker_name, "scenario": scenario}


@app.post("/api/runs/{run_id}/approve")
def api_approve(
    run_id: str,
    payload: ApproveRequest,
) -> dict[str, Any]:
    run = _get_run_or_404(run_id)
    try:
        plan = get_plan(run_id)
    except LookupError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "Nothing to approve"
                if payload.gate == "plan"
                else "Run is not completed"
            ),
        ) from exc

    if payload.gate == "plan":
        if run.get("status") not in ("planned", "stopped"):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Nothing to approve",
            )
    else:
        if run.get("status") != "completed":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Run is not completed",
            )

    grant_approval(run_id, payload.gate, plan.version, "user")
    return {
        "approved": True,
        "gate": payload.gate,
        "version": plan.version,
    }


@app.post("/api/runs/{run_id}/release")
async def api_release(run_id: str) -> dict[str, Any]:
    run = _get_run_or_404(run_id)
    if run.get("status") != "completed":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Run is not completed",
        )
    if shutil.which("git") is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Git is not installed or not on PATH",
        )
    try:
        short_sha = await release_to_main(run_id)
    except PolicyViolation as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Release not approved"
            if exc.rule == "release_approval"
            else str(exc),
        ) from exc
    except AlreadyReleased as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Already released",
        ) from exc
    except (ReleaseFailed, LookupError) as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    return {"released": True, "commit": short_sha}


@app.get("/api/runs/{run_id}/report")
def api_get_report(run_id: str) -> dict[str, str]:
    _get_run_or_404(run_id)
    try:
        markdown = get_report(run_id)
    except LookupError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No report yet",
        ) from exc
    return {"markdown": markdown}


@app.get("/api/runs/{run_id}/events")
async def api_run_events(run_id: str, request: Request) -> StreamingResponse:
    _get_run_or_404(run_id)

    async def event_stream():
        queue = subscribe(run_id)
        try:
            last_seq = 0
            for record in read_records(run_id):
                yield f"data: {json.dumps(record, ensure_ascii=False)}\n\n"
                last_seq = max(last_seq, int(record.get("seq", 0)))

            while not await request.is_disconnected():
                try:
                    record = await asyncio.wait_for(queue.get(), timeout=15.0)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                seq = int(record.get("seq", 0))
                if seq > last_seq:
                    last_seq = seq
                    yield f"data: {json.dumps(record, ensure_ascii=False)}\n\n"
        finally:
            unsubscribe(run_id, queue)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
        },
    )


@app.get("/api/runs/{run_id}/trace/verify")
def api_verify_trace(run_id: str) -> dict[str, Any]:
    _get_run_or_404(run_id)
    return verify_trace(run_id)


@app.post("/api/stop")
async def api_stop(
    body: StopRequest | None = Body(default=None),
) -> dict[str, Any]:
    reason = "Stop button"
    if body is not None and body.reason.strip():
        reason = body.reason.strip()

    request_stop(reason)
    active_ids = running_run_ids()
    tasks = get_running_tasks()

    for active_id in active_ids:
        record_event(
            active_id,
            "stop_requested",
            "user",
            {"reason": reason},
        )

    cancelled_runs = cancel_all()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)

    return {
        "stop_requested": True,
        "cancelled_runs": cancelled_runs,
    }


@app.post("/api/resume")
def api_resume() -> dict[str, Any]:
    return clear_stop()
