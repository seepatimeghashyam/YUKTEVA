"""Phase 1B NALA reliability: context isolation, journal and recovery.

These tests drive the real NALA.call_tool/write_file/guard paths.  The shared
runtime context and operation journal are the only fakes, because Nemotron's
modules are not present in this checkout yet; the fakes enforce the exact
interface documented in NALA/reliability.py.
"""

import threading
from pathlib import Path

import pytest
import reliability

# --------------------------------------------------------------------------- #
# Runtime-state isolation
# --------------------------------------------------------------------------- #

def test_turn_context_is_nala_scoped_and_committed_after_single_turn(nala):
    from shared.runtime_context import get_runtime_context

    base_marker = nala.state.get("task")

    with reliability.turn_scope() as ctx:
        assert ctx.agent_id == "NALA"
        assert get_runtime_context() is ctx
        assert reliability.current_context() is ctx
        assert ctx.data["nala_state"] is nala.state._data()
        nala.state["task"] = "inside isolated turn"
        nala.state["tainted"] = True

    assert get_runtime_context() is None
    assert reliability.current_context() is None
    assert nala.state["task"] == "inside isolated turn"
    assert nala.state["tainted"] is True
    assert base_marker != "inside isolated turn"


def test_context_cleanup_runs_after_exception_and_cancellation(nala):
    with pytest.raises(RuntimeError):
        with reliability.turn_scope() as ctx:
            assert reliability.current_context() is ctx
            nala.state["task"] = "partial"
            raise RuntimeError("boom")

    assert reliability.current_context() is None
    assert reliability.in_turn() is False

    with pytest.raises(KeyboardInterrupt):
        with reliability.turn_scope() as ctx:
            assert reliability.current_context() is ctx
            raise KeyboardInterrupt

    assert reliability.current_context() is None
    assert reliability.in_turn() is False
    assert nala.state["task"] == "partial"


def test_concurrent_turns_do_not_overwrite_each_other_or_base(nala):
    nala.state["task"] = "base-task"
    barrier = threading.Barrier(2)
    observed = {}
    errors = []

    def worker(name):
        try:
            with reliability.turn_scope(conversation_id=f"conv-{name}") as ctx:
                nala.state["task"] = f"task-{name}"
                nala.state["turn_id"] = ctx.turn_id
                nala.state["tainted"] = (name == "a")
                barrier.wait(timeout=5)
                observed[name] = {
                    "ctx_agent": ctx.agent_id,
                    "ctx_conv": ctx.conversation_id,
                    "turn_id": ctx.turn_id,
                    "task": nala.state["task"],
                    "tainted": nala.state["tainted"],
                }
        except BaseException as exc:  # noqa: BLE001 - surfaced below
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(name,)) for name in ("a", "b")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    assert not errors
    assert observed["a"]["ctx_agent"] == "NALA"
    assert observed["b"]["ctx_agent"] == "NALA"
    assert observed["a"]["ctx_conv"] == "conv-a"
    assert observed["b"]["ctx_conv"] == "conv-b"
    assert observed["a"]["task"] == "task-a"
    assert observed["b"]["task"] == "task-b"
    assert observed["a"]["tainted"] is True
    assert observed["b"]["tainted"] is False
    # Concurrent turns must not commit one another's mutable state back.
    assert nala.state["task"] == "base-task"
    assert reliability.current_context() is None


def test_worker_thread_inherits_turn_context_and_state(nala):
    with reliability.turn_scope(conversation_id="conv-worker") as ctx:
        nala.state["task"] = "parent-turn"
        nala.state["untrusted"] = [{"source": "web", "turn": 1}]
        seen = {}

        def worker():
            seen["ctx"] = reliability.current_context()
            seen["task"] = nala.state["task"]
            seen["untrusted"] = list(nala.state["untrusted"])
            nala.state["task"] = "updated-in-worker"

        reliability.run_in_context(worker)
        assert seen["ctx"] is not None
        assert seen["ctx"].turn_id == ctx.turn_id
        assert seen["ctx"].conversation_id == "conv-worker"
        assert seen["task"] == "parent-turn"
        assert seen["untrusted"][0]["source"] == "web"
        assert nala.state["task"] == "updated-in-worker"

    assert reliability.current_context() is None
    assert nala.state["task"] == "updated-in-worker"


