from __future__ import annotations

import argparse
import sys

import uvicorn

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

    parser.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
