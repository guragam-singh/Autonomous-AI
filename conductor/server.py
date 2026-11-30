from __future__ import annotations

import asyncio
import json
import mimetypes
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import traceback
from collections.abc import Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

from fastapi import Body, FastAPI, HTTPException, Request, Response, status
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, field_validator

import conductor.agent_test as agent_test
import conductor.app_runner as app_runner
import conductor.brain as brain
import conductor.diagnostics as diagnostics
import conductor.keys as keys
import conductor.llm as llm
import conductor.planner_ai as planner_ai
import conductor.settings as settings_store
import conductor.setup_auto as setup_auto
import conductor.usage as usage_store
import conductor.workspace as workspace
from conductor import __version__
from conductor.adapters import (
    detect_agents,
    find_executable,
    get_spec,
    get_worker,
    list_models,
    scan_path,
    suggest_tiers,
)
from conductor.assign import assign_agents, eligible_agents
from conductor.brain import BrainFailure, BrainUnavailable
from conductor.engine import execute_plan
from conductor.events import record_event, subscribe, unsubscribe
from conductor.gitops import ensure_inside, git
from conductor.llm import AllKeysFailed
from conductor.plan import TASK_ID_PATTERN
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
from conductor.system_check import run_checks
from conductor.tasks import TaskState, transition
from conductor.trace import read_records, verify_trace
from conductor.unattended import (
    ExportBlockedError,
    TraceIntegrityError,
    export_trace,
)
from conductor.workspace import WorkspaceError

WEB_DIR = Path(__file__).resolve().parent / "web"


class CreateRunRequest(BaseModel):
    title: str
    spec: str
    parent_dir: str | None = None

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
    workers: dict[str, str] | None = None
    max_parallel: int | None = Field(default=None, ge=1, le=4)
    auto_assign: bool = False

    @field_validator("worker")
    @classmethod
    def validate_worker(cls, value: str) -> str:
        if value != "mock" and get_spec(value) is None:
            raise ValueError(f"Unknown worker: {value!r}")
        return value

    @field_validator("workers")
    @classmethod
    def validate_workers_map(cls, value: dict[str, str] | None) -> dict[str, str] | None:
        if value is None:
            return None
        for _tid, agent_name in value.items():
            if agent_name != "mock" and get_spec(agent_name) is None:
                raise ValueError(f"Unknown worker in workers map: {agent_name!r}")
        return value

    @field_validator("fallback_workers")
    @classmethod
    def validate_fallbacks(cls, values: list[str]) -> list[str]:
        seen: set[str] = set()
        for name in values:
            if name != "mock" and get_spec(name) is None:
                raise ValueError(f"Unknown fallback worker: {name!r}")
            if name in seen:
                raise ValueError(f"Duplicate fallback worker: {name!r}")
            seen.add(name)
        return values


class AssignAgentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent: str | None = None

    @field_validator("agent")
    @classmethod
    def validate_agent_field(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        cleaned = value.strip().lower()
        if cleaned != "mock" and get_spec(cleaned) is None:
            raise ValueError(f"Unknown agent: {value!r}")
        return cleaned


class AssignmentPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workers: list[str] | None = None
    default_worker: str | None = None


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


class AskBrainRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str
    run_id: str | None = None


class ResearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str


class ValidateWorkspaceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    parent_dir: str


class SetRunWorkspaceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    parent_dir: str | None = None
    title: str | None = None


class TestAgentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    use_profile: bool = False
    brain: bool = True
    background: bool = True
    timeout: float = Field(default=180.0, gt=0.0, le=600.0)


class ClientErrorRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    message: str = ""
    source: str = ""
    line: int | None = None
    stack: str = ""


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
    app_runner.stop_all_project_apps()


app = FastAPI(title="Conductor", version=__version__, lifespan=lifespan)
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("text/javascript", ".mjs")
mimetypes.add_type("text/css", ".css")

_MAX_BODY_BYTES = 1_000_000
_MUTATING_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
_BODY_METHODS = {"POST", "PUT", "PATCH"}
_ALLOWED_ORIGINS = {"127.0.0.1", "localhost", "::1"}
_SECURITY_HEADERS: list[tuple[bytes, bytes]] = [
    (
        b"content-security-policy",
        b"default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'self'",
    ),
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"no-referrer"),
]

