"""F3 (edit_many rollback honesty) and F5 (recovery guidance after failures).

Each test is written to fail against the pre-fix implementation and pass only
once the defect is fixed; the pre-fix behaviour is named in the docstring so a
future reader can tell a regression from a refactor.
"""

from pathlib import Path


def _configure(monkeypatch, jarvis, **values):
    for key, value in values.items():
        monkeypatch.setitem(jarvis.state, key, value)


def _call(jarvis, name, args):
    return jarvis._native_calls([(name, args)])


def _fail_second_file(jarvis, monkeypatch, a, b):
    """a.txt writes normally; b.txt is refused after a.txt was already written."""
    real_write = jarvis.write_text_preserve
    seen = {"wrote_a": False}

    def write(path, text, expect_sha=None):
        name = Path(path).name
        if name == b.name:
            return False
        ok = real_write(path, text, expect_sha)
        if name == a.name and ok:
            seen["wrote_a"] = True
        return ok

    monkeypatch.setattr(jarvis, "write_text_preserve", write)
    return seen


# --------------------------------------------------------------------------- #
# F3: edit_many rollback must not claim more than it actually restored.
# --------------------------------------------------------------------------- #

def test_edit_many_partial_rollback_is_reported_and_undo_is_kept(
        jarvis, monkeypatch, tmp_path):
    """Pre-fix: a failed restore was swallowed, /undo was dropped, and the model
    was told "nothing was kept" while an edited file stayed on disk."""
    a, b = tmp_path / "a.txt", tmp_path / "b.txt"
    a.write_text("one\n", encoding="utf-8")
    b.write_text("two\n", encoding="utf-8")
    seen = _fail_second_file(jarvis, monkeypatch, a, b)
    real_atomic = jarvis.atomic_bytes

    def atomic(path, data):
        if seen["wrote_a"] and Path(path).name == a.name:
            raise OSError("file is locked by another process")
        return real_atomic(path, data)

    monkeypatch.setattr(jarvis, "atomic_bytes", atomic)

    out = jarvis.edit_many([
        {"path": str(a), "start": 1, "end": 1, "new": "ONE"},
        {"path": str(b), "start": 1, "end": 1, "new": "TWO"},
    ])

    assert out.startswith("ERROR: edit_many partial rollback"), out
    assert "a.txt" in out and "could not be restored" in out
    # The file really did keep the change, so it must stay in the edited ledger
    # and the undo entry must survive so /undo can retry.
    assert a.read_text(encoding="utf-8") == "ONE\n"
    assert jarvis.state["edited"] == ["a.txt"]
    assert len(jarvis.state["undo"]) == 1


def test_edit_many_full_rollback_reports_honestly_and_cleans_up(
        jarvis, monkeypatch, tmp_path):
    """Guard: the honest path still pops undo and forgets the restored file."""
    a, b = tmp_path / "a.txt", tmp_path / "b.txt"
    a.write_text("one\n", encoding="utf-8")
    b.write_text("two\n", encoding="utf-8")
    _fail_second_file(jarvis, monkeypatch, a, b)
    _configure(monkeypatch, jarvis, edited=[], task_baselines={}, undo=[])

    out = jarvis.edit_many([
        {"path": str(a), "start": 1, "end": 1, "new": "ONE"},
        {"path": str(b), "start": 1, "end": 1, "new": "TWO"},
    ])

    assert out.startswith("ERROR: edit_many rolled back"), out
    assert "b.txt changed on disk" in out
    assert a.read_text(encoding="utf-8") == "one\n"
    assert b.read_text(encoding="utf-8") == "two\n"
    assert jarvis.state["undo"] == []
    assert jarvis.state["edited"] == []
    assert jarvis.state["task_baselines"] == {}


def test_edit_many_verifies_the_write_persisted(jarvis, monkeypatch, tmp_path):
    """Pre-fix: a write that silently did not land was reported as OK."""
    a = tmp_path / "a.txt"
    a.write_text("one\n", encoding="utf-8")
    _configure(monkeypatch, jarvis, edited=[], task_baselines={}, undo=[])

    def lying_write(path, text, expect_sha=None):
        Path(path).write_text("something else\n", encoding="utf-8")
        return True

    monkeypatch.setattr(jarvis, "write_text_preserve", lying_write)

    out = jarvis.edit_many([{"path": str(a), "start": 1, "end": 1, "new": "ONE"}])

    assert out.startswith("ERROR: edit_many rolled back"), out
    assert "did not persist" in out
    assert a.read_text(encoding="utf-8") == "one\n"
    assert jarvis.state["undo"] == []


