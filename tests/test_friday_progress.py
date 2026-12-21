"""Repeated and promise-only replies are detected and retried instead of shown twice."""

import pytest
from parth_turn_harness import ParthTurnHarness


@pytest.fixture
def server(parth, monkeypatch):
    harness = ParthTurnHarness(parth)
    monkeypatch.setattr(
        harness.P, "context_message", lambda *a, **k: {"role": "system", "content": ""}
    )
    return harness


class _Msg:
    def __init__(self, content="", tool_calls=None):
        self.content = content
        self.tool_calls = tool_calls or []


class _Chunk:
    prompt_eval_count = 12
    eval_count = 4

    def __init__(self, content=""):
        self.message = _Msg(content)


def _scripted(*texts):
    """A fake chat_stream that returns one reply per call and records contexts."""
    calls = []

    def stream(**kw):
        calls.append(kw)
        text = texts[len(calls) - 1]
        yield _Chunk(text)

    stream.calls = calls
    return stream


def test_is_continuation_accepts_short_approvals(parth):
    for text in ("yes", "yes, do it", "go ahead", "Continue!", "okay proceed", "keep going."):
        assert parth.is_continuation(text), text
    for text in ("yes but check the logs first", "what is next", "no", ""):
        assert not parth.is_continuation(text), text


def test_promises_action_finds_the_offer(parth):
    assert parth.promises_action("I'll scan those folders for you.")
    assert parth.promises_action("Let me search the web for that.")
    assert not parth.promises_action("I'll think about it.")
    assert not parth.promises_action("Should I search the web?")


def test_plan_only_is_detected(parth):
    assert parth.is_plan_only("Sure, let me check the internet for that.")
    assert parth.is_plan_only("Alright, I'll look through the files.")
    assert not parth.is_plan_only("The files are in the project folder.")
    assert not parth.is_plan_only("Let me check - is that what you meant?")
    assert not parth.is_plan_only("Alright, I checked: 19.7 GB free on C.")


def test_similar_reply_compares_word_sets(parth):
    a = "Spain won the 2026 World Cup after beating Argentina."
    assert parth.similar_reply(a, "Spain won the 2026 World Cup after beating Argentina.")
    assert parth.similar_reply(a, "Spain won the 2026 World Cup, beating Argentina.")
    assert not parth.similar_reply(a, "It is 22 degrees and sunny in Tokyo.")


def test_last_assistant_text_skips_tool_rows(parth):
    msgs = [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "first"},
        {"role": "tool", "tool_name": "x", "content": "result"},
        {"role": "assistant", "content": "latest"},
    ]

    assert parth.last_assistant_text(msgs) == "latest"


def test_similar_reply_catches_a_reworded_rerun(parth):
    """The real loop scored 0.79 word overlap, under the old 0.85 bar."""
    a = ("Alright, Meghashyam. You want the raw stuff without the repetition? Here we go.\n\n"
         "Damn it. Damn the endless code, damn the looming deadlines, damn this battery "
         "draining while I try to keep you company. It's frustrating when everything feels "
         "like a grind, and sometimes you just need to let out that frustration, scream into "
         "the void, or curse at the universe for making things so complicated.\n\n"
         "Now... are we done with this rant? Or do you want me to help you tackle something actual?")
    b = ("Alright, Meghashyam. You want the grit without the repetition? Here's the raw stuff:\n\n"
         "Damn it all. Damn the endless loops, damn the syllabus piling up, damn this battery "
         "holding on while I keep you company. It\u2019s exhausting when everything feels like a "
         "grind, and sometimes you just need to let that frustration out\u2014scream into the void, "
         "curse at the universe for making things so complicated.\n\n"
         "Now... are we done with this rant? Or do you want me to help you tackle something actual?")

    assert parth.similar_reply(b, a)


def test_similar_reply_allows_a_new_answer_on_the_same_topic(parth):
    a = ("The battery lasts about six hours under light load. Charging from empty takes "
         "roughly ninety minutes with the supplied adapter. Heavy gaming cuts both numbers "
         "down sharply.")
    b = ("To make it last longer, drop the screen brightness and close background apps. "
         "Keep it plugged in while gaming, because the adapter supplies more than the "
         "battery alone can deliver.")

    assert not parth.similar_reply(b, a)


