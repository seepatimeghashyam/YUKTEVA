"""Phase 1 reliability regressions: F1 (loop exhaustion), F2 (verification
lifecycle), F4 (persisted turn-state validation).

Each test below is written to fail against the pre-fix implementation and pass
only once the underlying defect is fixed. The pre-fix failure mode is noted in
the test docstring so a future reader can tell a regression from a refactor.
"""

import json
import subprocess

import pytest


def _configure(monkeypatch, nala, **values):
    for key, value in values.items():
        monkeypatch.setitem(nala.state, key, value)


def _git_init(root):
    subprocess.run(["git", "init"], cwd=str(root), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@t"], cwd=str(root),
                   check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=str(root),
                   check=True, capture_output=True)


def _edit_call(nala, path, content):
    return nala._native_calls([("write_file", {"path": str(path), "content": content})])


# --------------------------------------------------------------------------- #
# F1: the model can run out of tool rounds immediately after an edit.
# --------------------------------------------------------------------------- #

def test_loop_exhaustion_runs_tests_and_blocks_failed_commit(
        nala, monkeypatch, tmp_path):
    """Pre-fix: exhaustion skipped run_tests, so a failing project was auto-committed."""
    target = tmp_path / "app.py"
    target.write_text("x = 0\n", encoding="utf-8")
    _configure(monkeypatch, nala, root=tmp_path, confirm=False, headless=True,
               auto_approve=True, read_only=False, auto_commit=True, test_on=True,
               edited=[], undo=[], log=[], task="", task_criteria="",
               task_verified=False, edit_mode=False, speak=False, best_of_n=1,
               dirty_before=set())

    rounds = {"n": 0}

    def fake_best(_messages):
        rounds["n"] += 1
        return ("working", _edit_call(nala, target, f"x = {rounds['n']}\n"))

    tested = {"n": 0}

    def fake_tests():
        tested["n"] += 1
        return "[tests exit 1]\nFAILED test_app.py::test_value"

    commits = {"n": 0}

    def fake_commit():
        commits["n"] += 1
        return "nala: should not have committed"

    monkeypatch.setattr(nala, "MAX_TOOL_ROUNDS", 3)
    monkeypatch.setattr(nala, "best_reply", fake_best)
    monkeypatch.setattr(nala, "run_tests", fake_tests)
    monkeypatch.setattr(nala, "auto_commit", fake_commit)

    nala.run_turn("fix the loop bug now", [])

    assert rounds["n"] == 3
    assert tested["n"] == 1, "the final edit was never tested after loop exhaustion"
    assert commits["n"] == 0, "a failing test run must block auto-commit"


def test_loop_exhaustion_blocks_commit_even_when_tests_pass(
        nala, monkeypatch, tmp_path):
    """Pre-fix: exhausted turns auto-committed partial work with no completion signal."""
    target = tmp_path / "app.py"
    target.write_text("x = 0\n", encoding="utf-8")
    _configure(monkeypatch, nala, root=tmp_path, confirm=False, headless=True,
               auto_approve=True, read_only=False, auto_commit=True, test_on=True,
               edited=[], undo=[], log=[], task="", task_criteria="",
               task_verified=False, edit_mode=False, speak=False, best_of_n=1,
               dirty_before=set())

    rounds = {"n": 0}

    def fake_best(_messages):
        rounds["n"] += 1
        return ("working", _edit_call(nala, target, f"x = {rounds['n']}\n"))

    tested = {"n": 0}
    monkeypatch.setattr(nala, "MAX_TOOL_ROUNDS", 2)
    monkeypatch.setattr(nala, "best_reply", fake_best)

    def fake_tests():
        tested["n"] += 1
        return "[tests exit 0]\n1 passed"

    monkeypatch.setattr(nala, "run_tests", fake_tests)

    commits = {"n": 0}

    def fake_commit():
        commits["n"] += 1
        return "nala: should not have committed"

    monkeypatch.setattr(nala, "auto_commit", fake_commit)

    nala.run_turn("fix the loop bug now", [])

    assert rounds["n"] == 2
    assert tested["n"] == 1
    assert commits["n"] == 0, "exhausted turns must not auto-commit unfinished work"


def test_normal_completion_still_runs_tests_and_commits(
        nala, monkeypatch, tmp_path):
    """Guard: the F1 fix must not stop a normally finished turn from committing."""
    target = tmp_path / "app.py"
    target.write_text("x = 0\n", encoding="utf-8")
    _configure(monkeypatch, nala, root=tmp_path, confirm=True, headless=True,
               auto_approve=True, read_only=False, auto_commit=True, test_on=True,
               edited=[], undo=[], log=[], task="", task_criteria="",
               task_verified=False, edit_mode=False, speak=False, best_of_n=1,
               dirty_before=set())

    replies = [
        ("working", _edit_call(nala, target, "x = 1\n")),
        ("Done.", []),
    ]
    calls = {"n": 0}

    def fake_best(_messages):
        reply = replies[min(calls["n"], len(replies) - 1)]
        calls["n"] += 1
        return reply

    monkeypatch.setattr(nala, "MAX_TOOL_ROUNDS", 5)
    monkeypatch.setattr(nala, "best_reply", fake_best)
    monkeypatch.setattr(nala, "run_tests", lambda: "[tests exit 0]\n1 passed")

    commits = {"n": 0}

    def fake_commit():
        commits["n"] += 1
        return "nala: committed"

    monkeypatch.setattr(nala, "auto_commit", fake_commit)

    nala.run_turn("fix the value", [])

    assert calls["n"] == 2
    assert commits["n"] == 1


