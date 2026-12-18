"""Shared durable turn lifecycle and event log for PARTH and NALA.

Provides a crash-safe append-only event log and turn lifecycle tracking
that survives application crashes and supports reliable SSE reconnection
and recovery.

The event log lives outside both agent directories, at the repo root
under ``.jarvis/turn_events.jsonl``. Both agents append events to the same
file; each record is tagged with its agent and conversation so recovery
can scope by agent/conversation.

Design principles:

* **Persistence before availability.** An event is fsync'd to disk before
  it is considered persisted and available for replay.
* **Completed before done.** The turn's completed state is persisted
  (``turn.done`` event written) before the ``done`` event is emitted to
  the frontend. ``done`` means persistence has committed.
* **Stable monotonically ordered IDs.** Event IDs are
  ``{conversation_id}:{sequence_number}`` where the sequence number is
  per-conversation and persisted in the log itself. They are monotonically
  increasing within a conversation.
* **Replay without re-execution.** Replay delivers recorded events (delta,
  status, done, etc.) to the frontend. It never re-executes tool calls or
  external side effects. The shared operation journal remains authoritative
  for side-effect recovery.
* **Duplicate-safe delivery.** Clients track the last event ID they
  received. On reconnect they send ``Last-Event-ID`` and the server
  returns only events after that ID. No event is delivered twice.
* **Incomplete history reported.** If a conversation's history has been
  expired or the requested last-event-ID is no longer available, the
  server reports incomplete history (``session.info`` with
  ``history_expired``) rather than pretending the stream is complete.

Performance: each instance keeps an incremental in-memory index of the
log. Every operation takes the cross-process file lock and first ingests
only bytes appended since the last look, so appends and queries stay O(1)
amortized instead of re-reading and re-parsing the whole file on every
event. The cache resets automatically if the file shrinks or is replaced.

Public contract::

    from shared.turn_journal import (
        get_turn_journal,
        TurnJournal,
        TurnJournalPersistenceError,
        DuplicateTurnError,
    )

    journal = get_turn_journal("PARTH")
    event_id = journal.begin_turn("conv-123", "turn-7")
    event_id = journal.append_event("turn-7", "turn.delta",
                                    {"text": "hello", "index": 1})
    event_id = journal.complete_turn("turn-7", {"reply": "hi"})

    # Replay after reconnect
    events = journal.replay_events("conv-123", after_event_id="conv-123:3")

    # Recovery: unfinished turns
    unfinished = journal.get_unfinished_turns(agent="PARTH")

Turn statuses: ``started``, ``interrupted``, ``failed``, ``completed``,
``uncertain``.

Event types: ``turn.start``, ``turn.delta``, ``turn.status``,
``turn.confirm``, ``turn.done``, ``turn.error``, ``turn.interrupted``,
``turn.uncertain``, ``session.info``.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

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


_PATH_LOCKS: dict[str, threading.RLock] = {}
_PATH_LOCKS_GUARD = threading.Lock()


def _path_lock(path: Path) -> threading.RLock:
    """Return the in-process lock guarding one journal path.

    Multiple ``TurnJournal`` instances (one per agent) can share the same
    file inside one process; serializing them here prevents self-deadlock
    on platforms where byte-range locks are handle-scoped.
    """
    key = os.path.normcase(os.path.abspath(str(path)))
    with _PATH_LOCKS_GUARD:
        lock = _PATH_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _PATH_LOCKS[key] = lock
        return lock


@contextlib.contextmanager
def _cross_process_file_lock(path: Path):
    """Acquire an exclusive cross-process lock on ``path``.

    The file is created if missing and opened in binary append/read mode so
    byte offsets stay exact and UTF-8 payloads survive on every locale. The
    lock is held for the duration of the context and released on exit. On
    platforms without ``fcntl`` or ``msvcrt`` the lock degrades to an
    in-process lock only (single-process).
    """
    with _path_lock(path):
        _ensure_dir(path.parent)
        fh = path.open("a+b")
        try:
            if _HAS_FCNTL:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            elif _HAS_MSVCRT:
                # Lock the first byte; sufficient for mutual exclusion between
                # processes on the same machine.
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
            yield fh
        finally:
            try:
                if _HAS_FCNTL:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                elif _HAS_MSVCRT:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            finally:
                fh.close()


# --------------------------------------------------------------------------- #
# Location
# --------------------------------------------------------------------------- #

if getattr(sys, "frozen", False):
    # Packaged sidecar: never write inside the installed resources directory.
    # The desktop shell passes an explicit path via YUKTEVA_RUNTIME_JOURNAL;
    # this fallback keeps standalone runs out of the bundle too.
    _FROZEN_BASE = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_DATA_HOME")
    if _FROZEN_BASE:
        _TURN_JOURNAL_DIR = Path(_FROZEN_BASE) / "YUKTEVA" / ".jarvis"
    else:
        _TURN_JOURNAL_DIR = Path.home() / ".yukteva" / ".jarvis"
else:
    _REPO_ROOT = Path(__file__).resolve().parents[1]
    _TURN_JOURNAL_DIR = _REPO_ROOT / ".jarvis"
_TURN_EVENTS_FILE = _TURN_JOURNAL_DIR / "turn_events.jsonl"

# Turn lifecycle statuses, derived from the last event for a turn_id.
TURN_STARTED = "started"
TURN_INTERRUPTED = "interrupted"
TURN_FAILED = "failed"
TURN_COMPLETED = "completed"
TURN_UNCERTAIN = "uncertain"

# Event types whose status is terminal (the turn will not accept more events).
_TERMINAL_STATUSES = {
    TURN_COMPLETED,
    TURN_FAILED,
    TURN_INTERRUPTED,
    TURN_UNCERTAIN,
}

# Event type names.
EVENT_TURN_START = "turn.start"
EVENT_TURN_DELTA = "turn.delta"
EVENT_TURN_STATUS = "turn.status"
EVENT_TURN_CONFIRM = "turn.confirm"
EVENT_TURN_DONE = "turn.done"
EVENT_TURN_ERROR = "turn.error"
EVENT_TURN_INTERRUPTED = "turn.interrupted"
EVENT_TURN_UNCERTAIN = "turn.uncertain"
EVENT_SESSION_INFO = "session.info"

_TERMINAL_EVENT_TYPES = {
    EVENT_TURN_DONE,
    EVENT_TURN_ERROR,
    EVENT_TURN_INTERRUPTED,
    EVENT_TURN_UNCERTAIN,
}


class TurnJournalPersistenceError(OSError):
    """Raised when the turn journal cannot be read or written."""

    pass


class DuplicateTurnError(TurnJournalPersistenceError):
    """Raised when ``begin_turn`` is called with a ``turn_id`` that already
    exists in the journal (started or terminal)."""

    pass


# --------------------------------------------------------------------------- #
# Atomic append helpers
# --------------------------------------------------------------------------- #

def _ensure_dir(path: Path) -> None:
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass


def _encode_event(event: dict[str, Any]) -> bytes:
    """Serialize an event to one UTF-8 JSON line."""
    return (json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")


def _append_event_locked(fh, event: dict[str, Any]) -> None:
    """Write one JSON line to an already-locked file handle, crash-safe.

    ``fh`` may be binary (preferred) or a text handle for backwards
    compatibility with tests that supply their own handle.
    """
    line = json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n"
    payload: Any = line.encode("utf-8") if "b" in getattr(fh, "mode", "b") else line
    try:
        fh.write(payload)
        fh.flush()
        os.fsync(fh.fileno())
    except OSError as exc:
        raise TurnJournalPersistenceError(
            f"could not append to turn journal: {exc}") from exc


def _iso_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _read_all_locked(fh) -> list[dict[str, Any]]:
    """Read all valid JSON lines from an already-locked file handle.

    Kept for compatibility with callers that used the original helper. New
    code uses the incremental cache in :class:`TurnJournal`.
    """
    fh.seek(0)
    raw = fh.read()
    if isinstance(raw, str):
        text = raw
    else:
        text = raw.decode("utf-8", errors="replace")
    rows: list[dict[str, Any]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except (json.JSONDecodeError, ValueError):
            # Partial line from a crash; skip and continue.
            continue
    return rows


# --------------------------------------------------------------------------- #
# TurnJournal
# --------------------------------------------------------------------------- #

class TurnJournal:
    """Durable append-only turn event log for one agent.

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
        self._file = Path(journal_file) if journal_file is not None else _TURN_EVENTS_FILE
        self._lock = threading.Lock()

        # Incremental index over the journal file. Guarded by self._lock and
        # only mutated while the cross-process file lock is held.
        self._cache_ready = False
        self._offset = 0
        self._by_conv: dict[str, list[dict[str, Any]]] = {}
        self._last_by_turn: dict[str, dict[str, Any]] = {}
        self._first_ts_by_turn: dict[str, str] = {}
        self._turn_conv: dict[str, str] = {}
        self._last_seq_by_conv: dict[str, int] = {}
        self._last_event_id_by_conv: dict[str, str] = {}

    # -- cache ----------------------------------------------------------- #

    def _reset_cache(self) -> None:
        self._cache_ready = False
        self._offset = 0
        self._by_conv.clear()
        self._last_by_turn.clear()
        self._first_ts_by_turn.clear()
        self._turn_conv.clear()
        self._last_seq_by_conv.clear()
        self._last_event_id_by_conv.clear()

    def _ingest_line(self, raw_line: bytes) -> None:
        line = raw_line.strip()
        if not line:
            return
        try:
            event = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
            # Partial or corrupt line from a crash; skip and continue.
            return
        if not isinstance(event, dict):
            return
        self._ingest_event(event)

    def _ingest_event(self, event: dict[str, Any]) -> None:
        conv = str(event.get("conversation_id", ""))
        turn = event.get("turn_id")
        seq = event.get("seq", 0)
        if not isinstance(seq, int):
            seq = 0
        event_id = event.get("event_id")
        if conv:
            self._by_conv.setdefault(conv, []).append(event)
            if seq >= self._last_seq_by_conv.get(conv, 0):
                self._last_seq_by_conv[conv] = seq
                if event_id:
                    self._last_event_id_by_conv[conv] = event_id
        if turn:
            turn = str(turn)
            self._turn_conv[turn] = conv
            previous = self._last_by_turn.get(turn)
            if previous is None:
                self._first_ts_by_turn[turn] = str(event.get("timestamp", ""))
            if previous is None or seq >= previous.get("seq", 0):
                self._last_by_turn[turn] = event

    def _refresh_cache_locked(self, fh) -> None:
        """Ingest any bytes appended to the journal since the last look.

        The caller must hold both ``self._lock`` and the cross-process lock.
        Incomplete trailing lines are left unconsumed until a newline arrives.
        """
        fh.seek(0, os.SEEK_END)
        size = fh.tell()
        if not self._cache_ready or size < self._offset:
            self._reset_cache()
            self._cache_ready = True
        if size == self._offset:
            return
        fh.seek(self._offset)
        chunk = fh.read()
        if not chunk:
            return
        if isinstance(chunk, str):
            chunk = chunk.encode("utf-8")
        consumed = 0
        while True:
            newline = chunk.find(b"\n", consumed)
            if newline == -1:
                break
            self._ingest_line(chunk[consumed:newline])
            consumed = newline + 1
        self._offset += consumed

    def _with_read(self, reader: Callable[[], Any]) -> Any:
        with self._lock:
            try:
                with _cross_process_file_lock(self._file) as fh:
                    self._refresh_cache_locked(fh)
                    return reader()
            except TurnJournalPersistenceError:
                raise
            except OSError as exc:
                raise TurnJournalPersistenceError(
                    f"could not read turn journal {self._file}: {exc}"
                ) from exc

    def _append_locked(self, builder: Callable[[], dict[str, Any]]) -> str:
        with self._lock:
            try:
                with _cross_process_file_lock(self._file) as fh:
                    self._refresh_cache_locked(fh)
                    event = builder()
                    _append_event_locked(fh, event)
                    # Pick up the just-written line (and anything another
                    # process wrote) so the cache stays exact.
                    self._refresh_cache_locked(fh)
                    return str(event["event_id"])
            except TurnJournalPersistenceError:
                raise
            except OSError as exc:
                raise TurnJournalPersistenceError(
                    f"could not write to turn journal {self._file}: {exc}"
                ) from exc

    # -- event construction (called with cache fresh, under locks) ------- #

    def _build_event(
        self,
        *,
        event_type: str,
        conversation_id: str,
        turn_id: str,
        data: dict[str, Any],
        prev_event_id: Optional[str],
    ) -> dict[str, Any]:
        seq = self._last_seq_by_conv.get(conversation_id, 0) + 1
        return {
            "event_id": f"{conversation_id}:{seq}",
            "seq": seq,
            "turn_id": turn_id,
            "conversation_id": conversation_id,
            "agent_id": self.agent_id,
            "event_type": event_type,
            "timestamp": _iso_now(),
            "data": data,
            "prev_event_id": prev_event_id,
        }

    # -- lifecycle -------------------------------------------------------- #

    def begin_turn(self, conversation_id: str, turn_id: str) -> str:
        """Start a turn and persist a ``turn.start`` event.

        Fail-closed: if the record cannot be durably persisted,
        :class:`TurnJournalPersistenceError` is raised and the caller must
        not proceed with the turn.

        Raises
        ------
        DuplicateTurnError
            If ``turn_id`` already exists in the journal.
        TurnJournalPersistenceError
            If the record cannot be durably persisted.
        """
        conversation_id = str(conversation_id)
        turn_id = str(turn_id)

        def build() -> dict[str, Any]:
            if turn_id in self._last_by_turn or turn_id in self._turn_conv:
                raise DuplicateTurnError(
                    f"turn_id {turn_id!r} already exists in the "
                    f"turn journal; refusing duplicate begin_turn.")
            return self._build_event(
                event_type=EVENT_TURN_START,
                conversation_id=conversation_id,
                turn_id=turn_id,
                data={},
                prev_event_id=self._last_event_id_by_conv.get(conversation_id),
            )

        return self._append_locked(build)

    def append_event(self, turn_id: str,
                     event_type: str,
                     data: Optional[dict[str, Any]] = None) -> str:
        """Append an event to the turn's event log.

        Fail-closed: if the record cannot be durably persisted,
        :class:`TurnJournalPersistenceError` is raised.
        """
        turn_id = str(turn_id)
        payload = dict(data or {})

        def build() -> dict[str, Any]:
            conversation_id = self._turn_conv.get(turn_id)
            if conversation_id is None:
                raise TurnJournalPersistenceError(
                    f"turn_id {turn_id!r} not found in the turn journal")
            previous = self._last_by_turn.get(turn_id)
            return self._build_event(
                event_type=event_type,
                conversation_id=conversation_id,
                turn_id=turn_id,
                data=payload,
                prev_event_id=previous.get("event_id") if previous else None,
            )

        return self._append_locked(build)

    def _terminal_event(self, turn_id: str, event_type: str,
                        data: dict[str, Any]) -> str:
        turn_id = str(turn_id)

        def build() -> dict[str, Any]:
            conversation_id = self._turn_conv.get(turn_id)
            if conversation_id is None:
                raise TurnJournalPersistenceError(
                    f"turn_id {turn_id!r} not found in the turn journal")
            previous = self._last_by_turn.get(turn_id)
            return self._build_event(
                event_type=event_type,
                conversation_id=conversation_id,
                turn_id=turn_id,
                data=data,
                prev_event_id=previous.get("event_id") if previous else None,
            )

        return self._append_locked(build)

    def _terminal(self, turn_id: str,
                  event_type: str,
                  data: dict[str, Any]) -> str:
        """Persist a terminal event for ``turn_id``."""
        return self._terminal_event(turn_id, event_type, data)

    def complete_turn(self, turn_id: str,
                      result_summary: Optional[dict[str, Any]] = None) -> str:
        """Persist a ``turn.done`` terminal event for ``turn_id``."""
        return self._terminal(turn_id, EVENT_TURN_DONE,
                              {"result": result_summary or {}})

    def interrupt_turn(self, turn_id: str,
                       reason: Optional[str] = None) -> str:
        """Persist a ``turn.interrupted`` terminal event."""
        return self._terminal(turn_id, EVENT_TURN_INTERRUPTED,
                              {"reason": reason or "interrupted"})

    def fail_turn(self, turn_id: str,
                  detail: Optional[str] = None) -> str:
        """Persist a ``turn.failed`` terminal event."""
        return self._terminal(turn_id, EVENT_TURN_ERROR,
                              {"detail": detail or "turn failed"})

    def uncertain_turn(self, turn_id: str,
                       detail: Optional[str] = None) -> str:
        """Persist a ``turn.uncertain`` terminal event."""
        return self._terminal(turn_id, EVENT_TURN_UNCERTAIN,
                              {"detail": detail or "uncertain outcome"})

    def session_info(self, conversation_id: str,
                     status: str,
                     message: str) -> str:
        """Persist a ``session.info`` event."""
        conversation_id = str(conversation_id)
        turn_id = f"{self.agent_id}:session:{conversation_id}"

        def build() -> dict[str, Any]:
            return self._build_event(
                event_type=EVENT_SESSION_INFO,
                conversation_id=conversation_id,
                turn_id=turn_id,
                data={"status": status, "message": message},
                prev_event_id=self._last_event_id_by_conv.get(conversation_id),
            )

        return self._append_locked(build)

    # -- query ----------------------------------------------------------- #

    def get_turn_state(self, turn_id: str) -> Optional[dict[str, Any]]:
        """Return the current state of a turn, or ``None`` if unknown."""
        turn_id = str(turn_id)

        def read() -> Optional[dict[str, Any]]:
            return self._turn_state_from_cache(turn_id)

        return self._with_read(read)

    @staticmethod
    def _status_from_event(event: dict[str, Any]) -> str:
        """Derive turn status from the last event's type."""
        et = event.get("event_type", "")
        if et == EVENT_TURN_DONE:
            return TURN_COMPLETED
        if et == EVENT_TURN_ERROR:
            return TURN_FAILED
        if et == EVENT_TURN_INTERRUPTED:
            return TURN_INTERRUPTED
        if et == EVENT_TURN_UNCERTAIN:
            return TURN_UNCERTAIN
        return TURN_STARTED

    def _turn_state_from_cache(self, turn_id: str) -> Optional[dict[str, Any]]:
        last = self._last_by_turn.get(turn_id)
        if last is None:
            return None
        event_type = last.get("event_type")
        return {
            "turn_id": turn_id,
            "conversation_id": last.get("conversation_id"),
            "agent_id": last.get("agent_id"),
            "status": self._status_from_event(last),
            "last_event_id": last.get("event_id"),
            "last_event_type": event_type,
            "started_at": self._first_ts_by_turn.get(turn_id),
            "finished_at": (last.get("timestamp")
                            if event_type in _TERMINAL_EVENT_TYPES
                            else None),
        }

    def get_unfinished_turns(self,
                             agent_id: Optional[str] = None
                             ) -> list[dict[str, Any]]:
        """Return turns that started but never terminated."""
        def read() -> list[dict[str, Any]]:
            unfinished: list[dict[str, Any]] = []
            for tid, last in self._last_by_turn.items():
                if agent_id is not None and last.get("agent_id") != agent_id:
                    continue
                if last.get("event_type") in _TERMINAL_EVENT_TYPES:
                    continue
                state = self._turn_state_from_cache(tid)
                if state is not None:
                    unfinished.append(state)
            return unfinished

        return self._with_read(read)

    def replay_events(self,
                      conversation_id: str,
                      after_event_id: Optional[str] = None
                      ) -> list[dict[str, Any]]:
        """Return events for ``conversation_id`` after ``after_event_id``."""
        conversation_id = str(conversation_id)

        def read() -> list[dict[str, Any]]:
            events = self._by_conv.get(conversation_id, [])
            events = sorted(events, key=lambda e: e.get("seq", 0))
            if after_event_id is not None:
                after_seq = None
                for event in events:
                    if event.get("event_id") == after_event_id:
                        after_seq = event.get("seq")
                        break
                if after_seq is not None:
                    events = [e for e in events if e.get("seq", 0) > after_seq]
            return [dict(e) for e in events]

        return self._with_read(read)

    def get_last_event_id(self,
                          conversation_id: str
                          ) -> Optional[str]:
        """Return the last event ID for ``conversation_id``, or ``None``."""
        conversation_id = str(conversation_id)

        def read() -> Optional[str]:
            return self._last_event_id_by_conv.get(conversation_id)

        return self._with_read(read)


