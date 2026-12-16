"""Tests for Phase 1: ranked project map, symbol lookup, atomic multi-edit."""

import json


def make_project(tmp_path):
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "auth.py").write_text(
        "def login(user):\n"
        "    '''Start a session.'''\n"
        "    return user\n"
        "\n"
        "\n"
        "def logout(user):\n"
        "    return user\n", encoding="utf-8")
    (pkg / "db.py").write_text(
        "def connect(dsn):\n"
        "    return dsn\n", encoding="utf-8")
    (pkg / "ui.py").write_text(
        "from .auth import login\n"
        "\n"
        "\n"
        "def submit(user):\n"
        "    return login(user)\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("# demo\n", encoding="utf-8")
    return tmp_path


# ---------------------------------------------------------------- repo index
def test_repo_index_finds_defs_and_refs(jarvis, tmp_path):
    proj = make_project(tmp_path)
    index = jarvis.repo_index(proj)
    assert "pkg/auth.py" in index["files"] or "pkg\\auth.py" in index["files"]
    auth = index["files"]["pkg/auth.py"]
    names = [d[1] for d in auth["defs"]]
    assert "login" in names and "logout" in names


def test_repo_index_is_cached_by_mtime(jarvis, tmp_path):
    proj = make_project(tmp_path)
    jarvis.repo_index(proj)
    cache = proj / ".jarvis" / "index.json"
    assert cache.is_file()
    first = json.loads(cache.read_text(encoding="utf-8"))
    jarvis.repo_index(proj)
    second = json.loads(cache.read_text(encoding="utf-8"))
    assert first["files"].keys() == second["files"].keys()

    (proj / "pkg" / "db.py").write_text("def connect(dsn, timeout=5):\n    return dsn\n",
                                       encoding="utf-8")
    index = jarvis.repo_index(proj)
    assert index["files"]["pkg/db.py"]["defs"][0][1] == "connect"


# ---------------------------------------------------------------- ranked map
def test_project_map_ranks_the_relevant_file_first(jarvis, tmp_path):
    make_project(tmp_path)
    out = jarvis.project_map(".", None, "fix the login timeout in the session flow")
    first = out.splitlines()[0]
    assert "pkg/auth.py" in first


def test_project_map_without_query_still_lists_files(jarvis, tmp_path):
    make_project(tmp_path)
    out = jarvis.project_map()
    assert "pkg/auth.py" in out
    assert "pkg/ui.py" in out


def test_project_map_honours_its_budget(jarvis, tmp_path):
    for i in range(60):
        (tmp_path / f"mod_{i:02d}.py").write_text(f"def fn_{i}():\n    return {i}\n",
                                                  encoding="utf-8")
    out = jarvis.project_map(budget=400)
    assert len(out) <= 700  # budget plus the "more files" marker
    assert "more files" in out


# ---------------------------------------------------------------- symbols
def test_find_definition_points_at_the_file_and_line(jarvis, tmp_path):
    make_project(tmp_path)
    out = jarvis.find_definition("login")
    assert "pkg/auth.py" in out.replace("\\", "/")
    assert ":1:" in out or "L1" in out


def test_find_references_finds_callers(jarvis, tmp_path):
    make_project(tmp_path)
    out = jarvis.find_references("login").replace("\\", "/")
    assert "pkg/ui.py" in out
    assert "pkg/auth.py" in out


def test_find_definition_reports_a_missing_symbol(jarvis, tmp_path):
    make_project(tmp_path)
    out = jarvis.find_definition("no_such_symbol")
    assert out.startswith("No definition") or out.startswith("ERROR")


# ---------------------------------------------------------------- edit_many
def test_edit_many_applies_every_hunk(jarvis, tmp_path):
    f = tmp_path / "calc.py"
    f.write_text("def a():\n    return 1\n\n\ndef b():\n    return 2\n", encoding="utf-8")
    out = jarvis.edit_many([
        {"path": "calc.py", "start": 2, "end": 2, "new": "    return 10"},
        {"path": "calc.py", "start": 6, "end": 6, "new": "    return 20"},
    ])
    text = f.read_text(encoding="utf-8")
    assert "return 10" in text and "return 20" in text
    assert "return 1\n" not in text and "return 2\n" not in text
    assert out.startswith("OK"), out
    assert len(jarvis.state["undo"]) == 1
    assert "calc.py" in jarvis.state["edited"]


def test_edit_many_is_all_or_nothing(jarvis, tmp_path):
    f = tmp_path / "calc.py"
    original = "def a():\n    return 1\n\n\ndef b():\n    return 2\n"
    f.write_text(original, encoding="utf-8")
    out = jarvis.edit_many([
        {"path": "calc.py", "start": 2, "end": 2, "new": "    return 99"},
        {"path": "calc.py", "start": 900, "end": 901, "new": "    return 0"},
    ])
    assert out.startswith("ERROR")
    assert f.read_text(encoding="utf-8") == original
    assert jarvis.state["undo"] == []
    assert "calc.py" not in jarvis.state["edited"]


def test_edit_many_rejects_a_result_that_does_not_compile(jarvis, tmp_path):
    f = tmp_path / "calc.py"
    original = "def a():\n    return 1\n"
    f.write_text(original, encoding="utf-8")
    out = jarvis.edit_many([{"path": "calc.py", "start": 2, "end": 2, "new": "    return ("}])
    assert "ERROR" in out and "SyntaxError" in out
    assert f.read_text(encoding="utf-8") == original


def test_edit_many_spans_files(jarvis, tmp_path):
    a = tmp_path / "a.py"
    b = tmp_path / "b.py"
    a.write_text("value = 1\n", encoding="utf-8")
    b.write_text("value = 2\n", encoding="utf-8")
    out = jarvis.edit_many([
        {"path": "a.py", "start": 1, "end": 1, "new": "value = 10"},
        {"path": "b.py", "start": 1, "end": 1, "new": "value = 20"},
    ])
    assert out.startswith("OK")
    assert a.read_text(encoding="utf-8").strip() == "value = 10"
    assert b.read_text(encoding="utf-8").strip() == "value = 20"


def test_edit_many_accepts_a_json_string(jarvis, tmp_path):
    f = tmp_path / "calc.py"
    f.write_text("x = 1\n", encoding="utf-8")
    edits = json.dumps([{"path": "calc.py", "start": 1, "end": 1, "new": "x = 2"}])
    out = jarvis.edit_many(edits)
    assert out.startswith("OK"), out
    assert f.read_text(encoding="utf-8").strip() == "x = 2"


def test_edit_many_preserves_crlf(jarvis, tmp_path):
    f = tmp_path / "win.py"
    f.write_bytes(b"def a():\r\n    return 1\r\n")
    jarvis.edit_many([{"path": "win.py", "start": 2, "end": 2, "new": "    return 7"}])
    assert f.read_bytes() == b"def a():\r\n    return 7\r\n"


# ---------------------------------------------------------------- replace_all
def test_replace_all_renames_every_occurrence(jarvis, tmp_path):
    f = tmp_path / "m.py"
    f.write_text("x = price\ny = price\n", encoding="utf-8")
    out = jarvis.replace_all("m.py", "price", "unit_price")
    assert out.startswith("OK"), out
    assert "2 occurrence" in out
    assert f.read_text(encoding="utf-8") == "x = unit_price\ny = unit_price\n"


def test_replace_all_rejects_a_result_that_does_not_compile(jarvis, tmp_path):
    f = tmp_path / "m.py"
    original = "def a():\n    return 1\n"
    f.write_text(original, encoding="utf-8")
    out = jarvis.replace_all("m.py", "def", "deff")
    assert out.startswith("ERROR") and "SyntaxError" in out
    assert f.read_text(encoding="utf-8") == original


def test_replace_all_rejects_a_glob_path(jarvis, tmp_path):
    (tmp_path / "a.py").write_text("price = 1\n", encoding="utf-8")
    out = jarvis.replace_all("nosuch/*.py", "price", "unit_price")
    assert out.startswith("ERROR") and "no files match" in out


def test_replace_all_expands_a_glob_across_the_project(jarvis, tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "a.py").write_text("x = price\n", encoding="utf-8")
    (tmp_path / "pkg" / "b.py").write_text("y = price\n", encoding="utf-8")
    (tmp_path / "pkg" / "c.py").write_text("z = 1\n", encoding="utf-8")
    out = jarvis.replace_all("**/*.py", "price", "unit_price")
    assert out.startswith("OK"), out
    assert "unit_price" in (tmp_path / "pkg" / "a.py").read_text(encoding="utf-8")
    assert "unit_price" in (tmp_path / "pkg" / "b.py").read_text(encoding="utf-8")
    assert (tmp_path / "pkg" / "c.py").read_text(encoding="utf-8") == "z = 1\n"


def test_replace_all_missing_file_points_at_the_real_files(jarvis, tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "models.py").write_text("x = price\n", encoding="utf-8")
    out = jarvis.replace_all("pkg/item.py", "price", "unit_price")
    assert out.startswith("ERROR") and "models.py" in out.replace("\\", "/")


def test_replace_all_reads_a_dotted_name_as_its_bare_name(jarvis, tmp_path):
    f = tmp_path / "m.py"
    f.write_text("x = item.price\n", encoding="utf-8")
    out = jarvis.replace_all("m.py", "Item.price", "unit_price")
    assert out.startswith("OK"), out
    assert "unit_price" in f.read_text(encoding="utf-8")
    assert "Item.price" not in out.splitlines()[0] or "read 'Item.price'" in out


def test_edit_many_refuses_to_wipe_a_file(jarvis, tmp_path):
    f = tmp_path / "big.py"
    body = "".join(f"def f{i}():\n    return {i}\n\n\n" for i in range(10))
    f.write_text(body, encoding="utf-8")
    out = jarvis.edit_many([{"path": "big.py", "start": 1, "end": 40, "new": "x = 1"}])
    assert out.startswith("ERROR") and "refused" in out
    assert f.read_text(encoding="utf-8") == body


def test_edit_many_allows_a_normal_targeted_change(jarvis, tmp_path):
    f = tmp_path / "big.py"
    body = "".join(f"def f{i}():\n    return {i}\n\n\n" for i in range(10))
    f.write_text(body, encoding="utf-8")
    out = jarvis.edit_many([{"path": "big.py", "start": 2, "end": 2, "new": "    return 100"}])
    assert out.startswith("OK"), out
    assert "return 100" in f.read_text(encoding="utf-8")
