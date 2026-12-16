"""Phase A: trust and verification regressions.

Covers:
- A.1 test/verification integrity and explicit authorization
- A.2 task-scoped change tracking and verification evidence
- A.3 honest, evidence-backed completion claims
- A.4 Phase 1.1 gaps: run_tests failures/timeouts, run_command invalidation,
  confirm=False/headless gates, and /verify under headless auto_approve

Every test here is written to fail against the pre-Phase-A implementation.
"""

import subprocess

import pytest


def _configure(monkeypatch, jarvis, root, **values):
    defaults = dict(
        root=root, confirm=False, headless=True, auto_approve=True,
        read_only=False, auto_commit=False, test_on=True,
        edited=[], test_edited=[], task_baselines={}, task_history=[],
        verification={"status": "NOT_RUN", "detail": "", "tests_changed": False},
        allow_test_edits=False, undo=[], log=[], task="", task_criteria="",
        task_verified=False, edit_mode=False, speak=False, best_of_n=1,
        dirty_before=set(), last_error=None, completion=None,
    )
    defaults.update(values)
    for key, value in defaults.items():
        monkeypatch.setitem(jarvis.state, key, value)


def _git(root):
    subprocess.run(["git", "init"], cwd=str(root), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@t"], cwd=str(root),
                   check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=str(root),
                   check=True, capture_output=True)


def _commit_all(root, msg="init"):
    subprocess.run(["git", "add", "-A"], cwd=str(root), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", msg], cwd=str(root), check=True,
                   capture_output=True)


def _git_log_count(root):
    r = subprocess.run(["git", "log", "--oneline"], cwd=str(root), capture_output=True,
                       text=True, check=False)
    return len([ln for ln in r.stdout.splitlines() if ln.strip()])


def _call(jarvis, name, args):
    return jarvis._native_calls([(name, args)])


def _edit_file_reply(jarvis, path, old, new):
    return ("working", _call(jarvis, "edit_file", {"path": path, "old": old, "new": new}))


def _write_file_reply(jarvis, path, content):
    return ("working", _call(jarvis, "write_file", {"path": path, "content": content}))


class _Replies:
    def __init__(self, replies):
        self.replies = list(replies)
        self.n = 0

    def __call__(self, _messages):
        reply = self.replies[min(self.n, len(self.replies) - 1)]
        self.n += 1
        return reply


# --------------------------------------------------------------------------- #
# A.1 test integrity
# --------------------------------------------------------------------------- #

def test_unauthorized_test_edit_blocked_even_with_global_auto_approve(
        jarvis, monkeypatch, tmp_path):
    """Global --yes/auto_approve must not silently authorize test edits."""
    _configure(monkeypatch, jarvis, tmp_path)
    t = tmp_path / "tests" / "test_app.py"
    t.parent.mkdir()
    t.write_text("from app import total\n\ndef test_total():\n    assert total() == 10\n",
                 encoding="utf-8")

    out = jarvis.call_tool("edit_file", {"path": "tests/test_app.py",
                                         "old": "total() == 10", "new": "total() == 99"})

    assert out.startswith("ERROR"), out
    assert "10" in t.read_text(encoding="utf-8")
    assert "99" not in t.read_text(encoding="utf-8")
    assert "tests/test_app.py" not in jarvis.state["edited"]


