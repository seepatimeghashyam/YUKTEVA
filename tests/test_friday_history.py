"""A question about a past chat must be answered from saved chats, never invented.

Bug this pins down: in a fresh chat, "what did we talk about yesterday" produced
a made-up scene ("you walked in at 9:47 and asked about my personality"). The
saved chats said nothing of the kind.
"""

import json

import pytest
from parth_turn_harness import ParthTurnHarness


@pytest.fixture
def live_server(parth, monkeypatch):
    """Runtime turn harness with the real context_message, so [CHATS NOW] shows up."""
    harness = ParthTurnHarness(parth)
    monkeypatch.setitem(harness.P.state, "tools", True)
    return harness


class _Chunk:
    prompt_eval_count = 12
    eval_count = 4

    def __init__(self, content="", tool_calls=None):
        self.message = _Msg(content, tool_calls)


class _Msg:
    def __init__(self, content="", tool_calls=None):
        self.content = content
        self.tool_calls = tool_calls or []


class _Fn:
    def __init__(self, name, arguments):
        self.name = name
        self.arguments = arguments


class _Call:
    def __init__(self, name, arguments):
        self.function = _Fn(name, arguments)


def _scripted(*steps):
    """steps are (content, [(tool, args), ...]) tuples, one model call each."""
    calls = []

    def stream(**kw):
        calls.append(kw)
        content, tools = steps[len(calls) - 1]
        yield _Chunk(content, [_Call(n, a) for n, a in tools])

    stream.calls = calls
    return stream


def _save_chat(parth, title, messages):
    parth.CHATS_DIR.mkdir(parents=True, exist_ok=True)
    path = parth.CHATS_DIR / f"{title}.json"
    path.write_text(json.dumps({"id": title, "title": title, "updated": 1,
                                "messages": messages}), encoding="utf-8")
    return path


def test_it_refuses_to_invent_a_shared_scene(live_server, monkeypatch):
    stream = _scripted(
        ("Yesterday at 9:47 you walked in and asked me how it feels to be a laptop.", []))
    monkeypatch.setattr(live_server.P, "chat_stream", stream)

    reply, _ = live_server.run_turn("what did we talk about yesterday")

    assert reply == live_server.P.NO_HISTORY_REPLY
    assert "9:47" not in reply
    prompt = stream.calls[0]["messages"][-1]["content"]
    assert "[CHATS NOW" in prompt
    assert "never invent" in prompt.lower()


def test_a_saved_chat_supplies_the_answer(live_server, monkeypatch):
    _save_chat(live_server.P, "isa-notes", [
        {"role": "user", "content": "we covered the stack frame in unit 4"},
        {"role": "assistant", "content": "Yes, the stack frame holds the return address."},
    ])
    stream = _scripted(("We discussed the stack frame in unit 4.", []))
    monkeypatch.setattr(live_server.P, "chat_stream", stream)

    reply, _ = live_server.run_turn(
        "what did we talk about the stack frame last time")

    assert reply == "We discussed the stack frame in unit 4."
    prompt = stream.calls[0]["messages"][-1]["content"]
    assert "stack frame" in prompt
    assert live_server.P.NO_HISTORY_NOTE not in prompt


def test_a_concept_question_is_not_a_history_question(live_server):
    assert live_server.P.history_missing("do you remember the quadratic formula") is False
    assert live_server.P.history_missing("what did we talk about earlier") is False


def test_tools_off_means_no_refusal(live_server, monkeypatch):
    monkeypatch.setitem(live_server.P.state, "tools", False)
    stream = _scripted(("I can't look that up with tools switched off.", []))
    monkeypatch.setattr(live_server.P, "chat_stream", stream)

    reply, _ = live_server.run_turn("what did we talk about yesterday")

    assert reply != live_server.P.NO_HISTORY_REPLY


def test_a_session_summary_is_evidence_for_a_generic_recall(live_server, monkeypatch):
    monkeypatch.setitem(live_server.P.state, "summary",
                        "Earlier we discussed Unit 4: structure of computers.")
    assert live_server.P.history_missing("what did we talk about yesterday") is False


def test_one_shared_word_is_not_evidence(live_server):
    _save_chat(live_server.P, "unrelated", [
        {"role": "user", "content": "we fixed the layout of the page"}])

    assert live_server.P.history_missing(
        "do you remember when we fixed the pdf bug") is True