def test_a_parth_context_cannot_leak_into_nala_turns(nala):
    from shared.runtime_context import (
        create_runtime_context,
        get_runtime_context,
        runtime_context,
    )

    parth_ctx = create_runtime_context("PARTH", "parth-conv", "parth-turn-1")
    parth_ctx.data["untrusted"] = [{"source": "parth-only"}]
    parth_ctx.data["nala_state"] = {"task": "should never be read"}

    with runtime_context(parth_ctx):
        assert get_runtime_context() is parth_ctx
        assert reliability.current_context() is None  # PARTH is not NALA
        assert nala.state.get("task") != "should never be read"

        with reliability.turn_scope() as ctx:
            assert ctx.agent_id == "NALA"
            assert get_runtime_context() is ctx
            assert reliability.current_context() is ctx
            # NALA's state is its own dict, not PARTH's data.
            assert nala.state.get("untrusted") == []
            assert nala.state.get("task") != "should never be read"
            nala.state["untrusted"] = [{"source": "nala-only"}]

        # The PARTH context is restored untouched and NALA is no longer active.
        assert get_runtime_context() is parth_ctx
        assert reliability.current_context() is None
        assert parth_ctx.data["untrusted"] == [{"source": "parth-only"}]

    assert get_runtime_context() is None


def test_run_turn_wrapper_opens_and_closes_turn_context(nala, monkeypatch):
    seen = {}

    def fake_run_turn(user_text, messages):
        ctx = reliability.current_context()
        seen["ctx"] = ctx
        seen["agent"] = ctx.agent_id if ctx else None
        seen["conv"] = ctx.conversation_id if ctx else None
        seen["task"] = nala.state.get("task")
        nala.state["task"] = "wrapped-turn"
        return "done"

    monkeypatch.setattr(nala, "_run_turn", fake_run_turn)
    assert nala.run_turn("hello", [], conversation_id="conv-wrap") == "done"
    assert seen["agent"] == "NALA"
    assert seen["conv"] == "conv-wrap"
    assert seen["ctx"] is not None
    assert reliability.current_context() is None
    assert nala.state["task"] == "wrapped-turn"


# --------------------------------------------------------------------------- #
# Tool lifecycle + journal integration
# --------------------------------------------------------------------------- #

def test_real_write_tool_is_journaled_before_and_after_execution(nala, journal, tmp_path):
    file_visible_at_begin = {}

    real_begin = journal.begin

    def begin(record):
        file_visible_at_begin["exists"] = (tmp_path / "made.txt").exists()
        file_visible_at_begin["record"] = record
        return real_begin(record)

    journal.begin = begin

    with reliability.turn_scope(conversation_id="conv-write") as ctx:
        result = nala.call_tool("write_file", {"path": "made.txt", "content": "hello\n"})

    assert result.startswith("OK"), result
    assert (tmp_path / "made.txt").read_text(encoding="utf-8") == "hello\n"
    assert file_visible_at_begin["exists"] is False
    assert journal.outcomes() == ["begin", "complete"]
    begin_record = journal.record_for("begin")[0]
    assert begin_record["operation"] == "write_file"
    assert begin_record["conversation_id"] == "conv-write"
    assert begin_record["turn_id"] == ctx.turn_id
    assert begin_record["agent"] == "nala"
    assert begin_record["kind"] == "non_idempotent"
    assert begin_record["argument_ref"].startswith("sha256:")
    assert begin_record["arguments"]["path"] == "made.txt"
    done = journal.record_for("complete")[0]
    assert done["outcome"] == "completed"
    assert done["result"]["chars"] > 0


def test_read_only_tool_is_classified_read_only(nala, journal, tmp_path):
    (tmp_path / "r.txt").write_text("data\n", encoding="utf-8")
    with reliability.turn_scope():
        out = nala.call_tool("read_file", {"path": "r.txt"})
    assert "data" in out
    begin_record = journal.record_for("begin")[0]
    assert begin_record["kind"] == "read_only"
    assert journal.outcomes() == ["begin", "complete"]


def test_idempotent_tool_is_classified_and_failure_is_recorded(nala, journal, monkeypatch):
    def fake_run_tests():
        return "ERROR: CHECK FAILED"

    monkeypatch.setattr(nala, "run_tests", fake_run_tests)
    with reliability.turn_scope():
        out = nala.call_tool("run_tests", {})

    assert "CHECK FAILED" in out
    begin_record = journal.record_for("begin")[0]
    assert begin_record["kind"] == "idempotent"
    assert journal.outcomes() == ["begin", "fail"]
    assert journal.record_for("fail")[0]["outcome"] == "failed"


def test_large_arguments_use_a_secure_reference_in_journal(nala, journal, tmp_path):
    content = "A" * 500
    with reliability.turn_scope():
        out = nala.call_tool("write_file", {"path": "big.txt", "content": content})
    assert out.startswith("OK")
    begin_record = journal.record_for("begin")[0]
    assert begin_record["arguments"]["content"]["redacted"] is True
    assert begin_record["arguments"]["content"]["chars"] == 500
    assert begin_record["argument_ref"] == reliability.argument_digest(
        {"path": "big.txt", "content": content})


