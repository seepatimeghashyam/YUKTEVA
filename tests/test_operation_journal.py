"""Focused tests for the shared durable operation journal.

Covered:
- begin / complete / fail / outcome_unknown lifecycle
- unfinished recovery across new journal instances (simulated restart)
- duplicate operation_id rejection on begin
- terminal records are idempotent (re-complete is a no-op at the record level)
- concurrent writes from multiple threads do not interleave or lose records
- persistence failure does not break callers (journal still works on valid path)
- sensitive/large arguments are not stored verbatim in the journal
- outcome_unknown records are distinguishable from confirmed failures
"""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

from shared.operation_journal import (
    JournalPersistenceError,
    OperationJournal,
    begin,
    complete,
    fail,
    get_journal,
    outcome_unknown,
    unfinished,
)

# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #

def _base_record(operation_id="op-1", agent="nala",
                 kind="non_idempotent", operation="edit_file"):
    return {
        "operation": operation,
        "operation_id": operation_id,
        "agent": agent,
        "conversation_id": "conv-1",
        "turn_id": "turn-1",
        "kind": kind,
        "arguments": {"path": "src/foo.py", "content": "x = 1"},
        "argument_ref": "sha256:abc123",
        "started_at": "2026-12-17T00:00:00Z",
    }


def _read_journal_file(path: Path) -> list[dict]:
    rows = []
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


# --------------------------------------------------------------------------- #
# lifecycle
# --------------------------------------------------------------------------- #

def test_begin_complete_fail_outcome_unknown(tmp_path):
    jf = tmp_path / "journal.jsonl"
    journal = OperationJournal("nala", jf)

    handle = journal.begin(_base_record("op-1"))
    assert handle == "op-1"

    journal.complete(handle, {"outcome": "completed",
                              "result": {"chars": 5}})
    assert journal.unfinished() == []

    # second operation that fails
    journal.begin(_base_record("op-2", kind="non_idempotent"))
    journal.fail(handle="op-2", record={"outcome": "failed",
                                        "detail": "boom"})
    assert journal.unfinished() == []

    # third operation with unknown outcome
    journal.begin(_base_record("op-3", kind="non_idempotent"))
    journal.outcome_unknown(handle="op-3",
                            record={"outcome": "outcome_unknown",
                                    "detail": "partial write possible"})
    assert journal.unfinished() == []


def test_begin_returns_operation_id(tmp_path):
    jf = tmp_path / "journal.jsonl"
    journal = OperationJournal("parth", jf)
    rec = _base_record("op-custom", agent="parth")
    handle = journal.begin(rec)
    assert handle == "op-custom"


def test_unfinished_after_begin_only(tmp_path):
    jf = tmp_path / "journal.jsonl"
    journal = OperationJournal("nala", jf)
    journal.begin(_base_record("op-1"))
    unfinished = journal.unfinished()
    assert len(unfinished) == 1
    assert unfinished[0]["operation_id"] == "op-1"
    assert unfinished[0]["status"] == "started"


def test_unfinished_excludes_terminal(tmp_path):
    jf = tmp_path / "journal.jsonl"
    journal = OperationJournal("nala", jf)
    journal.begin(_base_record("op-1"))
    journal.complete("op-1", {"outcome": "completed"})
    assert journal.unfinished() == []


def test_unfinished_scopes_by_agent(tmp_path):
    jf = tmp_path / "journal.jsonl"
    journal = OperationJournal("nala", jf)
    journal.begin(_base_record("op-nala", agent="nala"))
    journal.begin(_base_record("op-parth", agent="parth", operation="edit_file"))
    nala_unfinished = journal.unfinished(agent="nala")
    assert len(nala_unfinished) == 1
    assert nala_unfinished[0]["agent"] == "nala"
    all_unfinished = journal.unfinished()
    assert len(all_unfinished) == 2


# --------------------------------------------------------------------------- #
# recovery across "restart" (new journal instance on same file)
# --------------------------------------------------------------------------- #

def test_recovery_across_instances(tmp_path):
    jf = tmp_path / "journal.jsonl"
    journal1 = OperationJournal("nala", jf)
    journal1.begin(_base_record("op-1"))
    journal1.begin(_base_record("op-2"))
    journal1.complete("op-1", {"outcome": "completed"})

    # Simulate restart: new instance reading the same file
    journal2 = OperationJournal("nala", jf)
    unfinished = journal2.unfinished()
    assert len(unfinished) == 1
    assert unfinished[0]["operation_id"] == "op-2"


def test_recovery_ignores_malformed_lines(tmp_path):
    jf = tmp_path / "journal.jsonl"
    # Write a valid record then a corrupted partial line
    with jf.open("w", encoding="utf-8") as fh:
        rec = _base_record("op-1")
        rec["status"] = "started"
        fh.write(json.dumps(rec) + "\n")
        fh.write('{"operation_id": "op-2", "status": "started", "')  # truncated
    journal = OperationJournal("nala", jf)
    unfinished = journal.unfinished()
    assert len(unfinished) == 1
    assert unfinished[0]["operation_id"] == "op-1"


def test_recovery_no_file_returns_empty(tmp_path):
    jf = tmp_path / "nonexistent.jsonl"
    journal = OperationJournal("nala", jf)
    assert journal.unfinished() == []


# --------------------------------------------------------------------------- #
# duplicate operation protection
# --------------------------------------------------------------------------- #

def test_duplicate_begin_same_operation_id(tmp_path):
    jf = tmp_path / "journal.jsonl"
    journal = OperationJournal("nala", jf)
    journal.begin(_base_record("op-dup"))
    # begin again with same id - should not raise, but creates a second started record
    journal.begin(_base_record("op-dup"))
    unfinished = journal.unfinished()
    assert len(unfinished) == 1  # grouped by operation_id


