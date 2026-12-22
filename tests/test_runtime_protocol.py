"""Phase 2 contract tests for the frozen YUKTEVA runtime v1 protocol.

These tests drive a real loopback HTTP server with an in-memory ``FakeBackend``
driver, exercising journal persistence, SSE framing/replay, delta batching,
cancellation, approvals and honest error paths without importing PARTH/NALA.
"""

from __future__ import annotations

import http.client
import json
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from runtime import protocol  # noqa: E402
from runtime.backend import (  # noqa: E402
    BackendUnavailable,
    RuntimeBackend,
    TurnCancelled,
    TurnRequest,
    TurnResult,
)
from runtime.server import create_server  # noqa: E402
from runtime.service import RuntimeService  # noqa: E402
from shared.turn_journal import TurnJournalPersistenceError  # noqa: E402

TOKEN = "protocol-test-token"
_UNSET = object()


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #

def _echo_handler(backend: "FakeBackend", request: TurnRequest) -> TurnResult:
    parts = ["Echo: ", request.text]
    for part in parts:
        if request.is_cancelled():
            raise TurnCancelled()
        request.emit_delta(part)
    return TurnResult(reply="".join(parts))


class FakeBackend(RuntimeBackend):
    """Minimal backend driver for protocol contract tests."""

    def __init__(
        self,
        turn_handler: Optional[Callable[["FakeBackend", TurnRequest], TurnResult]] = None,
        available: Optional[dict[str, bool]] = None,
    ) -> None:
        self._turn_handler = turn_handler or _echo_handler
        self._available = available or {"PARTH": True, "NALA": True}
        self._lock = threading.Lock()
        self._next = 0
        self.conversations: dict[str, dict[str, Any]] = {}
        self.messages: dict[str, list[dict[str, Any]]] = {}
        self.turn_started = threading.Event()

    def agent_status(self) -> dict[str, dict[str, Any]]:
        return {
            agent: {"available": True} if ok else {"available": False, "reason": "disabled"}
            for agent, ok in self._available.items()
        }

    def list_conversations(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(conv) for conv in self.conversations.values()]

    def get_conversation(self, conversation_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            conv = self.conversations.get(conversation_id)
            return dict(conv) if conv is not None else None

    def create_conversation(self, agent: str, title: str) -> dict[str, Any]:
        with self._lock:
            self._next += 1
            conversation_id = f"conv-{self._next}"
            now = int(time.time())
            conv = {
                "id": conversation_id,
                "title": title,
                "agent": agent,
                "created_at": now,
                "updated_at": now,
            }
            self.conversations[conversation_id] = conv
            self.messages[conversation_id] = []
            return dict(conv)

    def list_messages(self, conversation_id: str) -> Optional[list[dict[str, Any]]]:
        with self._lock:
            messages = self.messages.get(conversation_id)
            if messages is None:
                return None
            return [dict(message) for message in messages]

    def rename_conversation(
        self, conversation_id: str, title: str
    ) -> Optional[dict[str, Any]]:
        with self._lock:
            conv = self.conversations.get(conversation_id)
            if conv is None:
                return None
            conv["title"] = title
            return dict(conv)

    def export_conversations(self) -> dict[str, Any]:
        with self._lock:
            conversations = []
            for conv in self.conversations.values():
                entry = dict(conv)
                entry["messages"] = [dict(m) for m in self.messages.get(conv["id"], [])]
                conversations.append(entry)
            return {
                "version": 1,
                "exported_at": int(time.time()),
                "conversations": conversations,
            }

    def import_conversations(self, conversations: list[dict[str, Any]]) -> dict[str, Any]:
        imported: list[dict[str, Any]] = []
        with self._lock:
            for entry in conversations:
                self._next += 1
                conversation_id = f"conv-{self._next}"
                now = int(time.time())
                conv = {
                    "id": conversation_id,
                    "title": entry.get("title") or "New conversation",
                    "agent": entry["agent"],
                    "created_at": entry.get("created_at") or now,
                    "updated_at": entry.get("updated_at") or now,
                }
                self.conversations[conversation_id] = conv
                self.messages[conversation_id] = [
                    {
                        **message,
                        "id": f"m-{self._next}-{index}",
                        "created_at": message.get("created_at") or now,
                    }
                    for index, message in enumerate(entry.get("messages") or [])
                ]
                imported.append(dict(conv))
        return {"ok": True, "imported": len(imported), "conversations": imported}

    def start_turn(self, request: TurnRequest) -> TurnResult:
        self.turn_started.set()
        now = int(time.time())
        with self._lock:
            self.messages.setdefault(request.conversation_id, []).append(
                {
                    "id": request.user_message_id,
                    "role": "user",
                    "content": request.text,
                    "status": "done",
                    "attachments": [],
                    "created_at": now,
                }
            )
        result = self._turn_handler(self, request)
        with self._lock:
            self.messages.setdefault(request.conversation_id, []).append(
                {
                    "id": request.assistant_message_id,
                    "role": "assistant",
                    "content": result.reply,
                    "status": "done",
                    "attachments": [],
                    "created_at": now + 1,
                }
            )
        return result


def _http(
    port: int,
    method: str,
    path: str,
    payload: Any = _UNSET,
    *,
    token: Optional[str] = TOKEN,
    headers: Optional[dict[str, str]] = None,
    raw: Optional[bytes] = None,
) -> tuple[int, Any, dict[str, str]]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    hdrs: dict[str, str] = {}
    if token is not None:
        hdrs["Authorization"] = f"Bearer {token}"
    body: Optional[bytes] = None
    if raw is not None:
        body = raw
        hdrs["Content-Type"] = "application/json"
    elif payload is not _UNSET:
        body = json.dumps(payload).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    if headers:
        hdrs.update(headers)
    try:
        conn.request(method, path, body=body, headers=hdrs)
        resp = conn.getresponse()
        data = resp.read()
        status = resp.status
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
    finally:
        conn.close()
    parsed = json.loads(data.decode("utf-8")) if data else None
    return status, parsed, resp_headers


class SSEStream:
    """Tiny SSE client that parses frames and ignores comment/heartbeat lines."""

    def __init__(self, port: int, path: str, headers: Optional[dict[str, str]] = None) -> None:
        self.conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        hdrs = {"Authorization": f"Bearer {TOKEN}"}
        if headers:
            hdrs.update(headers)
        self.conn.request("GET", path, headers=hdrs)
        self.resp = self.conn.getresponse()
        self.status = self.resp.status
        self.headers = {k.lower(): v for k, v in self.resp.getheaders()}

    def next_event(self) -> Optional[dict[str, Any]]:
        event_id: Optional[str] = None
        event_name: Optional[str] = None
        data_lines: list[str] = []
        while True:
            raw = self.resp.readline()
            if not raw:
                return None
            line = raw.decode("utf-8").rstrip("\r\n")
            if line == "":
                if data_lines:
                    payload = json.loads("\n".join(data_lines))
                    return {"id": event_id, "event": event_name, "data": payload}
                event_id = None
                event_name = None
                data_lines = []
                continue
            if line.startswith(":"):
                continue
            if line.startswith("id:"):
                event_id = line[3:].strip()
            elif line.startswith("event:"):
                event_name = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].lstrip())

    def collect_until(
        self, stop_types: set[str], limit: int = 200
    ) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        for _ in range(limit):
            event = self.next_event()
            assert event is not None, "SSE stream ended before expected event"
            events.append(event)
            if event["data"].get("type") in stop_types:
                return events
        raise AssertionError(f"did not see any of {stop_types} within {limit} events")

    def close(self) -> None:
        try:
            self.resp.close()
        finally:
            self.conn.close()


