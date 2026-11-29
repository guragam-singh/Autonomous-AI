# Conductor Windows Installer

Zero-admin, per-user Windows installer built around Inno Setup 6 (`Conductor.iss`) + PowerShell bootstrap (`bootstrap.ps1`).

## Features

- **Per-user install**: installs into `%LOCALAPPDATA%\Programs\Conductor` without UAC elevation (`PrivilegesRequired=lowest`).
- **One-click launch**: Desktop and Start Menu shortcuts run `launcher\Conductor.cmd`, launching `pythonw.exe -m conductor desktop` directly into Edge/Chrome app mode with no visible terminal window.
- **Self-healing repair**: `Repair` shortcut in Start Menu runs `bootstrap.ps1 -Repair` and logs diagnostics to `%LOCALAPPDATA%\Conductor\bootstrap.log`.
- **Clean window shutdown**: heartbeat watchdog automatically shuts down the local server cleanly 60s after the app window closes, or via **Quit App** inside Mission Control.

## Building `ConductorSetup.exe`

Prerequisites: Python 3.11+ with `pip` + `wheel`, and Inno Setup 6 (`ISCC.exe`).

```powershell
powershell -ExecutionPolicy Bypass -File .\installer\build.ps1
```

To bundle all runtime dependencies offline into `installer\payload\`, pass `-OfflineWheelhouse`:

```powershell
powershell -ExecutionPolicy Bypass -File .\installer\build.ps1 -OfflineWheelhouse
```

The installer output is written to `dist\ConductorSetup.exe`.
