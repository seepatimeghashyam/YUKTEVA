"""B5: one logical tool call produces at most one approval prompt."""

import PARTH as P


def test_parth_guard_and_tool_level_prompts_collapse_to_one(parth, monkeypatch, tmp_path):
    parth.state.update(confirm=True, ui=False, tainted=False, cwd=tmp_path)
    prompts = []
    parth.state["confirm_ui"] = lambda prompt: prompts.append(prompt) or True
    ran = []

    def fake_run_command(args):
        if not P.ask_ok(f"Run command?\n{args['command']}"):
            return "Cancelled by user."
        ran.append(args["command"])
        return "done"

    monkeypatch.setitem(P.DISPATCH, "run_command", fake_run_command)

    out = P.call_tool("run_command", {"command": "echo hi"})

    assert ran == ["echo hi"]
    assert "done" in out
    assert len(prompts) == 1


def test_parth_denied_approval_runs_nothing_and_asks_once(parth, monkeypatch, tmp_path):
    parth.state.update(confirm=True, ui=False, tainted=False, cwd=tmp_path)
    prompts = []
    parth.state["confirm_ui"] = lambda prompt: prompts.append(prompt) or False
    ran = []

    def fake_run_command(args):
        if not P.ask_ok(f"Run command?\n{args['command']}"):
            return "Cancelled by user."
        ran.append(args["command"])
        return "done"

    monkeypatch.setitem(P.DISPATCH, "run_command", fake_run_command)

    out = P.call_tool("run_command", {"command": "echo hi"})

    assert ran == []
    assert "Confirmation needed" in out
    assert len(prompts) == 1


def test_parth_tool_level_write_prompts_once(parth, tmp_path):
    parth.state.update(confirm=True, ui=False, tainted=False, cwd=tmp_path)
    prompts = []
    parth.state["confirm_ui"] = lambda prompt: prompts.append(prompt) or True
    target = tmp_path / "note.txt"

    out = P.call_tool("write_file", {"path": str(target), "content": "hello\n"})

    assert target.read_text(encoding="utf-8") == "hello\n"
    assert out.startswith("Wrote")
    assert len(prompts) == 1


def test_parth_next_call_asks_again(parth, monkeypatch, tmp_path):
    parth.state.update(confirm=True, ui=False, tainted=False, cwd=tmp_path)
    prompts = []
    parth.state["confirm_ui"] = lambda prompt: prompts.append(prompt) or True
    monkeypatch.setitem(P.DISPATCH, "run_command", lambda a: "ok")

    P.call_tool("run_command", {"command": "echo one"})
    P.call_tool("run_command", {"command": "echo two"})

    assert len(prompts) == 2


def test_nala_guard_and_tool_level_prompts_collapse_to_one(nala, monkeypatch, tmp_path):
    nala.state.update(confirm=True, read_only=False, headless=False, root=tmp_path)
    prompts = []
    monkeypatch.setattr("builtins.input", lambda prompt: prompts.append(prompt) or "yes")
    ran = []

    def fake_run_command(args):
        if not nala.ask_ok(f"Run command?\n{args['command']}"):
            return "Cancelled by user."
        ran.append(args["command"])
        return "done"

    monkeypatch.setitem(nala.DISPATCH, "run_command", fake_run_command)

    out = nala.call_tool("run_command", {"command": "del thing.txt"})

    assert ran == ["del thing.txt"]
    assert "done" in out
    assert len(prompts) == 1


def test_nala_denied_approval_runs_nothing_and_asks_once(nala, monkeypatch, tmp_path):
    nala.state.update(confirm=True, read_only=False, headless=False, root=tmp_path)
    prompts = []
    monkeypatch.setattr("builtins.input", lambda prompt: prompts.append(prompt) or "no")
    ran = []
    monkeypatch.setitem(nala.DISPATCH, "run_command",
                        lambda a: ran.append(a) or "ran")

    out = nala.call_tool("run_command", {"command": "del thing.txt"})

    assert ran == []
    assert out.startswith("Cancelled:")
    assert len(prompts) == 1


def test_nala_next_call_asks_again(nala, monkeypatch, tmp_path):
    nala.state.update(confirm=True, read_only=False, headless=False, root=tmp_path)
    prompts = []
    monkeypatch.setattr("builtins.input", lambda prompt: prompts.append(prompt) or "yes")
    monkeypatch.setitem(nala.DISPATCH, "run_command", lambda a: "ok")

    nala.call_tool("run_command", {"command": "del a.txt"})
    nala.call_tool("run_command", {"command": "del b.txt"})

    assert len(prompts) == 2