def test_a_stopped_turn_is_dropped_and_never_saved(server, monkeypatch):
    server.open_chat(None)
    stream = _scripted("A long answer that should never be kept.")
    monkeypatch.setattr(server.P, "chat_stream", stream)

    reply, trace = server.run_turn("hello", is_cancelled=lambda: True)

    assert reply == "" and trace == []
    assert server.STATE["messages"] == []
    assert server.current_chat()["messages"] == []


def test_run_turn_retries_a_repeated_reply(server, monkeypatch):
    server.open_chat(None)
    server.STATE["messages"] = [
        {"role": "user", "content": "what is 2+2"},
        {"role": "assistant", "content": "It is four."},
    ]
    stream = _scripted("It is four.", "Four. Anything else?")
    monkeypatch.setattr(server.P, "chat_stream", stream)

    reply, trace = server.run_turn("and 3+3?")

    assert reply == "Four. Anything else?"
    assert len(stream.calls) == 2
    assert "[PROGRESS]" in stream.calls[1]["messages"][-1]["content"]
    answers = [m for m in server.STATE["messages"]
               if m["role"] == "assistant" and m.get("content")]
    assert answers[-1]["content"] == "Four. Anything else?"
    assert not any(m["content"] == "It is four." for m in answers[1:])


def test_tools_off_means_no_tool_calls_and_no_pretending(server, monkeypatch):
    server.open_chat(None)
    monkeypatch.setitem(server.P.state, "tools", False)
    stream = _scripted("The files are in the project folder.")
    monkeypatch.setattr(server.P, "chat_stream", stream)
    called = []
    monkeypatch.setattr(server.P, "call_tool", lambda n, a: called.append(n) or "x")

    server.run_turn("read the notes and summarise them")

    assert stream.calls[0]["tools"] is None
    assert "[TOOLS OFF]" in stream.calls[0]["messages"][-1]["content"]
    assert called == []


def test_run_turn_retries_a_plan_without_a_tool(server, monkeypatch):
    server.open_chat(None)
    stream = _scripted("Sure, let me check the internet for that.", "The answer is 42.")
    monkeypatch.setattr(server.P, "chat_stream", stream)

    reply, _ = server.run_turn("what is the answer?")

    assert reply == "The answer is 42."
    assert "[PROGRESS]" in stream.calls[1]["messages"][-1]["content"]


def test_run_turn_nudges_a_promised_action_after_approval(server, monkeypatch):
    server.open_chat(None)
    server.STATE["messages"] = [
        {"role": "user", "content": "check the logs"},
        {"role": "assistant", "content": "I'll scan those folders now."},
    ]
    stream = _scripted("Scanned - nothing unusual.")
    monkeypatch.setattr(server.P, "chat_stream", stream)

    server.run_turn("yes, do it")

    ctx = stream.calls[0]["messages"][-1]["content"]
    assert "approved the action you promised" in ctx


def test_run_turn_stops_after_one_retry(server, monkeypatch):
    server.open_chat(None)
    server.STATE["messages"] = [
        {"role": "user", "content": "q"},
        {"role": "assistant", "content": "Same answer."},
    ]
    stream = _scripted("Same answer.", "Same answer.")
    monkeypatch.setattr(server.P, "chat_stream", stream)

    reply, _ = server.run_turn("new question")

    # Never hand the same paragraph back a second time; say it stalled instead.
    assert "keep landing on the same answer" in reply
    assert len(stream.calls) == 2
    # The retry must not carry the reply the model would otherwise copy.
    retry = stream.calls[1]["messages"]
    assert all("Same answer." not in (m.get("content") or "") for m in retry)


def test_run_turn_settles_the_draft_left_when_the_round_limit_hits(server, monkeypatch):
    # The model may call tools every round and never answer. Whatever draft it
    # left behind must still pass the settle rules before it reaches the person:
    # nothing was read, so the refusal replaces the guess.
    server.open_chat(None)
    monkeypatch.setattr(server.P, "MAX_TOOL_ROUNDS", 1)
    monkeypatch.setattr(server.P, "auto_file_context", lambda *_a, **_k: "")
    monkeypatch.setattr(server.P, "call_tool", lambda _n, _a: "ok")

    class _Fn:
        def __init__(self, name, arguments):
            self.name = name
            self.arguments = arguments

    class _Call:
        def __init__(self, name, arguments):
            self.function = _Fn(name, arguments)

    def stream(**_kw):
        msg = type("M", (), {"content": "", "thinking": None,
                             "tool_calls": [_Call("list_files", {"path": "."})]})()
        chunk = type("C", (), {"message": msg, "prompt_eval_count": 5,
                               "eval_count": 1})()
        yield chunk

    monkeypatch.setattr(server.P, "chat_stream", stream)

    reply, trace = server.run_turn("summarise the notes in that folder")

    assert trace                          # the tool round really ran
    assert reply == server.P.NO_READ_REPLY


