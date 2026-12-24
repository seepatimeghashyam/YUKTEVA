"""FRIDAY's console front end: main() and handle_slash() as they behave today.

The browser path has ~80 tests; the console path had none. These are
characterisation tests, written before the refactor and against unchanged
production code: they pin the printed text, the state updates and the order of
dependency calls that phases 2-4 must keep. Nothing here asserts anything the
console does not already do.

Cancellation in the console means Ctrl-C at the prompt (a clean exit). A Ctrl-C
in the middle of a turn currently escapes main() as a KeyboardInterrupt; that is
a known gap, reported rather than pinned, so a later phase can make it graceful.
"""

import PARTH as P

# ---------------------------------------------------------------- helpers


class _Fn:
    def __init__(self, name, arguments):
        self.name = name
        self.arguments = arguments


class _Call:
    """The shape Ollama returns for one native tool call."""

    def __init__(self, name, arguments=None):
        self.function = _Fn(name, arguments or {})


def _feed(monkeypatch, *lines):
    """Answer the console prompt with these lines, then EOF."""
    queue = list(lines)

    def fake_input(_prompt=""):
        if not queue:
            raise EOFError
        return queue.pop(0)

    monkeypatch.setattr("builtins.input", fake_input)


def _neutral(monkeypatch, tmp_path):
    """A console turn with no screen, web or file context and no memory file."""
    monkeypatch.setitem(P.state, "cwd", tmp_path)
    monkeypatch.setitem(P.state, "summary", "")
    monkeypatch.setattr(P, "read_memory", lambda: "")
    monkeypatch.setattr(P, "auto_image_for", lambda text, on_screen=None: ("", "", ""))
    monkeypatch.setattr(P, "auto_web_context", lambda query: "")
    monkeypatch.setattr(P, "auto_file_context",
                        lambda query, on_status=None, ledger=None: "")
    monkeypatch.setattr(P, "needs_web", lambda text: False)
    # Sensor reads and the host warning are real I/O and change every second;
    # they belong to the prompt tests, not to the console's control flow.
    monkeypatch.setattr(P, "_ram_warning", lambda: "")


def _scripted(monkeypatch, *replies):
    """Replace stream_reply with a script of (text, native) pairs.

    An Exception in the script is raised instead of returned, so the error path
    can be driven. Every call records the messages and the extra nudge text it
    was given, which is how the tests see what main() would have sent.
    """
    queue = list(replies)
    calls = []

    def fake_stream(messages, extra="", ledger=None):
        calls.append({"messages": [dict(m) for m in messages], "extra": extra})
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(P, "stream_reply", fake_stream)
    return calls


class _Chunk:
    """One streamed piece of an Ollama reply."""

    prompt_eval_count = 11
    eval_count = 3

    def __init__(self, content="", tool_calls=None):
        self.message = type("M", (), {"content": content,
                                      "tool_calls": tool_calls or [],
                                      "thinking": None})()


class _Client:
    """A fake Ollama client: each chat() call replays the next scripted reply.

    Used where the answer itself matters, because the console prints it from
    inside stream_reply (via LivePrinter) rather than from main().
    """

    def __init__(self, *replies):
        self.replies = list(replies)

    def chat(self, **_kwargs):
        item = self.replies.pop(0)
        if isinstance(item, Exception):
            raise item
        return iter([_Chunk(item)])


# ---------------------------------------------------------------- main(): lifecycle


def test_main_greets_and_stops_at_eof(parth, monkeypatch, tmp_path, capsys):
    _neutral(monkeypatch, tmp_path)
    _feed(monkeypatch)

    P.main()

    out = capsys.readouterr().out
    assert f"{P.NAME} awake" in out
    assert "Full access, auto mode" in out


def test_main_says_goodbye_on_exit_and_quit(parth, monkeypatch, tmp_path, capsys):
    _neutral(monkeypatch, tmp_path)
    _feed(monkeypatch, "exit")

    P.main()

    assert "Shutting down. Goodbye." in capsys.readouterr().out

    _feed(monkeypatch, "QUIT")
    P.main()

    assert "Shutting down. Goodbye." in capsys.readouterr().out


