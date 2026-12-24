"""Runtime service: journals, turns, approvals, cancellation and SSE replay.

The service owns everything transport- and durability-related. A backend
driver (``runtime.backend``) owns conversations, messages and the agent turn
loop; it can only talk to the service through :class:`TurnRequest`.

Ordering guarantees:

* Every client-visible persisted event is written to
  ``shared.turn_journal`` (with ``fsync``) **before** subscribers are woken,
  so replay and live delivery always agree.
* Streamed deltas are coalesced for ``delta_flush_seconds`` (80 ms default)
  before one journal append, keeping disk I/O O(1) in the number of tokens.
* A terminal event is persisted before it is broadcast; ``turn.done`` means
  committed.
* Approvals are never granted implicitly: only an authenticated
  ``POST /v1/approvals/{id}`` with ``decision == "allow"`` returns ``True``.
  Deny, timeout and cancellation all return ``False``.

See ``docs/RUNTIME_PROTOCOL.md`` for the frozen wire contract.
"""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator, Optional

from shared.turn_journal import (
    TurnJournal,
    TurnJournalPersistenceError,
    get_turn_journal,
)

from .attachments import parse_upload
from .backend import (
    BackendUnavailable,
    RuntimeBackend,
    TurnCancelled,
    TurnRequest,
    TurnResult,
)
from .protocol import (
    AGENT_API_TO_JOURNAL,
    API_AGENTS,
    APPROVAL_DEFAULT_TIMEOUT,
    APPROVAL_MAX_TIMEOUT,
    APPROVAL_MIN_TIMEOUT,
    JOURNAL_AGENTS,
    MAX_APPROVAL_COMMAND_CHARS,
    PROTOCOL_VERSION,
    RISK_LEVELS,
    RUNTIME_PHASE,
    RUNTIME_VERSION,
    ProtocolError,
    sse_comment,
    sse_encode,
    synthetic_event,
    synthetic_session_info,
    wire_event_from_journal,
)

DELTA_FLUSH_SECONDS = 0.08
SSE_HEARTBEAT_SECONDS = 15.0
DELETE_CANCEL_WAIT_SECONDS = 3.0


@dataclass
class _Approval:
    approval_id: str
    call_id: Optional[str]
    command: str
    risk: str
    expires_at: str
    deadline: float
    active: "_ActiveTurn"
    status: str = "pending"
    decision: Optional[str] = None


@dataclass
class _ActiveTurn:
    conversation_id: str
    turn_id: str
    agent: str  # journal agent id: "PARTH" or "NALA"
    agent_id: str  # API agent id: "parth" or "nala"
    journal: TurnJournal
    text: str
    user_message_id: str
    assistant_message_id: str
    attachments: list[dict[str, Any]] = field(default_factory=list)
    cancel_event: threading.Event = field(default_factory=threading.Event)
    approvals: dict[str, _Approval] = field(default_factory=dict)
    delta_buffer: list[str] = field(default_factory=list)
    delta_index: int = 0
    accumulated: list[str] = field(default_factory=list)
    next_flush_at: float = 0.0
    persistence_error: Optional[BaseException] = None
    persistence_error_announced: bool = False
    finished: bool = False


