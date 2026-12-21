"""Token-aware context fitting before each model call."""

from runtime.agents_backend import _looks_cut_off


def _chunk(content=""):
    class Msg:
        tool_calls = []
        thinking = None

    msg = Msg()
    msg.content = content
    chunk = type("Chunk", (), {})()
    chunk.message = msg
    chunk.prompt_eval_count = None
    chunk.eval_count = None
    return chunk


def _turn(i, size=400):
    return [
        {"role": "user", "content": f"question {i} " + "x" * size},
        {"role": "assistant", "content": f"answer {i} " + "y" * size},
    ]


def test_fit_history_drops_oldest_turns_to_fit_budget(parth):
    messages = []
    for i in range(20):
        messages.extend(_turn(i))
    original_len = len(messages)
    budget = 600

    fitted = parth.fit_history(messages, budget)

    assert sum(parth.msg_tokens(m) for m in fitted) <= budget
    assert len(fitted) < original_len


def test_fit_history_preserves_the_newest_turn(parth):
    messages = []
    for i in range(20):
        messages.extend(_turn(i))

    parth.fit_history(messages, budget=600)

    assert messages[-2]["role"] == "user"
    assert "question 19" in messages[-2]["content"]
    assert "answer 19" in messages[-1]["content"]


def test_fit_history_elides_the_oldest_unprotected_tool_output(parth):
    # The oldest tool result belongs to an earlier turn: it is the one that may
    # be elided. The current turn's results (after the last user message) are
    # never touched - see the test below.
    messages = [
        {"role": "user", "content": "first question"},
        {"role": "assistant", "content": "",
         "tool_calls": [{"function": {"name": "read_file", "arguments": {}}}]},
        {"role": "tool", "tool_name": "read_file", "content": "x" * 2000},
        {"role": "user", "content": "do it"},
        {"role": "assistant", "content": "",
         "tool_calls": [{"function": {"name": "read_file", "arguments": {}}}]},
        {"role": "tool", "tool_name": "read_file", "content": "newer " * 10},
        {"role": "tool", "tool_name": "read_file", "content": "newest " * 10},
    ]

    parth.fit_history(messages, budget=700)

    assert messages[2]["content"].startswith("[elided")
    assert messages[5]["content"].startswith("newer")
    assert messages[6]["content"].startswith("newest")


def test_fit_history_never_elides_the_current_turns_tool_results(parth):
    # All three results are post-last-user: they are what the model just asked
    # for. Eliding the oldest of them makes it re-call the same tool, so none
    # may be replaced with an [elided ...] note, however tight the budget.
    messages = [
        {"role": "user", "content": "do it"},
        {"role": "assistant", "content": "",
         "tool_calls": [{"function": {"name": "read_file", "arguments": {}}}]},
        {"role": "tool", "tool_name": "read_file", "content": "x" * 2000},
        {"role": "tool", "tool_name": "read_file", "content": "y" * 2000},
        {"role": "tool", "tool_name": "read_file", "content": "z" * 2000},
    ]

    parth.fit_history(messages, budget=700)

    assert [m["content"] for m in messages[2:]] == [
        "x" * 2000, "y" * 2000, "z" * 2000]


def test_estimate_call_budget_subtracts_overhead(parth, monkeypatch):
    monkeypatch.setitem(parth.state, "ctx", 8192)
    monkeypatch.setitem(parth.state, "prompt_tokens", 0)

    small = parth.estimate_call_budget("system", "context")
    large = parth.estimate_call_budget("system" * 1000, "context")

    assert large < small


def test_estimate_call_budget_shrinks_after_an_oversized_prompt(parth, monkeypatch):
    monkeypatch.setitem(parth.state, "ctx", 8192)
    monkeypatch.setitem(parth.state, "prompt_tokens", 0)
    base = parth.estimate_call_budget("system", "context")

    monkeypatch.setitem(parth.state, "prompt_tokens", 9000)
    shrunk = parth.estimate_call_budget("system", "context")

    assert shrunk < base


def test_stream_reply_fits_history_before_calling_the_model(parth, monkeypatch):
    seen = {}

    def spy(messages, system_text, ctx_text):
        seen["fit"] = True
        seen["context"] = ctx_text
        return messages

    class FakeClient:
        def chat(self, **_kw):
            return iter([_chunk("")])

    monkeypatch.setattr(parth, "fit_for_call", spy)
    monkeypatch.setattr(parth, "system_prompt", lambda: "stable")
    monkeypatch.setattr(parth, "context_message",
                        lambda *_a, **_k: {"role": "system", "content": "volatile"})
    monkeypatch.setattr(parth, "client", FakeClient())

    parth.stream_reply([{"role": "user", "content": "hello"}])

    assert seen["fit"] is True
    assert seen["context"] == "volatile"


