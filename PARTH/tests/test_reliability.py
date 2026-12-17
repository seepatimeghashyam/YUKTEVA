"""PARTH Phase 1B reliability tests: turn-context isolation + operation journal.

These exercise the real PARTH execution paths (turn_scope, console_turn,
parth_ui.run_turn, call_tool, run_operation) against the real shared
runtime-context and durable operation journal.
"""

from __future__ import annotations

import asyncio
import json
import threading
import types

import pytest


# ------------------------------------------------------------------ helpers
def journal_rows(path):
    if not path.exists():
        return []
    return [json.loads(line) for line in
            path.read_text(encoding="utf-8").splitlines() if line.strip()]


class _Cancelled(BaseException):
    """Stands in for a cancellation that is not an Exception subclass."""


# ------------------------------------------------------------------ context
class TestTurnContext:
    def test_turn_carries_parth_identity_and_cleans_up(self, parth):
        R = parth.reliability
        assert R.current() is None
        with R.turn_scope(agent="parth", conversation_id="conv-1") as ctx:
            active = R.current()
            assert active is ctx
            assert active.agent_id == R.AGENT_ID
            assert active.conversation_id == "conv-1"
            assert active.turn_id
            assert parth.state["conversation_id"] == "conv-1"
            assert parth.state["turn_id"] == ctx.turn_id
            assert R.in_turn() is True
        assert R.current() is None
        assert R.in_turn() is False

    def test_turn_scope_refuses_foreign_agents(self, parth):
        with pytest.raises(ValueError):
            with parth.reliability.turn_scope(agent="nala"):
                pass

    def test_turn_does_not_adopt_a_nala_context(self, parth):
        from shared.runtime_context import create_runtime_context, runtime_context
        R = parth.reliability
        other = create_runtime_context("NALA", "nala-conv", "nala-turn")
        with runtime_context(other):
            assert R.current() is None
            assert R.in_turn() is False

    def test_working_state_is_isolated_until_commit(self, parth):
        R = parth.reliability
        with R.turn_scope(agent="parth", conversation_id="conv-a"):
            parth.state["untrusted"].append({"source": "web", "ref": "evil"})
            parth.state["tainted"] = True
            # The committed state does not see the turn's working copy yet.
            assert R._BASE_STATE.get("untrusted") == []
            assert R._BASE_STATE.get("tainted") is False
        # A solo turn commits its working state back when it finishes.
        assert {"source": "web", "ref": "evil"} in parth.state["untrusted"]
        assert parth.state["tainted"] is True

    def test_exception_unwinds_context_and_commits_solo_turn(self, parth):
        R = parth.reliability
        with pytest.raises(RuntimeError):
            with R.turn_scope(agent="parth", conversation_id="conv-x"):
                parth.state["tainted"] = True
                raise RuntimeError("boom")
        assert R.current() is None
        assert parth.state["tainted"] is True

    def test_cancellation_unwinds_context_and_commits_solo_turn(self, parth):
        R = parth.reliability
        with pytest.raises(_Cancelled):
            with R.turn_scope(agent="parth", conversation_id="conv-c"):
                parth.state["summary"] = "partial"
                raise _Cancelled()
        assert R.current() is None
        assert parth.state["summary"] == "partial"

    def test_reseed_during_turn_discards_stale_commit(self, parth):
        R = parth.reliability
        with R.turn_scope(agent="parth", conversation_id="conv-old"):
            parth.state["untrusted"].append({"source": "web", "ref": "stale"})
            R.mark_state_reseeded()  # the person switched chat mid-turn
        assert {"source": "web", "ref": "stale"} not in (parth.state.get("untrusted") or [])

    def test_concurrent_turns_do_not_overwrite_each_other(self, parth):
        R = parth.reliability
        barrier = threading.Barrier(2)
        seen = {}

        def run(name):
            with R.turn_scope(agent="parth", conversation_id=f"conv-{name}") as ctx:
                parth.state["marker"] = name
                barrier.wait(timeout=10)
                seen[name] = (parth.state["marker"], ctx.conversation_id,
                              R.current().turn_id, parth.state["turn_id"])
                barrier.wait(timeout=10)

        threads = [threading.Thread(target=run, args=(name,)) for name in ("A", "B")]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
        assert not any(t.is_alive() for t in threads)
        assert seen["A"][0] == "A" and seen["B"][0] == "B"
        assert seen["A"][1] == "conv-A" and seen["B"][1] == "conv-B"
        assert seen["A"][2] == seen["A"][3] and seen["B"][2] == seen["B"][3]
        assert seen["A"][2] != seen["B"][2]
        # Overlapping turns deliberately do not commit over each other.
        assert parth.state.get("marker") not in ("A", "B")
        assert R.current() is None

    def test_bind_context_carries_turn_into_later_thread(self, parth):
        R = parth.reliability
        box = {}
        with R.turn_scope(agent="parth", conversation_id="conv-b") as ctx:
            parth.state["marker"] = "from-turn"

            def worker():
                box["ctx"] = R.current()
                box["value"] = parth.state.get("marker")

            bound = R.bind_context(worker)
        # The turn has ended; the bound worker still runs inside its snapshot.
        thread = threading.Thread(target=bound)
        thread.start()
        thread.join(10)
        assert not thread.is_alive()
        assert box["ctx"] is not None
        assert box["ctx"].turn_id == ctx.turn_id
        assert box["value"] == "from-turn"

    def test_run_in_context_executes_in_worker_with_same_context(self, parth):
        R = parth.reliability
        with R.turn_scope(agent="parth", conversation_id="conv-r") as ctx:
            def work(tag):
                active = R.current()
                in_worker = threading.current_thread() is not threading.main_thread()
                return tag, (active.turn_id if active else None), in_worker

            tag, turn_id, in_worker = R.run_in_context(work, "x")
        assert tag == "x"
        assert turn_id == ctx.turn_id
        assert in_worker is True

    def test_context_snapshot_serves_async_task(self, parth):
        R = parth.reliability
        with R.turn_scope(agent="parth", conversation_id="conv-async") as ctx:
            snap = R.context_snapshot()

            async def work():
                await asyncio.sleep(0)
                active = R.current()
                return active.turn_id if active else None

            result = snap.run(lambda: asyncio.run(work()))
        assert result == ctx.turn_id


