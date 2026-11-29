from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import conductor.adapters as adapters
import conductor.config as config
import conductor.diagnostics as diagnostics
from conductor.adapters import clear_agent_cache, clear_model_cache
from conductor.keys import add_key, reset_state
from conductor.server import app
from conductor.stop import clear_stop


@pytest.fixture(autouse=True)
def _env_setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONDUCTOR_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(adapters, "AGENT_SPECS", {})
    clear_stop()
    clear_agent_cache()
    clear_model_cache()
    diagnostics.clear_recent_errors()
    reset_state()
    yield
    clear_stop()
    clear_agent_cache()
    clear_model_cache()
    diagnostics.clear_recent_errors()
    reset_state()


def test_diagnostics_masks_secrets_and_shortens_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_home = tmp_path / "fakehome"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("USERPROFILE", str(fake_home))

    secret_val = "AIza" + "SecretKeyForDiagCheck01234567890123"
    add_key("gemini", secret_val, label="diag-key", model="custom-m")
    diagnostics.record_error(
        kind="server",
        method="GET",
        path="/boom",
        exc_type="RuntimeError",
        message=f"failed reading {fake_home / 'secret.txt'} with {secret_val}",
    )

    with TestClient(app, headers={"X-Conductor": "1"}) as client:
        resp = client.get("/api/diagnostics")
        assert resp.status_code == 200
        raw_text = resp.text
        assert secret_val not in raw_text
        assert str(fake_home) not in raw_text
        data = resp.json()
        assert data["conductor_version"]
        assert data["data_dir_writable"] is True
        assert isinstance(data["keys"], list) and len(data["keys"]) == 1
        assert data["keys"][0]["key_hint"]
        assert "~" in data["recent_errors"][-1]["message"]


def test_client_error_caps_and_unhandled_server_exception_logging(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _boom() -> None:
        raise RuntimeError("sensitive " + "sk-" + "a" * 30)

    monkeypatch.setattr("conductor.settings.load_settings", _boom)

    with TestClient(app, raise_server_exceptions=False, headers={"X-Conductor": "1"}) as client:
        res_500 = client.get("/api/settings")
        assert res_500.status_code == 500
        body = res_500.json()
        assert body["detail"].startswith("Internal error (")
        assert "Traceback" not in res_500.text

        long_msg = "M" * 900
        long_src = "S" * 900
        long_stack = "T" * 3000
        ce = client.post(
            "/api/client-error",
            json={"message": long_msg, "source": long_src, "line": 42, "stack": long_stack},
        )
        assert ce.status_code == 204

    log_file = config.get_data_dir() / "logs" / "server-errors.log"
    assert log_file.is_file()
    lines = [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(lines) >= 2
    srv = next(x for x in lines if x["kind"] == "server")
    assert "[REDACTED]" in srv["message"]
    cli = next(x for x in lines if x["kind"] == "client")
    assert len(cli["message"]) == 500
    assert len(cli["source"]) == 500
    assert len(cli["stack"]) == 2000
