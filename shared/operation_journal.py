"""Shared durable operation journal for PARTH and NALA.

One journal file (JSONL) lives outside both agent directories, at the repo
root under ``.jarvis/operation_journal.jsonl``. Both agents append lifecycle
records to the same file; each record is tagged with its agent so recovery
can scope by agent.

The journal is append-only. ``begin`` writes a started record; ``complete``,
``fail`` and ``outcome_unknown`` append a terminal record carrying the same
``operation_id``. Recovery scans the file and groups records by
``operation_id`` to find operations that started but never terminated.

All writes are guarded by a threading lock and flushed to disk before
returning. Persistence failures are caught and reported; they never break a
tool call.

Public contract (consumed by both agents)::

    from shared.operation_journal import (
        get_journal,
        begin, complete, fail, outcome_unknown, unfinished,
    )

    journal = get_journal("PARTH")
    handle = journal.begin(record)
    try:
        result = do_the_thing()
        journal.complete(handle, {"outcome": "completed", "result": summary})
    except Exception as exc:
        journal.outcome_unknown(handle, {"outcome": "outcome_unknown",
                                         "detail": str(exc)})
        raise

Module-level helpers mirror the method contract for callers that prefer
functions::

    handle = begin(record)
    complete(handle, record)
    ...

Records written before execution carry: ``operation``, ``operation_id``,
``conversation_id``, ``turn_id``, ``agent``, ``kind`` (read_only /
idempotent / non_idempotent), canonical ``arguments`` (large blobs redacted
to a digest), ``argument_ref`` (sha256 of the full canonical arguments),
``approval`` (required/state/identity where applicable) and ``started_at``.
Terminal records add ``outcome`` (completed / failed / outcome_unknown /
denied / cancelled), ``result`` summary or ``detail`` and ``finished_at``.
"""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Optional

# --------------------------------------------------------------------------- #
# Location
# --------------------------------------------------------------------------- #

_REPO_ROOT = Path(__file__).resolve().parents[1]
_JOURNAL_DIR = _REPO_ROOT / ".jarvis"
_JOURNAL_FILE = _JOURNAL_DIR / "operation_journal.jsonl"

# Terminal outcome markers.
_TERMINAL = {"completed", "failed", "outcome_unknown", "denied", "cancelled"}


def _default_journal_dir() -> Path:
    return _JOURNAL_DIR


def _default_journal_file() -> Path:
    return _JOURNAL_FILE


# --------------------------------------------------------------------------- #
# Atomic append helpers
# --------------------------------------------------------------------------- #

def _ensure_dir(path: Path) -> None:
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass


def _append_record(record: dict[str, Any], journal_file: Path) -> None:
    """Append one JSON line to the journal, crash-safe.

    The line is built fully in memory, then written in a single ``write``
    call followed by ``flush`` + ``os.fsync``. A crash mid-write can leave a
    partial last line; recovery tolerates malformed lines.
    """
    _ensure_dir(journal_file.parent)
    line = json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n"
    data = line.encode("utf-8")
    try:
        with journal_file.open("ab") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
    except OSError as exc:
        # Persistence failure is reported but never breaks a tool call.
        raise JournalPersistenceError(
            f"could not append to journal {journal_file}: {exc}") from exc


class JournalPersistenceError(OSError):
    """Raised when the journal cannot be read or written."""


# --------------------------------------------------------------------------- #
# Journal
# --------------------------------------------------------------------------- #