def test_a_search_chats_call_is_respected(live_server, monkeypatch):
    monkeypatch.setattr(live_server.P, "call_tool",
                        lambda name, args: "No past conversation matched 'that'.")
    stream = _scripted(
        ("", [("search_chats", {"query": "that"})]),
        ("I looked through the saved chats and found nothing about it.", []),
    )
    monkeypatch.setattr(live_server.P, "chat_stream", stream)

    reply, _ = live_server.run_turn("what did we talk about yesterday")

    assert "found nothing" in reply


def test_wider_history_phrasings_are_recognized(parth):
    phrasings = [
        "what did I tell you about stack frames",
        "did we ever discuss the stack frame",
        "have we talked about eigenvalues",
        "when did we cover eigenvalues",
        "remind me what we said about stack frames",
        "in our last chat we discussed eigenvalues",
        "what was our previous conversation about",
        "earlier today we talked about eigenvalues",
    ]

    for text in phrasings:
        assert parth._HISTORY_RX.search(text), text


def test_concept_questions_are_still_not_history(parth):
    for text in ("do you remember the quadratic formula",
                 "can you explain eigenvalues",
                 "what is a stack frame"):
        assert not parth._HISTORY_RX.search(text), text


def test_history_query_keeps_a_topic_after_many_words(live_server):
    filler = " ".join(f"filler{i}" for i in range(20))
    query = f"what did I tell you about {filler} stack frame"
    _save_chat(live_server.P, "Architecture", [
        {"role": "user", "content": "the stack frame holds the return address"},
    ])

    assert "stack frame" in live_server.P._history_query(query)
    assert live_server.P.history_missing(query) is False


# --------------------------------------------------------------------------- #
# B2: refuse only when the history is genuinely absent - the visible
# conversation and the persisted summary count as evidence too.
# --------------------------------------------------------------------------- #

def _topic_messages():
    return [
        {"role": "user", "content": "explain the stack frame"},
        {"role": "assistant", "content": "The stack frame holds the return address."},
        {"role": "user", "content": "what did we discuss about the stack frame earlier?"},
    ]


def test_the_visible_conversation_is_evidence(live_server, monkeypatch):
    monkeypatch.setitem(live_server.P.state, "tools", True)

    assert live_server.P.history_missing(
        "what did we discuss about the stack frame earlier?",
        _topic_messages()) is False


def test_the_current_question_is_not_its_own_evidence(live_server, monkeypatch):
    monkeypatch.setitem(live_server.P.state, "tools", True)

    # Only the current question names the topic: nothing earlier in the chat
    # and nothing saved, so the history really is absent.
    assert live_server.P.history_missing(
        "what did we discuss about the stack frame earlier?",
        [{"role": "user",
          "content": "what did we discuss about the stack frame earlier?"}]) is True


def test_a_summary_that_names_the_topic_is_evidence(live_server, monkeypatch):
    monkeypatch.setitem(live_server.P.state, "tools", True)
    monkeypatch.setitem(live_server.P.state, "summary",
                        "Earlier: we covered the stack frame in unit 4.")

    assert live_server.P.history_missing(
        "what did we discuss about the stack frame last time") is False


def test_an_unrelated_summary_is_not_evidence(live_server, monkeypatch):
    monkeypatch.setitem(live_server.P.state, "tools", True)
    monkeypatch.setitem(live_server.P.state, "summary",
                        "The person prefers tea over coffee.")

    assert live_server.P.history_missing(
        "what did we discuss about the stack frame last time") is True


def test_the_runtime_does_not_refuse_when_the_chat_already_has_it(
        live_server, monkeypatch):
    # B2 end to end: the answer is already in the visible conversation, so
    # the runtime must not replace the reply with NO_HISTORY_REPLY.
    live_server.STATE["messages"] = [
        {"role": "user", "content": "explain the stack frame"},
        {"role": "assistant",
         "content": "The stack frame holds the return address."},
    ]
    stream = _scripted(("We covered that earlier in this chat.", []))
    monkeypatch.setattr(live_server.P, "chat_stream", stream)

    reply, _ = live_server.run_turn(
        "what did we discuss about the stack frame earlier?")

    assert reply != live_server.P.NO_HISTORY_REPLY


def test_the_runtime_still_refuses_when_history_is_genuinely_absent(
        live_server, monkeypatch):
    stream = _scripted(("Yesterday you walked in at 9:47.", []))
    monkeypatch.setattr(live_server.P, "chat_stream", stream)

    reply, _ = live_server.run_turn("what did we talk about yesterday")

    assert reply == live_server.P.NO_HISTORY_REPLY
