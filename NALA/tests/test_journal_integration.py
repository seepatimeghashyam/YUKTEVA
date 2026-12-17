"""Part A: NALA integration with the real shared operation journal.

These tests exercise ``shared.operation_journal.OperationJournal`` on disk in
``tmp_path``; they do not replace it with the fake journal fixture.
"""

import json
from types import SimpleNamespace

import pytest
import reliability


def _read_records(path):
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()]


@pytest.fixture
def real_journal(monkeypatch, tmp_path):
    from shared import operation_journal as oj

    journal_path = tmp_path / "operation_journal.jsonl"

    def use_journal(agent="nala"):
        journal = oj.OperationJournal(agent, journal_path)
        monkeypatch.setattr(oj, "_default_journal", journal)
        return journal

    journal = use_journal()
    return SimpleNamespace(
        module=oj,
        path=journal_path,
        journal=journal,
        restart=use_journal,
        records=lambda: _read_records(journal_path),
    )


def test_real_journal_records_started_and_completed_write(
        nala, real_journal, tmp_path):
    content = "B" * 500
    with reliability.turn_scope(conversation_id="conv-real") as ctx:
        out = nala.call_tool(
            "write_file", {"path": "real.txt", "content": content})

    assert out.startswith("OK"), out
    assert (tmp_path / "real.txt").read_text(encoding="utf-8") == content
    rows = real_journal.records()
    assert [row["status"] for row in rows] == ["started", "completed"]
    started, done = rows
    assert started["operation_id"] == done["operation_id"]
    assert started["agent"] == "nala"
    assert started["operation"] == "write_file"
    assert started["kind"] == "non_idempotent"
    assert started["conversation_id"] == "conv-real"
    assert started["turn_id"] == ctx.turn_id
    assert started["argument_ref"] == reliability.argument_digest(
        {"path": "real.txt", "content": content})
    # Large code blobs stay redacted in the durable record.
    assert started["arguments"]["content"]["redacted"] is True
    assert done["outcome"] == "completed"
    assert done["result"]["chars"] > 0
    assert reliability.recovery_info()["unfinished"] == []


def test_real_journal_records_failed_and_outcome_unknown_states(
        nala, real_journal, monkeypatch):
    monkeypatch.setitem(
        nala.DISPATCH, "write_file", lambda args: "ERROR: edit rejected")
    with reliability.turn_scope(conversation_id="conv-fail"):
        failed_out = nala.call_tool(
            "write_file", {"path": "failed.txt", "content": "x\n"})

    assert failed_out == "ERROR: edit rejected"
    failed_rows = real_journal.records()
    assert failed_rows[-1]["status"] == "failed"
    assert failed_rows[-1]["outcome"] == "failed"

    def exploding(args):
        raise ValueError("disk exploded")

    monkeypatch.setitem(nala.DISPATCH, "write_file", exploding)
    with reliability.turn_scope(conversation_id="conv-unknown"):
        unknown_out = nala.call_tool(
            "write_file", {"path": "unknown.txt", "content": "x\n"})

    assert unknown_out.startswith("ERROR: ValueError: disk exploded")
    rows = real_journal.records()
    assert len(rows) == 4
    # Second operation: started then outcome_unknown terminal record.
    assert rows[2]["operation_id"] == rows[3]["operation_id"]
    assert rows[3]["status"] == "outcome_unknown"
    assert rows[3]["outcome"] == "outcome_unknown"
    assert "ValueError" in rows[3]["detail"]


def test_journal_begin_failure_prevents_protected_side_effect(
        nala, real_journal, tmp_path, monkeypatch):
    journal = real_journal.journal
    original_begin = journal.begin

    def failing_begin(record):
        raise real_journal.module.JournalPersistenceError("disk full")

    monkeypatch.setattr(journal, "begin", failing_begin)
    args = {"path": "must_not_exist.txt", "content": "secret\n"}
    with reliability.turn_scope():
        out = nala.call_tool("write_file", args)

    assert out.startswith("ERROR:")
    assert "JournalPersistenceError" in out and "disk full" in out
    assert not (tmp_path / "must_not_exist.txt").exists()
    assert real_journal.records() == []

    # The in-flight duplicate guard is released after the failed begin, so a
    # later attempt once the journal works is not permanently wedged.
    monkeypatch.setattr(journal, "begin", original_begin)
    with reliability.turn_scope():
        retry = nala.call_tool("write_file", args)
    assert retry.startswith("OK"), retry
    assert (tmp_path / "must_not_exist.txt").exists()
    assert [row["status"] for row in real_journal.records()] == [
        "started", "completed"]


