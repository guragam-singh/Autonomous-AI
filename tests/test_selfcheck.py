from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from conductor.cli import main as cli_main

requires_git = pytest.mark.skipif(
    shutil.which("git") is None,
    reason="git not installed",
)


@requires_git
def test_conductor_selfcheck_passes_all_steps_and_cleans_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sentinel = tmp_path / "keep_data"
    monkeypatch.setenv("CONDUCTOR_DATA_DIR", str(sentinel))

    code = cli_main(["selfcheck"])
    assert code == 0
    out = capsys.readouterr().out
    for step in (
        "create_run",
        "chat_turn",
        "generate_plan",
        "approve_plan",
        "execute",
        "verify_outputs",
        "release",
    ):
        assert f"PASS {step}" in out
    assert not sentinel.exists()