def test_main_treats_ctrl_c_at_the_prompt_as_a_clean_exit(parth, monkeypatch, tmp_path, capsys):
    _neutral(monkeypatch, tmp_path)

    def interrupt(_prompt=""):
        raise KeyboardInterrupt

    monkeypatch.setattr("builtins.input", interrupt)

    P.main()

    out = capsys.readouterr().out
    assert f"{P.NAME} awake" in out
    assert "Shutting down" not in out       # Ctrl-C is not a planned shutdown


def test_main_ignores_blank_input(parth, monkeypatch, tmp_path, capsys):
    _neutral(monkeypatch, tmp_path)
    calls = _scripted(monkeypatch)
    _feed(monkeypatch, "", "   ", "exit")

    P.main()

    assert calls == []
    assert "Shutting down. Goodbye." in capsys.readouterr().out


# ---------------------------------------------------------------- main(): turns


def test_main_prints_the_answer_and_counts_the_turn(parth, monkeypatch, tmp_path, capsys):
    _neutral(monkeypatch, tmp_path)
    monkeypatch.setattr(P, "client", _Client("hello back"))
    _feed(monkeypatch, "hello", "exit")

    P.main()

    out = capsys.readouterr().out
    assert f"{P.NAME}: " in out
    assert "hello back" in out          # printed from inside stream_reply
    assert P.state["turn"] == 1


def test_main_clear_wipes_the_conversation(parth, monkeypatch, tmp_path, capsys):
    _neutral(monkeypatch, tmp_path)
    calls = _scripted(monkeypatch, ("first", []), ("second", []))
    _feed(monkeypatch, "remember this", "/clear", "next", "exit")

    P.main()

    assert "Conversation cleared." in capsys.readouterr().out
    # The second turn must start from nothing, not from the cleared history.
    assert calls[1]["messages"] == [{"role": "user", "content": "next"}]
    assert P.state["summary"] == ""


def test_main_runs_a_bang_command_without_the_model(parth, monkeypatch, tmp_path, capsys):
    _neutral(monkeypatch, tmp_path)
    calls = _scripted(monkeypatch)
    ran = []
    monkeypatch.setattr(P, "run_command",
                        lambda command, force=False: ran.append((command, force)) or "CMD OUT")
    _feed(monkeypatch, "!dir", "exit")

    P.main()

    assert ran == [("dir", True)]
    assert "CMD OUT" in capsys.readouterr().out
    assert calls == []


def test_main_routes_slash_commands_without_the_model(parth, monkeypatch, tmp_path, capsys):
    _neutral(monkeypatch, tmp_path)
    calls = _scripted(monkeypatch)
    monkeypatch.setitem(P.state, "ctx", P.NUM_CTX)
    _feed(monkeypatch, "/ctx 2048", "exit")

    P.main()

    assert P.state["ctx"] == 2048
    assert "Context: 2048" in capsys.readouterr().out
    assert calls == []


def test_main_runs_a_tool_and_feeds_its_result_back(parth, monkeypatch, tmp_path, capsys):
    _neutral(monkeypatch, tmp_path)
    calls = _scripted(
        monkeypatch,
        ("", [_Call("list_files", {"path": "notes.txt"})]),
        ("done", []),
    )
    monkeypatch.setattr(P, "call_tool", lambda name, args: "RESULT: ok")
    _feed(monkeypatch, "list my notes", "exit")

    P.main()

    out = capsys.readouterr().out
    assert "[list_files]" in out
    tool_messages = [m for m in calls[1]["messages"] if m.get("role") == "tool"]
    assert tool_messages and tool_messages[0]["tool_name"] == "list_files"
    assert "RESULT: ok" in tool_messages[0]["content"]


def test_main_refuses_the_same_tool_call_twice(parth, monkeypatch, tmp_path, capsys):
    _neutral(monkeypatch, tmp_path)
    same = _Call("list_files", {"path": "notes.txt"})
    _scripted(monkeypatch, ("", [same, same]), ("done", []))
    ran = []
    monkeypatch.setattr(P, "call_tool", lambda name, args: ran.append(name) or "RESULT: ok")
    _feed(monkeypatch, "list my notes", "exit")

    P.main()

    assert ran == ["list_files"]
    assert "You already ran that exact call" in capsys.readouterr().out


