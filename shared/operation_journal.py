"""Shared durable operation journal for PARTH and NALA.

One journal file (JSONL) lives outside both agent directories, at the repo
root under ``.jarvis/operation_journal.jsonl``. Both agents append lifecycle
records to the same file; each record is tagged with its agent so recovery
can scope by agent.

The journal is append-only. ``begin`` writes a started record; ``complete``,
``fail`` and ``outcome_unknown`` append a terminal record carrying the same
``operation_id``. Recovery scans the file and groups records by
``operation_id`` to find operations that started but never terminated.

All writes are guarded by an in-process threading lock *and* a cross-process
file lock (``fcntl`` on POSIX, ``msvcrt`` on Windows). Writes are flushed
to disk with ``os.fsync`` before returning. Persistence failures raise
:class:`JournalPersistenceError` and are never silently swallowed.

Execution policy (fail-closed):

* Protected (non read-only) side effects: if ``begin`` cannot durably
  persist (raises :class:`JournalPersistenceError`), the side effect MUST
  not execute. Callers catch ``JournalPersistenceError`` and refuse the
  operation. Read-only operations may proceed without a journal record;
  they are side-effect free and idempotent by definition.

Public contract (consumed by both agents)::

    from shared.operation_journal import (
        get_journal,
        begin, complete, fail, outcome_unknown, unfinished,
        journal_guarded,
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

Module-level helpers mirror the method contract::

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

import contextlib
import json
import os
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Optional

# --------------------------------------------------------------------------- #
# Cross-process file locking
# --------------------------------------------------------------------------- #

try:
    import fcntl  # POSIX

    _HAS_FCNTL = True
except ImportError:  # pragma: no cover - Windows
    _HAS_FCNTL = False

try:
    import msvcrt  # Windows

    _HAS_MSVCRT = True
except ImportError:  # pragma: no cover - POSIX
    _HAS_MSVCRT = False


@contextlib.contextmanager
def _cross_process_file_lock(path: Path):
    """Acquire an exclusive cross-process lock on ``path``.

    The file is created if missing. The lock is held for the duration of
    the context and released on exit. On platforms without ``fcntl`` or
    ``msvcrt`` the lock degrades to a no-op (single-process only).
    """
    _ensure_dir(path.parent)
    # Binary mode keeps UTF-8 encoding independent of the Windows locale (the
    # default text codec is cp1252 on many machines) and matches the turn
    # journal's portable on-disk format.
    fh = path.open("a+b")
    try:
        fh.seek(0)
        if _HAS_FCNTL:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        elif _HAS_MSVCRT:
            # Lock the first byte; sufficient for mutual exclusion between
            # processes on the same machine.
            msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
        yield fh
    finally:
        try:
            fh.seek(0)
            if _HAS_FCNTL:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            elif _HAS_MSVCRT:
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        finally:
            fh.close()


# --------------------------------------------------------------------------- #
# Location
# --------------------------------------------------------------------------- #

_REPO_ROOT = Path(__file__).resolve().parents[1]
if getattr(sys, "frozen", False):
    # A packaged runtime must never write inside its read-only/install
    # directory; mirror the turn journal's frozen fallback.
    _FROZEN_BASE = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_DATA_HOME")
    if _FROZEN_BASE:
        _JOURNAL_DIR = Path(_FROZEN_BASE) / "YUKTEVA" / ".jarvis"
    else:
        _JOURNAL_DIR = Path.home() / ".yukteva" / ".jarvis"
else:
    _JOURNAL_DIR = _REPO_ROOT / ".jarvis"
_JOURNAL_FILE = _JOURNAL_DIR / "operation_journal.jsonl"

# Terminal outcome markers.
_TERMINAL = {"completed", "failed", "outcome_unknown", "denied", "cancelled"}

# Automatic compaction threshold. ``begin`` scans the whole journal to reject
# duplicate operation ids, so keeping the file bounded avoids unbounded read
# cost while preserving the latest record for every operation.
AUTO_COMPACT_BYTES = 16 * 1024 * 1024


def _default_journal_dir() -> Path:
    return _JOURNAL_DIR


def _default_journal_file() -> Path:
    return _JOURNAL_FILE


def configure_journal_file(journal_file: "str | os.PathLike[str]") -> Path:
    """Point the process-wide default operation journal at ``journal_file``.

    The bundled runtime calls this so PARTH and NALA operation records live
    beside the turn journal in the app-data directory instead of inside the
    install directory. Cached per-agent journals and the module-level default
    are reset so subsequent ``get_journal()`` calls pick up the new path.
    """
    global _JOURNAL_DIR, _JOURNAL_FILE, _default_journal
    resolved = Path(journal_file).expanduser().resolve()
    with _default_lock:
        _JOURNAL_DIR = resolved.parent
        _JOURNAL_FILE = resolved
        _journals.clear()
        _agent_journals.clear()
        _default_journal = None
    return resolved


# --------------------------------------------------------------------------- #
# Atomic append helpers
# --------------------------------------------------------------------------- #

def _ensure_dir(path: Path) -> None:
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass


def _encode_record(record: dict[str, Any]) -> bytes:
    line = json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n"
    return line.encode("utf-8")


def _append_record_locked(fh, record: dict[str, Any]) -> None:
    """Write one JSON line to an already-locked file handle, crash-safe."""
    encoded = _encode_record(record)
    payload: Any = encoded if "b" in getattr(fh, "mode", "b") else encoded.decode("utf-8")
    try:
        fh.write(payload)
        fh.flush()
        os.fsync(fh.fileno())
    except (OSError, UnicodeError) as exc:
        raise JournalPersistenceError(
            f"could not append to journal: {exc}") from exc


def _write_records_locked(fh, rows: list[dict[str, Any]]) -> None:
    """Rewrite already-locked journal contents in one durable write."""
    encoded = b"".join(_encode_record(row) for row in rows)
    payload: Any = encoded if "b" in getattr(fh, "mode", "b") else encoded.decode("utf-8")
    try:
        fh.write(payload)
        fh.flush()
        os.fsync(fh.fileno())
    except (OSError, UnicodeError) as exc:
        raise JournalPersistenceError(
            f"could not rewrite journal: {exc}") from exc


class JournalPersistenceError(OSError):
    """Raised when the journal cannot be read or written."""

    pass


class DuplicateOperationError(JournalPersistenceError):
    """Raised when ``begin`` is called with an ``operation_id`` that already
    exists in the journal (started or terminal)."""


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
        self._last_compact_size: Optional[int] = None

    # -- lifecycle -------------------------------------------------------- #

    def begin(self, record: dict[str, Any]) -> str:
        """Persist a started operation record and return its handle.

        Fail-closed: if the record cannot be durably persisted,
        :class:`JournalPersistenceError` is raised and the caller must not
        execute the side effect.

        The handle is the record's ``operation_id``; later terminal calls
        use it to match the started record. The record must carry
        ``operation_id``. A ``started_at`` stamp is added if absent.

        Raises
        ------
        DuplicateOperationError
            If ``operation_id`` already exists in the journal (started or
            terminal). Prevents ambiguous operation histories across
            processes.
        JournalPersistenceError
            If the record cannot be durably persisted.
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
            try:
                with _cross_process_file_lock(self._file) as fh:
                    self._maybe_auto_compact_locked(fh)
                    # Duplicate check under the same lock that guards writes.
                    for existing in _read_locked(fh):
                        if existing.get("operation_id") == operation_id:
                            raise DuplicateOperationError(
                                f"operation_id {operation_id!r} already exists "
                                f"in the journal; refusing duplicate begin.")
                    _append_record_locked(fh, record)
            except JournalPersistenceError:
                raise  # DuplicateOperationError / JournalPersistenceError pass through
            except OSError as exc:
                raise JournalPersistenceError(
                    f"could not write to journal {self._file}: {exc}") from exc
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
            try:
                with _cross_process_file_lock(self._file) as fh:
                    self._maybe_auto_compact_locked(fh)
                    _append_record_locked(fh, record)
            except JournalPersistenceError:
                raise
            except OSError as exc:
                raise JournalPersistenceError(
                    f"could not write to journal {self._file}: {exc}") from exc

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
        with self._lock:
            try:
                with _cross_process_file_lock(self._file) as fh:
                    return _read_locked(fh)
            except JournalPersistenceError:
                raise
            except OSError as exc:
                raise JournalPersistenceError(
                    f"could not read journal {self._file}: {exc}") from exc

    def compact(self) -> None:
        """Rewrite the journal keeping only the latest record per operation.

        Removes superseded started/terminal pairs so the file stays small.
        Rows without an ``operation_id`` cannot be deduplicated and are
        preserved in order. The read, compaction and rewrite happen while
        holding both the in-process lock and the cross-process file lock, so a
        concurrent append cannot be lost between reading and rewriting.
        """
        with self._lock:
            try:
                with _cross_process_file_lock(self._file) as fh:
                    self._compact_locked(fh)
                    self._last_compact_size = self._journal_size_locked(fh)
            except JournalPersistenceError:
                raise
            except OSError as exc:
                raise JournalPersistenceError(
                    f"could not compact journal {self._file}: {exc}") from exc

    def _compact_locked(self, fh) -> None:
        rows = _read_locked(fh)
        latest: dict[str, dict] = {}
        for row in rows:
            op_id = row.get("operation_id")
            if op_id:
                latest[op_id] = row
        keep = [
            row for row in rows
            if not row.get("operation_id")
            or latest.get(row.get("operation_id")) is row
        ]
        try:
            fh.seek(0)
            fh.truncate()
            fh.seek(0)
            _write_records_locked(fh, keep)
        except JournalPersistenceError:
            raise
        except OSError as exc:
            raise JournalPersistenceError(
                f"could not rewrite journal: {exc}") from exc

    def _journal_size_locked(self, fh) -> int:
        fh.seek(0, os.SEEK_END)
        return int(fh.tell())

    def _maybe_auto_compact_locked(self, fh) -> None:
        """Compact a large journal while the caller holds the file lock."""
        try:
            size = self._journal_size_locked(fh)
        except OSError as exc:
            raise JournalPersistenceError(
                f"could not size journal {self._file}: {exc}") from exc
        if size <= AUTO_COMPACT_BYTES:
            return
        last = self._last_compact_size
        # Normally compaction halves the file below the threshold. If it
        # cannot (e.g. every row is already a unique latest record), wait for
        # another threshold's worth of growth before rewriting again.
        if (last is not None and last > AUTO_COMPACT_BYTES
                and size < last + AUTO_COMPACT_BYTES):
            return
        self._compact_locked(fh)
        self._last_compact_size = self._journal_size_locked(fh)


