import json
from types import SimpleNamespace


def test_search_code_finds_a_match(nala, tmp_path):
    (tmp_path / "a.py").write_text("def foo():\n    return 42\n", encoding="utf-8")
    out = nala.search_code("foo", ".")
    assert "a.py" in out and "def foo" in out


def test_search_code_reports_no_match(nala, tmp_path):
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    assert "No matches" in nala.search_code("does_not_exist", ".")


def test_rg_search_is_optional(nala, tmp_path, monkeypatch):
    monkeypatch.setattr(nala.shutil, "which", lambda name: None)
    assert nala._rg_search("x", tmp_path) is None


def test_typecheck_without_checkers(nala, tmp_path, monkeypatch):
    monkeypatch.setattr(nala, "resolve", lambda p: tmp_path)
    monkeypatch.setattr(nala.shutil, "which", lambda name: None)
    assert "neither pyright nor mypy" in nala.type_check(".")


def test_typecheck_parses_pyright_errors(nala, tmp_path, monkeypatch):
    target = tmp_path / "a.py"
    target.write_text("x: int = 's'\n", encoding="utf-8")
    payload = {"generalDiagnostics": [{
        "severity": "error", "file": str(target),
        "range": {"start": {"line": 0}}, "message": "bad type",
    }]}
    monkeypatch.setattr(nala.shutil, "which",
                        lambda name: "pyright" if name == "pyright" else None)
    monkeypatch.setattr(nala.subprocess, "run",
                        lambda *a, **k: SimpleNamespace(stdout=json.dumps(payload),
                                                        stderr="", returncode=1))
    out = nala.type_check(str(target))
    assert "bad type" in out and "a.py:1" in out


def test_typecheck_reports_clean(nala, tmp_path, monkeypatch):
    target = tmp_path / "a.py"
    target.write_text("x: int = 1\n", encoding="utf-8")
    monkeypatch.setattr(nala.shutil, "which",
                        lambda name: "pyright" if name == "pyright" else None)
    monkeypatch.setattr(nala.subprocess, "run",
                        lambda *a, **k: SimpleNamespace(
                            stdout=json.dumps({"generalDiagnostics": []}),
                            stderr="", returncode=0))
    assert "no errors" in nala.type_check(str(target))


def test_typecheck_falls_back_to_mypy(nala, tmp_path, monkeypatch):
    target = tmp_path / "a.py"
    target.write_text("x: int = 1\n", encoding="utf-8")
    monkeypatch.setattr(nala.shutil, "which",
                        lambda name: "mypy" if name == "mypy" else None)
    monkeypatch.setattr(nala.subprocess, "run",
                        lambda *a, **k: SimpleNamespace(
                            stdout="a.py:2: error: incompatible type", stderr="",
                            returncode=1))
    out = nala.type_check(str(target))
    assert "mypy errors" in out and "incompatible type" in out