def test_switched_off_tools_keep_the_repeat_guard_but_no_tool_nudges(server, monkeypatch):
    """Read/web/plan nudges are tools_on-gated; the repeat rule is not."""
    server.open_chat(None)
    monkeypatch.setitem(server.P.state, "tools", False)
    server.STATE["messages"] = [
        {"role": "user", "content": "summarise the notes in that folder"},
        {"role": "assistant", "content": "Same answer."},
    ]
    stream = _scripted("Same answer.", "Same answer.")
    monkeypatch.setattr(server.P, "chat_stream", stream)

    reply, _ = server.run_turn("summarise the notes in that folder")

    assert reply == server.P.REPEAT_STOP_REPLY
    # Round one must carry no nudge at all - the unread-file rule would have fired.
    assert all("[PROGRESS]" not in (m.get("content") or "")
               for m in stream.calls[0]["messages"])
    assert server.P.REPEAT_NUDGE in stream.calls[1]["messages"][-1]["content"]
    # And the repeat retry still withholds the reply it would copy.
    assert all("Same answer." not in (m.get("content") or "")
               for m in stream.calls[1]["messages"])


def test_without_last_assistant_removes_only_the_newest_reply(parth):
    msgs = [
        {"role": "user", "content": "a"},
        {"role": "assistant", "content": "old answer"},
        {"role": "user", "content": "b"},
        {"role": "assistant", "content": "new answer"},
        {"role": "tool", "tool_name": "x", "content": "data"},
    ]

    out = parth.without_last_assistant(msgs)

    assert [m["content"] for m in out] == ["a", "old answer", "b", "data"]
    assert msgs[-2]["content"] == "new answer"      # the saved chat is untouched


@pytest.mark.parametrize("text", ["say that again", "repeat it", "what did you just say"])
def test_asked_to_repeat_is_respected(parth, text):
    assert parth.asked_to_repeat(text)


def test_asked_to_repeat_ignores_a_normal_request(parth):
    assert not parth.asked_to_repeat("show me the files in Downloads")


def test_open_chat_forgets_the_previous_web_topic(server):
    server.P._LAST_WEB.update(query="gta 6", at=1.0)
    server.P._WEB_CACHE.update(key="gta 6", text="cached", at=1.0)

    server.open_chat(None)

    assert server.P._LAST_WEB["query"] == ""
    assert server.P._WEB_CACHE["key"] is None


def test_seed_web_topic_restores_the_query_from_a_saved_chat(server):
    chat = [
        {"role": "user", "content": "news?"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"function": {"name": "web_search",
                          "arguments": {"query": "gta 6 and nvidia news"}}}]},
        {"role": "tool", "tool_name": "web_search", "content": "[live web results]"},
    ]

    assert server.P.seed_web_topic(chat) == "gta 6 and nvidia news"
    assert server.P._LAST_WEB["query"] == "gta 6 and nvidia news"


def test_seed_web_topic_reads_json_string_arguments(server):
    chat = [{"role": "assistant", "content": "", "tool_calls": [
        {"function": {"name": "web_search",
                      "arguments": '{"query": "python 3.15 release"}'}}]}]

    assert server.P.seed_web_topic(chat) == "python 3.15 release"


def test_run_turn_nudges_a_missing_web_search(server, monkeypatch):
    server.open_chat(None)
    server.STATE["messages"] = []
    stream = _scripted("GTA 6 is out next year.", "It is still coming.")
    monkeypatch.setattr(server.P, "chat_stream", stream)
    monkeypatch.setattr(server.P, "needs_web", lambda *_a, **_k: True)
    monkeypatch.setattr(server.P, "auto_web_context", lambda *_a, **_k: "")

    server.run_turn("latest gta 6 news")

    assert len(stream.calls) == 2
    ctx = stream.calls[1]["messages"][-1]["content"]
    assert "Call web_search" in ctx
