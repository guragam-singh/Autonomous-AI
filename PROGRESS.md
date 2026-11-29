# Conductor Final Batch Progress

Code freeze target: 2026-11-30 18:00 UTC

## Real CLI Usage Tally (Limit: 2 per CLI in this batch)
- `codex` (Codex CLI): 1 / 2 used (via `doctor --agents`; returned `rate_limited` — account usage limit until Dec 28, 2026)
- `agent` (Cursor CLI): 1 / 2 used (via `doctor --agents`; returned `model_not_available` on Free tier default without `auto` / `grok-*` profile)
- `agy` (Antigravity CLI): 1 / 2 used (via `doctor --agents`; `build: ok`, `brain: ok`)

## Known Findings & Limitations (running log)
- `LICENSE` does not exist in the repository root (`do NOT create or edit it; tell user` per prompt Part 7.6 & Hard Rule 9). `conductor doctor` check 11 will flag this until added by the user.
- Inno Setup 6 (`ISCC.exe`) is not installed on this machine (`ISCC` check returned empty). Per Hard Rule 10, installer compilation/live setup test (Part 8.8) requires user permission/installation first.
- `codex` (`codex.EXE`): hit account usage limit during Part 1 `doctor --agents` (`rate_limited`); both worker and brain accurately detected `rate_limited`. Remaining tests on Codex use mocks; reserve final 1 run carefully or skip hammering.
- `cursor` (`agent.CMD`): on the current Free account defaults to an unavailable model unless Grok 4.7 / Grok 4.6 / Auto is configured in `model_profiles`.
- `antigravity` (`agy.EXE`): live `doctor --agents` smoke test PASSED (`build` 33.6s total, `brain` 13.12s).
- `conductor/policy.py` currently has `INJECTION_PATTERNS`, `scan_untrusted_text`, `check_git`, `Budget`, approvals; Part 3 hardens `scan_untrusted_text` with NFKC + zero-width/bidi stripping + base64 scanning + new rules, and Part 3 adds Host/Origin/`X-Conductor`/CSP/size/Content-Type middleware to `conductor/server.py`.

---

## Checklist

### Part 0: Orientation
- [x] Read `pyproject.toml`, `.gitignore`, `.env.example`, `conductor/*`, `tests/*`, `conductor/web/*`
- [x] Confirm `LICENSE` status (missing; user action needed) & `ISCC.exe` status (not installed)
- [x] Write `PROGRESS.md`

### Part 1: Diagnose Everything (`conductor doctor`, `conductor models`)
- [x] 1.1 `conductor doctor [--agents] [--installer] [--no-write]` + `doctor-report.md` (`.gitignore`)
- [x] 1.2 `conductor models [--refresh]`
- [x] 1.3 Run `conductor doctor` loop + fix issues (`tests/test_redact.py` literal, `run_selfcheck_async`, test fix); ran `conductor doctor --agents` (1/2 CLI run used)
- [x] 1.4 Verify tier -> model flags reach CLI command (tests + fake agent; `pytest -q` 141 passed)

### Part 2: Multi-Agent Assignment & Opt-in Parallel Execution
- [x] 2.1 `settings.py`: `max_parallel` (1-4), `role_preferences`
- [x] 2.2 `usage.py` (14-day counters, `record_worker`, `record_brain`, `record_rate_limit`, `parse_retry_after`)
- [x] 2.3 `Task.agent` field in `plan.py`
- [x] 2.4 `assign.py` (`assign_agents`, `eligible_agents`)
- [x] 2.5 `engine.py` multi-worker map, per-task failover, `"worker"` event field, persist `task.agent`
- [x] 2.6 Parallel execution loop with `plan_lock`, `worktree_lock`, `integration_lock`, per-agent mutex, abort/stop handling
- [x] 2.7 API (`/execute` `workers`/`max_parallel`, `assignment-preview`, `PUT /tasks/{id}/agent`, `GET /api/usage`)
- [x] 2.8 `report.py` (`Agent` column, `Workers:` header)
- [x] 2.9 Tests (`tests/test_part2_parallel.py` 5 passed + `tests/test_engine.py` 18 passed)

### Part 3: Security Hardening of Local Server & Injection Scan
- [x] 3.1 Host/Origin/`X-Conductor`/CSP/nosniff/DENY/no-referrer middleware (`SecurityMiddleware` in `server.py`)
- [x] 3.2 `mimetypes.add_type` for `.js`, `.mjs` & `.css` on startup
- [x] 3.3 1,000,000-byte body cap (413) & JSON Content-Type check (415)
- [x] 3.4 `X-Conductor: 1` in dashboard & `tests/conftest.py` (`CONDUCTOR_TESTING=1`)
- [x] 3.5 `policy.py` NFKC + zero-width/bidi strip + base64 decode scan + `disable_safety`/`push_main` rules
- [x] 3.6 `POST /api/shutdown` (desktop mode only) & `GET /api/heartbeat`
- [x] 3.7 Tests (`tests/test_part3_security.py`) + `pytest -q` (144 passed)

