"""NALA-side reliability integration.

This is the only module where NALA connects to the shared reliability
infrastructure coordinated by Nemotron:

* ``shared.runtime_context`` owns turn/conversation identity and thread
  propagation (``RuntimeContext`` with ``agent_id``, ``conversation_id``,
  ``turn_id`` and a per-turn ``data`` dict).
* ``shared.operation_journal`` owns operation persistence and recovery.

NALA uses the real ``shared.operation_journal.get_journal("nala")`` API:

    ``begin(record) -> handle``
    ``complete(handle, record)``
    ``fail(handle, record)``
    ``outcome_unknown(handle, record)``
    ``unfinished(agent="nala") -> list[record]``

Record fields written before execution: ``operation``, ``operation_id``,
``conversation_id``, ``turn_id``, ``agent``, ``kind`` (read_only / idempotent /
non_idempotent), canonical ``arguments`` (large blobs redacted to a digest),
``argument_ref`` (sha256 of the full canonical arguments), ``approval``
(required/state/identity) and ``started_at``.  Terminal records add
``outcome`` (completed / failed / outcome_unknown / denied / cancelled),
``result`` summary or ``detail`` and ``finished_at``.

Protected (non read-only) operations are fail-closed: if the shared journal is
unavailable, cannot persist the started record, or rejects the operation id as
a duplicate, the side effect is never executed.  Read-only operations remain
side-effect free and may proceed without a journal record when persistence is
unavailable, as allowed by the shared journal contract.  NALA never writes its
own competing journal file or silently swallows journal persistence errors.

Turn mutable state lives inside the shared ``RuntimeContext.data["nala_state"]``
dict.  Each turn gets a deep copy, so concurrent turns cannot overwrite each
other's guard/taint counters, logs or task bookkeeping.  A single sequential
turn commits its state back when it finishes; overlapping turns do not.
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

import process_runner

# Shared runtime-context identity.  The guard uses the lowercase agent name;
# the shared runtime context convention is uppercase (PARTH / NALA).
AGENT_ID = "NALA"
JOURNAL_AGENT = "nala"
_KNOWN_AGENTS = {"NALA", "nala"}

# Tool semantics.  Only operations in the first set are side-effect free.
READ_ONLY_TOOLS = frozenset({
    "read_file", "read_symbol", "search_code", "outline", "ask_file",
    "project_map", "symbol", "find_files", "find_definition",
    "find_references", "system_info", "web_search", "read_webpage",
})
IDEMPOTENT_TOOLS = frozenset({
    "run_tests", "typecheck", "plan_set", "plan_done", "note",
})
# Everything else is treated as non-idempotent, including every edit tool and
# run_command.  Conservative on purpose: replaying a side effect is worse than
# asking the person to repeat a harmless one.

OPERATION_READ_ONLY = "read_only"
OPERATION_IDEMPOTENT = "idempotent"
OPERATION_NON_IDEMPOTENT = "non_idempotent"

_BASE_STATE: dict = {}
_STATE: contextvars.ContextVar[dict | None] = contextvars.ContextVar(
    "nala_state", default=None)
_LOCAL_CONTEXT: contextvars.ContextVar[object | None] = contextvars.ContextVar(
    "nala_local_context", default=None)

_ACTIVE_LOCK = threading.Lock()
_ACTIVE_TURNS = 0
_CONCURRENT_BATCH = False
_TURN_IDS = itertools.count(1)

# Canonical operation keys currently executing in this process.  This is not a
# journal: it is an in-flight duplicate guard.  Persistence belongs to
# shared.operation_journal.
_ACTIVE_OPERATIONS: set[str] = set()


class ContextState(MutableMapping):
    """Dict-like state whose contents belong to the current turn context."""

    def __init__(self, defaults=None):
        _BASE_STATE.clear()
        _BASE_STATE.update(defaults or {})

    def _data(self):
        ctx = _shared_nala_context()
        if ctx is not None:
            state = ctx.data.get("nala_state")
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
    """Create the proxy NALA exposes as ``state`` and seed the committed state."""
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


def _shared_nala_context():
    """Return the active shared context only when it belongs to NALA."""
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
    """Return the active NALA context, never a PARTH context."""
    ctx = _shared_nala_context()
    if ctx is not None:
        return ctx
    local = _LOCAL_CONTEXT.get()
    if local is not None and getattr(local, "agent_id", None) in _KNOWN_AGENTS:
        return local
    return None


def in_turn():
    return current_context() is not None


def new_turn_id():
    return f"{AGENT_ID}:{next(_TURN_IDS)}"


def new_conversation_id():
    return f"{JOURNAL_AGENT}-{uuid.uuid4().hex[:12]}"


@contextlib.contextmanager
def turn_scope(agent=AGENT_ID, conversation_id=None, turn_id=None, metadata=None):
    """One isolated NALA turn using Nemotron's shared runtime context.

    The working state is a deep copy of the committed state stored in the
    shared ``RuntimeContext.data``.  When the turn is the only one running its
    state is committed back on exit (success, exception or cancellation);
    overlapping turns deliberately do not commit back, so no turn can overwrite
    another's guard or task state.
    """
    global _ACTIVE_TURNS, _CONCURRENT_BATCH
    if agent not in _KNOWN_AGENTS:
        raise ValueError("NALA reliability can only open NALA turns")

    parent_ctx = current_context()
    source = _BASE_STATE
    if parent_ctx is not None and isinstance(parent_ctx.data.get("nala_state"), dict):
        source = parent_ctx.data["nala_state"]
    if conversation_id is None:
        conversation_id = (parent_ctx.conversation_id if parent_ctx
                           else _BASE_STATE.get("conversation_id")
                           or new_conversation_id())
    working = copy.deepcopy(source)
    working["conversation_id"] = conversation_id
    working["agent"] = JOURNAL_AGENT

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
            ctx.data["nala_state"] = working
            ctx.data["metadata"] = metadata or {}
            working["turn_id"] = ctx.turn_id
            working["conversation_id"] = ctx.conversation_id
            shared_cm = mod.runtime_context(ctx)
            shared_cm.__enter__()
        else:
            tid = turn_id or new_turn_id()
            ctx = _LocalContext(AGENT_ID, conversation_id, tid)
            ctx.data["nala_state"] = working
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
        if commit:
            _BASE_STATE.clear()
            _BASE_STATE.update(working)


def context_snapshot():
    """Copy the current contextvars for handing to an async task."""
    return contextvars.copy_context()


def run_in_context(func, *args, **kwargs):
    """Run ``func`` in a worker thread with the caller's NALA context.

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


