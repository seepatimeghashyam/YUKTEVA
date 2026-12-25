"""PARTH-side reliability integration.

This is the only module where PARTH connects to the shared reliability
infrastructure coordinated by Nemotron:

* ``shared.runtime_context`` owns turn/conversation identity and thread
  propagation (a ``RuntimeContext`` with ``agent_id``, ``conversation_id``,
  ``turn_id`` and a per-turn ``data`` dict).
* ``shared.operation_journal`` owns operation persistence and recovery.

Both shared modules are imported dynamically and PARTH never writes a journal
file of its own or invents a second persistence format.  Protected side
effects fail closed: when the shared journal is missing, does not implement
the contract, or cannot durably persist the started record, the operation is
refused before it runs.  Only read-only tools may proceed without a journal
record, because they are side-effect free by definition.

The journal contract used here is::

    begin(record) -> handle
    complete(handle, record)
    fail(handle, record)
    outcome_unknown(handle, record)
    unfinished(agent="parth") -> list[record]

Record fields written *before* execution: ``operation``, ``operation_id``,
``conversation_id``, ``turn_id``, ``agent``, ``kind`` (read_only / idempotent /
non_idempotent), canonical ``arguments`` (large blobs reduced to a digest),
``argument_ref`` (sha256 of the full canonical arguments), ``approval``
(required / state / identity) and ``started_at``.  Terminal records add
``outcome``, a ``result`` summary or ``detail``, and ``finished_at``.  PARTH
never records an operation after the fact: identity is written first, then the
side effect runs.

Turn mutable state lives inside ``RuntimeContext.data["parth_state"]``.  Every
turn gets a deep copy of the committed state, so two turns running at once can
never overwrite each other's guard/taint records, logs or task bookkeeping.  A
turn that ran alone commits its state back when it finishes - on success, on an
exception and on cancellation - while overlapping turns deliberately do not.
A turn also refuses to commit when the committed state was reseeded underneath
it (the person switched chat mid-turn), so one conversation's untrusted
records can never land in another's.
"""

from __future__ import annotations

import contextlib
import contextvars
import copy
import hashlib
import importlib
import itertools
import json
import threading
import uuid
from collections.abc import MutableMapping
from datetime import datetime, timezone

# Shared runtime-context identity.  The guard uses the lowercase agent name;
# the shared runtime context convention is uppercase (PARTH / NALA).
AGENT_ID = "PARTH"
JOURNAL_AGENT = "parth"
_KNOWN_AGENTS = {"PARTH", "parth"}

# Tool semantics.  Only the first set is side-effect free.
READ_ONLY_TOOLS = frozenset({
    "list_files", "read_file", "system_info", "web_search", "read_webpage",
    "memory_search", "search_chats", "search_docs",
})
# Repeating these cannot make things worse: forgetting an id twice and saving
# the same note twice are both harmless.
IDEMPOTENT_TOOLS = frozenset({"save_memory", "memory_forget"})
# Everything else - run_command, write_file and similar tools - is treated as
# non-idempotent.  Conservative on purpose: replaying a side effect is worse
# than asking the person to repeat a harmless one.

OPERATION_READ_ONLY = "read_only"
OPERATION_IDEMPOTENT = "idempotent"
OPERATION_NON_IDEMPOTENT = "non_idempotent"

# PARTH's tool results are strings; these heads mean the call did not do what
# it was asked to do.
_ERROR_HEADS = ("error", "not a file", "cancelled", "command failed",
                "command timed out", "unknown tool", "tool error",
                "confirmation needed", "denied")

_BASE_STATE: dict = {}
_STATE: contextvars.ContextVar[dict | None] = contextvars.ContextVar(
    "parth_state", default=None)
_LOCAL_CONTEXT: contextvars.ContextVar[object | None] = contextvars.ContextVar(
    "parth_local_context", default=None)

# Key holding the generation of the committed state.  It is bumped whenever the
# committed state is reseeded from outside a turn (a chat switch), so a running
# turn can tell that its copy is stale and must not be written back.
GEN_KEY = "_state_gen"

