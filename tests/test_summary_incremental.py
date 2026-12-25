"""E1: per-conversation summaries extend incrementally and use the chat num_ctx."""

from types import SimpleNamespace


def test_compact_incremental_extends_previous_summary(parth, monkeypatch):
    calls = []

    def fake_summarize(old, previous=""):
        calls.append(([m["content"] for m in old], previous))
        joined = ",".join(m["content"] for m in old if m["role"] == "user")
        return (previous + "|" if previous else "") + joined

    monkeypatch.setattr(parth, "summarize", fake_summarize)
    messages = []
    for i in range(parth.MAX_TURNS_KEPT + 3):
        messages.append({"role": "user", "content": f"u{i}"})
        messages.append({"role": "assistant", "content": f"a{i}"})

    kept, summary, covered = parth.compact_incremental(messages, "", 0)

    assert len([m for m in kept if m["role"] == "user"]) == parth.MAX_TURNS_KEPT
    assert summary == "u0,u1,u2"
    assert covered == 6
    assert len(calls) == 1

    # One more turn: only the newly old message is summarized, with the previous
    # summary passed in rather than re-summarizing the whole history.
    messages.extend([
        {"role": "user", "content": "u-new"},
        {"role": "assistant", "content": "a-new"},
    ])
    kept2, summary2, covered2 = parth.compact_incremental(messages, summary, covered)

    assert len(calls) == 2
    assert calls[1] == (["u3", "a3"], summary)
    assert summary2 == "u0,u1,u2|u3"
    assert covered2 == 8
    assert len([m for m in kept2 if m["role"] == "user"]) == parth.MAX_TURNS_KEPT

    # Same history again: no extra summarization call.
    _, summary3, covered3 = parth.compact_incremental(messages, summary2, covered2)
    assert len(calls) == 2
    assert summary3 == summary2 and covered3 == covered2


def test_summarize_uses_conversation_num_ctx(parth, monkeypatch):
    seen = {}

    def fake_chat_once(**kwargs):
        seen.update(kwargs)
        return SimpleNamespace(message=SimpleNamespace(content="- bullet"))

    monkeypatch.setattr(parth, "chat_once", fake_chat_once)
    monkeypatch.setitem(parth.state, "ctx", 16384)

    out = parth.summarize([{"role": "user", "content": "hello"}], "")

    assert out == "- bullet"
    assert seen["options"]["num_ctx"] == 16384
