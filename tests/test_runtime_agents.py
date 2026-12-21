"""Phase 4 tests: real PARTH/NALA backend wiring behind the frozen v1 contract."""

from __future__ import annotations

import contextlib
import json
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from runtime.agents_backend import (  # noqa: E402
    INTERRUPTED_REPLY_ERROR,
    AgentsBackend,
    ConversationStore,
    _SinkWriter,
)
from runtime.backend import (  # noqa: E402
    BackendUnavailable,
    RuntimeBackend,
    TurnCancelled,
    TurnResult,
)
from runtime.protocol import wire_event_from_journal  # noqa: E402
from runtime.service import RuntimeService  # noqa: E402
from shared.turn_journal import get_turn_journal  # noqa: E402


def _wait_for(predicate, timeout=5.0, interval=0.02):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(interval)
    raise AssertionError("condition was not met in time")


def _events(journal_file: Path, conversation_id: str) -> list[dict]:
    journal = get_turn_journal("PARTH", journal_file)
    return journal.replay_events(conversation_id)


def _wire_types(events: list[dict]) -> list[str]:
    mapping = {
        "turn.start": "turn.start",
        "turn.delta": "message.delta",
        "turn.status": "message.status",
        "turn.done": "message.done",
        "turn.error": "message.error",
        "turn.interrupted": "turn.cancelled",
        "turn.confirm": "approval.request",
        "approval.resolved": "approval.resolved",
        "tool.call": "tool.call",
        "tool.result": "tool.result",
    }
    return [mapping.get(str(event.get("event_type")), str(event.get("event_type"))) for event in events]


def _start_service(tmp_path, backend, *, delta_flush_seconds=0.0):
    journal_file = tmp_path / "journal" / "turn_events.jsonl"
    service = RuntimeService(
        backend=backend,
        journal_file=journal_file,
        delta_flush_seconds=delta_flush_seconds,
        heartbeat_seconds=0.05,
    )
    return service, journal_file


def _send(service: RuntimeService, conversation_id: str, text: str = "hello"):
    return service.start_turn(
        conversation_id,
        {
            "agent": None,
            "text": text,
            "user_message_id": "u-1",
            "assistant_message_id": "a-1",
        },
    )


# --------------------------------------------------------------------------- #
# Conversation store
# --------------------------------------------------------------------------- #


def test_conversation_store_persists_atomically_and_derives_from_journal(tmp_path):
    journal_file = tmp_path / "journal" / "turn_events.jsonl"
    store = ConversationStore(journal_file.parent / "conversations.json")
    conv = store.create_conversation("parth", "New conversation")
    assert conv["id"].startswith("conv-")
    assert "messages" not in conv
    assert store.get_conversation(conv["id"])["message_count"] == 0
    assert store.list_messages(conv["id"]) == []

    store.append_user_message(conv["id"], "u-1", "Plan the release")
    store.finish_assistant_done(conv["id"], "a-1", "Here is the plan.")
    reloaded = ConversationStore(journal_file.parent / "conversations.json")
    messages = reloaded.list_messages(conv["id"])
    assert [m["role"] for m in messages] == ["user", "assistant"]
    assert messages[1]["content"] == "Here is the plan."
    meta = reloaded.get_conversation(conv["id"])
    assert meta["title"] == "Plan the release"
    assert meta["message_count"] == 2
    assert meta["preview"] == "Here is the plan."
    assert "messages" not in meta
    assert not list((journal_file.parent).glob("conversations.json.tmp-*"))

    # A corrupt store is moved aside instead of crashing the runtime.
    (journal_file.parent / "conversations.json").write_text("{not json", encoding="utf-8")
    recovered = ConversationStore(journal_file.parent / "conversations.json")
    assert recovered.list_conversations() == []
    assert list((journal_file.parent).glob("conversations.json.corrupt-*"))


