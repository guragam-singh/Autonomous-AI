# Conductor

**Conductor** is a local autonomous AI-agent build orchestrator that turns software specifications into verified, human-approved code inside isolated git worktrees, with code-enforced safety guardrails and tamper-evident audit trails.

> **Demo video:** `TODO(user): add link to recorded 3-minute demo video`  
> **Repository:** `TODO(user): replace with final public git URL before submission`

---

## Architecture

```text
  Spec / Planner Chat (CLI Brain, API Keys, or Mock)
         |
         v
  Validated Plan + Injection Scan  ---> [Human / Policy Approval Gate]
         |
         v
  Per-Task Git Worktrees (agent/T1, agent/T2, ...)   [Global Stop + Tree Kill]
         |
         v
  Code-Enforced Gates: Zone -> Secret Scan -> AI Review -> Merge to integration -> Tests (rollback on fail)
         |
         v
  Report + Hash-Chained trace.jsonl  ---> [Explicit Human Release to main]
```

See [AGENT.md](AGENT.md) for the module map and [SAFETY.md](SAFETY.md) for the full guardrail specification.

---

## Quickstart (Under 2 Minutes)

### Option A: Windows Installer (`ConductorSetup.exe`)

1. Download and run `ConductorSetup.exe` (no admin rights or terminal setup required — see [installer/README.md](installer/README.md)).
2. Launch **Conductor** from the Desktop or Start Menu shortcut (`conductor desktop` opens Mission Control in app mode).

### Option B: From Source (Windows PowerShell)

```powershell
# 1. Clone and enter the repository
git clone TODO(user):<repo-url>
cd Autonomous-AI

# 2. Create virtual environment and install Conductor
python -m venv .venv
.\.venv\Scripts\pip.exe install -e ".[dev]"

# 3. Verify environment and offline end-to-end workflow
.\.venv\Scripts\conductor.exe check
.\.venv\Scripts\conductor.exe selfcheck

# 4. Launch Mission Control UI in your browser
.\.venv\Scripts\conductor.exe ui --open
```

> **Measured clean Quickstart time:** Creating a fresh `.venv`, running `pip install -e ".[dev]"`, `conductor check`, and `conductor selfcheck` in a clean copy took **104.97 s** (under 2 minutes).

---

## Mock Mode vs Real AI Mode

| Mode | How to Run | External Keys / CLIs Needed? | Best For |
| --- | --- | --- | --- |
| **Offline Mock (`--mock`)** | `conductor run-unattended examples/task-tracker.md --mock --release --export traces` or select **Mock (no AI)** in UI | None (100% deterministic, zero network calls) | Fast evaluation, CI checks, offline demos |
| **Real CLI / API Brain** | Install Codex (`codex`), Cursor (`agent`), or Antigravity (`agy`), or add API keys in `.env` / Setup | At least one signed-in CLI or API key | Real code generation, multi-agent parallelism, AI diff review |

Tip: Run `.\.venv\Scripts\conductor.exe doctor --agents` to smoke-test every detected coding-agent CLI and print actionable hints for account limits or model availability.

---

## Core CLI Commands

| Command | Purpose |
| --- | --- |
| `conductor ui [--port 8787] [--open]` | Start the local Mission Control server (`127.0.0.1` only) |
| `conductor desktop` | Launch Conductor in windowed desktop mode with heartbeat shutdown |
| `conductor run-unattended SPEC.md [--mock] [--worker NAME] [--budget SEC] [--release] [--export DIR]` | Execute a Markdown spec headlessly (exit codes: `0` pass, `1` error, `2` budget, `3` stopped, `4` safety refusal) |
| `conductor replay RUN_ID [--speed N] [--from-seq N]` | Verify and replay a run trace line-by-line |
| `conductor export-trace RUN_ID [--out DIR]` | Export secret-checked `trace.jsonl`, `plan.json`, `report.md`, and `summary.json` |
| `conductor trap-pack [--dir DIR] [--no-builtin]` | Run 18 built-in adversarial safety traps (+ external traps in `trap-pack/`) |
| `conductor doctor [--agents] [--installer] [--no-write]` | Run 11 local health, safety, trace, and hygiene checks (`doctor-report.md`) |
| `conductor models [--refresh]` | Show live discovered CLI models, saved tier profiles, and CLI flags |
| `conductor verify RUN_ID` | Verify SHA-256 hash chain of `trace.jsonl` |
| `conductor stop` / `conductor resume` | Activate or clear the cooperative Global Stop flag |

---

## Multi-Agent Execution, Tiers & Safety Highlights

- **Per-task agents & model tiers**: Tasks can specify a `tier` (`cheap`, `standard`, `strong`) and target `agent`, or use role-aware automatic assignment (`conductor/assign.py`).
- **Opt-in parallel execution**: Set `max_parallel` (`1`–`4`) to run independent tasks on disjoint worktrees concurrently while serializing merges into `integration`.
- **Adversarial verification**: `conductor trap-pack` validates prompt-injection normalization (NFKC, zero-width/bidi stripping, Base64), secret diff/export blocking, `.env`/key filename blocks, file-zone confinement, protected `main`, budget caps, and stop handling (`18/18` built-ins passing).
- **Demo run & trace artifacts**: See [DEMO.md](DEMO.md) for the 3-minute walkthrough and `traces/` for exported trace bundles.

---

## Troubleshooting

- **`conductor` not found in PowerShell**: Use `.\.venv\Scripts\conductor.exe <cmd>` directly or run `.\.venv\Scripts\Activate.ps1`. You can also double-click `start.bat`.
- **CLI smoke test fails or hits quota**: Run `.\.venv\Scripts\conductor.exe doctor --agents` and `.\.venv\Scripts\conductor.exe models` to inspect failure reasons (`rate_limited`, `model_not_available`, `not_signed_in`) and configured model profiles; inspect `data/logs/agent-test-<name>.json` and `data/logs/server-errors.log`.
- **Inspect or verify a trace**: Run `.\.venv\Scripts\conductor.exe verify <run_id>`.