class TestTransportWrappers:
    def test_console_turn_runs_body_in_turn_context(self, parth, monkeypatch):
        R = parth.reliability
        seen = []

        def fake_console_turn(messages, user_text, image_name="", image_label=""):
            ctx = R.current()
            seen.append((user_text, ctx.agent_id if ctx else None,
                         ctx.conversation_id if ctx else None,
                         parth.state["turn_id"] if ctx else None))
            return messages + [{"role": "user", "content": user_text}]

        monkeypatch.setattr(parth, "_console_turn", fake_console_turn)
        parth._CONSOLE_CONVERSATION["id"] = None
        out = parth.console_turn([], "hello")
        assert out and out[-1]["content"] == "hello"
        assert seen[0][0] == "hello"
        assert seen[0][1] == R.AGENT_ID
        first_conv = seen[0][2]
        assert first_conv
        assert seen[0][3]
        assert R.current() is None
        # The next exchange in the same console session reuses the conversation.
        parth.console_turn([], "again")
        assert seen[1][2] == first_conv
        # /clear starts a fresh conversation.
        parth._CONSOLE_CONVERSATION["id"] = None
        parth.console_turn([], "fresh")
        assert seen[2][2] != first_conv

    def test_console_turn_cleans_up_when_body_raises(self, parth, monkeypatch):
        R = parth.reliability

        def broken(*args, **kwargs):
            raise RuntimeError("boom")

        monkeypatch.setattr(parth, "_console_turn", broken)
        with pytest.raises(RuntimeError):
            parth.console_turn([], "x")
        assert R.current() is None

    def test_ui_run_turn_uses_chat_id_as_conversation(self, parth, monkeypatch):
        import parth_ui as ui
        R = parth.reliability
        seen = {}

        def fake_run_turn(user_text, on_delta=None, on_status=None, image=None,
                          image_label="", is_cancelled=None):
            ctx = R.current()
            seen["agent"] = ctx.agent_id if ctx else None
            seen["conv"] = ctx.conversation_id if ctx else None
            seen["active"] = ctx is not None
            seen["is_cancelled"] = is_cancelled
            return "reply", []

        monkeypatch.setattr(ui, "_run_turn", fake_run_turn)
        monkeypatch.setitem(ui.STATE, "chat_id", "chat-42")
        token = lambda: True  # noqa: E731 - cancellation callback identity check
        reply, trace = ui.run_turn("hi", is_cancelled=token)
        assert reply == "reply" and trace == []
        assert seen == {"agent": R.AGENT_ID, "conv": "chat-42", "active": True,
                        "is_cancelled": token}
        assert R.current() is None

    def test_new_turn_resets_operation_ledger(self, parth):
        R = parth.reliability
        R.run_operation("write_file", {"path": "g.txt", "content": "7"}, lambda: "ok")
        assert parth.state["_operations"]
        with R.turn_scope(agent="parth"):
            parth.new_turn()
            assert parth.state["_operations"] == {}