# --------------------------------------------------------------- journal glue
class JournalUnavailableError(RuntimeError):
    """Protected operation refused because the shared journal is unavailable."""


_JOURNAL_METHODS = ("begin", "complete", "fail", "outcome_unknown", "unfinished")


def _journal_module():
    """Return the shared journal module/object, or None when it is absent."""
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


def journal_available():
    try:
        return _journal_backend(required=False) is not None
    except Exception:
        return False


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


def _new_operation_id():
    # Unique across restarts: the shared journal rejects a repeated operation_id.
    return f"{JOURNAL_AGENT}-{uuid.uuid4().hex}"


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


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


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
    return record["argument_ref"]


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
    key = argument_digest(args)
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
    record = _record(operation, args, kind, approval=approval, detail=detail)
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


def uncertain_operation(record, required=False):
    """True when the shared journal already has this key in an unknown state."""
    if record["kind"] != OPERATION_NON_IDEMPOTENT:
        return False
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


def run_operation(operation, args, fn, approval=None, result_is_error=None,
                  cancel_event=None, force_event=None):
    """Persist, execute and finish one tool operation.

    ``fn`` is the real dispatch callable, invoked inside
    ``process_runner.command_scope`` so subprocess tools such as
    ``run_command`` receive operation cancellation/forced-termination controls
    on the real execution path.  The started record is written *before* the
    side effect.  Protected operations fail closed when the journal is
    unavailable, cannot persist, or reports a duplicate id.  Non-idempotent
    operations are not automatically replayed by NALA: an exact key that
    already completed or became uncertain in this turn is refused, and one
    that the shared journal reports as unknown/running is refused too.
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
            with process_runner.command_scope(
                    cancel_event=cancel_event, force_event=force_event):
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
            with process_runner.command_scope(
                    cancel_event=cancel_event, force_event=force_event):
                result = fn()
        except BaseException as exc:  # noqa: BLE001 - journal then re-raise
            uncertain = kind == OPERATION_NON_IDEMPOTENT
            if handle is not None:
                if uncertain:
                    # A cancellation or unexpected exception can happen after a
                    # partial side effect.  Never claim failure when uncertain.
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
    """Recovery view NALA exposes to the person (never an automatic replay)."""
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
    if not available:
        message = ("No shared operation journal is installed; recovery is "
                   "unavailable and protected operations are refused.")
    elif error:
        message = f"Operation journal recovery failed: {error}"
    elif rows:
        message = (f"{len(rows)} unfinished operation(s), {len(unknown)} with an "
                   "outcome_unknown side effect. Inspect them before retrying.")
    else:
        message = "No unfinished operations."
    return {
        "journal_available": available,
        "unfinished": rows,
        "outcome_unknown": unknown,
        "error": error,
        "message": message,
    }