def test_edit_many_rollback_clears_test_change_evidence(jarvis, monkeypatch, tmp_path):
    """A restored test file must not keep blocking auto-commit as "tests changed"."""
    tests = tmp_path / "tests"
    tests.mkdir()
    a, b = tests / "test_a.py", tests / "test_b.py"
    a.write_text("def test_a():\n    assert True\n", encoding="utf-8")
    b.write_text("def test_b():\n    assert True\n", encoding="utf-8")
    _fail_second_file(jarvis, monkeypatch, a, b)
    _configure(monkeypatch, jarvis, edited=[], test_edited=[], undo=[],
               allow_test_edits=True, task_baselines={},
               verification={"status": "PASS", "detail": "", "tests_changed": True})

    out = jarvis.edit_many([
        {"path": str(a), "start": 2, "end": 2, "new": "    assert 1"},
        {"path": str(b), "start": 2, "end": 2, "new": "    assert 2"},
    ])

    assert out.startswith("ERROR: edit_many rolled back"), out
    assert jarvis.state["test_edited"] == []
    assert jarvis.state["verification"]["tests_changed"] is False
    assert jarvis.state["task_verified"] is False


# --------------------------------------------------------------------------- #
# F5: after a failure, say what to do instead.
# --------------------------------------------------------------------------- #

def test_edit_file_failure_points_at_edit_symbol_for_python(jarvis, tmp_path):
    """Pre-fix: "closest lines" only; no cheaper way to apply the change."""
    f = tmp_path / "calc.py"
    f.write_text(
        "def total(items):\n"
        "    value = 0\n"
        "    for item in items:\n"
        "        value += item.price\n"
        "    return value\n",
        encoding="utf-8",
    )

    out = jarvis.edit_file("calc.py", "        value += item.unit_price", "        value += item.cost")

    assert out.startswith("ERROR: 'old' text not found"), out
    assert "def total" in out
    assert 'edit_symbol(path="calc.py", name="total"' in out


def test_edit_file_failure_does_not_offer_edit_symbol_for_other_languages(jarvis, tmp_path):
    """edit_symbol/replace_symbol are Python-only, so a .js file must not be sent there."""
    f = tmp_path / "app.js"
    f.write_text("function total(items) {\n  return items.length;\n}\n", encoding="utf-8")

    out = jarvis.edit_file("app.js", "  return items.total;", "  return items.cost;")

    assert out.startswith("ERROR: 'old' text not found"), out
    assert "edit_symbol" not in out


def test_blocked_tool_result_names_a_working_alternative(jarvis, monkeypatch, tmp_path):
    """Pre-fix: after 3 failures the tool was blocked with "try something else"
    and no usable redirect, which is how t3 stalled in the scorecard."""
    target = tmp_path / "app.py"
    target.write_text("def run():\n    return 1\n", encoding="utf-8")
    _configure(monkeypatch, jarvis, root=tmp_path, confirm=False, read_only=False,
               edited=[], undo=[], log=[], task="", task_criteria="",
               task_verified=False, edit_mode=False, speak=False, best_of_n=1,
               dirty_before=set(), test_on=False)

    rounds = {"n": 0}

    def fake_best(_messages):
        rounds["n"] += 1
        return ("working", _call(jarvis, "edit_file", {
            "path": "app.py", "old": f"missing line {rounds['n']}", "new": "x"}))

    monkeypatch.setattr(jarvis, "MAX_TOOL_ROUNDS", 4)
    monkeypatch.setattr(jarvis, "best_reply", fake_best)

    messages = []
    jarvis.run_turn("fix the bug in app.py", messages)

    tool_text = [m["content"] for m in messages if m.get("role") == "tool"]
    blocked = [t for t in tool_text if "failed 3 times" in t]
    assert blocked, f"no blocked-tool message in {tool_text}"
    assert "edit_symbol" in blocked[0] and "write_file" in blocked[0]


def test_every_mutating_tool_has_a_redirect(jarvis):
    """A new edit tool without a fallback would block the model with no next step."""
    missing = sorted(t for t in jarvis.EDIT_TOOLS if not jarvis._next_tool_hint(t))
    assert missing == []


def test_cancelled_edit_is_not_recorded_as_an_edit(jarvis, monkeypatch, tmp_path):
    """Pre-fix: a cancelled edit entered state["edited"], so /verify and
    auto_commit treated a change that never happened as a real one."""
    p = tmp_path / "a.txt"
    p.write_text("one\n", encoding="utf-8")
    _configure(monkeypatch, jarvis, edited=[], log=[])

    jarvis.log_event("edit_file", {"path": str(p)}, "Cancelled by user.")

    assert jarvis.state["edited"] == []
    assert jarvis.state["log"][-1].endswith("FAILED")


