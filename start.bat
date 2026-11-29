@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo The virtual environment is missing. Run:
  echo   python -m venv .venv
  echo   .\.venv\Scripts\pip install -e ".[dev]"
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -m conductor ui --open
if errorlevel 1 (
  echo.
  echo Conductor failed to start cleanly.
  pause
  exit /b 1
)
