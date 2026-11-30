"""Tests for automatic dependency inspection, app launching, and stop/launch APIs."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

import conductor.app_runner as app_runner
from conductor.runs import create_run
from conductor.server import app


def test_inspect_project_stack_fastapi_and_frontend(tmp_path: Path) -> None:
    (tmp_path / "requirements.txt").write_text("fastapi\nuvicorn\n", encoding="utf-8")
    (tmp_path / "main.py").write_text(
        "from fastapi import FastAPI\napp = FastAPI()\n",
        encoding="utf-8",
    )
    fe = tmp_path / "frontend"
    fe.mkdir()
    (fe / "package.json").write_text(
        json.dumps({"name": "fe", "scripts": {"dev": "vite"}}),
        encoding="utf-8",
    )

    stack = app_runner.inspect_project_stack(tmp_path)
    assert str(tmp_path / "requirements.txt") in stack["requirements_files"]
    assert stack["asgi_target"] == "main:app"
    assert stack["package_json_dir"] == str(fe)


def test_inspect_project_stack_infers_fastapi_without_requirements(tmp_path: Path) -> None:
    api = tmp_path / "backend"
    api.mkdir()
    (api / "app.py").write_text(
        "from fastapi import FastAPI\nfrom pydantic import BaseModel\napi = FastAPI()\n",
        encoding="utf-8",
    )

    stack = app_runner.inspect_project_stack(tmp_path)
    assert stack["requirements_files"] == []
    assert "fastapi" in stack["inferred_python_packages"]
    assert "uvicorn" in stack["inferred_python_packages"]
    assert "pydantic" in stack["inferred_python_packages"]
    assert stack["asgi_target"] == "backend.app:api"


def test_inspect_project_stack_static_html(tmp_path: Path) -> None:
    web = tmp_path / "web"
    web.mkdir()
    (web / "index.html").write_text("<h1>Hello</h1>", encoding="utf-8")

    stack = app_runner.inspect_project_stack(tmp_path)
    assert stack["static_dir"] == str(web)
    assert stack["asgi_target"] is None
    assert stack["package_json_dir"] is None


def test_launch_and_stop_project_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CONDUCTOR_DATA_DIR", str(tmp_path))
    run = create_run("Launch test", "build launch test")
    run_id = run["id"]

    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "main.py").write_text(
        "from fastapi import FastAPI\napp = FastAPI()\n",
        encoding="utf-8",
    )

    fake_proc = MagicMock()
    fake_proc.poll.return_value = None

    monkeypatch.setattr(app_runner, "resolve_project_root", lambda rid: proj)
    monkeypatch.setattr(
        app_runner,
        "_ensure_project_deps",
        AsyncMock(return_value=("python", ["fastapi", "uvicorn"])),
    )
    monkeypatch.setattr(app_runner.subprocess, "Popen", lambda *a, **kw: fake_proc)
    monkeypatch.setattr(app_runner, "_wait_for_port", AsyncMock(return_value=True))
    opened: list[str] = []
    monkeypatch.setattr(app_runner.webbrowser, "open", lambda url: opened.append(url) or True)

    res = asyncio.run(app_runner.launch_project_app(run_id, open_browser=True))
    assert res["running"] is True
    assert res["installed"] == ["fastapi", "uvicorn"]
    assert res["url"].startswith("http://127.0.0.1:")
    assert opened == []  # CONDUCTOR_TESTING == "1" suppresses real browser popup in pytest

    status = app_runner.get_project_app_status(run_id)
    assert status["running"] is True
    assert status["url"] == res["url"]

    assert app_runner.stop_project_app(run_id) is True
    fake_proc.terminate.assert_called_once()
    assert app_runner.get_project_app_status(run_id)["running"] is False


def test_app_launch_api_endpoints(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CONDUCTOR_DATA_DIR", str(tmp_path))
    run = create_run("API launch test", "build api launch test")
    run_id = run["id"]

    monkeypatch.setattr(
        app_runner,
        "launch_project_app",
        AsyncMock(
            return_value={
                "run_id": run_id,
                "running": True,
                "url": "http://127.0.0.1:8123",
                "installed": ["fastapi"],
            }
        ),
    )
    monkeypatch.setattr(
        app_runner,
        "get_project_app_status",
        lambda rid: {"run_id": rid, "running": True, "url": "http://127.0.0.1:8123"},
    )
    monkeypatch.setattr(app_runner, "stop_project_app", lambda rid: True)

    with TestClient(app, headers={"X-Conductor": "1"}) as client:
        r_launch = client.post(f"/api/runs/{run_id}/launch")
        assert r_launch.status_code == 200
        assert r_launch.json()["url"] == "http://127.0.0.1:8123"

        r_status = client.get(f"/api/runs/{run_id}/app-status")
        assert r_status.status_code == 200
        assert r_status.json()["running"] is True

        r_stop = client.post(f"/api/runs/{run_id}/stop-app")
        assert r_stop.status_code == 200
        assert r_stop.json()["stopped"] is True

        r_404 = client.post("/api/runs/missing-run-id/launch")
        assert r_404.status_code == 404
