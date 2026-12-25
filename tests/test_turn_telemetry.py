"""P4-6: per-turn telemetry covers timing, tokens, tool rounds and cache hits.

The counters must stay scalar so file contents and tool output never end up in
the persisted usage/telemetry record.
"""

from __future__ import annotations

import json
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from runtime.agents_backend import (  # noqa: E402
    AgentsBackend,
    _build_usage,
    _load_nala,
    _load_parth,
)
from runtime.protocol import _import_usage  # noqa: E402


def _chunk(
    text: str = "",
    tool_calls=None,
    prompt: int = 11,
    evals: int = 7,
    eval_duration: int | None = None,
    prompt_duration: int | None = None,
):
    return SimpleNamespace(
        message=SimpleNamespace(content=text, tool_calls=tool_calls or []),
        prompt_eval_count=prompt,
        eval_count=evals,
        eval_duration=eval_duration,
        prompt_eval_duration=prompt_duration,
    )


def _tool_call(name: str, arguments: dict):
    return SimpleNamespace(function=SimpleNamespace(name=name, arguments=arguments))


class _FakeClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def chat(self, **kwargs):
        self.calls.append(kwargs)
        if not kwargs.get("stream"):
            return _chunk("summary", prompt=0, evals=0)
        response = self.responses.pop(0) if self.responses else [_chunk("")]
        return iter(response)

    def show(self, _model):
        return SimpleNamespace(model_info={"x.block_count": 8})


class _FakeRequest:
    def __init__(self, agent: str, text: str, conversation_id: str):
        self.agent = agent.upper()
        self.agent_id = agent.lower()
        self.text = text
        self.conversation_id = conversation_id
        self.turn_id = "turn-telemetry"
        self.user_message_id = "u-1"
        self.assistant_message_id = "a-1"
        self.attachments = []
        self.cancel_event = threading.Event()
        self.deltas: list[str] = []
        self.statuses: list[str] = []
        self.tool_calls: list[tuple] = []
        self.tool_results: list[tuple] = []
        self.approvals: list[tuple] = []

    def is_cancelled(self) -> bool:
        return self.cancel_event.is_set()

    @property
    def cancelled(self) -> bool:
        return self.cancel_event.is_set()

    def emit_delta(self, text: str) -> None:
        self.deltas.append(text)

    def emit_status(self, text: str) -> None:
        self.statuses.append(text)

    def emit_tool_call(self, call_id, name, args=None, status="running"):
        self.tool_calls.append((call_id, name, args, status))

    def emit_tool_result(self, call_id, name, status, summary):
        self.tool_results.append((call_id, name, status, summary))

    def request_approval(self, command, *, call_id=None, risk="medium", timeout=120):
        self.approvals.append((command, call_id, risk))
        return True


_TELEMETRY_KEYS = {
    "duration_ms",
    "model_calls",
    "tool_rounds",
    "tool_calls",
    "cache_hits",
    "eval_duration_ms",
    "prompt_eval_duration_ms",
    "tokens_per_second",
}


def _assert_scalar_telemetry(usage: dict) -> None:
    for key in _TELEMETRY_KEYS:
        if key in usage:
            value = usage[key]
            assert isinstance(value, (int, float)) and not isinstance(value, bool), key
    serialized = json.dumps(usage)
    assert "TOPSECRET" not in serialized
    assert "SECRET-TOKEN" not in serialized


def test_build_usage_records_optional_turn_telemetry_and_rejects_bad_values():
    usage = _build_usage(
        prompt_tokens=100,
        completion_tokens=20,
        context_limit=1000,
        estimated=False,
        model="m",
        duration_ms=1234.6,
        model_calls=2,
        tool_rounds=1,
        tool_calls=2,
        cache_hits=3,
    )
    assert usage is not None
    assert usage["duration_ms"] == 1235
    assert usage["model_calls"] == 2
    assert usage["tool_rounds"] == 1
    assert usage["tool_calls"] == 2
    assert usage["cache_hits"] == 3

    base = _build_usage(
        prompt_tokens=10,
        completion_tokens=2,
        context_limit=100,
        estimated=True,
        model="m",
    )
    assert base is not None
    for key in ("duration_ms", "model_calls", "tool_rounds", "tool_calls", "cache_hits"):
        assert key not in base

    bad = _build_usage(
        prompt_tokens=10,
        completion_tokens=2,
        context_limit=100,
        estimated=True,
        model="m",
        duration_ms=float("nan"),
        model_calls=-1,
        tool_rounds=True,
        tool_calls="many",
        cache_hits=float("inf"),
    )
    assert bad is not None
    for key in ("duration_ms", "model_calls", "tool_rounds", "tool_calls", "cache_hits"):
        assert key not in bad


