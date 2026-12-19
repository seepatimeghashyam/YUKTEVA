"""One permission decision before a tool touches the filesystem.

The rules are deliberately narrow: the user's own documents stay readable, but
credential stores and operating-system directories are never opened, and a
confirmed turn is told when a write would leave the workspace.
"""

import json
from pathlib import Path

import guard


def _decision(tool, args, root, confirm=False, audit_dir=None):
    return guard.check("test", tool, args, root, confirm=confirm, audit_dir=audit_dir)


def test_a_read_inside_the_workspace_is_allowed(tmp_path):
    d = _decision("read_file", {"path": str(tmp_path / "notes.txt")}, tmp_path)

    assert d.allow and not d.ask and not d.deny


def test_a_read_outside_the_workspace_is_still_allowed(tmp_path):
    d = _decision("read_file", {"path": str(tmp_path.parent / "shared.pdf")}, tmp_path)

    assert d.allow and not d.ask


def test_the_ssh_private_key_is_denied(tmp_path):
    target = Path.home() / ".ssh" / "id_rsa"
    d = _decision("read_file", {"path": str(target)}, tmp_path)

    assert d.deny
    assert "protected" in d.reason


def test_a_credential_file_name_is_denied_anywhere(tmp_path):
    d = _decision("read_file", {"path": str(tmp_path / "nested" / "id_ed25519")}, tmp_path)

    assert d.deny


def test_a_write_outside_the_workspace_only_asks_when_confirmation_is_on(tmp_path):
    outside = tmp_path.parent / "elsewhere.py"

    quiet = _decision("write_file", {"path": str(outside)}, tmp_path, confirm=False)
    asked = _decision("write_file", {"path": str(outside)}, tmp_path, confirm=True)

    assert quiet.allow and not quiet.ask
    assert asked.ask and "outside the workspace" in asked.reason


def test_a_command_is_asked_for_when_confirmation_is_on(tmp_path):
    d = _decision("run_command", {"command": "git status"}, tmp_path, confirm=True)

    assert d.ask and not d.deny


def test_a_command_touching_system32_is_denied(tmp_path):
    d = _decision("run_command", {"command": "type C:\\Windows\\System32\\config\\SAM"}, tmp_path)

    assert d.deny


def test_a_destructive_command_is_denied(tmp_path):
    for command in ("rm -rf /", "rm -fr /", "rm -r -f /", "rm --recursive --force /",
                    "diskpart", "format c:", "shutdown /s", "cmd /c rm -rf /"):
        d = _decision("run_command", {"command": command}, tmp_path)
        assert d.deny, command


def test_format_like_mentions_are_not_flagged(tmp_path):
    for command in (".format(1)", "--format=csv", "echo --format=csv",
                     "icacls file", "Takeown file"):
        d = _decision("run_command", {"command": command}, tmp_path)
        assert not d.deny, command
        assert not d.ask, command


def test_a_risky_workspace_delete_is_asked_not_denied(tmp_path):
    for command in ("del something", "rmdir build", "Remove-Item file",
                    "erase temp.txt", "rm -rf ./build",
                    "cmd /c del something",
                    'powershell -Command "Remove-Item file"',
                    "cd build && rmdir /s /q ."):
        d = _decision("run_command", {"command": command}, tmp_path)
        assert not d.deny, command
        assert d.ask, command


def test_mentions_inside_other_commands_are_not_risky(tmp_path):
    for command in ("echo del something", 'echo "Remove-Item file"', "python -m format"):
        d = _decision("run_command", {"command": command}, tmp_path)
        assert not d.deny, command
        assert not d.ask, command


def test_a_glob_is_not_treated_as_a_target_path(tmp_path):
    d = _decision("replace_all", {"path": "**/*.py", "old": "a", "new": "b"}, tmp_path)

    assert d.allow


def test_the_audit_line_has_a_digest_and_no_file_contents(tmp_path):
    log = tmp_path / "audit"
    secret = "hunter2 and a private note"
    _decision("write_file", {"path": str(tmp_path / "a.txt"), "content": secret},
              tmp_path, audit_dir=log)

    line = (log / "audit.jsonl").read_text(encoding="utf-8").strip()
    event = json.loads(line)
    assert event["tool"] == "write_file"
    assert event["decision"] == "allow"
    assert len(event["args"]) == 16
    assert secret not in line


def test_resolve_expands_a_relative_path_and_home(tmp_path):
    assert guard.resolve(tmp_path, "a.txt") == (tmp_path / "a.txt").resolve()
    assert guard.resolve(tmp_path, "~/a.txt") == (Path.home() / "a.txt").resolve()


def test_a_denied_tool_never_reaches_the_function(parth, monkeypatch):
    called = []
    monkeypatch.setitem(parth.DISPATCH, "read_file", lambda args: called.append(args))
    out = parth.call_tool("read_file", {"path": str(Path.home() / ".ssh" / "id_rsa")})

    assert out.lower().startswith("tool error: denied")
    assert called == []
