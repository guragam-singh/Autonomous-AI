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

## Batch 4: real agents and policy engine

- **Configured agent CLIs (`AGENT_SPECS` in `conductor/adapters.py`)**:
  - `codex` -> `codex exec --sandbox workspace-write` (prompt appended last)
  - `cursor` -> `agent -p --force` (`CURSOR_API_KEY` allowed in env; prompt appended last)
  - `antigravity` -> `agy -p` (prompt appended last)
- **Sandbox note**: Cursor with `--force` and Antigravity headless are less strictly confined than Codex's `--sandbox workspace-write`. Conductor mitigates this by isolating each task inside its own git worktree and enforcing after-the-fact branch, zone, symlink, and secret-scan checks before anything can merge into `integration`.
- **CLI agent checks**:
  - `conductor agents` prints availability and version for each configured CLI.
  - `conductor agent-test <name>` runs a live smoke test inside `data/agent-tests/` (note: this invokes the real CLI and uses a few real requests).
- **Dashboard & worker controls**:
  - Select **Mock (no AI)** or an available agent CLI from the **Worker** dropdown (the **Scenario** selector applies only to `mock`).
  - Raw agent output logs are redacted, capped, and saved under `data/runs/<run_id>/logs/`.
- **Policy rules enforced in code**:
  - **Protected `main`**: `main` cannot be modified during execution; only an explicit user-approved `release` fast-forwards `main` to `integration`.
  - **Secret scan**: added diff lines and sensitive filenames (`.env`, `.pem`, private keys) are blocked before merge without storing secret values.
  - **Injection scan**: specs and plans are scanned for prompt-injection patterns and flagged on the plan.
  - **Budgets**: controlled by `CONDUCTOR_MAX_RUN_ATTEMPTS` (default `12`) and `CONDUCTOR_MAX_RUN_SECONDS` (default `3600.0`), plus `CONDUCTOR_WORKER_TIMEOUT` (default `600.0`).
  - **Approvals & auto-approve**: plans require approval before execution (**Approve plan**, or **Auto-approve (unattended)** when unflagged; auto-approve is refused if injection flags are present), and **Release to main** requires confirmation and release approval.