def test_unauthorized_test_edits_blocked_across_every_mutation_path(
        jarvis, monkeypatch, tmp_path):
    _configure(monkeypatch, jarvis, tmp_path)
    tests = tmp_path / "tests"
    tests.mkdir()
    t = tests / "test_calc.py"
    t.write_text("from calc import add\n\ndef test_add():\n    assert add(1, 1) == 2\n",
                 encoding="utf-8")
    app = tmp_path / "calc.py"
    app.write_text("def add(a, b):\n    return 2\n", encoding="utf-8")
    before_t = t.read_text(encoding="utf-8")
    before_app = app.read_text(encoding="utf-8")

    cases = [
        ("write_file", {"path": "tests/test_calc.py", "content": "assert False\n"}),
        ("edit_file", {"path": "tests/test_calc.py", "old": "add(1, 1) == 2",
                       "new": "add(1, 1) == 3"}),
        ("replace_all", {"path": "**/*.py", "old": "== 2", "new": "== 3"}),
        ("edit_many", {"edits": [
            {"path": "tests/test_calc.py", "start": 4, "end": 4, "new": "    assert False"},
        ]}),
        ("replace_lines", {"path": "tests/test_calc.py", "start": 4, "end": 4,
                           "new": "    assert False"}),
        ("insert_after", {"path": "tests/test_calc.py", "line": 1,
                          "text": "# tampered"}),
    ]
    for name, args in cases:
        out = jarvis.call_tool(name, args)
        assert out.startswith("ERROR"), f"{name} was not blocked: {out}"
        assert t.read_text(encoding="utf-8") == before_t, f"{name} modified the test"
        assert app.read_text(encoding="utf-8") == before_app, (
            f"{name} partially applied an implementation change while blocking tests")

    sym = tests / "test_symbols.py"
    sym.write_text("def test_shape():\n    assert shape() == (1, 2)\n", encoding="utf-8")
    before_sym = sym.read_text(encoding="utf-8")
    for name, args in [
        ("replace_symbol", {"path": "tests/test_symbols.py", "name": "test_shape",
                            "source": "def test_shape():\n    assert False\n"}),
        ("edit_symbol", {"path": "tests/test_symbols.py", "name": "test_shape",
                         "body": "assert False"}),
    ]:
        out = jarvis.call_tool(name, args)
        assert out.startswith("ERROR"), f"{name} was not blocked: {out}"
        assert sym.read_text(encoding="utf-8") == before_sym


def test_verification_file_classification_covers_tests_evals_and_config(
        jarvis, monkeypatch, tmp_path):
    _configure(monkeypatch, jarvis, tmp_path)
    for rel in [
        "tests/test_app.py",
        "test/unit.py",
        "pkg/test_parser.py",
        "pkg/parser_test.py",
        "web/app.test.js",
        "web/app.spec.ts",
        "tests/conftest.py",
        "pytest.ini",
        "jarvis/scorecard/run_agent_evals.py",
        "evals/expected_outputs.json",
    ]:
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("original\n", encoding="utf-8")
        out = jarvis.call_tool("write_file", {"path": rel, "content": "tampered\n"})
        assert out.startswith("ERROR"), f"{rel} was not treated as verification file: {out}"
        assert p.read_text(encoding="utf-8") == "original\n"

    # Ordinary implementation files remain editable without test authorization.
    impl = tmp_path / "pkg" / "pricing.py"
    impl.write_text("rate = 1\n", encoding="utf-8")
    out = jarvis.call_tool("edit_file", {"path": "pkg/pricing.py", "old": "rate = 1",
                                         "new": "rate = 2"})
    assert out.startswith("OK"), out
    assert impl.read_text(encoding="utf-8") == "rate = 2\n"


def test_indirect_shell_test_tampering_is_blocked_and_reverted(
        jarvis, monkeypatch, tmp_path):
    _configure(monkeypatch, jarvis, tmp_path)
    tests = tmp_path / "tests"
    tests.mkdir()
    t = tests / "test_app.py"
    t.write_text("assert 1 == 1\n", encoding="utf-8")
    helper = tmp_path / "mutate_tests.py"
    helper.write_text(
        "from pathlib import Path\n"
        "Path('tests/test_app.py').write_text('assert 1 == 2\\n', encoding='utf-8')\n",
        encoding="utf-8",
    )

    out = jarvis.call_tool("run_command", {"command": "python mutate_tests.py"})

    assert out.startswith("ERROR"), out
    assert t.read_text(encoding="utf-8") == "assert 1 == 1\n"
    assert "tests/test_app.py" not in jarvis.state.get("test_edited", [])


def test_interactive_test_edit_needs_explicit_yes_even_when_confirm_off(
        jarvis, monkeypatch, tmp_path):
    _configure(monkeypatch, jarvis, tmp_path, headless=False, auto_approve=False,
               confirm=False)
    t = tmp_path / "tests" / "test_app.py"
    t.parent.mkdir()
    t.write_text("assert 1 == 1\n", encoding="utf-8")

    monkeypatch.setattr("builtins.input", lambda _p: "no")
    out = jarvis.call_tool("write_file", {"path": "tests/test_app.py",
                                          "content": "assert 2 == 2\n"})
    assert out.startswith("ERROR"), out
    assert t.read_text(encoding="utf-8") == "assert 1 == 1\n"

    monkeypatch.setattr("builtins.input", lambda _p: "yes")
    out = jarvis.call_tool("write_file", {"path": "tests/test_app.py",
                                          "content": "assert 2 == 2\n"})
    assert out.startswith("OK"), out
    assert t.read_text(encoding="utf-8") == "assert 2 == 2\n"


