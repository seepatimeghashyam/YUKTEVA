"""Phase 4.1: structured tool-argument validation errors and one safe retry."""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "shared") not in sys.path:
    sys.path.insert(0, str(ROOT / "shared"))

import tool_validation  # noqa: E402


def _payload(result):
    text = str(result)
    marker = "invalid_arguments "
    assert marker in text, text
    return json.loads(text.split(marker, 1)[1])


def test_parse_tool_args_reports_malformed_json():
    args, issues = tool_validation.parse_arguments("{bad json")
    assert args == {}
    assert issues and issues[0]["code"] == "invalid_json"
    assert "JSON" in issues[0]["message"]

    args, issues = tool_validation.parse_arguments('{"path": "a.txt"}')
    assert args == {"path": "a.txt"}
    assert issues == []


def test_structured_error_keeps_legacy_markers(monkeypatch):
    import PARTH as P

    called = []
    monkeypatch.setitem(P.DISPATCH, "read_file", lambda a: called.append(a) or "ok")

    out = P.call_tool("read_file", {"path": "<path>"})

    assert out.startswith("Tool error: invalid_arguments ")
    assert "placeholder" in out
    assert called == []
    payload = _payload(out)
    assert payload["error"] == "invalid_tool_arguments"
    assert payload["tool"] == "read_file"
    assert payload["retryable"] is True
    assert payload["issues"][0]["field"] == "path"
    assert payload["issues"][0]["code"] == "placeholder"
    assert "path" in payload["allowed"]


def test_parth_call_tool_reports_unknown_and_malformed_arguments(monkeypatch):
    import PARTH as P

    monkeypatch.setitem(P.DISPATCH, "read_file", lambda a: "should not run")

    unknown = P.call_tool("read_file", {"path": "real.txt", "pth": "typo"})
    payload = _payload(unknown)
    assert payload["issues"][0]["code"] == "unknown_argument"
    assert payload["issues"][0]["field"] == "pth"

    malformed = P.call_tool("read_file", P.norm_args("{not json"))
    payload = _payload(malformed)
    assert payload["issues"][0]["code"] == "invalid_json"


def test_nala_call_tool_returns_structured_missing_argument_error(monkeypatch):
    import NALA as N

    monkeypatch.setitem(N.DISPATCH, "read_file", lambda a: "should not run")

    out = N.call_tool("read_file", {})

    assert out.startswith("ERROR: invalid_arguments ")
    payload = _payload(out)
    assert payload["error"] == "invalid_tool_arguments"
    assert payload["tool"] == "read_file"
    assert payload["issues"][0]["code"] == "missing_required"
    assert payload["issues"][0]["field"] == "path"
    assert payload["retryable"] is True


def test_parth_console_allows_one_argument_retry_then_stops(monkeypatch, tmp_path,
                                                            capsys, parth):
    from test_friday_console import _Call, _feed, _neutral, _scripted

    _neutral(monkeypatch, tmp_path)
    target = tmp_path / "notes.txt"
    target.write_text("hello", encoding="utf-8")
    _scripted(
        monkeypatch,
        ("", [_Call("read_file", {"path": "<path>"})]),
        ("", [_Call("read_file", {"path": "  "})]),
        ("", [_Call("read_file", {"path": "<path>"})]),
        ("done", []),
    )
    calls = []

    def fake_call(name, args):
        calls.append((name, dict(args)))
        if name == "read_file":
            return parth.format_argument_error(
                name,
                [{"field": "path", "code": "placeholder",
                  "message": "'path' needs a real value, not a placeholder"}],
                allowed=["path", "offset", "limit", "pages"],
            )
        return "ok"

    monkeypatch.setattr(parth, "call_tool", fake_call)
    _feed(monkeypatch, "read the note", "exit")

    parth.main()

    # The first invalid call and the one retry reach the tool wrapper; the third
    # identical invalid attempt is stopped locally instead of looping.
    assert [name for name, _ in calls] == ["read_file", "read_file"]


def test_nala_tool_loop_retries_invalid_arguments_once(nala, monkeypatch, tmp_path):
    from types import SimpleNamespace

    target = tmp_path / "notes.txt"
    target.write_text("hello", encoding="utf-8")

    def tool_call(name, arguments):
        return SimpleNamespace(function=SimpleNamespace(name=name, arguments=arguments))

    replies = [
        {"text": "", "tool_calls": [tool_call("read_file", {"path": "<path>"})]},
        {"text": "", "tool_calls": [tool_call("read_file", {"path": "<path>"})]},
        {"text": "done", "tool_calls": []},
    ]

    class Fake:
        def chat(self, **kwargs):
            step = replies.pop(0) if replies else {"text": "done", "tool_calls": []}
            return iter([SimpleNamespace(
                message=SimpleNamespace(
                    content=step["text"],
                    tool_calls=step["tool_calls"],
                    thinking=None,
                ),
                prompt_eval_count=10,
                eval_count=2,
                prompt_eval_duration=0,
                eval_duration=0,
            )])

    monkeypatch.setattr(nala, "client", Fake())
    monkeypatch.setattr(nala, "ensure_gpu_plan", lambda: None)
    monkeypatch.setattr(nala, "_execute_tests", lambda: ("PASS", "PASS"))
    monkeypatch.setitem(nala.state, "root", tmp_path)
    monkeypatch.setitem(nala.state, "task", "")
    monkeypatch.setitem(nala.state, "headless", True)
    monkeypatch.setitem(nala.state, "confirm", False)
    monkeypatch.setitem(nala.state, "test_on", False)
    monkeypatch.setitem(nala.state, "read_only", False)
    monkeypatch.setitem(nala.state, "edit_mode", False)
    monkeypatch.setitem(nala.state, "best_of_n", 1)
    messages = []

    nala._run_turn("read notes.txt", messages)

    tool_results = [m.get("content", "") for m in messages if m.get("role") == "tool"]
    invalid = [r for r in tool_results if "invalid_arguments" in r]
    assert len(invalid) == 2
    payloads = [_payload(r) for r in invalid]
    assert payloads[0]["retryable"] is True
    assert payloads[1]["retryable"] is False
    assert "retry_exhausted" in json.dumps(payloads[1])