def test_main_runs_a_repeated_write_after_the_first_one_succeeded(
        parth, monkeypatch, tmp_path, capsys):
    # N5: a successful write changes the world, so the identical call later in
    # the turn is a legitimate repeat, not a duplicate.
    _neutral(monkeypatch, tmp_path)
    write = _Call("write_file", {"path": "notes.txt", "content": "one"})
    _scripted(monkeypatch, ("", [write]), ("", [write]), ("done", []))
    ran = []

    def fake_call(name, args):
        ran.append(name)
        return "RESULT: ok"

    monkeypatch.setattr(P, "call_tool", fake_call)
    _feed(monkeypatch, "write the note", "exit")

    P.main()

    assert ran == ["write_file", "write_file"]
    assert "You already ran that exact call" not in capsys.readouterr().out


def test_main_keeps_deduping_a_write_that_never_succeeded(
        parth, monkeypatch, tmp_path, capsys):
    # The world did not change when the write failed, so the identical repeat
    # is still refused.
    _neutral(monkeypatch, tmp_path)
    write = _Call("write_file", {"path": "notes.txt", "content": "one"})
    _scripted(monkeypatch, ("", [write]), ("", [write]), ("done", []))
    ran = []

    def fake_call(name, args):
        ran.append(name)
        return "Tool error: denied - no"

    monkeypatch.setattr(P, "call_tool", fake_call)
    _feed(monkeypatch, "write the note", "exit")

    P.main()

    assert ran == ["write_file"]
    assert "You already ran that exact call" in capsys.readouterr().out


def test_main_stops_at_the_tool_round_limit(parth, monkeypatch, tmp_path, capsys):
    _neutral(monkeypatch, tmp_path)
    monkeypatch.setattr(P, "MAX_TOOL_ROUNDS", 2)
    _scripted(
        monkeypatch,
        ("", [_Call("list_files", {"path": "one"})]),
        ("", [_Call("list_files", {"path": "two"})]),
    )
    monkeypatch.setattr(P, "call_tool", lambda name, args: "RESULT: ok")
    _feed(monkeypatch, "keep going", "exit")

    P.main()

    assert "(Stopped after several tool steps.)" in capsys.readouterr().out


def test_console_settles_the_draft_left_when_the_round_limit_hits(parth, monkeypatch,
                                                                 tmp_path, capsys):
    # The model may write a summary line and then call tools until the round
    # budget is gone. That draft must still pass the settle rules: nothing was
    # read, so the history keeps the refusal, not the guess.
    _neutral(monkeypatch, tmp_path)
    monkeypatch.setattr(P, "MAX_TOOL_ROUNDS", 1)
    _scripted(monkeypatch,
              ("Here is the folder summary.", [_Call("list_files", {"path": "."})]))
    monkeypatch.setattr(P, "call_tool", lambda name, args: "RESULT: ok")

    history = P.console_turn([], "summarise the notes in that folder")

    assert "(Stopped after several tool steps.)" in capsys.readouterr().out
    assert history[-1] == {"role": "assistant", "content": P.NO_READ_REPLY}


def test_main_reports_a_model_error_and_keeps_the_console_alive(parth, monkeypatch, tmp_path, capsys):
    _neutral(monkeypatch, tmp_path)
    monkeypatch.setattr(P, "client", _Client(RuntimeError("boom"), "recovered"))
    _feed(monkeypatch, "hello", "again", "exit")

    P.main()

    out = capsys.readouterr().out
    assert "Error talking to Ollama: boom" in out
    assert "Is the Ollama app running and the model pulled?" in out
    assert "recovered" in out        # the next message is still accepted


# ---------------------------------------------------------------- main(): nudges