def test_stream_reply_bounds_the_answer_length(parth, monkeypatch):
    """A small model at long context will loop; every call must cap its answer."""
    seen = {}

    class FakeClient:
        def chat(self, **kw):
            seen.update(kw)
            return iter([_chunk("hi")])

    monkeypatch.setattr(parth, "system_prompt", lambda: "stable")
    monkeypatch.setattr(parth, "context_message",
                        lambda *_a, **_k: {"role": "system", "content": "volatile"})
    monkeypatch.setattr(parth, "fit_for_call", lambda m, *_a, **_k: m)
    monkeypatch.setattr(parth, "client", FakeClient())

    parth.stream_reply([{"role": "user", "content": "hello"}])

    assert seen["options"]["num_predict"] == parth.MAX_REPLY_TOKENS


def test_chat_once_bounds_the_answer_length(parth, monkeypatch):
    seen = {}

    class FakeClient:
        def chat(self, **kw):
            seen.update(kw)
            return _chunk("hi")

    monkeypatch.setattr(parth, "client", FakeClient())

    parth.chat_once(model="m", messages=[{"role": "user", "content": "hi"}])

    assert seen["options"]["num_predict"] == parth.MAX_REPLY_TOKENS


def test_a_reply_cap_is_smaller_than_the_context(parth):
    assert 0 < parth.MAX_REPLY_TOKENS < parth.state["ctx"]


def test_fitting_for_a_call_does_not_alter_the_saved_chat(parth, monkeypatch):
    """Trimming belongs to the model window, not to the conversation on disk."""
    big = "line of a file\n" * 400
    messages = [
        {"role": "user", "content": "read both"},
        {"role": "tool", "tool_name": "read_file", "content": big},
        # The second question starts a new turn: the first result is now old
        # enough to be shrunk, while the current turn's results are protected.
        {"role": "user", "content": "and the second one"},
        {"role": "assistant", "content": ""},
        {"role": "tool", "tool_name": "read_file", "content": big},
        {"role": "tool", "tool_name": "read_file", "content": big},
    ]
    monkeypatch.setitem(parth.state, "ctx", 2000)

    fitted = parth.fit_for_call(messages, "system", "context")

    assert messages[1]["content"] == big
    assert fitted[1]["content"] != big


def test_stream_reply_does_not_shrink_the_callers_history(parth, monkeypatch):
    big = "kept text " * 500
    messages = [{"role": "user", "content": "read it"},
                {"role": "tool", "tool_name": "read_file", "content": big}]
    monkeypatch.setitem(parth.state, "ctx", 2000)

    class FakeClient:
        def chat(self, **_kw):
            return iter([_chunk("ok")])

    monkeypatch.setattr(parth, "system_prompt", lambda: "stable")
    monkeypatch.setattr(parth, "context_message",
                        lambda *_a, **_k: {"role": "system", "content": "volatile"})
    monkeypatch.setattr(parth, "client", FakeClient())

    parth.stream_reply(messages)

    assert messages[1]["content"] == big


def test_ui_run_turn_fits_history_before_streaming(turn_harness, monkeypatch):
    P = turn_harness.P
    calls = []

    def spy(messages, system_text, ctx_text):
        calls.append((system_text, ctx_text))
        return messages

    class FakeClient:
        def chat(self, **_kw):
            return iter([_chunk("hi")])

    monkeypatch.setitem(turn_harness.STATE, "messages", [])
    monkeypatch.setitem(turn_harness.STATE, "summary", "")
    monkeypatch.setattr(P, "auto_web_context", lambda *_a, **_k: "")
    monkeypatch.setattr(P, "needs_web", lambda *_a, **_k: False)
    monkeypatch.setattr(P, "auto_file_context", lambda *_a, **_k: "")
    monkeypatch.setattr(P, "fit_for_call", spy)
    monkeypatch.setattr(P, "context_message",
                        lambda *_a, **_k: {"role": "system", "content": "volatile"})
    monkeypatch.setattr(P, "system_prompt", lambda: "stable")
    monkeypatch.setattr(P, "chat_stream", lambda **_kw: iter([_chunk("hi")]))

    turn_harness.run_turn("hello")

    assert calls and calls[0][0] == "stable"


