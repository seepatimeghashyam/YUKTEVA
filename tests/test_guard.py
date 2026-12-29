"""One permission decision before a tool touches the filesystem.

The rules are deliberately narrow: the user's own documents stay readable, but
credential stores and operating-system directories are never opened, and a
confirmed turn is told when a write would leave the workspace.
"""

import json
import os
from pathlib import Path

import pytest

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


# --------------------------------------------------------------------------- #
# S3: automatic execution is limited to a strict read-only allowlist.
# --------------------------------------------------------------------------- #


def test_a_read_only_command_runs_without_asking(tmp_path):
    for command in (
        "dir",
        "cat notes.txt",
        "Get-Content notes.txt",
        "git status",
        "grep -rn TODO .",
        "echo hello",
        "type a.txt | findstr secret",
    ):
        d = _decision("run_command", {"command": command}, tmp_path, confirm=False)

        assert d.allow, command
        assert not d.ask and not d.deny, command


def test_unknown_mutating_or_interpreter_commands_ask_when_confirm_is_off(tmp_path):
    for command in (
        "git push",
        "pip install requests",
        "curl https://example.com",
        'python -c "import os; os.remove(\'x\')"',
        'node -e "require(\'fs\').unlinkSync(\'x\')"',
        "perl -e 'unlink q(x)'",
        "icacls file",
        "Takeown file",
        "C:/tools/deploy.exe run",
    ):
        d = _decision("run_command", {"command": command}, tmp_path, confirm=False)

        assert not d.deny, command
        assert d.ask, command


def test_wrappers_chains_and_encoded_forms_never_bypass_the_prompt(tmp_path):
    for command in (
        "cmd.exe /c dir",
        "cmd /c del /s /q build",
        "powershell -EncodedCommand SQBFAFgA",
        "powershell -Command Get-Date",
        "bash -c 'rm -rf build'",
        "dir && git push",
        "git status && curl https://example.com",
        "dir & rm -rf build",
        "echo hi > notes.txt",
        "echo $(rm -rf /)",
        "echo `rm -rf /`",
    ):
        d = _decision("run_command", {"command": command}, tmp_path, confirm=False)

        assert d.ask, command


def test_a_catastrophic_command_is_still_denied_not_prompted(tmp_path):
    d = _decision("run_command", {"command": "cmd /c rm -rf /"}, tmp_path,
                  confirm=False)

    assert d.deny and not d.ask


def test_a_command_touching_system32_is_denied(tmp_path):
    d = _decision("run_command", {"command": "type C:\\Windows\\System32\\config\\SAM"}, tmp_path)

    assert d.deny


def test_a_destructive_command_is_denied(tmp_path):
    for command in ("rm -rf /", "rm -fr /", "rm -r -f /", "rm --recursive --force /",
                    "diskpart", "format c:", "shutdown /s", "cmd /c rm -rf /"):
        d = _decision("run_command", {"command": command}, tmp_path)
        assert d.deny, command


def test_format_like_mentions_are_not_denied(tmp_path):
    # Nothing here is catastrophic, but only allowlisted read-only commands
    # run on their own; the rest ask for confirmation.
    for command in (".format(1)", "--format=csv", "icacls file", "Takeown file"):
        d = _decision("run_command", {"command": command}, tmp_path)
        assert not d.deny, command
        assert d.ask, command

    d = _decision("run_command", {"command": "echo --format=csv"}, tmp_path)
    assert d.allow


def test_a_risky_workspace_delete_is_asked_not_denied(tmp_path):
    for command in ("del something", "rmdir build", "Remove-Item file",
                    "erase temp.txt", "rm -rf ./build",
                    "cmd /c del something",
                    'powershell -Command "Remove-Item file"',
                    "cd build && rmdir /s /q ."):
        d = _decision("run_command", {"command": command}, tmp_path)
        assert not d.deny, command
        assert d.ask, command


def test_mentions_inside_other_commands_are_not_catastrophic(tmp_path):
    # `echo` is on the read-only allowlist, so it runs even when its words
    # look dangerous; an interpreter is not allowlisted and asks.
    for command in ("echo del something", 'echo "Remove-Item file"'):
        d = _decision("run_command", {"command": command}, tmp_path)
        assert not d.deny, command
        assert d.allow, command

    d = _decision("run_command", {"command": "python -m format"}, tmp_path)
    assert not d.deny
    assert d.ask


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


def test_protected_path_text_arguments_are_not_denied(tmp_path):
    for command in (
        r"echo C:\Windows\System32",
        'rg "C:/Windows/System32" docs',
        'git log --grep "C:/Windows/System32"',
        'findstr /c:"C:/Windows/System32" docs',
    ):
        d = _decision("run_command", {"command": command}, tmp_path)
        assert not d.deny, command
        assert d.allow, command


def test_protected_path_operands_are_resolved_and_denied(tmp_path):
    for command in (
        r"type C:\Windows\System32\config\SAM",
        "type /etc/passwd",
        r"echo hi > C:\Windows\System32\evil.txt",
    ):
        d = _decision("run_command", {"command": command}, tmp_path)
        assert d.deny, command


@pytest.mark.skipif(os.name != "nt", reason="8.3 aliases are Windows-only")
def test_protected_path_8_3_short_name_is_resolved(tmp_path):
    d = _decision(
        "run_command",
        {"command": r"type C:\PROGRA~1\YUKTEVA\secret.txt"},
        tmp_path,
    )
    assert d.deny


def test_ambiguous_read_only_path_operands_ask(tmp_path, monkeypatch):
    monkeypatch.delenv("YUKTEVA_UNSET_AUDIT", raising=False)
    for command in (
        r"type %YUKTEVA_UNSET_AUDIT%\secret.txt",
        "type notes*.txt",
    ):
        d = _decision("run_command", {"command": command}, tmp_path)
        assert not d.deny, command
        assert d.ask, command


