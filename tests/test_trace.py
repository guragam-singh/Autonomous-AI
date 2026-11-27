from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from conductor.config import get_runs_dir
from conductor.trace import append_record, read_records, verify_trace

RUN_ID = "run_20261128-120000_abcd"


@pytest.fixture(autouse=True)
def _temp_data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONDUCTOR_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("CONDUCTOR_SELFTEST_DELAY", "0.05")


def test_valid_chain_after_five_appends() -> None:
    for i in range(5):
        append_record(RUN_ID, "step", "system", {"i": i})

    records = read_records(RUN_ID)
    assert len(records) == 5
    assert records[0]["prev_hash"] == "0" * 64
    assert [r["seq"] for r in records] == [1, 2, 3, 4, 5]

    result = verify_trace(RUN_ID)
    assert result == {"valid": True, "records": 5, "error": None}


def test_verify_detects_tampered_value() -> None:
    for i in range(5):
        append_record(RUN_ID, "step", "system", {"i": i})

    trace_path = get_runs_dir() / RUN_ID / "trace.jsonl"
    lines = trace_path.read_text(encoding="utf-8").splitlines()
    tampered = json.loads(lines[2])
    tampered["data"]["i"] = 999
    lines[2] = json.dumps(tampered)
    trace_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    result = verify_trace(RUN_ID)
    assert result["valid"] is False
    assert result["error"] is not None
    assert "seq 3" in result["error"]


def test_verify_detects_deleted_middle_line() -> None:
    for i in range(5):
        append_record(RUN_ID, "step", "system", {"i": i})

    trace_path = get_runs_dir() / RUN_ID / "trace.jsonl"
    lines = trace_path.read_text(encoding="utf-8").splitlines()
    del lines[2]
    trace_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    result = verify_trace(RUN_ID)
    assert result["valid"] is False
    assert result["error"] is not None
    assert "seq 3" in result["error"]


def test_verify_missing_trace_file() -> None:
    result = verify_trace(RUN_ID)
    assert result == {
        "valid": False,
        "records": 0,
        "error": "trace file missing",
    }


def test_concurrent_appends_produce_valid_chain() -> None:
    def worker(idx: int) -> dict:
        return append_record(RUN_ID, "concurrent", "system", {"idx": idx})

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(worker, range(20)))

    records = read_records(RUN_ID)
    assert [r["seq"] for r in records] == list(range(1, 21))
    result = verify_trace(RUN_ID)
    assert result == {"valid": True, "records": 20, "error": None}