# --------------------------------------------------------------------------- #
# F2: verification must die with the diff it approved.
# --------------------------------------------------------------------------- #

def test_edit_file_invalidates_prior_verification(nala, monkeypatch, tmp_path):
    """Pre-fix: task_verified stayed True after a later edit changed the diff."""
    target = tmp_path / "a.py"
    target.write_text("value = 1\n", encoding="utf-8")
    _configure(monkeypatch, nala, root=tmp_path, confirm=False, headless=True,
               auto_approve=True, read_only=False, task_verified=True,
               edited=[], undo=[], log=[])

    out = nala.call_tool("edit_file", {"path": "a.py", "old": "value = 1",
                                         "new": "value = 2"})
    assert out.startswith("OK"), out
    assert nala.state["task_verified"] is False


def test_replace_all_invalidates_prior_verification(nala, monkeypatch, tmp_path):
    target = tmp_path / "b.py"
    target.write_text("price = 1\n", encoding="utf-8")
    _configure(monkeypatch, nala, root=tmp_path, confirm=False, headless=True,
               auto_approve=True, read_only=False, task_verified=True,
               edited=[], undo=[], log=[])

    out = nala.call_tool("replace_all", {"path": "b.py", "old": "price",
                                           "new": "cost"})
    assert out.startswith("OK"), out
    assert nala.state["task_verified"] is False


def test_edit_many_invalidates_prior_verification(nala, monkeypatch, tmp_path):
    target = tmp_path / "c.py"
    target.write_text("value = 1\n", encoding="utf-8")
    _configure(monkeypatch, nala, root=tmp_path, confirm=False, headless=True,
               auto_approve=True, read_only=False, task_verified=True,
               edited=[], undo=[], log=[])

    out = nala.call_tool("edit_many", {"edits": [
        {"path": "c.py", "start": 1, "end": 1, "new": "value = 3"},
    ]})
    assert out.startswith("OK"), out
    assert nala.state["task_verified"] is False


def test_new_task_clears_stale_criteria_and_verification(
        nala, monkeypatch, tmp_path):
    """Pre-fix: a non-edit request inherited the previous task's verified state."""
    _configure(monkeypatch, nala, root=tmp_path, confirm=False, headless=True,
               auto_approve=True, read_only=False, auto_commit=False, test_on=True,
               edited=[], undo=[], log=[], task="old task",
               task_criteria="old criteria", task_verified=True,
               edit_mode=False, speak=False, best_of_n=1, dirty_before=set())
    monkeypatch.setattr(nala, "best_reply",
                        lambda _messages: ("It applies the discount first.", []))

    prompt = "Explain how the pricing module computes totals in two sentences"
    nala.run_turn(prompt, [])

    assert nala.state["task"] == prompt[:240]
    assert nala.state["task_criteria"] == ""
    assert nala.state["task_verified"] is False


def test_verify_command_clears_stale_verification_when_diff_is_empty(
        nala, monkeypatch, tmp_path):
    """Pre-fix: /verify returned early on an empty diff, leaving an old True flag."""
    _git_init(tmp_path)
    f = tmp_path / "a.txt"
    f.write_text("original\n", encoding="utf-8")
    subprocess.run(["git", "add", "a.txt"], cwd=str(tmp_path), check=True,
                   capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(tmp_path), check=True,
                   capture_output=True)
    _configure(monkeypatch, nala, root=tmp_path, confirm=True, headless=False,
               auto_approve=False, read_only=False, edited=["a.txt"],
               task="test task", task_criteria="fix the bug", task_verified=True)

    nala.handle_slash("/verify")

    assert nala.state["task_verified"] is False


# --------------------------------------------------------------------------- #
# F2/F4: persisted state must be validated and must never restore trust.
# --------------------------------------------------------------------------- #

def test_save_turn_state_never_persists_verified_true(nala, monkeypatch, tmp_path):
    """Pre-fix: a verified flag was written to disk and could survive a restart."""
    _configure(monkeypatch, nala, root=tmp_path, task="t", task_criteria="c",
               task_verified=True, edited=["a.py"], log=[])
    nala.save_turn_state()

    payload = json.loads((tmp_path / ".jarvis" / "turn_state.json")
                         .read_text(encoding="utf-8"))
    assert payload["task_verified"] is False


def test_load_turn_state_does_not_restore_verification(nala, monkeypatch, tmp_path):
    """Pre-fix: a hand-edited or stale state file restored task_verified=True."""
    _configure(monkeypatch, nala, root=tmp_path, task="t", task_criteria="c",
               task_verified=True, edited=["a.py"], log=[])
    nala.save_turn_state()

    nala.state["task_verified"] = False
    assert nala.load_turn_state(str(tmp_path)) is True
    assert nala.state["task_verified"] is False