def _read_locked(fh) -> list[dict[str, Any]]:
    """Read all valid JSON lines from an already-locked file handle."""
    fh.seek(0)
    raw = fh.read()
    binary = isinstance(raw, bytes)
    rows: list[dict[str, Any]] = []
    for line in raw.splitlines():
        if binary:
            if not line.strip():
                continue
            try:
                text = line.decode("utf-8")
            except UnicodeDecodeError:
                # Older Windows builds wrote the active locale encoding
                # (usually cp1252); salvage those records so compaction can
                # rewrite them as UTF-8.
                try:
                    text = line.decode("cp1252")
                except UnicodeDecodeError:
                    continue
        else:
            text = line
        text = text.strip()
        if not text:
            continue
        try:
            row = json.loads(text)
        except (json.JSONDecodeError, ValueError):
            # Partial line from a crash; skip and continue.
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


# --------------------------------------------------------------------------- #
# Module-level contract (matches NALA's reliability.py expectations)
# --------------------------------------------------------------------------- #

_journals: dict[tuple[str, str], OperationJournal] = {}
_agent_journals: dict[str, OperationJournal] = {}
_default_journal: Optional[OperationJournal] = None
_default_lock = threading.Lock()


def get_journal(agent_id: str = "nala",
                journal_file: Optional[Path] = None) -> OperationJournal:
    """Return the shared journal for ``agent_id`` (default ``"nala"``).

    Journal instances are cached per ``(agent_id, resolved path)`` so
    different agents or journal files never share one object. Calling
    ``get_journal`` with an explicit ``journal_file`` also binds that
    journal as the module-level default, which the module-level
    ``begin`` / ``complete`` / ``fail`` / ``outcome_unknown`` helpers
    delegate to. Before any explicit binding, each ``agent_id`` gets
    its own per-agent journal.
    """
    global _default_journal
    with _default_lock:
        if journal_file is not None:
            key = (str(agent_id), str(Path(journal_file).resolve()))
            journal = _journals.get(key)
            if journal is None:
                journal = OperationJournal(agent_id, journal_file)
                _journals[key] = journal
            # The most recently bound journal is the module-level default.
            _default_journal = journal
            return journal
        if _default_journal is not None:
            return _default_journal
        journal = _agent_journals.get(agent_id)
        if journal is None:
            journal = OperationJournal(agent_id)
            _agent_journals[agent_id] = journal
        return journal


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