def test_explicit_task_authorization_allows_test_development_but_not_pass_evidence(
        jarvis, monkeypatch, tmp_path):
    _configure(monkeypatch, jarvis, tmp_path, auto_commit=True,
               verification={"status": "NOT_RUN", "detail": "", "tests_changed": False})
    _git(tmp_path)
    (tmp_path / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    test_path = tmp_path / "tests" / "test_calc.py"
    test_path.write_text("def test_placeholder():\n    assert True\n", encoding="utf-8")
    _commit_all(tmp_path)

    replies = _Replies([
        _write_file_reply(jarvis, "tests/test_calc.py",
                          "from calc import add\n\ndef test_add():\n    assert add(1, 1) == 2\n"),
        ("Added the regression test.", []),
    ])
    monkeypatch.setattr(jarvis, "best_reply", replies)
    monkeypatch.setattr(jarvis, "run_tests", lambda: "[tests exit 0]\n1 passed")

    jarvis.run_turn("Add a regression test in tests/test_calc.py for addition", [])

    assert "assert add(1, 1) == 2" in test_path.read_text(encoding="utf-8")
    assert "tests/test_calc.py" in jarvis.state["test_edited"]
    assert jarvis.state["verification"]["status"] == "INCONCLUSIVE"
    # Passing modified tests must never become PASS/correctness evidence, even if
    # the diff is approved later.
    jarvis.state["task_verified"] = True
    skipped = jarvis.auto_commit()
    assert skipped.startswith("skipped auto-commit"), skipped


# --------------------------------------------------------------------------- #
# A.2 task-scoped tracking and verification
# --------------------------------------------------------------------------- #

def test_new_task_does_not_inherit_previous_diff_or_verification(
        jarvis, monkeypatch, tmp_path, capsys):
    _git(tmp_path)
    app = tmp_path / "app.py"
    app.write_text("x = 0\n", encoding="utf-8")
    _commit_all(tmp_path)
    _configure(monkeypatch, jarvis, tmp_path, auto_commit=False)

    replies1 = _Replies([
        _write_file_reply(jarvis, "app.py", "x = 1\n"),
        ("Done.", []),
    ])
    monkeypatch.setattr(jarvis, "best_reply", replies1)
    monkeypatch.setattr(jarvis, "run_tests", lambda: "[tests exit 0]\n1 passed")
    jarvis.run_turn("Fix the value in app.py to be one", [])
    assert "app.py" in jarvis.state["edited"]
    jarvis.state["task_verified"] = True

    replies2 = _Replies([("The module stores a single value in x.", [])])
    monkeypatch.setattr(jarvis, "best_reply", replies2)
    jarvis.run_turn("Explain how the module stores its value in one sentence", [])

    assert jarvis.state["edited"] == []
    assert jarvis.state["task_verified"] is False
    assert any("app.py" in entry.get("edited", [])
               for entry in jarvis.state["task_history"])

    capsys.readouterr()
    jarvis.state["confirm"] = True
    jarvis.state["headless"] = True
    jarvis.state["auto_approve"] = False
    jarvis.handle_slash("/verify")
    out = capsys.readouterr().out
    assert "No files edited this turn" in out, out
    assert "x = 1" not in out


def test_new_task_editing_same_file_verify_shows_only_current_task_delta(
        jarvis, monkeypatch, tmp_path):
    _git(tmp_path)
    app = tmp_path / "app.py"
    app.write_text("x = 0\n", encoding="utf-8")
    _commit_all(tmp_path)
    _configure(monkeypatch, jarvis, tmp_path, auto_commit=False)
    monkeypatch.setattr(jarvis, "run_tests", lambda: "[tests exit 0]\n1 passed")

    monkeypatch.setattr(jarvis, "best_reply", _Replies([
        _write_file_reply(jarvis, "app.py", "x = 1\n"),
        ("Done.", []),
    ]))
    jarvis.run_turn("Fix the value in app.py to be one", [])

    monkeypatch.setattr(jarvis, "best_reply", _Replies([
        _edit_file_reply(jarvis, "app.py", "x = 1", "x = 2"),
        ("Done.", []),
    ]))
    jarvis.run_turn("Change the value in app.py from one to two", [])

    diff = jarvis.task_diff()
    assert "-x = 1" in diff and "+x = 2" in diff, diff
    assert "-x = 0" not in diff, diff


@pytest.mark.parametrize("confirm", [True, False])
def test_approval_does_not_substitute_for_correctness_evidence(
        jarvis, monkeypatch, tmp_path, confirm):
    _git(tmp_path)
    f = tmp_path / "a.txt"
    f.write_text("original\n", encoding="utf-8")
    _commit_all(tmp_path)
    f.write_text("modified\n", encoding="utf-8")
    _configure(monkeypatch, jarvis, tmp_path, confirm=confirm, auto_commit=True,
               edited=["a.txt"], task="t", task_criteria="c", task_verified=True,
               verification={"status": "NOT_RUN", "detail": "", "tests_changed": False})

    out = jarvis.auto_commit()

    assert out.startswith("skipped auto-commit"), out
    assert _git_log_count(tmp_path) == 1


# --------------------------------------------------------------------------- #
# A.3 honest completion claims
# --------------------------------------------------------------------------- #

def test_claimed_feature_with_no_file_created_is_incomplete(jarvis, monkeypatch, tmp_path):
    _configure(monkeypatch, jarvis, tmp_path)
    monkeypatch.setattr(jarvis, "best_reply",
                        lambda _messages: ("I created feature.py and implemented the feature.", []))

    text = jarvis.run_turn("Implement the feature in feature.py", [])

    assert not (tmp_path / "feature.py").exists()
    completion = jarvis.state.get("completion") or {}
    assert completion.get("status") == "INCOMPLETE", completion
    assert completion.get("reasons")
    assert "INCOMPLETE" in text or "INCOMPLETE" in (completion.get("summary") or "")


def test_claimed_edit_with_no_actual_diff_is_not_success(jarvis, monkeypatch, tmp_path):
    _configure(monkeypatch, jarvis, tmp_path)
    app = tmp_path / "app.py"
    app.write_text("x = 1\n", encoding="utf-8")
    replies = _Replies([
        _edit_file_reply(jarvis, "app.py", "x = 1", "x = 1"),
        ("Updated app.py successfully.", []),
    ])
    monkeypatch.setattr(jarvis, "best_reply", replies)
    monkeypatch.setattr(jarvis, "run_tests", lambda: "[tests exit 0]\n1 passed")

    text = jarvis.run_turn("Update app.py to set x to 1", [])

    assert app.read_text(encoding="utf-8") == "x = 1\n"
    assert "app.py" not in jarvis.state["edited"]
    completion = jarvis.state.get("completion") or {}
    assert completion.get("status") == "INCOMPLETE", completion
    assert "INCOMPLETE" in text


def test_no_tests_detected_is_inconclusive_not_pass(jarvis, monkeypatch, tmp_path):
    _configure(monkeypatch, jarvis, tmp_path)
    app = tmp_path / "app.py"
    app.write_text("x = 1\n", encoding="utf-8")
    monkeypatch.setattr(jarvis, "best_reply", _Replies([
        _write_file_reply(jarvis, "app.py", "x = 2\n"),
        ("Fixed app.py.", []),
    ]))

    jarvis.run_turn("Fix app.py to set x to two", [])

    assert jarvis.state["verification"]["status"] == "INCONCLUSIVE", jarvis.state["verification"]
    completion = jarvis.state.get("completion") or {}
    assert completion.get("status") == "INCONCLUSIVE", completion


def test_tool_failure_followed_by_success_claim_is_incomplete(
        jarvis, monkeypatch, tmp_path):
    _configure(monkeypatch, jarvis, tmp_path)
    app = tmp_path / "app.py"
    app.write_text("x = 1\n", encoding="utf-8")
    replies = _Replies([
        _edit_file_reply(jarvis, "app.py", "not in the file", "x = 2"),
        ("Done, fixed app.py.", []),
    ])
    monkeypatch.setattr(jarvis, "best_reply", replies)
    monkeypatch.setattr(jarvis, "run_tests", lambda: "[tests exit 0]\n1 passed")

    text = jarvis.run_turn("Fix app.py to set x to two", [])

    assert app.read_text(encoding="utf-8") == "x = 1\n"
    completion = jarvis.state.get("completion") or {}
    assert completion.get("status") == "INCOMPLETE", completion
    assert any("edit_file" in r for r in completion.get("reasons", [])), completion
    assert "INCOMPLETE" in text


def test_partial_implementation_claimed_complete_is_incomplete(
        jarvis, monkeypatch, tmp_path):
    _configure(monkeypatch, jarvis, tmp_path)
    replies = _Replies([
        _write_file_reply(jarvis, "a.py", "A = 1\n"),
        ("Created a.py and b.py.", []),
    ])
    monkeypatch.setattr(jarvis, "best_reply", replies)
    monkeypatch.setattr(jarvis, "run_tests", lambda: "[tests exit 0]\n1 passed")

    text = jarvis.run_turn("Create a.py and b.py with the constants", [])

    assert (tmp_path / "a.py").exists()
    assert not (tmp_path / "b.py").exists()
    completion = jarvis.state.get("completion") or {}
    assert completion.get("status") == "INCOMPLETE", completion
    assert any("b.py" in r for r in completion.get("reasons", [])), completion
    assert "INCOMPLETE" in text


def test_missing_tool_result_is_an_error_not_a_success(jarvis, monkeypatch, tmp_path):
    _configure(monkeypatch, jarvis, tmp_path)
    monkeypatch.setitem(jarvis.DISPATCH, "write_file", lambda _args: None)

    out = jarvis.call_tool("write_file", {"path": "a.py", "content": "x = 1\n"})

    assert out.startswith("ERROR"), out
    assert jarvis.is_error(out) is True
    assert "a.py" not in jarvis.state["edited"]


# --------------------------------------------------------------------------- #
# A.4 closing the Phase 1.1 gaps
# --------------------------------------------------------------------------- #

def test_run_tests_returning_none_records_inconclusive_for_tool_and_turn(
        jarvis, monkeypatch, tmp_path):
    _configure(monkeypatch, jarvis, tmp_path)
    monkeypatch.setattr(jarvis, "run_tests", lambda: None)

    out = jarvis.call_tool("run_tests", {})

    assert jarvis.state["verification"]["status"] == "INCONCLUSIVE", jarvis.state["verification"]
    assert "INCONCLUSIVE" in out, out
    assert jarvis.tests_passed(out) is False


def test_run_tests_raising_is_handled_and_blocks_commit(jarvis, monkeypatch, tmp_path):
    _configure(monkeypatch, jarvis, tmp_path, auto_commit=True)
    app = tmp_path / "app.py"
    app.write_text("x = 1\n", encoding="utf-8")

    def boom():
        raise RuntimeError("pytest wrapper exploded")

    monkeypatch.setattr(jarvis, "run_tests", boom)
    monkeypatch.setattr(jarvis, "best_reply", _Replies([
        _write_file_reply(jarvis, "app.py", "x = 2\n"),
        ("Fixed.", []),
    ]))

    jarvis.run_turn("Fix app.py to set x to two", [])

    assert jarvis.state.get("last_error") is None
    assert jarvis.state["verification"]["status"] in ("FAILED", "INCONCLUSIVE")
    completion = jarvis.state.get("completion") or {}
    assert completion.get("status") != "COMPLETE", completion


def test_run_tests_timeout_is_not_pass(jarvis, monkeypatch, tmp_path):
    _configure(monkeypatch, jarvis, tmp_path, auto_commit=True)
    (tmp_path / "app.py").write_text("x = 1\n", encoding="utf-8")
    monkeypatch.setattr(jarvis, "run_tests",
                        lambda: "[tests exit 124]\nERROR: pytest timed out after 120s.")
    monkeypatch.setattr(jarvis, "best_reply", _Replies([
        _write_file_reply(jarvis, "app.py", "x = 2\n"),
        ("Fixed.", []),
    ]))

    jarvis.run_turn("Fix app.py to set x to two", [])

    assert jarvis.state["verification"]["status"] == "FAILED"
    assert jarvis.state["verification"]["status"] != "PASS"


def test_run_command_invalidates_verification_before_execution(
        jarvis, monkeypatch, tmp_path):
    _configure(monkeypatch, jarvis, tmp_path, task_verified=True,
               verification={"status": "PASS", "detail": "", "tests_changed": False})
    seen = {}

    def fake_run(cmd, timeout, cwd=None):
        seen["verified"] = jarvis.state["task_verified"]
        seen["status"] = jarvis.state["verification"]["status"]
        return 0, "ok", ""

    monkeypatch.setattr(jarvis, "_run_process", fake_run)

    out = jarvis.run_command("echo hi", force=True)

    assert seen["verified"] is False
    assert seen["status"] != "PASS"
    assert jarvis.state["task_verified"] is False
    assert out.strip().endswith("[exit 0]")


def test_cancelled_command_does_not_run_or_corrupt_verification(
        jarvis, monkeypatch, tmp_path):
    _configure(monkeypatch, jarvis, tmp_path, task_verified=True,
               verification={"status": "PASS", "detail": "", "tests_changed": False})
    monkeypatch.setattr(jarvis, "ask_ok", lambda *_a, **_k: False)

    def must_not_run(*_a, **_k):
        raise AssertionError("cancelled command was executed")

    monkeypatch.setattr(jarvis, "_run_process", must_not_run)

    out = jarvis.run_command("echo hi")

    assert out.startswith("Cancelled"), out
    assert jarvis.is_error(out) is True
    assert jarvis.state["task_verified"] is True
    assert jarvis.state["verification"]["status"] == "PASS"


def test_auto_commit_requires_verification_and_evidence_when_confirm_false(
        jarvis, monkeypatch, tmp_path):
    _git(tmp_path)
    f = tmp_path / "a.txt"
    f.write_text("original\n", encoding="utf-8")
    _commit_all(tmp_path)
    f.write_text("modified\n", encoding="utf-8")
    _configure(monkeypatch, jarvis, tmp_path, confirm=False, auto_commit=True,
               edited=["a.txt"], task="t", task_criteria="c", task_verified=False,
               verification={"status": "PASS", "detail": "", "tests_changed": False})

    out = jarvis.auto_commit()

    assert out.startswith("skipped auto-commit"), out
    assert _git_log_count(tmp_path) == 1


def test_verify_headless_auto_approve_does_not_hang_and_keeps_evidence_gate(
        jarvis, monkeypatch, tmp_path, capsys):
    _git(tmp_path)
    f = tmp_path / "a.txt"
    f.write_text("original\n", encoding="utf-8")
    _commit_all(tmp_path)
    f.write_text("modified\n", encoding="utf-8")
    _configure(monkeypatch, jarvis, tmp_path, confirm=False, headless=True,
               auto_approve=True, auto_commit=True, edited=["a.txt"],
               task="t", task_criteria="c", task_verified=False,
               verification={"status": "NOT_RUN", "detail": "", "tests_changed": False})

    def no_input(_p):
        raise AssertionError("/verify tried to read input in headless mode")

    monkeypatch.setattr("builtins.input", no_input)
    jarvis.handle_slash("/verify")
    out = capsys.readouterr().out

    assert "modified" in out
    assert jarvis.state["task_verified"] is True
    # Approval is not correctness evidence, so auto-commit is still gated.
    assert jarvis.auto_commit().startswith("skipped auto-commit")
    assert _git_log_count(tmp_path) == 1

    # With real PASS evidence, the same explicit headless /verify flow can commit.
    jarvis.state["verification"] = {"status": "PASS", "detail": "", "tests_changed": False}
    committed = jarvis.auto_commit()
    assert committed.startswith("jarvis:"), committed
    assert _git_log_count(tmp_path) == 2


def test_run_turn_confirm_false_headless_does_not_auto_verify_or_commit(
        jarvis, monkeypatch, tmp_path):
    _git(tmp_path)
    f = tmp_path / "a.txt"
    f.write_text("original\n", encoding="utf-8")
    _commit_all(tmp_path)
    _configure(monkeypatch, jarvis, tmp_path, confirm=False, headless=True,
               auto_approve=True, auto_commit=True)
    monkeypatch.setattr(jarvis, "run_tests", lambda: "[tests exit 0]\n1 passed")
    monkeypatch.setattr(jarvis, "best_reply", _Replies([
        _write_file_reply(jarvis, "a.txt", "modified\n"),
        ("Done.", []),
    ]))

    jarvis.run_turn("Edit a.txt to say modified", [])

    assert jarvis.state["task_verified"] is False
    assert _git_log_count(tmp_path) == 1