def _open_sse(port: int, conversation_id: str, **kwargs: Any) -> SSEStream:
    stream = SSEStream(port, f"/v1/conversations/{conversation_id}/events", **kwargs)
    assert stream.status == 200, (stream.status, stream.headers)
    assert stream.headers["content-type"].startswith("text/event-stream")
    return stream


def _create_conversation(port: int, agent: str = "parth", title: str = "Test") -> dict[str, Any]:
    status, conversation, _ = _http(
        port, "POST", "/v1/conversations", {"agent": agent, "title": title}
    )
    assert status == 201
    return conversation


def _send_message(
    port: int,
    conversation_id: str,
    text: str,
    user_message_id: str = "u-1",
    assistant_message_id: str = "a-1",
) -> dict[str, Any]:
    status, accepted, _ = _http(
        port,
        "POST",
        f"/v1/conversations/{conversation_id}/messages",
        {
            "text": text,
            "user_message_id": user_message_id,
            "assistant_message_id": assistant_message_id,
        },
    )
    assert status == 202, accepted
    return accepted


def _journal_entries(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


@pytest.fixture
def make_server(tmp_path):
    started: list[tuple[Any, threading.Thread]] = []
    counter = 0

    def _make(
        turn_handler: Optional[Callable[[FakeBackend, TurnRequest], TurnResult]] = None,
        *,
        available: Optional[dict[str, bool]] = None,
        delta_flush_seconds: float = 0.05,
        heartbeat_seconds: float = 0.25,
    ):
        nonlocal counter
        counter += 1
        journal_path = tmp_path / f"turn_events_{counter}.jsonl"
        backend = FakeBackend(turn_handler=turn_handler, available=available)
        service = RuntimeService(
            backend=backend,
            journal_file=journal_path,
            delta_flush_seconds=delta_flush_seconds,
            heartbeat_seconds=heartbeat_seconds,
        )
        server = create_server(token=TOKEN, service=service)
        thread = threading.Thread(
            target=server.serve_forever,
            kwargs={"poll_interval": 0.01},
            daemon=True,
        )
        thread.start()
        started.append((server, thread))
        return server, backend, service, journal_path

    yield _make

    for server, thread in started:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


# --------------------------------------------------------------------------- #
# pure protocol tests
# --------------------------------------------------------------------------- #

def test_request_validation_rules():
    assert protocol.validate_identifier("conv-1:a_b.c", "id") == "conv-1:a_b.c"
    for bad in ("", "has space", "a/b", "x" * 129, None, 3):
        with pytest.raises(protocol.ProtocolError) as info:
            protocol.validate_identifier(bad, "id")
        assert info.value.status == 400
        assert info.value.code == "invalid_request"

    assert protocol.validate_create_conversation({"agent": "parth"}) == {
        "agent": "parth",
        "title": "New conversation",
    }
    assert protocol.validate_create_conversation({"agent": "nala", "title": "  "})["title"] == "New conversation"
    truncated = protocol.validate_create_conversation(
        {"agent": "nala", "title": "x" * (protocol.MAX_TITLE_CHARS + 20)}
    )
    assert len(truncated["title"]) == protocol.MAX_TITLE_CHARS

    with pytest.raises(protocol.ProtocolError) as info:
        protocol.validate_create_conversation({"agent": "other"})
    assert info.value.code == "invalid_request"

    assert protocol.validate_rename_conversation({"title": "  Renamed  "}) == {
        "title": "Renamed"
    }
    assert protocol.validate_rename_conversation({"title": "   "})["title"] == "New conversation"
    with pytest.raises(protocol.ProtocolError) as info:
        protocol.validate_rename_conversation({"title": 5})
    assert info.value.code == "invalid_request"

    bundle = protocol.validate_import_bundle(
        {
            "conversations": [
                {
                    "title": "Imported chat",
                    "agent": "parth",
                    "created_at": 100,
                    "updated_at": 200,
                    "messages": [
                        {
                            "role": "user",
                            "content": "hello",
                            "status": "done",
                            "attachments": [{"id": "img-1", "kind": "image", "name": "a.png"}],
                            "created_at": 101,
                            "tool_calls": [{"call_id": "fake"}],
                        },
                        {
                            "role": "assistant",
                            "content": "partial",
                            "status": "streaming",
                            "approvals": [{"approval_id": "pending"}],
                            "usage": {
                                "prompt_tokens": 10,
                                "completion_tokens": 5,
                                "context_limit": 1000,
                            },
                        },
                        {"role": "assistant", "content": "", "status": "streaming"},
                    ],
                }
            ]
        }
    )
    assert len(bundle) == 1
    entry = bundle[0]
    assert entry["title"] == "Imported chat"
    assert entry["created_at"] == 100
    messages = entry["messages"]
    assert [m["role"] for m in messages] == ["user", "assistant", "assistant"]
    assert messages[0]["attachments"][0]["id"] == "img-1"
    assert "tool_calls" not in messages[0]
    # Streaming history is settled honestly; stale approvals are dropped.
    assert messages[1]["status"] == "done"
    assert "approvals" not in messages[1]
    assert messages[1]["usage"]["remaining_tokens"] == 990
    assert messages[2]["status"] == "error"
    assert messages[2]["error"]

    for bad_bundle, field in (
        ({}, "conversations"),
        ({"conversations": [{"agent": "bogus"}]}, "conversations[0].agent"),
        (
            {"conversations": [{"agent": "parth", "messages": [{"role": "tool", "content": "x"}]}]},
            "conversations.messages[0].role",
        ),
        (
            {"conversations": [{"agent": "parth", "messages": "nope"}]},
            "conversations[0].messages",
        ),
        (
            {
                "conversations": [
                    {"agent": "parth", "messages": [{"role": "user", "content": "x" * 40000}]}
                ]
            },
            "conversations.messages[0].content",
        ),
        (
            {"conversations": [{"agent": "parth", "title": "x" * 5}] * 201},
            "conversations",
        ),
    ):
        with pytest.raises(protocol.ProtocolError) as info:
            protocol.validate_import_bundle(bad_bundle)
        assert info.value.code == "invalid_request"
        assert info.value.details["field"] == field

    valid = protocol.validate_send_message(
        {
            "text": "  hello  ",
            "user_message_id": "u-1",
            "assistant_message_id": "a-1",
        }
    )
    assert valid == {
        "agent": None,
        "text": "hello",
        "user_message_id": "u-1",
        "assistant_message_id": "a-1",
    }
    for bad_payload, field in (
        ({"text": " ", "user_message_id": "u-1", "assistant_message_id": "a-1"}, "text"),
        ({"text": "hi", "user_message_id": "u-1", "assistant_message_id": "u-1"}, "assistant_message_id"),
        ({"text": "hi", "user_message_id": "u-1"}, "assistant_message_id"),
        ({"agent": "x", "text": "hi", "user_message_id": "u-1", "assistant_message_id": "a-1"}, "agent"),
        (
            {
                "text": "x" * (protocol.MAX_MESSAGE_CHARS + 1),
                "user_message_id": "u-1",
                "assistant_message_id": "a-1",
            },
            "text",
        ),
    ):
        with pytest.raises(protocol.ProtocolError) as info:
            protocol.validate_send_message(bad_payload)
        assert info.value.status == 400
        assert info.value.details["field"] == field

    with pytest.raises(protocol.ProtocolError) as info:
        protocol.validate_send_message(["not", "an", "object"])
    assert info.value.code == "invalid_json"

    # Additive: image attachments may accompany text or stand alone.
    attached = protocol.validate_send_message(
        {
            "text": "   ",
            "user_message_id": "u-1",
            "assistant_message_id": "a-1",
            "attachments": [{"id": "20260101-abc-photo.png", "kind": "image", "name": " photo.png "}],
        }
    )
    assert attached == {
        "agent": None,
        "text": protocol.DEFAULT_IMAGE_PROMPT,
        "user_message_id": "u-1",
        "assistant_message_id": "a-1",
        "attachments": [
            {"id": "20260101-abc-photo.png", "kind": "image", "name": "photo.png"}
        ],
    }
    for bad_attachments, field in (
        (
            [
                {"id": "a.png", "kind": "image", "name": "a.png"},
                {"id": "b.png", "kind": "image", "name": "b.png"},
            ],
            "attachments",
        ),
        ([{"id": "a.png", "kind": "file", "name": "a.png"}], "attachments.kind"),
        ([{"id": "a.png", "kind": "image", "name": " "}], "attachments.name"),
        ([{"id": "../a.png", "kind": "image", "name": "a.png"}], "attachments.id"),
        ("not-a-list", "attachments"),
    ):
        with pytest.raises(protocol.ProtocolError) as info:
            protocol.validate_send_message(
                {
                    "text": "hi",
                    "user_message_id": "u-1",
                    "assistant_message_id": "a-1",
                    "attachments": bad_attachments,
                }
            )
        assert info.value.status == 400
        assert info.value.details["field"] == field

    assert protocol.validate_approval_decision({"decision": "allow"}) == "allow"
    assert protocol.validate_approval_decision({"decision": "deny"}) == "deny"
    with pytest.raises(protocol.ProtocolError):
        protocol.validate_approval_decision({"decision": "maybe"})
    with pytest.raises(protocol.ProtocolError):
        protocol.validate_approval_decision("allow")


def test_wire_event_mapping_and_sse_framing():
    base = {
        "event_id": "conv-1:2",
        "seq": 2,
        "conversation_id": "conv-1",
        "turn_id": "turn-1",
        "agent_id": "PARTH",
        "timestamp": "2026-12-18T00:00:00Z",
    }

    start = protocol.wire_event_from_journal({**base, "event_type": "turn.start", "data": {}})
    assert start["type"] == "turn.start"
    assert start["data"] == {"agent": "parth"}

    delta = protocol.wire_event_from_journal(
        {
            **base,
            "event_type": "turn.delta",
            "data": {"message_id": "a-1", "text": "hi", "index": 1},
        }
    )
    assert delta["type"] == "message.delta"
    assert delta["data"] == {"message_id": "a-1", "text": "hi"}

    done = protocol.wire_event_from_journal(
        {
            **base,
            "event_type": "turn.done",
            "data": {"result": {"message_id": "a-1", "reply": "hello", "trace": [1]}},
        }
    )
    assert done["type"] == "message.done"
    assert done["data"] == {"message_id": "a-1", "reply": "hello", "trace": [1]}

    error = protocol.wire_event_from_journal(
        {**base, "event_type": "turn.error", "data": {"detail": "boom", "code": "runtime_error"}}
    )
    assert error["type"] == "message.error"
    assert error["data"]["error"] == "boom"
    assert error["data"]["code"] == "runtime_error"

    interrupted = protocol.wire_event_from_journal(
        {
            **base,
            "event_type": "turn.interrupted",
            "data": {"message_id": "a-1", "reason": "user_cancelled"},
        }
    )
    assert interrupted["type"] == "turn.cancelled"
    assert interrupted["data"] == {"message_id": "a-1", "reason": "user_cancelled"}

    confirm = protocol.wire_event_from_journal(
        {
            **base,
            "event_type": "turn.confirm",
            "data": {
                "id": "apr-1",
                "prompt": "Run tests",
                "call_id": "call-1",
                "risk": "high",
                "expires_at": "2026-12-18T00:02:00Z",
            },
        }
    )
    assert confirm["type"] == "approval.request"
    assert confirm["data"] == {
        "approval_id": "apr-1",
        "call_id": "call-1",
        "command": "Run tests",
        "risk": "high",
        "expires_at": "2026-12-18T00:02:00Z",
    }

    resolved = protocol.wire_event_from_journal(
        {
            **base,
            "event_type": "approval.resolved",
            "data": {"approval_id": "apr-1", "decision": "deny"},
        }
    )
    assert resolved["type"] == "approval.resolved"
    assert resolved["data"] == {"approval_id": "apr-1", "decision": "deny"}

    tool_call = protocol.wire_event_from_journal(
        {
            **base,
            "event_type": "tool.call",
            "data": {"call_id": "call-1", "name": "run", "args": {"x": 1}, "status": "running"},
        }
    )
    assert tool_call["type"] == "tool.call"
    assert tool_call["data"]["name"] == "run"

    tool_result = protocol.wire_event_from_journal(
        {
            **base,
            "event_type": "tool.result",
            "data": {"call_id": "call-1", "name": "run", "status": "ok", "summary": "done"},
        }
    )
    assert tool_result["type"] == "tool.result"
    assert tool_result["data"]["summary"] == "done"

    session = protocol.wire_event_from_journal(
        {
            **base,
            "event_type": "session.info",
            "data": {"status": "history_expired", "message": "gone"},
        }
    )
    assert session["type"] == "session.info"
    assert session["data"] == {"status": "history_expired", "message": "gone"}

    frame = protocol.sse_encode(delta).decode("utf-8")
    assert frame.startswith("id: conv-1:2\nevent: message.delta\ndata: ")
    assert frame.endswith("\n\n")

    ephemeral = protocol.synthetic_session_info("conv-1", "history_expired", "gone")
    ephemeral_frame = protocol.sse_encode(ephemeral).decode("utf-8")
    assert "id:" not in ephemeral_frame
    assert ephemeral_frame.startswith("event: session.info\ndata: ")

    assert protocol.sse_comment("ping\nnext") == b": ping next\n\n"


# --------------------------------------------------------------------------- #
# HTTP protocol tests
# --------------------------------------------------------------------------- #

def test_conversation_endpoints_validation_and_health(make_server):
    server, _backend, _service, _journal = make_server()
    port = server.server_port

    status, health, _ = _http(port, "GET", "/health")
    assert status == 200
    assert health["turns_available"] is True
    assert health["mock"] is False
    assert health["agents"] == {"parth": {"available": True}, "nala": {"available": True}}

    status, payload, _ = _http(port, "GET", "/v1/conversations", token=None)
    assert status == 401
    assert payload["error"]["code"] == "unauthorized"

    conversation = _create_conversation(port, "parth", "  My chat  ")
    assert conversation["id"] == "conv-1"
    assert conversation["agent"] == "parth"
    assert conversation["title"] == "My chat"

    status, payload, _ = _http(port, "GET", "/v1/conversations")
    assert status == 200
    assert [c["id"] for c in payload["conversations"]] == ["conv-1"]

    status, payload, _ = _http(port, "GET", "/v1/conversations/conv-1")
    assert status == 200
    assert payload["id"] == "conv-1"

    status, payload, _ = _http(port, "GET", "/v1/conversations/conv-missing")
    assert status == 404
    assert payload["error"]["code"] == "conversation_not_found"

    status, payload, _ = _http(port, "GET", "/v1/conversations/conv-1/messages")
    assert status == 200
    assert payload == {"conversation_id": "conv-1", "messages": [], "last_event_id": None}

    status, payload, _ = _http(
        port,
        "POST",
        "/v1/conversations/conv-1/messages",
        {"text": "hi", "user_message_id": "u-1", "assistant_message_id": "a-1", "agent": "nala"},
    )
    assert status == 400
    assert payload["error"]["code"] == "invalid_request"
    assert payload["error"]["details"]["field"] == "agent"

    status, payload, _ = _http(
        port,
        "POST",
        "/v1/conversations/conv-1/messages",
        {"text": "", "user_message_id": "u-1", "assistant_message_id": "a-1"},
    )
    assert status == 400
    assert payload["error"]["details"]["field"] == "text"

    status, payload, _ = _http(
        port, "POST", "/v1/conversations", raw=b"{not json"
    )
    assert status == 400
    assert payload["error"]["code"] == "invalid_json"

    status, payload, _ = _http(port, "POST", "/v1/conversations", raw=b"[]")
    assert status == 400
    assert payload["error"]["code"] == "invalid_json"

    status, payload, _ = _http(port, "POST", "/v1/conversations", {"agent": "bogus"})
    assert status == 400
    assert payload["error"]["details"]["field"] == "agent"

    oversized = b'{"agent":"parth","title":"' + b"x" * (protocol.MAX_BODY_BYTES + 1) + b'"}'
    status, payload, _ = _http(port, "POST", "/v1/conversations", raw=oversized)
    assert status == 413
    assert payload["error"]["code"] == "payload_too_large"

    nala = _create_conversation(port, "nala", "Engineering")
    assert nala["agent"] == "nala"
    status, payload, _ = _http(port, "GET", "/v1/conversations")
    assert {c["id"] for c in payload["conversations"]} == {"conv-1", "conv-2"}


def test_conversation_rename_export_and_import_routes(make_server):
    server, backend, _service, _journal = make_server()
    port = server.server_port
    conversation = _create_conversation(port, "parth", "Old title")

    status, payload, _ = _http(
        port,
        "PATCH",
        f"/v1/conversations/{conversation['id']}",
        {"title": "  New title  "},
    )
    assert status == 200
    assert payload["title"] == "New title"
    status, payload, _ = _http(port, "GET", f"/v1/conversations/{conversation['id']}")
    assert payload["title"] == "New title"

    status, payload, _ = _http(
        port, "PATCH", "/v1/conversations/conv-missing", {"title": "Nope"}
    )
    assert status == 404
    assert payload["error"]["code"] == "conversation_not_found"

    status, payload, _ = _http(
        port, "PATCH", f"/v1/conversations/{conversation['id']}", {"title": 5}
    )
    assert status == 400
    assert payload["error"]["details"]["field"] == "title"

    status, payload, headers = _http(
        port, "POST", f"/v1/conversations/{conversation['id']}", {"title": "x"}
    )
    assert status == 405
    assert headers["allow"] == "GET, PATCH, DELETE"

    backend.messages[conversation["id"]] = [
        {
            "id": "u-1",
            "role": "user",
            "content": "hello",
            "status": "done",
            "attachments": [{"id": "img-1", "kind": "image", "name": "a.png"}],
            "created_at": 101,
        },
        {
            "id": "a-1",
            "role": "assistant",
            "content": "partial",
            "status": "streaming",
            "tool_calls": [{"call_id": "tool-1"}],
            "approvals": [{"approval_id": "approval-1"}],
            "created_at": 102,
        },
    ]

    status, exported, _ = _http(port, "GET", "/v1/conversations/export")
    assert status == 200
    assert exported["version"] == 1
    assert isinstance(exported["exported_at"], int)
    assert len(exported["conversations"]) == 1
    exported_messages = exported["conversations"][0]["messages"]
    assert [m["role"] for m in exported_messages] == ["user", "assistant"]
    assert exported_messages[0]["attachments"][0]["id"] == "img-1"
    assert exported_messages[1]["content"] == "partial"

    status, payload, headers = _http(port, "POST", "/v1/conversations/export", {})
    assert status == 405
    assert headers["allow"] == "GET"

    bundle = {
        "version": 1,
        "conversations": [
            {
                "title": "Imported chat",
                "agent": "nala",
                "created_at": 100,
                "updated_at": 200,
                "messages": [
                    {
                        "role": "user",
                        "content": "hello",
                        "status": "done",
                        "attachments": [{"id": "img-2", "kind": "image", "name": "b.png"}],
                        "created_at": 101,
                    },
                    {
                        "role": "assistant",
                        "content": "partial",
                        "status": "streaming",
                        "approvals": [{"approval_id": "stale"}],
                        "usage": {
                            "prompt_tokens": 10,
                            "completion_tokens": 5,
                            "context_limit": 1000,
                        },
                    },
                ],
            }
        ],
    }
    status, result, _ = _http(port, "POST", "/v1/conversations/import", bundle)
    assert status == 201
    assert result["ok"] is True
    assert result["imported"] == 1
    imported = result["conversations"][0]
    assert imported["id"] != conversation["id"]
    assert imported["title"] == "Imported chat"
    assert imported["agent"] == "nala"

    status, page, _ = _http(port, "GET", f"/v1/conversations/{imported['id']}/messages")
    assert status == 200
    assert [m["role"] for m in page["messages"]] == ["user", "assistant"]
    assert page["messages"][0]["attachments"][0]["id"] == "img-2"
    assert page["messages"][1]["status"] == "done"
    assert "approvals" not in page["messages"][1]
    assert page["messages"][1]["usage"]["remaining_tokens"] == 990

    status, payload, _ = _http(port, "POST", "/v1/conversations/import", raw=b"{nope")
    assert status == 400
    assert payload["error"]["code"] == "invalid_json"
    status, payload, _ = _http(
        port, "POST", "/v1/conversations/import", {"conversations": [{"agent": "bogus"}]}
    )
    assert status == 400
    assert payload["error"]["details"]["field"] == "conversations[0].agent"

    status, payload, headers = _http(port, "GET", "/v1/conversations/import")
    assert status == 405
    assert headers["allow"] == "POST"


def test_partial_agent_availability_reported_honestly(make_server):
    server, _backend, _service, _journal = make_server(available={"PARTH": False, "NALA": True})
    status, health, _ = _http(server.server_port, "GET", "/health")
    assert status == 200
    assert health["turns_available"] is True
    assert health["agents"]["parth"] == {"available": False, "reason": "disabled"}
    assert health["agents"]["nala"] == {"available": True}


def test_turn_streams_persists_and_replays(make_server):
    server, _backend, _service, journal_path = make_server()
    port = server.server_port
    conversation = _create_conversation(port)
    accepted = _send_message(port, conversation["id"], "hello", "u-1", "a-1")
    assert accepted["accepted"] is True
    assert accepted["conversation_id"] == "conv-1"
    assert accepted["agent"] == "parth"
    assert accepted["turn_id"].startswith("turn-")
    assert accepted["user_message_id"] == "u-1"
    assert accepted["assistant_message_id"] == "a-1"
    assert accepted["stream_url"] == "/v1/conversations/conv-1/events"

    stream = _open_sse(port, "conv-1")
    try:
        events = stream.collect_until({"message.done"})
    finally:
        stream.close()

    types = [event["data"]["type"] for event in events]
    assert types[0] == "turn.start"
    assert types[-1] == "message.done"
    assert "message.delta" in types
    assert events[0]["data"]["data"] == {"agent": "parth"}
    assert events[0]["id"] == "conv-1:1"
    assert events[0]["event"] == "turn.start"

    deltas = "".join(event["data"]["data"]["text"] for event in events if event["data"]["type"] == "message.delta")
    assert deltas == "Echo: hello"
    done = events[-1]["data"]
    assert done["data"]["message_id"] == "a-1"
    assert done["data"]["reply"] == "Echo: hello"

    ids = [event["data"]["event_id"] for event in events]
    assert ids == [f"conv-1:{index}" for index in range(1, len(events) + 1)]
    for event in events:
        assert event["id"] == event["data"]["event_id"]
        assert event["event"] == event["data"]["type"]

    entries = _journal_entries(journal_path)
    assert [entry["event_type"] for entry in entries][0] == "turn.start"
    assert [entry["event_type"] for entry in entries][-1] == "turn.done"
    assert all(entry["agent_id"] == "PARTH" for entry in entries)
    assert all(entry["turn_id"] == accepted["turn_id"] for entry in entries)
    done_event_id = entries[-1]["event_id"]

    status, payload, _ = _http(port, "GET", "/v1/conversations/conv-1/messages")
    assert status == 200
    assert payload["last_event_id"] == done_event_id
    assert [m["role"] for m in payload["messages"]] == ["user", "assistant"]
    assert payload["messages"][0]["content"] == "hello"
    assert payload["messages"][1]["status"] == "done"
    assert payload["messages"][1]["content"] == "Echo: hello"

    # Reconnect with Last-Event-ID: only events after it, no duplicate turn.start.
    stream = _open_sse(port, "conv-1", headers={"Last-Event-ID": "conv-1:1"})
    try:
        replayed = stream.collect_until({"message.done"})
    finally:
        stream.close()
    assert replayed[0]["data"]["event_id"] == "conv-1:2"
    assert all(event["data"]["type"] != "turn.start" for event in replayed)
    assert replayed[-1]["data"]["event_id"] == done_event_id

    # Query parameter form works the same way.
    stream = SSEStream(port, "/v1/conversations/conv-1/events?after_event_id=conv-1:1")
    try:
        assert stream.status == 200
        replayed_query = stream.collect_until({"message.done"})
    finally:
        stream.close()
    assert replayed_query[0]["data"]["event_id"] == "conv-1:2"

    # Unknown/expired cursor is reported honestly, then available history replays.
    stream = _open_sse(port, "conv-1", headers={"Last-Event-ID": "conv-1:999"})
    try:
        expired = stream.collect_until({"message.done"})
    finally:
        stream.close()
    assert expired[0]["data"]["type"] == "session.info"
    assert expired[0]["data"]["event_id"] is None
    assert expired[0]["id"] is None
    assert expired[0]["data"]["data"]["status"] == "history_expired"
    assert [event["data"]["event_id"] for event in expired[1:]] == ids


def test_live_deltas_flush_before_turn_done(make_server):
    gate = threading.Event()

    def handler(_backend: FakeBackend, request: TurnRequest) -> TurnResult:
        request.emit_delta("Hel")
        request.emit_delta("lo")
        assert gate.wait(10)
        request.emit_delta(" world")
        return TurnResult(reply="Hello world")

    server, _backend, _service, _journal = make_server(
        handler, delta_flush_seconds=0.02, heartbeat_seconds=1.0
    )
    port = server.server_port
    conversation = _create_conversation(port)
    _send_message(port, conversation["id"], "go")

    stream = _open_sse(port, conversation["id"])
    try:
        first_delta = stream.collect_until({"message.delta"})
        assert gate.is_set() is False, "turn.done must still be blocked on the gate"
        assert "".join(e["data"]["data"]["text"] for e in first_delta if e["data"]["type"] == "message.delta") == "Hello"
        gate.set()
        rest = stream.collect_until({"message.done"})
    finally:
        gate.set()
        stream.close()

    all_events = first_delta + rest
    deltas = "".join(
        event["data"]["data"]["text"]
        for event in all_events
        if event["data"]["type"] == "message.delta"
    )
    assert deltas == "Hello world"
    done = [e for e in all_events if e["data"]["type"] == "message.done"][-1]
    assert done["data"]["data"]["reply"] == "Hello world"


def test_delta_batching_coalesces_tokens_into_one_journal_event(make_server):
    chunks = [f"tok{i} " for i in range(20)]

    def handler(_backend: FakeBackend, request: TurnRequest) -> TurnResult:
        for chunk in chunks:
            request.emit_delta(chunk)
        return TurnResult(reply="".join(chunks))

    server, _backend, _service, journal_path = make_server(
        handler, delta_flush_seconds=5.0, heartbeat_seconds=1.0
    )
    port = server.server_port
    conversation = _create_conversation(port)
    _send_message(port, conversation["id"], "many tokens")

    stream = _open_sse(port, conversation["id"])
    try:
        events = stream.collect_until({"message.done"})
    finally:
        stream.close()

    delta_events = [event for event in events if event["data"]["type"] == "message.delta"]
    assert len(delta_events) == 1
    assert delta_events[0]["data"]["data"]["text"] == "".join(chunks)
    entries = _journal_entries(journal_path)
    assert [entry["event_type"] for entry in entries] == ["turn.start", "turn.delta", "turn.done"]


def test_turn_in_progress_is_rejected_and_cancel_flow(make_server):
    release = threading.Event()

    def handler(_backend: FakeBackend, request: TurnRequest) -> TurnResult:
        request.emit_delta("first")
        release.wait(10)
        return TurnResult(reply="first done")

    server, _backend, _service, journal_path = make_server(handler, delta_flush_seconds=0.01)
    port = server.server_port
    conversation = _create_conversation(port)
    accepted = _send_message(port, conversation["id"], "one")

    status, payload, _ = _http(
        port,
        "POST",
        "/v1/conversations/conv-1/messages",
        {"text": "two", "user_message_id": "u-2", "assistant_message_id": "a-2"},
    )
    assert status == 409
    assert payload["error"]["code"] == "turn_in_progress"

    release.set()
    stream = _open_sse(port, conversation["id"])
    try:
        events = stream.collect_until({"message.done"})
    finally:
        stream.close()
    assert events[-1]["data"]["data"]["message_id"] == "a-1"

    status, payload, _ = _http(port, "POST", f"/v1/turns/{accepted['turn_id']}/cancel")
    assert status == 409
    assert payload["error"]["code"] == "turn_not_active"

    status, payload, _ = _http(port, "POST", "/v1/turns/turn-missing/cancel")
    assert status == 404
    assert payload["error"]["code"] == "unknown_turn"

    status, payload, _ = _http(port, "POST", "/v1/approvals/apr-missing", {"decision": "allow"})
    assert status == 404
    assert payload["error"]["code"] == "unknown_approval"

    assert _journal_entries(journal_path)[-1]["event_type"] == "turn.done"


def test_cancel_active_turn_persists_interrupted(make_server):
    def handler(_backend: FakeBackend, request: TurnRequest) -> TurnResult:
        request.emit_delta("partial")
        for _ in range(800):
            if request.is_cancelled():
                raise TurnCancelled()
            time.sleep(0.01)
        return TurnResult(reply="too late")

    server, _backend, _service, journal_path = make_server(handler, delta_flush_seconds=0.01)
    port = server.server_port
    conversation = _create_conversation(port)
    accepted = _send_message(port, conversation["id"], "long task", "u-1", "a-1")

    stream = _open_sse(port, conversation["id"])
    try:
        events = stream.collect_until({"message.delta"})
        status, payload, _ = _http(port, "POST", f"/v1/turns/{accepted['turn_id']}/cancel")
        assert status == 202
        assert payload == {"turn_id": accepted["turn_id"], "status": "cancel_requested"}
        events += stream.collect_until({"turn.cancelled"})
    finally:
        stream.close()

    types = [event["data"]["type"] for event in events]
    assert "message.done" not in types
    cancelled = events[-1]["data"]
    assert cancelled["type"] == "turn.cancelled"
    assert cancelled["data"] == {"message_id": "a-1", "reason": "user_cancelled"}
    entries = _journal_entries(journal_path)
    assert entries[-1]["event_type"] == "turn.interrupted"
    assert entries[-1]["data"]["reason"] == "user_cancelled"
    assert [entry["event_type"] for entry in entries].count("turn.done") == 0

    status, payload, _ = _http(port, "POST", f"/v1/turns/{accepted['turn_id']}/cancel")
    assert status == 409
    assert payload["error"]["code"] == "turn_not_active"


@pytest.mark.parametrize(
    ("decision", "expected_reply", "expected_tool_status"),
    [("allow", "allowed", "ok"), ("deny", "denied", "denied")],
)
def test_approval_allow_and_deny(make_server, decision, expected_reply, expected_tool_status):
    def handler(_backend: FakeBackend, request: TurnRequest) -> TurnResult:
        request.emit_tool_call("call-1", "run_command", {"command": "echo hi"}, "running")
        allowed = request.request_approval("Run echo hi", call_id="call-1", risk="high", timeout=5.0)
        tool_status = "ok" if allowed else "denied"
        summary = "allowed" if allowed else "denied"
        request.emit_tool_result("call-1", "run_command", tool_status, summary)
        reply = "allowed" if allowed else "denied"
        request.emit_delta(reply)
        return TurnResult(reply=reply)

    server, _backend, _service, journal_path = make_server(handler, delta_flush_seconds=0.01)
    port = server.server_port
    conversation = _create_conversation(port)
    _send_message(port, conversation["id"], "do it", "u-1", "a-1")

    stream = _open_sse(port, conversation["id"])
    try:
        events = stream.collect_until({"approval.request"})
        request_event = events[-1]["data"]
        approval = request_event["data"]
        assert approval["approval_id"].startswith("apr-")
        assert approval["call_id"] == "call-1"
        assert approval["command"] == "Run echo hi"
        assert approval["risk"] == "high"
        assert isinstance(approval["expires_at"], str) and approval["expires_at"].endswith("Z")

        # The approval request is durable before the client can resolve it.
        persisted = _journal_entries(journal_path)
        assert any(
            entry["event_type"] == "turn.confirm" and entry["data"]["id"] == approval["approval_id"]
            for entry in persisted
        )

        # Invalid decisions never approve anything.
        status, payload, _ = _http(
            port, "POST", f"/v1/approvals/{approval['approval_id']}", {"decision": "maybe"}
        )
        assert status == 400
        assert payload["error"]["code"] == "invalid_request"

        status, payload, _ = _http(
            port, "POST", f"/v1/approvals/{approval['approval_id']}", {"decision": decision}
        )
        assert status == 200
        assert payload == {"approval_id": approval["approval_id"], "decision": decision}

        events += stream.collect_until({"message.done"})
    finally:
        stream.close()

    types = [event["data"]["type"] for event in events]
    assert types.index("tool.call") < types.index("approval.request") < types.index("approval.resolved")
    assert types.index("approval.resolved") < types.index("tool.result") < types.index("message.done")
    assert all("message.error" not in t for t in types)

    resolved = next(e["data"] for e in events if e["data"]["type"] == "approval.resolved")
    assert resolved["data"] == {"approval_id": approval["approval_id"], "decision": decision}
    result = next(e["data"] for e in events if e["data"]["type"] == "tool.result")
    assert result["data"]["call_id"] == "call-1"
    assert result["data"]["status"] == expected_tool_status
    done = events[-1]["data"]
    assert done["data"]["reply"] == expected_reply

    entries = _journal_entries(journal_path)
    journal_types = [entry["event_type"] for entry in entries]
    assert journal_types[-1] == "turn.done"
    resolved_entry = next(e for e in entries if e["event_type"] == "approval.resolved")
    assert resolved_entry["data"] == {
        "approval_id": approval["approval_id"],
        "decision": decision,
    }
    assert journal_types.index("approval.resolved") < journal_types.index("turn.done")


def test_approval_timeout_never_auto_allows(make_server):
    def handler(_backend: FakeBackend, request: TurnRequest) -> TurnResult:
        allowed = request.request_approval("Expensive action", call_id="call-1", timeout=1.0)
        reply = "allowed" if allowed else "denied"
        request.emit_delta(reply)
        return TurnResult(reply=reply)

    server, _backend, _service, journal_path = make_server(handler, delta_flush_seconds=0.01)
    port = server.server_port
    conversation = _create_conversation(port)
    _send_message(port, conversation["id"], "run")

    stream = _open_sse(port, conversation["id"])
    try:
        events = stream.collect_until({"message.done"})
    finally:
        stream.close()

    approval = next(e["data"] for e in events if e["data"]["type"] == "approval.request")["data"]
    resolved = next(e["data"] for e in events if e["data"]["type"] == "approval.resolved")["data"]
    assert resolved["approval_id"] == approval["approval_id"]
    assert resolved["decision"] == "expired"
    assert resolved["reason"] == "timeout"

    done = events[-1]["data"]
    assert done["data"]["reply"] == "denied"
    entries = _journal_entries(journal_path)
    resolved_entry = next(e for e in entries if e["event_type"] == "approval.resolved")
    assert resolved_entry["data"]["decision"] == "expired"
    assert entries[-1]["event_type"] == "turn.done"

    # Resolving after expiry is rejected and still cannot act as allow.
    status, payload, _ = _http(
        port, "POST", f"/v1/approvals/{approval['approval_id']}", {"decision": "allow"}
    )
    assert status == 404
    assert payload["error"]["code"] == "unknown_approval"


def test_cancel_while_waiting_for_approval(make_server):
    def handler(_backend: FakeBackend, request: TurnRequest) -> TurnResult:
        allowed = request.request_approval("Long wait", call_id="call-1", timeout=30.0)
        return TurnResult(reply="allowed" if allowed else "denied")

    server, _backend, _service, journal_path = make_server(handler, delta_flush_seconds=0.01)
    port = server.server_port
    conversation = _create_conversation(port)
    accepted = _send_message(port, conversation["id"], "run")

    stream = _open_sse(port, conversation["id"])
    try:
        events = stream.collect_until({"approval.request"})
        status, payload, _ = _http(port, "POST", f"/v1/turns/{accepted['turn_id']}/cancel")
        assert status == 202
        events += stream.collect_until({"turn.cancelled"})
    finally:
        stream.close()

    types = [event["data"]["type"] for event in events]
    assert "message.done" not in types
    assert types.index("approval.request") < types.index("approval.resolved") < types.index("turn.cancelled")
    resolved = next(e["data"] for e in events if e["data"]["type"] == "approval.resolved")["data"]
    assert resolved["decision"] == "cancelled"
    entries = _journal_entries(journal_path)
    assert [entry["event_type"] for entry in entries][-2:] == ["approval.resolved", "turn.interrupted"]


@pytest.mark.parametrize(
    ("error_factory", "expected_code", "expected_message"),
    [
        (lambda: RuntimeError("model unreachable"), "runtime_error", "model unreachable"),
        (lambda: BackendUnavailable("PARTH is not ready", "not_wired"), "backend_unavailable", "PARTH is not ready"),
    ],
)
def test_backend_error_is_persisted_and_streamed(
    make_server, error_factory, expected_code, expected_message
):
    def handler(_backend: FakeBackend, request: TurnRequest) -> TurnResult:
        request.emit_delta("partial ")
        raise error_factory()

    server, _backend, _service, journal_path = make_server(handler, delta_flush_seconds=0.01)
    port = server.server_port
    conversation = _create_conversation(port)
    _send_message(port, conversation["id"], "boom", "u-1", "a-1")

    stream = _open_sse(port, conversation["id"])
    try:
        events = stream.collect_until({"message.error"})
    finally:
        stream.close()

    types = [event["data"]["type"] for event in events]
    assert "message.done" not in types
    error = events[-1]["data"]
    assert error["data"]["message_id"] == "a-1"
    assert error["data"]["error"] == expected_message
    assert error["data"]["code"] == expected_code

    entries = _journal_entries(journal_path)
    assert entries[-1]["event_type"] == "turn.error"
    assert entries[-1]["data"]["detail"] == expected_message
    assert entries[-1]["data"]["code"] == expected_code
    assert entries[-1]["data"]["message_id"] == "a-1"
    # Partial text was flushed before the error; no fake success was emitted.
    assert any(entry["event_type"] == "turn.delta" for entry in entries)


def test_delta_flush_persistence_failure_emits_one_error_promptly(make_server, monkeypatch):
    turn_ready = threading.Event()
    allow_delta = threading.Event()
    release = threading.Event()

    def handler(_backend: FakeBackend, request: TurnRequest) -> TurnResult:
        turn_ready.set()
        assert allow_delta.wait(5)
        request.emit_delta("partial")
        release.wait(5)
        if request.is_cancelled():
            raise TurnCancelled()
        return TurnResult(reply="must not finish after a persistence failure")

    server, _backend, service, journal_path = make_server(handler, delta_flush_seconds=0.02)
    port = server.server_port
    conversation = _create_conversation(port)
    journal = service._journal_for_agent("PARTH")
    original_append = journal.append_event

    def flaky_append(turn_id, event_type, data):
        if event_type == "turn.delta":
            raise TurnJournalPersistenceError("disk full")
        return original_append(turn_id, event_type, data)

    monkeypatch.setattr(journal, "append_event", flaky_append)

    _send_message(port, conversation["id"], "hi", "u-1", "a-1")
    assert turn_ready.wait(5)
    stream = _open_sse(port, conversation["id"])
    try:
        replayed = stream.collect_until({"turn.start"})
        assert replayed[-1]["data"]["type"] == "turn.start"
        # Let the server-side SSE generator finish replaying and start tailing
        # live ephemeral frames before the flusher fails.
        time.sleep(0.05)
        allow_delta.set()
        events = stream.collect_until({"message.error"}, limit=50)
        error = events[-1]["data"]
        assert error["event_id"] is None
        assert error["data"]["message_id"] == "a-1"
        assert error["data"]["code"] == "persistence_error"
        assert "disk full" in error["data"]["error"]
        # The backend handler is deliberately still blocked: the error frame
        # came from the flusher, not from terminal cleanup.
        assert service._active_by_turn
        release.set()
        deadline = time.monotonic() + 5
        while service._active_by_turn and time.monotonic() < deadline:
            time.sleep(0.02)
        assert not service._active_by_turn
        # Terminal cleanup reuses the recorded failure and emits no duplicate.
        assert len(service._ephemeral.get(conversation["id"], [])) == 1
        entries = _journal_entries(journal_path)
        assert not any(entry["event_type"] == "turn.done" for entry in entries)
        assert not any(entry["event_type"] == "turn.delta" for entry in entries)
    finally:
        release.set()
        stream.close()