def test_failing_test_run_is_not_logged_as_ok(jarvis, monkeypatch):
    """Pre-fix: the log said "run_tests -> ok" for a failing suite, and that log
    is fed back to the model as "Recent actions"."""
    _configure(monkeypatch, jarvis, edited=[], log=[])

    jarvis.log_event("run_tests", {}, "[tests exit 1]\n2 failed, 5 passed")

    assert jarvis.state["log"][-1].endswith("-> tests exit 1")
    jarvis.log_event("run_tests", {}, "[tests exit 0]\n7 passed")
    assert jarvis.state["log"][-1].endswith("-> ok")


# --------------------------------------------------------------------------- #
# Undo has to be as honest as edit_many's rollback (same family as F3).
# --------------------------------------------------------------------------- #

def test_undo_keeps_the_entry_when_a_restore_fails(jarvis, monkeypatch, tmp_path, capsys):
    """Pre-fix: the entry was popped first, so a failed restore was unrecoverable
    while /undo printed only a one-line complaint."""
    p = tmp_path / "a.txt"
    p.write_text("one\n", encoding="utf-8")
    _configure(monkeypatch, jarvis, edited=[], log=[])
    assert jarvis.write_file(str(p), "two\n").startswith("OK")
    assert len(jarvis.state["undo"]) == 1

    def broken(path, data):
        raise OSError("file is locked by another process")

    real_atomic = jarvis.atomic_bytes
    monkeypatch.setattr(jarvis, "atomic_bytes", broken)
    jarvis.undo()
    out = capsys.readouterr().out

    assert "Undo partly failed" in out
    assert "/undo will try them again" in out
    assert p.read_text(encoding="utf-8") == "two\n"
    assert len(jarvis.state["undo"]) == 1, "a failed restore must stay retryable"

    monkeypatch.setattr(jarvis, "atomic_bytes", real_atomic)
    jarvis.undo()
    assert p.read_text(encoding="utf-8") == "one\n"
    assert jarvis.state["undo"] == []


def test_undo_clears_test_change_evidence_when_a_test_file_is_restored(
        jarvis, monkeypatch, tmp_path):
    """Pre-fix: a restored test file kept auto-commit blocked as "tests changed"."""
    tests = tmp_path / "tests"
    tests.mkdir()
    p = tests / "test_x.py"
    _configure(monkeypatch, jarvis, edited=[], test_edited=[], undo=[],
               allow_test_edits=True, task_baselines={})

    assert jarvis.write_file(str(p), "def test_x():\n    assert True\n").startswith("OK")
    assert jarvis.state["test_edited"] == ["tests/test_x.py"]

    jarvis.undo()

    assert not p.exists()
    assert jarvis.state["edited"] == []
    assert jarvis.state["test_edited"] == []
    assert jarvis.state["verification"]["tests_changed"] is False


# --------------------------------------------------------------------------- #
# Completion must read the answer the way a person reads it: "models.py" means
# "shopkit/models.py". A false INCOMPLETE also blocks auto-commit.
# --------------------------------------------------------------------------- #

def _passing(jarvis, monkeypatch, tmp_path, **values):
    _configure(monkeypatch, jarvis, root=tmp_path, completion=None,
               verification={"status": "PASS", "detail": "", "tests_changed": False},
               **values)


def test_bare_basename_in_the_answer_resolves_to_the_project_file(
        jarvis, monkeypatch, tmp_path):
    """Pre-fix (live smoke, 25K Ornith): a correct rename answer was marked
    INCOMPLETE with "claimed file models.py does not exist"."""
    pkg = tmp_path / "shopkit"
    pkg.mkdir()
    (pkg / "models.py").write_text("class Item:\n    unit_price = 1\n", encoding="utf-8")
    _passing(jarvis, monkeypatch, tmp_path, edited=["shopkit/models.py"],
             task_baselines={"shopkit/models.py": "class Item:\n    price = 1\n"})

    result = jarvis._assess_completion(
        "rename price to unit_price",
        "Renamed `price` to `unit_price` in `models.py`; tests pass.",
        True, {}, False)

    assert result["status"] == "COMPLETE", result["summary"]