def test_approval_denied_by_guard_is_journaled_and_never_executes(nala, journal):
    target = str(Path.home() / ".ssh" / "id_rsa")
    with reliability.turn_scope():
        out = nala.call_tool("read_file", {"path": target})
    assert out.startswith("ERROR: denied")
    assert journal.outcomes() == ["begin", "fail"]
    record = journal.record_for("begin")[0]
    assert record["approval"]["state"] == "denied"
    assert journal.record_for("fail")[0]["outcome"] == "denied"


def test_interactive_approval_cancel_is_journaled_and_command_not_run(
        nala, journal, monkeypatch):
    ran = []
    monkeypatch.setattr(nala, "ask_ok", lambda prompt, force=False: False)
    monkeypatch.setitem(nala.state, "confirm", True)
    monkeypatch.setattr(nala, "run_command", lambda *a, **k: ran.append(a) or "should not run")

    with reliability.turn_scope():
        out = nala.call_tool("run_command", {"command": "echo never"})

    assert out.startswith("Cancelled")
    assert ran == []
    begin_record = journal.record_for("begin")[0]
    assert begin_record["approval"]["required"] is True
    assert begin_record["approval"]["state"] == "cancelled"
    assert begin_record["approval"]["identity"] == "interactive"
    assert journal.outcomes() == ["begin", "fail"]
    assert journal.record_for("fail")[0]["outcome"] == "cancelled"


def test_interactive_approval_granted_is_recorded_before_execution(
        nala, journal, monkeypatch):
    calls = []
    monkeypatch.setattr(nala, "ask_ok", lambda prompt, force=False: True)
    monkeypatch.setitem(nala.state, "confirm", True)
    monkeypatch.setattr(nala, "run_command",
                        lambda command, timeout=None: calls.append(command) or "ok")

    with reliability.turn_scope():
        out = nala.call_tool("run_command", {"command": "echo allowed"})

    assert out == "ok"
    assert calls == ["echo allowed"]
    begin_record = journal.record_for("begin")[0]
    assert begin_record["approval"]["state"] == "approved"
    assert journal.outcomes() == ["begin", "complete"]


def test_headless_approval_identity_is_preserved(nala, journal, monkeypatch):
    ran = []
    monkeypatch.setitem(nala.state, "confirm", True)
    monkeypatch.setitem(nala.state, "headless", True)
    monkeypatch.setitem(nala.state, "auto_approve", True)
    monkeypatch.setattr(nala, "run_command",
                        lambda command, timeout=None: ran.append(command) or "ok")

    with reliability.turn_scope():
        out = nala.call_tool("run_command", {"command": "echo auto"})

    assert out == "ok"
    assert ran == ["echo auto"]
    begin_record = journal.record_for("begin")[0]
    assert begin_record["approval"]["state"] == "approved"
    assert begin_record["approval"]["identity"] == "headless-auto"


# --------------------------------------------------------------------------- #
# Duplicate prevention, failure / interruption, recovery
# --------------------------------------------------------------------------- #

def test_duplicate_side_effect_in_one_turn_is_refused(nala, journal, tmp_path):
    with reliability.turn_scope():
        first = nala.call_tool("write_file", {"path": "once.txt", "content": "one\n"})
        second = nala.call_tool("write_file", {"path": "once.txt", "content": "one\n"})

    assert first.startswith("OK")
    assert second.startswith("ERROR:") and "already completed" in second
    assert (tmp_path / "once.txt").read_text(encoding="utf-8") == "one\n"
    # The duplicate never reached the shared journal's begin.
    assert len(journal.record_for("begin")) == 1
    assert journal.outcomes() == ["begin", "complete"]


def test_same_tool_with_different_arguments_is_not_a_duplicate(nala, journal, tmp_path):
    with reliability.turn_scope():
        first = nala.call_tool("write_file", {"path": "a.txt", "content": "one\n"})
        second = nala.call_tool("write_file", {"path": "b.txt", "content": "two\n"})
    assert first.startswith("OK") and second.startswith("OK")
    assert len(journal.record_for("begin")) == 2


def test_concurrent_duplicate_side_effect_is_refused(nala, journal, tmp_path):
    started = threading.Event()
    release = threading.Event()
    original = nala.DISPATCH["write_file"]

    def slow_write(args):
        started.set()
        release.wait(timeout=5)
        return original(args)

    nala.DISPATCH["write_file"] = slow_write
    results = {}

    def first_call():
        with reliability.turn_scope(conversation_id="first"):
            results["first"] = nala.call_tool(
                "write_file", {"path": "same.txt", "content": "x\n"})

    def second_call():
        started.wait(timeout=5)
        with reliability.turn_scope(conversation_id="second"):
            results["second"] = nala.call_tool(
                "write_file", {"path": "same.txt", "content": "x\n"})
        release.set()

    t1 = threading.Thread(target=first_call)
    t2 = threading.Thread(target=second_call)
    try:
        t1.start()
        t2.start()
        t1.join(timeout=10)
        t2.join(timeout=10)
    finally:
        nala.DISPATCH["write_file"] = original

    assert results["first"].startswith("OK")
    assert results["second"].startswith("ERROR:") and "already running" in results["second"]
    assert len(journal.record_for("begin")) == 1


