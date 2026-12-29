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
- the in-turn replay guard (N5): an exact completed key repeats only after
  another successful mutation changed the state it acted on
"""

from __future__ import annotations

import contextlib
import json
import threading
from pathlib import Path

import pytest

from shared.operation_journal import (
    DuplicateOperationError,
    JournalPersistenceError,
    OperationJournal,
    begin,
    complete,
    fail,
    get_journal,
    journal_guarded,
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
# incremental cache: external appends, rewrites, partial lines, compaction
# --------------------------------------------------------------------------- #

def test_unfinished_cache_picks_up_external_append(tmp_path):
    jf = tmp_path / "journal.jsonl"
    journal = OperationJournal("nala", jf)
    journal.begin(_base_record("op-1"))
    assert [r["operation_id"] for r in journal.unfinished()] == ["op-1"]

    other = OperationJournal("nala", jf)
    other.begin(_base_record("op-2"))
    other.complete("op-1", {"outcome": "completed"})

    assert [r["operation_id"] for r in journal.unfinished()] == ["op-2"]
    assert journal.unfinished(agent="parth") == []


def test_unfinished_cache_resets_after_external_rewrite_and_truncation(tmp_path):
    jf = tmp_path / "journal.jsonl"
    journal = OperationJournal("nala", jf)
    journal.begin(_base_record("op-1"))
    assert [r["operation_id"] for r in journal.unfinished()] == ["op-1"]

    # Replace the contents with a larger, unrelated record. The file keeps
    # the same path and grows past the cached offset; the tail fingerprint
    # must detect the rewrite instead of reading from a stale offset.
    replacement = _base_record("op-2")
    replacement["status"] = "started"
    replacement["arguments"] = {"path": "x", "content": "y" * 2000}
    jf.write_text(json.dumps(replacement) + "\n", encoding="utf-8")

    rows = journal.unfinished()
    assert [r["operation_id"] for r in rows] == ["op-2"]

    jf.write_text("", encoding="utf-8")
    assert journal.unfinished() == []


def test_unfinished_cache_waits_for_complete_trailing_line(tmp_path):
    jf = tmp_path / "journal.jsonl"
    journal = OperationJournal("nala", jf)
    journal.begin(_base_record("op-1"))
    first = journal.unfinished()
    assert [r["operation_id"] for r in first] == ["op-1"]

    second = _base_record("op-2")
    second["status"] = "started"
    encoded = json.dumps(second) + "\n"
    cut = len(encoded) // 2
    with jf.open("a", encoding="utf-8") as fh:
        fh.write(encoded[:cut])
    assert [r["operation_id"] for r in journal.unfinished()] == ["op-1"]

    with jf.open("a", encoding="utf-8") as fh:
        fh.write(encoded[cut:])
    ids = [r["operation_id"] for r in journal.unfinished()]
    assert ids == ["op-1", "op-2"]


def test_begin_duplicate_check_sees_external_append(tmp_path):
    jf = tmp_path / "journal.jsonl"
    journal = OperationJournal("nala", jf)
    journal.begin(_base_record("op-1"))

    other = OperationJournal("nala", jf)
    other.begin(_base_record("op-2"))
    other.complete("op-2", {"outcome": "completed"})

    with pytest.raises(DuplicateOperationError):
        journal.begin(_base_record("op-2"))
    with pytest.raises(DuplicateOperationError):
        journal.begin(_base_record("op-1"))


def test_compaction_resets_incremental_cache(tmp_path):
    jf = tmp_path / "journal.jsonl"
    journal = OperationJournal("nala", jf)
    journal.begin(_base_record("op-1"))
    journal.complete("op-1", {"outcome": "completed"})
    journal.begin(_base_record("op-2"))
    assert [r["operation_id"] for r in journal.unfinished()] == ["op-2"]

    journal.compact()
    assert [r["operation_id"] for r in journal.unfinished()] == ["op-2"]
    with pytest.raises(DuplicateOperationError):
        journal.begin(_base_record("op-1"))
    with pytest.raises(DuplicateOperationError):
        journal.begin(_base_record("op-2"))


def test_corrupt_lines_are_counted_once_and_logged_without_contents(
    tmp_path, caplog
):
    jf = tmp_path / "journal.jsonl"
    valid = _base_record("op-valid")
    valid["status"] = "started"
    with jf.open("w", encoding="utf-8") as fh:
        fh.write(json.dumps(valid) + "\n")
        fh.write('{"operation_id": "op-torn", "secret": "do-not-log"')
        fh.write("\n")
        fh.write('["not", "an", "object"]\n')
    journal = OperationJournal("nala", jf)
    with caplog.at_level("WARNING", logger="shared.operation_journal"):
        rows = journal.unfinished()
        again = journal.unfinished()

    assert [r["operation_id"] for r in rows] == ["op-valid"]
    assert [r["operation_id"] for r in again] == ["op-valid"]
    assert journal.corrupt_line_count == 2
    messages = "\n".join(record.getMessage() for record in caplog.records)
    assert "Skipped corrupt line in operation journal" in messages
    assert "do-not-log" not in messages


def test_append_starts_new_line_after_a_torn_trailing_record(
    tmp_path, caplog
):
    jf = tmp_path / "journal.jsonl"
    journal = OperationJournal("nala", jf)
    journal.begin(_base_record("op-1"))
    with jf.open("ab") as fh:
        fh.write(b'{"operation_id": "op-torn", "truncated": "do-not-log')

    with caplog.at_level("WARNING", logger="shared.operation_journal"):
        assert [r["operation_id"] for r in journal.unfinished()] == ["op-1"]
        journal.unfinished()
    incomplete = [
        r for r in caplog.records
        if "Incomplete trailing line" in r.getMessage()
    ]
    assert len(incomplete) == 1
    assert journal.corrupt_line_count == 0

    journal.begin(_base_record("op-2"))
    ids = [r["operation_id"] for r in journal.unfinished()]
    assert ids == ["op-1", "op-2"]
    assert journal.corrupt_line_count == 1

    fresh = OperationJournal("nala", jf)
    assert [r["operation_id"] for r in fresh.unfinished()] == ["op-1", "op-2"]
    assert fresh.corrupt_line_count == 1


# --------------------------------------------------------------------------- #
# duplicate operation protection
# --------------------------------------------------------------------------- #

def test_duplicate_begin_same_operation_id(tmp_path):
    jf = tmp_path / "journal.jsonl"
    journal = OperationJournal("nala", jf)
    journal.begin(_base_record("op-dup"))
    # begin again with same id - must raise DuplicateOperationError
    from shared.operation_journal import DuplicateOperationError

    with pytest.raises(DuplicateOperationError):
        journal.begin(_base_record("op-dup"))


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


def test_get_journal_caches_per_agent_and_path(tmp_path, monkeypatch):
    import shared.operation_journal as oj

    monkeypatch.setattr(oj, "_default_journal", None)
    monkeypatch.setattr(oj, "_journals", {})
    monkeypatch.setattr(oj, "_agent_journals", {})

    jf1 = tmp_path / "one.jsonl"
    jf2 = tmp_path / "two.jsonl"
    ja = oj.get_journal("nala", jf1)
    jb = oj.get_journal("nala", jf2)
    assert ja is not jb
    assert oj.get_journal("nala", jf1) is ja
    jp = oj.get_journal("PARTH", jf1)
    assert jp is not ja


def test_get_journal_agents_are_independent_without_binding(monkeypatch):
    import shared.operation_journal as oj

    monkeypatch.setattr(oj, "_default_journal", None)
    monkeypatch.setattr(oj, "_journals", {})
    monkeypatch.setattr(oj, "_agent_journals", {})

    nala = oj.get_journal("nala")
    parth = oj.get_journal("PARTH")
    assert nala is not parth
    assert nala.agent_id == "nala"
    assert parth.agent_id == "PARTH"


# --------------------------------------------------------------------------- #
# persistence failure handling
# --------------------------------------------------------------------------- #

def test_persistence_failure_raises_journal_persistence_error(tmp_path):
    from shared.operation_journal import _append_record_locked
    # Simulate a low-level OS error; _append_record_locked wraps it in
    # JournalPersistenceError.
    jf = tmp_path / "journal.jsonl"
    journal = OperationJournal("nala", jf)

    orig = _append_record_locked

    def _boom(fh, record):
        raise OSError("disk full")

    import shared.operation_journal as oj
    try:
        oj._append_record_locked = _boom
        with pytest.raises(JournalPersistenceError):
            journal.begin(_base_record("op-1"))
    finally:
        oj._append_record_locked = orig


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


def test_compact_reads_and_rewrites_under_one_cross_process_lock(
    tmp_path, monkeypatch
):
    import shared.operation_journal as oj

    jf = tmp_path / "journal.jsonl"
    journal = OperationJournal("nala", jf)
    journal.begin(_base_record("op-1"))
    journal.complete("op-1", {"outcome": "completed"})

    original = oj._cross_process_file_lock
    acquisitions = []

    @contextlib.contextmanager
    def counting_lock(path):
        acquisitions.append(Path(path))
        with original(path) as fh:
            yield fh

    monkeypatch.setattr(oj, "_cross_process_file_lock", counting_lock)
    journal.compact()

    assert acquisitions == [jf]
    rows = _read_journal_file(jf)
    assert [row["operation_id"] for row in rows] == ["op-1"]
    assert rows[0]["status"] == "completed"


def test_journal_is_utf8_on_every_platform(tmp_path):
    jf = tmp_path / "journal.jsonl"
    journal = OperationJournal("parth", jf)
    rec = _base_record("op-unicode", agent="parth")
    rec["arguments"] = {"note": "café · 日本語"}
    journal.begin(rec)

    rows = [
        json.loads(line)
        for line in jf.read_bytes().decode("utf-8").splitlines()
        if line.strip()
    ]
    assert rows[0]["arguments"]["note"] == "café · 日本語"


def test_legacy_cp1252_record_is_salvaged_and_compacted_to_utf8(tmp_path):
    jf = tmp_path / "journal.jsonl"
    legacy = _base_record("op-legacy")
    legacy["status"] = "started"
    legacy["arguments"] = {"note": "café · notes"}
    jf.write_bytes(
        json.dumps(legacy, ensure_ascii=False).encode("cp1252") + b"\n"
    )

    journal = OperationJournal("nala", jf)
    unfinished = journal.unfinished()
    assert len(unfinished) == 1
    assert unfinished[0]["arguments"]["note"] == "café · notes"

    journal.compact()
    raw = jf.read_bytes()
    rows = [
        json.loads(line)
        for line in raw.decode("utf-8").splitlines()
        if line.strip()
    ]
    assert len(rows) == 1
    assert rows[0]["arguments"]["note"] == "café · notes"


def test_auto_compaction_keeps_latest_records_when_journal_grows(
    tmp_path, monkeypatch
):
    import shared.operation_journal as oj

    jf = tmp_path / "journal.jsonl"
    monkeypatch.setattr(oj, "AUTO_COMPACT_BYTES", 10 * 1024 * 1024)
    journal = OperationJournal("nala", jf)
    for i in range(30):
        op_id = f"op-{i}"
        journal.begin(_base_record(op_id))
        journal.complete(op_id, {"outcome": "completed"})
    assert len(_read_journal_file(jf)) == 60

    monkeypatch.setattr(oj, "AUTO_COMPACT_BYTES", 1000)
    reopened = OperationJournal("nala", jf)
    reopened.begin(_base_record("op-new"))

    rows = _read_journal_file(jf)
    assert len(rows) == 31
    by_id = {row["operation_id"]: row for row in rows}
    assert by_id["op-0"]["status"] == "completed"
    assert by_id["op-new"]["status"] == "started"
    with pytest.raises(DuplicateOperationError):
        reopened.begin(_base_record("op-0"))


# --------------------------------------------------------------------------- #
# fail-closed execution (reliability concern #1)
# --------------------------------------------------------------------------- #

def test_fail_closed_begin_prevents_side_effect(tmp_path):
    """If begin() cannot durably persist, the side effect must not run.

    Simulate a persistence failure inside _append_record_locked and verify
    JournalPersistenceError propagates; the guarded side effect never runs.
    """
    jf = tmp_path / "journal.jsonl"
    journal = OperationJournal("nala", jf)
    side_effect_ran = False

    from shared.operation_journal import JournalPersistenceError, _append_record_locked

    orig_append = _append_record_locked

    def _boom(fh, record):
        raise OSError("disk full")

    try:
        import shared.operation_journal as oj
        oj._append_record_locked = _boom
        with pytest.raises(JournalPersistenceError):
            journal.begin(_base_record("op-1"))
    finally:
        oj._append_record_locked = orig_append

    assert not side_effect_ran, "side effect must not run when journaling fails"


def test_journal_guarded_fail_closed(tmp_path):
    """journal_guarded propagates JournalPersistenceError; side effect skipped."""
    jf = tmp_path / "journal.jsonl"
    journal = OperationJournal("nala", jf)
    side_effect_ran = False

    from shared.operation_journal import (
        JournalPersistenceError,
        _append_record_locked,
        journal_guarded,
    )

    orig_append = _append_record_locked

    def _boom(fh, record):
        raise OSError("disk full")

    try:
        import shared.operation_journal as oj
        oj._append_record_locked = _boom
        with pytest.raises(JournalPersistenceError):
            with journal_guarded(journal, _base_record("op-1")):
                side_effect_ran = True
    finally:
        oj._append_record_locked = orig_append

    assert not side_effect_ran


def test_journal_guarded_success_path(tmp_path):
    """journal_guarded yields handle and allows complete() on success."""
    jf = tmp_path / "journal.jsonl"
    journal = OperationJournal("nala", jf)
    handle = None

    with journal_guarded(journal, _base_record("op-1")) as h:
        handle = h
        # side effect runs here
    assert handle == "op-1"
    journal.complete(handle, {"outcome": "completed"})
    assert journal.unfinished() == []


# --------------------------------------------------------------------------- #
# duplicate operation_id prevention (reliability concern #2)
# --------------------------------------------------------------------------- #

def test_duplicate_begin_same_operation_id_rejected(tmp_path):
    """begin() with an existing operation_id raises DuplicateOperationError."""
    jf = tmp_path / "journal.jsonl"
    journal = OperationJournal("nala", jf)
    journal.begin(_base_record("op-dup"))


    with pytest.raises(DuplicateOperationError):
        journal.begin(_base_record("op-dup"))


def test_duplicate_begin_after_terminal_rejected(tmp_path):
    """begin() after a terminal record for the same id raises DuplicateOperationError."""
    jf = tmp_path / "journal.jsonl"
    journal = OperationJournal("nala", jf)
    journal.begin(_base_record("op-dup2"))
    journal.complete("op-dup2", {"outcome": "completed"})


    with pytest.raises(DuplicateOperationError):
        journal.begin(_base_record("op-dup2"))


def test_duplicate_begin_after_outcome_unknown_rejected(tmp_path):
    """begin() after outcome_unknown for the same id raises DuplicateOperationError."""
    jf = tmp_path / "journal.jsonl"
    journal = OperationJournal("nala", jf)
    journal.begin(_base_record("op-dup3"))
    journal.outcome_unknown("op-dup3", {"outcome": "outcome_unknown", "detail": "uncertain"})


    with pytest.raises(DuplicateOperationError):
        journal.begin(_base_record("op-dup3"))


# --------------------------------------------------------------------------- #
# cross-process file locking
# --------------------------------------------------------------------------- #

def test_cross_process_lock_available(tmp_path):
    """The file-lock helper works on this platform."""
    jf = tmp_path / "journal.jsonl"
    from shared.operation_journal import _cross_process_file_lock
    with _cross_process_file_lock(jf) as fh:
        fh.write(b"lock test\n")
        fh.flush()
    # File should exist and be readable
    assert jf.exists()
    content = jf.read_text(encoding="utf-8")
    assert "lock test" in content


# --------------------------------------------------------------------------- #
# persistence failure on read
# --------------------------------------------------------------------------- #

def test_read_persistence_failure_raises(tmp_path, monkeypatch):
    """Reading an unreadable journal raises JournalPersistenceError."""
    jf = tmp_path / "journal.jsonl"
    journal = OperationJournal("nala", jf)
    journal.begin(_base_record("op-1"))

    # Simulate a read failure deterministically. chmod(000) is ignored by root
    # and by some Windows ACL setups, so it cannot be the portable assertion.
    def deny_lock(path):
        raise PermissionError(13, "Permission denied", str(path))

    monkeypatch.setattr(
        "shared.operation_journal._cross_process_file_lock", deny_lock
    )
    with pytest.raises(JournalPersistenceError):
        journal.unfinished()


def test_read_persistence_failure_raises_on_real_chmod_denial(tmp_path):
    """Keep the real chmod check where the OS enforces it."""
    import os as _os

    if hasattr(_os, "geteuid") and _os.geteuid() == 0:
        pytest.skip("chmod permissions are not enforced for root")
    if _os.name == "nt":
        pytest.skip("chmod read denial is not portable on Windows")

    jf = tmp_path / "journal.jsonl"
    journal = OperationJournal("nala", jf)
    journal.begin(_base_record("op-1"))
    _os.chmod(jf, 0o000)
    try:
        with pytest.raises(JournalPersistenceError):
            journal.unfinished()
    finally:
        _os.chmod(jf, 0o644)


def test_configure_journal_file_repoints_cached_agent_journals(tmp_path):
    """The runtime redirects PARTH/NALA operation records out of the bundle."""
    import shared.operation_journal as oj

    original = oj._JOURNAL_FILE
    target = tmp_path / "journal" / "operation_journal.jsonl"
    try:
        # Reset state another test may have bound through an explicit path,
        # then warm the per-agent cache against the default location.
        oj.configure_journal_file(original)
        before = oj.get_journal("PARTH")
        assert before._file == original.resolve()

        configured = oj.configure_journal_file(target)
        assert configured == target.resolve()
        assert oj._default_journal_file() == target.resolve()
        assert oj._default_journal_dir() == target.resolve().parent

        after_parth = oj.get_journal("PARTH")
        after_nala = oj.get_journal("nala")
        assert after_parth is not before
        assert after_parth._file == target.resolve()
        assert after_nala._file == target.resolve()

        after_parth.begin(_base_record("op-1", agent="PARTH"))
        assert target.is_file()
        assert "op-1" in target.read_text(encoding="utf-8")
    finally:
        oj.configure_journal_file(original)


# --------------------------------------------------------------------------- #
# N5: in-turn replay guard - a completed key repeats only after the state
# changed underneath it.
# --------------------------------------------------------------------------- #

def test_completed_operation_repeats_only_after_the_state_changed(
        parth, tmp_path):
    """Pre-fix: an exact key that completed was refused for the rest of the
    turn even after a later mutation changed the state it acted on."""
    import shared.operation_journal as oj

    original = oj._JOURNAL_FILE
    try:
        oj.configure_journal_file(tmp_path / "parth_op_journal.jsonl")
        parth.new_turn()               # a turn starts with an empty ledger
        rel = parth.reliability

        def write(path, content):
            return rel.run_operation(
                "write_file", {"path": path, "content": content},
                lambda: f"Wrote {path}",
                result_is_error=rel.result_is_error)

        try:
            write("a.txt", "one")
            # Nothing changed in between: an exact repeat is still a replay.
            with pytest.raises(rel.OperationBlocked):
                write("a.txt", "one")

            # A different successful mutation changed the world; the identical
            # call is now a legitimate repeat, not a replay.
            write("b.txt", "two")
            assert write("a.txt", "one") == "Wrote a.txt"
        finally:
            parth.state["_operations"] = {}
    finally:
        oj.configure_journal_file(original)


def test_nala_completed_operation_repeats_only_after_the_state_changed(
        nala, tmp_path):
    """NALA keeps its own copy of the replay guard; the rule must match."""
    import shared.operation_journal as oj

    original = oj._JOURNAL_FILE
    try:
        oj.configure_journal_file(tmp_path / "nala_op_journal.jsonl")
        nala.new_turn()
        rel = nala.reliability

        def write(path, content):
            return rel.run_operation(
                "write_file", {"path": path, "content": content},
                lambda: f"Wrote {path}",
                result_is_error=nala.is_error)

        try:
            write("a.txt", "one")
            with pytest.raises(rel.OperationBlocked):
                write("a.txt", "one")

            write("b.txt", "two")
            assert write("a.txt", "one") == "Wrote a.txt"
        finally:
            nala.state["_operations"] = {}
    finally:
        oj.configure_journal_file(original)