def test_protocol_import_preserves_turn_telemetry_and_drops_invalid_values():
    raw = {
        "prompt_tokens": 12,
        "completion_tokens": 6,
        "context_limit": 1000,
        "estimated": False,
        "duration_ms": 1234.4,
        "model_calls": 3,
        "tool_rounds": 2,
        "tool_calls": 4,
        "cache_hits": 1,
    }
    usage = _import_usage(raw)
    assert usage is not None
    assert usage["duration_ms"] == 1234
    assert usage["model_calls"] == 3
    assert usage["tool_rounds"] == 2
    assert usage["tool_calls"] == 4
    assert usage["cache_hits"] == 1

    bad = _import_usage(
        {
            "prompt_tokens": 12,
            "completion_tokens": 6,
            "context_limit": 1000,
            "duration_ms": -1,
            "model_calls": True,
            "tool_rounds": "two",
            "tool_calls": -2,
            "cache_hits": float("nan"),
        }
    )
    assert bad is not None
    for key in ("duration_ms", "model_calls", "tool_rounds", "tool_calls", "cache_hits"):
        assert key not in bad


def test_parth_turn_records_telemetry_without_file_contents(tmp_path, monkeypatch):
    pm = _load_parth()
    secret = "TOPSECRET"
    fake = _FakeClient(
        [
            [
                _chunk(
                    tool_calls=[
                        _tool_call("list_files", {"path": "."}),
                        _tool_call("list_files", {"path": "."}),
                    ],
                    prompt=40,
                    evals=5,
                    eval_duration=200_000_000,
                    prompt_duration=100_000_000,
                )
            ],
            [
                _chunk(
                    "Done.",
                    prompt=70,
                    evals=9,
                    eval_duration=300_000_000,
                    prompt_duration=200_000_000,
                )
            ],
        ]
    )
    monkeypatch.setattr(pm, "client", fake)
    monkeypatch.setattr(pm, "call_tool", lambda name, args: f"SECRET-TOKEN {secret}\n")
    monkeypatch.setenv("YUKTEVA_WORKSPACE", str(tmp_path))

    backend = AgentsBackend(journal_file=tmp_path / "journal" / "turn_events.jsonl")
    conv = backend.create_conversation("parth", "Telemetry")
    result = backend.start_turn(_FakeRequest("parth", "list files", conv["id"]))

    usage = result.usage
    assert usage is not None
    assert usage["duration_ms"] >= 0
    assert usage["model_calls"] == 2
    assert usage["tool_rounds"] == 1
    assert usage["tool_calls"] == 2
    assert usage["cache_hits"] >= 1  # duplicate call suppressed from cache
    assert usage["eval_duration_ms"] == 500
    assert usage["prompt_eval_duration_ms"] == 300
    assert usage["tokens_per_second"] == 28.0
    _assert_scalar_telemetry(usage)
    assert backend.list_messages(conv["id"])[-1]["usage"] == usage


def test_nala_turn_records_tool_rounds_and_timing(tmp_path, monkeypatch):
    nm = _load_nala()
    fake = _FakeClient(
        [
            [
                _chunk(
                    "",
                    tool_calls=[_tool_call("list_files", {})],
                    prompt=10,
                    evals=4,
                    eval_duration=200_000_000,
                    prompt_duration=100_000_000,
                )
            ],
            [
                _chunk(
                    "Done.",
                    prompt=15,
                    evals=6,
                    eval_duration=300_000_000,
                    prompt_duration=200_000_000,
                )
            ],
        ]
    )
    monkeypatch.setattr(nm, "client", fake)
    monkeypatch.setattr(nm, "ensure_gpu_plan", lambda: None)
    monkeypatch.setattr(nm, "call_tool", lambda *args, **kwargs: "file listing\n")
    monkeypatch.setenv("YUKTEVA_WORKSPACE", str(tmp_path))

    backend = AgentsBackend(
        journal_file=tmp_path / "journal" / "turn_events.jsonl",
        data_dir=tmp_path / "data",
    )
    conv = backend.create_conversation("nala", "Telemetry")
    result = backend.start_turn(_FakeRequest("nala", "list files", conv["id"]))

    usage = result.usage
    assert usage is not None
    assert usage["duration_ms"] >= 0
    assert usage["model_calls"] == 2
    assert usage["tool_rounds"] == 1
    assert usage["tool_calls"] == 1
    assert usage["cache_hits"] == 0
    assert usage["eval_duration_ms"] == 500
    assert usage["prompt_eval_duration_ms"] == 300
    _assert_scalar_telemetry(usage)
    assert backend.list_messages(conv["id"])[-1]["usage"] == usage


def test_parth_auto_context_cache_hits_are_counted_per_turn(
    tmp_path, monkeypatch, parth
):
    P = parth
    monkeypatch.setitem(P.state, "cwd", tmp_path)
    monkeypatch.setitem(P.state, "root", tmp_path)
    monkeypatch.setitem(P.state, "conversation_id", "conv-cache")
    monkeypatch.setitem(P.state, "tools", True)
    monkeypatch.setattr(
        P,
        "_FILE_CACHE",
        {"key": None, "text": "", "at": 0.0,
         "evidence": ({}, {}, {}, set()), "stamp": None},
    )
    note = tmp_path / "note.txt"
    note.write_text("hello cache", encoding="utf-8")

    P.new_turn()
    first = P.auto_file_context(f"read {note}")
    assert "hello cache" in first
    assert int(P.state.get("_cache_hits") or 0) == 0
    second = P.auto_file_context(f"read {note}")
    assert second == first
    assert int(P.state.get("_cache_hits") or 0) == 1
