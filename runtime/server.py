"""YUKTEVA local runtime service (Phase 4: wired PARTH/NALA backend).

A loopback-only HTTP/SSE service that the Tauri desktop shell launches as a
sidecar:

* binds to ``127.0.0.1`` on an OS-assigned port by default;
* requires a per-launch bearer token supplied by the parent process;
* exposes the frozen v1 protocol (see ``docs/RUNTIME_PROTOCOL.md``);
* imports PARTH/NALA lazily only when a Phase 4 backend driver needs them.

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
import traceback
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qs, urlparse

from .attachments import MAX_ATTACHMENT_BODY_BYTES, mime_for_name
from .backend import BackendUnavailable, RuntimeBackend
from .protocol import (
    API_AGENTS,
    MAX_BODY_BYTES,
    MAX_IMPORT_BODY_BYTES,
    PROTOCOL_VERSION,
    RUNTIME_VERSION,
    ProtocolError,
    error_payload,
    validate_approval_decision,
    validate_create_conversation,
    validate_identifier,
    validate_import_bundle,
    validate_rename_conversation,
    validate_send_message,
)
from .service import DELTA_FLUSH_SECONDS, SSE_HEARTBEAT_SECONDS, RuntimeService
from .voice import MAX_AUDIO_BYTES, VoiceManager, resolve_voice_dir

TOKEN_ENV = "YUKTEVA_RUNTIME_TOKEN"
JOURNAL_ENV = "YUKTEVA_RUNTIME_JOURNAL"
READY_PREFIX = "YUKTEVA_RUNTIME_READY "
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
DEFAULT_ALLOWED_ORIGINS = frozenset(
    {
        "http://tauri.localhost",
        "https://tauri.localhost",
        "tauri://localhost",
        "http://localhost:1420",
        "http://127.0.0.1:1420",
    }
)
# Error responses close the connection; drain small unread bodies first so the
# OS does not reset the socket while the client is still writing (Windows).
_BODY_DRAIN_LIMIT = 1 << 20


class RuntimeRequestHandler(BaseHTTPRequestHandler):
    """Authenticated JSON + SSE handler for the runtime service."""

    protocol_version = "HTTP/1.1"
    server_version = "yukteva-runtime"
    sys_version = ""
    disable_nagle_algorithm = True

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        """Keep stdout/stderr quiet; the parent captures the ready line only."""

    # -- small helpers -------------------------------------------------- #

    def _allowed_origin(self) -> Optional[str]:
        origin = self.headers.get("Origin")
        if origin and origin in self.server.allowed_origins:
            return origin
        return None

    def _authorized(self) -> bool:
        token = getattr(self.server, "token", "")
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

    def _send_json(
        self,
        status: int,
        payload: dict[str, Any],
        *,
        extra_headers: Optional[dict[str, str]] = None,
    ) -> None:
        body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        if int(status) >= 400:
            # Drain a bounded unread body, then close so no bytes desync a
            # keep-alive connection and clients can read the error cleanly.
            self._discard_unread_body()
            self.close_connection = True
        self.send_response(int(status))
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        origin = self._allowed_origin()
        if origin:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        for name, value in (extra_headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(body)
            except OSError:
                pass

    def _send_bytes(
        self,
        status: int,
        body: bytes,
        content_type: str,
        *,
        extra_headers: Optional[dict[str, str]] = None,
    ) -> None:
        if int(status) >= 400:
            self._discard_unread_body()
            self.close_connection = True
        self.send_response(int(status))
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        origin = self._allowed_origin()
        if origin:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        for name, value in (extra_headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(body)
            except OSError:
                pass

    def _discard_unread_body(self) -> None:
        if getattr(self, "_body_consumed", False):
            return
        raw_length = self.headers.get("Content-Length")
        if not raw_length:
            self._body_consumed = True
            return
        try:
            length = int(raw_length)
        except ValueError:
            return
        if length <= 0 or length > _BODY_DRAIN_LIMIT:
            return
        remaining = length
        try:
            while remaining > 0:
                chunk = self.rfile.read(min(65536, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
            self._body_consumed = True
        except OSError:
            pass

    def _read_json_body(self, max_bytes: int = MAX_BODY_BYTES) -> Any:
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            raise ProtocolError(411, "length_required", "Content-Length header is required")
        try:
            length = int(raw_length)
        except ValueError as exc:
            raise ProtocolError(400, "invalid_request", "Invalid Content-Length header") from exc
        if length < 0:
            raise ProtocolError(400, "invalid_request", "Invalid Content-Length header")
        if length > max_bytes:
            raise ProtocolError(
                413,
                "payload_too_large",
                f"Request body must be at most {max_bytes} bytes",
            )
        raw = self.rfile.read(length) if length else b""
        self._body_consumed = True
        if not raw:
            raise ProtocolError(400, "invalid_json", "Request body must be a JSON object")
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            raise ProtocolError(400, "invalid_json", "Request body must be valid JSON") from exc

    def _read_raw_body(self, max_bytes: int, *, field: str = "audio") -> bytes:
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            raise ProtocolError(411, "length_required", "Content-Length header is required")
        try:
            length = int(raw_length)
        except ValueError as exc:
            raise ProtocolError(400, "invalid_request", "Invalid Content-Length header") from exc
        if length < 0:
            raise ProtocolError(400, "invalid_request", "Invalid Content-Length header")
        if length == 0:
            raise ProtocolError(
                400,
                "invalid_request",
                "Request body must not be empty",
                {"field": field},
            )
        if length > max_bytes:
            raise ProtocolError(
                413,
                "payload_too_large",
                f"Request body must be at most {max_bytes} bytes",
            )
        raw = self.rfile.read(length)
        self._body_consumed = True
        if len(raw) != length:
            raise ProtocolError(400, "invalid_request", "Request body was truncated")
        return raw

    def _method_not_allowed(self, allow: str) -> None:
        self._send_json(
            405,
            error_payload("method_not_allowed", f"Method {self.command} is not allowed here"),
            extra_headers={"Allow": allow},
        )

    # -- HTTP verbs ----------------------------------------------------- #

    def do_OPTIONS(self) -> None:  # noqa: N802 - http.server API
        origin = self._allowed_origin()
        if not origin:
            self._send_json(403, error_payload("forbidden_origin", "Origin is not allowed"))
            return
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", origin)
        self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PATCH, DELETE, OPTIONS")
        self.send_header(
            "Access-Control-Allow-Headers",
            "Authorization, Content-Type, X-Yukteva-Token, Last-Event-ID",
        )
        self.send_header("Access-Control-Max-Age", "600")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802 - http.server API
        self._dispatch("GET")

    def do_HEAD(self) -> None:  # noqa: N802 - http.server API
        self._dispatch("HEAD")

    def do_POST(self) -> None:  # noqa: N802 - http.server API
        self._dispatch("POST")

    def do_PATCH(self) -> None:  # noqa: N802 - http.server API
        self._dispatch("PATCH")

    def do_DELETE(self) -> None:  # noqa: N802 - http.server API
        self._dispatch("DELETE")

    # -- dispatch ------------------------------------------------------- #

    def _dispatch(self, method: str) -> None:
        self._body_consumed = False
        if not self._authorized():
            self._send_json(
                401,
                error_payload("unauthorized", "A valid bearer token is required"),
            )
            return
        try:
            parsed = urlparse(self.path)
            segments = [segment for segment in parsed.path.split("/") if segment]
            query = parse_qs(parsed.query, keep_blank_values=False)
            self._route(method, segments, query)
        except ProtocolError as exc:
            self._send_json(exc.status, exc.payload())
        except BackendUnavailable as exc:
            self._send_json(
                503,
                error_payload("backend_unavailable", exc.message, {"reason": exc.reason}),
            )
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except Exception:
            traceback.print_exc(file=sys.stderr)
            try:
                self._send_json(
                    500,
                    error_payload("internal_error", "The runtime encountered an internal error"),
                )
            except OSError:
                pass

    def _route(self, method: str, segments: list[str], query: dict[str, list[str]]) -> None:
        service: RuntimeService = self.server.service

        if segments == ["health"]:
            if method in ("GET", "HEAD"):
                self._send_json(HTTPStatus.OK, service.health())
            else:
                self._method_not_allowed("GET, HEAD")
            return

        if len(segments) >= 2 and segments[0] == "v1" and segments[1] == "voice":
            self._route_voice(method, segments)
            return

        if len(segments) >= 2 and segments[0] == "v1" and segments[1] == "attachments":
            self._route_attachments(method, segments, service)
            return

        if len(segments) >= 2 and segments[0] == "v1" and segments[1] == "study":
            self._route_study(method, segments, service)
            return

        if len(segments) >= 2 and segments[0] == "v1" and segments[1] == "models":
            self._route_models(method, segments, service)
            return

        if segments == ["v1", "settings"]:
            self._route_settings(method, service)
            return

        if len(segments) >= 2 and segments[0] == "v1" and segments[1] == "conversations":
            self._route_conversations(method, segments, query, service)
            return

        if len(segments) == 3 and segments[:2] == ["v1", "approvals"]:
            approval_id = validate_identifier(segments[2], "approval_id")
            if method != "POST":
                self._method_not_allowed("POST")
                return
            payload = self._read_json_body()
            decision = validate_approval_decision(payload)
            result = service.resolve_approval(approval_id, decision)
            self._send_json(HTTPStatus.OK, result)
            return

        if len(segments) == 4 and segments[:2] == ["v1", "turns"] and segments[3] == "cancel":
            turn_id = validate_identifier(segments[2], "turn_id")
            if method != "POST":
                self._method_not_allowed("POST")
                return
            result = service.cancel_turn(turn_id)
            self._send_json(HTTPStatus.ACCEPTED, result)
            return

        raise ProtocolError(404, "not_found", "Route not found")

    def _route_voice(self, method: str, segments: list[str]) -> None:
        voice: VoiceManager = self.server.voice
        if len(segments) != 3:
            raise ProtocolError(404, "not_found", "Route not found")
        action = segments[2]

        if action == "status":
            if method in ("GET", "HEAD"):
                self._send_json(HTTPStatus.OK, voice.status())
            else:
                self._method_not_allowed("GET, HEAD")
            return

        if action == "transcribe":
            if method != "POST":
                self._method_not_allowed("POST")
                return
            raw = self._read_raw_body(MAX_AUDIO_BYTES)
            result = voice.transcribe(raw)
            self._send_json(HTTPStatus.OK, result)
            return

        if action == "speak":
            if method != "POST":
                self._method_not_allowed("POST")
                return
            payload = self._read_json_body()
            if not isinstance(payload, dict):
                raise ProtocolError(400, "invalid_json", "Request body must be a JSON object")
            if "text" in payload and not isinstance(payload.get("text"), str):
                raise ProtocolError(
                    400,
                    "invalid_request",
                    "text must be a string",
                    {"field": "text"},
                )
            wav = voice.speak(payload.get("text"), payload.get("speed", 1.0))
            self._send_bytes(HTTPStatus.OK, wav, "audio/wav")
            return

        if action == "install":
            if method != "POST":
                self._method_not_allowed("POST")
                return
            payload = self._read_json_body()
            if not isinstance(payload, dict):
                raise ProtocolError(400, "invalid_json", "Request body must be a JSON object")
            component = payload.get("component")
            status = voice.start_install(component)
            self._send_json(
                HTTPStatus.ACCEPTED,
                {"accepted": True, "component": component, "status": status},
            )
            return

        raise ProtocolError(404, "not_found", "Route not found")

    def _route_attachments(
        self, method: str, segments: list[str], service: RuntimeService
    ) -> None:
        if len(segments) == 2:
            if method != "POST":
                self._method_not_allowed("POST")
                return
            payload = self._read_json_body(MAX_ATTACHMENT_BODY_BYTES)
            result = service.upload_attachment(payload)
            self._send_json(HTTPStatus.CREATED, result)
            return

        if len(segments) == 3:
            attachment_id = validate_identifier(segments[2], "attachment_id")
            if method not in ("GET", "HEAD"):
                self._method_not_allowed("GET, HEAD")
                return
            blob = service.get_attachment(attachment_id)
            self._send_bytes(HTTPStatus.OK, blob, mime_for_name(attachment_id))
            return

        raise ProtocolError(404, "not_found", "Route not found")

    def _route_study(
        self, method: str, segments: list[str], service: RuntimeService
    ) -> None:
        actions = {"start", "open", "next", "review", "checklist", "grade", "exam", "off"}
        if len(segments) == 2 or (len(segments) == 3 and segments[2] == "list"):
            if method != "GET":
                self._method_not_allowed("GET")
                return
            self._send_json(HTTPStatus.OK, service.study_state())
            return

        if len(segments) == 3 and segments[2] in actions:
            if method != "POST":
                self._method_not_allowed("POST")
                return
            payload = self._read_json_body()
            if not isinstance(payload, dict):
                raise ProtocolError(400, "invalid_json", "Request body must be a JSON object")
            self._send_json(HTTPStatus.OK, service.study_action(segments[2], payload))
            return

        raise ProtocolError(404, "not_found", "Route not found")

    def _route_models(
        self, method: str, segments: list[str], service: RuntimeService
    ) -> None:
        if len(segments) == 2:
            if method != "GET":
                self._method_not_allowed("GET")
                return
            self._send_json(HTTPStatus.OK, service.list_models())
            return

        if len(segments) == 3 and segments[2] == "current":
            if method != "POST":
                self._method_not_allowed("POST")
                return
            payload = self._read_json_body()
            if not isinstance(payload, dict):
                raise ProtocolError(400, "invalid_json", "Request body must be a JSON object")
            model = payload.get("model")
            if not isinstance(model, str) or not model.strip():
                raise ProtocolError(
                    400, "invalid_request", "model must be a non-empty string", {"field": "model"}
                )
            self._send_json(HTTPStatus.OK, service.set_model(model.strip()))
            return

        if len(segments) == 3 and segments[2] == "unload":
            if method != "POST":
                self._method_not_allowed("POST")
                return
            self._send_json(HTTPStatus.OK, service.unload_model())
            return

        raise ProtocolError(404, "not_found", "Route not found")

    def _route_settings(self, method: str, service: RuntimeService) -> None:
        if method == "GET":
            self._send_json(HTTPStatus.OK, service.get_settings())
            return
        if method != "POST":
            self._method_not_allowed("GET, POST")
            return
        payload = self._read_json_body()
        if not isinstance(payload, dict):
            raise ProtocolError(400, "invalid_json", "Request body must be a JSON object")
        updates: dict[str, Any] = {}
        for field in ("tools", "think"):
            if field in payload:
                value = payload[field]
                if not isinstance(value, bool):
                    raise ProtocolError(
                        400,
                        "invalid_request",
                        f"{field} must be a boolean",
                        {"field": field},
                    )
                updates[field] = value
        self._send_json(HTTPStatus.OK, service.update_settings(**updates))

    def _route_conversations(
        self,
        method: str,
        segments: list[str],
        query: dict[str, list[str]],
        service: RuntimeService,
    ) -> None:
        if len(segments) == 2:
            if method == "GET":
                self._send_json(HTTPStatus.OK, service.list_conversations())
                return
            if method == "POST":
                payload = self._read_json_body()
                validated = validate_create_conversation(payload)
                conversation = service.create_conversation(validated["agent"], validated["title"])
                self._send_json(HTTPStatus.CREATED, conversation)
                return
            self._method_not_allowed("GET, POST")
            return

        conversation_id = validate_identifier(segments[2], "conversation_id")

        if len(segments) == 3:
            if segments[2] == "export":
                if method != "GET":
                    self._method_not_allowed("GET")
                    return
                self._send_json(HTTPStatus.OK, service.export_conversations())
                return
            if segments[2] == "import":
                if method != "POST":
                    self._method_not_allowed("POST")
                    return
                payload = self._read_json_body(MAX_IMPORT_BODY_BYTES)
                validated = validate_import_bundle(payload)
                self._send_json(
                    HTTPStatus.CREATED,
                    service.import_conversations(validated),
                )
                return
            if method == "GET":
                self._send_json(HTTPStatus.OK, service.get_conversation(conversation_id))
                return
            if method == "PATCH":
                payload = self._read_json_body()
                validated = validate_rename_conversation(payload)
                self._send_json(
                    HTTPStatus.OK,
                    service.rename_conversation(conversation_id, validated["title"]),
                )
                return
            if method == "DELETE":
                self._send_json(HTTPStatus.OK, service.delete_conversation(conversation_id))
                return
            self._method_not_allowed("GET, PATCH, DELETE")
            return

        if len(segments) != 4:
            raise ProtocolError(404, "not_found", "Route not found")

        action = segments[3]
        if action == "messages":
            if method == "GET":
                self._send_json(HTTPStatus.OK, service.list_messages(conversation_id))
                return
            if method == "POST":
                payload = self._read_json_body()
                validated = validate_send_message(payload)
                accepted = service.start_turn(conversation_id, validated)
                self._send_json(HTTPStatus.ACCEPTED, accepted)
                return
            self._method_not_allowed("GET, POST")
            return

        if action == "events":
            if method != "GET":
                self._method_not_allowed("GET")
                return
            self._stream_events(conversation_id, query, service)
            return

        raise ProtocolError(404, "not_found", "Route not found")

    def _stream_events(
        self,
        conversation_id: str,
        query: dict[str, list[str]],
        service: RuntimeService,
    ) -> None:
        after_values = query.get("after_event_id")
        after_event_id: Optional[str] = None
        if after_values:
            after_event_id = after_values[-1]
        else:
            header_value = self.headers.get("Last-Event-ID")
            if header_value:
                after_event_id = header_value.strip()
        if after_event_id is not None:
            after_event_id = validate_identifier(after_event_id, "after_event_id")

        conversation = service.get_conversation(conversation_id)
        agent = conversation.get("agent")
        if agent not in API_AGENTS:
            raise ProtocolError(
                500,
                "backend_invalid",
                f"Conversation has an unsupported agent: {agent!r}",
            )

        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-store")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("X-Content-Type-Options", "nosniff")
        origin = self._allowed_origin()
        if origin:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        self.end_headers()
        self.close_connection = True

        try:
            for frame in service.iter_sse(
                conversation_id, agent, after_event_id=after_event_id
            ):
                self.wfile.write(frame)
                self.wfile.flush()
        except OSError:
            # Client disconnected; the turn keeps running and its events stay
            # replayable from the journal.
            return
        except Exception:
            traceback.print_exc(file=sys.stderr)
            return


class RuntimeHTTPServer(ThreadingHTTPServer):
    """Threaded loopback server carrying auth, service and CORS config."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        address: tuple[str, int],
        token: str,
        service: RuntimeService,
        *,
        allowed_origins: Optional[frozenset[str]] = None,
        handler_cls: type[BaseHTTPRequestHandler] = RuntimeRequestHandler,
        voice: Optional[VoiceManager] = None,
    ) -> None:
        if not token:
            raise ValueError("runtime token must be non-empty")
        self.token = token
        self.service = service
        self.voice = voice if voice is not None else VoiceManager()
        self.allowed_origins = DEFAULT_ALLOWED_ORIGINS if allowed_origins is None else frozenset(allowed_origins)
        super().__init__(address, handler_cls)

    def server_close(self) -> None:
        try:
            self.voice.close()
            self.service.close()
        finally:
            super().server_close()