_ACTIVE_LOCK = threading.Lock()
_ACTIVE_TURNS = 0
_CONCURRENT_BATCH = False
_TURN_IDS = itertools.count(1)

# Canonical operation keys currently executing in this process.  This is not a
# journal: it is an in-flight duplicate guard.  Persistence belongs to
# shared.operation_journal.
_ACTIVE_OPERATIONS: set[str] = set()

# Side effects this process could not confirm.  The shared journal reports an
# interrupted operation through ``unfinished()`` (started, never terminated);
# an operation this process marked ``outcome_unknown`` is terminal there, so it
# is remembered here too and never replayed until the process restarts.
_UNCERTAIN_KEYS: "dict[str, float]" = {}
_UNCERTAIN_LIMIT = 256
_UNCERTAIN_LOCK = threading.Lock()


class ContextState(MutableMapping):
    """Dict-like state whose contents belong to the current turn context."""

    def __init__(self, defaults=None):
        _BASE_STATE.clear()
        _BASE_STATE.update(defaults or {})

    def _data(self):
        ctx = _shared_parth_context()
        if ctx is not None:
            state = ctx.data.get("parth_state")
            if state is not None:
                return state
        current = _STATE.get()
        return _BASE_STATE if current is None else current

    def __getitem__(self, key):
        return self._data()[key]

    def __setitem__(self, key, value):
        self._data()[key] = value

    def __delitem__(self, key):
        del self._data()[key]

    def __iter__(self):
        return iter(self._data())

    def __len__(self):
        return len(self._data())

    def __contains__(self, key):
        return key in self._data()

    def __repr__(self):
        return repr(self._data())

    def get(self, key, default=None):
        return self._data().get(key, default)

    def update(self, *args, **kwargs):
        self._data().update(*args, **kwargs)

    def setdefault(self, key, default=None):
        return self._data().setdefault(key, default)

    def pop(self, key, *default):
        return self._data().pop(key, *default)

    def clear(self):
        self._data().clear()


def install_state(defaults):
    """Create the proxy PARTH exposes as ``state`` and seed the committed state."""
    return ContextState(defaults)


def _optional_module(name):
    try:
        return importlib.import_module(name)
    except Exception:
        return None


def _shared_rc():
    return _optional_module("shared.runtime_context")


def shared_context_available():
    return _shared_rc() is not None


def _shared_parth_context():
    """Return the active shared context only when it belongs to PARTH."""
    mod = _shared_rc()
    if mod is None:
        return None
    try:
        ctx = mod.get_runtime_context()
    except Exception:
        return None
    if ctx is None:
        return None
    if getattr(ctx, "agent_id", None) not in _KNOWN_AGENTS:
        return None
    return ctx


class _LocalContext:
    """Fallback only when shared.runtime_context cannot be imported."""

    __slots__ = ("agent_id", "conversation_id", "turn_id", "data")

    def __init__(self, agent_id, conversation_id, turn_id):
        self.agent_id = agent_id
        self.conversation_id = conversation_id
        self.turn_id = turn_id
        self.data = {}


def current_context():
    """Return the active PARTH context, never a NALA context."""
    ctx = _shared_parth_context()
    if ctx is not None:
        return ctx
    local = _LOCAL_CONTEXT.get()
    if local is not None and getattr(local, "agent_id", None) in _KNOWN_AGENTS:
        return local
    return None


def current():
    """The active PARTH runtime context, or ``None`` outside a turn."""
    return current_context()


def in_turn():
    return current_context() is not None


def new_turn_id():
    return f"{AGENT_ID}:{next(_TURN_IDS)}"


def new_conversation_id():
    return f"{JOURNAL_AGENT}-{uuid.uuid4().hex[:12]}"


