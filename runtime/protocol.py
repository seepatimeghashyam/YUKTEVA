"""Frozen v1 wire protocol for the YUKTEVA local runtime sidecar.

This module is the single source of truth for request validation, error
payloads, SSE framing and the mapping from durable turn-journal events to
client-facing wire events. It is stdlib-only and has no import-time side
effects so the runtime can start fast.

See ``docs/RUNTIME_PROTOCOL.md`` for the human-readable contract.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any, Optional

PROTOCOL_VERSION = 1
RUNTIME_VERSION = "0.4.0"
RUNTIME_PHASE = 4

# API agent ids are lowercase (matching the desktop UI); turn-journal agent
# ids are uppercase (Phase 1 convention from shared/turn_journal.py).
AGENT_API_TO_JOURNAL = {"parth": "PARTH", "nala": "NALA"}
AGENT_JOURNAL_TO_API = {v: k for k, v in AGENT_API_TO_JOURNAL.items()}
API_AGENTS = ("parth", "nala")
JOURNAL_AGENTS = ("PARTH", "NALA")

MAX_MESSAGE_CHARS = 32_000
MAX_ID_CHARS = 128
MAX_TITLE_CHARS = 200
MAX_APPROVAL_COMMAND_CHARS = 4_000
MAX_BODY_BYTES = 64 * 1024
RISK_LEVELS = ("low", "medium", "high")
APPROVAL_DEFAULT_TIMEOUT = 120.0
APPROVAL_MIN_TIMEOUT = 1.0
APPROVAL_MAX_TIMEOUT = 600.0

_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")

# Durable journal event type -> client-facing wire event type.
WIRE_TYPE_BY_JOURNAL_TYPE = {
    "turn.start": "turn.start",
    "turn.delta": "message.delta",
    "turn.status": "message.status",
    "turn.done": "message.done",
    "turn.error": "message.error",
    "turn.interrupted": "turn.cancelled",
    "turn.uncertain": "turn.uncertain",
    "turn.confirm": "approval.request",
    "approval.resolved": "approval.resolved",
    "tool.call": "tool.call",
    "tool.result": "tool.result",
    "session.info": "session.info",
}

WIRE_EVENT_TYPES = tuple(dict.fromkeys(WIRE_TYPE_BY_JOURNAL_TYPE.values()))


class ProtocolError(Exception):
    """A structured error that maps directly to an HTTP error response."""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        details: Optional[dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.status = int(status)
        self.code = code
        self.message = message
        self.details = details

    def payload(self) -> dict[str, Any]:
        error: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.details:
            error["details"] = self.details
        return {"error": error}


def error_payload(
    code: str, message: str, details: Optional[dict[str, Any]] = None
) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if details:
        error["details"] = details
    return {"error": error}


def _invalid(field: str, message: str) -> ProtocolError:
    return ProtocolError(400, "invalid_request", message, {"field": field})


def _require_object(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ProtocolError(400, "invalid_json", "Request body must be a JSON object")
    return payload


def validate_identifier(value: Any, field: str = "id") -> str:
    """Validate an opaque id used in paths or message id fields."""
    if not isinstance(value, str) or not _ID_RE.fullmatch(value):
        raise _invalid(
            field,
            f"{field} must be 1-{MAX_ID_CHARS} characters of letters, digits, '.', '_', ':' or '-'",
        )
    return value


def validate_agent(value: Any, field: str = "agent") -> str:
    if not isinstance(value, str) or value not in API_AGENTS:
        raise _invalid(field, f"{field} must be one of: {', '.join(API_AGENTS)}")
    return value


def validate_create_conversation(payload: Any) -> dict[str, str]:
    data = _require_object(payload)
    agent = validate_agent(data.get("agent"))
    title_raw = data.get("title", "New conversation")
    if title_raw is None:
        title_raw = "New conversation"
    if not isinstance(title_raw, str):
        raise _invalid("title", "title must be a string")
    title = title_raw.strip() or "New conversation"
    if len(title) > MAX_TITLE_CHARS:
        title = title[:MAX_TITLE_CHARS].rstrip()
    return {"agent": agent, "title": title}


DEFAULT_IMAGE_PROMPT = "What is in this image? Be specific and only describe what is visible."


def _validate_attachments(raw: Any) -> list[dict[str, str]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise _invalid("attachments", "attachments must be a list")
    if len(raw) > 1:
        raise _invalid("attachments", "at most one image can be attached per message")
    attachments: list[dict[str, str]] = []
    for item in raw:
        if not isinstance(item, dict):
            raise _invalid("attachments", "each attachment must be an object")
        attachment_id = validate_identifier(item.get("id"), "attachments.id")
        kind = item.get("kind", "image")
        if kind != "image":
            raise _invalid("attachments.kind", "only image attachments are supported")
        name = item.get("name")
        if not isinstance(name, str) or not name.strip():
            raise _invalid("attachments.name", "attachment name must be a non-empty string")
        name = name.strip()
        if len(name) > 200:
            name = name[:200]
        attachments.append({"id": attachment_id, "kind": "image", "name": name})
    return attachments


def validate_send_message(payload: Any) -> dict[str, Any]:
    data = _require_object(payload)
    agent_raw = data.get("agent")
    agent: Optional[str] = None
    if agent_raw is not None:
        agent = validate_agent(agent_raw)
    attachments = _validate_attachments(data.get("attachments"))
    text_raw = data.get("text")
    if text_raw is None and attachments:
        text_raw = ""
    if not isinstance(text_raw, str):
        raise _invalid("text", "text must be a string")
    text = text_raw.strip()
    if not text:
        if attachments:
            text = DEFAULT_IMAGE_PROMPT
        else:
            raise _invalid("text", "text must not be empty")
    if len(text) > MAX_MESSAGE_CHARS:
        raise _invalid("text", f"text must be at most {MAX_MESSAGE_CHARS} characters")
    user_message_id = validate_identifier(data.get("user_message_id"), "user_message_id")
    assistant_message_id = validate_identifier(
        data.get("assistant_message_id"), "assistant_message_id"
    )
    if user_message_id == assistant_message_id:
        raise _invalid(
            "assistant_message_id",
            "assistant_message_id must differ from user_message_id",
        )
    result: dict[str, Any] = {
        "agent": agent,
        "text": text,
        "user_message_id": user_message_id,
        "assistant_message_id": assistant_message_id,
    }
    if attachments:
        result["attachments"] = attachments
    return result


def validate_approval_decision(payload: Any) -> str:
    data = _require_object(payload)
    decision = data.get("decision")
    if decision not in ("allow", "deny"):
        raise _invalid("decision", "decision must be 'allow' or 'deny'")
    return decision


# --------------------------------------------------------------------------- #
# Wire events
# --------------------------------------------------------------------------- #

def synthetic_event(
    conversation_id: str,
    event_type: str,
    data: dict[str, Any],
    *,
    turn_id: Optional[str] = None,
    timestamp: Optional[str] = None,
) -> dict[str, Any]:
    """Build an ephemeral wire event (not persisted, no ``event_id``).

    Ephemeral frames are only used for conditions the durable journal cannot
    itself describe (for example ``history_expired`` on reconnect). They omit
    ``id:`` in SSE so a client's replay cursor never moves backwards.
    """
    if timestamp is None:
        timestamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    return {
        "event_id": None,
        "seq": None,
        "conversation_id": conversation_id,
        "turn_id": turn_id,
        "type": event_type,
        "timestamp": timestamp,
        "data": data,
    }


def synthetic_session_info(
    conversation_id: str,
    status: str,
    message: str,
    timestamp: Optional[str] = None,
) -> dict[str, Any]:
    """Build an ephemeral ``session.info`` event (not persisted, no id)."""
    return synthetic_event(
        conversation_id,
        "session.info",
        {"status": status, "message": message},
        timestamp=timestamp,
    )


def _wire_data(journal_type: str, data: dict[str, Any], entry: dict[str, Any]) -> dict[str, Any]:
    if journal_type == "turn.start":
        agent = AGENT_JOURNAL_TO_API.get(str(entry.get("agent_id", "")), str(entry.get("agent_id", "")).lower())
        return {"agent": agent}
    if journal_type == "turn.delta":
        return {"message_id": data.get("message_id"), "text": str(data.get("text", ""))}
    if journal_type == "turn.status":
        return {"message_id": data.get("message_id"), "text": str(data.get("text", ""))}
    if journal_type == "turn.done":
        result = data.get("result") if isinstance(data.get("result"), dict) else {}
        out: dict[str, Any] = {
            "message_id": result.get("message_id"),
            "reply": str(result.get("reply", "")),
        }
        for key in ("trace", "usage", "chat"):
            if key in result:
                out[key] = result[key]
        return out
    if journal_type == "turn.error":
        out = {
            "message_id": data.get("message_id"),
            "error": str(data.get("detail") or data.get("error") or data.get("message") or "runtime error"),
        }
        if data.get("code"):
            out["code"] = str(data["code"])
        return out
    if journal_type == "turn.interrupted":
        return {
            "message_id": data.get("message_id"),
            "reason": str(data.get("reason") or "interrupted"),
        }
    if journal_type == "turn.uncertain":
        return {
            "message_id": data.get("message_id"),
            "detail": str(data.get("detail") or "uncertain outcome"),
        }
    if journal_type == "turn.confirm":
        return {
            "approval_id": data.get("id"),
            "call_id": data.get("call_id"),
            "command": str(data.get("prompt", "")),
            "risk": str(data.get("risk") or "medium"),
            "expires_at": data.get("expires_at"),
        }
    if journal_type == "approval.resolved":
        out = {
            "approval_id": data.get("approval_id"),
            "decision": data.get("decision"),
        }
        if data.get("reason"):
            out["reason"] = data["reason"]
        return out
    if journal_type == "tool.call":
        return {
            "call_id": data.get("call_id"),
            "name": str(data.get("name", "")),
            "args": data.get("args") if isinstance(data.get("args"), dict) else {},
            "status": str(data.get("status") or "running"),
        }
    if journal_type == "tool.result":
        return {
            "call_id": data.get("call_id"),
            "name": str(data.get("name", "")),
            "status": str(data.get("status") or "done"),
            "summary": str(data.get("summary", "")),
        }
    if journal_type == "session.info":
        return {
            "status": str(data.get("status", "")),
            "message": str(data.get("message", "")),
        }
    return dict(data)


def wire_event_from_journal(entry: dict[str, Any]) -> dict[str, Any]:
    """Map one persisted turn-journal event to the frozen client wire shape."""
    journal_type = str(entry.get("event_type", ""))
    data = entry.get("data") if isinstance(entry.get("data"), dict) else {}
    return {
        "event_id": entry.get("event_id"),
        "seq": entry.get("seq"),
        "conversation_id": entry.get("conversation_id"),
        "turn_id": entry.get("turn_id"),
        "type": WIRE_TYPE_BY_JOURNAL_TYPE.get(journal_type, journal_type),
        "timestamp": entry.get("timestamp"),
        "data": _wire_data(journal_type, data, entry),
    }


# --------------------------------------------------------------------------- #
# SSE framing
# --------------------------------------------------------------------------- #

def sse_encode(event: dict[str, Any]) -> bytes:
    """Encode one wire event as a single SSE frame.

    Frames include ``id:`` only for persisted events (``event_id`` present);
    ephemeral ``session.info`` frames omit it so they never move a client's
    replay cursor.
    """
    lines: list[str] = []
    event_id = event.get("event_id")
    if event_id:
        safe_id = str(event_id).replace("\r", "").replace("\n", "")
        lines.append(f"id: {safe_id}")
    event_type = str(event.get("type", "message")).replace("\r", "").replace("\n", "")
    lines.append(f"event: {event_type}")
    payload = json.dumps(event, ensure_ascii=False, separators=(",", ":"))
    lines.append(f"data: {payload}")
    return ("\n".join(lines) + "\n\n").encode("utf-8")


def sse_comment(text: str) -> bytes:
    """Encode an SSE comment frame (used for keep-alive heartbeats)."""
    safe = str(text).replace("\r", " ").replace("\n", " ")
    return f": {safe}\n\n".encode("utf-8")
