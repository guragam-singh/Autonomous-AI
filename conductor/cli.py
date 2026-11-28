from __future__ import annotations

import argparse
import asyncio
import sys

import uvicorn

from conductor.adapters import detect_agents
from conductor.agent_test import run_agent_test
from conductor.config import DEFAULT_PORT, HOST
from conductor.stop import clear_stop, request_stop
from conductor.trace import verify_trace


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="conductor",
        description="Conductor local autonomous build orchestrator",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    ui_parser = subparsers.add_parser("ui", help="Start the local dashboard server")
    ui_parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help=f"Port to listen on (default: {DEFAULT_PORT})",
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

    agent_test_parser = subparsers.add_parser(
        "agent-test",
        help="Run a live smoke test against a configured agent CLI",
    )
    agent_test_parser.add_argument("name", help="Agent name (codex, cursor, antigravity)")
    agent_test_parser.add_argument(
        "--timeout",
        type=float,
        default=180.0,
        help="Timeout in seconds (default: 180)",
    )

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command == "ui":
        url = f"http://{HOST}:{args.port}"
        print(f"Conductor dashboard running at {url}", flush=True)
        uvicorn.run("conductor.server:app", host=HOST, port=args.port)
        return 0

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
            print(f"{agent['name']}: found={found_str} path={path_str} version={ver_str}")
        return 0

    if args.command == "agent-test":
        try:
            res = asyncio.run(run_agent_test(args.name, timeout=args.timeout))
        except ValueError as exc:
            print(f"agent-test {args.name}: FAIL")
            print(f"error: {exc}")
            return 1

        verdict = "OK" if res["ok"] else "FAIL"
        print(f"agent-test {args.name}: {verdict}")
        print(f"status: {res['status']}")
        print(f"message: {res['message']}")
        print(f"seconds: {res['seconds']}")
        print(f"unexpected: {res['unexpected']}")
        if res["output_tail"]:
            print(f"output_tail:\n{res['output_tail']}")
        return 0 if res["ok"] else 1

    parser.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
