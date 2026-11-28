from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable

import conductor.keys as keys


class FakeLLM:
    """Local OpenAI-compatible HTTP test server (no network calls)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.calls: list[dict[str, Any]] = []
        self._responder: Callable[[str, list[dict[str, Any]]], str] = (
            lambda _model, _messages: "OK"
        )
        parent = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def do_POST(self) -> None:  # noqa: N802
                if self.path != "/chat/completions":
                    self.send_response(404)
                    self.end_headers()
                    return

                length = int(self.headers.get("Content-Length", "0") or 0)
                raw_body = self.rfile.read(length).decode("utf-8", errors="replace")
                payload = json.loads(raw_body) if raw_body else {}
                auth = self.headers.get("Authorization", "")
                token = auth[7:].strip() if auth.startswith("Bearer ") else ""
                model = str(payload.get("model", ""))
                messages = list(payload.get("messages", []))

                with parent._lock:
                    parent.calls.append(
                        {
                            "token": token,
                            "model": model,
                            "message_count": len(messages),
                        }
                    )
                    responder = parent._responder

                if token.startswith("good"):
                    content = responder(model, messages)
                    body = json.dumps(
                        {
                            "choices": [{"message": {"content": content}}],
                            "usage": {"prompt_tokens": 11, "completion_tokens": 7},
                        }
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                if token.startswith("ratelimit429"):
                    body = b'{"error": "rate limit"}'
                    self.send_response(429)
                    self.send_header("Retry-After", "120")
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                if token.startswith("daily"):
                    body = b'{"error": "requests per day quota exceeded"}'
                    self.send_response(429)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                if token.startswith("boom"):
                    body = b'{"error": "internal server error"}'
                    self.send_response(500)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                if token.startswith("garbage"):
                    body = b"not valid json {"
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                if token.startswith("empty"):
                    body = json.dumps(
                        {
                            "choices": [{"message": {"content": ""}}],
                            "usage": {"prompt_tokens": 11, "completion_tokens": 7},
                        }
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                if token.startswith("badrequest"):
                    body = b'{"error": "bad request"}'
                    self.send_response(400)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                body = b'{"error": "unauthorized"}'
                self.send_response(401)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            daemon=True,
        )

    @property
    def url(self) -> str:
        host, port = self._server.server_address
        return f"http://{host}:{port}"

    def set_responder(
        self, fn: Callable[[str, list[dict[str, Any]]], str]
    ) -> None:
        with self._lock:
            self._responder = fn

    def __enter__(self) -> FakeLLM:
        self._thread.start()
        return self

    def __exit__(self, *_args: Any) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2.0)


def configure_fake_providers(monkeypatch: Any, url: str) -> None:
    """Point all provider base_urls at the local FakeLLM server."""
    patched = {
        name: {**cfg, "base_url": url}
        for name, cfg in keys.PROVIDERS.items()
    }
    monkeypatch.setattr(keys, "PROVIDERS", patched)
