from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conductor.engine import execute_plan
from conductor.planner import create_plan, get_plan, save_plan
from conductor.runs import create_run, update_status
from conductor.server import app
from conductor.stop import clear_stop, request_stop
from conductor.tasks import TaskState
from conductor.trace import read_records
from conductor.workers import MockWorker

requires_git = pytest.mark.skipif(
    shutil.which("git") is None,
    reason="git not installed",
)


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("CONDUCTOR_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("CONDUCTOR_SIM_DELAY", "0.01")
    clear_stop()
    with TestClient(app) as test_client:
        yield test_client
    clear_stop()


def test_health(client: TestClient) -> None:
    resp = client.get("/api/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "version": "0.1.0"}


def test_create_list_get_and_validation(client: TestClient) -> None:
    bad_title = client.post("/api/runs", json={"title": "   ", "spec": "Build x"})
    assert bad_title.status_code == 422

    bad_spec = client.post("/api/runs", json={"title": "Valid", "spec": "   "})
    assert bad_spec.status_code == 422

    too_long_title = client.post("/api/runs", json={"title": "a" * 101, "spec": "ok"})
    assert too_long_title.status_code == 422

    created = client.post(
        "/api/runs",
        json={"title": "Demo run", "spec": "Secret spec text"},
    )
    assert created.status_code == 201
    run = created.json()
    assert run["title"] == "Demo run"
    assert run["spec"] == "Secret spec text"
    assert run["status"] == "created"

    listed = client.get("/api/runs")
    assert listed.status_code == 200
    items = listed.json()
    assert len(items) == 1
    assert "spec" not in items[0]

    fetched = client.get(f"/api/runs/{run['id']}")
    assert fetched.status_code == 200
    assert fetched.json()["spec"] == "Secret spec text"


def test_invalid_run_id_returns_404(client: TestClient) -> None:
    resp_encoded = client.get("/api/runs/..%2Fx")
    assert resp_encoded.status_code == 404

    resp_raw = client.get("/api/runs/../x")
    assert resp_raw.status_code == 404


def test_plan_creation_validation_and_versioning(client: TestClient) -> None:
    created = client.post(
        "/api/runs",
        json={"title": "Plan test", "spec": "Build task tracker"},
    )
    assert created.status_code == 201
    run_id = created.json()["id"]

    missing_plan = client.get(f"/api/runs/{run_id}/plan")
    assert missing_plan.status_code == 404
    assert missing_plan.json()["detail"] == "No plan yet"

    before_plan_exec = client.post(f"/api/runs/{run_id}/execute")
    assert before_plan_exec.status_code == 409
    assert before_plan_exec.json()["detail"] == "Create a plan first"

    v1 = client.post(f"/api/runs/{run_id}/plan")
    assert v1.status_code == 201
    assert v1.json()["version"] == 1

    v2 = client.post(f"/api/runs/{run_id}/plan")
    assert v2.status_code == 201
    assert v2.json()["version"] == 2

    run_state = client.get(f"/api/runs/{run_id}")
    assert run_state.status_code == 200
    assert run_state.json()["status"] == "planned"

    overlapping = client.post(
        f"/api/runs/{run_id}/plan",
        json={
            "plan": {
                "tasks": [
                    {
                        "id": "T1",
                        "title": "API",
                        "role": "backend",
                        "depends_on": [],
                        "zone": ["api/"],
                        "definition_of_done": ["Works"],
                    },
                    {
                        "id": "T2",
                        "title": "Routes",
                        "role": "backend",
                        "depends_on": ["T1"],
                        "zone": ["api/routes/"],
                        "definition_of_done": ["Works"],
                    },
                ]
            }
        },
    )
    assert overlapping.status_code == 422
    detail = overlapping.json()["detail"]
    assert detail["message"] == "Plan rejected"
    assert any(
        ("T1" in err and "T2" in err) or ("api/" in err and "api/routes/" in err)
        for err in detail["errors"]
    )


def test_execute_guards_and_report_404(client: TestClient) -> None:
    created = client.post(
        "/api/runs",
        json={"title": "Guards test", "spec": "Build task tracker"},
    )
    assert created.status_code == 201
    run_id = created.json()["id"]

    no_report = client.get(f"/api/runs/{run_id}/report")
    assert no_report.status_code == 404
    assert no_report.json()["detail"] == "No report yet"

    no_plan = client.post(f"/api/runs/{run_id}/execute")
    assert no_plan.status_code == 409
    assert no_plan.json()["detail"] == "Create a plan first"

    assert client.post(f"/api/runs/{run_id}/plan").status_code == 201

    bad_scenario = client.post(
        f"/api/runs/{run_id}/execute",
        json={"scenario": "unknown"},
    )
    assert bad_scenario.status_code == 422

    request_stop("halt")
    stop_blocked = client.post(f"/api/runs/{run_id}/execute")
    assert stop_blocked.status_code == 409
    clear_stop()

    update_status(run_id, "failed")
    failed_blocked = client.post(f"/api/runs/{run_id}/execute")
    assert failed_blocked.status_code == 409

    update_status(run_id, "completed")
    completed_blocked = client.post(f"/api/runs/{run_id}/execute")
    assert completed_blocked.status_code == 409


@requires_git
def test_get_report_after_engine_run(client: TestClient) -> None:
    created = client.post(
        "/api/runs",
        json={"title": "Report test", "spec": "Run engine directly"},
    )
    assert created.status_code == 201
    run_id = created.json()["id"]

    create_plan(run_id, None)
    asyncio.run(execute_plan(run_id, MockWorker("clean"), "clean"))

    report_resp = client.get(f"/api/runs/{run_id}/report")
    assert report_resp.status_code == 200
    assert "Run report" in report_resp.json()["markdown"]


def test_startup_recovery_resets_running_run_and_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CONDUCTOR_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("CONDUCTOR_SIM_DELAY", "0.01")
    clear_stop()

    run = create_run("Crash recovery", "Recover on restart")
    run_id = run["id"]
    plan = create_plan(run_id, None)
    plan.tasks[0].status = TaskState.RUNNING
    plan.tasks[0].attempts = 1
    save_plan(run_id, plan)
    update_status(run_id, "running")

    with TestClient(app) as recovery_client:
        resp = recovery_client.get(f"/api/runs/{run_id}")
        assert resp.status_code == 200
        assert resp.json()["status"] == "stopped"

    recovered_plan = get_plan(run_id)
    assert recovered_plan.tasks[0].status == TaskState.PLANNED
    assert recovered_plan.tasks[0].attempts == 0
    event_types = [r["type"] for r in read_records(run_id)]
    assert "run_interrupted" in event_types
    assert "task_state_changed" in event_types