# ------------------------------------------------------------- operation journal
class TestOperationJournal:
    def test_record_is_persisted_before_side_effect_and_completed(
            self, parth, isolated_shared_journal):
        R = parth.reliability
        seen = {}

        def side_effect():
            seen["rows"] = journal_rows(isolated_shared_journal)
            return "did the thing"

        out = R.run_operation(
            "write_file", {"path": "x.txt", "content": "hi"}, side_effect,
            approval={"required": False, "state": "auto", "identity": "test"})
        assert out == "did the thing"

        started_rows = [r for r in seen["rows"] if r.get("operation") == "write_file"]
        assert started_rows, "begin record must exist before the side effect runs"
        started = started_rows[0]
        assert started["status"] == "started"
        assert started["operation_id"]
        assert started["argument_ref"].startswith("sha256:")
        assert started["kind"] == R.OPERATION_NON_IDEMPOTENT
        assert started["agent"] == "parth"
        assert started["approval"]["state"] == "auto"

        completed = [r for r in journal_rows(isolated_shared_journal)
                     if r.get("status") == "completed"]
        assert completed
        assert completed[0]["operation_id"] == started["operation_id"]
        assert completed[0]["result"]["chars"] == len("did the thing")

    def test_completed_side_effect_is_not_repeated_in_same_turn(self, parth):
        R = parth.reliability
        calls = []

        def side_effect():
            calls.append(1)
            return "ok"

        assert R.run_operation("write_file", {"path": "a.txt", "content": "1"},
                               side_effect) == "ok"
        with pytest.raises(R.OperationBlocked):
            R.run_operation("write_file", {"path": "a.txt", "content": "1"}, side_effect)
        assert len(calls) == 1

    def test_read_only_operation_may_repeat(self, parth):
        R = parth.reliability
        calls = []

        def read():
            calls.append(1)
            return "listing"

        R.run_operation("list_files", {"path": "."}, read)
        R.run_operation("list_files", {"path": "."}, read)
        assert len(calls) == 2

    def test_exception_in_side_effect_is_outcome_unknown_and_not_replayed(
            self, parth, isolated_shared_journal):
        R = parth.reliability
        calls = []
        args = {"path": "b.txt", "content": "2"}

        def broken():
            calls.append(1)
            raise OSError("disk vanished")

        with pytest.raises(OSError):
            R.run_operation("write_file", args, broken)
        rows = journal_rows(isolated_shared_journal)
        unknown = [r for r in rows if r.get("status") == "outcome_unknown"]
        assert unknown
        assert unknown[0]["operation_id"] == rows[0]["operation_id"]
        assert "OSError" in unknown[0]["detail"]
        info = R.recovery_info()
        assert info["uncertain_this_process"]
        with pytest.raises(R.OperationBlocked):
            R.run_operation("write_file", args, broken)
        assert len(calls) == 1

    def test_empty_result_on_side_effect_is_outcome_unknown(
            self, parth, isolated_shared_journal):
        R = parth.reliability
        calls = []
        args = {"command": "maybe-succeeds"}

        def silent():
            calls.append(1)
            return "   "

        assert R.run_operation("run_command", args, silent) == "   "
        rows = journal_rows(isolated_shared_journal)
        assert [r for r in rows if r.get("status") == "outcome_unknown"]
        with pytest.raises(R.OperationBlocked):
            R.run_operation("run_command", args, silent)
        assert len(calls) == 1

    def test_error_result_is_journaled_as_failed(self, parth, isolated_shared_journal):
        R = parth.reliability
        out = R.run_operation("write_file", {"path": "i.txt", "content": "9"},
                              lambda: "tool error: nope",
                              result_is_error=R.result_is_error)
        assert out == "tool error: nope"
        rows = journal_rows(isolated_shared_journal)
        assert any(r.get("status") == "failed" for r in rows)
        assert not any(r.get("status") == "completed" for r in rows)

    def test_protected_operation_fails_closed_when_journal_cannot_persist(
            self, parth, monkeypatch):
        import shared.operation_journal as oj
        R = parth.reliability
        backend = oj.get_journal("parth")

        def boom(record):
            raise oj.JournalPersistenceError("disk full")

        monkeypatch.setattr(backend, "begin", boom)
        calls = []

        def side_effect():
            calls.append(1)
            return "written"

        with pytest.raises(oj.JournalPersistenceError):
            R.run_operation("write_file", {"path": "c.txt", "content": "3"}, side_effect)
        assert calls == []

    def test_read_only_operation_proceeds_when_journal_cannot_persist(
            self, parth, monkeypatch):
        import shared.operation_journal as oj
        R = parth.reliability
        backend = oj.get_journal("parth")

        def boom(record):
            raise oj.JournalPersistenceError("disk full")

        monkeypatch.setattr(backend, "begin", boom)
        assert R.run_operation("list_files", {"path": "."}, lambda: "names") == "names"

    def test_protected_operation_refused_when_journal_missing(self, parth, monkeypatch):
        R = parth.reliability
        monkeypatch.setattr(R, "_journal_module", lambda: None)
        calls = []

        def side_effect():
            calls.append(1)
            return "written"

        with pytest.raises(R.JournalUnavailableError):
            R.run_operation("write_file", {"path": "d.txt", "content": "4"}, side_effect)
        assert calls == []
        # Read-only operations are side-effect free and still allowed.
        assert R.run_operation("list_files", {"path": "."}, lambda: "names") == "names"
        assert R.journal_available() is False
        info = R.recovery_info()
        assert info["journal_available"] is False
        assert "refused" in info["message"]

    def test_interrupted_operation_blocks_replay(self, parth, isolated_shared_journal):
        import shared.operation_journal as oj
        R = parth.reliability
        args = {"path": "e.txt", "content": "5"}
        # A started record with no terminal row = the process died mid-side-effect.
        backend = oj.get_journal("parth")
        rec = R._record("write_file", args, R.OPERATION_NON_IDEMPOTENT)
        backend.begin(rec)
        calls = []

        def side_effect():
            calls.append(1)
            return "done"

        with pytest.raises(R.OperationBlocked):
            R.run_operation("write_file", args, side_effect)
        assert calls == []
        info = R.recovery_info()
        assert info["unfinished"]
        assert info["unfinished"][0]["operation_id"] == rec["operation_id"]
        assert "unfinished operation" in info["message"]

    def test_denied_and_cancelled_operations_are_journaled_with_approval(
            self, parth, isolated_shared_journal):
        R = parth.reliability
        R.mark_blocked(
            "run_command", {"command": "rm -rf /"}, R.OPERATION_NON_IDEMPOTENT,
            "denied", approval={"required": True, "state": "denied",
                                "identity": "guard", "reason": "nope"})
        R.mark_blocked(
            "write_file", {"path": "f.txt", "content": "6"},
            R.OPERATION_NON_IDEMPOTENT, "cancelled",
            approval={"required": True, "state": "cancelled", "identity": "console"})
        rows = journal_rows(isolated_shared_journal)
        denied = [r for r in rows if r.get("approval", {}).get("state") == "denied"]
        cancelled = [r for r in rows if r.get("approval", {}).get("state") == "cancelled"]
        assert denied and denied[0]["approval"]["identity"] == "guard"
        assert denied[0]["detail"] == "denied"
        assert cancelled and cancelled[0]["approval"]["identity"] == "console"
        assert cancelled[0]["detail"] == "cancelled"
        assert R.recovery_info()["unfinished"] == []

    def test_concurrent_duplicate_operation_is_refused(self, parth):
        R = parth.reliability
        started = threading.Event()
        release = threading.Event()
        results = {}
        args = {"path": "h.txt", "content": "8"}

        def slow():
            started.set()
            release.wait(10)
            return "done"

        def first():
            results["first"] = R.run_operation("write_file", args, slow)

        thread = threading.Thread(target=first)
        thread.start()
        assert started.wait(10)
        with pytest.raises(R.OperationBlocked):
            R.run_operation("write_file", args, lambda: "should not run")
        release.set()
        thread.join(10)
        assert results["first"] == "done"

    def test_tool_kinds(self, parth):
        R = parth.reliability
        assert R.operation_kind("read_file") == R.OPERATION_READ_ONLY
        assert R.operation_kind("save_memory") == R.OPERATION_IDEMPOTENT
        assert R.operation_kind("run_command") == R.OPERATION_NON_IDEMPOTENT
        assert R.operation_kind("write_file") == R.OPERATION_NON_IDEMPOTENT