def test_main_nudges_a_promised_action_after_approval(parth, monkeypatch, tmp_path):
    _neutral(monkeypatch, tmp_path)
    # The digit keeps this out of is_plan_only(), which has its own nudge: this
    # test is about the approval nudge on the following turn.
    calls = _scripted(monkeypatch, ("I'll scan those 3 folders now.", []), ("scanning", []))
    _feed(monkeypatch, "what is in the logs?", "yes, do it", "exit")

    P.main()

    assert "The user approved the action you promised last turn" in calls[1]["extra"]


def test_main_nudges_a_missing_web_search(parth, monkeypatch, tmp_path, capsys):
    _neutral(monkeypatch, tmp_path)
    monkeypatch.setattr(P, "needs_web", lambda text: True)
    monkeypatch.setattr(P, "AUTO_WEB", True)
    calls = _scripted(monkeypatch, ("from memory", []), ("fresh answer", []))
    _feed(monkeypatch, "latest gta 6 news", "exit")

    P.main()

    out = capsys.readouterr().out
    assert "(searching the web...) " in out
    assert "This turn needs current information" in calls[1]["extra"]


def test_main_nudges_a_summary_of_unread_files(parth, monkeypatch, tmp_path, capsys):
    _neutral(monkeypatch, tmp_path)
    calls = _scripted(monkeypatch, ("The notes are about overflow.", []),
                      ("still guessing", []), ("ok", []))
    _feed(monkeypatch, "summarise the notes in that folder", "again", "exit")

    P.main()

    out = capsys.readouterr().out
    assert "(reading the files...)" in out
    assert "You answered without reading anything" in calls[1]["extra"]
    # Nothing was opened, so the guess is replaced by the refusal the next turn sees.
    assistant = [m for m in calls[2]["messages"] if m.get("role") == "assistant"]
    assert assistant[-1]["content"] == P.NO_READ_REPLY


def test_main_nudges_a_plan_without_a_tool(parth, monkeypatch, tmp_path, capsys):
    _neutral(monkeypatch, tmp_path)
    calls = _scripted(monkeypatch, ("Let me check the files.", []), ("42", []), ("ok", []))
    _feed(monkeypatch, "what is the answer?", "next", "exit")

    P.main()

    out = capsys.readouterr().out
    assert "(doing it...)" in out
    assert "You described an action but did not call a tool" in calls[1]["extra"]
    assistant = [m for m in calls[2]["messages"] if m.get("role") == "assistant"]
    assert assistant[-1]["content"] == "42"


def test_main_stops_a_repeated_answer_after_one_retry(parth, monkeypatch, tmp_path, capsys):
    _neutral(monkeypatch, tmp_path)
    calls = _scripted(
        monkeypatch,
        ("Same answer.", []),
        ("Same answer.", []),      # the reply that would be repeated
        ("Same answer.", []),      # the retry, still repeating it
        ("ok", []),                # the next turn, to see what was kept
    )
    _feed(monkeypatch, "question one", "new question", "again", "exit")

    P.main()

    out = capsys.readouterr().out
    assert "(fresh answer...)" in out
    assert "that draft says what your previous reply already said" in calls[2]["extra"]
    # The retry must not carry the reply the model would otherwise copy.
    retry = calls[2]["messages"]
    assert not any(m.get("role") == "assistant" and m.get("content") == "Same answer."
                   for m in retry)
    # And the person gets a stop notice instead of the paragraph a third time.
    assistant = [m for m in calls[3]["messages"] if m.get("role") == "assistant"]
    assert "keep landing on the same answer" in assistant[-1]["content"]


# ---------------------------------------------------------------- main(): attachments


def test_main_image_without_a_path_prints_usage(parth, monkeypatch, tmp_path, capsys):
    _neutral(monkeypatch, tmp_path)
    _scripted(monkeypatch)
    _feed(monkeypatch, "/image", "exit")

    P.main()

    assert "Usage: /image <path> [:: your question]" in capsys.readouterr().out


def test_main_image_read_error_is_reported_and_skipped(parth, monkeypatch, tmp_path, capsys):
    _neutral(monkeypatch, tmp_path)
    calls = _scripted(monkeypatch)
    monkeypatch.setattr(P, "read_image", lambda path: (b"", "", "cannot read that image"))
    _feed(monkeypatch, "/image missing.png", "exit")

    P.main()

    assert "cannot read that image" in capsys.readouterr().out
    assert calls == []