def test_tool_exception_records_unknown_outcome_for_side_effect(nala, journal, monkeypatch):
    def exploding(args):
        raise ValueError("disk exploded")

    monkeypatch.setitem(nala.DISPATCH, "write_file", exploding)
    with reliability.turn_scope():
        out = nala.call_tool("write_file", {"path": "x.txt", "content": "x"})

    assert out.startswith("ERROR: ValueError: disk exploded")
    assert journal.outcomes() == ["begin", "outcome_unknown"]
    assert journal.record_for("outcome_unknown")[0]["outcome"] == "outcome_unknown"


def test_reported_tool_failure_is_recorded_as_failed_not_unknown(nala, journal, monkeypatch):
    monkeypatch.setitem(nala.DISPATCH, "write_file", lambda args: "ERROR: edit rejected")

    with reliability.turn_scope():
        out = nala.call_tool("write_file", {"path": "x.txt", "content": "x"})

    assert out == "ERROR: edit rejected"
    assert journal.outcomes() == ["begin", "fail"]
    assert journal.record_for("fail")[0]["outcome"] == "failed"


def test_interrupted_non_idempotent_tool_records_outcome_unknown(
        nala, journal, monkeypatch, tmp_path):
    def interrupted(args):
        (tmp_path / "half.txt").write_text("partial\n", encoding="utf-8")
        raise KeyboardInterrupt

    monkeypatch.setitem(nala.DISPATCH, "write_file", interrupted)
    with pytest.raises(KeyboardInterrupt):
        with reliability.turn_scope():
            nala.call_tool("write_file", {"path": "half.txt", "content": "partial\n"})

    assert journal.outcomes() == ["begin", "outcome_unknown"]
    assert journal.record_for("outcome_unknown")[0]["outcome"] == "outcome_unknown"
    assert reliability.current_context() is None


def test_recovery_blocks_automatic_replay_of_outcome_unknown(nala, journal, tmp_path):
    args = {"path": "uncertain.txt", "content": "do not replay\n"}
    journal.unfinished_rows = [{
        "operation": "write_file",
        "agent": "nala",
        "kind": "non_idempotent",
        "argument_ref": reliability.argument_digest(args),
        "outcome": "outcome_unknown",
    }]

    with reliability.turn_scope():
        out = nala.call_tool("write_file", args)

    assert out.startswith("ERROR:") and "outcome_unknown" in out
    assert not (tmp_path / "uncertain.txt").exists()
    # Blocked before begin: no new operation record was created.
    assert journal.record_for("begin") == []
    info = nala.recovery_info()
    assert "outcome_unknown" in info or "unfinished" in info
    assert reliability.recovery_info()["outcome_unknown"]


def test_recovery_interface_exposes_unfinished_and_missing_journal(nala, journal):
    journal.unfinished_rows = [
        {"operation": "run_command", "kind": "non_idempotent",
         "turn_id": "nala-turn-1", "outcome": "outcome_unknown",
         "argument_ref": "sha256:abc"},
        {"operation": "write_file", "kind": "non_idempotent",
         "turn_id": "nala-turn-2", "outcome": "running",
         "argument_ref": "sha256:def"},
    ]
    info = reliability.recovery_info()
    assert info["journal_available"] is True
    assert len(info["unfinished"]) == 2
    assert len(info["outcome_unknown"]) == 1
    text = nala.recovery_info()
    assert "run_command" in text and "write_file" in text
    assert "outcome_unknown" in text

    # Without the shared journal, degradation is explicit and safe.
    import sys
    saved = sys.modules.pop("shared.operation_journal", None)
    import shared
    had_attr = hasattr(shared, "operation_journal")
    saved_attr = getattr(shared, "operation_journal", None)
    if had_attr:
        delattr(shared, "operation_journal")
    try:
        assert reliability.journal_available() is False
        offline = reliability.recovery_info()
        assert offline["journal_available"] is False
        assert "unavailable" in offline["message"]
    finally:
        if saved is not None:
            sys.modules["shared.operation_journal"] = saved
        if had_attr:
            shared.operation_journal = saved_attr


def test_guard_security_behavior_is_preserved_for_workspace_escape(nala, journal, tmp_path):
    outside = tmp_path.parent / "escape.txt"
    with reliability.turn_scope():
        out = nala.call_tool("write_file", {"path": str(outside), "content": "x"})
    assert out.startswith("ERROR: denied - target is outside the workspace")
    assert not outside.exists()
    assert journal.outcomes() == ["begin", "fail"]
    assert journal.record_for("fail")[0]["outcome"] == "denied"
