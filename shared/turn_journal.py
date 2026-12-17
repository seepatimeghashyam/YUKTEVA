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
import threading
import time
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
    fh = path.open("a+")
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


class TurnJournalPersistenceError(OSError):
    """Raised when the turn journal cannot be read or written."""

    pass


class DuplicateTurnError(TurnJournalPersistenceError):
    """Raised when ``begin_turn`` is called with a ``turn_id`` that already
    exists in the journal (started or terminal)."""


# --------------------------------------------------------------------------- #
# Atomic append helpers
# --------------------------------------------------------------------------- #

def _ensure_dir(path: Path) -> None:
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass


def _append_event_locked(fh, event: dict[str, Any]) -> None:
    """Write one JSON line to an already-locked file handle, crash-safe."""
    line = json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n"
    try:
        fh.write(line)
        fh.flush()
        os.fsync(fh.fileno())
    except OSError as exc:
        raise TurnJournalPersistenceError(
            f"could not append to turn journal: {exc}") from exc


def _iso_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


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
        self._file = journal_file or _TURN_EVENTS_FILE
        self._lock = threading.Lock()

    # -- lifecycle -------------------------------------------------------- #

    def begin_turn(self, conversation_id: str, turn_id: str) -> str:
        """Start a turn and persist a ``turn.start`` event.

        Fail-closed: if the record cannot be durably persisted,
        :class:`TurnJournalPersistenceError` is raised and the caller must
        not proceed with the turn.

        Parameters
        ----------
        conversation_id : str
            Conversation identifier; all turns in one chat share this.
        turn_id : str
            Runtime turn identity (e.g. ``"PARTH:42"``). Must be unique
            within the journal.

        Returns
        -------
        str
            The event ID of the ``turn.start`` record.

        Raises
        ------
        DuplicateTurnError
            If ``turn_id`` already exists in the journal.
        TurnJournalPersistenceError
            If the record cannot be durably persisted.
        """
        conversation_id = str(conversation_id)
        turn_id = str(turn_id)
        seq = self._next_seq(conversation_id)
        event_id = f"{conversation_id}:{seq}"
        event = {
            "event_id": event_id,
            "seq": seq,
            "turn_id": turn_id,
            "conversation_id": conversation_id,
            "agent_id": self.agent_id,
            "event_type": EVENT_TURN_START,
            "timestamp": _iso_now(),
            "data": {},
            "prev_event_id": self._last_event_id_for_conversation(
                conversation_id),
        }
        with self._lock:
            try:
                with _cross_process_file_lock(self._file) as fh:
                    # Duplicate check under the same lock that guards writes.
                    for existing in _read_all_locked(fh):
                        if existing.get("turn_id") == turn_id:
                            raise DuplicateTurnError(
                                f"turn_id {turn_id!r} already exists in the "
                                f"turn journal; refusing duplicate begin_turn.")
                    _append_event_locked(fh, event)
            except TurnJournalPersistenceError:
                raise
            except OSError as exc:
                raise TurnJournalPersistenceError(
                    f"could not write to turn journal {self._file}: {exc}"
                ) from exc
        return event_id

    def append_event(self, turn_id: str,
                     event_type: str,
                     data: Optional[dict[str, Any]] = None) -> str:
        """Append an event to the turn's event log.

        Fail-closed: if the record cannot be durably persisted,
        :class:`TurnJournalPersistenceError` is raised.

        Parameters
        ----------
        turn_id : str
            Runtime turn identity.
        event_type : str
            One of the ``turn.*`` or ``session.info`` event type names.
        data : dict, optional
            Event-type-specific payload.

        Returns
        -------
        str
            The event ID of the appended record.

        Raises
        ------
        TurnJournalPersistenceError
            If the record cannot be durably persisted.
        """
        turn_id = str(turn_id)
        data = dict(data or {})
        conversation_id = self._conversation_id_for_turn(turn_id)
        seq = self._next_seq(conversation_id)
        event_id = f"{conversation_id}:{seq}"
        event = {
            "event_id": event_id,
            "seq": seq,
            "turn_id": turn_id,
            "conversation_id": conversation_id,
            "agent_id": self.agent_id,
            "event_type": event_type,
            "timestamp": _iso_now(),
            "data": data,
            "prev_event_id": self._last_event_id_for_turn(turn_id),
        }
        with self._lock:
            try:
                with _cross_process_file_lock(self._file) as fh:
                    _append_event_locked(fh, event)
            except TurnJournalPersistenceError:
                raise
            except OSError as exc:
                raise TurnJournalPersistenceError(
                    f"could not write to turn journal {self._file}: {exc}"
                ) from exc
        return event_id

    def complete_turn(self, turn_id: str,
                      result_summary: Optional[dict[str, Any]] = None) -> str:
        """Persist a ``turn.done`` terminal event for ``turn_id``.

        The completed state is persisted before this method returns; the
        caller may emit the SSE ``done`` event only after this returns.

        Returns
        -------
        str
            The event ID of the ``turn.done`` record.

        Raises
        ------
        TurnJournalPersistenceError
            If the record cannot be durably persisted.
        """
        return self._terminal(turn_id, EVENT_TURN_DONE,
                              {"result": result_summary or {}})

    def interrupt_turn(self, turn_id: str,
                       reason: Optional[str] = None) -> str:
        """Persist a ``turn.interrupted`` terminal event.

        Used when the person pressed Stop, the turn timed out, or the
        connection was cancelled.

        Returns
        -------
        str
            The event ID of the ``turn.interrupted`` record.

        Raises
        ------
        TurnJournalPersistenceError
            If the record cannot be durably persisted.
        """
        return self._terminal(turn_id, EVENT_TURN_INTERRUPTED,
                              {"reason": reason or "interrupted"})

    def fail_turn(self, turn_id: str,
                  detail: Optional[str] = None) -> str:
        """Persist a ``turn.failed`` terminal event.

        Returns
        -------
        str
            The event ID of the ``turn.failed`` record.

        Raises
        ------
        TurnJournalPersistenceError
            If the record cannot be durably persisted.
        """
        return self._terminal(turn_id, EVENT_TURN_ERROR,
                              {"detail": detail or "turn failed"})

    def uncertain_turn(self, turn_id: str,
                       detail: Optional[str] = None) -> str:
        """Persist a ``turn.uncertain`` terminal event.

        Used when an exception or cancellation may have happened after a
        partial side effect. The turn is never automatically replayed;
        recovery requires human inspection.

        Returns
        -------
        str
            The event ID of the ``turn.uncertain`` record.

        Raises
        ------
        TurnJournalPersistenceError
            If the record cannot be durably persisted.
        """
        return self._terminal(turn_id, EVENT_TURN_UNCERTAIN,
                              {"detail": detail or "uncertain outcome"})

    def session_info(self, conversation_id: str,
                     status: str,
                     message: str) -> str:
        """Persist a ``session.info`` event.

        Used to report session lifecycle status such as
        ``history_expired``, ``replay_available``, or ``interrupted``.

        Returns
        -------
        str
            The event ID of the ``session.info`` record.

        Raises
        ------
        TurnJournalPersistenceError
            If the record cannot be durably persisted.
        """
        conversation_id = str(conversation_id)
        turn_id = f"{self.agent_id}:session:{conversation_id}"
        seq = self._next_seq(conversation_id)
        event_id = f"{conversation_id}:{seq}"
        event = {
            "event_id": event_id,
            "seq": seq,
            "turn_id": turn_id,
            "conversation_id": conversation_id,
            "agent_id": self.agent_id,
            "event_type": EVENT_SESSION_INFO,
            "timestamp": _iso_now(),
            "data": {"status": status, "message": message},
            "prev_event_id": self._last_event_id_for_conversation(
                conversation_id),
        }
        with self._lock:
            try:
                with _cross_process_file_lock(self._file) as fh:
                    _append_event_locked(fh, event)
            except TurnJournalPersistenceError:
                raise
            except OSError as exc:
                raise TurnJournalPersistenceError(
                    f"could not write to turn journal {self._file}: {exc}"
                ) from exc
        return event_id

    def _terminal(self, turn_id: str,
                  event_type: str,
                  data: dict[str, Any]) -> str:
        """Persist a terminal event for ``turn_id``."""
        turn_id = str(turn_id)
        data = dict(data or {})
        conversation_id = self._conversation_id_for_turn(turn_id)
        seq = self._next_seq(conversation_id)
        event_id = f"{conversation_id}:{seq}"
        event = {
            "event_id": event_id,
            "seq": seq,
            "turn_id": turn_id,
            "conversation_id": conversation_id,
            "agent_id": self.agent_id,
            "event_type": event_type,
            "timestamp": _iso_now(),
            "data": data,
            "prev_event_id": self._last_event_id_for_turn(turn_id),
        }
        with self._lock:
            try:
                with _cross_process_file_lock(self._file) as fh:
                    _append_event_locked(fh, event)
            except TurnJournalPersistenceError:
                raise
            except OSError as exc:
                raise TurnJournalPersistenceError(
                    f"could not write to turn journal {self._file}: {exc}"
                ) from exc
        return event_id

    # -- query ----------------------------------------------------------- #

    def get_turn_state(self, turn_id: str) -> Optional[dict[str, Any]]:
        """Return the current state of a turn, or ``None`` if unknown.

        The state is derived from the last event for ``turn_id``. Returns
        a dict with keys ``turn_id``, ``conversation_id``, ``agent_id``,
        ``status`` (one of ``started``/``interrupted``/``failed``/
        ``completed``/``uncertain``), ``last_event_id``, ``last_event_type``,
        ``started_at`` and ``finished_at``.
        """
        turn_id = str(turn_id)
        events = [e for e in self._read_all() if e.get("turn_id") == turn_id]
        if not events:
            return None
        events.sort(key=lambda e: e.get("seq", 0))
        first = events[0]
        last = events[-1]
        return {
            "turn_id": turn_id,
            "conversation_id": last.get("conversation_id"),
            "agent_id": last.get("agent_id"),
            "status": self._status_from_event(last),
            "last_event_id": last.get("event_id"),
            "last_event_type": last.get("event_type"),
            "started_at": first.get("timestamp"),
            "finished_at": (last.get("timestamp")
                            if last.get("event_type")
                            in {EVENT_TURN_DONE, EVENT_TURN_ERROR,
                                EVENT_TURN_INTERRUPTED, EVENT_TURN_UNCERTAIN}
                            else None),
        }

    def get_unfinished_turns(self,
                             agent_id: Optional[str] = None
                             ) -> list[dict[str, Any]]:
        """Return turns that started but never terminated.

        A turn is unfinished if its last event is not a terminal event
        (``turn.done``, ``turn.failed``, ``turn.interrupted``,
        ``turn.uncertain``). If ``agent_id`` is given, only that agent's
        turns are included.
        """
        events = self._read_all()
        if agent_id is not None:
            events = [e for e in events if e.get("agent_id") == agent_id]

        # Group by turn_id, keeping the last event per turn.
        by_turn: dict[str, dict[str, Any]] = {}
        for e in events:
            tid = e.get("turn_id")
            if not tid:
                continue
            seq = e.get("seq", 0)
            existing = by_turn.get(tid)
            if existing is None or seq > existing.get("seq", 0):
                by_turn[tid] = e

        unfinished: list[dict[str, Any]] = []
        for tid, last in by_turn.items():
            if last.get("event_type") not in {
                EVENT_TURN_DONE, EVENT_TURN_ERROR,
                EVENT_TURN_INTERRUPTED, EVENT_TURN_UNCERTAIN,
            }:
                unfinished.append(self.get_turn_state(tid))
        return unfinished

    def replay_events(self,
                      conversation_id: str,
                      after_event_id: Optional[str] = None
                      ) -> list[dict[str, Any]]:
        """Return events for ``conversation_id`` after ``after_event_id``.

        Used for SSE reconnect/replay. Events are returned in sequence
        order. If ``after_event_id`` is ``None``, all events for the
        conversation are returned. Events whose ``event_id`` is at or
        before ``after_event_id`` are excluded (no duplicate delivery).

        Raises
        ------
        TurnJournalPersistenceError
            If the journal cannot be read.
        """
        conversation_id = str(conversation_id)
        events = [e for e in self._read_all()
                  if e.get("conversation_id") == conversation_id]
        events.sort(key=lambda e: e.get("seq", 0))

        if after_event_id is not None:
            after_seq = self._seq_for_event_id(after_event_id,
                                               conversation_id)
            if after_seq is not None:
                events = [e for e in events if e.get("seq", 0) > after_seq]
        return events

    def get_last_event_id(self,
                          conversation_id: str
                          ) -> Optional[str]:
        """Return the last event ID for ``conversation_id``, or ``None``."""
        conversation_id = str(conversation_id)
        events = [e for e in self._read_all()
                  if e.get("conversation_id") == conversation_id]
        if not events:
            return None
        events.sort(key=lambda e: e.get("seq", 0))
        return events[-1].get("event_id")

    # -- persistence ---------------------------------------------------- #

    def _read_all(self) -> list[dict[str, Any]]:
        with self._lock:
            try:
                with _cross_process_file_lock(self._file) as fh:
                    return _read_all_locked(fh)
            except TurnJournalPersistenceError:
                raise
            except OSError as exc:
                raise TurnJournalPersistenceError(
                    f"could not read turn journal {self._file}: {exc}"
                ) from exc

    # -- internal helpers ------------------------------------------------- #

    def _next_seq(self, conversation_id: str) -> int:
        """Return the next sequence number for ``conversation_id``."""
        best = 0
        for e in self._read_all():
            if e.get("conversation_id") == conversation_id:
                seq = e.get("seq", 0)
                if isinstance(seq, int) and seq > best:
                    best = seq
        return best + 1

    def _conversation_id_for_turn(self, turn_id: str) -> str:
        """Return the conversation ID for a turn, scanning the journal."""
        turn_id = str(turn_id)
        for e in self._read_all():
            if e.get("turn_id") == turn_id:
                return e.get("conversation_id", "")
        # Turn not yet in the journal; the caller must have begun it.
        raise TurnJournalPersistenceError(
            f"turn_id {turn_id!r} not found in the turn journal")

    def _last_event_id_for_turn(self, turn_id: str) -> Optional[str]:
        """Return the last event ID for ``turn_id``, or ``None``."""
        turn_id = str(turn_id)
        best_event = None
        best_seq = -1
        for e in self._read_all():
            if e.get("turn_id") == turn_id:
                seq = e.get("seq", 0)
                if isinstance(seq, int) and seq > best_seq:
                    best_seq = seq
                    best_event = e
        return best_event.get("event_id") if best_event else None

    def _last_event_id_for_conversation(self,
                                        conversation_id: str
                                        ) -> Optional[str]:
        """Return the last event ID for ``conversation_id``, or ``None``."""
        conversation_id = str(conversation_id)
        best_event = None
        best_seq = -1
        for e in self._read_all():
            if e.get("conversation_id") == conversation_id:
                seq = e.get("seq", 0)
                if isinstance(seq, int) and seq > best_seq:
                    best_seq = seq
                    best_event = e
        return best_event.get("event_id") if best_event else None

    def _seq_for_event_id(self, event_id: str,
                          conversation_id: str) -> Optional[int]:
        """Return the sequence number for ``event_id`` in ``conversation_id``,
        or ``None`` if not found."""
        for e in self._read_all():
            if (e.get("conversation_id") == conversation_id
                    and e.get("event_id") == event_id):
                return e.get("seq")
        return None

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


def _read_all_locked(fh) -> list[dict[str, Any]]:
    """Read all valid JSON lines from an already-locked file handle."""
    fh.seek(0)
    rows: list[dict[str, Any]] = []
    for line in fh:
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
# Module-level contract
# --------------------------------------------------------------------------- #

_default_journal: Optional[TurnJournal] = None
_default_lock = threading.Lock()


def get_turn_journal(agent_id: str = "nala",
                     journal_file: Optional[Path] = None) -> TurnJournal:
    """Return the shared turn journal for ``agent_id`` (default ``"nala"``).

    A single default instance is cached per process. Tests can pass
    ``journal_file`` to use a throwaway path.
    """
    global _default_journal
    with _default_lock:
        if _default_journal is None or journal_file is not None:
            _default_journal = TurnJournal(agent_id, journal_file)
        return _default_journal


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
