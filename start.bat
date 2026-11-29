@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\conductor.exe" (
  echo The virtual environment is missing. Run: python -m venv .venv
  echo Then: .venv\Scripts\pip install -e .
  pause
  exit /b 1
)
call ".venv\Scripts\conductor.exe" ui --open
