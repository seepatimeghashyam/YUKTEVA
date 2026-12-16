"""A question about a past chat must be answered from saved chats, never invented.

Bug this pins down: in a fresh chat, "what did we talk about yesterday" produced
a made-up scene ("you walked in at 9:47 and asked about my personality"). The
saved chats said nothing of the kind.
"""

import json

import pytest

import friday_ui as ui


@pytest.fixture
def live_server(friday, monkeypatch):
    """run_turn with the real context_message, so [CHATS NOW] shows up."""
    monkeypatch.setattr(ui, "STATE", {"chat_id": None, "messages": [], "summary": ""})
    monkeypatch.setattr(ui, "persist_chat", lambda: None)
    monkeypatch.setitem(ui.F.state, "tools", True)
    return ui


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


def _save_chat(friday, title, messages):
    friday.CHATS_DIR.mkdir(parents=True, exist_ok=True)
    path = friday.CHATS_DIR / f"{title}.json"
    path.write_text(json.dumps({"id": title, "title": title, "updated": 1,
                                "messages": messages}), encoding="utf-8")
    return path


def test_it_refuses_to_invent_a_shared_scene(live_server, monkeypatch):
    stream = _scripted(
        ("Yesterday at 9:47 you walked in and asked me how it feels to be a laptop.", []))
    monkeypatch.setattr(live_server.F, "chat_stream", stream)

    reply, _ = live_server.run_turn("what did we talk about yesterday")

    assert reply == live_server.F.NO_HISTORY_REPLY
    assert "9:47" not in reply
    prompt = stream.calls[0]["messages"][-1]["content"]
    assert "[CHATS NOW" in prompt
    assert "never invent" in prompt.lower()


def test_a_saved_chat_supplies_the_answer(live_server, monkeypatch):
    _save_chat(live_server.F, "isa-notes", [
        {"role": "user", "content": "we covered the stack frame in unit 4"},
        {"role": "assistant", "content": "Yes, the stack frame holds the return address."},
    ])
    stream = _scripted(("We discussed the stack frame in unit 4.", []))
    monkeypatch.setattr(live_server.F, "chat_stream", stream)

    reply, _ = live_server.run_turn(
        "what did we talk about the stack frame last time")

    assert reply == "We discussed the stack frame in unit 4."
    prompt = stream.calls[0]["messages"][-1]["content"]
    assert "stack frame" in prompt
    assert live_server.F.NO_HISTORY_NOTE not in prompt


def test_a_concept_question_is_not_a_history_question(live_server):
    assert live_server.F.history_missing("do you remember the quadratic formula") is False
    assert live_server.F.history_missing("what did we talk about earlier") is False


def test_tools_off_means_no_refusal(live_server, monkeypatch):
    monkeypatch.setitem(live_server.F.state, "tools", False)
    stream = _scripted(("I can't look that up with tools switched off.", []))
    monkeypatch.setattr(live_server.F, "chat_stream", stream)

    reply, _ = live_server.run_turn("what did we talk about yesterday")

    assert reply != live_server.F.NO_HISTORY_REPLY


def test_a_session_summary_is_evidence_for_a_generic_recall(live_server, monkeypatch):
    monkeypatch.setitem(live_server.F.state, "summary",
                        "Earlier we discussed Unit 4: structure of computers.")
    assert live_server.F.history_missing("what did we talk about yesterday") is False


def test_one_shared_word_is_not_evidence(live_server):
    _save_chat(live_server.F, "unrelated", [
        {"role": "user", "content": "we fixed the layout of the page"}])

    assert live_server.F.history_missing(
        "do you remember when we fixed the pdf bug") is True


def test_a_search_chats_call_is_respected(live_server, monkeypatch):
    monkeypatch.setattr(live_server.F, "call_tool",
                        lambda name, args: "No past conversation matched 'that'.")
    stream = _scripted(
        ("", [("search_chats", {"query": "that"})]),
        ("I looked through the saved chats and found nothing about it.", []),
    )
    monkeypatch.setattr(live_server.F, "chat_stream", stream)

    reply, _ = live_server.run_turn("what did we talk about yesterday")

    assert "found nothing" in reply
