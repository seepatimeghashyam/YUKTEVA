"""No filesystem or shell tool may be dispatched without a guard decision."""

import json

FRIDAY_TOOLS = ["list_files", "read_file", "search_docs", "write_file", "run_command"]
JARVIS_TOOLS = ["find_files", "project_map", "read_file", "write_file", "edit_file",
                "edit_many", "replace_all", "run_command"]


def _spy(monkeypatch, mod, seen):
    real = mod.guard.check

    def check(agent, tool, args, root, **kw):
        seen.append(tool)
        return real(agent, tool, args, root, **kw)

    monkeypatch.setattr(mod.guard, "check", check)


def test_every_friday_filesystem_tool_consults_the_guard(friday, monkeypatch):
    seen = []
    _spy(monkeypatch, friday, seen)

    for name in FRIDAY_TOOLS:
        friday.call_tool(name, {})

    assert set(FRIDAY_TOOLS) <= set(seen)


def test_every_jarvis_filesystem_tool_consults_the_guard(jarvis, monkeypatch):
    seen = []
    _spy(monkeypatch, jarvis, seen)

    for name in JARVIS_TOOLS:
        jarvis.call_tool(name, {})

    assert set(JARVIS_TOOLS) <= set(seen)


def test_a_denied_jarvis_command_never_runs(jarvis, monkeypatch):
    called = []
    monkeypatch.setitem(jarvis.DISPATCH, "run_command", lambda args: called.append(args))

    out = jarvis.call_tool("run_command", {"command": "rm -rf /"})

    assert out.startswith("ERROR: denied")
    assert called == []


def test_friday_records_the_decision_in_its_data_dir(friday, tmp_path):
    friday.call_tool("read_file", {"path": str(tmp_path / "a.txt")})

    lines = (friday.DATA_DIR / "audit.jsonl").read_text(encoding="utf-8").splitlines()
    event = json.loads(lines[-1])
    assert event["agent"] == "friday"
    assert event["tool"] == "read_file"
    assert event["decision"] == "allow"


def test_jarvis_records_the_decision_in_the_project_cache(jarvis, tmp_path):
    jarvis.call_tool("project_map", {"path": "."})

    lines = (tmp_path / ".jarvis" / "audit.jsonl").read_text(encoding="utf-8").splitlines()
    event = json.loads(lines[-1])
    assert event["agent"] == "jarvis"
    assert event["tool"] == "project_map"