# --------------------------------------------------------------------------- #
# Module-level contract
# --------------------------------------------------------------------------- #

_default_journal: Optional[TurnJournal] = None
_default_lock = threading.Lock()
_default_journals: dict[tuple[str, str], TurnJournal] = {}


def get_turn_journal(agent_id: str = "nala",
                     journal_file: Optional[Path] = None) -> TurnJournal:
    """Return the shared turn journal for ``agent_id`` (default ``"nala"``).

    A single default instance is cached per process and per
    ``(agent_id, journal_file)`` pair so both agents can use the shared
    log without fighting over one agent label. Tests can pass
    ``journal_file`` to use a throwaway path.
    """
    global _default_journal
    with _default_lock:
        if journal_file is None:
            if _default_journal is not None and _default_journal.agent_id == agent_id:
                return _default_journal
            _default_journal = TurnJournal(agent_id)
            return _default_journal
        key = (str(agent_id), str(Path(journal_file).resolve()))
        journal = _default_journals.get(key)
        if journal is None:
            journal = TurnJournal(agent_id, journal_file)
            _default_journals[key] = journal
        return journal


__all__ = [
    "TurnJournal",
    "TurnJournalPersistenceError",
    "DuplicateTurnError",
    "get_turn_journal",
    "EVENT_TURN_START",
    "EVENT_TURN_DELTA",
    "EVENT_TURN_STATUS",
    "EVENT_TURN_CONFIRM",
    "EVENT_TURN_DONE",
    "EVENT_TURN_ERROR",
    "EVENT_TURN_INTERRUPTED",
    "EVENT_TURN_UNCERTAIN",
    "EVENT_SESSION_INFO",
    "TURN_STARTED",
    "TURN_INTERRUPTED",
    "TURN_FAILED",
    "TURN_COMPLETED",
    "TURN_UNCERTAIN",
]
