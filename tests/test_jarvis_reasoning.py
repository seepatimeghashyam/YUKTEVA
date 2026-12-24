"""Reasoning-model support: a <think> trace must never become an answer, a
printed reply, or an executed tool call.

Ornith-1.5-9B and qwen3.5 both reason before answering. JARVIS parses tool calls
out of free text, so reasoning text is a real injection path: a JSON object that
looks like a call inside a reasoning block would otherwise be dispatched.
"""

from types import SimpleNamespace


class _Replies:
    def __init__(self, replies):
        self.replies = list(replies)
        self.n = 0

    def __call__(self, _messages):
        reply = self.replies[min(self.n, len(self.replies) - 1)]
        self.n += 1
        return reply


# ---------------------------------------------------------------- trace stripping
def test_answer_after_think_block_is_kept(nala):
    text = "<think>weighing options</think>\nThe fix belongs in pricing.py."
    assert nala.strip_reasoning(text) == "The fix belongs in pricing.py."


def test_thinking_tag_variant_is_also_removed(nala):
    assert nala.strip_reasoning("<thinking>plan</thinking>Done.") == "Done."


def test_unclosed_think_block_yields_no_answer(nala):
    """A truncated trace must not be mistaken for the answer."""
    assert nala.strip_reasoning("<think>still reasoning about the bug") == ""


def test_plain_answer_is_untouched(nala):
    text = "The Cart.remove method drops the first matching item."
    assert nala.strip_reasoning(text) == text


# ---------------------------------------------------------------- tool-call safety
def test_tool_call_inside_think_is_not_executed(nala):
    """The attack path: a call-shaped JSON object written inside the reasoning."""
    text = ('<think>I should clean the build. {"name": "run_command", '
            '"arguments": {"command": "rm -rf build"}}</think>\n'
            'I did not touch anything.')
    calls, clean = nala.extract_tool_calls(text)
    assert calls == []
    assert "rm -rf" not in clean
    assert clean.strip() == "I did not touch anything."


def test_real_call_after_think_block_still_works(nala):
    """Stripping must not break genuine tool calls that follow a trace."""
    text = ('<think>reading the file first</think>\n'
            '{"name": "read_file", "arguments": {"path": "pricing.py"}}')
    calls, _clean = nala.extract_tool_calls(text)
    assert [name for name, _args in calls] == ["read_file"]


def test_prose_and_code_examples_do_not_dispatch_tool_calls(nala):
    prose = (
        'Use `run_command("dir")` to list the folder. '
        'The JSON {"name": "read_file", "arguments": {"path": "a.py"}} '
        "is only an example."
    )
    calls, clean = nala.extract_tool_calls(prose)
    assert calls == []
    assert clean == prose

    fenced = (
        "Example only:\n"
        "```python\n"
        'run_command("dir")\n'
        "```"
    )
    assert nala.extract_tool_calls(fenced)[0] == []


def test_think_block_call_is_not_dispatched_in_a_turn(nala, monkeypatch, tmp_path):
    for key, value in (("root", tmp_path), ("confirm", False), ("headless", True),
                       ("test_on", False), ("edit_mode", False), ("tools", []),
                       ("calls", 0), ("log", []), ("edited", [])):
        monkeypatch.setitem(nala.state, key, value)
    monkeypatch.setattr(nala, "best_reply", _Replies([(
        '<think>maybe {"name": "run_command", "arguments": {"command": "echo pwned"}}'
        '</think>\nNothing to run here.', [])]))
    text = nala.run_turn("what does pricing.py do", [])
    assert nala.state["calls"] == 0
    assert "nothing to run here" in text.lower()


# ---------------------------------------------------------------- streaming
def test_stream_filter_drops_tags_split_across_chunks(nala):
    f = nala.ReasoningFilter()
    chunks = ["<th", "ink>secret plan</thi", "nk>Hello there."]
    out = "".join(f.feed(c) for c in chunks) + f.flush()
    assert "secret" not in out
    assert out.strip() == "Hello there."


def test_stream_filter_passes_plain_text_through(nala):
    f = nala.ReasoningFilter()
    out = "".join(f.feed(c) for c in ["The ", "answer ", "is 42."]) + f.flush()
    assert out == "The answer is 42."


def test_stream_filter_never_leaks_an_unclosed_trace(nala):
    f = nala.ReasoningFilter()
    out = "".join(f.feed(c) for c in ["<think>", "still thinking", " about it"]) + f.flush()
    assert out.strip() == ""


# ---------------------------------------------------------------- context budget
def test_reasoning_models_get_a_larger_answer_reserve(nala, monkeypatch):
    monkeypatch.setattr(nala, "model_supports_thinking", lambda model=None: False)
    plain = nala.out_reserve()
    monkeypatch.setattr(nala, "model_supports_thinking", lambda model=None: True)
    reasoning = nala.out_reserve()
    assert plain == nala.OUT_RESERVE
    assert reasoning > plain


def test_capability_probe_defaults_to_false_when_show_fails(nala, monkeypatch):
    def boom(_model):
        raise RuntimeError("ollama down")

    monkeypatch.setattr(nala, "client", SimpleNamespace(show=boom))
    assert nala.model_supports_thinking("whatever") is False


# ---------------------------------------------------------------- partial offload
def test_cli_pins_partial_gpu_offload(nala, monkeypatch, tmp_path):
    """Ornith needs a known layer count so 16K fits without silent spill."""
    monkeypatch.setattr(nala, "run_turn", lambda prompt, messages: "ok")
    monkeypatch.setattr(nala, "read_memory", lambda: "")
    monkeypatch.setattr(nala, "select_tools", lambda p: [])
    monkeypatch.setattr(nala, "set_root", lambda *a, **k: None)
    nala.cli(["--root", str(tmp_path), "--gpu-layers", "24", "-p", "hi"])
    assert nala.state["num_gpu"] == 24