@contextlib.contextmanager
def turn_scope(agent=AGENT_ID, conversation_id=None, turn_id=None, metadata=None):
    """One isolated PARTH turn using Nemotron's shared runtime context.

    The working state is a deep copy of the committed state stored in the
    shared ``RuntimeContext.data``.  When the turn is the only one running its
    state is committed back on exit - success, exception or cancellation alike;
    overlapping turns deliberately do not commit back, so no turn can overwrite
    another's guard or task state.  Neither does a turn whose committed state
    was reseeded while it ran (see :func:`mark_state_reseeded`).
    """
    global _ACTIVE_TURNS, _CONCURRENT_BATCH
    if agent not in _KNOWN_AGENTS:
        raise ValueError("PARTH reliability can only open PARTH turns")

    parent_ctx = current_context()
    source = _BASE_STATE
    if parent_ctx is not None and isinstance(parent_ctx.data.get("parth_state"), dict):
        source = parent_ctx.data["parth_state"]
    if conversation_id is None:
        conversation_id = (parent_ctx.conversation_id if parent_ctx
                           else _BASE_STATE.get("conversation_id")
                           or new_conversation_id())
    working = copy.deepcopy(source)
    working["conversation_id"] = conversation_id
    working["agent"] = JOURNAL_AGENT
    generation = working.get(GEN_KEY)

    with _ACTIVE_LOCK:
        _ACTIVE_TURNS += 1
        if _ACTIVE_TURNS > 1:
            _CONCURRENT_BATCH = True
        root = _ACTIVE_TURNS == 1

    mod = _shared_rc()
    token_state = _STATE.set(working)
    token_local = None
    shared_cm = None
    ctx = None
    try:
        if mod is not None and hasattr(mod, "create_runtime_context"):
            ctx = mod.create_runtime_context(AGENT_ID, conversation_id, turn_id)
            ctx.data["parth_state"] = working
            ctx.data["metadata"] = metadata or {}
            working["turn_id"] = ctx.turn_id
            working["conversation_id"] = ctx.conversation_id
            shared_cm = mod.runtime_context(ctx)
            shared_cm.__enter__()
        else:
            tid = turn_id or new_turn_id()
            ctx = _LocalContext(AGENT_ID, conversation_id, tid)
            ctx.data["parth_state"] = working
            working["turn_id"] = tid
            token_local = _LOCAL_CONTEXT.set(ctx)
        yield ctx
    finally:
        if shared_cm is not None:
            shared_cm.__exit__(None, None, None)
        if token_local is not None:
            _LOCAL_CONTEXT.reset(token_local)
        _STATE.reset(token_state)
        with _ACTIVE_LOCK:
            _ACTIVE_TURNS -= 1
            commit = root and not _CONCURRENT_BATCH
            if _ACTIVE_TURNS == 0:
                _CONCURRENT_BATCH = False
        if commit and _BASE_STATE.get(GEN_KEY) == generation:
            _BASE_STATE.clear()
            _BASE_STATE.update(working)


def mark_state_reseeded():
    """Tell a running turn that the committed state was replaced underneath it.

    Called when the committed state is rebuilt from a different conversation
    (the person switched chat).  The turn that is mid-flight keeps working on
    its own copy but must not write it back over the newer state.
    """
    _BASE_STATE[GEN_KEY] = int(_BASE_STATE.get(GEN_KEY) or 0) + 1


def context_snapshot():
    """Copy the current contextvars for handing to an async task."""
    return contextvars.copy_context()


def run_in_context(func, *args, **kwargs):
    """Run ``func`` in a worker thread with the caller's PARTH context.

    Uses ``shared.runtime_context.propagate_to_thread`` when available, since
    contextvars do not cross brand-new threads automatically.  Exceptions are
    re-raised in the caller; the shared context is restored when the worker
    exits.
    """
    mod = _shared_rc()
    ctx = current_context()
    if mod is not None and ctx is not None and hasattr(mod, "propagate_to_thread"):
        return mod.propagate_to_thread(ctx, lambda: func(*args, **kwargs))

    snapshot = contextvars.copy_context()
    box = {}

    def runner():
        try:
            box["result"] = snapshot.run(func, *args, **kwargs)
        except BaseException as exc:  # noqa: BLE001 - re-raised in caller
            box["error"] = exc

    thread = threading.Thread(target=runner)
    thread.start()
    thread.join()
    if "error" in box:
        raise box["error"]
    return box.get("result")


