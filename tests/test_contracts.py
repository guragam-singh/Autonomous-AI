from __future__ import annotations

from pathlib import Path

import pytest

from conductor.contracts import render_contract
from conductor.planner import mock_plan
from conductor.stop import clear_stop


@pytest.fixture(autouse=True)
def _env_setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONDUCTOR_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("CONDUCTOR_SIM_DELAY", "0.01")
    clear_stop()
    yield
    clear_stop()


def test_render_contract_for_t2_is_deterministic() -> None:
    plan = mock_plan()
    t2 = next(t for t in plan.tasks if t.id == "T2")

    first = render_contract(t2, plan)
    second = render_contract(t2, plan)

    assert first == second
    assert "web/" in first
    assert "Page lists tasks from the API" in first
    assert "## Zones owned by other tasks (do not touch)" in first
    assert "- T1: api/" in first
    assert "- T3: docs/" in first