# ------------------------------------------------- what Ollama really gave us
def test_effective_ctx_never_exceeds_the_loaded_window(parth, monkeypatch):
    """Ollama silently shrinks num_ctx; budgeting against the request loses text."""
    monkeypatch.setitem(parth.state, "ctx", 49152)
    monkeypatch.setattr(parth, "loaded_context", lambda: 32768)

    assert parth.effective_ctx() == 32768


def test_effective_ctx_trusts_the_request_when_nothing_is_loaded(parth, monkeypatch):
    monkeypatch.setitem(parth.state, "ctx", 16384)
    monkeypatch.setattr(parth, "loaded_context", lambda: 0)

    assert parth.effective_ctx() == 16384


def test_estimate_call_budget_plans_against_the_loaded_window(parth, monkeypatch):
    monkeypatch.setitem(parth.state, "ctx", 49152)
    monkeypatch.setitem(parth.state, "prompt_tokens", 0)
    monkeypatch.setattr(parth, "loaded_context", lambda: 16384)

    budget = parth.estimate_call_budget("system", "context")

    assert budget < 16384


# ------------------------------------------------- elision keeps a digest
def test_elided_tool_output_keeps_head_and_tail_and_says_it_was_real(parth):
    """A bare '[elided N chars]' reads as 'that never happened' and invites a re-read."""
    text = "FIRST LINE of the table\n" + "filler " * 400 + "\nLAST LINE total 42"
    messages = [
        {"role": "user", "content": "read it"},
        # An older turn's result: the one eligible for elision. The current
        # turn's results below are protected and must survive untouched.
        {"role": "tool", "tool_name": "read_file", "content": text},
        {"role": "user", "content": "read it again"},
        {"role": "assistant", "content": "",
         "tool_calls": [{"function": {"name": "read_file", "arguments": {}}}]},
        {"role": "tool", "tool_name": "read_file", "content": "newer"},
        {"role": "tool", "tool_name": "read_file", "content": "newest"},
    ]

    parth.fit_history(messages, budget=900)

    note = messages[1]["content"]
    assert note.startswith("[elided")
    assert "FIRST LINE" in note
    assert "LAST LINE" in note
    assert "was real" in note


# ------------------------------------------------- thinking must not eat the answer
def test_think_can_be_forced_off_for_one_call(parth, monkeypatch):
    monkeypatch.setitem(parth.state, "think", True)
    monkeypatch.setitem(parth.state, "think_ok", True)

    assert parth.think_kw() == {"think": True}
    assert parth.think_kw(False) == {"think": False}


def test_stream_reply_retries_without_thinking_when_it_answers_nothing(parth, monkeypatch):
    """A thinking model can spend the whole budget reasoning, then emit no answer."""
    calls = []

    class FakeClient:
        def chat(self, **kw):
            calls.append(kw.get("think"))
            return iter([_chunk("" if len(calls) == 1 else "answer")])

    monkeypatch.setitem(parth.state, "think", True)
    monkeypatch.setitem(parth.state, "think_ok", True)
    monkeypatch.setattr(parth, "system_prompt", lambda: "stable")
    monkeypatch.setattr(parth, "context_message",
                        lambda *_a, **_k: {"role": "system", "content": "volatile"})
    monkeypatch.setattr(parth, "fit_for_call", lambda m, *_a, **_k: m)
    monkeypatch.setattr(parth, "client", FakeClient())

    text, native = parth.stream_reply([{"role": "user", "content": "hello"}])

    assert calls == [True, False]
    assert text == "answer"
    assert native == []


# ------------------------------------------------- the thinking switch reaches the call
def _wire_turn(harness, monkeypatch, stream):
    """Point one PARTH turn at a fake model, with no real screen, web or disk access."""
    P = harness.P
    monkeypatch.setitem(harness.STATE, "messages", [])
    monkeypatch.setitem(harness.STATE, "summary", "")
    monkeypatch.setattr(P, "auto_image_for", lambda *_a, **_k: ("", "", ""))
    monkeypatch.setattr(P, "auto_web_context", lambda *_a, **_k: "")
    monkeypatch.setattr(P, "needs_web", lambda *_a, **_k: False)
    monkeypatch.setattr(P, "auto_file_context", lambda *_a, **_k: "")
    monkeypatch.setattr(P, "context_message",
                        lambda *_a, **_k: {"role": "system", "content": "volatile"})
    monkeypatch.setattr(P, "system_prompt", lambda: "stable")
    monkeypatch.setattr(P, "chat_stream", stream)


