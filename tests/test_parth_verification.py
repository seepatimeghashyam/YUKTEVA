"""Phase 4.2: done requires a verified tool outcome, and uncertain outcomes say so."""

UNCERTAIN_WRITE = (
    "Tool error: outcome_unknown - write_file returned no result; the side effect "
    "may or may not have happened. Verify before retrying (see /recovery)."
)


def _configure_journal(tmp_path):
    import shared.operation_journal as oj

    original = oj._JOURNAL_FILE
    oj.configure_journal_file(tmp_path / "operation_journal.jsonl")
    return original


def test_policy_flags_done_after_failed_write(parth):
    policy = parth.TurnPolicy("write notes.txt", "", ledger=parth.EvidenceLedger()).start()
    policy.note_action("write_file", {"path": "notes.txt"}, "Tool error: denied - no")

    text, replaced = policy.settle("Done.")

    assert "Done." in text
    assert "unverified" in replaced
    assert "[verification] UNVERIFIED" in text
    assert "write_file" in text


def test_policy_flags_uncertain_outcome_explicitly(parth):
    policy = parth.TurnPolicy("write notes.txt", "", ledger=parth.EvidenceLedger()).start()
    policy.note_action("write_file", {"path": "notes.txt"}, UNCERTAIN_WRITE)

    text, replaced = policy.settle("Done.")

    assert "unverified" in replaced
    assert "outcome_unknown" in text
    assert "uncertain" in text.lower()


def test_policy_allows_done_after_a_verified_write(parth):
    policy = parth.TurnPolicy("write notes.txt", "", ledger=parth.EvidenceLedger()).start()
    policy.note_action(
        "write_file", {"path": "notes.txt"}, "Wrote 5 characters to notes.txt"
    )

    assert policy.settle("Done.") == ("Done.", [])


def test_policy_flags_done_claim_with_no_tool_action(parth):
    policy = parth.TurnPolicy("write notes.txt", "", ledger=parth.EvidenceLedger()).start()

    text, replaced = policy.settle("Done.")

    assert "unverified" in replaced
    assert "[verification] UNVERIFIED" in text
    assert "no successful" in text


def test_policy_flags_unperformed_command_claim(parth):
    policy = parth.TurnPolicy("write notes.txt", "", ledger=parth.EvidenceLedger()).start()
    policy.note_action(
        "write_file", {"path": "notes.txt"}, "Wrote 5 characters to notes.txt"
    )

    text, replaced = policy.settle("I ran the tests.")

    assert "unverified" in replaced
    assert "run_command" in text
    assert "[verification] UNVERIFIED" in text


def test_policy_flags_nonzero_command_as_unverified(parth):
    policy = parth.TurnPolicy("run the build", "", ledger=parth.EvidenceLedger()).start()
    policy.note_action("run_command", {"command": "build"}, "boom\n[exit code 7]")

    text, replaced = policy.settle("Done.")

    assert "unverified" in replaced
    assert "[verification] UNVERIFIED" in text
    assert "exit code 7" in text


def test_policy_keeps_an_honest_failure_message(parth):
    policy = parth.TurnPolicy("save notes.txt", "", ledger=parth.EvidenceLedger()).start()
    policy.note_action("write_file", {"path": "notes.txt"}, "Tool error: denied - no")

    # The model acknowledged the failure instead of claiming success.
    assert policy.settle("I couldn't save notes.txt: access denied.") == (
        "I couldn't save notes.txt: access denied.",
        [],
    )


def test_parth_empty_write_result_is_marked_outcome_unknown(parth, monkeypatch, tmp_path):
    original = _configure_journal(tmp_path)
    try:
        parth.new_turn()
        monkeypatch.setitem(parth.state, "cwd", tmp_path)
        monkeypatch.setitem(parth.DISPATCH, "write_file", lambda _a: "")

        out = parth.call_tool(
            "write_file", {"path": str(tmp_path / "notes.txt"), "content": "hello"}
        )

        assert out.startswith("Tool error:")
        assert "outcome_unknown" in out
        assert "may or may not have happened" in out
        assert parth.reliability.turn_outcome(
            "write_file", {"path": str(tmp_path / "notes.txt"), "content": "hello"}
        ) == "outcome_unknown"
    finally:
        parth.reliability.clear_uncertain()
        parth.state["_operations"] = {}
        import shared.operation_journal as oj

        oj.configure_journal_file(original)


