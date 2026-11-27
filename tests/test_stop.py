from __future__ import annotations

from pathlib import Path

import pytest

from conductor.config import get_stop_file
from conductor.stop import clear_stop, get_stop_state, request_stop


@pytest.fixture(autouse=True)
def _temp_data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONDUCTOR_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("CONDUCTOR_SELFTEST_DELAY", "0.05")
    clear_stop()
    yield
    clear_stop()


def test_request_and_clear_stop() -> None:
    assert get_stop_state() == {"stop_requested": False, "reason": None}

    state = request_stop("Emergency halt")
    assert state == {"stop_requested": True, "reason": "Emergency halt"}
    assert get_stop_file().exists()
    assert get_stop_state() == {"stop_requested": True, "reason": "Emergency halt"}

    cleared = clear_stop()
    assert cleared == {"stop_requested": False, "reason": None}
    assert not get_stop_file().exists()


def test_manual_stop_file_triggers_stop_state() -> None:
    stop_file = get_stop_file()
    stop_file.write_text("Manual terminal stop\n", encoding="utf-8")

    state = get_stop_state()
    assert state["stop_requested"] is True
    assert state["reason"] == "Manual terminal stop"
