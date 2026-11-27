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

## Batch 3: git sandbox and integrator

- **Requirements**: `git` must be installed and available on `PATH`.
- **Mock worker (`MockWorker`)**: deterministic scripted worker (no AI/LLM calls) that writes demo Task Tracker files (`api/`, `web/`, `docs/`) under three selectable scenarios in the dashboard:
  - `clean`: writes valid files for `T1`, `T2`, `T3`.
  - `test_failure`: `T1` writes a buggy `api/tasks.py` on attempt 1 (causing test rollback) and fixes it on attempt 2.
  - `scope_violation`: `T2` edits `api/tasks.py` outside its zone on attempt 1 (caught by the zone check and reset) and stays in `web/` on attempt 2.
- **Sandbox layout**: each run gets its own isolated git repository in `data/runs/<id>/repo` and worktrees in `data/runs/<id>/worktrees/` (`integration` plus one worktree per task `T1`, `T2`, ...).
- **Branches**: `main` holds only the initial sandbox commit (`.gitignore`, `pytest.ini`, `.hub/contracts/`) and is never modified afterward. Validated task commits are merged into the `integration` branch and verified with `pytest` before advancing the good commit pointer.
- **Inspecting a run's integration branch**:

```powershell
git -C data/runs/<run_id>/repo log --oneline -n 20 integration
git -C data/runs/<run_id>/repo ls-tree -r --name-only integration
```
