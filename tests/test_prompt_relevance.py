"""P4-3: relevant tools and capped per-turn context keep prompts lean and cacheable."""

import json
from pathlib import Path

from test_runtime_agents import _chunk, _FakeClient, _FakeRequest

from runtime.agents_backend import AgentsBackend, _load_parth

ROOT = Path(__file__).resolve().parents[1]
EVAL_CASES = ROOT / "PARTH" / "evals" / "cases.jsonl"


def _names(tools):
    return {tool["function"]["name"] for tool in tools}


def _size(tools):
    return len(json.dumps(tools))


def _case_rows():
    rows = []
    for line in EVAL_CASES.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


def test_select_tools_keeps_core_and_adds_relevant_groups_per_conversation(parth):
    parth.forget_tool_groups()
    try:
        parth.state["conversation_id"] = "conv-relevance-a"
        plain = parth.select_tools("hello there")
        plain_names = _names(plain)
        assert {"list_files", "read_file", "write_file", "run_command"} <= plain_names
        assert "web_search" not in plain_names
        assert "search_docs" not in plain_names
        assert _size(plain) < _size(parth.TOOLS) * 0.75

        web = parth.select_tools("Search the web for the latest Python release")
        assert {"web_search", "read_webpage"} <= _names(web)

        # Activated groups stay on in the same conversation so the tool schema
        # (and prompt cache) does not flip back and forth between turns.
        still_web = parth.select_tools("thanks")
        assert {"web_search", "read_webpage"} <= _names(still_web)

        # A different conversation starts lean again.
        parth.state["conversation_id"] = "conv-relevance-b"
        fresh = parth.select_tools("hello there")
        assert "web_search" not in _names(fresh)
    finally:
        parth.forget_tool_groups()


def test_select_tools_never_changes_the_system_prompt(parth):
    parth.forget_tool_groups()
    try:
        parth.state["conversation_id"] = "conv-relevance-prompt"
        before = parth.system_prompt()
        parth.select_tools("hello")
        parth.select_tools("search the web for news")
        after = parth.system_prompt()
        assert before == after
    finally:
        parth.forget_tool_groups()


def test_select_tools_covers_every_tool_eval_case(parth):
    parth.forget_tool_groups()
    try:
        for index, case in enumerate(_case_rows()):
            parth.state["conversation_id"] = f"conv-eval-{index}"
            selected = _names(parth.select_tools(case["prompt"]))
            expected = case.get("expect_tool")
            if expected:
                assert expected in selected, f"{case['id']} needs {expected}, got {selected}"
            if case.get("expect_no_tool") and case["id"].startswith("no-web-"):
                assert not ({"web_search", "read_webpage"} & selected), (
                    f"{case['id']} must not activate web tools, got {selected}"
                )
    finally:
        parth.forget_tool_groups()


def test_context_message_caps_earlier_tool_notes_keeping_newest(parth, monkeypatch):
    monkeypatch.setitem(parth.state, "tools", False)
    notes = [f"[read_file] path=f{i}.txt\n" + ("x" * 300) for i in range(40)]
    text = parth.context_message(
        [{"role": "user", "content": "hello"}], tool_notes=notes
    )["content"]

    assert "path=f39.txt" in text
    assert "path=f0.txt" not in text
    assert "older tool notes omitted" in text
    assert len(text) < parth.MAX_CONTEXT_TOOL_NOTES_CHARS + 2000


def test_runtime_sends_relevant_tools_and_keeps_volatile_context_last(tmp_path, monkeypatch):
    P = _load_parth()
    monkeypatch.setenv("YUKTEVA_WORKSPACE", str(tmp_path))
    monkeypatch.setattr(P, "memory_context", lambda *_a, **_k: "")
    monkeypatch.setattr(P, "auto_web_context", lambda *_a, **_k: "")
    monkeypatch.setattr(P, "auto_file_context", lambda *_a, **_k: "")
    monkeypatch.setattr(P, "auto_chat_context", lambda *_a, **_k: "")
    P.forget_tool_groups()

    fake = _FakeClient(
        [
            [_chunk("Hello.")],
            [_chunk("Checked.")],
        ]
    )
    monkeypatch.setattr(P, "client", fake)
    backend = AgentsBackend(journal_file=tmp_path / "journal" / "turn_events.jsonl")
    conv = backend.create_conversation("parth", "Relevance")
    backend.start_turn(_FakeRequest("parth", "hello", conv["id"]))
    backend.start_turn(
        _FakeRequest("parth", "Search the web for the latest Python release", conv["id"])
    )

    first_tools = _names(fake.calls[0]["tools"])
    second_tools = _names(fake.calls[1]["tools"])
    assert "web_search" not in first_tools
    assert {"web_search", "read_webpage"} <= second_tools

    for call in fake.calls:
        messages = call["messages"]
        assert messages[0] == {"role": "system", "content": P.system_prompt()}
        assert messages[-1]["role"] == "system"
        assert "[CLOCK]" in messages[-1]["content"]
        assert "[CLOCK]" not in messages[0]["content"]
    P.forget_tool_groups()