_desktop_mode: bool = False
_last_heartbeat: float | None = None
_shutdown_callback: Callable[[], None] | None = None


def set_desktop_mode(
    enabled: bool = True,
    on_shutdown: Callable[[], None] | None = None,
) -> None:
    """Configure desktop launcher mode and optional shutdown hook."""
    global _desktop_mode, _shutdown_callback
    _desktop_mode = enabled
    _shutdown_callback = on_shutdown


def is_desktop_mode() -> bool:
    """Return True when running in desktop launcher mode."""
    return _desktop_mode or os.environ.get("CONDUCTOR_DESKTOP") == "1"


def last_heartbeat() -> float | None:
    """Return monotonic timestamp of the most recent /api/heartbeat, if any."""
    return _last_heartbeat


def reset_heartbeat() -> None:
    """Reset recorded heartbeat timestamp (used by desktop launcher & tests)."""
    global _last_heartbeat
    _last_heartbeat = None


def _extract_hostname(host_header: str) -> str | None:
    host = host_header.strip().lower()
    if not host:
        return None
    if host.startswith("["):
        if "]" not in host:
            return None
        end = host.index("]")
        bracketed = host[: end + 1]
        rest = host[end + 1 :]
        if rest and (not rest.startswith(":") or not rest[1:].isdigit()):
            return None
        return bracketed
    if ":" in host:
        name, port = host.split(":", 1)
        if not port.isdigit():
            return None
        return name
    return host


def _is_loopback_origin(raw_url: str) -> bool:
    value = raw_url.strip()
    if not value or value.lower() == "null":
        return False
    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https"):
        return False
    hostname = (parsed.hostname or "").lower()
    return hostname in _ALLOWED_ORIGINS


async def _send_json_error(
    send: Any, status_code: int, detail: str
) -> None:
    body = json.dumps({"detail": detail}).encode("utf-8")
    headers = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode("ascii")),
        *_SECURITY_HEADERS,
    ]
    await send(
        {
            "type": "http.response.start",
            "status": status_code,
            "headers": headers,
        }
    )
    await send({"type": "http.response.body", "body": body, "more_body": False})


class SecurityMiddleware:
    """Enforce loopback Host, Origin/CSRF checks, size/JSON limits, and security headers."""

    def __init__(self, asgi_app: Any) -> None:
        self.asgi_app = asgi_app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.asgi_app(scope, receive, send)
            return

        headers: dict[str, str] = {}
        for raw_k, raw_v in scope.get("headers", ()):
            headers[raw_k.decode("latin-1").lower()] = raw_v.decode("latin-1")

        hostname = _extract_hostname(headers.get("host", ""))
        allowed_hosts = {"127.0.0.1", "localhost", "[::1]"}
        if os.environ.get("CONDUCTOR_TESTING") == "1":
            allowed_hosts.add("testserver")
        if hostname not in allowed_hosts:
            await _send_json_error(send, 403, "Forbidden Host header")
            return

        method = str(scope.get("method", "GET")).upper()
        path = str(scope.get("path", "/"))

        if method in _MUTATING_METHODS:
            origin = headers.get("origin")
            referer = headers.get("referer")
            if origin is not None:
                if not _is_loopback_origin(origin):
                    await _send_json_error(send, 403, "Forbidden Origin header")
                    return
            elif referer is not None:
                if not _is_loopback_origin(referer):
                    await _send_json_error(send, 403, "Forbidden Referer header")
                    return

            if path.startswith("/api") and headers.get("x-conductor") != "1":
                await _send_json_error(send, 403, "Missing or invalid X-Conductor header")
                return

        app_receive = receive
        if method in _BODY_METHODS:
            raw_cl = headers.get("content-length")
            if raw_cl is not None:
                try:
                    cl_val = int(raw_cl)
                except ValueError:
                    await _send_json_error(send, 400, "Invalid Content-Length header")
                    return
                if cl_val > _MAX_BODY_BYTES:
                    await _send_json_error(send, 413, "Request body too large")
                    return

            chunks: list[bytes] = []
            total = 0
            more_body = True
            disconnected = False
            while more_body:
                message = await receive()
                msg_type = message.get("type")
                if msg_type == "http.disconnect":
                    disconnected = True
                    break
                chunk = message.get("body", b"")
                total += len(chunk)
                if total > _MAX_BODY_BYTES:
                    await _send_json_error(send, 413, "Request body too large")
                    return
                chunks.append(chunk)
                more_body = bool(message.get("more_body", False))

            full_body = b"".join(chunks)
            if len(full_body) > 0:
                ctype = headers.get("content-type", "").split(";", 1)[0].strip().lower()
                if ctype != "application/json":
                    await _send_json_error(send, 415, "Content-Type must be application/json")
                    return

            sent_cached = False

            async def _buffered_receive() -> dict[str, Any]:
                nonlocal sent_cached
                if not sent_cached:
                    sent_cached = True
                    if disconnected and not full_body:
                        return {"type": "http.disconnect"}
                    return {
                        "type": "http.request",
                        "body": full_body,
                        "more_body": False,
                    }
                return await receive()

            app_receive = _buffered_receive

        async def _send_with_headers(message: dict[str, Any]) -> None:
            if message.get("type") == "http.response.start":
                resp_headers = list(message.get("headers", []))
                existing = {k.lower() for k, _ in resp_headers}
                for key, val in _SECURITY_HEADERS:
                    if key not in existing:
                        resp_headers.append((key, val))
                if path.startswith("/static/") and b"cache-control" not in existing:
                    resp_headers.append((b"cache-control", b"no-cache"))
                message = {**message, "headers": resp_headers}
            await send(message)

        await self.asgi_app(scope, app_receive, _send_with_headers)