def create_server(
    token: Optional[str] = None,
    host: str = "127.0.0.1",
    port: int = 0,
    *,
    service: Optional[RuntimeService] = None,
    backend: Optional[RuntimeBackend] = None,
    journal_file: Optional[str | os.PathLike[str]] = None,
    delta_flush_seconds: float = DELTA_FLUSH_SECONDS,
    heartbeat_seconds: float = SSE_HEARTBEAT_SECONDS,
    allowed_origins: Optional[frozenset[str]] = None,
    voice: Optional[VoiceManager] = None,
    voice_dir: Optional[str | os.PathLike[str]] = None,
) -> RuntimeHTTPServer:
    """Create (but do not start) a runtime server bound to a loopback host.

    ``port=0`` asks the OS for a free port; read it from ``server.server_port``.
    Tests inject a fake backend/service/journal. Production (``backend is
    None``) uses the real PARTH/NALA backend; pass ``backend=RuntimeBackend()``
    explicitly for the honest unwired backend.
    """
    if host not in _LOOPBACK_HOSTS:
        raise ValueError(f"runtime must bind to a loopback host, got {host!r}")
    effective_token = token if token is not None else secrets.token_urlsafe(32)
    if not effective_token:
        raise ValueError("runtime token must be non-empty")
    if not (0 <= int(port) <= 65535):
        raise ValueError(f"port out of range: {port}")
    if service is None:
        if backend is None:
            from .agents_backend import AgentsBackend

            backend = AgentsBackend(journal_file=journal_file)
            # Warm the lazy agent imports before the ready line so the
            # supervisor's health probe never waits on a cold import.
            backend.warm_up()
        service = RuntimeService(
            backend=backend,
            journal_file=journal_file,
            delta_flush_seconds=delta_flush_seconds,
            heartbeat_seconds=heartbeat_seconds,
        )
    if voice is None:
        effective_voice_dir = voice_dir if voice_dir is not None else resolve_voice_dir(journal_file)
        voice = VoiceManager(voice_dir=effective_voice_dir)
    return RuntimeHTTPServer(
        (host, int(port)),
        effective_token,
        service,
        allowed_origins=allowed_origins,
        voice=voice,
    )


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
    parser.add_argument(
        "--journal-file",
        default=None,
        help=f"turn journal JSONL path (default: ${JOURNAL_ENV} or .jarvis/turn_events.jsonl)",
    )
    args = parser.parse_args(argv)

    generated = False
    token = args.token if args.token is not None else os.environ.get(TOKEN_ENV)
    if not token:
        token = secrets.token_urlsafe(32)
        generated = True
    journal_file = args.journal_file or os.environ.get(JOURNAL_ENV) or None

    # Keep PARTH/NALA operation records beside the turn journal (app-data when
    # launched by the desktop shell) instead of in the install directory.
    from shared.operation_journal import configure_journal_file

    if journal_file is not None:
        op_journal_file = (
            Path(journal_file).expanduser().resolve().parent
            / "operation_journal.jsonl"
        )
    else:
        from shared.turn_journal import _TURN_EVENTS_FILE

        op_journal_file = Path(_TURN_EVENTS_FILE).with_name(
            "operation_journal.jsonl"
        )
    configure_journal_file(op_journal_file)

    try:
        server = create_server(
            token=token,
            host=args.host,
            port=args.port,
            journal_file=journal_file,
        )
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