def test_parth_exception_in_write_is_marked_outcome_unknown(parth, monkeypatch, tmp_path):
    original = _configure_journal(tmp_path)
    try:
        parth.new_turn()
        monkeypatch.setitem(parth.state, "cwd", tmp_path)

        def boom(_a):
            raise RuntimeError("disk vanished")

        monkeypatch.setitem(parth.DISPATCH, "write_file", boom)

        out = parth.call_tool(
            "write_file", {"path": str(tmp_path / "notes.txt"), "content": "hello"}
        )

        assert out.startswith("Tool error:")
        assert "outcome_unknown" in out
        assert "disk vanished" in out
        assert parth.reliability.turn_outcome(
            "write_file", {"path": str(tmp_path / "notes.txt"), "content": "hello"}
        ) == "outcome_unknown"
    finally:
        parth.reliability.clear_uncertain()
        parth.state["_operations"] = {}
        import shared.operation_journal as oj

        oj.configure_journal_file(original)


def test_nala_exception_in_write_is_marked_outcome_unknown(nala, monkeypatch, tmp_path):
    original = _configure_journal(tmp_path)
    try:
        nala.new_turn()

        def boom(_a):
            raise RuntimeError("disk vanished")

        monkeypatch.setitem(nala.DISPATCH, "write_file", boom)

        out = nala.call_tool(
            "write_file", {"path": str(tmp_path / "notes.txt"), "content": "hello"}
        )

        assert out.startswith("ERROR:")
        assert "outcome_unknown" in out
        assert "disk vanished" in out
        assert nala.reliability.turn_outcome(
            "write_file", {"path": str(tmp_path / "notes.txt"), "content": "hello"}
        ) == "outcome_unknown"
    finally:
        nala.state["_operations"] = {}
        import shared.operation_journal as oj

        oj.configure_journal_file(original)


def test_parth_console_history_marks_unverified_done(parth, monkeypatch, tmp_path):
    from test_friday_console import _Call, _neutral, _scripted

    _neutral(monkeypatch, tmp_path)
    _scripted(
        monkeypatch,
        ("", [_Call("write_file", {"path": "notes.txt", "content": "one"})]),
        ("Done.", []),
    )
    monkeypatch.setattr(
        parth, "call_tool", lambda name, args: "Tool error: denied - no"
    )

    history = parth.console_turn([], "write notes.txt")

    content = history[-1]["content"]
    assert "Done." in content
    assert "[verification] UNVERIFIED" in content
    assert "write_file" in content


def test_runtime_streams_unverified_done_notice(tmp_path, monkeypatch):
    from test_runtime_agents import _chunk, _FakeClient, _FakeRequest, _tool_call

    from runtime.agents_backend import AgentsBackend, _load_parth

    P = _load_parth()
    fake = _FakeClient(
        [
            [
                _chunk(
                    tool_calls=[
                        _tool_call(
                            "write_file",
                            {"path": str(tmp_path / "notes.txt"), "content": "one"},
                        )
                    ]
                )
            ],
            [_chunk("Done.")],
        ]
    )
    monkeypatch.setattr(P, "client", fake)
    monkeypatch.setattr(P, "call_tool", lambda name, args: "Tool error: denied - no")
    monkeypatch.setenv("YUKTEVA_WORKSPACE", str(tmp_path))

    backend = AgentsBackend(journal_file=tmp_path / "journal" / "turn_events.jsonl")
    conv = backend.create_conversation("parth", "Verification")
    request = _FakeRequest("parth", "write notes.txt", conv["id"])
    result = backend.start_turn(request)

    assert "Done." in result.reply
    assert "[verification] UNVERIFIED" in result.reply
    assert "write_file" in result.reply
    assert "[verification] UNVERIFIED" in "".join(request.deltas)
    assert backend.list_messages(conv["id"])[-1]["content"] == result.reply