app.add_middleware(SecurityMiddleware)
app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")


@app.exception_handler(Exception)
async def _unhandled_exception_handler(
    request: Request,
    exc: Exception,
) -> JSONResponse:
    entry = diagnostics.record_error(
        kind="server",
        method=request.method,
        path=request.url.path,
        exc_type=type(exc).__name__,
        message=str(exc),
        traceback_text=traceback.format_exc(),
    )
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={"detail": f"Internal error ({entry['id']})"},
    )


@app.get("/api/diagnostics")
async def api_diagnostics() -> dict[str, Any]:
    return await diagnostics.collect_diagnostics()


@app.post("/api/client-error", status_code=status.HTTP_204_NO_CONTENT)
def api_client_error(payload: ClientErrorRequest) -> Response:
    diagnostics.record_error(
        kind="client",
        message=payload.message,
        source=payload.source,
        line=payload.line,
        traceback_text=payload.stack,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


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
    return {**get_stop_state(), "desktop": is_desktop_mode()}


@app.get("/api/agents")
async def api_agents() -> list[dict[str, Any]]:
    return await detect_agents()


@app.get("/api/agents/scan-path")
def api_scan_path() -> list[dict[str, Any]]:
    return scan_path()


@app.get("/api/agents/{name}/models")
async def api_agent_models(name: str, refresh: int = 0) -> dict[str, Any]:
    try:
        catalog = await list_models(name, refresh=bool(refresh))
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    return {
        **catalog,
        "name": name,
        "suggestions": suggest_tiers(catalog.get("models") or []),
    }


@app.post("/api/agents/{name}/test")
async def api_test_agent(
    name: str,
    response: Response,
    payload: TestAgentRequest | None = Body(default=None),
) -> dict[str, Any]:
    spec = get_spec(name)
    if spec is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Unknown agent: {name}",
        )
    if find_executable(spec.executable) is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"{name} CLI not found on PATH",
        )
    req = payload or TestAgentRequest()
    if req.background:
        started = agent_test.run_agent_test_background(
            name,
            use_profile=req.use_profile,
            brain=req.brain,
            timeout=req.timeout,
        )
        if not started:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"{name} test is already running",
            )
        response.status_code = status.HTTP_202_ACCEPTED
        return {"name": name, "started": True, "testing": True}
    return await agent_test.run_agent_test(
        name,
        use_profile=req.use_profile,
        brain=req.brain,
        timeout=req.timeout,
    )


@app.get("/api/agents/{name}/test/status")
def api_agent_test_status(name: str) -> dict[str, Any]:
    if get_spec(name) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Unknown agent: {name}",
        )
    tests = settings_store.load_settings().get("agent_tests") or {}
    return {
        "name": name,
        "testing": name in agent_test.testing,
        "last_test": tests.get(name),
    }


