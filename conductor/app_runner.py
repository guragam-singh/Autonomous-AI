
"""Automatic dependency installation and backend/frontend launcher for built projects."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
import webbrowser
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from conductor.events import record_event
from conductor.runs import get_run
from conductor.sandbox import integration_worktree, repo_dir
from conductor.trace import validate_run_id

_IMPORT_RE = re.compile(r"^\s*(?:from|import)\s+([A-Za-z_][A-Za-z0-9_]*)", re.MULTILINE)
_FASTAPI_RE = re.compile(r"\bFastAPI\s*\(")
_APP_VAR_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*=\s*FastAPI\s*\(", re.MULTILINE)
_FLASK_RE = re.compile(r"\bFlask\s*\(")
_MAIN_GUARD_RE = re.compile(r'if\s+__name__\s*==\s*[\'"]__main__[\'"]')

# Common third-party top-level import -> pip package name
_PIP_PACKAGE_MAP: dict[str, str] = {
    "fastapi": "fastapi",
    "uvicorn": "uvicorn",
    "pydantic": "pydantic",
    "starlette": "starlette",
    "flask": "flask",
    "jinja2": "jinja2",
    "aiofiles": "aiofiles",
    "httpx": "httpx",
    "requests": "requests",
    "sqlalchemy": "sqlalchemy",
    "sqlmodel": "sqlmodel",
    "python_multipart": "python-multipart",
    "multipart": "python-multipart",
    "dotenv": "python-dotenv",
    "yaml": "pyyaml",
    "bs4": "beautifulsoup4",
    "PIL": "pillow",
    "numpy": "numpy",
    "pandas": "pandas",
}


@dataclass
class RunningApp:
    run_id: str
    project_dir: Path
    url: str
    backend_url: str | None = None
    frontend_url: str | None = None
    installed: list[str] = field(default_factory=list)
    processes: list[subprocess.Popen[bytes]] = field(default_factory=list)

    def alive(self) -> bool:
        return any(p.poll() is None for p in self.processes)

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "running": self.alive(),
            "url": self.url,
            "backend_url": self.backend_url,
            "frontend_url": self.frontend_url,
            "installed": list(self.installed),
            "project_dir": str(self.project_dir),
        }


_running_apps: dict[str, RunningApp] = {}


def _pick_free_port(preferred: int = 0) -> int:
    if preferred > 0:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", preferred))
                return int(s.getsockname()[1])
            except OSError:
                pass
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def resolve_project_root(run_id: str) -> Path:
    """Return the built project folder for run_id (integration worktree or repo)."""
    validate_run_id(run_id)
    get_run(run_id)
    integ = integration_worktree(run_id)
    if integ.is_dir():
        return integ
    repo = repo_dir(run_id)
    if repo.is_dir():
        return repo
    raise FileNotFoundError(f"Project folder for {run_id} not found")


def _find_package_json_dir(root: Path) -> Path | None:
    for rel in ("package.json", "frontend/package.json", "web/package.json", "client/package.json"):
        cand = root / rel
        if cand.is_file():
            return cand.parent
    return None


def _detect_python_packages(root: Path) -> list[str]:
    """Detect third-party Python packages imported in project files (excluding tests/venv)."""
    stdlib_names = getattr(sys, "stdlib_module_names", set())
    local_tops = {p.stem for p in root.iterdir()} | {
        p.name for p in root.iterdir() if p.is_dir()
    }
    needed: list[str] = []
    seen: set[str] = set()

    for py_file in sorted(root.rglob("*.py")):
        parts = py_file.relative_to(root).parts
        if any(part.startswith(".") or part in (".venv", "venv", "node_modules", "__pycache__") for part in parts):
            continue
        if py_file.name.startswith("test_") or py_file.name.endswith("_test.py"):
            continue
        text = py_file.read_text(encoding="utf-8", errors="replace")
        for mod in _IMPORT_RE.findall(text):
            if mod in stdlib_names or mod in local_tops:
                continue
            pkg = _PIP_PACKAGE_MAP.get(mod)
            if pkg and pkg not in seen:
                seen.add(pkg)
                needed.append(pkg)
        if _FASTAPI_RE.search(text) and "uvicorn" not in seen:
            seen.add("uvicorn")
            needed.append("uvicorn")
    return needed


def _detect_asgi_target(root: Path) -> tuple[str, Path] | None:
    """Find a FastAPI ASGI target like ('api.tasks:app', root) if present."""
    candidates = [
        "main.py",
        "app.py",
        "server.py",
        "api/main.py",
        "api/app.py",
        "api/server.py",
        "api/tasks.py",
        "backend/main.py",
        "backend/app.py",
    ]
    seen_paths: set[Path] = set()
    ordered_files: list[Path] = []
    for rel in candidates:
        p = root / rel
        if p.is_file() and p not in seen_paths:
            seen_paths.add(p)
            ordered_files.append(p)
    for p in sorted(root.rglob("*.py")):
        parts = p.relative_to(root).parts
        if any(part.startswith(".") or part in (".venv", "venv", "node_modules", "__pycache__") for part in parts):
            continue
        if p not in seen_paths and not p.name.startswith("test_"):
            ordered_files.append(p)

    for py_file in ordered_files:
        text = py_file.read_text(encoding="utf-8", errors="replace")
        m = _APP_VAR_RE.search(text)
        if m:
            mod = ".".join(py_file.relative_to(root).with_suffix("").parts)
            return f"{mod}:{m.group(1)}", py_file.parent
    return None


def _detect_python_script(root: Path) -> Path | None:
    for rel in ("main.py", "app.py", "server.py", "run.py", "backend/app.py", "backend/main.py"):
        p = root / rel
        if p.is_file():
            text = p.read_text(encoding="utf-8", errors="replace")
            if _FLASK_RE.search(text) or _MAIN_GUARD_RE.search(text):
                return p
    return None


def _detect_static_dir(root: Path) -> Path | None:
    for rel in ("web/index.html", "public/index.html", "dist/index.html", "index.html"):
        p = root / rel
        if p.is_file():
            return p.parent
    return None


def inspect_project_stack(root: Path) -> dict[str, Any]:
    """Inspect a generated project folder and describe its install & run plan."""
    req_files = [
        p
        for p in (root / "requirements.txt", root / "backend" / "requirements.txt", root / "api" / "requirements.txt")
        if p.is_file()
    ]
    pyproject = (root / "pyproject.toml") if (root / "pyproject.toml").is_file() else None
    pkg_json_dir = _find_package_json_dir(root)
    inferred_pkgs = _detect_python_packages(root)
    asgi_target = _detect_asgi_target(root)
    py_script = _detect_python_script(root) if asgi_target is None else None
    static_dir = _detect_static_dir(root)

    return {
        "root": str(root),
        "requirements_files": [str(p) for p in req_files],
        "pyproject": str(pyproject) if pyproject else None,
        "package_json_dir": str(pkg_json_dir) if pkg_json_dir else None,
        "inferred_python_packages": inferred_pkgs,
        "asgi_target": asgi_target[0] if asgi_target else None,
        "python_script": str(py_script) if py_script else None,
        "static_dir": str(static_dir) if static_dir else None,
    }


def _base_python_executable() -> str:
    base = getattr(sys, "_base_executable", None)
    if base and Path(base).is_file():
        return str(base)
    return sys.executable


async def _run_install_cmd(argv: list[str], cwd: Path, timeout: float = 300.0) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(
        *argv,
        cwd=str(cwd),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        out_b, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return 1, "Installation timed out"
    return int(proc.returncode or 0), out_b.decode("utf-8", errors="replace")


async def _ensure_project_deps(root: Path, stack: dict[str, Any]) -> tuple[str, list[str]]:
    """Create project .venv if needed and install Python + Node dependencies."""
    installed: list[str] = []
    needs_python = bool(
        stack["requirements_files"]
        or stack["pyproject"]
        or stack["inferred_python_packages"]
        or stack["asgi_target"]
        or stack["python_script"]
    )

    venv_py = sys.executable
    if needs_python:
        venv_dir = root / ".venv"
        cand_py = (
            venv_dir / "Scripts" / "python.exe"
            if os.name == "nt"
            else venv_dir / "bin" / "python"
        )
        if not cand_py.is_file():
            rc, out = await _run_install_cmd(
                [_base_python_executable(), "-m", "venv", str(venv_dir)],
                cwd=root,
                timeout=120.0,
            )
            if rc != 0:
                raise RuntimeError(f"Failed creating project .venv: {out[-300:]}")
        venv_py = str(cand_py)

        for req_str in stack["requirements_files"]:
            rc, out = await _run_install_cmd(
                [venv_py, "-m", "pip", "install", "-q", "-r", req_str],
                cwd=root,
            )
            if rc != 0:
                raise RuntimeError(f"pip install -r {Path(req_str).name} failed: {out[-300:]}")
            installed.append(f"pip -r {Path(req_str).name}")

        if stack["pyproject"]:
            rc, out = await _run_install_cmd(
                [venv_py, "-m", "pip", "install", "-q", "-e", "."],
                cwd=root,
            )
            if rc != 0:
                raise RuntimeError(f"pip install -e . failed: {out[-300:]}")
            installed.append("pip -e .")

        inferred = stack["inferred_python_packages"]
        if inferred:
            # Check which inferred packages are not yet importable in venv_py
            missing: list[str] = []
            for pkg in inferred:
                mod_name = next((k for k, v in _PIP_PACKAGE_MAP.items() if v == pkg), pkg)
                chk = await _run_install_cmd(
                    [venv_py, "-c", f"import {mod_name}"],
                    cwd=root,
                    timeout=15.0,
                )
                if chk[0] != 0:
                    missing.append(pkg)
            if missing:
                rc, out = await _run_install_cmd(
                    [venv_py, "-m", "pip", "install", "-q", *missing],
                    cwd=root,
                )
                if rc != 0:
                    raise RuntimeError(f"pip install {' '.join(missing)} failed: {out[-300:]}")
                installed.extend(missing)

    pkg_dir_str = stack.get("package_json_dir")
    if pkg_dir_str:
        pkg_dir = Path(pkg_dir_str)
        if not (pkg_dir / "node_modules").is_dir():
            npm_exe = shutil.which("npm.cmd" if os.name == "nt" else "npm")
            if npm_exe:
                rc, out = await _run_install_cmd([npm_exe, "install"], cwd=pkg_dir)
                if rc != 0:
                    raise RuntimeError(f"npm install failed: {out[-300:]}")
                installed.append("npm install")

    return venv_py, installed


async def _wait_for_port(port: int, timeout: float = 15.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.settimeout(0.3)
                s.connect(("127.0.0.1", port))
                return True
            except OSError:
                await asyncio.sleep(0.25)
    return False


def stop_project_app(run_id: str) -> bool:
    """Terminate any running backend/frontend servers launched for run_id."""
    app_entry = _running_apps.pop(run_id, None)
    if app_entry is None:
        return False
    for proc in app_entry.processes:
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=3.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
    return True


def stop_all_project_apps() -> None:
    for rid in list(_running_apps.keys()):
        stop_project_app(rid)


def get_project_app_status(run_id: str) -> dict[str, Any]:
    app_entry = _running_apps.get(run_id)
    if app_entry is None:
        return {"run_id": run_id, "running": False, "url": None}
    if not app_entry.alive():
        _running_apps.pop(run_id, None)
        return {"run_id": run_id, "running": False, "url": None}
    return app_entry.to_dict()


async def launch_project_app(
    run_id: str,
    *,
    open_browser: bool = True,
) -> dict[str, Any]:
    """Install all detected dependencies and launch backend + frontend for run_id."""
    existing = _running_apps.get(run_id)
    if existing is not None and existing.alive():
        if open_browser and os.environ.get("CONDUCTOR_TESTING") != "1":
            webbrowser.open(existing.url)
        return existing.to_dict()

    root = resolve_project_root(run_id)
    stack = inspect_project_stack(root)
    venv_py, installed = await _ensure_project_deps(root, stack)

    processes: list[subprocess.Popen[bytes]] = []
    backend_url: str | None = None
    frontend_url: str | None = None

    try:
        # 1. Start Python backend if detected
        if stack["asgi_target"]:
            b_port = _pick_free_port()
            proc = subprocess.Popen(
                [
                    venv_py,
                    "-m",
                    "uvicorn",
                    stack["asgi_target"],
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(b_port),
                ],
                cwd=str(root),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            processes.append(proc)
            if await _wait_for_port(b_port, timeout=15.0):
                backend_url = f"http://127.0.0.1:{b_port}"
        elif stack["python_script"]:
            b_port = _pick_free_port()
            env = {**os.environ, "PORT": str(b_port)}
            proc = subprocess.Popen(
                [venv_py, stack["python_script"]],
                cwd=str(root),
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            processes.append(proc)
            await asyncio.sleep(1.0)
            backend_url = f"http://127.0.0.1:{b_port}"

        # 2. Start Node frontend dev/start server if package.json exists
        if stack["package_json_dir"]:
            pkg_dir = Path(stack["package_json_dir"])
            pkg_data = json.loads((pkg_dir / "package.json").read_text(encoding="utf-8"))
            scripts = pkg_data.get("scripts") or {}
            script_name = "dev" if "dev" in scripts else ("start" if "start" in scripts else None)
            npm_exe = shutil.which("npm.cmd" if os.name == "nt" else "npm")
            if script_name and npm_exe:
                f_port = _pick_free_port()
                env = {**os.environ, "PORT": str(f_port), "BROWSER": "none"}
                proc = subprocess.Popen(
                    [npm_exe, "run", script_name],
                    cwd=str(pkg_dir),
                    env=env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                processes.append(proc)
                if await _wait_for_port(f_port, timeout=15.0):
                    frontend_url = f"http://127.0.0.1:{f_port}"

        # 3. Fallback static server if HTML exists and no frontend/backend HTTP server bound
        if not backend_url and not frontend_url and stack["static_dir"]:
            s_dir = Path(stack["static_dir"])
            s_port = _pick_free_port()
            proc = subprocess.Popen(
                [venv_py, "-m", "http.server", str(s_port), "--bind", "127.0.0.1"],
                cwd=str(s_dir),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            processes.append(proc)
            if await _wait_for_port(s_port, timeout=10.0):
                frontend_url = f"http://127.0.0.1:{s_port}"

        primary_url = frontend_url or backend_url
        if not primary_url:
            raise RuntimeError("No runnable backend or frontend entry point found in project.")

        entry = RunningApp(
            run_id=run_id,
            project_dir=root,
            url=primary_url,
            backend_url=backend_url,
            frontend_url=frontend_url,
            installed=installed,
            processes=processes,
        )
        _running_apps[run_id] = entry

        record_event(
            run_id,
            "app_launched",
            "system",
            {
                "url": primary_url,
                "backend_url": backend_url,
                "frontend_url": frontend_url,
                "installed": installed[:10],
            },
        )

        if open_browser and os.environ.get("CONDUCTOR_TESTING") != "1":
            webbrowser.open(primary_url)

        return entry.to_dict()
    except Exception:
        for p in processes:
            if p.poll() is None:
                p.kill()
        raise
