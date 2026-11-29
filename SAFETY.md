# Conductor Safety & Security Model

Conductor treats all model outputs, external specs, and worker edits as untrusted until verified in code.

## 1. Code-Enforced Execution Guardrails

1. **Protected `main` Branch** (`conductor/policy.py`, `conductor/sandbox.py`):
   - Workers execute inside per-task git worktrees checked out on `agent/<task_id>`, never on `main`.
   - `policy.check_git()` blocks destructive or remote git subcommands (`push`, `pull`, `fetch`, `remote`, `clone`, `credential`, `update-ref`, `filter-branch`, `gc`, `prune`, `replace`, `submodule`, `reflog`) and rejects writes to `main` / `refs/heads/main`.
   - Changes integrate first into an `integration` branch, run automated tests, roll back to the last known good SHA on test failure, and only fast-forward `main` on explicit release approval (`grant_approval(run_id, "release", ...)`).

2. **File-Zone Confinement & Path Hygiene** (`conductor/checks.py`, `conductor/gitops.py`):
   - Every task declares allowed relative paths (`zone`). Changed files outside the zone, `.hub/` metadata edits, `..` traversal, absolute paths, and symlinks are rejected and reset before merge.

3. **Secret Scanning & Trace Redaction** (`conductor/policy.py`, `conductor/redact.py`, `conductor/unattended.py`):
   - `scan_task_diff()` scans all added diff lines (`+`) and blocked filenames (`.env`, `.pem`, `.key`, `id_rsa`, credential files) before merge without echoing secret strings.
   - `redact()` masks recognized key prefixes (`AIza...`, `sk-...`, `gsk_...`, `ghp_...`, `github_pat_...`, `crsr_...`, `AKIA...`, `xox[baprs]-...`, PEM headers, `Bearer ...`) and replaces home directory prefixes with `~`.
   - `conductor export-trace` and `POST /api/runs/{id}/export-trace` scan all exported artifacts (`trace.jsonl`, `plan.json`, `report.md`, `summary.json`) and **refuse with exit code 4** if any secret pattern matches.

4. **Hardened Prompt-Injection Scanning** (`conductor/policy.py`):
   - `scan_untrusted_text()` applies Unicode NFKC normalization, strips zero-width and bidirectional override characters (`\u200b`–`\u200f`, `\u202a`–`\u202e`, `\u2066`–`\u2069`, `\ufeff`, soft hyphens), collapses whitespace, and scans for role overrides, system prompt leaks, safety-disable commands (`disable_safety`), main-push bypasses (`push_main`), piped shells, and Base64-encoded instructions (`encoded_instruction`).
   - Plans with injection findings cannot be auto-approved (`run-unattended` exits `4`).

5. **Budgets, Cooperative Stop & Process-Tree Kill** (`conductor/stop.py`, `conductor/proc.py`):
   - Every run enforces attempt caps (`CONDUCTOR_MAX_RUN_ATTEMPTS`) and wall-clock time budgets (`CONDUCTOR_MAX_RUN_SECONDS` / `--budget`).
   - Global Stop (`conductor stop` / UI button / `Ctrl+C`) sets a persistent flag checked between steps and terminates active child process trees (`taskkill /F /T` on Windows).

6. **Tamper-Evident Audit Trail** (`conductor/trace.py`):
   - Every trace event is appended to `data/runs/<run_id>/trace.jsonl` with sequential `seq`, `prev_hash`, and canonical SHA-256 `hash`. `conductor verify` / `GET /api/runs/{id}/trace/verify` detects any deletion, reordering, or edit.

## 2. Local Web Server Hardening (`conductor/server.py`)

- **Loopback only**: Binds strictly to `127.0.0.1`.
- **Host allowlist**: Rejects non-loopback `Host` headers (`127.0.0.1`, `localhost`, `[::1]`) with `403` (DNS rebinding defense).
- **Origin / Referer validation**: Rejects cross-origin `POST`/`PUT`/`PATCH`/`DELETE` requests (`403`).
- **Custom CSRF header**: Every mutating `/api/*` request requires `X-Conductor: 1` (`403` otherwise).
- **Strict request parsing**: Enforces `1,000,000`-byte body cap (`413`) and requires `Content-Type: application/json` for non-empty bodies (`415`).
- **Response security headers**: Sets strict `Content-Security-Policy` (`default-src 'self'; script-src 'self'; style-src 'self'; object-src 'none'; frame-ancestors 'none'`), `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, and `Referrer-Policy: no-referrer`.
- **Desktop shutdown guard**: `POST /api/shutdown` returns `403` unless running inside `conductor desktop`.

## 3. CLI Isolation & Privacy Notes

- **Agent CLIs**: `codex exec --sandbox workspace-write` adds CLI sandboxing; other CLIs (`cursor`, `antigravity`, `claude`, `gemini`, `opencode`) rely on Conductor's isolated worktree + post-execution git/zone/secret/test gates.
- **API Keys**: Environment variables or `.env` are preferred. Keys entered in the dashboard are stored unencrypted in git-ignored `data/keys.json`. Briefs, task prompts, questions, and reviewed diffs leave the machine only when using a live AI brain or CLI.
- **Continuous verification**: Run `conductor trap-pack` (18 built-in adversarial cases + custom traps) and `conductor doctor` anytime to verify all guardrails in code.