def test_single_ampersand_is_a_command_separator(tmp_path):
    for command in ("echo hi&rm -rf /", "echo hi & rm -rf /"):
        d = _decision("run_command", {"command": command}, tmp_path)
        assert d.deny, command

    d = _decision("run_command", {"command": "echo hi&dir"}, tmp_path)
    assert d.allow, d.reason


def test_deep_wrapper_nesting_fails_closed_as_deny(tmp_path):
    nested = "rm -rf /"
    for _ in range(5):
        nested = f"cmd /c {nested}"
    d = _decision("run_command", {"command": nested}, tmp_path)
    assert d.deny, nested

    too_deep = "dir"
    for _ in range(12):
        too_deep = f"cmd /c {too_deep}"
    d = _decision("run_command", {"command": too_deep}, tmp_path)
    assert d.deny, too_deep


def test_a_denied_tool_never_reaches_the_function(parth, monkeypatch):
    called = []
    monkeypatch.setitem(parth.DISPATCH, "read_file", lambda args: called.append(args))
    out = parth.call_tool("read_file", {"path": str(Path.home() / ".ssh" / "id_rsa")})

    assert out.lower().startswith("tool error: denied")
    assert called == []


# --------------------------------------------------------------------------- #
# S5: a study sandbox confines every path to the linked subject folder.
# --------------------------------------------------------------------------- #


def _sandbox(tool, args, root, **kw):
    return guard.check("test", tool, args, root, sandbox=True, **kw)


def test_sandbox_denies_paths_outside_the_linked_folder(tmp_path):
    root = tmp_path / "subject"
    root.mkdir()

    escapes = (
        ("write_file", {"path": str(tmp_path / "escape.txt")}),
        ("write_file", {"path": "../escape.txt"}),
        ("read_file", {"path": str(tmp_path.parent / "secret.txt")}),
        ("list_files", {"path": ".."}),
        ("ocr_pdf", {"path": str(root / "scan.pdf"),
                     "output": str(tmp_path / "out.txt")}),
    )
    for tool, args in escapes:
        d = _sandbox(tool, args, root)
        assert d.deny, (tool, args)

    # Even with confirmation on, the sandbox denies instead of prompting.
    d = _sandbox("write_file", {"path": "../escape.txt"}, root, confirm=True)
    assert d.deny


def test_sandbox_allows_paths_inside_the_linked_folder(tmp_path):
    root = tmp_path / "subject"
    root.mkdir()
    (root / "unit5.txt").write_text("x", encoding="utf-8")

    for tool, args in (
        ("write_file", {"path": "unit5.txt"}),
        ("read_file", {"path": "unit5.txt"}),
        ("list_files", {}),
    ):
        d = _sandbox(tool, args, root)
        assert d.allow and not d.ask and not d.deny, (tool, args)


def test_sandbox_denies_commands_that_name_an_escape(tmp_path):
    root = tmp_path / "subject"
    root.mkdir()

    for command in (
        "type ../secret.txt",
        f"type {tmp_path / 'secret.txt'}",
        "cd ..",
        "echo x > ../notes.txt",
    ):
        d = _sandbox("run_command", {"command": command}, root)
        assert d.deny, command


def test_sandbox_keeps_the_normal_command_flow(tmp_path):
    root = tmp_path / "subject"
    root.mkdir()

    # A read-only command that stays inside runs on its own.
    d = _sandbox("run_command", {"command": "type unit5.txt"}, root)
    assert d.allow and not d.ask

    # A non-read-only command that is not an escape still asks, not denies.
    d = _sandbox("run_command", {"command": "git push"}, root)
    assert d.ask and not d.deny


def test_without_the_sandbox_flag_outside_paths_are_unchanged(tmp_path):
    # Regular (non-study) behaviour: an outside write asks only when the
    # person asked for confirmations, and never denies.
    d = _decision("write_file", {"path": str(tmp_path.parent / "elsewhere.py")},
                  tmp_path, confirm=False)
    assert d.allow and not d.deny


def test_workspace_boundary_denies_resolved_command_and_write_escapes(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    outside = tmp_path / "secret.txt"
    outside.write_text("secret", encoding="utf-8")

    for command in (
        f"type ../{outside.name}",
        f"cat '{outside}'",
        f"cmd /c type ../{outside.name}",
        f"sh -c 'cat ../{outside.name}'",
    ):
        d = guard.check(
            "test", "run_command", {"command": command}, root,
            workspace_boundary=True,
        )
        assert d.deny, command
        assert "outside the workspace" in d.reason

    write = guard.check(
        "test", "write_file", {"path": "../escape.txt"}, root,
        workspace_boundary=True,
    )
    assert write.deny and "outside the workspace" in write.reason

    # External reads remain allowed; the agent layer marks them untrusted.
    read = guard.check(
        "test", "read_file", {"path": str(outside)}, root,
        workspace_boundary=True,
    )
    assert not read.deny


def test_parth_passes_the_sandbox_flag_through(parth, tmp_path, monkeypatch):
    root = tmp_path / "subject"
    root.mkdir()
    called = []
    monkeypatch.setitem(parth.state, "cwd", root)
    monkeypatch.setitem(parth.state, "confirm", False)
    monkeypatch.setitem(parth.state, "sandbox", True)
    monkeypatch.setitem(parth.DISPATCH, "write_file",
                        lambda args: called.append(args) or "wrote")

    out = parth.call_tool("write_file", {"path": str(tmp_path / "escape.txt"),
                                         "content": "x"})

    assert out.lower().startswith("tool error: denied")
    assert "sandbox" in out.lower()
    assert called == []
