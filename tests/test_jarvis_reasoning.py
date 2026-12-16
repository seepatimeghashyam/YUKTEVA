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
def test_answer_after_think_block_is_kept(jarvis):
    text = "<think>weighing options</think>\nThe fix belongs in pricing.py."
    assert jarvis.strip_reasoning(text) == "The fix belongs in pricing.py."


def test_thinking_tag_variant_is_also_removed(jarvis):
    assert jarvis.strip_reasoning("<thinking>plan</thinking>Done.") == "Done."


def test_unclosed_think_block_yields_no_answer(jarvis):
    """A truncated trace must not be mistaken for the answer."""
    assert jarvis.strip_reasoning("<think>still reasoning about the bug") == ""


def test_plain_answer_is_untouched(jarvis):
    text = "The Cart.remove method drops the first matching item."
    assert jarvis.strip_reasoning(text) == text


# ---------------------------------------------------------------- tool-call safety
def test_tool_call_inside_think_is_not_executed(jarvis):
    """The attack path: a call-shaped JSON object written inside the reasoning."""
    text = ('<think>I should clean the build. {"name": "run_command", '
            '"arguments": {"command": "rm -rf build"}}</think>\n'
            'I did not touch anything.')
    calls, clean = jarvis.extract_tool_calls(text)
    assert calls == []
    assert "rm -rf" not in clean
    assert clean.strip() == "I did not touch anything."


def test_real_call_after_think_block_still_works(jarvis):
    """Stripping must not break genuine tool calls that follow a trace."""
    text = ('<think>reading the file first</think>\n'
            '{"name": "read_file", "arguments": {"path": "pricing.py"}}')
    calls, _clean = jarvis.extract_tool_calls(text)
    assert [name for name, _args in calls] == ["read_file"]


def test_think_block_call_is_not_dispatched_in_a_turn(jarvis, monkeypatch, tmp_path):
    for key, value in (("root", tmp_path), ("confirm", False), ("headless", True),
                       ("test_on", False), ("edit_mode", False), ("tools", []),
                       ("calls", 0), ("log", []), ("edited", [])):
        monkeypatch.setitem(jarvis.state, key, value)
    monkeypatch.setattr(jarvis, "best_reply", _Replies([(
        '<think>maybe {"name": "run_command", "arguments": {"command": "echo pwned"}}'
        '</think>\nNothing to run here.', [])]))
    text = jarvis.run_turn("what does pricing.py do", [])
    assert jarvis.state["calls"] == 0
    assert "nothing to run here" in text.lower()


# ---------------------------------------------------------------- streaming
def test_stream_filter_drops_tags_split_across_chunks(jarvis):
    f = jarvis.ReasoningFilter()
    chunks = ["<th", "ink>secret plan</thi", "nk>Hello there."]
    out = "".join(f.feed(c) for c in chunks) + f.flush()
    assert "secret" not in out
    assert out.strip() == "Hello there."


def test_stream_filter_passes_plain_text_through(jarvis):
    f = jarvis.ReasoningFilter()
    out = "".join(f.feed(c) for c in ["The ", "answer ", "is 42."]) + f.flush()
    assert out == "The answer is 42."


def test_stream_filter_never_leaks_an_unclosed_trace(jarvis):
    f = jarvis.ReasoningFilter()
    out = "".join(f.feed(c) for c in ["<think>", "still thinking", " about it"]) + f.flush()
    assert out.strip() == ""


# ---------------------------------------------------------------- context budget
def test_reasoning_models_get_a_larger_answer_reserve(jarvis, monkeypatch):
    monkeypatch.setattr(jarvis, "model_supports_thinking", lambda model=None: False)
    plain = jarvis.out_reserve()
    monkeypatch.setattr(jarvis, "model_supports_thinking", lambda model=None: True)
    reasoning = jarvis.out_reserve()
    assert plain == jarvis.OUT_RESERVE
    assert reasoning > plain


def test_capability_probe_defaults_to_false_when_show_fails(jarvis, monkeypatch):
    def boom(_model):
        raise RuntimeError("ollama down")

    monkeypatch.setattr(jarvis, "client", SimpleNamespace(show=boom))
    assert jarvis.model_supports_thinking("whatever") is False


# ---------------------------------------------------------------- partial offload
def test_cli_pins_partial_gpu_offload(jarvis, monkeypatch, tmp_path):
    """Ornith needs a known layer count so 16K fits without silent spill."""
    monkeypatch.setattr(jarvis, "run_turn", lambda prompt, messages: "ok")
    monkeypatch.setattr(jarvis, "read_memory", lambda: "")
    monkeypatch.setattr(jarvis, "select_tools", lambda p: [])
    monkeypatch.setattr(jarvis, "set_root", lambda *a, **k: None)
    jarvis.cli(["--root", str(tmp_path), "--gpu-layers", "24", "-p", "hi"])
    assert jarvis.state["num_gpu"] == 24
