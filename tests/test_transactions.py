"""Writes are transactional: check, replace atomically, one undo entry.

A file that changed while the person was answering the prompt is refused, a
broken edit never reaches the disk, and a multi-file edit is all-or-nothing.
"""

from pathlib import Path


def test_a_concurrent_change_is_refused_and_the_bytes_are_kept(nala, tmp_path):
    p = tmp_path / "a.txt"
    p.write_bytes(b"original\n")
    expect = nala._sha_of(p)
    p.write_bytes(b"changed elsewhere\n")

    assert nala.write_text_preserve(p, "new\n", expect) is False
    assert p.read_bytes() == b"changed elsewhere\n"


def test_commit_write_refuses_a_file_that_changed_during_the_prompt(
        nala, monkeypatch, tmp_path):
    p = tmp_path / "a.txt"
    p.write_bytes(b"original\n")
    nala.read_text(p)

    def tamper(_prompt):
        p.write_bytes(b"changed elsewhere\n")
        return True

    monkeypatch.setattr(nala, "ask_ok", tamper)
    monkeypatch.setitem(nala.state, "confirm", True)

    out = nala.commit_write(p, "new\n", "edited")

    assert out.startswith("ERROR: refused")
    assert p.read_bytes() == b"changed elsewhere\n"


def test_a_syntax_error_leaves_the_file_untouched(nala, tmp_path):
    p = tmp_path / "a.py"
    p.write_text("x = 1\n", encoding="utf-8")

    out = nala.edit_file(str(p), "x = 1", "def broken(:\n    pass")

    assert out.startswith("ERROR: edit rejected")
    assert p.read_text(encoding="utf-8") == "x = 1\n"


def test_a_failed_multi_file_edit_rolls_back_every_file(nala, monkeypatch, tmp_path):
    a = tmp_path / "a.txt"
    b = tmp_path / "b.txt"
    a.write_text("one\n", encoding="utf-8")
    b.write_text("two\n", encoding="utf-8")
    real = nala.write_text_preserve

    def fail_on_b(path, text, expect_sha=None):
        if Path(path).name == "b.txt":
            return False
        return real(path, text, expect_sha)

    monkeypatch.setattr(nala, "write_text_preserve", fail_on_b)

    out = nala.edit_many([
        {"path": str(a), "start": 1, "end": 1, "new": "ONE"},
        {"path": str(b), "start": 1, "end": 1, "new": "TWO"},
    ])

    assert out.startswith("ERROR: edit_many rolled back")
    assert a.read_text(encoding="utf-8") == "one\n"
    assert b.read_text(encoding="utf-8") == "two\n"
    assert nala.state["undo"] == []


def test_undo_restores_every_file_of_one_transaction(nala, tmp_path):
    a = tmp_path / "a.txt"
    b = tmp_path / "b.txt"
    a.write_text("one\n", encoding="utf-8")
    b.write_text("two\n", encoding="utf-8")

    out = nala.edit_many([
        {"path": str(a), "start": 1, "end": 1, "new": "ONE"},
        {"path": str(b), "start": 1, "end": 1, "new": "TWO"},
    ])

    assert out.startswith("OK")
    assert len(nala.state["undo"]) == 1
    nala.undo()
    assert a.read_text(encoding="utf-8") == "one\n"
    assert b.read_text(encoding="utf-8") == "two\n"


def test_a_new_file_is_removed_by_undo(nala, tmp_path):
    p = tmp_path / "new.txt"

    assert nala.write_file(str(p), "hello\n").startswith("OK")
    nala.undo()

    assert not p.exists()


def test_newlines_survive_the_atomic_write(nala, tmp_path):
    p = tmp_path / "run.sh"
    p.write_bytes(b"#!/bin/sh\r\necho one\r\n")
    nala.read_text(p)

    assert nala.write_text_preserve(p, "#!/bin/sh\necho two\n") is True
    assert p.read_bytes() == b"#!/bin/sh\r\necho two\r\n"


def test_parth_write_is_atomic_and_keeps_the_newline_style(parth, tmp_path, monkeypatch):
    p = tmp_path / "n.txt"
    p.write_bytes(b"old\r\n")
    parth.read_text_preserve(p)
    monkeypatch.setitem(parth.state, "confirm", False)

    out = parth.write_file(str(p), "new\n")

    assert out.startswith("Wrote")
    assert p.read_bytes() == b"new\r\n"
    assert not (tmp_path / ".n.txt.tmp").exists()