def test_missing_journal_refuses_protected_operation_but_not_read_only(
        nala, tmp_path, monkeypatch):
    import sys
    monkeypatch.setitem(sys.modules, "shared.operation_journal", None)

    assert reliability.journal_available() is False
    args = {"path": "no_journal.txt", "content": "x\n"}
    with reliability.turn_scope():
        out = nala.call_tool("write_file", args)
    assert out.startswith("ERROR:")
    assert "journal" in out.lower() and "unavailable" in out.lower()
    assert not (tmp_path / "no_journal.txt").exists()

    (tmp_path / "readable.txt").write_text("still readable\n", encoding="utf-8")
    with reliability.turn_scope():
        read_out = nala.call_tool("read_file", {"path": "readable.txt"})
    assert "still readable" in read_out


def test_duplicate_operation_error_is_explicit_and_blocks_side_effect(
        nala, real_journal, tmp_path, monkeypatch):
    duplicate_id = "nala-fixed-duplicate"
    real_journal.journal.begin({
        "operation_id": duplicate_id,
        "operation": "other_operation",
        "agent": "nala",
        "kind": "non_idempotent",
        "argument_ref": "sha256:other",
    })
    real_journal.journal.complete(duplicate_id, {"outcome": "completed"})
    before = len(real_journal.records())

    monkeypatch.setattr(reliability, "_new_operation_id", lambda: duplicate_id)
    args = {"path": "duplicate.txt", "content": "no\n"}
    with reliability.turn_scope():
        out = nala.call_tool("write_file", args)

    assert out.startswith("ERROR:")
    assert "duplicate" in out.lower() and "operation_id" in out
    assert not (tmp_path / "duplicate.txt").exists()
    # Failed begin added no terminal record for the refused operation.
    assert len(real_journal.records()) == before

    # A later operation with a fresh id succeeds.
    monkeypatch.setattr(reliability, "_new_operation_id",
                        lambda: "nala-fresh-after-duplicate")
    with reliability.turn_scope():
        retry = nala.call_tool("write_file", args)
    assert retry.startswith("OK"), retry
    assert (tmp_path / "duplicate.txt").exists()


def test_recovery_after_journal_restart_reports_and_blocks_unfinished(
        nala, real_journal, tmp_path, monkeypatch):
    args = {"path": "crashed.txt", "content": "do not replay\n"}
    crashed = {
        "operation": "write_file",
        "operation_id": "nala-crashed-before-terminal",
        "conversation_id": "conv-crashed",
        "turn_id": "turn-crashed",
        "agent": "nala",
        "kind": "non_idempotent",
        "arguments": reliability.safe_arguments(args),
        "argument_ref": reliability.argument_digest(args),
    }
    real_journal.journal.begin(crashed)

    # Simulate a restart: a fresh OperationJournal over the same durable file.
    restarted = real_journal.restart()
    assert restarted is not real_journal.journal
    info = reliability.recovery_info()
    assert info["journal_available"] is True
    assert len(info["unfinished"]) == 1
    assert info["unfinished"][0]["operation_id"] == (
        "nala-crashed-before-terminal")
    assert "unfinished" in info["message"].lower()

    with reliability.turn_scope(conversation_id="conv-after-restart"):
        blocked = nala.call_tool("write_file", args)
    assert blocked.startswith("ERROR:")
    assert "outcome_unknown" in blocked
    assert not (tmp_path / "crashed.txt").exists()
    assert len(real_journal.records()) == 1  # only the original started row

    # A different operation after the restart gets a fresh unique id and works.
    with reliability.turn_scope(conversation_id="conv-after-restart"):
        ok = nala.call_tool(
            "write_file", {"path": "fresh.txt", "content": "fresh\n"})
    assert ok.startswith("OK"), ok
    assert (tmp_path / "fresh.txt").exists()
    rows = real_journal.records()
    assert len(rows) == 3
    assert rows[1]["operation_id"] == rows[2]["operation_id"]
    assert rows[1]["operation_id"] != "nala-crashed-before-terminal"
    assert rows[1]["status"] == "started"
    assert rows[2]["status"] == "completed"
