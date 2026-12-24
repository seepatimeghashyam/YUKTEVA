"""FRIDAY P-1/P-2/P-3: placeholder guard, compaction, and body outside the cached prefix."""

import PARTH as P


def test_placeholder_arguments_are_rejected(monkeypatch):
    monkeypatch.setitem(P.DISPATCH, "read_file", lambda a: "should not run")

    out = P.call_tool("read_file", {"path": "<path>"})

    assert out.startswith("Tool error") and "placeholder" in out


def test_real_arguments_run(monkeypatch):
    monkeypatch.setitem(P.DISPATCH, "read_file", lambda a: "ok")

    assert P.call_tool("read_file", {"path": "C:/real.txt"}) == "ok"


def test_prompt_is_the_assistant_not_the_laptop_body(monkeypatch):
    monkeypatch.setattr(P, "read_persona", lambda: "")
    monkeypatch.setattr(P, "read_memory", lambda: "")

    prompt = P.system_prompt()
    low = prompt.lower()

    assert "mind of this laptop" not in low
    assert "machine is your body" not in low
    assert "[body now]" not in low
    assert "full access" in low and "powershell" in low
    assert not hasattr(P, "body_message")


def test_system_prompt_is_identical_between_turns(monkeypatch):
    monkeypatch.setattr(P, "read_persona", lambda: "persona text")
    monkeypatch.setitem(P.state, "cwd", "C:/one")

    first = P.system_prompt()
    monkeypatch.setitem(P.state, "cwd", "C:/two")
    second = P.system_prompt()

    assert first == second
    assert "C:/one" not in first and "C:/two" not in second


def test_system_prompt_uses_the_configured_user_note(monkeypatch):
    monkeypatch.setattr(P, "read_persona", lambda: "persona text")
    monkeypatch.setattr(P, "USER_NOTE", "CSE student at RVCE")

    assert "CSE student at RVCE" in P.system_prompt()


def test_system_prompt_forbids_inventing_shared_history(monkeypatch):
    """Two [RECALL] items are not 'years of late-night debugging together'."""
    monkeypatch.setattr(P, "read_persona", lambda: "")

    prompt = P.system_prompt().lower()

    assert "no shared history to claim" in prompt
    assert "do not invent past" in prompt


def test_system_prompt_never_narrates_before_a_tool_runs(monkeypatch):
    """A reply may not claim a read, a run, or a known value before the tool output."""
    monkeypatch.setattr(P, "read_persona", lambda: "")

    prompt = P.system_prompt()

    assert "Never narrate before a tool has run" in prompt
    assert "Call the tool first, then describe the result." in prompt


def test_system_prompt_says_when_you_are_not_sure(monkeypatch):
    """Claims about materials, files, commands, dates, versions or numbers need evidence."""
    monkeypatch.setattr(P, "read_persona", lambda: "")

    prompt = P.system_prompt()

    assert "You are not reliable on facts you did not establish" in prompt
    assert "say you are unsure or do not know instead of guessing." in prompt


def test_clock_cwd_and_summary_live_in_the_volatile_message(monkeypatch):
    monkeypatch.setattr(P, "memory_context", lambda q="": "")
    monkeypatch.setattr(P, "_ram_warning", lambda: "[HOST LOAD] busy")
    monkeypatch.setattr(P, "auto_web_context", lambda q="": "")
    monkeypatch.setattr(P, "auto_file_context", lambda q, **k: "")
    monkeypatch.setattr(P, "auto_chat_context", lambda q="": "")
    monkeypatch.setattr(P, "body_status", lambda: "CPU 99%; GPU 95% load, 73 C")
    monkeypatch.setitem(P.state, "cwd", "C:/work")

    text = P.context_message([{"role": "user", "content": "hi"}],
                             summary="we planned the rewrite")["content"]

    assert "[CLOCK]" in text
    assert "[WORKING DIR] C:/work" in text
    assert "we planned the rewrite" in text
    assert "[HOST LOAD] busy" in text
    assert "[BODY NOW]" not in text
    assert "CPU 99%" not in text and "GPU 95%" not in text


def test_compact_keeps_recent_turns(monkeypatch):
    monkeypatch.setattr(P, "summarize", lambda old, previous="": "summary")
    messages = []
    for i in range(P.MAX_TURNS_KEPT + 3):
        messages.append({"role": "user", "content": f"u{i}"})
        messages.append({"role": "assistant", "content": f"a{i}"})

    out = P.compact(messages)

    assert len([m for m in out if m["role"] == "user"]) == P.MAX_TURNS_KEPT
    assert P.state["summary"] == "summary"


def test_text_json_tool_call_is_extracted():
    calls, clean = P.extract_tool_calls('{"name": "read_file", "arguments": {"path": "notes.txt"}}')

    assert calls == [("read_file", {"path": "notes.txt"})]
    assert clean == ""


def test_pseudo_call_in_fence_is_extracted():
    calls, clean = P.extract_tool_calls('```\nread_file "notes.txt"\n```')

    assert calls == [("read_file", {"path": "notes.txt"})]
    assert "read_file" not in clean


def test_pseudo_call_with_parentheses_is_extracted():
    calls, _ = P.extract_tool_calls('```\nrun_command("dir")\n```')

    assert calls == [("run_command", {"command": "dir"})]


def test_plain_prose_is_not_a_tool_call():
    calls, clean = P.extract_tool_calls("read_file is one of my tools, and it works well.")

    assert calls == []
    assert clean.startswith("read_file is one")