def test_chat_stream_forwards_think_off_for_one_call(parth, monkeypatch):
    seen = {}

    class FakeClient:
        def chat(self, **kw):
            seen.update(kw)
            return iter([_chunk("ok")])

    monkeypatch.setattr(parth, "client", FakeClient())
    monkeypatch.setitem(parth.state, "think", True)
    monkeypatch.setitem(parth.state, "think_ok", True)

    list(parth.chat_stream(model="m", messages=[], think=False))

    assert seen["think"] is False


def test_ui_run_turn_retries_without_thinking_when_it_answers_nothing(turn_harness, monkeypatch):
    P = turn_harness.P
    thinks = []

    def fake_stream(**kw):
        thinks.append(kw.get("think"))
        return iter([_chunk("" if len(thinks) == 1 else "answer")])

    _wire_turn(turn_harness, monkeypatch, fake_stream)
    monkeypatch.setitem(P.state, "think", True)
    monkeypatch.setitem(P.state, "think_ok", True)

    text, _trace = turn_harness.run_turn("hello")

    assert thinks == [None, False]
    assert text == "answer"


# ------------------------------------------------- a cut-off answer is finished, not dropped
def _tok_chunk(text, count):
    chunk = _chunk(text)
    chunk.eval_count = count
    return chunk


def test_ui_continues_an_answer_that_hits_the_reply_limit(turn_harness, monkeypatch):
    P = turn_harness.P
    calls = []

    def fake_stream(**kw):
        calls.append(kw)
        if len(calls) == 1:
            return iter([_tok_chunk("First half of the answer", P.MAX_REPLY_TOKENS)])
        return iter([_tok_chunk("and the rest.", 3)])

    _wire_turn(turn_harness, monkeypatch, fake_stream)

    text, _trace = turn_harness.run_turn("explain it")

    assert text == "First half of the answer\n\nand the rest."
    assert len(calls) == 2
    joined = " ".join(m.get("content", "") for m in calls[1]["messages"])
    assert "cut off" in joined          # told to continue, not to start over
    assert turn_harness.STATE["messages"][-1]["content"] == text


def test_a_finished_answer_is_not_continued_even_at_the_cap(turn_harness, monkeypatch):
    P = turn_harness.P
    calls = []

    def fake_stream(**kw):
        calls.append(kw)
        return iter([_tok_chunk("All done.", P.MAX_REPLY_TOKENS)])

    _wire_turn(turn_harness, monkeypatch, fake_stream)

    text, _trace = turn_harness.run_turn("hi")

    assert text == "All done."
    assert len(calls) == 1


def test_a_reply_that_stops_mid_sentence_is_recognised(parth):
    assert _looks_cut_off("the table shows") is True
    assert _looks_cut_off("that is the whole answer.") is False
    assert _looks_cut_off("") is False


def test_a_settled_partial_answer_is_not_continued_at_the_cap(turn_harness, monkeypatch):
    # The partial note ends "...and N more" - no sentence punctuation - so the
    # cut-off detector fired on policy text and _extend_answer asked the model
    # to continue a reply the settle rules had just replaced.
    calls = []

    def fake_stream(**kw):
        calls.append(kw)
        return iter([_tok_chunk("The notes cover", turn_harness.P.MAX_REPLY_TOKENS)])

    _wire_turn(turn_harness, monkeypatch, fake_stream)

    def fake_files(_query, _on_status=None, ledger=None):
        if ledger is not None:
            paths = [f"C:/notes/file{i}.txt" for i in range(10)]
            ledger.request(paths)
            ledger.note(paths[0], "app_preloaded_full", "app", 600)
            ledger.note(paths[1], "snippet", "app", 600)
        return "[FILES NOW - partial]"

    monkeypatch.setattr(turn_harness.P, "auto_file_context", fake_files)

    text, _trace = turn_harness.run_turn("summarise every file in this folder")

    assert len(calls) == 1                      # no continuation round
    assert text.endswith("and 1 more")           # the settled note, not a new piece
    assert "The notes cover" in text             # the answer itself is kept
