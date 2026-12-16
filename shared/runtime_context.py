"""Shared runtime-context mechanism for PARTH and NALA.

Provides explicit per-turn, per-agent, per-conversation context that is safe
for concurrent execution (threads and asyncio tasks) and guarantees no
cross-agent mutable-state leakage.

Usage:

    from shared.runtime_context import (
        create_runtime_context,
        activate_runtime_context,
        get_runtime_context,
        propagate_to_thread,
        RuntimeContext,
    )

    ctx = create_runtime_context("PARTH", "conv-123", "turn-7")
    token = activate_runtime_context(ctx)
    try:
        c = get_runtime_context()   # returns ctx inside this thread/task
        c.data["key"] = value         # mutable, isolated to this turn
    finally:
        _current.reset(token)         # context no longer active

Context-manager form:

    from shared.runtime_context import runtime_context

    with runtime_context(ctx):
        assert get_runtime_context() is ctx
"""

from __future__ import annotations

import contextvars
import copy
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional


@dataclass
class RuntimeContext:
    """Explicit identity and mutable turn-local state.

    Attributes are fixed at creation; ``data`` is a fresh dict that callers
    may mutate freely without affecting any other turn or agent.

    ``child()`` returns a new context sharing the same agent/conversation
    identity but with a deep-copied data dict, so nested mutable values
    (lists, dicts) cannot leak between parent and child contexts.
    """

    agent_id: str
    conversation_id: str
    turn_id: str
    data: dict[str, Any] = field(default_factory=dict)
    created_at: float = field(default_factory=time.time)

    def child(self, **overrides: Any) -> "RuntimeContext":
        """Return a copy with selected fields replaced and isolated data.

        The child's ``data`` is a deep copy of the parent's data, so mutations
        to nested structures in the child never affect the parent (and vice
        versa).
        """
        return RuntimeContext(
            agent_id=overrides.get("agent_id", self.agent_id),
            conversation_id=overrides.get("conversation_id", self.conversation_id),
            turn_id=overrides.get("turn_id", self.turn_id),
            data=copy.deepcopy(self.data),
        )


# One context var per process. contextvars propagates correctly to asyncio
# tasks spawned from the current task, but NOT to brand-new threads or
# thread-pool workers. Use propagate_to_thread when crossing thread boundaries.
_current: contextvars.ContextVar[Optional[RuntimeContext]] = contextvars.ContextVar(
    "yukteva_runtime_context", default=None
)

# Per-process counter for generating unique turn ids within an agent.
_counter_lock = threading.Lock()
_counter = 0


def _next_counter() -> int:
    global _counter
    with _counter_lock:
        _counter += 1
        return _counter


def create_runtime_context(agent_id: str, conversation_id: str,
                           turn_id: Optional[str] = None) -> RuntimeContext:
    """Create a fresh, independent runtime context.

    Parameters
    ----------
    agent_id : str
        Explicit agent identity (e.g. "PARTH" or "NALA").
    conversation_id : str
        Conversation identifier; all turns in one chat share this.
    turn_id : str, optional
        Turn identifier. Generated as "{agent_id}:{counter}" if omitted.

    Returns
    -------
    RuntimeContext
        A new context with an empty mutable ``data`` dict. The context is
        not activated; call activate_runtime_context to make it current.
    """
    if not agent_id or not isinstance(agent_id, str):
        raise ValueError("agent_id must be a non-empty string")
    if not conversation_id or not isinstance(conversation_id, str):
        raise ValueError("conversation_id must be a non-empty string")
    if turn_id is None:
        turn_id = f"{agent_id}:{_next_counter()}"
    return RuntimeContext(
        agent_id=agent_id,
        conversation_id=conversation_id,
        turn_id=turn_id,
    )


def activate_runtime_context(context: RuntimeContext) -> contextvars.Token:
    """Make ``context`` the current runtime context for this thread/task.

    Returns a token that must be passed to ``_current.reset(token)`` (or used
    as a context-manager exit via :class:`runtime_context`) to deactivate.
    Safe to call re-entrantly: each activation shadows the previous one and the
    token restores it.

    Example::

        token = activate_runtime_context(ctx)
        try:
            do_work()
        finally:
            _current.reset(token)
    """
    return _current.set(context)


def get_runtime_context() -> Optional[RuntimeContext]:
    """Return the currently active runtime context, or ``None`` if none."""
    return _current.get()


class runtime_context:
    """Context-manager form of activate_runtime_context.

    Usage::

        with runtime_context(ctx):
            assert get_runtime_context() is ctx
    """

    def __init__(self, context: RuntimeContext) -> None:
        self._context = context
        self._token: Optional[contextvars.Token] = None

    def __enter__(self) -> RuntimeContext:
        self._token = activate_runtime_context(self._context)
        return self._context

    def __exit__(self, *exc: object) -> None:
        if self._token is not None:
            _current.reset(self._token)
            self._token = None


def propagate_to_thread(context: RuntimeContext,
                        target: Callable[[], Any]) -> Any:
    """Run ``target`` in a new thread with ``context`` propagated to it.

    Because ``contextvars`` does not automatically cross ``threading.Thread``
    boundaries, this helper captures the active context (or ``context`` if
    supplied) and reinstalls it inside the worker thread before calling
    ``target``. The context is restored to its previous activation when the
    thread exits.

    Parameters
    ----------
    context : RuntimeContext
        The context to activate inside the worker thread.
    target : callable
        No-argument function to run in the worker thread.

    Returns
    -------
    Any
        The return value of ``target``.
    """
    result: list[Any] = []
    error: list[BaseException] = []

    def _runner() -> None:
        try:
            token = activate_runtime_context(context)
            try:
                result.append(target())
            finally:
                _current.reset(token)
        except BaseException as exc:  # noqa: BLE001 - surface thread errors
            error.append(exc)

    thread = threading.Thread(target=_runner, daemon=True)
    thread.start()
    thread.join()
    if error:
        raise error[0]
    return result[0] if result else None


__all__ = [
    "RuntimeContext",
    "create_runtime_context",
    "activate_runtime_context",
    "get_runtime_context",
    "runtime_context",
    "propagate_to_thread",
]