def test_conversation_store_persists_and_clears_usage(tmp_path):
    journal_file = tmp_path / "journal" / "turn_events.jsonl"
    store = ConversationStore(journal_file.parent / "conversations.json")
    conv = store.create_conversation("parth", "Usage")
    usage = {
        "prompt_tokens": 6200,
        "completion_tokens": 340,
        "context_limit": 32768,
        "remaining_tokens": 26568,
        "percent": 18.9,
        "estimated": False,
        "model": "qwen3.5-9b-text",
    }
    store.append_user_message(conv["id"], "u-1", "Hello")
    store.finish_assistant_done(conv["id"], "a-1", "Hi", usage=usage)

    reloaded = ConversationStore(journal_file.parent / "conversations.json")
    messages = reloaded.list_messages(conv["id"])
    assert messages[1]["usage"] == usage

    # A fresh turn resets the bubble's usage until the new result arrives.
    reloaded.start_assistant_message(conv["id"], "a-2", "turn-2")
    assert "usage" not in reloaded.list_messages(conv["id"])[-1]


def test_conversation_store_recovers_interrupted_streaming_messages(tmp_path):
    journal_file = tmp_path / "journal" / "turn_events.jsonl"
    store = ConversationStore(journal_file.parent / "conversations.json")
    conv = store.create_conversation("parth", "Crash recovery")
    store.append_user_message(conv["id"], "u-1", "go")
    store.start_assistant_message(conv["id"], "a-1", "turn-1")
    store.record_delta(conv["id"], "a-1", "partial reply")
    store.record_status(conv["id"], "a-1", "running tool")
    store.record_tool_call(
        conv["id"], "a-1", "call-1", "run_command", {"command": "echo hi"}
    )
    store.record_approval_request(
        conv["id"],
        "a-1",
        "ap-1",
        call_id="call-1",
        command="run_command: echo hi",
        risk="high",
        expires_at=None,
    )
    # Simulate a hard process kill mid-turn: the persisted assistant bubble is
    # still "streaming" with a running tool and a pending approval.
    persisted = json.loads(
        (journal_file.parent / "conversations.json").read_text(encoding="utf-8")
    )
    assert persisted["conversations"][conv["id"]]["messages"][-1]["status"] == "streaming"

    recovered = ConversationStore(journal_file.parent / "conversations.json")
    messages = recovered.list_messages(conv["id"])
    assert messages[0]["role"] == "user"
    assert messages[0]["status"] == "done"
    assistant = messages[-1]
    assert assistant["status"] == "error"
    assert assistant["content"] == "partial reply"
    assert assistant["error"] == INTERRUPTED_REPLY_ERROR
    assert assistant["status_text"] is None
    assert assistant["tool_calls"][0]["status"] == "cancelled"
    assert assistant["tool_calls"][0]["summary"] == "Interrupted when the runtime stopped."
    assert assistant["approvals"][0]["status"] == "cancelled"
    assert "submitting" not in assistant["approvals"][0]
    assert not any(m.get("status") == "streaming" for m in messages)
    assert not list((journal_file.parent).glob("conversations.json.tmp-*"))

    # Recovery is persisted so a second restart sees the same terminal state.
    reloaded = ConversationStore(journal_file.parent / "conversations.json")
    stored = reloaded.list_messages(conv["id"])[-1]
    assert stored["status"] == "error"
    assert stored["content"] == "partial reply"
    assert stored["error"] == INTERRUPTED_REPLY_ERROR
    assert stored["approvals"][0]["status"] == "cancelled"


def test_sink_writer_supports_binary_stdout_writes():
    sink = _SinkWriter()
    with contextlib.redirect_stdout(sink):
        print("text output")
        written = sys.stdout.buffer.write(b"binary output\n")
        sys.stdout.flush()
    assert written == len(b"binary output\n")
    assert sink.writable() is True
    assert sink.isatty() is False


def test_backend_default_store_lives_beside_the_journal(tmp_path):
    journal_file = tmp_path / "journal" / "turn_events.jsonl"
    backend = AgentsBackend(journal_file=journal_file, runners={})
    assert backend.store.path == journal_file.parent / "conversations.json"


# --------------------------------------------------------------------------- #
# Service + fake runner (fast, deterministic contract checks)
# --------------------------------------------------------------------------- #


