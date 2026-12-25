"""No filesystem or shell tool may be dispatched without a guard decision."""

import json

PARTH_TOOLS = ["list_files", "read_file", "search_docs", "write_file", "run_command"]
NALA_TOOLS = ["find_files", "project_map", "read_file", "write_file", "edit_file",
                "edit_many", "replace_all", "run_command"]


def _spy(monkeypatch, mod, seen):
    real = mod.guard.check

    def check(agent, tool, args, root, **kw):
        seen.append(tool)
        return real(agent, tool, args, root, **kw)

    monkeypatch.setattr(mod.guard, "check", check)


def test_every_parth_filesystem_tool_consults_the_guard(parth, monkeypatch, tmp_path):
    seen = []
    _spy(monkeypatch, parth, seen)
    target = tmp_path / "a.txt"
    target.write_text("a", encoding="utf-8")
    args = {
        "list_files": {"path": str(tmp_path)},
        "read_file": {"path": str(target)},
        "search_docs": {"query": "note"},
        "write_file": {"path": str(target), "content": "b"},
        "run_command": {"command": "echo hi"},
    }
    # Argument validation rejects missing arguments before the guard runs; this
    # test is about the guard boundary for valid calls, not argument errors.
    for name in PARTH_TOOLS:
        monkeypatch.setitem(parth.DISPATCH, name, lambda _a: "ok")
        out = parth.call_tool(name, args[name])
        assert not out.startswith("Tool error: invalid_arguments"), out

    assert set(PARTH_TOOLS) <= set(seen)


def test_every_nala_filesystem_tool_consults_the_guard(nala, monkeypatch, tmp_path):
    seen = []
    _spy(monkeypatch, nala, seen)
    target = tmp_path / "a.txt"
    target.write_text("a", encoding="utf-8")
    args = {
        "find_files": {"pattern": "*.py"},
        "project_map": {},
        "read_file": {"path": str(target)},
        "write_file": {"path": str(target), "content": "b"},
        "edit_file": {"path": str(target), "old": "a", "new": "b"},
        "edit_many": {"edits": [{"path": str(target), "start": 1, "end": 1, "new": "b"}]},
        "replace_all": {"path": str(target), "old": "a", "new": "b"},
        "run_command": {"command": "echo hi"},
    }
    for name in NALA_TOOLS:
        monkeypatch.setitem(nala.DISPATCH, name, lambda _a: "ok")
        out = nala.call_tool(name, args[name])
        assert not out.startswith("ERROR: invalid_arguments"), out

    assert set(NALA_TOOLS) <= set(seen)


def test_a_denied_nala_command_never_runs(nala, monkeypatch):
    called = []
    monkeypatch.setitem(nala.DISPATCH, "run_command", lambda args: called.append(args))

    out = nala.call_tool("run_command", {"command": "rm -rf /"})

    assert out.startswith("ERROR: denied")
    assert called == []


def test_parth_records_the_decision_in_its_data_dir(parth, tmp_path):
    parth.call_tool("read_file", {"path": str(tmp_path / "a.txt")})

    lines = (parth.DATA_DIR / "audit.jsonl").read_text(encoding="utf-8").splitlines()
    event = json.loads(lines[-1])
    assert event["agent"] == "parth"
    assert event["tool"] == "read_file"
    assert event["decision"] == "allow"


def test_nala_records_the_decision_in_the_project_cache(nala, tmp_path):
    nala.call_tool("project_map", {"path": "."})

    lines = (tmp_path / ".jarvis" / "audit.jsonl").read_text(encoding="utf-8").splitlines()
    event = json.loads(lines[-1])
    assert event["agent"] == "nala"
    assert event["tool"] == "project_map"