def test_ambiguous_bare_name_falls_back_to_the_file_this_task_edited(
        jarvis, monkeypatch, tmp_path):
    """Two util.py files: the one this task edited is the one the answer means."""
    for name in ("alpha", "beta"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "util.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "beta" / "util.py").write_text("x = 2\n", encoding="utf-8")
    _passing(jarvis, monkeypatch, tmp_path, edited=["beta/util.py"],
             task_baselines={"beta/util.py": "x = 1\n"})

    result = jarvis._assess_completion(
        "fix the helper", "Updated `util.py` to return 2.", True, {}, False)

    assert result["status"] == "COMPLETE", result["summary"]


def test_a_claim_that_matches_no_project_file_is_still_reported(
        jarvis, monkeypatch, tmp_path):
    """Guard: the fix must not make every invented file name pass."""
    pkg = tmp_path / "shopkit"
    pkg.mkdir()
    (pkg / "models.py").write_text("x = 1\n", encoding="utf-8")
    _passing(jarvis, monkeypatch, tmp_path, edited=["shopkit/models.py"],
             task_baselines={"shopkit/models.py": "x = 0\n"})

    result = jarvis._assess_completion(
        "rename price", "Wrote `missing.py` with the new helper.", True, {}, False)

    assert result["status"] == "INCOMPLETE"
    assert any("missing.py does not exist" in r for r in result["reasons"])


def test_requested_bare_name_found_in_a_subfolder_is_not_reported_missing(
        jarvis, monkeypatch, tmp_path):
    """Pre-fix: "create utils.py" failed completion when the file was shopkit/utils.py."""
    pkg = tmp_path / "shopkit"
    pkg.mkdir()
    (pkg / "utils.py").write_text("def slug(s):\n    return s.lower()\n", encoding="utf-8")
    _passing(jarvis, monkeypatch, tmp_path, edited=["shopkit/utils.py"],
             task_baselines={"shopkit/utils.py": None})

    result = jarvis._assess_completion(
        "Create utils.py with a helper.", "Done: `utils.py` has the helper.", True, {}, False)

    assert result["status"] == "COMPLETE", result["summary"]


# --------------------------------------------------------------------------- #
# A recovered failure is not an unfinished task (live smoke, 25K Ornith).
# --------------------------------------------------------------------------- #

def test_superseded_edit_failure_does_not_mark_a_verified_turn_incomplete(
        jarvis, monkeypatch, tmp_path):
    """Pre-fix: edit_many failed, the model recovered with edit_file, the suite
    went green, and completion still said INCOMPLETE (which blocks auto-commit)."""
    pkg = tmp_path / "shopkit"
    pkg.mkdir()
    (pkg / "models.py").write_text("class Item:\n    unit_price = 1\n", encoding="utf-8")
    _passing(jarvis, monkeypatch, tmp_path, edited=["shopkit/models.py"],
             task_baselines={"shopkit/models.py": "class Item:\n    price = 1\n"})

    result = jarvis._assess_completion(
        "rename price to unit_price", "Renamed it; tests pass.", True,
        {"edit_many": "ERROR: edit rejected: would not compile"}, False)

    assert result["status"] == "COMPLETE", result["summary"]


def test_failed_auxiliary_command_does_not_mark_a_verified_turn_incomplete(
        jarvis, monkeypatch, tmp_path):
    """Pre-fix: one failing shell command kept the turn INCOMPLETE forever."""
    pkg = tmp_path / "shopkit"
    pkg.mkdir()
    (pkg / "models.py").write_text("x = 2\n", encoding="utf-8")
    _passing(jarvis, monkeypatch, tmp_path, edited=["shopkit/models.py"],
             task_baselines={"shopkit/models.py": "x = 1\n"})

    result = jarvis._assess_completion(
        "fix models.py", "Fixed; tests pass.", True,
        {"run_command": "ERROR: the command failed"}, False)

    assert result["status"] == "COMPLETE", result["summary"]


def test_failed_edit_with_no_diff_is_still_incomplete(jarvis, monkeypatch, tmp_path):
    """Guard: a failure is only forgiven when real evidence covers it."""
    _passing(jarvis, monkeypatch, tmp_path, edited=[], task_baselines={})

    result = jarvis._assess_completion(
        "fix models.py", "Done, fixed it.", True,
        {"edit_many": "ERROR: edit rejected: would not compile"}, False)

    assert result["status"] == "INCOMPLETE"
    assert any("edit_many" in r for r in result["reasons"])


def test_failed_edit_with_unverified_tests_is_still_incomplete(
        jarvis, monkeypatch, tmp_path):
    """Guard: a diff alone does not cover a failure when the suite is not PASS."""
    pkg = tmp_path / "shopkit"
    pkg.mkdir()
    (pkg / "models.py").write_text("x = 2\n", encoding="utf-8")
    _configure(monkeypatch, jarvis, root=tmp_path, completion=None, edited=["shopkit/models.py"],
               task_baselines={"shopkit/models.py": "x = 1\n"},
               verification={"status": "NOT_RUN", "detail": "", "tests_changed": False})

    result = jarvis._assess_completion(
        "fix models.py", "Fixed it.", True,
        {"edit_many": "ERROR: edit rejected: would not compile"}, False)

    assert result["status"] == "INCOMPLETE"
    assert any("edit_many" in r for r in result["reasons"])