def test_fake_runner_streams_and_persists_messages(tmp_path):
    def runner(request, history):
        request.emit_delta("Hel")
        request.emit_delta("lo")
        request.emit_status("finishing")
        return TurnResult(reply="Hello")

    backend = AgentsBackend(
        journal_file=tmp_path / "journal" / "turn_events.jsonl",
        runners={"parth": runner},
    )
    service, journal_file = _start_service(tmp_path, backend)
    conversation = backend.create_conversation("parth", "Hello")
    accepted = _send(service, conversation["id"])
    assert accepted["accepted"] is True
    _wait_for(lambda: service._active_by_turn.get(accepted["turn_id"]) is None)

    events = _events(journal_file, conversation["id"])
    types = _wire_types(events)
    assert "turn.start" in types
    assert "message.delta" in types
    assert "message.status" in types
    assert types[-1] == "message.done"
    done = [e for e in events if e["event_type"] == "turn.done"][0]
    assert done["data"]["result"]["reply"] == "Hello"

    messages = service.list_messages(conversation["id"])["messages"]
    assert [m["role"] for m in messages] == ["user", "assistant"]
    assert messages[1]["content"] == "Hello"
    assert messages[1]["status"] == "done"
    assert messages[1]["turn_id"] == accepted["turn_id"]
    assert messages[1]["status_text"] is None
    assert messages[1]["tool_calls"] == []
    assert messages[1]["approvals"] == []


def test_fake_runner_usage_reaches_turn_done_wire_event_and_history(tmp_path):
    usage = {
        "prompt_tokens": 1234,
        "completion_tokens": 56,
        "context_limit": 32768,
        "remaining_tokens": 31534,
        "percent": 3.8,
        "estimated": False,
        "model": "test-model",
    }

    def runner(request, history):
        request.emit_delta("Hello")
        return TurnResult(reply="Hello", usage=usage)

    backend = AgentsBackend(
        journal_file=tmp_path / "journal" / "turn_events.jsonl",
        runners={"parth": runner},
    )
    service, journal_file = _start_service(tmp_path, backend)
    conversation = backend.create_conversation("parth", "Usage")
    accepted = _send(service, conversation["id"])
    _wait_for(lambda: service._active_by_turn.get(accepted["turn_id"]) is None)

    events = _events(journal_file, conversation["id"])
    done = [event for event in events if event["event_type"] == "turn.done"][-1]
    assert done["data"]["result"]["usage"] == usage
    wire_done = wire_event_from_journal(done)
    assert wire_done["type"] == "message.done"
    assert wire_done["data"]["usage"] == usage

    messages = service.list_messages(conversation["id"])["messages"]
    assert messages[1]["usage"] == usage


def test_approval_allow_deny_and_cancel(tmp_path):
    decisions: list[bool] = []

    def runner(request, history):
        allowed = request.request_approval(
            "run_command: echo hi", call_id="call-1", risk="high"
        )
        decisions.append(allowed)
        return TurnResult(reply="allowed" if allowed else "denied")

    backend = AgentsBackend(
        journal_file=tmp_path / "journal" / "turn_events.jsonl",
        runners={"parth": runner},
    )
    service, journal_file = _start_service(tmp_path, backend)
    conversation = backend.create_conversation("parth", "Approval")

    def pending_approval():
        with service._cond:
            return next(iter(service._approvals), None)

    for decision, expected in (("allow", True), ("deny", False)):
        accepted = _send(service, conversation["id"])
        approval_id = _wait_for(pending_approval)
        service.resolve_approval(approval_id, decision)
        _wait_for(lambda: service._active_by_turn.get(accepted["turn_id"]) is None)
        assert decisions[-1] is expected
        assert _wire_types(_events(journal_file, conversation["id"]))[-1] == "message.done"

    # Cancel while an approval is outstanding -> explicit cancelled resolution.
    accepted = _send(service, conversation["id"])
    _wait_for(pending_approval)
    service.cancel_turn(accepted["turn_id"])
    _wait_for(lambda: service._active_by_turn.get(accepted["turn_id"]) is None)
    events = _events(journal_file, conversation["id"])
    assert _wire_types(events)[-1] == "turn.cancelled"
    resolved = [e for e in events if e["event_type"] == "approval.resolved"]
    assert resolved[-1]["data"]["decision"] == "cancelled"
    messages = service.list_messages(conversation["id"])["messages"]
    assistant = messages[-1]
    assert assistant["status"] == "stopped"
    assert assistant["status_text"] == "Stopped by user."
    assert assistant["approvals"][-1]["status"] == "cancelled"


