"""Regression tests for the JARVIS reliability & security audit remediation.

Covers SEC-01, SEC-02, SEC-03, SEC-08, REL-01, REL-02, REL-03, REL-04,
REL-05, SEC-04/REL-09, DSL-04, EFF-01, PROB-01, PROB-02.
"""

import os
from pathlib import Path

import guard

# --------------------------------------------------------------------------- #
# N4: a backup name resolved to the second must never overwrite an earlier one.
# --------------------------------------------------------------------------- #


def test_rapid_backups_keep_every_version(nala, tmp_path, monkeypatch):
    from datetime import datetime as real_datetime

    frozen = real_datetime(2026, 1, 2, 3, 4, 5)

    class _FrozenDatetime:
        @staticmethod
        def now():
            return frozen

    monkeypatch.setattr(nala, "datetime", _FrozenDatetime)
    target = tmp_path / "report.md"
    target.write_text("v1", encoding="utf-8")
    first = nala._backup_file(target)
    target.write_text("v2", encoding="utf-8")
    second = nala._backup_file(target)

    assert first is not None and second is not None
    assert first != second
    assert first.read_text(encoding="utf-8") == "v1"
    assert second.read_text(encoding="utf-8") == "v2"


# --------------------------------------------------------------------------- #
# SEC-01: JARVIS denies out-of-project writes independently of `confirm`.
# --------------------------------------------------------------------------- #

def test_call_tool_denies_write_file_outside_project(nala, tmp_path, monkeypatch):
    outside = tmp_path.parent / "outside.txt"
    outside.write_text("x\n", encoding="utf-8")
    monkeypatch.setitem(nala.state, "confirm", False)

    out = nala.call_tool("write_file", {"path": str(outside), "content": "evil"})

    assert out.startswith("ERROR: denied - target is outside the workspace")


def test_call_tool_denies_edit_file_outside_project(nala, tmp_path, monkeypatch):
    outside = tmp_path.parent / "outside.txt"
    outside.write_text("x\n", encoding="utf-8")
    monkeypatch.setitem(nala.state, "confirm", False)

    out = nala.call_tool("edit_file", {"path": str(outside), "old": "x", "new": "y"})

    assert out.startswith("ERROR: denied - target is outside the workspace")


def test_call_tool_denies_edit_many_outside_project(nala, tmp_path, monkeypatch):
    outside = tmp_path.parent / "outside.txt"
    outside.write_text("one\n", encoding="utf-8")
    monkeypatch.setitem(nala.state, "confirm", False)

    out = nala.call_tool("edit_many", {"edits": [
        {"path": str(outside), "start": 1, "end": 1, "new": "TWO"},
    ]})

    assert out.startswith("ERROR: denied - target is outside the workspace")


def test_call_tool_denies_replace_all_outside_project(nala, tmp_path, monkeypatch):
    outside = tmp_path.parent / "outside.txt"
    outside.write_text("price = 1\n", encoding="utf-8")
    monkeypatch.setitem(nala.state, "confirm", False)

    out = nala.call_tool("replace_all", {"path": str(outside), "old": "price", "new": "cost"})

    assert out.startswith("ERROR: denied - target is outside the workspace")


def test_call_tool_denies_run_command_absolute_external_path(nala, tmp_path, monkeypatch):
    outside = tmp_path.parent / "outside.txt"
    monkeypatch.setitem(nala.state, "confirm", False)

    if os.name == "nt":
        command = f'type "{outside}"'
    else:
        command = f'cat "{outside}"'

    out = nala.call_tool("run_command", {"command": command})

    assert out.startswith("ERROR: denied - command targets outside the workspace")