def bind_context(fn):
    """Bind the caller's turn context to ``fn`` for a fire-and-forget thread.

    ``contextvars`` do not cross ``threading.Thread`` on their own, so the
    snapshot taken here is replayed inside the worker.  Bind *inside* the turn
    (``threading.Thread(target=reliability.bind_context(worker))``); the bound
    callable then carries the turn's identity even after the turn has ended.
    Each call takes its own snapshot, so one bound callable must not be entered
    by two threads at once.
    """
    snapshot = contextvars.copy_context()

    def bound(*args, **kwargs):
        return snapshot.run(fn, *args, **kwargs)

    return bound


# --------------------------------------------------------------- journal glue
class JournalUnavailableError(RuntimeError):
    """Protected operation refused because the shared journal is unavailable."""


_JOURNAL_METHODS = ("begin", "complete", "fail", "outcome_unknown", "unfinished")


def _journal_module():
    """Return the shared journal module, or None when it is absent."""
    try:
        return importlib.import_module("shared.operation_journal")
    except ImportError:
        return None


def _journal_backend(required=False, operation=None):
    """Resolve the shared journal through its real public contract.

    With ``required=True``, missing modules and missing/invalid journal
    interfaces raise :class:`JournalUnavailableError` instead of silently
    degrading to a no-op.
    """
    mod = _journal_module()
    if mod is None:
        if required:
            raise JournalUnavailableError(
                f"shared.operation_journal is unavailable; protected operation "
                f"{operation or 'unknown'!r} was refused.")
        return None
    getter = getattr(mod, "get_journal", None)
    if callable(getter):
        try:
            backend = getter(JOURNAL_AGENT)
        except TypeError:
            backend = getter()
    else:
        backend = mod
    missing = [name for name in _JOURNAL_METHODS
               if not callable(getattr(backend, name, None))]
    if missing:
        if required:
            raise JournalUnavailableError(
                "shared.operation_journal does not implement the required "
                f"interface ({', '.join(missing)} missing); protected operation "
                f"{operation or 'unknown'!r} was refused.")
        return None
    return backend


def _is_duplicate_error(exc):
    mod = _journal_module()
    dup = getattr(mod, "DuplicateOperationError", None) if mod is not None else None
    if isinstance(dup, type) and isinstance(exc, dup):
        return True
    return type(exc).__name__ == "DuplicateOperationError"


def _is_persistence_error(exc):
    mod = _journal_module()
    cls = getattr(mod, "JournalPersistenceError", None) if mod is not None else None
    if isinstance(cls, type) and isinstance(exc, cls):
        return True
    return type(exc).__name__ in (
        "JournalPersistenceError", "DuplicateOperationError")


def journal_available():
    try:
        return _journal_backend(required=False) is not None
    except Exception:
        return False


def operation_kind(name):
    if name in READ_ONLY_TOOLS:
        return OPERATION_READ_ONLY
    if name in IDEMPOTENT_TOOLS:
        return OPERATION_IDEMPOTENT
    return OPERATION_NON_IDEMPOTENT


def canonical_arguments(args):
    return json.dumps(args or {}, sort_keys=True, separators=(",", ":"),
                      default=str)


def argument_digest(args):
    raw = canonical_arguments(args).encode("utf-8", "replace")
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def safe_arguments(args):
    """Small values stay readable; large code blobs become secure references."""
    out = {}
    for key, value in (args or {}).items():
        if isinstance(value, str) and len(value) > 200:
            out[key] = {
                "redacted": True,
                "chars": len(value),
                "sha256": hashlib.sha256(value.encode("utf-8", "replace")).hexdigest(),
            }
        else:
            out[key] = value
    return out


