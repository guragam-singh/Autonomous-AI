from __future__ import annotations

import json
import os
import platform
import re
import subprocess
import sys
import time
from pathlib import Path

_PROMPT_PATH_RE = re.compile(r"\.hub/runtime/(T\d+)-prompt\.md")
_ATTEMPT_RE = re.compile(r"^Attempt:\s*(\d+)\s+of\s+\d+", re.MULTILINE)


def main() -> int:
    if len(sys.argv) >= 2 and sys.argv[-1] == "--version":
        print(f"Python {platform.python_version()}")
        return 0

    if len(sys.argv) >= 2 and sys.argv[-1] == "--list-models":
        print("fake-mini")
        print("fake-std")
        print("fake-pro")
        return 0

    args_out = os.environ.get("FAKE_ARGS_FILE", "")
    if args_out:
        Path(args_out).write_text(json.dumps(sys.argv[1:]), encoding="utf-8")

    mode = os.environ.get("FAKE_MODE", "write")
    cwd = Path.cwd()

    if mode == "models_json":
        if "debug" in sys.argv[1:] and "models" in sys.argv[1:]:
            print(
                json.dumps(
                    {
                        "models": [
                            {
                                "slug": "alpha-1",
                                "display_name": "Alpha 1",
                                "visibility": "list",
                                "priority": 2,
                            },
                            {
                                "slug": "beta-mini",
                                "display_name": "Beta Mini",
                                "visibility": "list",
                                "priority": 1,
                            },
                            {
                                "slug": "hidden-x",
                                "visibility": "hidden",
                                "priority": 0,
                            },
                        ]
                    }
                )
            )
            return 0
        print("missing debug models args", file=sys.stderr)
        return 2

    if mode == "models_table":
        print("Available models")
        print("| id | name |")
        print("|----|------|")
        print("| fast-1 | Fast One |")
        print("| old-2 | Old Two (retired) |")
        return 0

    if mode == "pong":
        print("PONG")
        return 0

    if mode == "hello":
        (cwd / "hello.txt").write_bytes(b"hi\n")
        return 0

    if mode == "perm_denied":
        print("Permission denied: tool requires approval", file=sys.stderr)
        return 1

    if mode == "need_variant":
        if "--variant-b" in sys.argv[1:]:
            (cwd / "hello.txt").write_bytes(b"hi\n")
            return 0
        print("permission denied", file=sys.stderr)
        return 1

    if mode == "model_error":
        if "--model" in sys.argv[1:] or "-m" in sys.argv[1:]:
            print("Error: model xyz is not available", file=sys.stderr)
            return 1
        (cwd / "hello.txt").write_bytes(b"hi\n")
        return 0

    if mode == "argv":
        (cwd / "argv.json").write_text(
            json.dumps(sys.argv[1:]), encoding="utf-8"
        )
        return 0

    if mode == "brain":
        record_file = os.environ.get("FAKE_BRAIN_ARGV_OUT", "")
        if record_file:
            Path(record_file).write_text(json.dumps(sys.argv[1:]), encoding="utf-8")
        print(os.environ.get("FAKE_BRAIN_TEXT", "fake brain reply"))
        return 0

    if mode == "rate_limit":
        print("Error: rate limit exceeded (429)", file=sys.stderr)
        return 1

    if mode == "rate_limit_zero":
        print("Notice: quota exceeded for this account (429)")
        return 0

    if mode == "fail":
        print("boom")
        return 3

    if mode == "child":
        child = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"],
            cwd=str(cwd),
        )
        (cwd / "child.pid").write_text(str(child.pid), encoding="utf-8")
        time.sleep(60)
        return 0

    if mode == "env":
        (cwd / "env.txt").write_text(
            "\n".join(sorted(os.environ.keys())) + "\n",
            encoding="utf-8",
        )
        return 0

    if mode == "write":
        from conductor.workers import mock_files

        prompt_arg = sys.argv[-1] if len(sys.argv) >= 2 else ""
        match = _PROMPT_PATH_RE.search(prompt_arg)
        if not match:
            print("missing prompt path", file=sys.stderr)
            return 2
        task_id = match.group(1)
        prompt_file = cwd / f".hub/runtime/{task_id}-prompt.md"
        prompt_text = prompt_file.read_text(encoding="utf-8")
        attempt_match = _ATTEMPT_RE.search(prompt_text)
        attempt = int(attempt_match.group(1)) if attempt_match else 1
        scenario = os.environ.get("FAKE_SCENARIO", "clean")
        files = mock_files(task_id, attempt, scenario)
        for rel_path, content in files.items():
            target = cwd / rel_path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content.encode("utf-8"))
        return 0

    print(f"unknown FAKE_MODE: {mode}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
