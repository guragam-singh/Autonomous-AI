# Flow-Work

**Flow-Work** is a local autonomous AI build orchestrator that turns software ideas and specifications into tested, working full-stack applications inside isolated git worktrees — with safety gates, multi-agent execution, and automatic dependency installation & browser launch when the build finishes.

---

## What It Does

1. **Plan & Interview**: Describe what you want to build (e.g., a FastAPI + frontend web app), chat with the planner, and generate a dependency-ordered task plan.
2. **Isolated Execution**: Each task runs in its own git worktree (`agent/T1`, `agent/T2`, ...) using your installed coding-agent CLIs (`codex`, `cursor`, `antigravity`, `claude`, `gemini`, `opencode`) or API keys.
3. **Safety & Verification Gates**: Every task passes zone checks, secret scanning, AI diff review, and test checks before merging into `integration` (with automatic rollback on failure).
4. **Automatic Dependency Install & Launch**: Once all tasks merge, Flow-Work automatically installs required Python (`pip` in an isolated `.venv`) and Node (`npm install`) dependencies, starts the backend and frontend servers, and opens the built website in your browser. You can also launch or stop it anytime from **Report & Release**.

---

## Prerequisites

Before running Flow-Work on your laptop, make sure you have:

- **Python 3.11+** ([python.org](https://www.python.org/downloads/))
- **Git** ([git-scm.com](https://git-scm.com/))
- **Node.js & npm** *(optional, needed if your generated projects include a JS/React/Vite frontend)*
- **At least one AI coding CLI or API key**:
  - Installed & signed-in CLI such as **Codex** (`codex`), **Cursor** (`agent`), **Antigravity** (`agy`), **Claude Code** (`claude`), **Gemini CLI** (`gemini`), or **OpenCode** (`opencode`), **or**
  - An API key (`GEMINI_API_KEY`, `GROQ_API_KEY`, `OPENROUTER_API_KEY`, or `CEREBRAS_API_KEY`) added in `.env` or the Setup Wizard.

---

## Quickstart (Run on Your Laptop)

### Windows (PowerShell)

```powershell
# 1. Clone the repository and enter it
git clone https://github.com/guragam-singh/Flow-Work.git
cd Flow-Work

# 2. Create a virtual environment and install Flow-Work
python -m venv .venv
.\.venv\Scripts\pip.exe install -e ".[dev]"

# 3. Verify your local environment
.\.venv\Scripts\conductor.exe check

# 4. Start Flow-Work and open the dashboard in your browser
.\.venv\Scripts\conductor.exe ui --open
```

*(Tip: On Windows you can also double-click `start.bat` after installing.)*

### macOS / Linux

```bash
# 1. Clone the repository and enter it
git clone https://github.com/guragam-singh/Flow-Work.git
cd Flow-Work

# 2. Create a virtual environment and install Flow-Work
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"

# 3. Verify your local environment
.venv/bin/conductor check

# 4. Start Flow-Work and open the dashboard in your browser
.venv/bin/conductor ui --open
```

---

## First-Time Setup in the UI

1. When the dashboard opens at `http://127.0.0.1:8787`, click **Setup & Agents** in the top bar.
2. Click **Run Auto-Setup** to scan your laptop for installed coding-agent CLIs, discover available models, and run quick smoke tests.
3. Under **Coding Agent CLIs & Model Selection**, use the **Model** dropdown (or enter a custom model ID) to pick the exact model you want each CLI to use.
4. *(Optional)* Add API keys under **Optional API Key Pool** or copy `.env.example` to `.env` and fill in your keys.

---

## Running Your First Build

1. Click **+ New Run**, enter a title and describe what you want to build (or choose a folder).
2. In **Plan & Interview**, review or refine the generated task plan.
3. Approve the plan and click **Execute**.
4. Watch progress live in **Mission Control** (`Task Flow`, `Agent Lanes`, `Live Activity & Safety Feed`).
5. When all tasks merge, Flow-Work installs the built app's dependencies, launches the backend/frontend, and opens the finished site in your browser. Use **Report & Release** to re-launch, stop, inspect files, or release to `main`.

---

## Useful CLI Commands

| Command | Purpose |
| --- | --- |
| `conductor ui [--port 8787] [--open]` | Start the local Flow-Work dashboard server (`127.0.0.1` only) |
| `conductor desktop` | Launch Flow-Work in windowed desktop mode with auto-exit watchdog |
| `conductor check` | Check Python, Git, pytest, and detected coding-agent CLIs |
| `conductor doctor --agents` | Smoke-test every detected CLI and print diagnostic hints |
| `conductor models [--refresh]` | List discovered models for each installed CLI |
| `conductor verify <RUN_ID>` | Verify the SHA-256 hash chain of a run's `trace.jsonl` |
| `conductor stop` / `conductor resume` | Trigger or clear the global cooperative stop flag |

---

## Running Tests

```powershell
# Windows
.\.venv\Scripts\pytest.exe -q

# macOS / Linux
.venv/bin/pytest -q
```

---

## Architecture & Safety Docs

- [AGENT.md](AGENT.md) — Module map and codebase architecture
- [SAFETY.md](SAFETY.md) — Guardrails, worktree isolation, secret scanning, and trace verification
- [LICENSE](LICENSE) — MIT License