def result_is_error(result):
    """True when a tool's returned text says the operation did not happen."""
    text = str(result or "").strip()
    if not text:
        return False
    return text.splitlines()[0].strip().lower().startswith(_ERROR_HEADS)


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _new_operation_id():
    # Unique across restarts: the shared journal rejects a repeated operation_id.
    return f"{JOURNAL_AGENT}-{uuid.uuid4().hex}"


def _record(operation, args, kind, approval=None, detail=None):
    ctx = current_context()
    record = {
        "operation": operation,
        "operation_id": _new_operation_id(),
        "conversation_id": (ctx.conversation_id if ctx
                            else _BASE_STATE.get("conversation_id") or "none"),
        "turn_id": (ctx.turn_id if ctx else _BASE_STATE.get("turn_id") or "none"),
        "agent": JOURNAL_AGENT,
        "kind": kind,
        "arguments": safe_arguments(args),
        "argument_ref": argument_digest(args),
        "started_at": _now(),
    }
    if approval is not None:
        record["approval"] = dict(approval)
    if detail:
        record["detail"] = str(detail)[:500]
    return record


def _ledger():
    return _BASE_STATE if _STATE.get() is None else _STATE.get()


def _ledger_key(record):
    # The operation name is part of the key: the same bytes mean different
    # things to different tools.
    return f"{record['operation']}:{record['argument_ref']}"


# N5: the in-turn ledger stamps every completed key with how many successful
# state mutations had happened by then. When a later mutation completes, the
# counter moves past the stamp and the identical call becomes a legitimate
# repeat instead of a replay of an unchanged side effect.
_MUTATION_COUNTER = "__mutations__"
_MUTATION_STAMP = "__completed_after__"


def previously_completed(record):
    if record["kind"] == OPERATION_READ_ONLY:
        return False
    ledger = _ledger().setdefault("_operations", {})
    key = _ledger_key(record)
    value = ledger.get(key)
    if value == "outcome_unknown":
        # An uncertain side effect is never replayed, mutation or not.
        return True
    if value != "completed":
        return False
    # N5: a successful mutation after this key completed means the world
    # changed; the identical call may run again as a legitimate repeat.
    mutations = int(ledger.get(_MUTATION_COUNTER, 0))
    stamp = int(ledger.get(_MUTATION_STAMP + key, mutations))
    return mutations <= stamp


def turn_outcome(operation, args):
    """Return how this turn recorded an operation, or None when not run."""
    key = f"{operation}:{argument_digest(args)}"
    ledger = _ledger().get("_operations") or {}
    value = ledger.get(key)
    return value if isinstance(value, str) else None


def mark_blocked(operation, args, kind, outcome, approval=None, detail=None):
    """Record an operation that never reached execution (denied/cancelled).

    Protected operations fail closed when the shared journal is unavailable.
    """
    backend = _journal_backend(
        required=(kind != OPERATION_READ_ONLY), operation=operation)
    if backend is None:
        return
    text = f"{outcome}: {detail}" if detail else str(outcome)
    record = _record(operation, args, kind, approval=approval, detail=text)
    record["outcome"] = outcome
    record["finished_at"] = _now()
    try:
        handle = backend.begin(record)
    except Exception as exc:
        if _is_duplicate_error(exc):
            raise OperationBlocked(
                f"{operation} was refused by the operation journal: duplicate "
                "operation_id; the action was not executed.") from exc
        if kind != OPERATION_READ_ONLY:
            raise
        return
    if outcome == "completed":
        backend.complete(handle, record)
    else:
        backend.fail(handle, record)


def _uncertain(key):
    with _UNCERTAIN_LOCK:
        return key in _UNCERTAIN_KEYS


def _remember_uncertain(key):
    with _UNCERTAIN_LOCK:
        if len(_UNCERTAIN_KEYS) >= _UNCERTAIN_LIMIT:
            for stale in sorted(_UNCERTAIN_KEYS, key=_UNCERTAIN_KEYS.get)[:1]:
                _UNCERTAIN_KEYS.pop(stale, None)
        _UNCERTAIN_KEYS[key] = _timestamp()


def _timestamp():
    return datetime.now(timezone.utc).timestamp()