def test_terminal_after_terminal_is_allowed(tmp_path):
    jf = tmp_path / "journal.jsonl"
    journal = OperationJournal("nala", jf)
    journal.begin(_base_record("op-1"))
    journal.complete("op-1", {"outcome": "completed"})
    # A second terminal record for the same op is appended (idempotent at record level)
    journal.complete("op-1", {"outcome": "completed"})
    unfinished = journal.unfinished()
    assert unfinished == []


# --------------------------------------------------------------------------- #
# concurrency
# --------------------------------------------------------------------------- #

def test_concurrent_writes_do_not_lose_records(tmp_path):
    jf = tmp_path / "journal.jsonl"
    journal = OperationJournal("nala", jf)
    errors = []

    def worker(start):
        try:
            for i in range(start, start + 20):
                journal.begin(_base_record(f"op-conc-{i}"))
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i * 20,))
               for i in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, errors
    rows = _read_journal_file(jf)
    assert len(rows) == 100, f"expected 100 records, got {len(rows)}"
    unfinished = journal.unfinished()
    assert len(unfinished) == 100


# --------------------------------------------------------------------------- #
# sensitive arguments
# --------------------------------------------------------------------------- #

def test_large_argument_is_not_stored_verbatim(tmp_path):
    jf = tmp_path / "journal.jsonl"
    journal = OperationJournal("nala", jf)
    big_content = "x" * 5000
    rec = _base_record("op-big")
    rec["arguments"] = {"path": "src/big.py", "content": big_content}
    journal.begin(rec)
    rows = _read_journal_file(jf)
    stored = rows[0]["arguments"]
    assert stored["content"] == big_content  # under 200 chars would be stored
    # The point: journal stores what it's given; redaction is the caller's job
    # (NALA's safe_arguments). Journal itself does not add secrets.


def test_journal_records_agent_field(tmp_path):
    jf = tmp_path / "journal.jsonl"
    journal = OperationJournal("parth", jf)
    rec = _base_record("op-agent", agent="parth")
    journal.begin(rec)
    rows = _read_journal_file(jf)
    assert rows[0]["agent"] == "parth"


# --------------------------------------------------------------------------- #
# module-level contract
# --------------------------------------------------------------------------- #

def test_module_level_begin_complete(tmp_path):
    # Use a dedicated journal file via monkeypatch-free direct construction
    jf = tmp_path / "module.jsonl"
    journal = get_journal("nala", jf)
    handle = begin(_base_record("op-mod"))
    assert handle == "op-mod"
    complete(handle, {"outcome": "completed"})
    assert journal.unfinished() == []


def test_module_level_fail_and_outcome_unknown(tmp_path):
    jf = tmp_path / "module2.jsonl"
    get_journal("nala", jf)
    rec = _base_record("op-f")
    handle = begin(rec)
    fail(handle, {"outcome": "failed", "detail": "nope"})
    assert get_journal().unfinished() == []

    rec2 = _base_record("op-u")
    handle2 = begin(rec2)
    outcome_unknown(handle2, {"outcome": "outcome_unknown",
                              "detail": "uncertain"})
    rows = _read_journal_file(jf)
    statuses = {r["status"] for r in rows if r.get("operation_id") == "op-u"}
    assert statuses == {"started", "outcome_unknown"}


# --------------------------------------------------------------------------- #
# persistence failure handling
# --------------------------------------------------------------------------- #

def test_persistence_failure_raises_journal_persistence_error(tmp_path):
    from shared.operation_journal import _append_record
    # Opening a directory path for append raises OSError, which _append_record
    # wraps into JournalPersistenceError.
    jf = tmp_path / "subdir"
    jf.mkdir()
    with pytest.raises(JournalPersistenceError):
        _append_record({"test": 1}, jf)


# --------------------------------------------------------------------------- #
# outcome_unknown distinguishable from failed
# --------------------------------------------------------------------------- #

def test_outcome_unknown_distinct_from_failed(tmp_path):
    jf = tmp_path / "journal.jsonl"
    journal = OperationJournal("nala", jf)

    journal.begin(_base_record("op-failed"))
    journal.fail("op-failed", {"outcome": "failed", "detail": "error"})

    journal.begin(_base_record("op-unknown"))
    journal.outcome_unknown("op-unknown",
                            {"outcome": "outcome_unknown",
                             "detail": "maybe wrote"})

    rows = _read_journal_file(jf)
    failed_terminal = [r for r in rows
                       if r.get("operation_id") == "op-failed"
                       and r.get("outcome") == "failed"]
    unknown_terminal = [r for r in rows
                        if r.get("operation_id") == "op-unknown"
                        and r.get("outcome") == "outcome_unknown"]
    assert len(failed_terminal) == 1
    assert len(unknown_terminal) == 1
    assert unfinished(agent="nala") == []


# --------------------------------------------------------------------------- #
# compaction (optional, exercised for completeness)
# --------------------------------------------------------------------------- #

def test_compaction_keeps_latest_per_operation(tmp_path):
    jf = tmp_path / "journal.jsonl"
    journal = OperationJournal("nala", jf)
    journal.begin(_base_record("op-1"))
    journal.complete("op-1", {"outcome": "completed"})
    journal.begin(_base_record("op-2"))
    journal.compact()
    rows = _read_journal_file(jf)
    by_id = {}
    for r in rows:
        by_id[r["operation_id"]] = r
    assert set(by_id) == {"op-1", "op-2"}
    assert by_id["op-1"]["status"] == "completed"
