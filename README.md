# Autonomous-AI


## Batch 1: running it

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
conductor ui
pytest -q
```

## Batch 2: plan engine

1. Start the dashboard (`conductor ui`), create a run, and click **Create mock plan** to generate the fixed 3-task plan (`T1`, `T2`, `T3`).
2. Click **Start execution** to step through the **simulated** executor (`planned` -> `running` -> `review` -> `merged`). Note: this is a simulation only—no real files are edited, no git commands run, and no real merges happen.
3. Click **STOP** (or run `conductor stop`) at any time to halt execution and return any active task to `planned`. Click **Resume** (or run `conductor resume`), then click **Start execution** again to continue to completion.
4. Run the test suite:

```powershell
pytest -q
```