def clear_uncertain(operation=None):
    """Forget remembered uncertain keys (tests and an explicit human override)."""
    with _UNCERTAIN_LOCK:
        if operation is None:
            _UNCERTAIN_KEYS.clear()
            return
        for key in [k for k in _UNCERTAIN_KEYS if k.split(":", 1)[0] == operation]:
            _UNCERTAIN_KEYS.pop(key, None)


def uncertain_operation(record, required=False):
    """True when the operation must not be replayed.

    Two sources: this process remembers a key it could not confirm, and the
    shared journal reports an interrupted operation (started but never
    terminated, e.g. the process died mid-side-effect).
    """
    if record["kind"] != OPERATION_NON_IDEMPOTENT:
        return False
    if _uncertain(_ledger_key(record)):
        return True
    rows = unfinished_operations(required=required)
    for row in rows:
        if not isinstance(row, dict):
            continue
        outcome = str(row.get("outcome") or row.get("status") or "").lower()
        if outcome not in ("outcome_unknown", "unknown", "running", "started"):
            continue
        ref = row.get("argument_ref") or row.get("arguments_digest")
        if ref and ref == record["argument_ref"]:
            return True
    return False


class OperationBlocked(RuntimeError):
    """A duplicate or previously uncertain operation was refused."""


def _result_summary(result):
    text = "" if result is None else str(result)
    return {
        "chars": len(text),
        "sha256": hashlib.sha256(text.encode("utf-8", "replace")).hexdigest(),
        "first_line": (text.splitlines() or [""])[0][:160],
    }


def _record_terminal(backend, handle, method_name, record):
    """Write one terminal journal state using the shared public API."""
    fn = getattr(backend, method_name)
    fn(handle, record)


def run_operation(operation, args, fn, approval=None, result_is_error=None):
    """Persist, execute and finish one tool operation.

    ``fn`` is the real dispatch callable.  The started record is written
    *before* the side effect.  Protected operations fail closed when the
    journal is unavailable, cannot persist, or reports a duplicate id.
    Non-idempotent operations are never automatically replayed: an exact key
    that already completed or became uncertain in this turn is refused, and
    one that the shared journal reports as unknown/running is refused too.
    """
    kind = operation_kind(operation)
    record = _record(operation, args, kind, approval=approval)
    protected = kind != OPERATION_READ_ONLY

    if protected:
        if previously_completed(record):
            raise OperationBlocked(
                f"{operation} with these exact arguments already completed or "
                "has an uncertain outcome this turn; its side effect must not "
                "be repeated.")
        if uncertain_operation(record, required=True):
            raise OperationBlocked(
                f"{operation} has an outcome_unknown result in the recovery "
                "journal; inspect it with /recovery before retrying this "
                "side effect.")

    key = _ledger_key(record)
    if protected:
        with _ACTIVE_LOCK:
            duplicate = key in _ACTIVE_OPERATIONS
            if not duplicate:
                _ACTIVE_OPERATIONS.add(key)
        if duplicate:
            raise OperationBlocked(
                f"{operation} with these exact arguments is already running; "
                "the duplicate was not started.")

    try:
        backend = _journal_backend(required=protected, operation=operation)
        if backend is None:
            # Only read-only operations may run without the shared journal.
            return fn()

        handle = None
        try:
            handle = backend.begin(record)
        except Exception as exc:
            if _is_duplicate_error(exc):
                raise OperationBlocked(
                    f"{operation} was refused by the operation journal: "
                    "duplicate operation_id; the action was not executed."
                ) from exc
            if protected or not _is_persistence_error(exc):
                raise
            # Read-only operations are side-effect free and may proceed even
            # when the journal cannot persist a record.
            handle = None

        try:
            result = fn()
        except BaseException as exc:  # noqa: BLE001 - journal then re-raise
            uncertain = kind == OPERATION_NON_IDEMPOTENT
            if handle is not None:
                if uncertain:
                    # A cancellation or unexpected exception can happen after a
                    # partial side effect.  Never claim failure when uncertain,
                    # and remember it here in case the terminal write also fails.
                    _remember_uncertain(key)
                    done = dict(record, outcome="outcome_unknown",
                                detail=f"{type(exc).__name__}: {exc}",
                                finished_at=_now())
                    _record_terminal(backend, handle, "outcome_unknown", done)
                else:
                    done = dict(record, outcome="failed",
                                detail=f"{type(exc).__name__}: {exc}",
                                finished_at=_now())
                    _record_terminal(backend, handle, "fail", done)
            if protected:
                ledger = _ledger().setdefault("_operations", {})
                ledger[key] = "outcome_unknown" if uncertain else "failed"
            raise
        else:
            failed = bool(result_is_error and result_is_error(result))
            if failed:
                outcome = "failed"
            elif result is None or not str(result).strip():
                outcome = ("outcome_unknown" if kind == OPERATION_NON_IDEMPOTENT
                           else "failed")
            else:
                outcome = "completed"
            if handle is not None:
                done = dict(record, outcome=outcome,
                            result=_result_summary(result),
                            finished_at=_now())
                if outcome == "completed":
                    _record_terminal(backend, handle, "complete", done)
                elif outcome == "outcome_unknown":
                    _remember_uncertain(key)
                    _record_terminal(backend, handle, "outcome_unknown", done)
                else:
                    _record_terminal(backend, handle, "fail", done)
            if protected:
                ledger = _ledger().setdefault("_operations", {})
                ledger[key] = outcome
                if outcome == "completed":
                    # N5: every successful mutation advances the world; keys
                    # completed before it may legitimately run again.
                    mutations = int(ledger.get(_MUTATION_COUNTER, 0)) + 1
                    ledger[_MUTATION_COUNTER] = mutations
                    ledger[_MUTATION_STAMP + key] = mutations
            return result
    finally:
        if protected:
            with _ACTIVE_LOCK:
                _ACTIVE_OPERATIONS.discard(key)