class RuntimeService:
    """Protocol service shared by the HTTP handler and backend drivers."""

    def __init__(
        self,
        backend: Optional[RuntimeBackend] = None,
        journal_file: Optional[Path | str] = None,
        *,
        delta_flush_seconds: float = DELTA_FLUSH_SECONDS,
        heartbeat_seconds: float = SSE_HEARTBEAT_SECONDS,
    ) -> None:
        if delta_flush_seconds < 0:
            raise ValueError("delta_flush_seconds must be >= 0")
        if heartbeat_seconds <= 0:
            raise ValueError("heartbeat_seconds must be > 0")
        self.backend: RuntimeBackend = backend if backend is not None else RuntimeBackend()
        self._journal_file: Optional[Path] = Path(journal_file) if journal_file is not None else None
        self._delta_flush_seconds = float(delta_flush_seconds)
        self._heartbeat_seconds = float(heartbeat_seconds)

        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self._flush_cond = threading.Condition(self._lock)

        self._journals: dict[str, TurnJournal] = {}
        self._active_by_conv: dict[str, _ActiveTurn] = {}
        self._active_by_turn: dict[str, _ActiveTurn] = {}
        self._deleting: set[str] = set()
        self._approvals: dict[str, _Approval] = {}
        self._generations: dict[str, int] = {}
        self._ephemeral: dict[str, list[dict[str, Any]]] = {}
        self._closing = False
        self._flusher: Optional[threading.Thread] = None

    # ------------------------------------------------------------------ #
    # Journal helpers
    # ------------------------------------------------------------------ #

    def _journal_for_agent(self, agent: str) -> TurnJournal:
        with self._lock:
            journal = self._journals.get(agent)
            if journal is None:
                journal = get_turn_journal(agent, self._journal_file)
                self._journals[agent] = journal
            return journal

    def _journal_agent_for_conversation(self, conversation: dict[str, Any]) -> str:
        api_agent = conversation.get("agent")
        journal_agent = AGENT_API_TO_JOURNAL.get(str(api_agent))
        if journal_agent is None:
            raise ProtocolError(
                500,
                "backend_invalid",
                f"Conversation has an unsupported agent: {api_agent!r}",
            )
        return journal_agent

    def _journal_for_conversation(self, conversation: dict[str, Any]) -> TurnJournal:
        return self._journal_for_agent(self._journal_agent_for_conversation(conversation))

    # ------------------------------------------------------------------ #
    # Notification bookkeeping (always called with self._lock held)
    # ------------------------------------------------------------------ #

    def _bump_generation_locked(self, conversation_id: str) -> None:
        self._generations[conversation_id] = self._generations.get(conversation_id, 0) + 1
        self._cond.notify_all()

    def _broadcast_locked(self, conversation_id: str) -> None:
        """Wake SSE readers; they re-read the journal (source of truth)."""
        self._bump_generation_locked(conversation_id)

    def _emit_ephemeral_locked(
        self,
        conversation_id: str,
        event_type: str,
        data: dict[str, Any],
        *,
        turn_id: Optional[str] = None,
    ) -> None:
        event = synthetic_event(conversation_id, event_type, data, turn_id=turn_id)
        self._ephemeral.setdefault(conversation_id, []).append(event)
        self._bump_generation_locked(conversation_id)

    # ------------------------------------------------------------------ #
    # Health and conversations (delegated to the backend driver)
    # ------------------------------------------------------------------ #

    def health(self) -> dict[str, Any]:
        raw = self.backend.agent_status() or {}
        agents: dict[str, dict[str, Any]] = {}
        for api_agent in API_AGENTS:
            journal_agent = AGENT_API_TO_JOURNAL[api_agent]
            info = raw.get(journal_agent)
            if info is None:
                info = raw.get(api_agent)
            if not isinstance(info, dict):
                info = {"available": False, "reason": "unknown"}
            agents[api_agent] = info
        turns_available = any(bool(info.get("available")) for info in agents.values())
        return {
            "status": "ok",
            "service": "yukteva-runtime",
            "version": RUNTIME_VERSION,
            "protocol_version": PROTOCOL_VERSION,
            "phase": RUNTIME_PHASE,
            "mock": False,
            "turns_available": turns_available,
            "agents": agents,
            "warnings": list(self.backend.runtime_warnings()),
        }

    def list_conversations(self) -> dict[str, Any]:
        return {"conversations": list(self.backend.list_conversations())}

    def get_conversation(self, conversation_id: str) -> dict[str, Any]:
        conversation = self.backend.get_conversation(conversation_id)
        if conversation is None:
            raise ProtocolError(
                404,
                "conversation_not_found",
                f"Conversation {conversation_id!r} was not found",
            )
        return conversation

    def create_conversation(self, agent: str, title: str) -> dict[str, Any]:
        return self.backend.create_conversation(agent, title)

    def rename_conversation(self, conversation_id: str, title: str) -> dict[str, Any]:
        conversation = self.backend.rename_conversation(conversation_id, title)
        if conversation is None:
            raise ProtocolError(
                404,
                "conversation_not_found",
                f"Conversation {conversation_id!r} was not found",
            )
        return conversation

    def export_conversations(self) -> dict[str, Any]:
        return self.backend.export_conversations()

    def import_conversations(self, conversations: list[dict[str, Any]]) -> dict[str, Any]:
        return self.backend.import_conversations(conversations)

    def delete_conversation(self, conversation_id: str) -> dict[str, Any]:
        self.get_conversation(conversation_id)
        with self._cond:
            if conversation_id in self._deleting:
                raise ProtocolError(
                    409,
                    "deletion_in_progress",
                    f"Conversation {conversation_id!r} is already being deleted",
                )
            self._deleting.add(conversation_id)
            active = self._active_by_conv.get(conversation_id)
        try:
            if active is not None and not active.finished:
                with self._cond:
                    active.cancel_event.set()
                    self._cond.notify_all()
                    deadline = time.monotonic() + DELETE_CANCEL_WAIT_SECONDS
                    while not active.finished and self._active_by_conv.get(conversation_id) is active:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            break
                        self._cond.wait(min(0.05, remaining))
                    still_active = (
                        not active.finished
                        or self._active_by_conv.get(conversation_id) is active
                    )
                    if still_active:
                        raise ProtocolError(
                            409,
                            "turn_in_progress",
                            f"Conversation {conversation_id!r} has an active turn that "
                            "did not stop; it was not deleted",
                        )
            with self._cond:
                # A turn could have started between the check above and here
                # only if start_turn were called directly; refuse to delete
                # while one is active.
                if conversation_id in self._active_by_conv:
                    raise ProtocolError(
                        409,
                        "turn_in_progress",
                        f"Conversation {conversation_id!r} has an active turn; "
                        "it was not deleted",
                    )
            deleted = self.backend.delete_conversation(conversation_id)
            if not deleted:
                raise ProtocolError(
                    404,
                    "conversation_not_found",
                    f"Conversation {conversation_id!r} was not found",
                )
            with self._cond:
                self._ephemeral.pop(conversation_id, None)
                self._bump_generation_locked(conversation_id)
            return {"ok": True, "id": conversation_id}
        finally:
            with self._cond:
                self._deleting.discard(conversation_id)
                self._cond.notify_all()

    def list_messages(self, conversation_id: str) -> dict[str, Any]:
        conversation = self.get_conversation(conversation_id)
        messages = self.backend.list_messages(conversation_id)
        if messages is None:
            messages = []
        journal = self._journal_for_conversation(conversation)
        try:
            last_event_id = journal.get_last_event_id(conversation_id)
        except TurnJournalPersistenceError as exc:
            raise ProtocolError(500, "persistence_error", "Could not read the turn journal") from exc
        return {
            "conversation_id": conversation_id,
            "messages": list(messages),
            "last_event_id": last_event_id,
        }

    # ------------------------------------------------------------------ #
    # Additive legacy-parity surface (attachments, study, models, settings)
    # ------------------------------------------------------------------ #

    def upload_attachment(self, payload: Any) -> dict[str, Any]:
        parsed = parse_upload(payload)
        try:
            attachment = self.backend.save_attachment(parsed["data"], parsed["label"])
        except ValueError as exc:
            raise ProtocolError(400, "invalid_request", str(exc), {"field": "data"}) from exc
        if not isinstance(attachment, dict) or not attachment.get("id"):
            raise ProtocolError(500, "backend_invalid", "Backend returned an invalid attachment")
        return {
            "ok": True,
            "attachment": attachment,
            "url": f"/v1/attachments/{attachment['id']}",
        }

    def get_attachment(self, attachment_id: str) -> bytes:
        blob = self.backend.get_attachment(attachment_id)
        if not blob:
            raise ProtocolError(404, "attachment_not_found", "Attachment was not found")
        return bytes(blob)

    def study_state(self) -> dict[str, Any]:
        return self.backend.study_state()

    def study_action(self, action: str, payload: dict[str, Any]) -> dict[str, Any]:
        return self.backend.study_action(action, payload)

    def list_models(self) -> dict[str, Any]:
        return self.backend.list_models()

    def set_model(self, model: str) -> dict[str, Any]:
        return self.backend.set_model(model)

    def unload_model(self) -> dict[str, Any]:
        return self.backend.unload_model()

    def get_settings(self) -> dict[str, Any]:
        return self.backend.get_settings()

    def update_settings(
        self,
        *,
        tools: Optional[bool] = None,
        think: Optional[bool] = None,
    ) -> dict[str, Any]:
        return self.backend.update_settings(tools=tools, think=think)

    # ------------------------------------------------------------------ #
    # Starting, running and stopping turns
    # ------------------------------------------------------------------ #

    def start_turn(self, conversation_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        conversation = self.get_conversation(conversation_id)
        conv_agent = str(conversation.get("agent", ""))
        attachments = list(payload.get("attachments") or [])
        for attachment in attachments:
            attachment_id = attachment.get("id") if isinstance(attachment, dict) else None
            if not attachment_id or not self.backend.attachment_exists(str(attachment_id)):
                raise ProtocolError(
                    400,
                    "invalid_request",
                    "attachment was not found",
                    {"field": "attachments", "id": attachment_id},
                )
        requested_agent = payload.get("agent")
        if requested_agent is not None:
            if conv_agent and requested_agent != conv_agent:
                raise ProtocolError(
                    400,
                    "invalid_request",
                    "agent does not match the conversation's agent",
                    {"field": "agent"},
                )
            agent_id = requested_agent
        else:
            agent_id = conv_agent
        if agent_id not in API_AGENTS:
            raise ProtocolError(
                500,
                "backend_invalid",
                f"Conversation has an unsupported agent: {conv_agent!r}",
            )
        journal_agent = AGENT_API_TO_JOURNAL[agent_id]
        journal = self._journal_for_agent(journal_agent)

        with self._cond:
            if self._closing:
                raise ProtocolError(503, "runtime_closing", "Runtime is shutting down")
            if conversation_id in self._deleting:
                raise ProtocolError(
                    409,
                    "deletion_in_progress",
                    f"Conversation {conversation_id!r} is being deleted",
                )
            if conversation_id in self._active_by_conv:
                raise ProtocolError(
                    409,
                    "turn_in_progress",
                    "A turn is already running in this conversation",
                )
            turn_id = f"turn-{uuid.uuid4().hex}"
            active = _ActiveTurn(
                conversation_id=conversation_id,
                turn_id=turn_id,
                agent=journal_agent,
                agent_id=agent_id,
                journal=journal,
                text=payload["text"],
                user_message_id=payload["user_message_id"],
                assistant_message_id=payload["assistant_message_id"],
                attachments=attachments,
            )
            try:
                journal.begin_turn(conversation_id, turn_id)
            except TurnJournalPersistenceError as exc:
                raise ProtocolError(
                    500,
                    "persistence_error",
                    "Could not persist the start of the turn",
                ) from exc
            self._active_by_conv[conversation_id] = active
            self._active_by_turn[turn_id] = active
            self._broadcast_locked(conversation_id)

        worker = threading.Thread(
            target=self._run_turn,
            args=(active,),
            name=f"yukteva-turn-{turn_id[-8:]}",
            daemon=True,
        )
        try:
            worker.start()
        except RuntimeError as exc:  # pragma: no cover - OS thread exhaustion
            self._finish_error(active, f"Could not start turn worker: {exc}", "runtime_error")
            raise ProtocolError(500, "runtime_error", "Could not start the turn worker") from exc

        return {
            "accepted": True,
            "conversation_id": conversation_id,
            "turn_id": turn_id,
            "agent": agent_id,
            "user_message_id": payload["user_message_id"],
            "assistant_message_id": payload["assistant_message_id"],
            "stream_url": f"/v1/conversations/{conversation_id}/events",
        }

    def cancel_turn(self, turn_id: str) -> dict[str, Any]:
        with self._cond:
            active = self._active_by_turn.get(turn_id)
            if active is not None and not active.finished:
                active.cancel_event.set()
                self._cond.notify_all()
                return {"turn_id": turn_id, "status": "cancel_requested"}
            state = None
            for journal_agent in JOURNAL_AGENTS:
                state = self._journal_for_agent(journal_agent).get_turn_state(turn_id)
                if state is not None:
                    break
            if state is None:
                raise ProtocolError(404, "unknown_turn", f"Turn {turn_id!r} was not found")
            raise ProtocolError(
                409,
                "turn_not_active",
                f"Turn {turn_id!r} is already {state.get('status')}",
            )

    def _run_turn(self, active: _ActiveTurn) -> None:
        request = TurnRequest(self, active)
        try:
            result = self.backend.start_turn(request)
        except TurnCancelled:
            self._finish_cancelled(active, "user_cancelled" if active.cancel_event.is_set() else "cancelled")
            return
        except TurnJournalPersistenceError as exc:
            self._finish_persistence_failure(active, exc)
            return
        except BackendUnavailable as exc:
            self._finish_error(active, exc.message, "backend_unavailable")
            return
        except Exception as exc:
            if active.persistence_error is not None:
                self._finish_persistence_failure(active, active.persistence_error)
            elif active.cancel_event.is_set():
                self._finish_cancelled(active, "user_cancelled")
            else:
                message = str(exc).strip() or type(exc).__name__
                self._finish_error(active, message, "runtime_error")
            return

        with self._cond:
            persistence_error = active.persistence_error
            cancelled = active.cancel_event.is_set()
        if persistence_error is not None:
            self._finish_persistence_failure(active, persistence_error)
        elif cancelled:
            self._finish_cancelled(active, "user_cancelled")
        elif not isinstance(result, TurnResult):
            self._finish_error(
                active,
                f"Backend returned an invalid turn result: {type(result).__name__}",
                "runtime_error",
            )
        else:
            self._finish_done(active, result)

    def _finish_done(self, active: _ActiveTurn, result: TurnResult) -> None:
        with self._cond:
            if active.finished:
                return
            try:
                self._flush_delta_locked(active)
                accumulated = "".join(active.accumulated)
                reply = result.reply if isinstance(result.reply, str) and result.reply else accumulated
                summary: dict[str, Any] = {
                    "message_id": active.assistant_message_id,
                    "reply": reply,
                }
                if result.trace:
                    summary["trace"] = list(result.trace)
                if result.usage:
                    summary["usage"] = dict(result.usage)
                # Persist-before-emit: turn.done is durable before SSE sees it.
                active.journal.complete_turn(active.turn_id, summary)
                self._broadcast_locked(active.conversation_id)
            except Exception as exc:
                self._handle_terminal_persistence_failure_locked(active, exc)
            finally:
                self._cleanup_locked(active)

    def _finish_cancelled(self, active: _ActiveTurn, reason: str) -> None:
        with self._cond:
            if active.finished:
                return
            try:
                if active.persistence_error is not None:
                    self._handle_terminal_persistence_failure_locked(active, active.persistence_error)
                else:
                    self._flush_delta_locked(active)
                    active.journal.append_event(
                        active.turn_id,
                        "turn.interrupted",
                        {"message_id": active.assistant_message_id, "reason": reason},
                    )
                    self._broadcast_locked(active.conversation_id)
            except Exception as exc:
                self._handle_terminal_persistence_failure_locked(active, exc)
            finally:
                self._cleanup_locked(active)

    def _finish_error(self, active: _ActiveTurn, message: str, code: str) -> None:
        with self._cond:
            if active.finished:
                return
            try:
                if active.persistence_error is not None:
                    self._handle_terminal_persistence_failure_locked(active, active.persistence_error)
                else:
                    self._flush_delta_locked(active)
                    active.journal.append_event(
                        active.turn_id,
                        "turn.error",
                        {
                            "message_id": active.assistant_message_id,
                            "detail": message,
                            "code": code,
                        },
                    )
                    self._broadcast_locked(active.conversation_id)
            except Exception as exc:
                self._handle_terminal_persistence_failure_locked(active, exc)
            finally:
                self._cleanup_locked(active)

    def _finish_persistence_failure(self, active: _ActiveTurn, exc: BaseException) -> None:
        with self._cond:
            if active.finished:
                return
            self._handle_terminal_persistence_failure_locked(active, exc)
            self._cleanup_locked(active)

    def _announce_persistence_failure_locked(
        self, active: _ActiveTurn, exc: BaseException
    ) -> None:
        """Record a write failure and emit one ephemeral error frame for it.

        Called both from the terminal paths and from the background delta
        flusher so a broken disk is visible to connected clients immediately
        instead of waiting for the agent loop to notice cancellation.
        """
        active.persistence_error = exc
        active.delta_buffer.clear()
        active.next_flush_at = 0.0
        if active.persistence_error_announced:
            return
        active.persistence_error_announced = True
        self._emit_ephemeral_locked(
            active.conversation_id,
            "message.error",
            {
                "message_id": active.assistant_message_id,
                "error": f"Could not persist the turn result: {exc}",
                "code": "persistence_error",
            },
            turn_id=active.turn_id,
        )

    def _handle_terminal_persistence_failure_locked(
        self, active: _ActiveTurn, exc: BaseException
    ) -> None:
        """Surface a terminal write failure in-memory; never fake a done event."""
        self._announce_persistence_failure_locked(active, exc)

    def _cleanup_locked(self, active: _ActiveTurn) -> None:
        active.finished = True
        if self._active_by_conv.get(active.conversation_id) is active:
            del self._active_by_conv[active.conversation_id]
        if self._active_by_turn.get(active.turn_id) is active:
            del self._active_by_turn[active.turn_id]
        for approval_id in list(active.approvals):
            self._approvals.pop(approval_id, None)
        active.approvals.clear()
        self._cond.notify_all()
        self._flush_cond.notify_all()

    # ------------------------------------------------------------------ #
    # Backend callback surface (called by TurnRequest on worker thread)
    # ------------------------------------------------------------------ #

    def _raise_if_persistence_failed(self, active: _ActiveTurn) -> None:
        if active.persistence_error is not None:
            raise active.persistence_error

    def _observe_turn_event(
        self, active: _ActiveTurn, event_type: str, data: dict[str, Any]
    ) -> None:
        """Notify the backend's display-history mirror (best effort)."""
        hook = getattr(self.backend, "observe_turn_event", None)
        if not callable(hook):
            return
        try:
            hook(
                active.conversation_id,
                active.turn_id,
                active.assistant_message_id,
                event_type,
                data,
            )
        except Exception:
            # Display-history mirroring must never break journaled turn events.
            pass

    def _flush_delta_locked(self, active: _ActiveTurn) -> None:
        if not active.delta_buffer:
            return
        self._raise_if_persistence_failed(active)
        text = "".join(active.delta_buffer)
        active.delta_buffer.clear()
        active.next_flush_at = 0.0
        if not text:
            return
        active.delta_index += 1
        active.journal.append_event(
            active.turn_id,
            "turn.delta",
            {
                "message_id": active.assistant_message_id,
                "text": text,
                "index": active.delta_index,
            },
        )
        self._broadcast_locked(active.conversation_id)

    def record_delta(self, active: _ActiveTurn, text: str) -> None:
        if not text:
            return
        now = time.monotonic()
        with self._cond:
            if active.finished:
                return
            self._raise_if_persistence_failed(active)
            if active.cancel_event.is_set():
                return
            active.accumulated.append(text)
            active.delta_buffer.append(text)
            if self._delta_flush_seconds <= 0:
                self._flush_delta_locked(active)
                return
            if active.next_flush_at == 0.0:
                active.next_flush_at = now + self._delta_flush_seconds
                self._ensure_flusher_locked()
                self._flush_cond.notify_all()

    def record_status(self, active: _ActiveTurn, text: str) -> None:
        if not text:
            return
        with self._cond:
            if active.finished:
                return
            self._raise_if_persistence_failed(active)
            self._flush_delta_locked(active)
            active.journal.append_event(
                active.turn_id,
                "turn.status",
                {"message_id": active.assistant_message_id, "text": text},
            )
            self._broadcast_locked(active.conversation_id)

    def record_tool_call(
        self,
        active: _ActiveTurn,
        call_id: str,
        name: str,
        args: dict[str, Any],
        status: str = "running",
    ) -> None:
        with self._cond:
            if active.finished:
                return
            self._raise_if_persistence_failed(active)
            self._flush_delta_locked(active)
            active.journal.append_event(
                active.turn_id,
                "tool.call",
                {
                    "call_id": call_id,
                    "name": name,
                    "args": dict(args),
                    "status": status,
                },
            )
            self._broadcast_locked(active.conversation_id)

    def record_tool_result(
        self,
        active: _ActiveTurn,
        call_id: str,
        name: str,
        status: str,
        summary: str,
    ) -> None:
        with self._cond:
            if active.finished:
                return
            self._raise_if_persistence_failed(active)
            self._flush_delta_locked(active)
            active.journal.append_event(
                active.turn_id,
                "tool.result",
                {
                    "call_id": call_id,
                    "name": name,
                    "status": status,
                    "summary": summary,
                },
            )
            self._broadcast_locked(active.conversation_id)

    def request_approval(
        self,
        active: _ActiveTurn,
        command: str,
        *,
        call_id: Optional[str] = None,
        risk: str = "medium",
        timeout: float = APPROVAL_DEFAULT_TIMEOUT,
    ) -> bool:
        """Block until the client allows/denies the action or it expires.

        Returns ``True`` only for an explicit authenticated ``allow``.
        """
        description = str(command or "").strip() or "(no description)"
        if len(description) > MAX_APPROVAL_COMMAND_CHARS:
            description = description[:MAX_APPROVAL_COMMAND_CHARS]
        if risk not in RISK_LEVELS:
            risk = "medium"
        try:
            timeout_seconds = float(timeout)
        except (TypeError, ValueError):
            timeout_seconds = APPROVAL_DEFAULT_TIMEOUT
        timeout_seconds = max(APPROVAL_MIN_TIMEOUT, min(APPROVAL_MAX_TIMEOUT, timeout_seconds))
        approval_id = f"apr-{uuid.uuid4().hex}"
        deadline = time.monotonic() + timeout_seconds
        expires_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + timeout_seconds))

        with self._cond:
            if active.finished or active.cancel_event.is_set():
                return False
            self._raise_if_persistence_failed(active)
            self._flush_delta_locked(active)
            approval = _Approval(
                approval_id=approval_id,
                call_id=call_id,
                command=description,
                risk=risk,
                expires_at=expires_at,
                deadline=deadline,
                active=active,
            )
            # Persist the request before it can be resolved by any client.
            active.journal.append_event(
                active.turn_id,
                "turn.confirm",
                {
                    "id": approval_id,
                    "prompt": description,
                    "call_id": call_id,
                    "risk": risk,
                    "expires_at": expires_at,
                    "timeout": timeout_seconds,
                },
            )
            active.approvals[approval_id] = approval
            self._approvals[approval_id] = approval
            self._broadcast_locked(active.conversation_id)
            self._observe_turn_event(
                active,
                "turn.confirm",
                {
                    "id": approval_id,
                    "prompt": description,
                    "call_id": call_id,
                    "risk": risk,
                    "expires_at": expires_at,
                },
            )

            while approval.status == "pending" and not active.cancel_event.is_set():
                remaining = approval.deadline - time.monotonic()
                if remaining <= 0:
                    self._resolve_pending_approval_locked(
                        active, approval, "expired", "timeout"
                    )
                    return False
                self._cond.wait(remaining)

            if approval.status == "resolved":
                self._raise_if_persistence_failed(active)
                return approval.decision == "allow"
            if approval.status == "pending":
                # Turn was cancelled while the approval was outstanding.
                self._resolve_pending_approval_locked(
                    active, approval, "cancelled", "turn_cancelled"
                )
            return False

    def _resolve_pending_approval_locked(
        self,
        active: _ActiveTurn,
        approval: _Approval,
        decision: str,
        reason: str,
    ) -> None:
        data: dict[str, Any] = {
            "approval_id": approval.approval_id,
            "decision": decision,
            "reason": reason,
        }
        try:
            active.journal.append_event(active.turn_id, "approval.resolved", data)
        except TurnJournalPersistenceError as exc:
            active.persistence_error = exc
            active.cancel_event.set()
            self._cond.notify_all()
            approval.status = decision
            approval.decision = decision
            self._approvals.pop(approval.approval_id, None)
            return
        approval.status = decision
        approval.decision = decision
        self._approvals.pop(approval.approval_id, None)
        self._broadcast_locked(active.conversation_id)
        self._observe_turn_event(
            active,
            "approval.resolved",
            {
                "approval_id": approval.approval_id,
                "decision": decision,
                "reason": reason,
            },
        )

    def resolve_approval(self, approval_id: str, decision: str) -> dict[str, Any]:
        with self._cond:
            approval = self._approvals.get(approval_id)
            if approval is None:
                raise ProtocolError(
                    404, "unknown_approval", f"Approval {approval_id!r} was not found"
                )
            if approval.status != "pending":
                raise ProtocolError(
                    409,
                    "approval_already_resolved",
                    f"Approval {approval_id!r} is already {approval.status}",
                )
            active = approval.active
            if active.finished:
                raise ProtocolError(
                    409, "approval_already_resolved", "The turn is no longer active"
                )
            try:
                active.journal.append_event(
                    active.turn_id,
                    "approval.resolved",
                    {"approval_id": approval_id, "decision": decision},
                )
            except TurnJournalPersistenceError as exc:
                raise ProtocolError(
                    500, "persistence_error", "Could not persist the approval decision"
                ) from exc
            approval.status = "resolved"
            approval.decision = decision
            self._broadcast_locked(active.conversation_id)
            self._observe_turn_event(
                active,
                "approval.resolved",
                {"approval_id": approval_id, "decision": decision},
            )
            self._cond.notify_all()
        return {"approval_id": approval_id, "decision": decision}

    # ------------------------------------------------------------------ #
    # Delta coalescing worker
    # ------------------------------------------------------------------ #

    def _ensure_flusher_locked(self) -> None:
        if self._flusher is not None and self._flusher.is_alive():
            return
        thread = threading.Thread(
            target=self._flush_loop,
            name="yukteva-delta-flusher",
            daemon=True,
        )
        self._flusher = thread
        thread.start()

    def _flush_loop(self) -> None:
        with self._flush_cond:
            while not self._closing:
                now = time.monotonic()
                due: list[_ActiveTurn] = []
                next_deadline: Optional[float] = None
                for active in self._active_by_conv.values():
                    if not active.delta_buffer or active.finished:
                        continue
                    if active.next_flush_at <= now:
                        due.append(active)
                    elif next_deadline is None or active.next_flush_at < next_deadline:
                        next_deadline = active.next_flush_at
                if due:
                    for active in due:
                        try:
                            self._flush_delta_locked(active)
                        except Exception as exc:
                            self._announce_persistence_failure_locked(active, exc)
                            active.cancel_event.set()
                            self._cond.notify_all()
                    continue
                timeout = None if next_deadline is None else max(0.0, next_deadline - now)
                self._flush_cond.wait(timeout)

    # ------------------------------------------------------------------ #
    # SSE stream (replay + live tail) and shutdown
    # ------------------------------------------------------------------ #

    def iter_sse(
        self,
        conversation_id: str,
        agent: str,
        after_event_id: Optional[str] = None,
        heartbeat: Optional[float] = None,
    ) -> Iterator[bytes]:
        """Yield SSE frames: replay persisted events, then tail the journal.

        ``agent`` is the conversation's API agent id. The journal remains the
        single source of truth; readers re-read after every generation wake.
        """
        journal_agent = AGENT_API_TO_JOURNAL[agent]
        journal = self._journal_for_agent(journal_agent)
        hb = self._heartbeat_seconds if heartbeat is None else float(heartbeat)
        cursor: Optional[str] = None

        if after_event_id is not None:
            try:
                existing = journal.replay_events(conversation_id)
            except TurnJournalPersistenceError as exc:
                yield sse_encode(
                    synthetic_session_info(
                        conversation_id,
                        "journal_unavailable",
                        f"Could not read the turn journal: {exc}",
                    )
                )
                return
            if any(entry.get("event_id") == after_event_id for entry in existing):
                cursor = after_event_id
            else:
                # Unknown/expired cursor: say so, then replay what remains.
                yield sse_encode(
                    synthetic_session_info(
                        conversation_id,
                        "history_expired",
                        "Requested event is no longer available; replaying available history",
                    )
                )

        yield sse_comment("connected")
        ephemeral_index: Optional[int] = None

        while True:
            with self._cond:
                if self._closing:
                    return
                generation = self._generations.get(conversation_id, 0)
                queue = self._ephemeral.get(conversation_id, [])
                if ephemeral_index is None:
                    ephemeral_index = len(queue)
                new_ephemeral = queue[ephemeral_index:]
                ephemeral_index += len(new_ephemeral)

            try:
                events = journal.replay_events(conversation_id, after_event_id=cursor)
            except TurnJournalPersistenceError as exc:
                yield sse_encode(
                    synthetic_session_info(
                        conversation_id,
                        "journal_unavailable",
                        f"Could not read the turn journal: {exc}",
                    )
                )
                return

            for entry in events:
                yield sse_encode(wire_event_from_journal(entry))
                cursor = entry.get("event_id") or cursor
            for event in new_ephemeral:
                yield sse_encode(event)

            with self._cond:
                if self._closing:
                    return
                deadline = time.monotonic() + hb
                while not self._closing and self._generations.get(conversation_id, 0) == generation:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    self._cond.wait(remaining)
                if self._closing:
                    return
                if self._generations.get(conversation_id, 0) != generation:
                    continue
            yield sse_comment("ping")

    def close(self) -> None:
        """Stop background helpers and wake connected SSE readers."""
        with self._cond:
            self._closing = True
            for active in self._active_by_conv.values():
                active.cancel_event.set()
            self._cond.notify_all()
            self._flush_cond.notify_all()