@pytest.mark.parametrize("payload", [
    [],                                                    # not an object
    {"task": 5},                                           # wrong scalar type
    {"task": "x", "task_criteria": [], "task_verified": "yes",
     "edited": ["a.py"], "log": []},                       # wrong types throughout
    {"task": "x", "task_criteria": "c", "task_verified": 1,
     "edited": ["a.py"], "log": []},                       # int is not bool
    {"task": "x", "task_criteria": "c", "task_verified": True,
     "edited": "a.py", "log": []},                         # edited must be a list
    {"task": "x", "task_criteria": "c", "task_verified": True,
     "edited": ["a.py", 3], "log": []},                    # list entries must be str
    {"task": "x", "task_criteria": "c", "task_verified": True,
     "edited": ["../outside.py"], "log": []},              # path escapes the project
    {"task": "x", "task_criteria": "c", "task_verified": True,
     "edited": ["a.py"], "log": "log"},                    # log must be a list
])
def test_load_turn_state_rejects_invalid_payload(nala, monkeypatch, tmp_path, payload):
    """Pre-fix: wrong types and escaping paths were loaded into live state."""
    state_dir = tmp_path / ".jarvis"
    state_dir.mkdir()
    (state_dir / "turn_state.json").write_text(json.dumps(payload), encoding="utf-8")
    _configure(monkeypatch, nala, root=tmp_path, task="sentinel",
               task_criteria="sentinel", task_verified=False,
               edited=["keep.py"], log=["keep"])

    assert nala.load_turn_state(str(tmp_path)) is False
    assert nala.state["task"] == "sentinel"
    assert nala.state["task_criteria"] == "sentinel"
    assert nala.state["task_verified"] is False
    assert nala.state["edited"] == ["keep.py"]
    assert nala.state["log"] == ["keep"]


def test_load_turn_state_ignores_corrupt_json(nala, monkeypatch, tmp_path):
    state_dir = tmp_path / ".jarvis"
    state_dir.mkdir()
    (state_dir / "turn_state.json").write_text("{not json", encoding="utf-8")
    _configure(monkeypatch, nala, root=tmp_path, task="sentinel",
               task_criteria="sentinel", task_verified=False,
               edited=["keep.py"], log=["keep"])

    assert nala.load_turn_state(str(tmp_path)) is False
    assert nala.state["task"] == "sentinel"
    assert nala.state["edited"] == ["keep.py"]


def test_load_turn_state_accepts_valid_payload_and_forces_unverified(
        nala, monkeypatch, tmp_path):
    state_dir = tmp_path / ".jarvis"
    state_dir.mkdir()
    payload = {"task": "loaded task", "task_criteria": "loaded criteria",
               "task_verified": True, "edited": ["a.py"],
               "log": ["edit_file a.py -> ok"]}
    (state_dir / "turn_state.json").write_text(json.dumps(payload), encoding="utf-8")
    _configure(monkeypatch, nala, root=tmp_path, task="", task_criteria="",
               task_verified=False, edited=[], log=[])

    assert nala.load_turn_state(str(tmp_path)) is True
    assert nala.state["task"] == "loaded task"
    assert nala.state["task_criteria"] == "loaded criteria"
    assert nala.state["edited"] == ["a.py"]
    assert nala.state["task_verified"] is False


# --------------------------------------------------------------------------- #
# N5: a successful state-mutating call is a legitimate repeat, not a duplicate.
# --------------------------------------------------------------------------- #

def test_identical_writes_run_every_time_but_identical_reads_still_dedup(
        nala, monkeypatch, tmp_path):
    """Pre-fix: the third identical write was refused although the file changed
    between every write; identical reads must keep the same guard."""
    target = tmp_path / "note.txt"
    _configure(monkeypatch, nala, root=tmp_path, confirm=False, headless=True,
               auto_approve=True, read_only=False, auto_commit=False, test_on=False,
               edited=[], undo=[], log=[], task="", task_criteria="",
               task_verified=False, edit_mode=False, speak=False, best_of_n=1,
               dirty_before=set())
    ran = []
    real_call = nala.call_tool

    def spy(name, args):
        ran.append(name)
        return real_call(name, args)

    monkeypatch.setattr(nala, "call_tool", spy)
    write = nala._native_calls(
        [("write_file", {"path": str(target), "content": "one"})])
    read = nala._native_calls([("read_file", {"path": str(target)})])
    script = [write, write, write, read, read, read, ("done", [])]
    queue = list(script)

    def fake_best(_messages):
        item = queue.pop(0)
        return item if isinstance(item, tuple) else ("working", item)

    monkeypatch.setattr(nala, "MAX_TOOL_ROUNDS", 7)
    monkeypatch.setattr(nala, "best_reply", fake_best)

    nala.run_turn("save this note", [])

    assert ran == ["write_file"] * 3 + ["read_file"] * 2
