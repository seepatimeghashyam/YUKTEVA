"""Backend driver boundary between the runtime service and an agent.

The runtime service owns transport, journal persistence, approvals,
cancellation and replay. A backend driver owns conversations and the agent
turn loop (PARTH or NALA). Phase 2 ships only this contract plus the
``RuntimeBackend`` base (all agents unavailable -> HTTP 503); Phase 4 wires
the real agents behind the same interface.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

from .protocol import (
    AGENT_JOURNAL_TO_API,
    APPROVAL_DEFAULT_TIMEOUT,
    JOURNAL_AGENTS,
)


class BackendUnavailable(Exception):
    """Raised when a backend endpoint cannot be served right now."""

    def __init__(self, message: str = "Runtime agents are not wired yet", reason: str = "not_wired"):
        super().__init__(message)
        self.message = message
        self.reason = reason


class TurnCancelled(Exception):
    """Raised by a driver when a turn stopped because cancellation was requested."""


@dataclass
class TurnResult:
    reply: str
    trace: list[dict[str, Any]] = field(default_factory=list)
    usage: Optional[dict[str, Any]] = None


class TurnRequest:
    """Per-turn callback surface a backend driver uses to talk to the runtime.

    Callbacks are safe to call from the worker thread running the turn.
    ``request_approval`` blocks until the client resolves it, it times out,
    or the turn is cancelled; every non-allow outcome returns ``False``.
    """

    def __init__(self, service: Any, active: Any) -> None:
        self._service = service
        self._active = active
        self.conversation_id: str = active.conversation_id
        self.turn_id: str = active.turn_id
        self.agent: str = active.agent  # journal id: "PARTH" | "NALA"
        self.agent_id: str = AGENT_JOURNAL_TO_API.get(active.agent, active.agent.lower())
        self.text: str = active.text
        self.user_message_id: str = active.user_message_id
        self.assistant_message_id: str = active.assistant_message_id
        # Additive: resolved attachment refs from the client request. Older
        # tests/fakes construct active turns without this field.
        self.attachments: list[dict[str, Any]] = list(getattr(active, "attachments", []) or [])
        self._cancel_event = active.cancel_event

    @property
    def cancelled(self) -> bool:
        return self._cancel_event.is_set()

    @property
    def cancel_event(self) -> Any:
        """Cooperative cancellation signal (a ``threading.Event``)."""
        return self._cancel_event

    def is_cancelled(self) -> bool:
        return self._cancel_event.is_set()

    def emit_delta(self, text: str) -> None:
        if text:
            self._service.record_delta(self._active, text)

    def emit_status(self, text: str) -> None:
        if text:
            self._service.record_status(self._active, text)

    def emit_tool_call(
        self,
        call_id: str,
        name: str,
        args: Optional[dict[str, Any]] = None,
        status: str = "running",
    ) -> None:
        self._service.record_tool_call(self._active, call_id, name, args or {}, status)

    def emit_tool_result(
        self,
        call_id: str,
        name: str,
        status: str,
        summary: str,
    ) -> None:
        self._service.record_tool_result(self._active, call_id, name, status, summary)

    def request_approval(
        self,
        command: str,
        *,
        call_id: Optional[str] = None,
        risk: str = "medium",
        timeout: float = APPROVAL_DEFAULT_TIMEOUT,
    ) -> bool:
        return self._service.request_approval(
            self._active, command, call_id=call_id, risk=risk, timeout=timeout
        )


class RuntimeBackend:
    """Default unwired backend: honest "not available", never fake success."""

    def agent_status(self) -> dict[str, dict[str, Any]]:
        return {agent: {"available": False, "reason": "not_wired"} for agent in JOURNAL_AGENTS}

    def list_conversations(self) -> list[dict[str, Any]]:
        raise BackendUnavailable()

    def get_conversation(self, conversation_id: str) -> Optional[dict[str, Any]]:
        raise BackendUnavailable()

    def create_conversation(self, agent: str, title: str) -> dict[str, Any]:
        raise BackendUnavailable()

    def rename_conversation(
        self, conversation_id: str, title: str
    ) -> Optional[dict[str, Any]]:
        raise BackendUnavailable()

    def export_conversations(self) -> dict[str, Any]:
        raise BackendUnavailable()

    def import_conversations(self, conversations: list[dict[str, Any]]) -> dict[str, Any]:
        raise BackendUnavailable()

    def list_messages(self, conversation_id: str) -> Optional[list[dict[str, Any]]]:
        raise BackendUnavailable()

    def delete_conversation(self, conversation_id: str) -> bool:
        raise BackendUnavailable()

    def start_turn(self, request: TurnRequest) -> TurnResult:
        raise BackendUnavailable()

    # -- additive legacy-parity surface ---------------------------------- #

    def save_attachment(self, blob: bytes, name: str) -> dict[str, Any]:
        raise BackendUnavailable()

    def get_attachment(self, attachment_id: str) -> Optional[bytes]:
        raise BackendUnavailable()

    def attachment_exists(self, attachment_id: str) -> bool:
        return bool(self.get_attachment(attachment_id))

    def study_state(self) -> dict[str, Any]:
        raise BackendUnavailable()

    def study_action(self, action: str, payload: dict[str, Any]) -> dict[str, Any]:
        raise BackendUnavailable()

    def runtime_warnings(self) -> list[str]:
        return []

    def list_models(self) -> dict[str, Any]:
        raise BackendUnavailable()

    def set_model(self, model: str) -> dict[str, Any]:
        raise BackendUnavailable()

    def unload_model(self) -> dict[str, Any]:
        raise BackendUnavailable()

    def get_settings(self) -> dict[str, Any]:
        raise BackendUnavailable()

    def update_settings(
        self,
        *,
        tools: Optional[bool] = None,
        think: Optional[bool] = None,
    ) -> dict[str, Any]:
        raise BackendUnavailable()