def test_cancel_stops_deltas_and_reports_user_cancelled(tmp_path):
    def runner(request, history):
        for index in range(100):
            if request.is_cancelled():
                raise TurnCancelled()
            request.emit_delta(f"chunk-{index} ")
            time.sleep(0.01)
        return TurnResult(reply="finished")

    backend = AgentsBackend(
        journal_file=tmp_path / "journal" / "turn_events.jsonl",
        runners={"parth": runner},
    )
    service, journal_file = _start_service(tmp_path, backend)
    conversation = backend.create_conversation("parth", "Cancel")
    accepted = _send(service, conversation["id"])
    _wait_for(
        lambda: any(
            e["event_type"] == "turn.delta" for e in _events(journal_file, conversation["id"])
        )
    )
    service.cancel_turn(accepted["turn_id"])
    _wait_for(lambda: service._active_by_turn.get(accepted["turn_id"]) is None)
    events = _events(journal_file, conversation["id"])
    assert _wire_types(events)[-1] == "turn.cancelled"
    interrupted = [e for e in events if e["event_type"] == "turn.interrupted"][-1]
    assert interrupted["data"]["reason"] == "user_cancelled"
    messages = service.list_messages(conversation["id"])["messages"]
    assert messages[-1]["role"] == "assistant"
    assert messages[-1]["status"] == "stopped"
    assert messages[-1]["turn_id"] == accepted["turn_id"]
    assert messages[-1]["content"].startswith("chunk-")
    assert messages[-1]["status_text"] == "Stopped by user."

    reloaded = ConversationStore(journal_file.parent / "conversations.json")
    stored = reloaded.list_messages(conversation["id"])
    assert stored[-1]["status"] == "stopped"
    assert stored[-1]["content"] == messages[-1]["content"]
    assert stored[-1]["status_text"] == "Stopped by user."


def test_history_persists_tools_approvals_status_and_reply_after_reload(tmp_path):
    def runner(request, history):
        request.emit_status("running tool")
        request.emit_tool_call("call-1", "run_command", {"command": "echo hi"})
        allowed = request.request_approval(
            "run_command: echo hi", call_id="call-1", risk="high"
        )
        request.emit_tool_result(
            "call-1", "run_command", "done" if allowed else "denied", "hi"
        )
        request.emit_delta("partial ")
        request.emit_delta("answer")
        return TurnResult(reply="partial answer")

    backend = AgentsBackend(
        journal_file=tmp_path / "journal" / "turn_events.jsonl",
        runners={"parth": runner},
    )
    service, journal_file = _start_service(tmp_path, backend)
    conversation = backend.create_conversation("parth", "Activity")
    accepted = _send(service, conversation["id"])

    def pending_approval():
        with service._cond:
            return next(iter(service._approvals), None)

    approval_id = _wait_for(pending_approval)
    live = service.list_messages(conversation["id"])["messages"]
    assistant = live[-1]
    assert assistant["status"] == "streaming"
    assert assistant["status_text"] == "running tool"
    assert assistant["turn_id"] == accepted["turn_id"]
    assert assistant["tool_calls"] == [
        {
            "call_id": "call-1",
            "name": "run_command",
            "args": {"command": "echo hi"},
            "status": "running",
            "summary": None,
        }
    ]
    assert assistant["approvals"][0]["approval_id"] == approval_id
    assert assistant["approvals"][0]["status"] == "pending"
    assert assistant["approvals"][0]["command"] == "run_command: echo hi"
    assert assistant["approvals"][0]["risk"] == "high"

    service.resolve_approval(approval_id, "allow")
    _wait_for(lambda: service._active_by_turn.get(accepted["turn_id"]) is None)

    reloaded = ConversationStore(journal_file.parent / "conversations.json")
    stored = reloaded.list_messages(conversation["id"])[-1]
    assert stored["status"] == "done"
    assert stored["content"] == "partial answer"
    assert stored["status_text"] is None
    assert stored["turn_id"] == accepted["turn_id"]
    assert stored["tool_calls"] == [
        {
            "call_id": "call-1",
            "name": "run_command",
            "args": {"command": "echo hi"},
            "status": "done",
            "summary": "hi",
        }
    ]
    assert stored["approvals"][0]["approval_id"] == approval_id
    assert stored["approvals"][0]["status"] == "allow"
    assert stored["approvals"][0]["call_id"] == "call-1"


