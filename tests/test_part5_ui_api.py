from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conductor.engine import execute_plan
from conductor.planner import create_plan
from conductor.policy import grant_approval
from conductor.runs import create_run
from conductor.server import app, set_desktop_mode
from conductor.stop import clear_stop
from conductor.workers import MockWorker


def test_mission_control_static_assets_and_task_file_endpoints(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CONDUCTOR_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("CONDUCTOR_SIM_DELAY", "0.0")
    monkeypatch.chdir(tmp_path)
    clear_stop()
    set_desktop_mode(False, None)

    with TestClient(app, headers={"X-Conductor": "1"}) as client:
        # Verify HTML shell & all ES module assets return cleanly with strict headers
        assert client.get("/").status_code == 200
        for css_rel in ("tokens.css", "layout.css", "components.css"):
            r = client.get(f"/static/css/{css_rel}")
            assert r.status_code == 200
            assert r.headers.get("content-type", "").startswith("text/css")

        for js_rel in (
            "main.js",
            "api.js",
            "store.js",
            "ui.js",
            "flow.js",
            "lanes.js",
            "agents.js",
            "feed.js",
            "drawer.js",
            "planner.js",
            "wizard.js",
            "replay.js",
            "report.js",
        ):
            r = client.get(f"/static/js/{js_rel}")
            assert r.status_code == 200
            assert r.headers.get("content-type", "").startswith("text/javascript")

        # Status includes desktop flag
        st = client.get("/api/status").json()
        assert st["desktop"] is False

        # Run a mock plan end-to-end and inspect tasks/{id}, files, and open-folder
        run = create_run("UI API Check", "Build task tracker")
        rid = run["id"]
        plan = create_plan(rid, None)
        grant_approval(rid, "plan", plan.version, "user")
        asyncio.run(execute_plan(rid, MockWorker("clean"), "clean"))

        t1 = client.get(f"/api/runs/{rid}/tasks/T1")
        assert t1.status_code == 200
        t1_data = t1.json()
        assert t1_data["task"]["id"] == "T1"
        assert len(t1_data["events"]) >= 2
        assert "api/tasks.py" in t1_data["diff_files"]

        assert client.get(f"/api/runs/{rid}/tasks/BAD").status_code == 404
        assert client.get(f"/api/runs/{rid}/tasks/T99").status_code == 404

        files_resp = client.get(f"/api/runs/{rid}/files")
        assert files_resp.status_code == 200
        fdata = files_resp.json()
        assert fdata["branch"] == "integration"
        assert "api/tasks.py" in fdata["files"]
        assert len(fdata["commits"]) >= 1

        open_resp = client.post(f"/api/runs/{rid}/open-folder")
        assert open_resp.status_code == 200
        assert open_resp.json()["opened"] is True
