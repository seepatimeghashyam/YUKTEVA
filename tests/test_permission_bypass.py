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


def test_every_parth_filesystem_tool_consults_the_guard(parth, monkeypatch):
    seen = []
    _spy(monkeypatch, parth, seen)

    for name in PARTH_TOOLS:
        parth.call_tool(name, {})

    assert set(PARTH_TOOLS) <= set(seen)


def test_every_nala_filesystem_tool_consults_the_guard(nala, monkeypatch):
    seen = []
    _spy(monkeypatch, nala, seen)

    for name in NALA_TOOLS:
        nala.call_tool(name, {})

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