def test_history_keeps_partial_reply_and_tools_on_error(tmp_path):
    def runner(request, history):
        request.emit_status("reading file")
        request.emit_tool_call("call-2", "read_file", {"path": "a.ts"})
        request.emit_delta("Partial reply")
        raise RuntimeError("boom")

    backend = AgentsBackend(
        journal_file=tmp_path / "journal" / "turn_events.jsonl",
        runners={"parth": runner},
    )
    service, journal_file = _start_service(tmp_path, backend)
    conversation = backend.create_conversation("parth", "Error fidelity")
    accepted = _send(service, conversation["id"])
    _wait_for(lambda: service._active_by_turn.get(accepted["turn_id"]) is None)

    reloaded = ConversationStore(journal_file.parent / "conversations.json")
    stored = reloaded.list_messages(conversation["id"])[-1]
    assert stored["status"] == "error"
    assert stored["content"] == "Partial reply"
    assert stored["error"] == "boom"
    assert stored["status_text"] is None
    assert stored["turn_id"] == accepted["turn_id"]
    assert stored["tool_calls"][0]["call_id"] == "call-2"
    assert stored["tool_calls"][0]["name"] == "read_file"
    assert stored["tool_calls"][0]["status"] == "running"


def test_runner_errors_are_surfaced_honestly(tmp_path):
    def boom(request, history):
        raise RuntimeError("Ollama is not reachable")

    def unavailable(request, history):
        raise BackendUnavailable("PARTH could not be loaded", "import_failed")

    backend = AgentsBackend(
        journal_file=tmp_path / "journal" / "turn_events.jsonl",
        runners={"parth": boom, "nala": unavailable},
    )
    service, journal_file = _start_service(tmp_path, backend)
    conversation = backend.create_conversation("parth", "Errors")
    accepted = _send(service, conversation["id"])
    _wait_for(lambda: service._active_by_turn.get(accepted["turn_id"]) is None)
    error = [e for e in _events(journal_file, conversation["id"]) if e["event_type"] == "turn.error"][-1]
    assert error["data"]["code"] == "runtime_error"
    assert "Ollama is not reachable" in error["data"]["detail"]

    nala_conv = backend.create_conversation("nala", "Unavailable")
    accepted = _send(service, nala_conv["id"])
    _wait_for(lambda: service._active_by_turn.get(accepted["turn_id"]) is None)
    error = [e for e in _events(journal_file, nala_conv["id"]) if e["event_type"] == "turn.error"][-1]
    assert error["data"]["code"] == "backend_unavailable"
    assert "could not be loaded" in error["data"]["detail"]


def test_unwired_backend_still_reports_503(tmp_path):
    service = RuntimeService(
        backend=RuntimeBackend(),
        journal_file=tmp_path / "journal" / "turn_events.jsonl",
    )
    with pytest.raises(BackendUnavailable):
        service.list_conversations()
    assert service.health()["turns_available"] is False
    assert service.health()["phase"] == 4


# --------------------------------------------------------------------------- #
# Real agent loops with a fake Ollama client
# --------------------------------------------------------------------------- #


def _chunk(text: str = "", tool_calls=None, prompt=11, evals=7):
    return SimpleNamespace(
        message=SimpleNamespace(content=text, tool_calls=tool_calls or []),
        prompt_eval_count=prompt,
        eval_count=evals,
    )


def _tool_call(name: str, arguments: dict):
    return SimpleNamespace(function=SimpleNamespace(name=name, arguments=arguments))


class _FakeClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def chat(self, **kwargs):
        self.calls.append(kwargs)
        if not kwargs.get("stream"):
            return _chunk("summary")
        response = self.responses.pop(0) if self.responses else [_chunk("")]
        return iter(response)

    def show(self, _model):
        return SimpleNamespace(model_info={"x.block_count": 8})


