"""NALA-side reliability integration.

This is the only module where NALA connects to the shared reliability
infrastructure coordinated by Nemotron:

* ``shared.runtime_context`` owns turn/conversation identity and thread
  propagation (``RuntimeContext`` with ``agent_id``, ``conversation_id``,
  ``turn_id`` and a per-turn ``data`` dict).
* ``shared.operation_journal`` owns operation persistence and recovery.

The shared operation journal is not present in this checkout yet.  NALA talks
to this contract dynamically and degrades cleanly while it is missing:

``shared.operation_journal``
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
``result`` summary or ``detail`` and ``finished_at``.  NALA never writes its
own journal file or invents a persistence format; when the shared journal is
absent journal calls are no-ops and ``journal_available()`` is false.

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
_OPERATION_IDS = itertools.count(1)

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
def journal_available():
    return _optional_module("shared.operation_journal") is not None


def _journal():
    mod = _optional_module("shared.operation_journal")
    if mod is None:
        return None
    getter = getattr(mod, "get_journal", None)
    if getter is not None:
        try:
            return getter(JOURNAL_AGENT)
        except TypeError:
            try:
                return getter()
            except Exception:
                return None
        except Exception:
            return None
    return mod


def _journal_call(name, *args, **kwargs):
    backend = _journal()
    if backend is None:
        return None
    fn = getattr(backend, name, None)
    if fn is None:
        return None
    try:
        return fn(*args, **kwargs)
    except TypeError:
        # Tolerate keyword-based implementations of the same contract.
        try:
            return fn(**kwargs)
        except Exception:
            return None
    except Exception:
        return None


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
        "operation_id": f"{JOURNAL_AGENT}-{next(_OPERATION_IDS)}",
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


def previously_completed(record):
    if record["kind"] == OPERATION_READ_ONLY:
        return False
    ledger = _ledger().setdefault("_operations", {})
    return ledger.get(_ledger_key(record)) == "completed"


def mark_blocked(operation, args, kind, outcome, approval=None, detail=None):
    """Record an operation that never reached execution (denied/cancelled)."""
    if not journal_available():
        return
    record = _record(operation, args, kind, approval=approval, detail=detail)
    record["outcome"] = outcome
    record["finished_at"] = _now()
    handle = _journal_call("begin", record)
    _journal_call("fail" if outcome != "completed" else "complete", handle, record)


def uncertain_operation(record):
    """True when the shared journal already has this key in an unknown state."""
    if record["kind"] != OPERATION_NON_IDEMPOTENT:
        return False
    rows = unfinished_operations()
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


def run_operation(operation, args, fn, approval=None, result_is_error=None):
    """Persist, execute and finish one tool operation.

    ``fn`` is the real dispatch callable.  The record is written *before* the
    side effect.  Non-idempotent operations are never automatically replayed:
    an exact key that completed in this turn is refused, and one that the
    shared journal reports as unknown/running is refused too.
    """
    kind = operation_kind(operation)
    record = _record(operation, args, kind, approval=approval)

    if kind != OPERATION_READ_ONLY and previously_completed(record):
        raise OperationBlocked(
            f"{operation} with these exact arguments already completed this turn; "
            "its side effect must not be repeated.")
    if uncertain_operation(record):
        raise OperationBlocked(
            f"{operation} has an outcome_unknown result in the recovery journal; "
            "inspect it with /recovery before retrying this side effect.")

    key = _ledger_key(record)
    if kind != OPERATION_READ_ONLY:
        with _ACTIVE_LOCK:
            duplicate = key in _ACTIVE_OPERATIONS
            if not duplicate:
                _ACTIVE_OPERATIONS.add(key)
        if duplicate:
            raise OperationBlocked(
                f"{operation} with these exact arguments is already running; "
                "the duplicate was not started.")

    handle = _journal_call("begin", record)
    try:
        result = fn()
    except BaseException as exc:  # noqa: BLE001 - journal then re-raise
        if kind == OPERATION_NON_IDEMPOTENT:
            # A cancellation or unexpected exception can happen after a partial
            # side effect.  Never claim failure when the outcome is unknown.
            done = dict(record, outcome="outcome_unknown",
                        detail=f"{type(exc).__name__}: {exc}",
                        finished_at=_now())
            _journal_call("outcome_unknown", handle, done)
        else:
            done = dict(record, outcome="failed",
                        detail=f"{type(exc).__name__}: {exc}",
                        finished_at=_now())
            _journal_call("fail", handle, done)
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
        done = dict(record, outcome=outcome, result=_result_summary(result),
                    finished_at=_now())
        if outcome == "completed":
            _journal_call("complete", handle, done)
        elif outcome == "outcome_unknown":
            _journal_call("outcome_unknown", handle, done)
        else:
            _journal_call("fail", handle, done)
        if kind != OPERATION_READ_ONLY:
            ledger = _ledger().setdefault("_operations", {})
            ledger[key] = outcome
        return result
    finally:
        if kind != OPERATION_READ_ONLY:
            with _ACTIVE_LOCK:
                _ACTIVE_OPERATIONS.discard(key)


def unfinished_operations():
    rows = _journal_call("unfinished", agent=JOURNAL_AGENT)
    if rows is None:
        rows = _journal_call("unfinished")
    if rows is None:
        return []
    try:
        return list(rows)
    except TypeError:
        return []


def recovery_info():
    """Recovery view NALA exposes to the person (never an automatic replay)."""
    available = journal_available()
    rows = unfinished_operations() if available else []
    unknown = [r for r in rows if isinstance(r, dict)
               and str(r.get("outcome") or r.get("status") or "").lower()
               in ("outcome_unknown", "unknown")]
    if not available:
        message = "No shared operation journal is installed; recovery is unavailable."
    elif rows:
        message = (f"{len(rows)} unfinished operation(s), {len(unknown)} with an "
                   "outcome_unknown side effect. Inspect them before retrying.")
    else:
        message = "No unfinished operations."
    return {
        "journal_available": available,
        "unfinished": rows,
        "outcome_unknown": unknown,
        "message": message,
    }
