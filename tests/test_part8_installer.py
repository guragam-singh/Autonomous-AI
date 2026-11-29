from __future__ import annotations

import subprocess
import sys
import time
import zipfile
from pathlib import Path

import pytest

from conductor.desktop import (
    pick_available_port,
    should_auto_shutdown,
)
from conductor.server import reset_heartbeat, set_desktop_mode
from installer.make_icon import build_ico

ROOT = Path(__file__).resolve().parent.parent


def test_desktop_helpers_port_and_heartbeat_logic() -> None:
    p = pick_available_port(0)
    assert p > 0

    now = time.monotonic()
    assert should_auto_shutdown(False, None, now) is False
    assert should_auto_shutdown(True, now - 10.0, now, timeout_seconds=60.0) is False
    assert should_auto_shutdown(True, now - 65.0, now, timeout_seconds=60.0) is True
    reset_heartbeat()
    set_desktop_mode(False, None)


def test_icon_generation_and_installer_files(tmp_path: Path) -> None:
    ico_out = tmp_path / "conductor.ico"
    build_ico(ico_out)
    data = ico_out.read_bytes()
    assert len(data) > 100
    assert data[:4] == b"\x00\x00\x01\x00"  # ICO magic

    iss_path = ROOT / "installer" / "Conductor.iss"
    iss = iss_path.read_text(encoding="utf-8")
    for required in ("PrivilegesRequired=lowest", "[Setup]", "[Files]", "[Icons]", "[Run]", "ConductorSetup"):
        assert required in iss

    for rel in (
        "installer/bootstrap.ps1",
        "installer/build.ps1",
        "installer/make_icon.py",
        "installer/README.md",
        "installer/launcher/Conductor.cmd",
        "installer/launcher/Repair.cmd",
    ):
        assert (ROOT / rel).is_file(), f"Missing {rel}"


def test_powershell_scripts_syntax_valid() -> None:
    for ps_rel in ("installer/bootstrap.ps1", "installer/build.ps1"):
        full = ROOT / ps_rel
        cmd = (
            "$err = $null; $tok = $null; "
            f"[void][System.Management.Automation.Language.Parser]::ParseFile('{full}', [ref]$tok, [ref]$err); "
            "if ($err.Count -gt 0) { $err | ForEach-Object { Write-Error $_.Message }; exit 1 }"
        )
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", cmd],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert res.returncode == 0, f"PS syntax error in {ps_rel}: {res.stderr}"


def test_wheel_packaging_includes_all_modules_and_web_assets(tmp_path: Path) -> None:
    res = subprocess.run(
        [sys.executable, "-m", "pip", "wheel", str(ROOT), "--no-deps", "-w", str(tmp_path)],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert res.returncode == 0, res.stderr + res.stdout
    wheels = list(tmp_path.glob("conductor-*.whl"))
    assert len(wheels) == 1

    with zipfile.ZipFile(wheels[0]) as zf:
        names = set(zf.namelist())

    for expected in (
        "conductor/__main__.py",
        "conductor/desktop.py",
        "conductor/trap_pack.py",
        "conductor/assign.py",
        "conductor/usage.py",
        "conductor/unattended.py",
        "conductor/events_text.py",
        "conductor/doctor.py",
        "conductor/web/index.html",
        "conductor/web/css/tokens.css",
        "conductor/web/css/layout.css",
        "conductor/web/css/components.css",
        "conductor/web/js/main.js",
        "conductor/web/js/store.js",
        "conductor/web/js/api.js",
        "conductor/web/js/ui.js",
    ):
        assert expected in names, f"Missing from built wheel: {expected}"