@app.post("/api/agents/custom", status_code=status.HTTP_201_CREATED)
def api_add_custom_agent(body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    try:
        return settings_store.add_custom_agent(body)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc


@app.delete("/api/agents/custom/{name}", status_code=status.HTTP_204_NO_CONTENT)
def api_remove_custom_agent(name: str) -> Response:
    try:
        settings_store.remove_custom_agent(name)
    except LookupError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.get("/api/system-check")
async def api_system_check() -> dict[str, Any]:
    res = await run_checks()
    res["brain"] = brain.describe(res.get("settings"))
    return res


@app.post("/api/setup/auto", status_code=status.HTTP_202_ACCEPTED)
async def api_start_auto_setup() -> dict[str, Any]:
    started = setup_auto.start_auto_setup()
    if not started:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Already running",
        )
    await asyncio.sleep(0)
    return setup_auto.get_auto_setup_state()


@app.get("/api/setup/auto")
def api_get_auto_setup() -> dict[str, Any]:
    return setup_auto.get_auto_setup_state()


@app.get("/api/settings")
def api_get_settings() -> dict[str, Any]:
    return settings_store.load_settings()


@app.patch("/api/settings")
@app.put("/api/settings")
def api_update_settings(body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    try:
        return settings_store.update_settings(body)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc


@app.get("/api/brain")
def api_get_brain() -> dict[str, Any]:
    return brain.describe()


@app.post("/api/brain/ask")
async def api_brain_ask(payload: AskBrainRequest) -> dict[str, Any]:
    if payload.run_id:
        _get_run_or_404(payload.run_id)
    try:
        return await planner_ai.ask_messages(payload.question, run_id=payload.run_id)
    except Exception as exc:
        raise _handle_planner_exception(exc) from exc


@app.post("/api/workspace/pick-folder")
async def api_pick_workspace_folder() -> dict[str, Any]:
    try:
        chosen = await workspace.pick_folder()
    except WorkspaceError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
    return {"folder": chosen}


@app.post("/api/workspace/validate")
def api_validate_workspace(payload: ValidateWorkspaceRequest) -> dict[str, Any]:
    try:
        resolved = workspace.validate_parent(payload.parent_dir)
    except WorkspaceError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
    return {"ok": True, "path": str(resolved)}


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
        return create_run(payload.title, payload.spec, parent_dir=payload.parent_dir)
    except (ValueError, WorkspaceError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc


@app.post("/api/runs/{run_id}/workspace")
def api_set_run_workspace(
    run_id: str,
    payload: SetRunWorkspaceRequest,
) -> dict[str, Any]:
    _get_run_or_404(run_id)
    try:
        return workspace.set_workspace(
            run_id,
            payload.parent_dir,
            title=payload.title,
        )
    except WorkspaceError as exc:
        msg = str(exc)
        code = (
            status.HTTP_409_CONFLICT
            if "before the first execution" in msg
            else status.HTTP_422_UNPROCESSABLE_ENTITY
        )
        raise HTTPException(status_code=code, detail=msg) from exc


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
    if isinstance(exc, BrainUnavailable):
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        )
    if isinstance(exc, BrainFailure):
        detail_msg = str(exc)
        if exc.attempts:
            parts = [
                f"{a.get('backend', '?')} ({a.get('error', '?')})"
                for a in exc.attempts[:4]
            ]
            detail_msg = f"{detail_msg}: {'; '.join(parts)}"
        return HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=detail_msg,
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


@app.post("/api/runs/{run_id}/research")
async def api_research(
    run_id: str,
    payload: ResearchRequest,
) -> dict[str, Any]:
    _get_run_or_404(run_id)
    try:
        return await planner_ai.research(run_id, payload.question)
    except Exception as exc:
        raise _handle_planner_exception(exc) from exc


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
        spec = get_spec(worker_name)
        if spec is None or find_executable(spec.executable) is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"{worker_name} CLI not found on PATH",
            )

    for fb_name in fallback_names:
        if fb_name != "mock":
            fb_spec = get_spec(fb_name)
            if fb_spec is None or find_executable(fb_spec.executable) is None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"{fb_name} CLI not found on PATH",
                )

    if review and not brain.available():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="AI review needs an active AI brain (agent CLI, API key, or Mock brain)",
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
    cfg = settings_store.load_settings()
    eff_parallel = (
        parsed.max_parallel
        if parsed.max_parallel is not None
        else int(cfg.get("max_parallel", 1))
    )

    extra_worker_names: set[str] = set()
    if parsed.workers:
        extra_worker_names.update(parsed.workers.values())
    for t in plan.tasks:
        if t.agent:
            extra_worker_names.add(t.agent)

    for w_name in sorted(extra_worker_names):
        if w_name != "mock":
            w_spec = get_spec(w_name)
            if w_spec is None or find_executable(w_spec.executable) is None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"{w_name} CLI not found on PATH",
                )

    primary_adapter = get_worker(worker_name, scenario)
    workers_map: dict[str, Any] = {primary_adapter.name: primary_adapter}
    for w_name in sorted(extra_worker_names):
        if w_name not in workers_map:
            workers_map[w_name] = get_worker(w_name, scenario if w_name == "mock" else "clean")

    assignment_map = dict(parsed.workers or {})
    if parsed.auto_assign:
        candidate_list = list(workers_map.keys())
        computed = assign_agents(plan, workers=candidate_list, default_worker=worker_name, settings=cfg)
        for tid, ag in computed.items():
            assignment_map.setdefault(tid, ag)

    task = asyncio.create_task(
        execute_plan(
            run_id,
            primary_adapter,
            scenario,
            review=review,
            fallbacks=fallback_workers,
            workers=workers_map,
            assignment=assignment_map or None,
            max_parallel=eff_parallel,
        )
    )
    register_task(run_id, task)
    # Yield once so the task enters its try/except block before any immediate stop.
    await asyncio.sleep(0)
    return {
        "started": True,
        "worker": worker_name,
        "scenario": scenario,
        "max_parallel": eff_parallel,
    }