def test_backticked_call_inside_prose_is_not_executed():
    text = 'Use `run_command("dir")` to see the files.'
    calls, clean = P.extract_tool_calls(text)

    assert calls == []
    assert clean == text


def test_two_backticked_calls_without_prose_are_not_treated_as_one():
    calls, _ = P.extract_tool_calls('`read_file "a.txt"` and `read_file "b.txt"`')

    assert calls == []


def test_whole_reply_backticked_call_is_executed():
    calls, clean = P.extract_tool_calls('`run_command("dir")`')

    assert calls == [("run_command", {"command": "dir"})]
    assert clean == ""


def test_json_call_example_in_prose_is_not_executed():
    text = (
        'For example, this JSON calls read_file: '
        '{"name": "read_file", "arguments": {"path": "notes.txt"}} '
        "but it is only an illustration."
    )
    calls, clean = P.extract_tool_calls(text)

    assert calls == []
    assert clean == text


def test_json_call_inside_fenced_code_example_is_not_executed():
    text = (
        "Here is an example:\n"
        "```python\n"
        '{"name": "run_command", "arguments": {"command": "rm -rf build"}}\n'
        "```\n"
        "Never run it unless the user asks."
    )
    calls, _clean = P.extract_tool_calls(text)

    assert calls == []


def test_pseudo_call_fence_with_surrounding_prose_is_not_executed():
    text = (
        "This is what a call looks like:\n"
        "```\n"
        'run_command("dir")\n'
        "```\n"
        "The assistant should only call tools when needed."
    )
    calls, _clean = P.extract_tool_calls(text)

    assert calls == []


def test_fence_with_mixed_explanation_and_call_is_not_executed():
    text = (
        "```\n"
        "# example only\n"
        'read_file "notes.txt"\n'
        "```"
    )
    calls, _clean = P.extract_tool_calls(text)

    assert calls == []


def test_pseudo_call_fence_with_language_tag_is_not_executed():
    calls, _clean = P.extract_tool_calls(
        '```python\nrun_command("dir")\n```'
    )

    assert calls == []


class _Chunk:
    def __init__(self, text):
        self.message = type("M", (), {"content": text, "tool_calls": []})()


def test_chat_stream_retries_once_without_think(monkeypatch):
    calls = []

    class _Client:
        def chat(self, **kw):
            calls.append(kw)
            if len(calls) == 1:
                raise TypeError("unexpected keyword argument 'think'")
            return iter([_Chunk("ok")])

    monkeypatch.setattr(P, "client", _Client())
    monkeypatch.setitem(P.state, "think_ok", True)
    monkeypatch.setitem(P.state, "think", True)

    out = "".join(c.message.content for c in P.chat_stream(model="m", messages=[]))

    assert out == "ok"
    assert len(calls) == 2
    assert "think" not in calls[1]


def test_live_printer_hides_a_fenced_command_call():
    out = []
    p = P.LivePrinter(emit=out.append)

    for piece in ("Let me check. ", "```", "run_command", '("dir")', "```"):
        p.feed(piece)
    p.finish()

    assert "".join(out).strip() == "Let me check."


def test_live_printer_hides_a_text_tool_call():
    out = []
    p = P.LivePrinter(emit=out.append)

    p.feed('Let me look. {"name": "list_files", "arguments": {}}')
    p.finish()

    assert "".join(out).strip() == "Let me look."


def test_live_printer_flushes_plain_text():
    out = []
    p = P.LivePrinter(emit=out.append)

    p.feed("hello ")
    p.feed("world")
    p.finish()

    assert "".join(out) == "hello world"


# --------------------------------------------------------------------------- #
# N4: a backup name resolved to the second must never overwrite an earlier one.
# --------------------------------------------------------------------------- #


def _freeze_module_datetime(module, monkeypatch):
    """Make ``module.datetime.now()`` return one fixed instant."""
    from datetime import datetime as real_datetime

    frozen = real_datetime(2026, 1, 2, 3, 4, 5)

    class _FrozenDatetime:
        @staticmethod
        def now():
            return frozen

    monkeypatch.setattr(module, "datetime", _FrozenDatetime)
    return frozen


def test_rapid_writes_keep_every_backup(parth, tmp_path, monkeypatch):
    _freeze_module_datetime(P, monkeypatch)
    target = tmp_path / "notes.txt"
    target.write_text("v1", encoding="utf-8")

    P.write_file(str(target), "v2")
    P.write_file(str(target), "v3")

    backups = list(P.BACKUP_DIR.iterdir())
    assert len(backups) == 2
    assert sorted(b.read_text(encoding="utf-8") for b in backups) == ["v1", "v2"]


def test_rapid_vibe_switches_keep_every_backup(parth, tmp_path, monkeypatch):
    persona = tmp_path / "persona.md"
    personas = tmp_path / "personas"
    personas.mkdir()
    (personas / "calm.md").write_text("calm persona", encoding="utf-8")
    (personas / "sharp.md").write_text("sharp persona", encoding="utf-8")
    persona.write_text("original persona", encoding="utf-8")
    monkeypatch.setattr(P, "PERSONA_FILE", persona)
    monkeypatch.setattr(P, "PERSONA_DIR", personas)
    _freeze_module_datetime(P, monkeypatch)

    assert P.set_vibe("calm")[0] is True
    assert P.set_vibe("sharp")[0] is True

    backups = list(P.BACKUP_DIR.glob("persona-*.md"))
    assert len(backups) == 2
    assert sorted(b.read_text(encoding="utf-8") for b in backups) == [
        "calm persona",
        "original persona",
    ]