class OperationJournal:
    """Durable append-only operation journal for one agent.

    Parameters
    ----------
    agent_id : str
        Explicit agent identity (e.g. ``"PARTH"`` or ``"NALA"``).
    journal_file : pathlib.Path, optional
        Override the default journal file path (mainly for tests).
    """

    def __init__(self, agent_id: str,
                 journal_file: Optional[Path] = None) -> None:
        if not agent_id or not isinstance(agent_id, str):
            raise ValueError("agent_id must be a non-empty string")
        self.agent_id = agent_id
        self._file = journal_file or _default_journal_file()
        self._lock = threading.Lock()

    # -- lifecycle -------------------------------------------------------- #

    def begin(self, record: dict[str, Any]) -> str:
        """Persist a started operation record and return its handle.

        The handle is the record's ``operation_id``; later terminal calls
        use it to match the started record. The record must carry
        ``operation_id``. A ``started_at`` stamp is added if absent.
        """
        record = dict(record)
        record.setdefault("agent", self.agent_id)
        record.setdefault("started_at", _iso_now())
        record["status"] = "started"
        operation_id = record.get("operation_id")
        if not operation_id:
            operation_id = f"{self.agent_id}-{uuid.uuid4().hex[:12]}"
            record["operation_id"] = operation_id
        with self._lock:
            _append_record(record, self._file)
        return operation_id

    def complete(self, handle: str,
                 record: dict[str, Any]) -> None:
        """Mark an operation as completed (terminal)."""
        self._terminal(handle, record, "completed")

    def fail(self, handle: str,
             record: dict[str, Any]) -> None:
        """Mark an operation as failed (terminal)."""
        self._terminal(handle, record, "failed")

    def outcome_unknown(self, handle: str,
                        record: dict[str, Any]) -> None:
        """Mark an operation with an uncertain outcome (terminal).

        Used when an exception or cancellation may have happened after a
        partial side effect. The operation is never automatically replayed.
        """
        self._terminal(handle, record, "outcome_unknown")

    def _terminal(self, handle: str,
                  record: dict[str, Any], outcome: str) -> None:
        record = dict(record)
        record.setdefault("agent", self.agent_id)
        record["operation_id"] = handle
        record["status"] = outcome
        record["outcome"] = outcome
        record["finished_at"] = _iso_now()
        with self._lock:
            _append_record(record, self._file)

    # -- query ----------------------------------------------------------- #

    def unfinished(self, agent: Optional[str] = None) -> list[dict[str, Any]]:
        """Return records for operations that started but never terminated.

        Records are grouped by ``operation_id``; any operation with a started
        record and no terminal record is returned (its latest started record).
        If ``agent`` is given, only that agent's operations are included.
        """
        rows = self._read_all()
        if agent is not None:
            rows = [r for r in rows if r.get("agent") == agent]
        started: dict[str, dict] = {}
        terminated: set[str] = set()
        for row in rows:
            op_id = row.get("operation_id")
            if not op_id:
                continue
            status = str(row.get("status") or "").lower()
            if status in _TERMINAL:
                terminated.add(op_id)
            elif status == "started":
                started[op_id] = row
        return [started[op_id] for op_id in started
                if op_id not in terminated]

    # -- persistence ---------------------------------------------------- #

    def _read_all(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        try:
            with self._file.open("r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rows.append(json.loads(line))
                    except (json.JSONDecodeError, ValueError):
                        # Partial line from a crash; skip and continue.
                        continue
        except FileNotFoundError:
            return []
        except OSError as exc:
            raise JournalPersistenceError(
                f"could not read journal {self._file}: {exc}") from exc
        return rows

    def compact(self) -> None:
        """Rewrite the journal keeping only the latest record per operation.

        Removes superseded started/terminal pairs so the file stays small.
        Safe to call while other threads hold ``self._lock``; it acquires the
        lock itself.
        """
        rows = self._read_all()
        latest: dict[str, dict] = {}
        order: list[str] = []
        for row in rows:
            op_id = row.get("operation_id")
            if not op_id:
                continue
            if op_id not in latest:
                order.append(op_id)
            latest[op_id] = row
        with self._lock:
            _ensure_dir(self._file.parent)
            tmp = self._file.with_name(self._file.name + ".tmp")
            try:
                with tmp.open("w", encoding="utf-8") as fh:
                    for op_id in order:
                        fh.write(json.dumps(latest[op_id],
                                            ensure_ascii=False,
                                            sort_keys=True) + "\n")
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp, self._file)
            except OSError as exc:
                raise JournalPersistenceError(
                    f"could not compact journal {self._file}: {exc}") from exc
            finally:
                try:
                    if tmp.exists():
                        tmp.unlink()
                except OSError:
                    pass


# --------------------------------------------------------------------------- #
# Module-level contract (matches NALA's reliability.py expectations)
# --------------------------------------------------------------------------- #

_default_journal: Optional[OperationJournal] = None
_default_lock = threading.Lock()


def get_journal(agent_id: str = "nala",
                journal_file: Optional[Path] = None) -> OperationJournal:
    """Return the shared journal for ``agent_id`` (default ``"nala"``).

    A single default instance is cached per process. Tests can pass
    ``journal_file`` to use a throwaway path.
    """
    global _default_journal
    with _default_lock:
        if _default_journal is None or journal_file is not None:
            _default_journal = OperationJournal(agent_id, journal_file)
        return _default_journal


def begin(record: dict[str, Any]) -> str:
    return get_journal().begin(record)


def complete(handle: str, record: dict[str, Any]) -> None:
    get_journal().complete(handle, record)


def fail(handle: str, record: dict[str, Any]) -> None:
    get_journal().fail(handle, record)


def outcome_unknown(handle: str, record: dict[str, Any]) -> None:
    get_journal().outcome_unknown(handle, record)


def unfinished(agent: Optional[str] = None) -> list[dict[str, Any]]:
    return get_journal().unfinished(agent)


def _iso_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


__all__ = [
    "OperationJournal",
    "get_journal",
    "begin",
    "complete",
    "fail",
    "outcome_unknown",
    "unfinished",
    "JournalPersistenceError",
]
