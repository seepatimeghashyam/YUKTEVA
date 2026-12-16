"""Techniques ported from mature coding agents, with the JARVIS failure each fixes.

Where each port came from:
- aider benchmark notes: whole-file rewriting is the most reliable edit format for
  weaker models, diff/text formats are fragile. Used to justify escalating from
  repeated text-match failures to a whole-file write instead of retrying.
- aider / SWE-agent context handling: tool output is the cheap thing to throw
  away, but never splice structured or fenced content in half.
- Cline's attempt_completion and SWE-agent's final report: every finished task
  names the files it touched or consulted. Used for the grounded sources line.

Every test here fails against the pre-port implementation.
"""

import json


def _configure(monkeypatch, jarvis, root, **values):
    defaults = dict(
        root=root, confirm=False, headless=True, auto_approve=True,
        read_only=False, auto_commit=False, test_on=False,
        edited=[], test_edited=[], task_baselines={}, task_history=[],
        verification={"status": "NOT_RUN", "detail": "", "tests_changed": False},
        allow_test_edits=False, undo=[], log=[], task="", task_criteria="",
        task_verified=False, edit_mode=False, speak=False, best_of_n=1,
        dirty_before=set(), last_error=None, completion=None, calls=0,
    )
    defaults.update(values)
    for key, value in defaults.items():
        monkeypatch.setitem(jarvis.state, key, value)


def _call(jarvis, name, args):
    return jarvis._native_calls([(name, args)])


class _Replies:
    """Feeds canned replies and remembers the messages each round was given."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.seen = []
        self.n = 0

    def __call__(self, messages):
        self.seen.append(json.dumps(messages, default=str))
        reply = self.replies[min(self.n, len(self.replies) - 1)]
        self.n += 1
        return reply


def _project(tmp_path):
    (tmp_path / "shopkit").mkdir()
    (tmp_path / "shopkit" / "pricing.py").write_text(
        "TAX_RATE = 0.1\n\n\ndef apply_discount(subtotal):\n"
        "    return subtotal * 0.9\n\n\ndef order_total(subtotal):\n"
        "    return round(apply_discount(subtotal) * (1 + TAX_RATE), 2)\n",
        encoding="utf-8")
    return tmp_path


# --------------------------------------------------------------- grounded sources
def test_read_only_answer_cites_the_file_it_read(jarvis, monkeypatch, tmp_path):
    """The scorecard t6 failure: a correct explanation that never names the file."""
    _configure(monkeypatch, jarvis, _project(tmp_path))
    replies = _Replies([
        ("looking", _call(jarvis, "read_file", {"path": "shopkit/pricing.py"})),
        ("order_total applies the discount first and then adds the tax rate.", []),
    ])
    monkeypatch.setattr(jarvis, "best_reply", replies)
    text = jarvis.run_turn("Explain how order_total computes the final price, in two sentences.", [])
    assert "pricing.py" in text, text


def test_footer_is_not_added_when_the_answer_already_names_the_file(jarvis):
    assert jarvis.sources_footer("order_total lives in shopkit/pricing.py.", ["shopkit/pricing.py"]) == ""


def test_footer_lists_at_most_four_files_and_skips_duplicates(jarvis):
    footer = jarvis.sources_footer(
        "Nothing named here.", ["a.py", "b.py", "c.py", "d.py", "e.py", "a.py"])
    assert footer.count(".py") == 4
    assert footer.count("a.py") == 1


def test_no_footer_on_a_turn_that_edited_code(jarvis, monkeypatch, tmp_path):
    """Edit turns already report the diff; a sources line would be noise."""
    _configure(monkeypatch, jarvis, _project(tmp_path))
    target = tmp_path / "shopkit" / "pricing.py"
    replies = _Replies([
        ("working", _call(jarvis, "edit_file",
                          {"path": "shopkit/pricing.py", "old": "TAX_RATE = 0.1",
                           "new": "TAX_RATE = 0.2"})),
        ("Changed the tax rate.", []),
    ])
    monkeypatch.setattr(jarvis, "best_reply", replies)
    text = jarvis.run_turn("Change the tax rate to 0.2", [])
    assert "Sources:" not in text
    assert "0.2" in target.read_text(encoding="utf-8")


# --------------------------------------------------------------- safe truncation
def test_truncation_cuts_on_a_line_boundary(jarvis):
    body = "\n".join(f"line {n:03d} of the tool output" for n in range(1, 201))
    out = jarvis._truncate_tool_output(body)
    assert out.endswith("...[truncated to fit context]")
    kept = out[: -len("...[truncated to fit context]")].rstrip("\n")
    for line in kept.split("\n"):
        assert line in body.split("\n"), f"partial line survived: {line!r}"
    assert len(kept) > 200


def test_truncation_never_leaves_an_open_code_fence(jarvis):
    body = "header\n```python\n" + "\n".join(f"x{n} = {n}" for n in range(200)) + "\n```\n"
    out = jarvis._truncate_tool_output(body)
    assert out.count("```") % 2 == 0, out[-200:]


def test_short_output_is_returned_unchanged(jarvis):
    assert jarvis._truncate_tool_output("tiny result") == "tiny result"


def test_fit_history_keeps_fences_balanced_when_it_must_cut(jarvis):
    body = "result\n```python\n" + "\n".join(f"x{n} = {n}" for n in range(300)) + "\n```\n"
    messages = [
        {"role": "user", "content": "go"},
        {"role": "assistant", "content": "working"},
        {"role": "tool", "tool_name": "read_file", "content": body},
        {"role": "assistant", "content": "working"},
        {"role": "tool", "tool_name": "read_file", "content": body},
        {"role": "assistant", "content": "working"},
        {"role": "tool", "tool_name": "read_file", "content": body},
    ]
    jarvis.fit_history(messages, 900)
    for m in messages:
        assert (m.get("content") or "").count("```") % 2 == 0, m.get("content")[:200]


# --------------------------------------------------------------- edit escalation
def test_repeated_edit_failures_switch_to_a_whole_file_write(jarvis, monkeypatch, tmp_path):
    """aider's finding: when text matching keeps failing, rewrite the whole file."""
    _configure(monkeypatch, jarvis, _project(tmp_path))
    bad = {"path": "shopkit/pricing.py", "old": "this text is not in the file", "new": "x"}
    replies = _Replies([
        ("working", _call(jarvis, "edit_file", dict(bad))),
        ("working", _call(jarvis, "edit_file", dict(bad, old="this also is not here"))),
        ("I could not apply the change.", []),
    ])
    monkeypatch.setattr(jarvis, "best_reply", replies)
    jarvis.run_turn("Change the discount in shopkit/pricing.py", [])
    later = " ".join(replies.seen[2:])
    assert "write_file" in later, "no escalation hint after repeated text-match failures"
    assert "read_file" in later


