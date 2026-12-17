"""YUKTEVA local runtime service (Phase 1 scaffold).

A loopback-only HTTP service that the Tauri desktop shell launches as a
sidecar. Phase 1 deliberately keeps startup minimal and stdlib-only:

* binds to ``127.0.0.1`` on an OS-assigned port by default;
* requires a per-launch bearer token supplied by the parent process;
* exposes ``GET /health`` with an honest capability report;
* does not import PARTH/NALA until turn endpoints are wired (Phases 2-4).

When ready, one line is written to stdout::

    YUKTEVA_RUNTIME_READY {"event": "ready", "host": "127.0.0.1", "port": 51234, ...}

If the token was auto-generated it is included in that line; when the parent
passes ``--token`` or ``YUKTEVA_RUNTIME_TOKEN`` it is not echoed.
"""

from __future__ import annotations

import argparse
import hmac
import json
import os
import secrets
import signal
import sys
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Optional
from urllib.parse import urlparse

RUNTIME_VERSION = "0.1.0"
PROTOCOL_VERSION = 1
TOKEN_ENV = "YUKTEVA_RUNTIME_TOKEN"
READY_PREFIX = "YUKTEVA_RUNTIME_READY "
AGENT_IDS = ("PARTH", "NALA")
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def health_payload() -> dict[str, Any]:
    """Return the honest Phase 1 capability report."""
    return {
        "status": "ok",
        "service": "yukteva-runtime",
        "version": RUNTIME_VERSION,
        "protocol_version": PROTOCOL_VERSION,
        "phase": 1,
        "turns_available": False,
        "agents": {
            agent_id: {"available": False, "reason": "not_wired"}
            for agent_id in AGENT_IDS
        },
    }


class RuntimeRequestHandler(BaseHTTPRequestHandler):
    """Minimal authenticated JSON handler for the runtime service."""

    protocol_version = "HTTP/1.1"
    server_version = "yukteva-runtime"
    sys_version = ""

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        """Keep stdout/stderr quiet; the parent captures the ready line only."""

    def _authorized(self) -> bool:
        server = self.server
        token = getattr(server, "token", "")
        if not token:
            return False
        supplied = ""
        header = self.headers.get("Authorization", "")
        if header.lower().startswith("bearer "):
            supplied = header[7:].strip()
        if not supplied:
            supplied = self.headers.get("X-Yukteva-Token", "").strip()
        if not supplied:
            return False
        return hmac.compare_digest(supplied.encode("utf-8"), token.encode("utf-8"))

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802 - http.server API
        if not self._authorized():
            self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})
            return
        path = urlparse(self.path).path
        if path == "/health":
            self._send_json(HTTPStatus.OK, health_payload())
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})

    def do_POST(self) -> None:  # noqa: N802 - http.server API
        if not self._authorized():
            self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})

    def do_HEAD(self) -> None:  # noqa: N802 - http.server API
        self.do_GET()


class RuntimeHTTPServer(ThreadingHTTPServer):
    """Threaded loopback server carrying the per-launch auth token."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        address: tuple[str, int],
        token: str,
        handler_cls: type[BaseHTTPRequestHandler] = RuntimeRequestHandler,
    ) -> None:
        if not token:
            raise ValueError("runtime token must be non-empty")
        self.token = token
        super().__init__(address, handler_cls)


def create_server(
    token: Optional[str] = None,
    host: str = "127.0.0.1",
    port: int = 0,
) -> RuntimeHTTPServer:
    """Create (but do not start) a runtime server bound to a loopback host.

    ``port=0`` asks the OS for a free port; read it from ``server.server_port``.
    """
    if host not in _LOOPBACK_HOSTS:
        raise ValueError(f"runtime must bind to a loopback host, got {host!r}")
    effective_token = token if token is not None else secrets.token_urlsafe(32)
    if not effective_token:
        raise ValueError("runtime token must be non-empty")
    if not (0 <= int(port) <= 65535):
        raise ValueError(f"port out of range: {port}")
    return RuntimeHTTPServer((host, int(port)), effective_token)


def _install_stop_handlers(server: RuntimeHTTPServer) -> None:
    def stop(_signum: int, _frame: Any) -> None:
        threading.Thread(target=server.shutdown, daemon=True).start()

    for name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, name, None)
        if sig is None:
            continue
        try:
            signal.signal(sig, stop)
        except (ValueError, OSError):
            pass


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="yukteva-runtime", description="YUKTEVA runtime sidecar")
    parser.add_argument("--host", default="127.0.0.1", help="loopback bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=0, help="TCP port (0 = OS-assigned)")
    parser.add_argument(
        "--token",
        default=None,
        help=f"per-launch bearer token (default: ${TOKEN_ENV} or a random token)",
    )
    args = parser.parse_args(argv)

    generated = False
    token = args.token if args.token is not None else os.environ.get(TOKEN_ENV)
    if not token:
        token = secrets.token_urlsafe(32)
        generated = True

    try:
        server = create_server(token=token, host=args.host, port=args.port)
    except (ValueError, OSError) as exc:
        print(f"yukteva-runtime: {exc}", file=sys.stderr)
        return 2

    _install_stop_handlers(server)
    ready: dict[str, Any] = {
        "event": "ready",
        "host": args.host,
        "port": server.server_port,
        "pid": os.getpid(),
        "service": "yukteva-runtime",
        "version": RUNTIME_VERSION,
        "protocol_version": PROTOCOL_VERSION,
    }
    if generated:
        ready["token"] = token
    print(READY_PREFIX + json.dumps(ready, separators=(",", ":")), flush=True)

    try:
        server.serve_forever(poll_interval=0.25)
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