def test_main_screen_capture_error_is_reported_and_skipped(parth, monkeypatch, tmp_path, capsys):
    _neutral(monkeypatch, tmp_path)
    calls = _scripted(monkeypatch)
    monkeypatch.setattr(P, "attach_screen", lambda: ("", "", "screen capture failed"))
    _feed(monkeypatch, "/screen what is this", "exit")

    P.main()

    out = capsys.readouterr().out
    assert "(looking at your screen...)" in out
    assert "screen capture failed" in out
    assert calls == []


def test_main_auto_image_error_is_reported_and_skipped(parth, monkeypatch, tmp_path, capsys):
    _neutral(monkeypatch, tmp_path)
    calls = _scripted(monkeypatch)
    monkeypatch.setattr(P, "auto_image_for", lambda text, on_screen=None: ("", "", "no screen here"))
    _feed(monkeypatch, "look at this bug", "exit")

    P.main()

    assert "no screen here" in capsys.readouterr().out
    assert calls == []


# ---------------------------------------------------------------- handle_slash


def test_slash_toggles_confirm_and_speak(parth, monkeypatch, capsys):
    monkeypatch.setitem(P.state, "confirm", False)
    monkeypatch.setitem(P.state, "speak", False)

    P.handle_slash("/confirm on")
    assert P.state["confirm"] is True
    assert "Confirm mode: ON" in capsys.readouterr().out

    P.handle_slash("/CONFIRM off")          # the command itself is case-insensitive
    assert P.state["confirm"] is False
    assert "OFF (full auto)" in capsys.readouterr().out

    P.handle_slash("/speak on")
    assert P.state["speak"] is True
    assert "Speech: ON" in capsys.readouterr().out


def test_slash_cd_moves_only_into_a_real_directory(parth, monkeypatch, tmp_path, capsys):
    monkeypatch.setitem(P.state, "cwd", tmp_path)

    P.handle_slash(f"/cd {tmp_path}")
    assert P.state["cwd"] == tmp_path.resolve()
    assert "Working directory:" in capsys.readouterr().out

    P.handle_slash(f"/cd {tmp_path / 'does-not-exist'}")
    assert P.state["cwd"] == tmp_path.resolve()
    assert "Not a directory." in capsys.readouterr().out


def test_slash_model_and_ctx_keep_the_last_good_value(parth, monkeypatch, capsys):
    monkeypatch.setitem(P.state, "model", "base-model")
    monkeypatch.setitem(P.state, "ctx", 20480)

    P.handle_slash("/model test-model")
    assert P.state["model"] == "test-model"

    P.handle_slash("/ctx 4096")
    assert P.state["ctx"] == 4096

    P.handle_slash("/ctx 100")
    assert P.state["ctx"] == 4096
    out = capsys.readouterr().out
    assert "Context must be a number >= 512." in out
    assert "Context: 4096" in out

    P.handle_slash("/ctx abc")
    assert P.state["ctx"] == 4096


def test_slash_think_resets_the_probe_when_switched_on(parth, monkeypatch, capsys):
    monkeypatch.setitem(P.state, "think", False)
    monkeypatch.setitem(P.state, "think_ok", False)

    P.handle_slash("/think on")
    assert (P.state["think"], P.state["think_ok"]) == (True, True)
    assert "ON (smarter, slower)" in capsys.readouterr().out

    P.handle_slash("/think off")
    assert P.state["think"] is False
    assert "OFF (fast)" in capsys.readouterr().out


def test_slash_bench_delegates_to_the_benchmark(parth, monkeypatch):
    seen = []
    monkeypatch.setattr(P, "bench", lambda: seen.append(True))

    P.handle_slash("/bench")

    assert seen == [True]


