"""Conversation store write amplification bounds and inflight recovery."""

import json
import time

import runtime.agents_backend as backend_module
from runtime.agents_backend import ConversationStore


def _streaming_store(tmp_path):
    store = ConversationStore(tmp_path / "conversations.json")
    conv = store.create_conversation("parth", "Streaming writes")
    store.append_user_message(conv["id"], "u-1", "hello")
    store.start_assistant_message(conv["id"], "a-1", "turn-1")
    return store, conv


def test_non_terminal_updates_use_inflight_snapshot_without_full_store_writes(tmp_path):
    store, conv = _streaming_store(tmp_path)
    main = tmp_path / "conversations.json"
    before = main.read_bytes()
    saves = []
    original_save = store._save_locked

    def spy_save():
        saves.append(1)
        return original_save()

    store._save_locked = spy_save

    store.record_delta(conv["id"], "a-1", "partial ")
    store.record_status(conv["id"], "a-1", "running tool")
    store.record_tool_call(
        conv["id"], "a-1", "call-1", "read_file", {"path": "a.ts"}
    )
    store.record_tool_result(
        conv["id"], "a-1", "call-1", "read_file", "done", "ok"
    )

    assert saves == []
    assert main.read_bytes() == before
    live = store.list_messages(conv["id"])[-1]
    assert live["content"] == "partial "
    assert live["status_text"] == "running tool"
    assert live["tool_calls"][0]["status"] == "done"
    assert live["tool_calls"][0]["summary"] == "ok"
    assert store._inflight_path().is_file()

    # Approval events remain durable full saves, including the pending
    # non-terminal display state accumulated in memory.
    store.record_approval_request(
        conv["id"],
        "a-1",
        "ap-1",
        call_id="call-1",
        command="read_file: a.ts",
        risk="low",
        expires_at=None,
    )
    assert saves == [1]
    assert not store._inflight_path().exists()
    stored = json.loads(main.read_text(encoding="utf-8"))
    assistant = stored["conversations"][conv["id"]]["messages"][-1]
    assert assistant["status"] == "streaming"
    assert assistant["content"] == "partial "
    assert assistant["status_text"] == "running tool"
    assert assistant["tool_calls"][0]["status"] == "done"
    assert assistant["approvals"][0]["approval_id"] == "ap-1"


def test_inflight_snapshots_are_throttled_and_bounded(tmp_path, monkeypatch):
    store, conv = _streaming_store(tmp_path)
    writes = []
    original_write = store._write_inflight_locked

    def spy_write(now=None):
        writes.append(now)
        return original_write(now)

    store._write_inflight_locked = spy_write
    monkeypatch.setattr(backend_module, "INFLIGHT_SAVE_INTERVAL_SECONDS", 60)
    store._last_inflight_save = time.monotonic()

    for index in range(25):
        store.record_delta(conv["id"], "a-1", f"t{index} ")
        store.record_status(conv["id"], "a-1", f"status {index}")
        store.record_tool_call(conv["id"], "a-1", "call-1", "tool", {"i": index})

    assert writes == []
    assert not store._inflight_path().exists()
    assert store.list_messages(conv["id"])[-1]["content"].startswith("t0 ")

    store._last_inflight_save = time.monotonic() - 61
    store.record_delta(conv["id"], "a-1", "last")
    assert len(writes) == 1
    assert store._inflight_path().is_file()
    store.record_delta(conv["id"], "a-1", " still throttled")
    assert len(writes) == 1


def test_inflight_snapshot_merges_and_recovers_after_crash(tmp_path):
    store, conv = _streaming_store(tmp_path)
    other = store.create_conversation("nala", "Other")
    store.record_delta(conv["id"], "a-1", "partial reply")
    store.record_status(conv["id"], "a-1", "tool running")
    store.record_tool_call(
        conv["id"], "a-1", "call-9", "run_command", {"command": "echo hi"}
    )
    store._last_inflight_save = float("-inf")
    store.record_tool_result(
        conv["id"], "a-1", "call-9", "run_command", "done", "hi"
    )

    sidecar = json.loads(store._inflight_path().read_text(encoding="utf-8"))
    assert set(sidecar["entries"]) == {conv["id"]}
    assert other["id"] not in sidecar["entries"]
    main_before = json.loads(
        (tmp_path / "conversations.json").read_text(encoding="utf-8")
    )
    persisted = main_before["conversations"][conv["id"]]["messages"][-1]
    assert persisted["status"] == "streaming"
    assert persisted["content"] == ""

    recovered = ConversationStore(tmp_path / "conversations.json")
    assistant = recovered.list_messages(conv["id"])[-1]
    assert assistant["status"] == "error"
    assert assistant["content"] == "partial reply"
    assert assistant["error"] == backend_module.INTERRUPTED_REPLY_ERROR
    assert assistant["status_text"] is None
    assert assistant["tool_calls"][0]["status"] == "done"
    assert assistant["tool_calls"][0]["summary"] == "hi"
    assert not store._inflight_path().exists()

    reloaded = ConversationStore(tmp_path / "conversations.json")
    stored = reloaded.list_messages(conv["id"])[-1]
    assert stored["status"] == "error"
    assert stored["content"] == "partial reply"


def test_terminal_writes_persist_full_state_and_ignore_stale_inflight(tmp_path):
    store, conv = _streaming_store(tmp_path)
    store.record_delta(conv["id"], "a-1", "full answer")
    stale = {
        "version": 1,
        "generation": max(0, store._generation - 1),
        "entries": {
            conv["id"]: {
                "a-1": {
                    "id": "a-1",
                    "role": "assistant",
                    "content": "STALE",
                    "status": "streaming",
                }
            }
        },
    }

    store.finish_assistant_done(conv["id"], "a-1", "final answer")
    stored = json.loads(
        (tmp_path / "conversations.json").read_text(encoding="utf-8")
    )
    assistant = stored["conversations"][conv["id"]]["messages"][-1]
    assert assistant["status"] == "done"
    assert assistant["content"] == "final answer"
    assert not store._inflight_path().exists()

    # A leftover sidecar from an older durable generation must never overwrite
    # newer durable terminal state on reload.
    store._inflight_path().write_text(json.dumps(stale), encoding="utf-8")
    reloaded = ConversationStore(tmp_path / "conversations.json")
    reloaded_assistant = reloaded.list_messages(conv["id"])[-1]
    assert reloaded_assistant["status"] == "done"
    assert reloaded_assistant["content"] == "final answer"
    assert not store._inflight_path().exists()


def test_inflight_write_failure_does_not_break_streaming(tmp_path):
    store, conv = _streaming_store(tmp_path)
    inflight = store._inflight_path()
    inflight.mkdir()
    store._last_inflight_save = float("-inf")

    store.record_delta(conv["id"], "a-1", "resilient")
    assert store.list_messages(conv["id"])[-1]["content"] == "resilient"
    assert not list(tmp_path.glob("conversations.json.inflight.tmp-*"))