### Part 4: Unattended Run, Trace Export, Replay
- [x] 4.1 `conductor run-unattended SPEC_FILE ...` (contextvar brain mock, policy approvals, budgets, Ctrl+C, exit codes 0-4)
- [x] 4.2 `conductor export-trace RUN_ID` & `POST /api/runs/{id}/export-trace` with secret scan refusal (exit 4)
- [x] 4.3 `events_text.py` (`describe_event`, `EVENT_TYPES`)
- [x] 4.4 `conductor replay RUN_ID [--speed N] [--from-seq N]` & `GET /api/runs/{id}/trace`
- [x] 4.5 `examples/task-tracker.md` & `examples/habit-notes.md`
- [x] 4.6 Tests (`tests/test_part4_unattended.py`) + `pytest -q` (147 passed)

### Part 5: Mission Control UI
- [x] 5.1 ES-module layout under `conductor/web/` (`css/`, `js/`), `pyproject.toml` package data
- [x] 5.2 Design tokens (`css/tokens.css`, dark/light `[data-theme="light"]`, HSL agent palette)
- [x] 5.3 Layout, responsive drawer sidebar, top bar, nav, empty states
- [x] 5.4 Mission Control view (hero, summary cards, pipeline ribbon, DAG SVG flow, Agent Gantt lanes, Agents & limits, friendly activity feed + Advanced raw stream toggle)
- [x] 5.5 Task drawer (`GET /api/runs/{id}/tasks/{task_id}`)
- [x] 5.6 Plan tab (`Plan with AI`, Ask/Research, pin agent, auto-assign preview, advanced testing scenario)
- [x] 5.7 Report tab (`GET /files`, `POST /open-folder`, export trace, markdown renderer, release)
- [x] 5.8 Replay tab (shared reducer/components, play/pause, 1x/4x/16x, scrubber, next problem)
- [x] 5.9 UX polish (onboarding, tooltips, toasts, confirmDialog, title/favicon, optional Notification, shortcuts, Duplicate run, skeletons, `?selftest=1`)
- [x] 5.10 Pure reducer `js/store.js`
- [x] 5.11 Backend endpoints (`GET /api/status` desktop flag, `tasks/{id}`, `files`, `open-folder`) & validation
- [x] 5.12 Static & API tests (`tests/test_part5_ui_api.py`, updated `tests/test_web_static.py`)

### Part 6: Trap Pack Harness
- [x] 6.1 `trap_pack.py` & `conductor trap-pack`
- [x] 6.2 Discovery (skip README/RESULTS/hidden, 200k cap, missing dir message)
- [x] 6.3 8 objective invariant checks per sample + verify_trace
- [x] 6.4 All 18 built-in adversarial samples (runtime-constructed fake keys)
- [x] 6.5 `trap-pack/RESULTS.md` + `traces/trap-pack/results.json`
- [x] 6.6 Tests (`tests/test_part6_trap_pack.py`, 18/18 passed) + `pytest -q` (149 passed)

### Part 7: Documentation & Repo Hygiene
- [x] 7.1 `README.md` full rewrite (pitch, diagram, Quickstart, Mock vs Real, Troubleshooting, `TODO(user):` placeholders)
- [x] 7.2 `AGENT.md`
- [x] 7.3 `SAFETY.md`
- [x] 7.4 Fresh-clone Quickstart verification outside repo (`104.97s`, `check=0`, `selfcheck=0`) recorded in `README.md`
- [x] 7.5 `DEMO.md` (3-min video shot list & submission checklist)
- [x] 7.6 `.gitignore` hygiene check
- [x] 7.7 Tests (`tests/test_part7_docs.py`) + verifying with `pytest -q`

### Part 8: Windows Installer & Desktop Launcher
- [x] 8.1 `conductor desktop` (`conductor/desktop.py`, `conductor/__main__.py`, `--version`, heartbeat auto-exit, pythonw logging)
- [x] 8.2 `installer/bootstrap.ps1`
- [x] 8.3 `installer/launcher/Conductor.cmd` & `Repair.cmd`
- [x] 8.4 `installer/Conductor.iss` + generated `installer/conductor.ico`
- [x] 8.5 `installer/build.ps1`, `installer/make_icon.py`, `installer/README.md`
- [x] 8.6 Packaging & wheel contents check (all modules & `conductor/web/{css,js}` included)
- [x] 8.7 Static & unit tests (`tests/test_part8_installer.py`) + PowerShell AST parser check
- [ ] 8.8 Live Inno Setup build/install/uninstall test (deferred per Hard Rule 10: `ISCC.exe` not installed on machine)

### Part 9: Final Audit, Diagnostics & Handoff
- [x] 9.1 Security grep/AST audit: `SHELL_TRUE: []`, `BAD_SINKS: []`, `SECRET_HITS: []`
- [x] 9.2 Final execution battery: `selfcheck` PASS, `trap-pack` 18/18 PASS, `run-unattended --mock --release --export traces` (`run_20261129-105431_4ed7`) EXIT 0, `replay` EXIT 0, `doctor` 10 PASS / 1 FAIL (`LICENSE missing` only), `quickstart` `104.97s` (`check=0`, `selfcheck=0`), wheel packaging verified; final full `pytest -q` run triggered
- [x] 9.3 Finalize `PROGRESS.md` & prepare final handoff report (note: real CLI tally stays 1/2 used per CLI; `codex` account limit hits Dec 28, 2026)