@app.post("/api/runs/{run_id}/assignment-preview")
def api_assignment_preview(
    run_id: str,
    payload: AssignmentPreviewRequest | None = Body(default=None),
) -> dict[str, Any]:
    _get_run_or_404(run_id)
    try:
        plan = get_plan(run_id)
    except LookupError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Create a plan first",
        ) from exc
    cfg = settings_store.load_settings()
    req = payload or AssignmentPreviewRequest()
    return {
        "assignment": assign_agents(
            plan,
            workers=req.workers,
            default_worker=req.default_worker,
            settings=cfg,
        ),
        "eligible": eligible_agents(cfg, candidates=req.workers),
    }


@app.put("/api/runs/{run_id}/tasks/{task_id}/agent")
def api_set_task_agent(
    run_id: str,
    task_id: str,
    payload: AssignAgentRequest,
) -> dict[str, Any]:
    run = _get_run_or_404(run_id)
    if run.get("status") == "running" or run_id in running_run_ids():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Cannot edit task agent while run is running",
        )
    try:
        plan = get_plan(run_id)
    except LookupError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Create a plan first",
        ) from exc
    target_task = next((t for t in plan.tasks if t.id == task_id), None)
    if target_task is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Task not found: {task_id}",
        )
    target_task.agent = payload.agent
    save_plan(run_id, plan)
    return target_task.model_dump(mode="json")


@app.get("/api/usage")
def api_usage(days: int = 14) -> dict[str, Any]:
    return usage_store.load_usage(days=days)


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


@app.get("/api/runs/{run_id}/app-status")
def api_app_status(run_id: str) -> dict[str, Any]:
    _get_run_or_404(run_id)
    return app_runner.get_project_app_status(run_id)


@app.post("/api/runs/{run_id}/launch")
async def api_launch_app(run_id: str) -> dict[str, Any]:
    _get_run_or_404(run_id)
    try:
        return await app_runner.launch_project_app(run_id, open_browser=True)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc)) from exc


@app.post("/api/runs/{run_id}/stop-app")
def api_stop_app(run_id: str) -> dict[str, bool]:
    _get_run_or_404(run_id)
    return {"stopped": app_runner.stop_project_app(run_id)}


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