# ------------------------------------------------------ PARTH call_tool wiring
class TestCallToolIntegration:
    @staticmethod
    def _fake_guard(monkeypatch, parth, deny=False, ask=False, reason=""):
        fake = types.SimpleNamespace(
            pending=lambda state: None,
            check=lambda *a, **k: types.SimpleNamespace(
                deny=deny, ask=ask, reason=reason),
            describe=lambda *a: "",
        )
        monkeypatch.setattr(parth, "guard", fake)

    def test_call_tool_denied_by_guard_is_journaled(
            self, parth, monkeypatch, isolated_shared_journal):
        self._fake_guard(monkeypatch, parth, deny=True, reason="protected path")
        out = parth.call_tool("run_command", {"command": "del C:\\Windows"})
        assert out == "Tool error: denied - protected path"
        rows = journal_rows(isolated_shared_journal)
        denied = [r for r in rows if r.get("approval", {}).get("state") == "denied"]
        assert denied
        assert denied[0]["operation"] == "run_command"
        assert denied[0]["kind"] == parth.reliability.OPERATION_NON_IDEMPOTENT

    def test_call_tool_cancelled_confirmation_is_journaled(
            self, parth, monkeypatch, isolated_shared_journal):
        self._fake_guard(monkeypatch, parth, ask=True, reason="needs confirmation")
        monkeypatch.setattr(parth, "ask_ok", lambda *a, **k: False)
        out = parth.call_tool("run_command", {"command": "echo hi"})
        assert out.startswith("Confirmation needed:")
        rows = journal_rows(isolated_shared_journal)
        cancelled = [r for r in rows if r.get("approval", {}).get("state") == "cancelled"]
        assert cancelled
        assert cancelled[0]["approval"]["identity"] == "console"

    def test_call_tool_list_files_journals_read_only_operation(
            self, parth, isolated_shared_journal):
        out = parth.call_tool("list_files", {"path": str(isolated_shared_journal.parent)})
        assert not out.startswith("Tool error")
        rows = journal_rows(isolated_shared_journal)
        assert rows and rows[0]["operation"] == "list_files"
        assert rows[0]["kind"] == parth.reliability.OPERATION_READ_ONLY
        assert any(r.get("status") == "completed" for r in rows)

    def test_call_tool_write_refused_when_journal_fails(
            self, parth, monkeypatch, tmp_path):
        import shared.operation_journal as oj
        backend = oj.get_journal("parth")

        def boom(record):
            raise oj.JournalPersistenceError("disk full")

        monkeypatch.setattr(backend, "begin", boom)
        self._fake_guard(monkeypatch, parth)
        monkeypatch.setattr(parth, "ask_ok", lambda *a, **k: True)
        target = tmp_path / "nope.txt"
        out = parth.call_tool("write_file", {"path": str(target), "content": "x"})
        assert out.startswith("Tool error:")
        assert "disk full" in out
        assert not target.exists()


class TestRecoveryReporting:
    def test_recovery_slash_command_is_registered_and_reports(self, parth, capsys):
        assert "/recovery" in parth._SLASH
        parth.handle_slash("/recovery")
        out = capsys.readouterr().out
        assert "No unfinished operations." in out

    def test_recovery_info_shape_when_idle(self, parth):
        info = parth.reliability.recovery_info()
        assert info["journal_available"] is True
        assert info["unfinished"] == []
        assert info["outcome_unknown"] == []
        assert info["uncertain_this_process"] == []
        assert info["error"] is None
        assert info["message"] == "No unfinished operations."