class _FakeRequest:
    def __init__(self, agent: str, text: str, conversation_id: str):
        self.agent = agent.upper()
        self.agent_id = agent.lower()
        self.text = text
        self.conversation_id = conversation_id
        self.turn_id = "turn-fake"
        self.user_message_id = "u-1"
        self.assistant_message_id = "a-1"
        self.cancel_event = threading.Event()
        self.deltas: list[str] = []
        self.statuses: list[str] = []
        self.tool_calls: list[tuple] = []
        self.tool_results: list[tuple] = []
        self.approvals: list[tuple] = []

    def is_cancelled(self) -> bool:
        return self.cancel_event.is_set()

    @property
    def cancelled(self) -> bool:
        return self.cancel_event.is_set()

    def emit_delta(self, text: str) -> None:
        self.deltas.append(text)

    def emit_status(self, text: str) -> None:
        self.statuses.append(text)

    def emit_tool_call(self, call_id, name, args=None, status="running"):
        self.tool_calls.append((call_id, name, args, status))

    def emit_tool_result(self, call_id, name, status, summary):
        self.tool_results.append((call_id, name, status, summary))

    def request_approval(self, command, *, call_id=None, risk="medium", timeout=120):
        self.approvals.append((command, call_id, risk))
        return True


def test_real_parth_loop_streams_with_fake_client(tmp_path, monkeypatch):
    from runtime.agents_backend import _load_parth

    P = _load_parth()
    fake = _FakeClient([[_chunk("Hello "), _chunk("from PARTH")]])
    monkeypatch.setattr(P, "client", fake)
    monkeypatch.setenv("YUKTEVA_WORKSPACE", str(tmp_path))

    backend = AgentsBackend(journal_file=tmp_path / "journal" / "turn_events.jsonl")
    conv = backend.create_conversation("parth", "Real PARTH")
    request = _FakeRequest("parth", "hello", conv["id"])
    result = backend.start_turn(request)

    assert result.reply == "Hello from PARTH"
    assert request.deltas
    assert fake.calls and fake.calls[0]["stream"] is True
    assert result.usage is not None
    assert result.usage["prompt_tokens"] == 11
    assert result.usage["completion_tokens"] == 7
    assert result.usage["context_limit"] > 0
    assert result.usage["remaining_tokens"] == result.usage["context_limit"] - 11
    assert result.usage["estimated"] is False
    assert result.usage["model"] == P.state["model"]
    messages = backend.list_messages(conv["id"])
    assert [m["role"] for m in messages] == ["user", "assistant"]
    assert messages[1]["content"] == "Hello from PARTH"
    assert messages[1]["usage"] == result.usage


def test_real_parth_usage_is_estimated_without_ollama_counts(tmp_path, monkeypatch):
    from runtime.agents_backend import _load_parth

    P = _load_parth()
    fake = _FakeClient([[_chunk("Hello", prompt=0, evals=0)]])
    monkeypatch.setattr(P, "client", fake)
    monkeypatch.setenv("YUKTEVA_WORKSPACE", str(tmp_path))

    backend = AgentsBackend(journal_file=tmp_path / "journal" / "turn_events.jsonl")
    conv = backend.create_conversation("parth", "Estimated usage")
    request = _FakeRequest("parth", "hello", conv["id"])
    result = backend.start_turn(request)

    assert result.reply == "Hello"
    assert result.usage is not None
    assert result.usage["estimated"] is True
    assert result.usage["prompt_tokens"] > 0
    assert result.usage["completion_tokens"] == 0
    assert result.usage["context_limit"] > 0