@app.get("/api/runs/{run_id}/tasks/{task_id}")
async def api_get_task_detail(run_id: str, task_id: str) -> dict[str, Any]:
    _get_run_or_404(run_id)
    if not TASK_ID_PATTERN.match(task_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Invalid task ID: {task_id}",
        )
    try:
        plan = get_plan(run_id)
    except LookupError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Plan not created yet",
        ) from exc
    task = next((t for t in plan.tasks if t.id == task_id), None)
    if task is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Task not found: {task_id}",
        )

    records = read_records(run_id)
    task_events = [
        r
        for r in records
        if isinstance(r.get("data"), dict) and r["data"].get("task_id") == task_id
    ]

    diff_files: list[str] = []
    repo = repo_dir(run_id)
    if (repo / ".git").exists():
        branch_res = await git(run_id, ["diff", "--name-only", f"main..agent/{task_id}"], cwd=repo)
        if branch_res.returncode == 0:
            diff_files = [ln.strip() for ln in branch_res.stdout.splitlines() if ln.strip()]

    log_tail = ""
    logs_dir = repo.parent / "logs"
    if logs_dir.is_dir():
        matched_logs = sorted(logs_dir.glob(f"{task_id}*.log"), key=lambda p: p.stat().st_mtime)
        if matched_logs:
            try:
                log_tail = matched_logs[-1].read_text(encoding="utf-8", errors="replace")[-4000:]
            except OSError:
                log_tail = ""

    return {
        "run_id": run_id,
        "task": task.model_dump(mode="json"),
        "events": task_events,
        "diff_files": diff_files,
        "log_tail": log_tail,
    }


@app.get("/api/runs/{run_id}/files")
async def api_get_run_files(run_id: str) -> dict[str, Any]:
    run = _get_run_or_404(run_id)
    repo = repo_dir(run_id)
    files: list[str] = []
    commits: list[str] = []
    branch = "integration"

    if (repo / ".git").exists():
        rev_integ = await git(run_id, ["rev-parse", "--verify", "integration"], cwd=repo)
        if rev_integ.returncode != 0:
            branch = "main"
        tree_res = await git(run_id, ["ls-tree", "-r", "--name-only", branch], cwd=repo)
        if tree_res.returncode == 0:
            files = [
                ln.strip()
                for ln in tree_res.stdout.splitlines()
                if ln.strip() and not ln.strip().startswith(".hub/") and ln.strip() != ".hub"
            ]
        log_res = await git(run_id, ["log", "--oneline", "-n", "20", branch], cwd=repo)
        if log_res.returncode == 0:
            commits = [ln.strip() for ln in log_res.stdout.splitlines() if ln.strip()]

    return {
        "run_id": run_id,
        "project_dir": run.get("project_dir") or str(repo),
        "branch": branch,
        "files": files,
        "commits": commits,
    }


@app.post("/api/runs/{run_id}/open-folder")
def api_open_run_folder(run_id: str) -> dict[str, Any]:
    run = _get_run_or_404(run_id)
    raw_target = run.get("project_dir")
    target = Path(raw_target) if raw_target else repo_dir(run_id)
    if not target.is_dir():
        target = repo_dir(run_id).parent
    if not target.is_dir():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project folder not found on disk",
        )
    resolved = target.resolve()
    if os.environ.get("CONDUCTOR_TESTING") != "1":
        if sys.platform == "win32":
            os.startfile(str(resolved))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(resolved)])
        else:
            subprocess.Popen(["xdg-open", str(resolved)])
    return {"opened": True, "path": str(resolved)}


@app.get("/api/runs/{run_id}/trace")
def api_get_trace(run_id: str) -> dict[str, Any]:
    _get_run_or_404(run_id)
    records = read_records(run_id)
    verification = verify_trace(run_id)
    return {
        "run_id": run_id,
        "valid": bool(verification.get("valid")),
        "records": records,
        "verification": verification,
    }


@app.post("/api/runs/{run_id}/export-trace")
def api_export_trace(run_id: str) -> dict[str, Any]:
    _get_run_or_404(run_id)
    try:
        return export_trace(run_id)
    except TraceIntegrityError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    except ExportBlockedError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc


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


@app.get("/api/heartbeat")
def api_heartbeat() -> dict[str, Any]:
    global _last_heartbeat
    _last_heartbeat = time.monotonic()
    return {"ok": True, "desktop": is_desktop_mode()}


@app.post("/api/shutdown")
def api_shutdown() -> dict[str, Any]:
    if not is_desktop_mode():
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Shutdown is only enabled in desktop mode",
        )
    if _shutdown_callback is not None:
        threading.Timer(0.15, _shutdown_callback).start()
    elif os.environ.get("CONDUCTOR_TESTING") != "1":
        threading.Timer(0.15, lambda: os.kill(os.getpid(), signal.SIGTERM)).start()
    return {"shutting_down": True}
