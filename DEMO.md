# Conductor Hackathon Demo Script (3 Minutes)

Target runtime: **2:50 – 3:00** (1080p clean screen capture, readable font zoom).
Offline backup: swap `--mock` in unattended mode or select **Mock (no AI)** in Mission Control if external API/CLI quotas are unavailable.

---

## Shot List

| Time | Scene | On-Screen Action | Narration Beats |
| --- | --- | --- | --- |
| **0:00 – 0:25** | **Problem & Architecture** | Show Mission Control home screen or `README.md` diagram + terminal side by side. | AI coding CLIs are great in single terminals, until they touch `main`, leak a key, edit outside their scope, or stall mid-run. Conductor orchestrates them like Mission Control: isolated worktrees, policy gates in code, multi-agent failover, and tamper-evident traces. |
| **0:25 – 0:55** | **Adversarial Trap Pack (Live Proof)** | Run `.\.venv\Scripts\conductor.exe trap-pack` in terminal; scroll briefly over `18/18 passed` and open `trap-pack/RESULTS.md`. | Guardrails aren't just prompts. Conductor's Trap Pack hits the orchestrator with 18 real traps: zero-width & base64 prompt injections, AWS/OpenAI/private-key diff leaks, `.env` edits, out-of-zone writes, direct `main` commits, and budget/stop cuts. All 18 pass automatically. |
| **0:55 – 1:45** | **Mission Control Run + Quality Gates** | Launch `.\.venv\Scripts\conductor.exe ui --open` (or `conductor desktop`). Pick/create project folder, open Plan tab -> `Plan with AI` (show 3-task DAG & agent assignment / parallel lanes), Approve Plan, start execution (`test_failure` or live CLI). Watch DAG nodes transition `planned -> running -> review -> merged`, Gantt lane advance, and Global Stop readiness. | Conductor maps each task onto its own git worktree and branch (`agent/T1`, `agent/T2`, `agent/T3`), assigns agents cleanly, monitors zone and secret checks live, rolls back `integration` automatically if tests break, and recovers on retry—without touching `main`. |
| **1:45 – 2:20** | **Report, Trace Replay & Release** | Open **Report** tab (`report.md`, changed files), click **Replay** tab and scrub / play at **4x**, then trigger **Release to main** with confirmation dialog. Alternatively show CLI `conductor run-unattended examples/task-tracker.md --mock --release --export traces` and `conductor replay <run_id> --speed 16`. | Every action writes a SHA-256 hash-chained record in `trace.jsonl`. Judges or teams can export clean, secret-checked trace bundles, replay every gate decision at 16x speed, and fast-forward `main` only after explicit human approval. |
| **2:20 – 3:00** | **Diagnostics, Unattended CLI & Wrap** | Run `.\.venv\Scripts\conductor.exe doctor` and `.\.venv\Scripts\conductor.exe models` in terminal; close on Mission Control green summary banner. | Run `conductor doctor` to validate environment, models, traces, and policies in seconds—or run unattended specs from CI. Conductor turns autonomous coding from guesswork into verified engineering. |

---

## Live Fallback Commands (100% Offline, Deterministic)

```powershell
# 1. Verify environment & safety harness
.\.venv\Scripts\conductor.exe doctor
.\.venv\Scripts\conductor.exe trap-pack

# 2. Full unattended build + release + redacted trace bundle
.\.venv\Scripts\conductor.exe run-unattended examples/task-tracker.md --mock --release --export traces

# 3. Replay latest trace cleanly
.\.venv\Scripts\conductor.exe replay <RUN_ID> --speed 16
```

## Final Submission Checklist

- [ ] `LICENSE` added to repository root by repository owner (`conductor doctor` check 11 verifies it)
- [ ] `TODO(user):` placeholders updated in `README.md` (public repo URL + recorded demo video link)
- [ ] Fresh `pytest -q`, `conductor selfcheck`, `conductor trap-pack`, and `conductor doctor` run after final edits
- [ ] Redacted demo trace committed under `traces/<run_id>/` and `traces/trap-pack/results.json`
- [ ] 3-minute demo video uploaded & linked
