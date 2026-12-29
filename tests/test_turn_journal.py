"""Focused tests for the shared durable turn lifecycle and event log.

Covered:
- begin_turn / append_event / complete_turn lifecycle
- Turn state derivation (started, completed, interrupted, failed, uncertain)
- Unfinished turn recovery across new journal instances (simulated restart)
- Event replay after a given event ID (SSE reconnect)
- Duplicate turn_id rejection on begin_turn
- Cross-conversation isolation
- Agent-scoped unfinished turns
- Persistence across journal instances (same file)
- Malformed line tolerance
- session_info events
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from shared.turn_journal import (
    DuplicateTurnError,
    TurnJournal,
    TurnJournalPersistenceError,
    get_turn_journal,
)

# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #

def _read_journal_file(path: Path) -> list[dict]:
    rows = []
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def _base_event_id(conversation_id: str, seq: int) -> str:
    return f"{conversation_id}:{seq}"


# --------------------------------------------------------------------------- #
# lifecycle
# --------------------------------------------------------------------------- #

def test_begin_turn_append_complete(tmp_path):
    jf = tmp_path / "turn_events.jsonl"
    journal = TurnJournal("PARTH", jf)

    start_id = journal.begin_turn("conv-1", "turn-1")
    assert start_id == "conv-1:1"

    delta_id = journal.append_event("turn-1", "turn.delta",
                                    {"text": "hello", "index": 1})
    assert delta_id == "conv-1:2"

    done_id = journal.complete_turn("turn-1", {"reply": "hi"})
    assert done_id == "conv-1:3"

    # After completion, no unfinished turns remain.
    assert journal.get_unfinished_turns() == []


def test_begin_turn_returns_event_id(tmp_path):
    jf = tmp_path / "turn_events.jsonl"
    journal = TurnJournal("nala", jf)
    handle = journal.begin_turn("conv-1", "turn-custom")
    assert handle == "conv-1:1"


def test_turn_state_derived_from_last_event(tmp_path):
    jf = tmp_path / "turn_events.jsonl"
    journal = TurnJournal("PARTH", jf)

    journal.begin_turn("conv-1", "turn-1")
    state = journal.get_turn_state("turn-1")
    assert state is not None
    assert state["turn_id"] == "turn-1"
    assert state["status"] == "started"
    assert state["agent_id"] == "PARTH"
    assert state["conversation_id"] == "conv-1"
    assert state["last_event_id"] == "conv-1:1"

    journal.complete_turn("turn-1", {"reply": "done"})
    state = journal.get_turn_state("turn-1")
    assert state["status"] == "completed"
    assert state["finished_at"] is not None


def test_turn_state_interrupted_failed_uncertain(tmp_path):
    jf = tmp_path / "turn_events.jsonl"
    journal = TurnJournal("NALA", jf)

    journal.begin_turn("conv-1", "turn-int")
    journal.interrupt_turn("turn-int", "user_stop")
    assert journal.get_turn_state("turn-int")["status"] == "interrupted"

    journal.begin_turn("conv-1", "turn-fail")
    journal.fail_turn("turn-fail", "model_timeout")
    assert journal.get_turn_state("turn-fail")["status"] == "failed"

    journal.begin_turn("conv-1", "turn-unc")
    journal.uncertain_turn("turn-unc", "partial write possible")
    assert journal.get_turn_state("turn-unc")["status"] == "uncertain"


def test_get_turn_state_unknown_turn_returns_none(tmp_path):
    jf = tmp_path / "turn_events.jsonl"
    journal = TurnJournal("nala", jf)
    assert journal.get_turn_state("no-such-turn") is None


def test_unfinished_turns(tmp_path):
    jf = tmp_path / "turn_events.jsonl"
    journal = TurnJournal("nala", jf)

    journal.begin_turn("conv-1", "turn-unfinished")
    journal.begin_turn("conv-1", "turn-completed")
    journal.complete_turn("turn-completed", {"reply": "hi"})

    unfinished = journal.get_unfinished_turns()
    assert len(unfinished) == 1
    assert unfinished[0]["turn_id"] == "turn-unfinished"
    assert unfinished[0]["status"] == "started"


def test_unfinished_turns_excludes_all_terminal_statuses(tmp_path):
    jf = tmp_path / "turn_events.jsonl"
    journal = TurnJournal("nala", jf)

    journal.begin_turn("conv-1", "turn-done")
    journal.complete_turn("turn-done", {"reply": "hi"})
    journal.begin_turn("conv-1", "turn-failed")
    journal.fail_turn("turn-failed", "boom")
    journal.begin_turn("conv-1", "turn-interrupted")
    journal.interrupt_turn("turn-interrupted", "user_stop")
    journal.begin_turn("conv-1", "turn-uncertain")
    journal.uncertain_turn("turn-uncertain", "partial write possible")
    journal.begin_turn("conv-1", "turn-open")

    unfinished = journal.get_unfinished_turns()
    assert [u["turn_id"] for u in unfinished] == ["turn-open"]
    assert unfinished[0]["status"] == "started"


def test_unknown_turn_id_raises_value_error(tmp_path):
    jf = tmp_path / "turn_events.jsonl"
    journal = TurnJournal("nala", jf)

    with pytest.raises(ValueError):
        journal.append_event("no-such-turn", "turn.delta", {"text": "x"})
    with pytest.raises(ValueError):
        journal.complete_turn("no-such-turn")
    with pytest.raises(ValueError):
        journal.interrupt_turn("no-such-turn")
    with pytest.raises(ValueError):
        journal.fail_turn("no-such-turn")
    with pytest.raises(ValueError):
        journal.uncertain_turn("no-such-turn")


def test_unfinished_turns_scoped_by_agent(tmp_path):
    jf = tmp_path / "turn_events.jsonl"
    journal = TurnJournal("nala", jf)

    journal.begin_turn("conv-1", "turn-nala")
    journal.begin_turn("conv-2", "turn-parth")
    # turn-parth belongs to NALA agent_id in this journal; to test agent
    # scoping we use a second journal instance for PARTH.
    parth_journal = TurnJournal("PARTH", jf)
    parth_journal.begin_turn("conv-3", "turn-parth2")

    nala_unfinished = journal.get_unfinished_turns(agent_id="nala")
    assert len(nala_unfinished) == 2
    assert all(u["agent_id"] == "nala" for u in nala_unfinished)

    parth_unfinished = parth_journal.get_unfinished_turns(agent_id="PARTH")
    assert len(parth_unfinished) == 1
    assert parth_unfinished[0]["agent_id"] == "PARTH"
    assert parth_unfinished[0]["turn_id"] == "turn-parth2"


# --------------------------------------------------------------------------- #
# replay
# --------------------------------------------------------------------------- #

def test_replay_events_after_id(tmp_path):
    jf = tmp_path / "turn_events.jsonl"
    journal = TurnJournal("nala", jf)

    journal.begin_turn("conv-1", "turn-1")
    journal.append_event("turn-1", "turn.delta", {"text": "a", "index": 1})
    journal.append_event("turn-1", "turn.delta", {"text": "b", "index": 2})
    journal.append_event("turn-1", "turn.delta", {"text": "c", "index": 3})
    journal.complete_turn("turn-1", {"reply": "abc"})

    # Replay after the second event. complete_turn also creates an event
    # (seq 5), so we expect three events after conv-1:2.
    events = journal.replay_events("conv-1", after_event_id="conv-1:2")
    ids = [e["event_id"] for e in events]
    assert ids == ["conv-1:3", "conv-1:4", "conv-1:5"]


def test_replay_events_from_beginning(tmp_path):
    jf = tmp_path / "turn_events.jsonl"
    journal = TurnJournal("nala", jf)

    journal.begin_turn("conv-1", "turn-1")
    journal.append_event("turn-1", "turn.delta", {"text": "a", "index": 1})

    events = journal.replay_events("conv-1")
    ids = [e["event_id"] for e in events]
    assert ids == ["conv-1:1", "conv-1:2"]


def test_replay_events_empty_conversation(tmp_path):
    jf = tmp_path / "turn_events.jsonl"
    journal = TurnJournal("nala", jf)
    assert journal.replay_events("conv-empty") == []


def test_replay_events_no_duplicates(tmp_path):
    jf = tmp_path / "turn_events.jsonl"
    journal = TurnJournal("nala", jf)

    journal.begin_turn("conv-1", "turn-1")
    first = journal.replay_events("conv-1")
    second = journal.replay_events("conv-1", after_event_id="conv-1:1")
    assert len(second) == len(first) - 1
    assert all(e["event_id"] != "conv-1:1" for e in second)


# --------------------------------------------------------------------------- #
# duplicate turn rejection
# --------------------------------------------------------------------------- #

def test_begin_turn_duplicate_rejected(tmp_path):
    jf = tmp_path / "turn_events.jsonl"
    journal = TurnJournal("nala", jf)
    journal.begin_turn("conv-1", "turn-dup")

    with pytest.raises(DuplicateTurnError):
        journal.begin_turn("conv-1", "turn-dup")


def test_begin_turn_different_turn_ids_allowed(tmp_path):
    jf = tmp_path / "turn_events.jsonl"
    journal = TurnJournal("nala", jf)
    journal.begin_turn("conv-1", "turn-a")
    journal.begin_turn("conv-1", "turn-b")  # different turn_id, same conv
    assert journal.get_turn_state("turn-a")["status"] == "started"
    assert journal.get_turn_state("turn-b")["status"] == "started"


# --------------------------------------------------------------------------- #
# cross-conversation isolation
# --------------------------------------------------------------------------- #

def test_events_isolated_by_conversation(tmp_path):
    jf = tmp_path / "turn_events.jsonl"
    journal = TurnJournal("nala", jf)

    journal.begin_turn("conv-a", "turn-a1")
    journal.begin_turn("conv-b", "turn-b1")

    events_a = journal.replay_events("conv-a")
    assert len(events_a) == 1
    assert events_a[0]["turn_id"] == "turn-a1"

    events_b = journal.replay_events("conv-b")
    assert len(events_b) == 1
    assert events_b[0]["turn_id"] == "turn-b1"


# --------------------------------------------------------------------------- #
# persistence across instances (simulated restart)
# --------------------------------------------------------------------------- #

def test_recovery_across_instances(tmp_path):
    jf = tmp_path / "turn_events.jsonl"
    journal1 = TurnJournal("nala", jf)
    journal1.begin_turn("conv-1", "turn-1")
    journal1.append_event("turn-1", "turn.delta", {"text": "x", "index": 1})

    # Simulate restart: new instance reading the same file.
    journal2 = TurnJournal("nala", jf)
    state = journal2.get_turn_state("turn-1")
    assert state is not None
    assert state["status"] == "started"
    assert state["last_event_id"] == "conv-1:2"

    unfinished = journal2.get_unfinished_turns()
    assert len(unfinished) == 1
    assert unfinished[0]["turn_id"] == "turn-1"


def test_replay_after_restart(tmp_path):
    jf = tmp_path / "turn_events.jsonl"
    journal1 = TurnJournal("nala", jf)
    journal1.begin_turn("conv-1", "turn-1")
    journal1.append_event("turn-1", "turn.delta", {"text": "first", "index": 1})
    journal1.complete_turn("turn-1", {"reply": "done"})

    journal2 = TurnJournal("nala", jf)
    events = journal2.replay_events("conv-1", after_event_id="conv-1:1")
    ids = [e["event_id"] for e in events]
    assert ids == ["conv-1:2", "conv-1:3"]


# --------------------------------------------------------------------------- #
# malformed line tolerance
# --------------------------------------------------------------------------- #

def test_replay_ignores_malformed_lines(tmp_path):
    jf = tmp_path / "turn_events.jsonl"
    with jf.open("w", encoding="utf-8") as fh:
        rec = {
            "event_id": "conv-1:1",
            "turn_id": "turn-1",
            "conversation_id": "conv-1",
            "agent_id": "nala",
            "event_type": "turn.start",
            "timestamp": "2026-12-17T00:00:00Z",
            "seq": 1,
            "data": {},
        }
        fh.write(json.dumps(rec) + "\n")
        fh.write('{"event_id": "conv-1:2", "status": "started", "')  # truncated

    journal = TurnJournal("nala", jf)
    unfinished = journal.get_unfinished_turns()
    assert len(unfinished) == 1
    assert unfinished[0]["turn_id"] == "turn-1"


def test_corrupt_lines_are_counted_and_logged_once_without_contents(
    tmp_path, caplog
):
    jf = tmp_path / "turn_events.jsonl"
    rec = {
        "event_id": "conv-1:1",
        "turn_id": "turn-1",
        "conversation_id": "conv-1",
        "agent_id": "nala",
        "event_type": "turn.start",
        "timestamp": "2026-12-17T00:00:00Z",
        "seq": 1,
        "data": {},
    }
    with jf.open("wb") as fh:
        fh.write((json.dumps(rec) + "\n").encode("utf-8"))
        fh.write(b'{"event_id": "conv-1:2", "secret": "do-not-log"\n')
        fh.write(b"\xff\xfe not utf-8\n")
        fh.write(b'["not", "an", "object"]\n')
        fh.write((json.dumps({**rec, "event_id": "conv-1:3", "seq": 2,
                             "turn_id": "turn-2"}) + "\n").encode("utf-8"))

    journal = TurnJournal("nala", jf)
    with caplog.at_level("WARNING", logger="shared.turn_journal"):
        assert len(journal.get_unfinished_turns()) == 2
        assert len(journal.get_unfinished_turns()) == 2

    assert journal.corrupt_line_count == 3
    messages = "\n".join(record.getMessage() for record in caplog.records)
    assert "Skipped corrupt line in turn journal" in messages
    assert "do-not-log" not in messages


def test_append_starts_new_line_after_a_torn_trailing_record(
    tmp_path, caplog
):
    jf = tmp_path / "turn_events.jsonl"
    journal = TurnJournal("nala", jf)
    journal.begin_turn("conv-1", "turn-1")
    with jf.open("ab") as fh:
        fh.write(b'{"event_id": "conv-1:2", "truncated": "do-not-log')

    with caplog.at_level("WARNING", logger="shared.turn_journal"):
        # An incomplete trailing line is reported once, but left pending.
        assert [e["event_id"] for e in journal.replay_events("conv-1")] == [
            "conv-1:1"
        ]
        journal.replay_events("conv-1")
    incomplete = [
        r for r in caplog.records
        if "Incomplete trailing line" in r.getMessage()
    ]
    assert len(incomplete) == 1
    assert journal.corrupt_line_count == 0

    # The next append must not be concatenated onto the torn bytes.
    handle = journal.append_event(
        "turn-1", "turn.delta", {"text": "hello", "index": 1}
    )
    assert handle == "conv-1:2"
    events = journal.replay_events("conv-1")
    assert [e["event_type"] for e in events] == ["turn.start", "turn.delta"]
    assert journal.corrupt_line_count == 1

    # A fresh instance sees the same recovered stream.
    fresh = TurnJournal("nala", jf)
    assert [e["event_type"] for e in fresh.replay_events("conv-1")] == [
        "turn.start", "turn.delta"
    ]


# --------------------------------------------------------------------------- #
# session_info
# --------------------------------------------------------------------------- #

def test_session_info_event(tmp_path):
    jf = tmp_path / "turn_events.jsonl"
    journal = TurnJournal("nala", jf)

    event_id = journal.session_info("conv-1", "history_expired",
                                    "history no longer available")
    assert event_id == "conv-1:1"

    events = journal.replay_events("conv-1")
    assert len(events) == 1
    assert events[0]["event_type"] == "session.info"
    assert events[0]["data"]["status"] == "history_expired"
    assert events[0]["data"]["message"] == "history no longer available"


# --------------------------------------------------------------------------- #
# module-level contract
# --------------------------------------------------------------------------- #

def test_module_level_begin_turn(tmp_path):
    jf = tmp_path / "module.jsonl"
    journal = get_turn_journal("nala", jf)
    handle = journal.begin_turn("conv-mod", "turn-mod")
    assert handle == "conv-mod:1"
    state = journal.get_turn_state("turn-mod")
    assert state["status"] == "started"


# --------------------------------------------------------------------------- #
# persistence failure handling
# --------------------------------------------------------------------------- #

def test_persistence_failure_raises_turn_journal_persistence_error(tmp_path):
    from shared.turn_journal import _append_event_locked

    jf = tmp_path / "journal.jsonl"
    journal = TurnJournal("nala", jf)

    orig = _append_event_locked

    def _boom(fh, event):
        raise OSError("disk full")

    import shared.turn_journal as oj
    try:
        oj._append_event_locked = _boom
        with pytest.raises(TurnJournalPersistenceError):
            journal.begin_turn("conv-1", "turn-1")
    finally:
        oj._append_event_locked = orig


# --------------------------------------------------------------------------- #
# incremental cache across agent instances sharing one file
# --------------------------------------------------------------------------- #

def test_two_agent_journals_share_one_file_incrementally(tmp_path):
    jf = tmp_path / "shared.jsonl"
    parth = TurnJournal("PARTH", jf)
    nala = TurnJournal("NALA", jf)

    assert parth.begin_turn("conv-shared", "turn-p") == "conv-shared:1"
    # The second instance must pick up the first instance's append without a
    # stale sequence number and without deadlocking on the file lock.
    assert nala.begin_turn("conv-shared", "turn-n") == "conv-shared:2"
    assert parth.append_event("turn-p", "turn.delta", {"text": "hi", "index": 1}) == "conv-shared:3"
    assert nala.complete_turn("turn-n", {"reply": "done"}) == "conv-shared:4"

    events = parth.replay_events("conv-shared")
    assert [e["event_id"] for e in events] == [
        "conv-shared:1",
        "conv-shared:2",
        "conv-shared:3",
        "conv-shared:4",
    ]
    assert [e["agent_id"] for e in events] == ["PARTH", "NALA", "PARTH", "NALA"]
    assert parth.get_turn_state("turn-n")["status"] == "completed"
    assert nala.get_turn_state("turn-p")["status"] == "started"
    assert nala.get_unfinished_turns(agent_id="PARTH") == [
        {
            "turn_id": "turn-p",
            "conversation_id": "conv-shared",
            "agent_id": "PARTH",
            "status": "started",
            "last_event_id": "conv-shared:3",
            "last_event_type": "turn.delta",
            "started_at": events[0]["timestamp"],
            "finished_at": None,
        }
    ]


def test_cache_resets_when_journal_file_is_replaced_with_larger_file(tmp_path):
    import os

    jf = tmp_path / "turn_events.jsonl"
    journal = TurnJournal("nala", jf)
    journal.begin_turn("conv-old", "turn-old")
    old_size = jf.stat().st_size

    replacement = tmp_path / "replacement.jsonl"
    other = TurnJournal("nala", replacement)
    other.begin_turn("conv-new", "turn-new")
    other.append_event("turn-new", "turn.delta", {"text": "x", "index": 1})
    assert replacement.stat().st_size >= old_size

    os.replace(replacement, jf)

    assert journal.get_turn_state("turn-old") is None
    events = journal.replay_events("conv-new")
    assert [event["event_id"] for event in events] == ["conv-new:1", "conv-new:2"]
    assert journal.begin_turn("conv-new", "turn-next") == "conv-new:3"