def test_slash_memory_routes_each_subcommand(parth, monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(P, "memory_search_text", lambda q: calls.append(("search", q)) or "S")
    monkeypatch.setattr(P, "memory_add", lambda text: calls.append(("add", text)) or "A")
    monkeypatch.setattr(P, "memory_forget",
                        lambda target, force=False: calls.append(("forget", target, force)) or "P")
    monkeypatch.setattr(P, "memory_why", lambda target: calls.append(("why", target)) or "W")
    monkeypatch.setattr(P, "read_memory", lambda: "MEM")
    monkeypatch.setattr(P, "memory_stats", lambda: "STATS")

    P.handle_slash("/memory search cats")
    P.handle_slash("/memory add cats are fine")
    P.handle_slash("/memory forget cats")
    P.handle_slash("/memory why cats")
    P.handle_slash("/memory")
    P.handle_slash("/memory whatever")

    assert calls == [
        ("search", "cats"),
        ("add", "cats are fine"),
        ("forget", "cats", True),
        ("why", "cats"),
        ("search", "whatever"),
    ]
    out = capsys.readouterr().out
    assert "MEM" in out and "STATS" in out


def test_slash_memory_quarantine_lists_only_quarantined(parth, monkeypatch, capsys):
    items = [{"id": 1, "trust": "quarantined", "text": "x"},
             {"id": 2, "trust": "trusted", "text": "y"}]
    seen = []
    monkeypatch.setattr(P, "memory_all", lambda: items)
    monkeypatch.setattr(P, "_memory_candidates", lambda rows: seen.append(rows) or "QUAR")

    P.handle_slash("/memory quarantine")
    assert seen == [[items[0]]]
    assert "QUAR" in capsys.readouterr().out

    monkeypatch.setattr(P, "memory_all", lambda: [])
    P.handle_slash("/memory quarantined")
    assert "No quarantined memories." in capsys.readouterr().out


def test_slash_docs_routes_and_reindexes_the_cwd(parth, monkeypatch, tmp_path, capsys):
    calls = []
    monkeypatch.setattr(P, "docs_indexing",
                        lambda target, force=False: calls.append((str(target), force)) or "INDEXED")
    monkeypatch.setattr(P, "docs_stats", lambda: "DOCSTATS")
    monkeypatch.setattr(P, "docs_lookup", lambda q: calls.append(("lookup", q)) or "LOOKUP")
    monkeypatch.setitem(P.state, "cwd", tmp_path)

    P.handle_slash("/docs add notes.txt")
    P.handle_slash("/docs reindex")
    P.handle_slash("/docs")
    P.handle_slash("/docs recursion")

    assert calls == [("notes.txt", False), (str(tmp_path), True), ("lookup", "recursion")]
    out = capsys.readouterr().out
    assert "DOCSTATS" in out and "LOOKUP" in out


def test_slash_tokens_reports_the_last_call(parth, monkeypatch, capsys):
    monkeypatch.setitem(P.state, "ctx", 20480)
    monkeypatch.setitem(P.state, "prompt_tokens", 1234)
    monkeypatch.setitem(P.state, "eval_tokens", 56)

    P.handle_slash("/tokens")
    out = capsys.readouterr().out
    assert "Context 20480" in out
    assert "last prompt 1234 tokens" in out
    assert "last answer 56 tokens" in out

    monkeypatch.setitem(P.state, "prompt_tokens", 0)
    P.handle_slash("/tokens")
    assert "last prompt unknown tokens" in capsys.readouterr().out


def test_slash_chats_lists_recent_conversations(parth, monkeypatch, capsys):
    monkeypatch.setattr(P, "list_saved_chats", lambda: [])
    P.handle_slash("/chats")
    assert "No saved conversations yet." in capsys.readouterr().out

    rows = [{"id": "abc", "updated": 0, "count": 3, "title": "Notes"}]
    monkeypatch.setattr(P, "list_saved_chats", lambda: rows)
    P.handle_slash("/chats")
    out = capsys.readouterr().out
    assert "- abc" in out and "(3 msgs)" in out and "Notes" in out
    assert "?" in out          # an unknown timestamp is shown, not guessed


def test_slash_persona_and_unload_show_live_values(parth, monkeypatch, tmp_path, capsys):
    persona = tmp_path / "persona.md"
    monkeypatch.setattr(P, "PERSONA_FILE", persona)
    monkeypatch.setattr(P, "read_persona", lambda: "PERSONA")
    monkeypatch.setattr(P, "unload_model", lambda: "UNLOADED")

    P.handle_slash("/persona")
    P.handle_slash("/unload")

    out = capsys.readouterr().out
    assert f"persona file: {persona}" in out
    assert "PERSONA" in out
    assert "UNLOADED" in out

    P.handle_slash("/body")
    assert "Unknown command." in capsys.readouterr().out

    monkeypatch.setattr(P, "read_persona", lambda: "")
    P.handle_slash("/persona")
    assert "(no persona.md - using built-in prompt only)" in capsys.readouterr().out


def test_slash_vibe_lists_the_current_one_and_sets_a_new_one(parth, monkeypatch, tmp_path, capsys):
    personas = tmp_path / "personas"
    personas.mkdir()
    (personas / "warm.md").write_text("warm text", encoding="utf-8")
    persona = tmp_path / "persona.md"
    persona.write_text("warm text", encoding="utf-8")
    monkeypatch.setattr(P, "PERSONA_DIR", personas)
    monkeypatch.setattr(P, "PERSONA_FILE", persona)
    monkeypatch.setattr(P, "list_vibes", lambda: ["warm", "dry"])

    P.handle_slash("/vibe")
    out = capsys.readouterr().out
    assert "vibes: warm, dry" in out
    assert "(current: warm)" in out
    assert "use: /vibe warm|dry" in out

    monkeypatch.setattr(P, "set_vibe", lambda name: (True, f"vibe: {name}"))
    P.handle_slash("/vibe dry")
    assert "vibe: dry" in capsys.readouterr().out

    monkeypatch.setattr(P, "set_vibe", lambda name: (False, "no such vibe"))
    P.handle_slash("/vibe nope")
    assert "ERROR: no such vibe" in capsys.readouterr().out


def test_slash_unknown_command_is_reported(parth, capsys):
    P.handle_slash("/nonsense")

    assert "Unknown command." in capsys.readouterr().out


# ---------------------------------------------------------------- parth_command


def test_parth_command_settings_apply_state_and_return_text(parth, monkeypatch,
                                                            tmp_path, capsys):
    monkeypatch.setitem(P.state, "think", False)
    monkeypatch.setitem(P.state, "think_ok", False)
    assert P.parth_command("/think on") == "Thinking mode: ON (smarter, slower)"
    assert (P.state["think"], P.state["think_ok"]) == (True, True)
    assert P.parth_command("/think off") == "Thinking mode: OFF (fast)"
    assert P.state["think"] is False

    monkeypatch.setitem(P.state, "ctx", 20480)
    assert P.parth_command("/ctx 4096") == "Context: 4096"
    assert P.state["ctx"] == 4096
    assert P.parth_command("/ctx 100") == (
        "Context must be a number >= 512.\nContext: 4096")
    assert P.parth_command("/ctx abc") == (
        "Context must be a number >= 512.\nContext: 4096")
    assert P.state["ctx"] == 4096

    monkeypatch.setitem(P.state, "confirm", False)
    assert P.parth_command("/confirm on") == "Confirm mode: ON"
    assert P.state["confirm"] is True
    assert P.parth_command("/confirm off") == "Confirm mode: OFF (full auto)"
    assert P.state["confirm"] is False

    monkeypatch.setitem(P.state, "cwd", tmp_path)
    target = tmp_path / "sub"
    target.mkdir()
    assert P.parth_command(f"/cd {target}") == (
        f"Working directory: {target.resolve()}")
    assert P.state["cwd"] == target.resolve()
    assert P.parth_command(f"/cd {tmp_path / 'missing'}") == "Not a directory."
    assert P.state["cwd"] == target.resolve()

    # /speak is owned by the desktop app; the command must not fake a toggle.
    monkeypatch.setitem(P.state, "speak", True)
    reply = P.parth_command("/speak on")
    assert "Speech is controlled by the desktop app" in reply
    assert P.state["speak"] is True

    assert capsys.readouterr().out == ""


def test_parth_command_vibe_lists_and_sets(parth, monkeypatch, tmp_path, capsys):
    personas = tmp_path / "personas"
    personas.mkdir()
    (personas / "warm.md").write_text("warm text", encoding="utf-8")
    persona = tmp_path / "persona.md"
    persona.write_text("warm text", encoding="utf-8")
    monkeypatch.setattr(P, "PERSONA_DIR", personas)
    monkeypatch.setattr(P, "PERSONA_FILE", persona)
    monkeypatch.setattr(P, "list_vibes", lambda: ["warm", "dry"])

    reply = P.parth_command("/vibe")
    assert "vibes: warm, dry" in reply
    assert "(current: warm)" in reply
    assert "use: /vibe warm|dry" in reply

    seen = []
    monkeypatch.setattr(P, "set_vibe",
                        lambda name: seen.append(name) or (True, f"vibe: {name}"))
    assert P.parth_command("/vibe dry") == "vibe: dry"
    assert seen == ["dry"]

    monkeypatch.setattr(P, "set_vibe", lambda name: (False, "no such vibe"))
    assert P.parth_command("/vibe nope") == "ERROR: no such vibe"
    assert capsys.readouterr().out == ""


def test_parth_command_memory_and_unknown(parth, monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(P, "memory_search_text",
                        lambda q: calls.append(("search", q)) or "S")
    monkeypatch.setattr(P, "memory_add",
                        lambda text: calls.append(("add", text)) or "A")
    monkeypatch.setattr(P, "read_memory", lambda: "MEM")
    monkeypatch.setattr(P, "memory_stats", lambda: "STATS")

    assert P.parth_command("/memory search foo") == "S"
    assert P.parth_command("/memory add note") == "A"
    assert P.parth_command("/memory") == "MEM\nSTATS"
    assert calls == [("search", "foo"), ("add", "note")]

    assert P.parth_command("/nonsense") is None
    assert P.parth_command("") is None
    assert P.parth_command("   ") is None
    assert capsys.readouterr().out == ""


# ---------------------------------------------------------------- extracted units


def test_slash_table_keeps_every_console_command():
    # The dispatcher replaced an if-chain; a command missing from the table
    # would silently become "Unknown command.".
    assert list(P._SLASH) == [
        "/confirm", "/speak", "/cd", "/model", "/ctx", "/think", "/bench",
        "/memory", "/docs", "/tokens", "/chats", "/persona",
        "/vibe", "/unload", "/recovery"]
    assert all(callable(handler) for handler in P._SLASH.values())


def test_attachment_resolution_reports_what_it_handled(parth, monkeypatch, tmp_path):
    _neutral(monkeypatch, tmp_path)
    monkeypatch.setattr(P, "read_image", lambda path: (b"", "", "cannot read that image"))

    # An error or a usage line is "handled": the model must never see it.
    assert P._console_attachment("/image missing.png")[3] is True
    monkeypatch.setattr(P, "auto_image_for", lambda text, on_screen=None: ("", "", "no screen here"))
    assert P._console_attachment("look at this")[3] is True

    # A plain line and a slash command both continue to the normal routing.
    monkeypatch.setattr(P, "auto_image_for", lambda text, on_screen=None: ("", "", ""))
    assert P._console_attachment("/model x") == ("/model x", "", "", False)
    assert P._console_attachment("hello") == ("hello", "", "", False)


def test_console_turn_returns_the_history_main_keeps(parth, monkeypatch, tmp_path):
    _neutral(monkeypatch, tmp_path)
    calls = _scripted(monkeypatch, ("first", []), ("second", []))
    monkeypatch.setattr(P, "compact", lambda messages: list(messages))

    history = P.console_turn([], "hello")

    assert [m["role"] for m in history] == ["user", "assistant"]
    assert history[1]["content"] == "first"

    P.console_turn(history, "next")

    # The second turn must carry the first one, exactly as the REPL loop did.
    assert [m["role"] for m in calls[1]["messages"]] == ["user", "assistant", "user"]
    assert calls[1]["messages"][1]["content"] == "first"