@contextlib.contextmanager
def journal_guarded(journal: OperationJournal,
                    record: dict[str, Any]):
    """Fail-closed wrapper for protected side-effect execution.

    Calls ``journal.begin(record)``. If ``begin`` raises
    :class:`JournalPersistenceError` (the journal cannot be durably
    persisted), the error propagates and the caller must not execute the
    side effect.

    On success, yields the handle. The caller is responsible for calling
    ``journal.complete``, ``journal.fail`` or
    ``journal.outcome_unknown`` when the side effect finishes.

    Read-only operations (``kind == "read_only"``) should not use this;
    they may proceed without a journal record because they are side-effect
    free and idempotent by definition.

    Example::

        with journal_guarded(journal, record) as handle:
            result = do_the_thing()
        journal.complete(handle, {"outcome": "completed", ...})

    Raises
    ------
    JournalPersistenceError
        If the journal cannot durably persist the started record.
    DuplicateOperationError
        If ``operation_id`` already exists.
    """
    handle = journal.begin(record)  # raises if cannot persist (fail-closed)
    yield handle


def _iso_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


__all__ = [
    "OperationJournal",
    "configure_journal_file",
    "get_journal",
    "begin",
    "complete",
    "fail",
    "outcome_unknown",
    "unfinished",
    "journal_guarded",
    "JournalPersistenceError",
    "DuplicateOperationError",
]
