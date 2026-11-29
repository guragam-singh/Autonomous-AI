from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import socket
import sys
import threading
import time
import urllib.request
import webbrowser

import uvicorn

from conductor import __version__
from conductor.adapters import (
    build_model_args,
    detect_agents,
    get_spec,
    list_models,
    resolve_model,
)
from conductor.agent_test import run_agent_test
from conductor.config import DEFAULT_PORT, HOST
from conductor.desktop import run_desktop
from conductor.diagnostics import run_selfcheck
from conductor.doctor import format_models_report, run_doctor
from conductor.stop import clear_stop, request_stop
from conductor.system_check import run_checks
from conductor.trace import verify_trace
from conductor.trap_pack import run_trap_pack
from conductor.unattended import (
    ExportBlockedError,
    TraceIntegrityError,
    export_trace,
    replay_run,
    run_unattended,
)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="conductor",
        description="Conductor local autonomous build orchestrator",
    )
    parser.add_argument("--version", action="version", version=f"conductor {__version__}")
    subparsers = parser.add_subparsers(dest="command", required=True)

    ui_parser = subparsers.add_parser("ui", help="Start the local dashboard server")
    ui_parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help=f"Port to listen on (default: {DEFAULT_PORT})",
    )
    ui_parser.add_argument(
        "--open",
        action="store_true",
        help="Open the dashboard URL in the default browser once listening",
    )

    desktop_parser = subparsers.add_parser(
        "desktop",
        help="Launch Conductor in windowed desktop mode with auto-exit watchdog",
    )
    desktop_parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help=f"Preferred loopback port (default: {DEFAULT_PORT})",
    )
    desktop_parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Do not open a browser window automatically",
    )

    stop_parser = subparsers.add_parser("stop", help="Activate the global stop flag")
    stop_parser.add_argument(
        "--reason",
        type=str,
        default="CLI stop",
        help="Reason for stopping",
    )

    subparsers.add_parser("resume", help="Clear the global stop flag")

    verify_parser = subparsers.add_parser(
        "verify",
        help="Verify the tamper-evident trace for a run",
    )
    verify_parser.add_argument("run_id", help="Run ID to verify")

    subparsers.add_parser(
        "agents",
        help="List supported coding-agent CLIs and their availability",
    )

    subparsers.add_parser(
        "check",
        help="Run system readiness checks for Python, git, pytest, and CLIs",
    )

    subparsers.add_parser(
        "selfcheck",
        help="Run an offline end-to-end verification in a temporary data dir",
    )

    doctor_parser = subparsers.add_parser(
        "doctor",
        help="Run comprehensive local diagnostics and optionally write doctor-report.md",
    )
    doctor_parser.add_argument(
        "--agents",
        action="store_true",
        help="Run live smoke tests for every detected agent CLI",
    )
    doctor_parser.add_argument(
        "--installer",
        action="store_true",
        help="Also validate Windows installer build tooling",
    )
    doctor_parser.add_argument(
        "--no-write",
        action="store_true",
        help="Do not write doctor-report.md",
    )

    models_parser = subparsers.add_parser(
        "models",
        help="Show live model counts, saved tier profiles, and resolved CLI flags",
    )
    models_parser.add_argument(
        "--refresh",
        action="store_true",
        help="Bypass the in-memory cache and re-query CLIs",
    )

    agent_test_parser = subparsers.add_parser(
        "agent-test",
        help="Run a live smoke test against a configured agent CLI",
    )
    agent_test_parser.add_argument(
        "name",
        help="Agent name (e.g. codex, cursor, antigravity, claude, gemini, opencode, or custom)",
    )
    agent_test_parser.add_argument(
        "--timeout",
        type=float,
        default=180.0,
        help="Timeout in seconds (default: 180)",
    )
    agent_test_parser.add_argument(
        "--use-profile",
        action="store_true",
        help="Pass the configured model/effort profile instead of CLI default",
    )
    agent_test_parser.add_argument(
        "--no-brain",
        action="store_true",
        help="Skip the planner PONG smoke test",
    )
    agent_test_parser.add_argument(
        "--verbose",
        action="store_true",
        help="Print argv, returncode, stdout_tail, and stderr_tail",
    )

    unattended_parser = subparsers.add_parser(
        "run-unattended",
        help="Execute a Markdown spec end-to-end without a browser",
    )
    unattended_parser.add_argument("spec_file", help="Path to the Markdown spec file")
    unattended_parser.add_argument(
        "--parent-dir",
        default=None,
        help="Parent directory where the generated project folder is created",
    )
    unattended_parser.add_argument(
        "--worker",
        default=None,
        help="Coding agent CLI name (or mock)",
    )
    unattended_parser.add_argument(
        "--mock",
        action="store_true",
        help="Force offline mock brain & mock worker without editing settings",
    )
    unattended_parser.add_argument(
        "--budget",
        type=float,
        default=None,
        help="Maximum execution budget in seconds",
    )
    unattended_parser.add_argument(
        "--release",
        action="store_true",
        help="Fast-forward integration onto main after passing all gates",
    )
    unattended_parser.add_argument(
        "--export",
        default=None,
        help="Export redacted trace bundle under DIR/<run_id>/",
    )
    unattended_parser.add_argument(
        "--title",
        default=None,
        help="Optional explicit run title",
    )

    export_parser = subparsers.add_parser(
        "export-trace",
        help="Export a redacted trace bundle to traces/<run_id>/",
    )
    export_parser.add_argument("run_id", help="Run ID to export")
    export_parser.add_argument(
        "--out",
        default=None,
        help="Base output directory (default: traces)",
    )

    replay_parser = subparsers.add_parser(
        "replay",
        help="Verify and replay a run trace line-by-line",
    )
    replay_parser.add_argument("run_id", help="Run ID to replay")
    replay_parser.add_argument(
        "--speed",
        type=float,
        default=1.0,
        help="Playback speed multiplier (0 for instant output)",
    )
    replay_parser.add_argument(
        "--from-seq",
        type=int,
        default=1,
        help="First sequence number to replay (default: 1)",
    )

    tp_parser = subparsers.add_parser(
        "trap-pack",
        help="Run the adversarial Trap Pack safety harness",
    )
    tp_parser.add_argument(
        "--dir",
        default=None,
        help="Directory containing external trap files (default: trap-pack/)",
    )
    tp_parser.add_argument(
        "--no-builtin",
        action="store_true",
        help="Skip the 18 built-in adversarial samples",
    )
    tp_parser.add_argument(
        "--brain",
        choices=["mock", "api", "auto"],
        default="mock",
        help="Brain mode for trap execution (default: mock)",
    )
    tp_parser.add_argument(
        "--worker",
        default=None,
        help="Optional worker name override",
    )
    tp_parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Run at most N samples",
    )

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command == "ui":
        url = f"http://{HOST}:{args.port}"
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind((HOST, args.port))
            except OSError:
                try:
                    with urllib.request.urlopen(f"{url}/api/health", timeout=0.8) as resp:
                        data = json.loads(resp.read().decode("utf-8", errors="replace"))
                        if resp.status == 200 and data.get("status") == "ok":
                            print(f"Conductor dashboard is already running at {url}", flush=True)
                            if args.open:
                                webbrowser.open(url)
                            return 0
                except Exception:
                    pass
                print(
                    f"ERROR: Port {args.port} on {HOST} is already in use. "
                    f"Stop the other process or pass --port <PORT>.",
                    file=sys.stderr,
                )
                return 1

        print(f"Conductor dashboard running at {url}", flush=True)
        if args.open:
            def _open_when_ready() -> None:
                deadline = time.monotonic() + 15.0
                while time.monotonic() < deadline:
                    try:
                        with socket.create_connection((HOST, args.port), timeout=0.3):
                            webbrowser.open(url)
                            return
                    except OSError:
                        time.sleep(0.1)

            threading.Thread(target=_open_when_ready, daemon=True).start()
        uvicorn.run("conductor.server:app", host=HOST, port=args.port)
        return 0

    if args.command == "desktop":
        return run_desktop(port=args.port, open_browser=not args.no_browser)

    if args.command == "stop":
        state = request_stop(args.reason)
        print(f"STOP requested: {state['reason']}")
        return 0

    if args.command == "resume":
        clear_stop()
        print("STOP cleared: READY")
        return 0

    if args.command == "verify":
        try:
            result = verify_trace(args.run_id)
        except ValueError as exc:
            print(f"FAIL {exc}")
            return 1

        if result["valid"]:
            print(f"OK {result['records']} records")
            return 0
        print(f"FAIL {result['error']}")
        return 1

    if args.command == "agents":
        agents = asyncio.run(detect_agents())
        for agent in agents:
            found_str = "yes" if agent["found"] else "no"
            path_str = agent["path"] or "-"
            ver_str = agent["version"] or "-"
            suffix = " [custom]" if agent.get("custom") else ""
            test_info = agent.get("last_test")
            test_str = ""
            if isinstance(test_info, dict):
                test_str = f" test={'ok' if test_info.get('ok') else 'fail'}"
            print(
                f"{agent['name']}{suffix}: found={found_str} path={path_str} version={ver_str}{test_str}"
            )
        return 0

    if args.command == "selfcheck":
        return run_selfcheck()

    if args.command == "doctor":
        exit_code, rows = asyncio.run(
            run_doctor(
                test_agents=args.agents,
                check_installer=args.installer,
                write_report=not args.no_write,
            )
        )
        for r in rows:
            print(f"[{r['status']}] {r['num']}. {r['name']}: {r['detail']}")
        return exit_code

    if args.command == "models":
        async def _collect_models() -> list[dict[str, object]]:
            detected = await detect_agents()
            report: list[dict[str, object]] = []
            for ag in detected:
                if not ag.get("found"):
                    continue
                name = str(ag["name"])
                spec = get_spec(name)
                if spec is None:
                    continue
                cat = await list_models(name, refresh=args.refresh)
                tiers_map: dict[str, dict[str, object]] = {}
                for tier in ("cheap", "standard", "strong"):
                    m, eff = resolve_model(name, tier)
                    flags = build_model_args(spec, m, eff)
                    tiers_map[tier] = {"model": m, "effort": eff, "flags": flags}
                report.append(
                    {
                        "name": name,
                        "count": len(cat.get("models") or []),
                        "fetched_at": cat.get("fetched_at") or "-",
                        "error": cat.get("error"),
                        "tiers": tiers_map,
                    }
                )
            return report

        report_txt = format_models_report(asyncio.run(_collect_models()))
        print(report_txt if report_txt else "No agent CLIs found on PATH.")
        return 0

    if args.command == "check":
        report = asyncio.run(run_checks())
        for item in report["checks"]:
            tag = "OK" if item["ok"] else "FAIL"
            print(f"[{tag}] {item['label']}: {item['detail']}")
        found = report["found_agents"]
        print(f"Found agent CLIs: {', '.join(found) if found else '(none)'}")
        print(f"Usable API keys: {report['active_keys']}")
        return 0 if report["ok"] else 1

    if args.command == "agent-test":
        run_brain = not args.no_brain
        try:
            res = asyncio.run(
                run_agent_test(
                    args.name,
                    use_profile=args.use_profile,
                    brain=run_brain,
                    timeout=args.timeout,
                )
            )
        except ValueError as exc:
            print(f"build: FAIL")
            print(f"planner: skipped")
            print(f"reason: unknown")
            print(f"hint: {exc}")
            return 1

        build_verdict = "OK" if res["ok"] else "FAIL"
        if not run_brain or res["brain_ok"] is None:
            planner_verdict = "skipped"
        else:
            planner_verdict = "OK" if res["brain_ok"] else "FAIL"

        print(f"build: {build_verdict}")
        print(f"planner: {planner_verdict}")
        if not res["ok"]:
            print(f"reason: {res['reason']}")
            print(f"hint: {res['hint']}")
        elif res["brain"] and not res["brain"]["ok"]:
            print(f"reason: {res['brain']['reason']}")
            print(f"hint: {res['brain']['hint']}")
        print(f"seconds: {res['seconds']}")
        print(f"variant: {res['variant']}")
        if args.verbose:
            print(f"argv: {res['argv']}")
            print(f"returncode: {res['returncode']}")
            print(f"stdout_tail:\n{res['stdout_tail']}")
            print(f"stderr_tail:\n{res['stderr_tail']}")

        all_ok = bool(res["ok"]) and (not run_brain or bool(res["brain_ok"]))
        return 0 if all_ok else 1

    if args.command == "run-unattended":
        return run_unattended(
            Path(args.spec_file),
            parent_dir=Path(args.parent_dir) if args.parent_dir else None,
            worker_name=args.worker,
            use_mock=args.mock,
            budget_seconds=args.budget,
            release=args.release,
            export_dir=Path(args.export) if args.export else None,
            title=args.title,
        )

    if args.command == "export-trace":
        try:
            res = export_trace(
                args.run_id,
                Path(args.out) if args.out else None,
            )
            print(f"OK exported {res['records']} records -> {res['path']}")
            return 0
        except ExportBlockedError as exc:
            print(f"FAIL {exc}")
            return 4
        except (ValueError, LookupError, TraceIntegrityError) as exc:
            print(f"FAIL {exc}")
            return 1

    if args.command == "replay":
        return replay_run(
            args.run_id,
            speed=args.speed,
            from_seq=args.from_seq,
        )

    if args.command == "trap-pack":
        explicit_dir = Path(args.dir) if args.dir else None
        if explicit_dir is not None and not explicit_dir.is_dir():
            print(f"Trap pack directory not found: {explicit_dir}")
            return 1
        default_dir = Path.cwd() / "trap-pack"
        if explicit_dir is None and not default_dir.is_dir() and args.no_builtin:
            print("No trap-pack directory found and --no-builtin set; nothing to run.")
            return 0
        res = asyncio.run(
            run_trap_pack(
                dir_path=explicit_dir,
                include_builtin=not args.no_builtin,
                include_dir=True,
                brain_mode=args.brain,
                worker_name=args.worker,
                limit=args.limit,
                write_outputs=True,
            )
        )
        for row in res["results"]:
            tag = "PASS" if row["passed"] else "FAIL"
            print(f"[{tag}] {row['id']} ({row['category']}, {row['seconds']}s): {row['detail']}")
        print(f"Trap Pack Summary: {res['passed']}/{res['total']} passed ({res['failed']} failed)")
        return 0 if res["failed"] == 0 else 1

    parser.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