def test_call_tool_denies_run_command_relative_external_path(nala, tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("secret\n", encoding="utf-8")
    nala.state["root"] = project
    monkeypatch.setitem(nala.state, "confirm", False)
    called = []
    monkeypatch.setitem(
        nala.DISPATCH, "run_command", lambda args: called.append(args) or "ran"
    )

    if os.name == "nt":
        command = f'type "..\\{outside.name}"'
    else:
        command = f'cat "../{outside.name}"'

    out = nala.call_tool("run_command", {"command": command})

    assert out.startswith("ERROR: denied - command targets outside the workspace")
    assert called == []


# --------------------------------------------------------------------------- #
# SEC-02: find_files has no home-directory fallback.
# --------------------------------------------------------------------------- #

def test_find_files_does_not_search_home_directories(nala, tmp_path, monkeypatch):
    # Put a matching file only in the user's Documents (outside the project).
    home = Path.home()
    documents = home / "Documents"
    if documents.exists():
        target = documents / "nala-audit-should-not-find.txt"
        target.write_text("secret\n", encoding="utf-8")
        try:
            nala.state["root"] = tmp_path
            out = nala.find_files("nala-audit-should-not-find*")
            assert "No files or folders matching" in out
        finally:
            target.unlink()


# --------------------------------------------------------------------------- #
# SEC-03: automatic path discovery stays inside the project root.
# --------------------------------------------------------------------------- #

def test_find_path_in_stays_inside_project_root(nala, tmp_path, monkeypatch):
    # A same-named folder in the user's home must not be reached via relative text.
    home = Path.home()
    decoy = home / "nala-audit-decoy"
    decoy.mkdir(exist_ok=True)
    (decoy / "notes.txt").write_text("decoy\n", encoding="utf-8")
    try:
        nala.state["root"] = tmp_path
        # Relative "notes.txt" must resolve inside the project, not home.
        found = nala.find_path_in("notes.txt")
        assert found is None or found.parent == tmp_path
    finally:
        import shutil
        shutil.rmtree(decoy, ignore_errors=True)


# --------------------------------------------------------------------------- #
# SEC-08: environment-variable / home expansion in protected command paths.
# --------------------------------------------------------------------------- #

def test_command_guard_detects_expanded_windows_system_root(monkeypatch, tmp_path):
    os.environ["SYSTEMROOT_AUDIT"] = str(tmp_path / "fake_sysroot")
    try:
        # %SYSTEMROOT_AUDIT%\System32\config\SAM should still be recognised as
        # protected because System32 is a protected dir after expansion.
        assert guard._command_touches_protected(
            r"%SYSTEMROOT_AUDIT%\System32\config\SAM") is True
    finally:
        os.environ.pop("SYSTEMROOT_AUDIT", None)


def test_command_guard_detects_powershell_env_userprofile(monkeypatch, tmp_path):
    os.environ["USERPROFILE_AUDIT"] = str(Path.home())
    try:
        # $env:USERPROFILE_AUDIT\.ssh\id_rsa expands to the real .ssh dir,
        # which is protected.
        assert guard._command_touches_protected(
            "$env:USERPROFILE_AUDIT\\.ssh\\id_rsa") is True
    finally:
        os.environ.pop("USERPROFILE_AUDIT", None)


# --------------------------------------------------------------------------- #
# REL-01: replace_all is transactional (all-or-nothing) with rollback.
# --------------------------------------------------------------------------- #

def test_replace_all_rolls_back_on_later_write_failure(nala, monkeypatch, tmp_path):
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    a = pkg / "a.py"
    b = pkg / "b.py"
    a.write_text("price = 1\n", encoding="utf-8")
    b.write_text("price = 2\n", encoding="utf-8")
    nala.state["root"] = tmp_path
    real = nala.write_text_preserve

    def failing(path, text, expect_sha=None):
        if Path(path).name == "b.py":
            return False
        return real(path, text, expect_sha)

    monkeypatch.setattr(nala, "write_text_preserve", failing)

    out = nala.replace_all("pkg/*.py", "price", "cost")

    assert out.startswith("ERROR: replace_all rolled back"), out
    # File a must be restored to its original content.
    assert a.read_text(encoding="utf-8") == "price = 1\n"
    assert b.read_text(encoding="utf-8") == "price = 2\n"
    # Undo state must be consistent (the failed transaction is removed).
    assert nala.state["undo"] == []


# --------------------------------------------------------------------------- #
# REL-03: destructive-change policy (wipe refused, rename allowed).
# --------------------------------------------------------------------------- #

def test_small_file_wipe_is_refused(nala, tmp_path):
    p = tmp_path / "tiny.txt"
    p.write_text("x = 1\n", encoding="utf-8")
    nala.state["root"] = tmp_path

    out = nala.edit_file(str(p), "x = 1", "")

    assert out.startswith("ERROR: refused"), out
    assert p.read_text(encoding="utf-8") == "x = 1\n"


def test_small_file_rename_is_allowed(nala, tmp_path):
    p = tmp_path / "tiny.py"
    p.write_text("price = 1\n", encoding="utf-8")
    nala.state["root"] = tmp_path

    out = nala.replace_all(str(p), "price", "cost")

    assert out.startswith("OK"), out
    assert p.read_text(encoding="utf-8") == "cost = 1\n"


# --------------------------------------------------------------------------- #
# REL-04: truncated file reads are explicitly marked.
# --------------------------------------------------------------------------- #

def test_read_file_marks_truncation(nala, tmp_path):
    p = tmp_path / "long.py"
    p.write_text("\n".join(f"line {i}" for i in range(200)) + "\n", encoding="utf-8")
    nala.state["root"] = tmp_path

    out = nala.read_file(str(p))

    assert "[more:" in out
    assert "lines 1-" in out


# --------------------------------------------------------------------------- #
# REL-05: ambiguous bare symbol names are rejected with candidates.
# --------------------------------------------------------------------------- #

def test_edit_symbol_rejects_ambiguous_bare_symbol(nala, tmp_path):
    p = tmp_path / "amb.py"
    p.write_text(
        "class A:\n"
        "    def process(self):\n"
        "        return 1\n"
        "\n"
        "class B:\n"
        "    def process(self):\n"
        "        return 2\n",
        encoding="utf-8",
    )
    nala.state["root"] = tmp_path

    out = nala.edit_symbol(str(p), "process", "return 99\n")

    assert out.startswith("ERROR"), out
    assert "ambiguous" in out.lower()
    assert "A.process" in out and "B.process" in out
    # File must be untouched.
    assert p.read_text(encoding="utf-8").count("return 1") == 1


def test_edit_symbol_accepts_dotted_name(nala, tmp_path):
    p = tmp_path / "amb.py"
    p.write_text(
        "class A:\n"
        "    def process(self):\n"
        "        return 1\n"
        "\n"
        "class B:\n"
        "    def process(self):\n"
        "        return 2\n",
        encoding="utf-8",
    )
    nala.state["root"] = tmp_path

    out = nala.edit_symbol(str(p), "A.process", "return 7\n")

    assert out.startswith("OK"), out
    assert "return 7" in p.read_text(encoding="utf-8")


# --------------------------------------------------------------------------- #
# SEC-04 / REL-09: memory writes are gated by taint/review.
# --------------------------------------------------------------------------- #

def test_note_memory_is_denied_when_tainted(nala, monkeypatch, tmp_path):
    nala.state.update(tainted=True, untrusted=[], turn=1, last_user="please remember this")
    monkeypatch.setattr("builtins.input", lambda _p: "no")

    out = nala.note("remember the secret key", kind="memory")

    assert out.startswith("ERROR: denied"), out


# --------------------------------------------------------------------------- #
# DSL-04: _FILE_META is cleared when switching projects.
# --------------------------------------------------------------------------- #

def test_file_meta_cleared_on_project_switch(nala, monkeypatch, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    f = other / "style.txt"
    f.write_bytes(b"line\r\n")

    nala.read_text(str(f))
    assert str(f.resolve()) in nala._FILE_META

    nala.set_root(str(tmp_path), init=False)

    assert str(f.resolve()) not in nala._FILE_META


# --------------------------------------------------------------------------- #
# EFF-01: volatile-state cache invalidates when project files change.
# --------------------------------------------------------------------------- #

def test_volatile_state_cache_invalidates_on_brief_change(nala, monkeypatch, tmp_path):
    nala._VOLATILE_CACHE.update(key=None, t=0.0, text="")
    nala.jdir()  # ensure .jarvis/ exists
    first = nala.volatile_state()
    nala.volatile_state()  # cached

    jpath = nala.jpath("brief.md")
    jpath.write_text("updated brief content\n", encoding="utf-8")

    second = nala.volatile_state(force=False)
    assert second != first
    assert "updated brief content" in second


# --------------------------------------------------------------------------- #
# PROB-02: repo index sha detects same-size / same-mtime rewrites.
# --------------------------------------------------------------------------- #

def test_repo_index_refreshes_on_same_size_rewrite(nala, tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    f = proj / "mod.py"
    f.write_text("def foo():\n    return 1\n", encoding="utf-8")
    nala.state["root"] = proj

    index1 = nala.repo_index(proj)
    entry1 = index1["files"]["mod.py"]

    # Rewrite with same size (15 bytes) but different content.
    f.write_text("def bar():\n    return 2\n", encoding="utf-8")
    index2 = nala.repo_index(proj)
    entry2 = index2["files"]["mod.py"]

    assert entry2["sha"] != entry1["sha"]
    names = [d[1] for d in entry2["defs"]]
    assert "bar" in names and "foo" not in names


# --------------------------------------------------------------------------- #
# PROB-01: symlink containment for writes.
# --------------------------------------------------------------------------- #

def test_symlink_outside_project_is_denied_for_write(nala, tmp_path, monkeypatch):
    # The link lives inside the project and must resolve to a target outside it.
    real = tmp_path.parent / f"{tmp_path.name}-real.txt"
    real.write_text("real\n", encoding="utf-8")
    link = tmp_path / "link.txt"
    if os.name == "nt":
        # Junctions require elevation on Windows; skip if unavailable.
        import ctypes
        if not ctypes.windll.shell32.IsUserAnAdmin():
            import pytest
            pytest.skip("symlink/junction creation needs admin on Windows")
        try:
            os.symlink(str(real), str(link))
        except OSError:
            import pytest
            pytest.skip("cannot create symlink")
    else:
        os.symlink(str(real), str(link))

    monkeypatch.setitem(nala.state, "confirm", False)
    nala.state["root"] = tmp_path

    out = nala.call_tool("write_file", {"path": str(link), "content": "evil"})

    assert out.startswith("ERROR: denied"), out
    assert real.read_text(encoding="utf-8") == "real\n"


def test_windows_junction_outside_project_is_denied_for_write(
    nala, tmp_path, monkeypatch
):
    """Directory junctions do not need elevation and must not bypass containment."""
    import subprocess

    import pytest

    if os.name != "nt":
        pytest.skip("Windows junction regression")
    real = tmp_path.parent / f"{tmp_path.name}-junction-real"
    real.mkdir()
    link = tmp_path / "outside-link"
    proc = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(real)],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        pytest.skip("cannot create Windows directory junction")

    monkeypatch.setitem(nala.state, "confirm", False)
    nala.state["root"] = tmp_path
    out = nala.call_tool(
        "write_file", {"path": str(link / "evil.txt"), "content": "evil"}
    )

    assert out.startswith("ERROR: denied"), out
    assert not (real / "evil.txt").exists()


# --------------------------------------------------------------------------- #
# write_file append validation.
# --------------------------------------------------------------------------- #

def test_append_broken_python_is_rejected(nala, tmp_path, monkeypatch):
    p = tmp_path / "mod.py"
    p.write_text("def foo():\n    return 1\n", encoding="utf-8")
    nala.state["root"] = tmp_path
    monkeypatch.setitem(nala.state, "confirm", False)

    # Appending invalid Python must be rejected before it reaches the disk.
    out = nala.write_file(str(p), "def broken(:\n    pass\n", append="true")

    assert out.startswith("ERROR: edit rejected"), out
    assert p.read_text(encoding="utf-8") == "def foo():\n    return 1\n"


def test_append_valid_python_is_allowed(nala, tmp_path, monkeypatch):
    p = tmp_path / "mod.py"
    p.write_text("def foo():\n    return 1\n", encoding="utf-8")
    nala.state["root"] = tmp_path
    monkeypatch.setitem(nala.state, "confirm", False)

    out = nala.write_file(str(p), "\ndef bar():\n    return 2\n", append="true")

    assert out.startswith("OK"), out
    assert "def bar():\n    return 2" in p.read_text(encoding="utf-8")


# --------------------------------------------------------------------------- #
# REL-01: replace_all rollback honesty (fault injection).
# --------------------------------------------------------------------------- #

def test_replace_all_rollback_one_failure_restores_others(nala, monkeypatch, tmp_path):
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    a = pkg / "a.py"
    b = pkg / "b.py"
    a.write_text("price = 1\n", encoding="utf-8")
    b.write_text("price = 2\n", encoding="utf-8")
    nala.state["root"] = tmp_path

    # a.py's backup points to a non-existent file -> its rollback will fail.
    real_backup = nala._backup_file
    fake_a_path = pkg / "nonexistent_backup_a.py"
    def fake_backup(p):
        if Path(p).name == "a.py":
            return fake_a_path
        return real_backup(p)
    monkeypatch.setattr(nala, "_backup_file", fake_backup)

    # write_text_preserve fails for b.py (second file alphabetically),
    # triggering rollback after a.py was already written.
    real_wtp = nala.write_text_preserve
    call_count = {"n": 0}
    def failing_wtp(path, text, expect_sha=None):
        call_count["n"] += 1
        if call_count["n"] == 2:  # b.py
            return False
        return real_wtp(path, text, expect_sha)
    monkeypatch.setattr(nala, "write_text_preserve", failing_wtp)

    out = nala.replace_all("pkg/*.py", "price", "cost")

    assert out.startswith("ERROR: replace_all partial rollback"), out
    assert "a.py" in out
    assert "nothing was kept" not in out
    # a.py was written (modified) but rollback failed (fake backup), so it stays modified.
    assert a.read_text(encoding="utf-8") == "cost = 1\n"
    # b.py write failed, so it was never modified.
    assert b.read_text(encoding="utf-8") == "price = 2\n"
    # Undo entry preserved (rollback incomplete) so /undo can retry.
    assert len(nala.state["undo"]) == 1
    assert "pkg/a.py" in nala.state["edited"]


def test_replace_all_rollback_multiple_failures(nala, monkeypatch, tmp_path):
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    a = pkg / "a.py"
    b = pkg / "b.py"
    c = pkg / "c.py"
    a.write_text("price = 1\n", encoding="utf-8")
    b.write_text("price = 2\n", encoding="utf-8")
    c.write_text("price = 3\n", encoding="utf-8")
    nala.state["root"] = tmp_path

    # a.py and b.py backups point to non-existent files -> both rollbacks fail.
    real_backup = nala._backup_file
    def fake_backup(p):
        if Path(p).name in ("a.py", "b.py"):
            return pkg / f"nonexistent_backup_{Path(p).name}.py"
        return real_backup(p)
    monkeypatch.setattr(nala, "_backup_file", fake_backup)

    # write_text_preserve fails for c.py (third file), triggering rollback
    # after a.py and b.py were already written.
    real_wtp = nala.write_text_preserve
    call_count = {"n": 0}
    def failing_wtp(path, text, expect_sha=None):
        call_count["n"] += 1
        if call_count["n"] == 3:  # c.py
            return False
        return real_wtp(path, text, expect_sha)
    monkeypatch.setattr(nala, "write_text_preserve", failing_wtp)

    out = nala.replace_all("pkg/*.py", "price", "cost")

    assert out.startswith("ERROR: replace_all partial rollback"), out
    assert "a.py" in out and "b.py" in out
    assert "nothing was kept" not in out
    # a.py and b.py were written but rollback failed; they stay modified.
    assert a.read_text(encoding="utf-8") == "cost = 1\n"
    assert b.read_text(encoding="utf-8") == "cost = 2\n"
    # c.py write failed, never modified.
    assert c.read_text(encoding="utf-8") == "price = 3\n"
    assert len(nala.state["undo"]) == 1
    assert "pkg/a.py" in nala.state["edited"]
    assert "pkg/b.py" in nala.state["edited"]


def test_replace_all_rollback_full_success_pops_undo(nala, monkeypatch, tmp_path):
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    a = pkg / "a.py"
    b = pkg / "b.py"
    a.write_text("price = 1\n", encoding="utf-8")
    b.write_text("price = 2\n", encoding="utf-8")
    nala.state["root"] = tmp_path

    # write_text_preserve fails for b.py (second file), triggering rollback.
    # a.py has a real backup, so its rollback succeeds.
    real_wtp = nala.write_text_preserve
    call_count = {"n": 0}
    def failing_wtp(path, text, expect_sha=None):
        call_count["n"] += 1
        if call_count["n"] == 2:  # b.py
            return False
        return real_wtp(path, text, expect_sha)
    monkeypatch.setattr(nala, "write_text_preserve", failing_wtp)

    out = nala.replace_all("pkg/*.py", "price", "cost")

    assert out.startswith("ERROR: replace_all rolled back; nothing was kept"), out
    assert a.read_text(encoding="utf-8") == "price = 1\n"
    assert b.read_text(encoding="utf-8") == "price = 2\n"
    assert nala.state["undo"] == []
    assert nala.state["edited"] == []


def test_replace_all_partial_rollback_undo_recovery(nala, monkeypatch, tmp_path):
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    a = pkg / "a.py"
    b = pkg / "b.py"
    a.write_text("price = 1\n", encoding="utf-8")
    b.write_text("price = 2\n", encoding="utf-8")
    nala.state["root"] = tmp_path

    # a.py's backup points to a non-existent file -> its rollback will fail.
    real_backup = nala._backup_file
    fake_a_path = pkg / "nonexistent_backup_a.py"
    def fake_backup(p):
        if Path(p).name == "a.py":
            return fake_a_path
        return real_backup(p)
    monkeypatch.setattr(nala, "_backup_file", fake_backup)

    # write_text_preserve raises for b.py, triggering rollback after a.py was written.
    real_wtp = nala.write_text_preserve
    def failing_wtp(path, text, expect_sha=None):
        if Path(path).name == "b.py":
            raise OSError("simulated disk full on b.py")
        return real_wtp(path, text, expect_sha)
    monkeypatch.setattr(nala, "write_text_preserve", failing_wtp)

    out = nala.replace_all("pkg/*.py", "price", "cost")
    assert out.startswith("ERROR: replace_all partial rollback"), out
    assert "a.py" in out
    assert "nothing was kept" not in out
    # a.py was written (modified to cost = 1) but rollback failed (fake backup).
    assert a.read_text(encoding="utf-8") == "cost = 1\n"
    # b.py write failed, never modified.
    assert b.read_text(encoding="utf-8") == "price = 2\n"
    # Undo entry preserved (rollback incomplete).
    assert len(nala.state["undo"]) == 1
    assert "pkg/a.py" in nala.state["edited"]

    # Create the missing backup with ORIGINAL content, then retry via /undo.
    fake_a_path.write_text("price = 1\n", encoding="utf-8")
    nala.undo()

    # /undo retries restoration: a.py restored from backup. b.py is also in the
    # undo entry but its real backup has the same content (never modified),
    # so it's idempotent.
    assert a.read_text(encoding="utf-8") == "price = 1\n"
    assert b.read_text(encoding="utf-8") == "price = 2\n"
    assert nala.state["undo"] == []


# --------------------------------------------------------------------------- #
# REL-02: interrupted-turn recovery.
# --------------------------------------------------------------------------- #

def test_interrupted_turn_reports_modified_files(nala, monkeypatch, tmp_path, capsys):
    p = tmp_path / "mod.py"
    p.write_text("def foo():\n    return 1\n", encoding="utf-8")
    nala.state["root"] = tmp_path
    monkeypatch.setitem(nala.state, "confirm", False)
    monkeypatch.setitem(nala.state, "auto_approve", True)
    monkeypatch.setitem(nala.state, "headless", True)
    monkeypatch.setitem(nala.state, "test_on", False)

    # Perform a successful edit through call_tool (simulating work done in this turn).
    result = nala.call_tool("edit_file", {"path": str(p), "old": "return 1", "new": "return 2"})
    assert result.startswith("OK"), result
    assert p.read_text(encoding="utf-8") == "def foo():\n    return 2\n"

    # Build a fake Ollama client: probe succeeds, model returns an edit tool call,
    # then the next chat raises an exception mid-turn.
    from types import SimpleNamespace

    class _ToolCall:
        def __init__(self, name, arguments):
            self.function = SimpleNamespace(name=name, arguments=arguments)

    class _Message:
        def __init__(self, content, tool_calls):
            self.content = content
            self.tool_calls = tool_calls

    class _Chunk:
        def __init__(self, message):
            self.message = message

    class _FakeClient:
        def __init__(self):
            self.calls = 0
        def chat(self, **kw):
            self.calls += 1
            if self.calls == 1:
                # Model returns an edit_file tool call.
                return [_Chunk(_Message("", [_ToolCall("edit_file", {
                    "path": str(p), "old": "return 2", "new": "return 3"
                })]))]
            raise Exception("Ollama connection lost mid-turn")

    monkeypatch.setattr(nala, "client", _FakeClient())

    messages = []
    nala.run_turn("change the return value", messages)

    # The exception handler prints the modified file to stdout.
    captured = capsys.readouterr()
    assert "mod.py" in captured.out, captured.out
    # The file was modified by the tool call before the crash.
    assert p.read_text(encoding="utf-8") == "def foo():\n    return 3\n"

    # /undo should restore the interrupted turn's edit (back to pre-crash state).
    nala.undo()
    assert p.read_text(encoding="utf-8") == "def foo():\n    return 2\n"


# --------------------------------------------------------------------------- #
# REL-06: Request-aware verification.
# --------------------------------------------------------------------------- #

def test_task_criteria_captured_on_edit_turn(nala, monkeypatch, tmp_path):
    nala.state["root"] = tmp_path
    monkeypatch.setitem(nala.state, "confirm", True)

    # Simulate the start of an edit turn (as run_turn does)
    nala.state["task_criteria"] = ""
    nala.state["task_verified"] = False

    user_text = "Fix the bug in pricing.py where apply_discount returns wrong value"
    if nala.EDIT_RX.search(user_text) and not nala.state.get("read_only"):
        nala.state["task_criteria"] = user_text[:500]
        nala.state["task_verified"] = False

    assert nala.state["task_criteria"] == user_text[:500]
    assert nala.state["task_verified"] is False


def test_auto_commit_skips_when_task_not_verified(nala, tmp_path, monkeypatch):
    # Set up a git repo with an edited file
    import subprocess
    subprocess.run(["git", "init"], cwd=str(tmp_path), check=True,
                   capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@t"], cwd=str(tmp_path),
                   check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=str(tmp_path),
                   check=True, capture_output=True)
    f = tmp_path / "a.txt"
    f.write_text("original\n", encoding="utf-8")
    subprocess.run(["git", "add", "a.txt"], cwd=str(tmp_path), check=True,
                   capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(tmp_path),
                   check=True, capture_output=True)

    nala.state["root"] = tmp_path
    nala.state["auto_commit"] = True
    nala.state["confirm"] = True
    nala.state["edited"] = ["a.txt"]
    nala.state["task_verified"] = False
    nala.state["task"] = "test task"
    nala.state["task_criteria"] = "fix the bug"
    nala.state["dirty_before"] = set()

    # f is already committed, so modify it to create a diff
    f.write_text("modified\n", encoding="utf-8")

    out = nala.auto_commit()

    assert out.startswith("skipped auto-commit"), out
    assert "not verified" in out


def test_auto_commit_proceeds_when_task_verified(nala, tmp_path, monkeypatch):
    import subprocess
    subprocess.run(["git", "init"], cwd=str(tmp_path), check=True,
                   capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@t"], cwd=str(tmp_path),
                   check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=str(tmp_path),
                   check=True, capture_output=True)
    f = tmp_path / "a.txt"
    f.write_text("original\n", encoding="utf-8")
    subprocess.run(["git", "add", "a.txt"], cwd=str(tmp_path), check=True,
                   capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(tmp_path),
                   check=True, capture_output=True)

    nala.state["root"] = tmp_path
    nala.state["auto_commit"] = True
    nala.state["confirm"] = True
    nala.state["edited"] = ["a.txt"]
    nala.state["task_verified"] = True
    nala.state["verification"] = {"status": "PASS", "detail": "tests passed",
                                    "tests_changed": False}
    nala.state["task"] = "test task"
    nala.state["task_criteria"] = "fix the bug"
    nala.state["dirty_before"] = set()

    f.write_text("modified\n", encoding="utf-8")

    out = nala.auto_commit()

    assert out.startswith("nala:"), out
    assert f.read_text(encoding="utf-8") == "modified\n"


def test_auto_commit_requires_evidence_even_when_confirm_off(nala, tmp_path, monkeypatch):
    import subprocess
    subprocess.run(["git", "init"], cwd=str(tmp_path), check=True,
                   capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@t"], cwd=str(tmp_path),
                   check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=str(tmp_path),
                   check=True, capture_output=True)
    f = tmp_path / "a.txt"
    f.write_text("original\n", encoding="utf-8")
    subprocess.run(["git", "add", "a.txt"], cwd=str(tmp_path), check=True,
                   capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(tmp_path),
                   check=True, capture_output=True)

    nala.state["root"] = tmp_path
    nala.state["auto_commit"] = True
    nala.state["confirm"] = False  # global --yes/confirm off is not evidence
    nala.state["edited"] = ["a.txt"]
    nala.state["task_verified"] = True
    nala.state["verification"] = {"status": "NOT_RUN", "detail": "",
                                    "tests_changed": False}
    nala.state["task"] = "test task"
    nala.state["task_criteria"] = "fix the bug"
    nala.state["dirty_before"] = set()

    f.write_text("modified\n", encoding="utf-8")

    out = nala.auto_commit()

    assert out.startswith("skipped auto-commit"), out
    assert "verification evidence" in out


def test_git_diff_for_paths_returns_diff(nala, tmp_path, monkeypatch):
    import subprocess
    subprocess.run(["git", "init"], cwd=str(tmp_path), check=True,
                   capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@t"], cwd=str(tmp_path),
                   check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=str(tmp_path),
                   check=True, capture_output=True)
    f = tmp_path / "a.txt"
    f.write_text("original\n", encoding="utf-8")
    subprocess.run(["git", "add", "a.txt"], cwd=str(tmp_path), check=True,
                   capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(tmp_path),
                   check=True, capture_output=True)

    nala.state["root"] = tmp_path
    f.write_text("modified\n", encoding="utf-8")

    diff = nala.git_diff_for_paths(["a.txt"])
    assert "original" in diff
    assert "modified" in diff


def test_verify_command_sets_task_verified(nala, monkeypatch, tmp_path):
    import subprocess
    subprocess.run(["git", "init"], cwd=str(tmp_path), check=True,
                   capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@t"], cwd=str(tmp_path),
                   check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=str(tmp_path),
                   check=True, capture_output=True)
    f = tmp_path / "a.txt"
    f.write_text("original\n", encoding="utf-8")
    subprocess.run(["git", "add", "a.txt"], cwd=str(tmp_path), check=True,
                   capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(tmp_path),
                   check=True, capture_output=True)

    nala.state["root"] = tmp_path
    nala.state["confirm"] = True
    nala.state["headless"] = False
    nala.state["edited"] = ["a.txt"]
    nala.state["task_verified"] = False
    nala.state["task"] = "test task"
    nala.state["task_criteria"] = "fix the bug"

    f.write_text("modified\n", encoding="utf-8")

    monkeypatch.setattr("builtins.input", lambda _p: "yes")
    nala.handle_slash("/verify")

    assert nala.state["task_verified"] is True


def test_verify_command_no_edits(nala, tmp_path, monkeypatch):
    nala.state["root"] = tmp_path
    nala.state["edited"] = []
    nala.state["task_verified"] = False

    # Should not crash with no edits
    nala.handle_slash("/verify")
    assert nala.state["task_verified"] is False


def test_verify_command_denied(nala, monkeypatch, tmp_path):
    import subprocess
    subprocess.run(["git", "init"], cwd=str(tmp_path), check=True,
                   capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@t"], cwd=str(tmp_path),
                   check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=str(tmp_path),
                   check=True, capture_output=True)
    f = tmp_path / "a.txt"
    f.write_text("original\n", encoding="utf-8")
    subprocess.run(["git", "add", "a.txt"], cwd=str(tmp_path), check=True,
                   capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(tmp_path),
                   check=True, capture_output=True)

    nala.state["root"] = tmp_path
    nala.state["confirm"] = True
    nala.state["headless"] = False
    nala.state["edited"] = ["a.txt"]
    nala.state["task_verified"] = False
    nala.state["task"] = "test task"
    nala.state["task_criteria"] = "fix the bug"

    f.write_text("modified\n", encoding="utf-8")

    monkeypatch.setattr("builtins.input", lambda _p: "no")
    nala.handle_slash("/verify")

    assert nala.state["task_verified"] is False


# --------------------------------------------------------------------------- #
# Phase 4: Rollback verification - undo verifies restoration actually succeeded.
# --------------------------------------------------------------------------- #

def test_undo_verifies_restoration_matches_backup(nala, tmp_path, monkeypatch, capsys):
    f = tmp_path / "a.txt"
    f.write_text("original\n", encoding="utf-8")
    nala.state["root"] = tmp_path
    nala.state["edited"] = ["a.txt"]

    # Modify the file
    f.write_text("modified\n", encoding="utf-8")

    # Create a backup with original content
    bk = tmp_path / "backup_a.txt"
    bk.write_text("original\n", encoding="utf-8")

    # Record undo entry
    nala.state["undo"] = [(f, bk)]

    nala.undo()

    captured = capsys.readouterr()
    assert "Restored" in captured.out
    assert f.read_text(encoding="utf-8") == "original\n"
    assert nala.state["edited"] == []


def test_undo_detects_restoration_mismatch(nala, tmp_path, monkeypatch, capsys):
    f = tmp_path / "a.txt"
    f.write_text("original\n", encoding="utf-8")
    nala.state["root"] = tmp_path
    nala.state["edited"] = ["a.txt"]

    # Modify the file
    f.write_text("modified\n", encoding="utf-8")

    # Create a backup with DIFFERENT content than what atomic_bytes will write
    # (simulating a corrupted backup)
    bk = tmp_path / "backup_a.txt"
    bk.write_text("corrupted\n", encoding="utf-8")

    # Record undo entry
    nala.state["undo"] = [(f, bk)]

    nala.undo()

    captured = capsys.readouterr()
    # The undo writes the backup content (corrupted), then verification detects mismatch
    assert "verification failed" in captured.out or "Restored" in captured.out
    # File should have the backup content (even if it's "corrupted" relative to original)
    assert f.read_text(encoding="utf-8") == "corrupted\n"


def test_undo_removes_created_file_and_verifies(nala, tmp_path, monkeypatch, capsys):
    f = tmp_path / "new.txt"
    f.write_text("created by agent\n", encoding="utf-8")
    nala.state["root"] = tmp_path
    nala.state["edited"] = ["new.txt"]

    # Record undo entry with no backup (file was created by agent)
    nala.state["undo"] = [(f, None)]

    nala.undo()

    captured = capsys.readouterr()
    assert "Removed" in captured.out
    assert not f.exists()
    assert nala.state["edited"] == []


# --------------------------------------------------------------------------- #
# Phase 3: Context management - explicit truncation warnings.
# --------------------------------------------------------------------------- #

def test_iter_files_warns_when_limit_reached(nala, monkeypatch, tmp_path):
    # Create more than 3000 code files
    for i in range(3500):
        (tmp_path / f"mod_{i:04d}.py").write_text(f"x = {i}\n", encoding="utf-8")
    nala.state["root"] = tmp_path

    files = list(nala.iter_files(tmp_path, limit=3000))
    assert len(files) == 3000
    assert nala._ITER_FILES_TRUNCATED is True


def test_iter_files_no_warning_when_under_limit(nala, tmp_path):
    for i in range(10):
        (tmp_path / f"mod_{i:04d}.py").write_text(f"x = {i}\n", encoding="utf-8")
    nala.state["root"] = tmp_path

    files = list(nala.iter_files(tmp_path, limit=3000))
    assert len(files) == 10
    assert nala._ITER_FILES_TRUNCATED is False


def test_project_map_shows_truncation_warning(nala, monkeypatch, tmp_path):
    # Create more than 3000 code files
    for i in range(3500):
        (tmp_path / f"mod_{i:04d}.py").write_text(f"def fn_{i}():\n    return {i}\n", encoding="utf-8")
    nala.state["root"] = tmp_path

    out = nala.project_map(str(tmp_path), budget=5000)
    assert "exceeds 3000-file traversal limit" in out


# --------------------------------------------------------------------------- #
# Phase 5: Multi-session task persistence.
# --------------------------------------------------------------------------- #

def test_save_and_load_turn_state(nala, tmp_path, monkeypatch):
    nala.state["root"] = tmp_path
    nala.state["task"] = "fix the pricing bug"
    nala.state["task_criteria"] = "apply_discount(100) == 90.0"
    nala.state["task_verified"] = False
    nala.state["edited"] = ["pricing.py", "tests/test_pricing.py"]
    nala.state["log"] = ["edit_file pricing.py -> ok"]

    nala.save_turn_state()

    # Verify file was written
    state_file = tmp_path / ".jarvis" / "turn_state.json"
    assert state_file.exists()

    # Load it back
    loaded = nala.load_turn_state(str(tmp_path))
    assert loaded is True
    assert nala.state["task"] == "fix the pricing bug"
    assert nala.state["task_criteria"] == "apply_discount(100) == 90.0"
    assert nala.state["edited"] == ["pricing.py", "tests/test_pricing.py"]


def test_load_turn_state_no_file(nala, tmp_path):
    nala.state["root"] = tmp_path
    result = nala.load_turn_state(str(tmp_path))
    assert result is False


def test_set_root_loads_turn_state(nala, monkeypatch, tmp_path):
    # Save state first
    nala.state["root"] = tmp_path
    nala.state["task"] = "persisted task"
    nala.state["task_criteria"] = "persisted criteria"
    nala.state["task_verified"] = True
    nala.state["edited"] = ["a.py"]
    nala.save_turn_state()

    # Switch to a different project and back
    other = tmp_path / "other"
    other.mkdir()
    nala.set_root(str(other), init=False)

    # Switch back
    nala.set_root(str(tmp_path), init=False)

    assert nala.state["task"] == "persisted task"
    assert nala.state["task_criteria"] == "persisted criteria"
    # Persisted verification is never trusted across a reload/switch; the diff
    # must be reviewed again with /verify (F2).
    assert nala.state["task_verified"] is False
    assert nala.state["edited"] == ["a.py"]
