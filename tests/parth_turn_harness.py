"""Test harness that drives PARTH through the production runtime turn loop.

The legacy browser UI (``PARTH/parth_ui.py``) used to provide ``run_turn`` for
tests that exercise PARTH turn behaviour (context fitting, progress retries,
evidence nudges, cancellation, history refusal). This harness calls
``AgentsBackend._parth_loop`` directly inside PARTH's turn context, so the
tests cover the real desktop path with no HTTP server, browser page, or
TTS/STT involved.
"""

from __future__ import annotations

from runtime.agents_backend import AgentsBackend
from runtime.backend import TurnCancelled


class _HarnessRequest:
    def __init__(self, text, on_delta=None, on_status=None, is_cancelled=None):
        self.text = text
        self.attachments = []
        self.agent = "PARTH"
        self.agent_id = "parth"
        self._on_delta = on_delta
        self._on_status = on_status
        self._is_cancelled = is_cancelled
        self.deltas = []

    def emit_delta(self, chunk):
        self.deltas.append(chunk)
        if self._on_delta:
            self._on_delta(chunk)

    def emit_status(self, text):
        if self._on_status:
            self._on_status(text)

    def emit_tool_call(self, call_id, name, args):
        pass

    def emit_tool_result(self, call_id, name, status, summary):
        pass

    def is_cancelled(self):
        return bool(self._is_cancelled and self._is_cancelled())


class ParthTurnHarness:
    """Small compatibility facade for PARTH turn tests (formerly ``parth_ui``)."""

    def __init__(self, parth):
        self.P = parth
        self.STATE = {"chat_id": None, "messages": [], "summary": ""}
        self._backend = AgentsBackend.__new__(AgentsBackend)

    def open_chat(self, cid=None):
        P = self.P
        P.forget_web_topic()
        P.forget_file_topic()
        P.forget_chat_topic()
        P.reliability.mark_state_reseeded()
        self.STATE = {"chat_id": cid or "chat-test", "messages": [], "summary": ""}
        P.state["summary"] = ""
        P.state["untrusted"] = []
        P.state["turn"] = 0
        P.state["tainted"] = False
        return self.current_chat()

    def current_chat(self):
        return {
            "id": self.STATE.get("chat_id") or "chat-test",
            "title": "Test",
            "messages": self.STATE["messages"],
            "summary": self.STATE.get("summary") or "",
        }

    def run_turn(self, user_text, on_delta=None, on_status=None, image=None,
                 image_label="", is_cancelled=None):
        P = self.P
        request = _HarnessRequest(user_text, on_delta, on_status, is_cancelled)
        history = [dict(m) for m in self.STATE.get("messages") or []]
        with P.reliability.turn_scope(
            agent="parth", conversation_id=self.STATE.get("chat_id") or None
        ) as ctx:
            P.state["conversation_id"] = ctx.conversation_id
            P.state["turn_id"] = ctx.turn_id
            try:
                result = self._backend._parth_loop(P, request, history, {})
            except TurnCancelled:
                return "", []
        messages = self.STATE.setdefault("messages", [])
        messages.append({"role": "user", "content": user_text})
        if result.reply:
            messages.append({"role": "assistant", "content": result.reply})
        self.STATE["summary"] = P.state.get("summary", "")
        return result.reply, result.trace
