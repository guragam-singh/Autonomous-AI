from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conductor.server import app
from conductor.stop import clear_stop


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


def test_execute_and_stop_resume_guards(client: TestClient) -> None:
    created = client.post(
        "/api/runs",
        json={"title": "Exec test", "spec": "Run mock plan"},
    )
    assert created.status_code == 201
    run_id = created.json()["id"]

    plan_resp = client.post(f"/api/runs/{run_id}/plan")
    assert plan_resp.status_code == 201

    exec_resp = client.post(f"/api/runs/{run_id}/execute")
    assert exec_resp.status_code == 202
    assert exec_resp.json() == {"started": True}

    stop_resp = client.post("/api/stop", json={"reason": "Test halt"})
    assert stop_resp.status_code == 200
    assert stop_resp.json()["stop_requested"] is True

    exec_blocked = client.post(f"/api/runs/{run_id}/execute")
    assert exec_blocked.status_code == 409

    plan_blocked = client.post(f"/api/runs/{run_id}/plan")
    assert plan_blocked.status_code == 409

    resume_resp = client.post("/api/resume")
    assert resume_resp.status_code == 200
    assert resume_resp.json() == {"stop_requested": False, "reason": None}
