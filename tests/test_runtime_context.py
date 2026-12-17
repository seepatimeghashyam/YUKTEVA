"""Focused tests for the shared runtime-context mechanism.

Covered:
- activation and restoration, including nested activation
- asyncio task propagation
- thread propagation (supported via propagate_to_thread, unsupported raw)
- parent/child nested mutable-state isolation
- concurrent PARTH / NALA contexts
"""

from __future__ import annotations

import asyncio
import threading
from typing import Optional

import pytest

from shared.runtime_context import (
    RuntimeContext,
    activate_runtime_context,
    create_runtime_context,
    get_runtime_context,
    propagate_to_thread,
    runtime_context,
)

# --------------------------------------------------------------------------- #
# activation / restoration / nested
# --------------------------------------------------------------------------- #

def test_activation_and_restoration():
    ctx_a = create_runtime_context("PARTH", "conv-1", "turn-1")
    ctx_b = create_runtime_context("NALA", "conv-2", "turn-2")

    assert get_runtime_context() is None

    token_a = activate_runtime_context(ctx_a)
    try:
        assert get_runtime_context() is ctx_a
        token_b = activate_runtime_context(ctx_b)
        try:
            assert get_runtime_context() is ctx_b
        finally:
            from shared.runtime_context import _current
            _current.reset(token_b)
        assert get_runtime_context() is ctx_a
    finally:
        from shared.runtime_context import _current
        _current.reset(token_a)
    assert get_runtime_context() is None


def test_context_manager_form():
    ctx = create_runtime_context("PARTH", "conv-1", "turn-1")
    outer = get_runtime_context()

    with runtime_context(ctx):
        assert get_runtime_context() is ctx
        inner = create_runtime_context("NALA", "conv-2", "turn-2")
        with runtime_context(inner):
            assert get_runtime_context() is inner
        assert get_runtime_context() is ctx

    assert get_runtime_context() is outer


def test_no_context_leaks_after_exception():
    ctx = create_runtime_context("PARTH", "conv-1", "turn-1")
    token = activate_runtime_context(ctx)
    try:
        assert get_runtime_context() is ctx
        raise RuntimeError("boom")
    except RuntimeError:
        pass
    finally:
        from shared.runtime_context import _current
        _current.reset(token)
    assert get_runtime_context() is None


# --------------------------------------------------------------------------- #
# asyncio propagation
# --------------------------------------------------------------------------- #

async def _async_reader() -> Optional[RuntimeContext]:
    return get_runtime_context()


def test_async_task_propagation():
    ctx = create_runtime_context("NALA", "conv-async", "turn-async-1")
    token = activate_runtime_context(ctx)
    try:
        # direct await sees the context
        seen = asyncio.run(_async_reader())
        assert seen is ctx

        # a fresh asyncio task also sees it
        async def _runner() -> Optional[RuntimeContext]:
            task = asyncio.create_task(_async_reader())
            return await task

        seen_task = asyncio.run(_runner())
        assert seen_task is ctx
    finally:
        from shared.runtime_context import _current
        _current.reset(token)


def test_async_context_reset_after_task():
    ctx = create_runtime_context("PARTH", "conv-reset", "turn-reset")
    token = activate_runtime_context(ctx)
    try:
        asyncio.run(asyncio.sleep(0))
    finally:
        from shared.runtime_context import _current
        _current.reset(token)

    # after reset, a new task sees nothing
    seen = asyncio.run(_async_reader())
    assert seen is None


# --------------------------------------------------------------------------- #
# thread propagation
# --------------------------------------------------------------------------- #

def _thread_reader() -> Optional[RuntimeContext]:
    return get_runtime_context()


def test_raw_thread_does_not_propagate_without_helper():
    """A brand-new thread sees no context unless explicitly propagated."""
    ctx = create_runtime_context("PARTH", "conv-thread", "turn-thread")
    token = activate_runtime_context(ctx)
    try:
        result: list[Optional[RuntimeContext]] = []
        thread = threading.Thread(target=lambda: result.append(_thread_reader()))
        thread.start()
        thread.join()
        assert result[0] is None
    finally:
        from shared.runtime_context import _current
        _current.reset(token)


def test_propagate_to_thread_works():
    ctx = create_runtime_context("NALA", "conv-propagate", "turn-propagate")

    def worker() -> RuntimeContext:
        seen = get_runtime_context()
        assert seen is ctx
        # mutate inside the thread
        seen.data["from_thread"] = True
        return seen

    seen = propagate_to_thread(ctx, worker)
    assert seen is ctx
    assert ctx.data.get("from_thread") is True


def test_propagate_to_thread_restores_on_exit():
    outer = create_runtime_context("PARTH", "conv-outer", "turn-outer")
    inner = create_runtime_context("NALA", "conv-inner", "turn-inner")
    token = activate_runtime_context(outer)
    try:
        propagate_to_thread(inner, lambda: get_runtime_context())
        assert get_runtime_context() is outer
    finally:
        from shared.runtime_context import _current
        _current.reset(token)


# --------------------------------------------------------------------------- #
# parent / child nested mutable isolation
# --------------------------------------------------------------------------- #

def test_child_deep_copies_nested_mutable():
    parent = create_runtime_context("PARTH", "conv-child", "turn-parent")
    parent.data["nested"] = {"items": [1, 2, 3]}

    child = parent.child(turn_id="turn-child")
    assert child.agent_id == parent.agent_id
    assert child.conversation_id == parent.conversation_id
    assert child.turn_id == "turn-child"

    # mutate nested structure in child
    child.data["nested"]["items"].append(999)
    child.data["new_key"] = "child-only"

    assert parent.data["nested"]["items"] == [1, 2, 3], "parent nested must be unchanged"
    assert "new_key" not in parent.data, "parent must not see child-only key"


def test_child_shares_identity_not_data():
    parent = create_runtime_context("PARTH", "conv-iso", "turn-p")
    child = parent.child()

    assert child is not parent
    assert child.agent_id == parent.agent_id
    assert child.conversation_id == parent.conversation_id
    assert child.data is not parent.data
    child.data["x"] = 1
    assert "x" not in parent.data


# --------------------------------------------------------------------------- #
# concurrent PARTH / NALA contexts
# --------------------------------------------------------------------------- #

def test_concurrent_parth_and_nala_contexts():
    parth_ctx = create_runtime_context("PARTH", "conv-shared", "turn-p-1")
    nala_ctx = create_runtime_context("NALA", "conv-shared", "turn-n-1")

    token_p = activate_runtime_context(parth_ctx)
    try:
        assert get_runtime_context() is parth_ctx
        assert get_runtime_context().agent_id == "PARTH"

        token_n = activate_runtime_context(nala_ctx)
        try:
            assert get_runtime_context() is nala_ctx
            assert get_runtime_context().agent_id == "NALA"
        finally:
            from shared.runtime_context import _current
            _current.reset(token_n)
        assert get_runtime_context() is parth_ctx
    finally:
        from shared.runtime_context import _current
        _current.reset(token_p)


def test_generated_turn_ids_are_unique_per_agent():
    ids = set()
    for _ in range(50):
        ids.add(create_runtime_context("PARTH", "conv", None).turn_id)
        ids.add(create_runtime_context("NALA", "conv", None).turn_id)
    assert len(ids) == 100


def test_create_rejects_invalid_identity():
    with pytest.raises(ValueError):
        create_runtime_context("", "conv")
    with pytest.raises(ValueError):
        create_runtime_context("PARTH", "")
    with pytest.raises(ValueError):
        create_runtime_context(123, "conv")  # type: ignore[arg-type]