def test_real_nala_loop_streams_with_fake_client(tmp_path, monkeypatch):
    from runtime.agents_backend import _load_nala

    N = _load_nala()
    fake = _FakeClient([[_chunk("Hello "), _chunk("from NALA")]])
    monkeypatch.setattr(N, "client", fake)
    monkeypatch.setenv("YUKTEVA_WORKSPACE", str(tmp_path))
    monkeypatch.setattr(N, "ensure_gpu_plan", lambda: None)

    backend = AgentsBackend(journal_file=tmp_path / "journal" / "turn_events.jsonl")
    conv = backend.create_conversation("nala", "Real NALA")
    request = _FakeRequest("nala", "hello", conv["id"])
    result = backend.start_turn(request)

    assert result.reply == "Hello from NALA"
    assert request.deltas
    assert result.usage is not None
    assert result.usage["prompt_tokens"] == 11
    assert result.usage["completion_tokens"] == 7
    assert result.usage["context_limit"] > 0
    assert result.usage["estimated"] is False
    messages = backend.list_messages(conv["id"])
    assert [m["role"] for m in messages] == ["user", "assistant"]
    assert messages[1]["content"] == "Hello from NALA"
    assert messages[1]["usage"] == result.usage


def test_real_parth_tool_call_emits_events_and_approval(tmp_path, monkeypatch):
    from runtime.agents_backend import _load_parth

    P = _load_parth()
    fake = _FakeClient(
        [
            [_chunk(tool_calls=[_tool_call("run_command", {"command": "echo yukteva"})])],
            [_chunk("Command finished.")],
        ]
    )
    monkeypatch.setattr(P, "client", fake)
    monkeypatch.setenv("YUKTEVA_WORKSPACE", str(tmp_path))

    backend = AgentsBackend(journal_file=tmp_path / "journal" / "turn_events.jsonl")
    conv = backend.create_conversation("parth", "Tools")
    request = _FakeRequest("parth", "run echo yukteva", conv["id"])
    result = backend.start_turn(request)

    assert result.reply == "Command finished."
    assert len(request.tool_calls) == 1
    call_id, name, args, status = request.tool_calls[0]
    assert name == "run_command"
    assert args["command"] == "echo yukteva"
    assert status == "running"
    assert request.tool_results[0][0] == call_id
    assert request.tool_results[0][2] == "done"
    assert request.approvals, "run_command must request explicit approval"
    assert request.approvals[0][2] == "high"
    assert result.trace and result.trace[0]["tool"] == "run_command"
    assert result.usage is not None
    assert result.usage["completion_tokens"] == 14


def test_real_nala_cancel_stops_the_turn(tmp_path, monkeypatch):
    from runtime.agents_backend import _load_nala

    N = _load_nala()

    class SlowClient(_FakeClient):
        def chat(self, **kwargs):
            self.calls.append(kwargs)
            if not kwargs.get("stream"):
                return _chunk("summary")

            def gen():
                for index in range(200):
                    time.sleep(0.01)
                    yield _chunk(f"tick-{index} ")

            return gen()

    fake = SlowClient([])
    monkeypatch.setattr(N, "client", fake)
    monkeypatch.setenv("YUKTEVA_WORKSPACE", str(tmp_path))
    monkeypatch.setattr(N, "ensure_gpu_plan", lambda: None)

    backend = AgentsBackend(journal_file=tmp_path / "journal" / "turn_events.jsonl")
    conv = backend.create_conversation("nala", "Cancel")
    request = _FakeRequest("nala", "hello", conv["id"])

    def cancel_after_first_delta() -> None:
        deadline = time.monotonic() + 5
        while not request.deltas and time.monotonic() < deadline:
            time.sleep(0.005)
        request.cancel_event.set()

    canceller = threading.Thread(target=cancel_after_first_delta, daemon=True)
    canceller.start()
    with pytest.raises(TurnCancelled):
        backend.start_turn(request)
    canceller.join(timeout=5)
    messages = backend.list_messages(conv["id"])
    assert messages[-1]["role"] == "assistant"
    assert messages[-1]["status"] == "stopped"
    assert messages[-1]["turn_id"] == "turn-fake"
    assert messages[-1]["content"].strip()
    assert "tick-" in messages[-1]["content"]
    assert messages[-1]["status_text"] == "Stopped by user."


def test_agent_status_reports_models_and_runner_availability(tmp_path):
    backend = AgentsBackend(
        journal_file=tmp_path / "journal" / "turn_events.jsonl",
        runners={"parth": lambda request, history: TurnResult(reply="ok")},
    )
    status = backend.agent_status()
    assert status["PARTH"]["available"] is True
    assert status["PARTH"]["reason"] == "ready"
    assert status["NALA"]["available"] is True
    assert status["NALA"]["model"]
