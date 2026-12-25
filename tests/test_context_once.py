"""Automatic per-turn context is retrieved once and reused across tool rounds (E4)."""


class _Msg:
    def __init__(self, content="", tool_calls=None):
        self.content = content
        self.tool_calls = tool_calls or []


class _Chunk:
    prompt_eval_count = 12
    eval_count = 4

    def __init__(self, content="", tool_calls=None):
        self.message = _Msg(content, tool_calls)


class _Fn:
    def __init__(self, name, arguments):
        self.name = name
        self.arguments = arguments


class _Call:
    def __init__(self, name, arguments):
        self.function = _Fn(name, arguments)


def test_context_message_uses_auto_context_without_retrieving(parth, monkeypatch):
    calls = []

    for name in (
        "memory_context",
        "auto_web_context",
        "auto_file_context",
        "auto_chat_context",
    ):
        monkeypatch.setattr(
            parth,
            name,
            lambda *_a, _n=name, **_k: calls.append(_n) or "SHOULD NOT APPEAR",
        )
    ledger = parth.EvidenceLedger()
    ledger.note("a.txt", "tool_read_full", "read_file", 12)

    text = parth.context_message(
        [{"role": "user", "content": "hello"}],
        ledger=ledger,
        auto_context={
            "memory": "remembered beta",
            "web": "[WEB NOW] marker web",
            "files": "[FILES NOW] marker files",
            "chats": "[CHATS NOW] marker chats",
            "chat_found": True,
        },
    )["content"]

    assert calls == []
    assert "remembered beta" in text
    assert "[WEB NOW] marker web" in text
    assert "[FILES NOW] marker files" in text
    assert "[CHATS NOW] marker chats" in text
    assert "tool_read_full" in text
    assert "SHOULD NOT APPEAR" not in text


def test_runtime_retrieves_auto_context_once_per_turn_and_keeps_ledger_live(
    parth, turn_harness, tmp_path, monkeypatch
):
    counts = {"memory": 0, "web": 0, "files": 0, "chats": 0}

    def memory(_query):
        counts["memory"] += 1
        return "remembered alpha"

    def web(_query):
        counts["web"] += 1
        return "[WEB NOW] marker web"

    def files(_query, on_status=None, ledger=None):
        counts["files"] += 1
        if ledger is not None:
            ledger.note("notes/a.txt", "opening", "app", 10)
        return "[FILES NOW] marker files"

    def chats(_query):
        counts["chats"] += 1
        return "[CHATS NOW] marker chats"

    monkeypatch.setattr(parth, "memory_context", memory)
    monkeypatch.setattr(parth, "auto_web_context", web)
    monkeypatch.setattr(parth, "auto_file_context", files)
    monkeypatch.setattr(parth, "auto_chat_context", chats)
    target = tmp_path / "a.txt"
    target.write_text("alpha beta gamma", encoding="utf-8")
    monkeypatch.setattr(
        parth, "call_tool", lambda _name, _args: "alpha beta gamma"
    )

    calls = []

    def stream(**kw):
        calls.append(kw)
        if len(calls) == 1:
            yield _Chunk("", [_Call("read_file", {"path": str(target)})])
        else:
            yield _Chunk("Done after reading.")

    monkeypatch.setattr(parth, "chat_stream", stream)

    reply, trace = turn_harness.run_turn("hello there")

    assert reply == "Done after reading."
    assert [t["tool"] for t in trace] == ["read_file"]
    assert counts == {"memory": 1, "web": 1, "files": 1, "chats": 1}
    assert len(calls) == 2
    first_context = calls[0]["messages"][-1]["content"]
    second_context = calls[1]["messages"][-1]["content"]
    for marker in (
        "remembered alpha",
        "[WEB NOW] marker web",
        "[FILES NOW] marker files",
        "[CHATS NOW] marker chats",
    ):
        assert marker in first_context
        assert marker in second_context
    # The ledger line is live: the tool read in round 1 appears in round 2.
    assert "tool_read_full" not in first_context
    assert "tool_read_full" in second_context


def test_history_settlement_reuses_the_turn_chat_lookup(
    parth, turn_harness, monkeypatch
):
    counts = {"memory": 0, "web": 0, "files": 0, "chats": 0}
    monkeypatch.setattr(
        parth, "memory_context", lambda _q: counts.__setitem__("memory", counts["memory"] + 1) or ""
    )
    monkeypatch.setattr(
        parth, "auto_web_context", lambda _q: counts.__setitem__("web", counts["web"] + 1) or ""
    )
    monkeypatch.setattr(
        parth,
        "auto_file_context",
        lambda *_a, **_k: counts.__setitem__("files", counts["files"] + 1) or "",
    )

    def chats(_q):
        counts["chats"] += 1
        return "[CHATS NOW] marker chats"

    monkeypatch.setattr(parth, "auto_chat_context", chats)

    def stream(**_kw):
        yield _Chunk("Here is what we discussed.")

    monkeypatch.setattr(parth, "chat_stream", stream)

    reply, _ = turn_harness.run_turn("what did we talk about yesterday")

    assert reply == "Here is what we discussed."
    assert counts == {"memory": 1, "web": 1, "files": 1, "chats": 1}
