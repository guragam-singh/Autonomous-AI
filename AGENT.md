# Conductor Agent & Developer Guide

Conductor is a local autonomous AI-agent build orchestrator targeting Python 3.11+ on Windows (PowerShell).

## Architecture Map

| Module | Responsibility |
| --- | --- |
| `conductor/server.py` | FastAPI API, SSE stream (`/api/runs/{id}/events`), static Mission Control UI, loopback security middleware (`Host`, `Origin`, `X-Conductor`, CSP, size/Content-Type limits) |
| `conductor/cli.py` | CLI entry point (`ui`, `desktop`, `run-unattended`, `replay`, `export-trace`, `trap-pack`, `doctor`, `models`, `agents`, `agent-test`, `verify`, `stop`, `resume`) |
| `conductor/desktop.py` | Windowed desktop launcher, Edge/Chrome app mode, heartbeat auto-exit, pythonw file logging |
| `conductor/brain.py` | Unified AI Brain routing (`cli:<agent>`, API key pool, or deterministic `mock`, plus ContextVar `override()`) |
| `conductor/adapters.py` | Known/custom coding-agent CLI registry, live model enumeration, tier-to-flag resolution, rate-limit detection |
| `conductor/assign.py` | Role-aware multi-agent task assignment and 14-day local usage preferences |
| `conductor/usage.py` | Per-agent daily counters (tasks, brain calls, rate limits, `Retry-After` parsing) |
| `conductor/engine.py` | Execution engine: task worktrees, zone/secret/review/test gates, failover, rollback, opt-in parallel lanes |
| `conductor/sandbox.py` | Per-run git repo, `integration` branch, per-task `agent/<id>` worktrees, gated fast-forward release to `main` |
| `conductor/policy.py` | Code-enforced guardrails: protected `main`, secret scan, NFKC/bidi/base64 injection scan, budgets, approvals |
| `conductor/redact.py` | Regex and key-name secret redaction + home-directory shortening (`~`) |
| `conductor/trace.py` | Append-only SHA-256 hash-chained `trace.jsonl` and verification (`verify_trace`) |
| `conductor/unattended.py` | Unattended spec runner, trace exporter, and terminal replay |
| `conductor/trap_pack.py` | Adversarial guardrail verification harness (18 built-in samples + external `.md`/`.txt` discovery) |
| `conductor/doctor.py` | 11-point local health & hygiene check (`conductor doctor`) |

## Coding Rules

- **Windows-first**: Use `pathlib.Path` for paths, pass `encoding="utf-8"` on all text reads/writes, never use `shell=True`, and kill subprocess trees cleanly via `conductor/proc.py`.
- **No unsafe DOM sinks**: Frontend JavaScript under `conductor/web/` must never use `innerHTML`, `outerHTML`, `insertAdjacentHTML`, `document.write`, or inline `<script>` / `<style>` blocks (enforced by CSP and static tests). Render text via `textContent`.
- **No hardcoded model lists**: Model IDs are fetched live from installed CLIs (`adapters.list_models`) or configured in `data/settings.json`.
- **Secret discipline**: Never log, print, or store raw secret values or commit `.env` or real keys. Construct test secret patterns dynamically at runtime.
- **No direct mutations on `main`**: Every task commits inside its isolated worktree under `agent/<task_id>`, passes zone + secret + test checks into `integration`, and only reaches `main` via explicit `release_to_main`.

## Development Checks

Run after any change:

```powershell
.\.venv\Scripts\pytest.exe -q
.\.venv\Scripts\conductor.exe selfcheck
.\.venv\Scripts\conductor.exe trap-pack
.\.venv\Scripts\conductor.exe doctor
```