def unfinished_operations(required=False):
    backend = _journal_backend(required=required, operation="recovery")
    if backend is None:
        return []
    rows = backend.unfinished(agent=JOURNAL_AGENT)
    return list(rows)


def recovery_info():
    """Recovery view PARTH exposes to the person (never an automatic replay)."""
    available = journal_available()
    rows = []
    error = None
    if available:
        try:
            rows = unfinished_operations(required=True)
        except Exception as exc:  # report read failures explicitly, never replay
            error = f"{type(exc).__name__}: {exc}"
    unknown = [r for r in rows if isinstance(r, dict)
               and str(r.get("outcome") or r.get("status") or "").lower()
               in ("outcome_unknown", "unknown")]
    with _UNCERTAIN_LOCK:
        uncertain = sorted(_UNCERTAIN_KEYS)
    if not available:
        message = ("No shared operation journal is installed; recovery is "
                   "unavailable and protected operations are refused.")
    elif error:
        message = f"Operation journal recovery failed: {error}"
    elif rows or uncertain:
        message = (f"{len(rows)} unfinished operation(s), {len(unknown)} with an "
                   f"outcome_unknown side effect, {len(uncertain)} uncertain in "
                   "this process. Inspect them before retrying.")
    else:
        message = "No unfinished operations."
    return {
        "journal_available": available,
        "unfinished": rows,
        "outcome_unknown": unknown,
        "uncertain_this_process": uncertain,
        "error": error,
        "message": message,
    }


__all__ = [
    "AGENT_ID",
    "JOURNAL_AGENT",
    "ContextState",
    "JournalUnavailableError",
    "OperationBlocked",
    "bind_context",
    "clear_uncertain",
    "context_snapshot",
    "current",
    "current_context",
    "in_turn",
    "install_state",
    "journal_available",
    "mark_blocked",
    "mark_state_reseeded",
    "new_conversation_id",
    "new_turn_id",
    "operation_kind",
    "recovery_info",
    "result_is_error",
    "run_in_context",
    "run_operation",
    "turn_outcome",
    "turn_scope",
    "uncertain_operation",
    "unfinished_operations",
]