# --------------------------------------------------------------- glob scoping
def test_search_code_accepts_a_glob_path(jarvis, monkeypatch, tmp_path):
    """A model asked to find a symbol writes shopkit/**/*.py, not a bare folder."""
    _configure(monkeypatch, jarvis, _project(tmp_path))
    out = jarvis.search_code("apply_discount", path="shopkit/**/*.py")
    assert not out.startswith("ERROR"), out
    assert "pricing.py" in out, out


def test_search_code_accepts_a_glob_path_with_windows_separators(jarvis, monkeypatch, tmp_path):
    _configure(monkeypatch, jarvis, _project(tmp_path))
    out = jarvis.search_code("TAX_RATE", path="shopkit\\*.py")
    assert "pricing.py" in out, out


def test_search_code_glob_with_no_files_explains_the_fix(jarvis, monkeypatch, tmp_path):
    _configure(monkeypatch, jarvis, _project(tmp_path))
    out = jarvis.search_code("anything", path="nowhere/**/*.py")
    assert out.startswith("ERROR"), out
    assert "folder" in out.lower(), out


def test_search_code_on_a_folder_still_works(jarvis, monkeypatch, tmp_path):
    _configure(monkeypatch, jarvis, _project(tmp_path))
    out = jarvis.search_code("order_total", path="shopkit")
    assert "pricing.py" in out, out


def test_a_glob_scope_is_never_cited_as_a_source(jarvis):
    """Observed live: the footer claimed 'Sources: **/*.py' after a glob search."""
    assert jarvis._consulted_files("search_code", {"path": "**/*.py"}) == []
    assert jarvis._consulted_files("search_code", {"path": "shopkit\\*.py"}) == []
    assert jarvis._consulted_files("read_file", {"path": "shopkit/pricing.py"}) == ["shopkit/pricing.py"]


def test_footer_never_cites_a_glob_even_if_passed_one(jarvis):
    assert jarvis.sources_footer("Nothing named here.", ["**/*.py", "a.py"]) == "\n\nSources: a.py"


def test_a_folder_read_tool_is_not_cited(jarvis):
    assert jarvis._consulted_files("search_code", {"path": "shopkit"}) == []

