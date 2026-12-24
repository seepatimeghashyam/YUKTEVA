"""Batch 6 tests: PARTH desktop slash parity and NALA eval timing telemetry."""

from __future__ import annotations

import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from runtime.agents_backend import (  # noqa: E402
    AgentsBackend,
    _build_usage,
    _CancelAwareClient,
    _load_parth,
)
from runtime.protocol import _import_usage  # noqa: E402

_PARTH_ATTRS = (
    "DATA_DIR",
    "CHATS_DIR",
    "RUNTIME_CHATS_FILE",
    "UPLOADS_DIR",
    "BACKUP_DIR",
    "MEMORY_JSON",
    "DOCS_DB",
    "MEMORY_FILE",
    "LOG_FILE",
)
_NALA_ATTRS = ("MEMORY_FILE", "LOG_FILE")


@pytest.fixture(autouse=True)
def _restore_agent_globals():
    """Keep runtime sandbox setup in this file from leaking into later tests."""
    import NALA as N
    import PARTH as P

    parth_state = dict(P.state)
    nala_state = dict(N.state)
    parth_attrs = {name: getattr(P, name) for name in _PARTH_ATTRS if hasattr(P, name)}
    nala_attrs = {name: getattr(N, name) for name in _NALA_ATTRS if hasattr(N, name)}
    yield
    P.state.clear()
    P.state.update(parth_state)
    N.state.clear()
    N.state.update(nala_state)
    for name, value in parth_attrs.items():
        setattr(P, name, value)
    for name, value in nala_attrs.items():
        setattr(N, name, value)


def _chunk(
    text: str = "",
    *,
    tool_calls=None,
    prompt: int = 11,
    evals: int = 7,
    eval_duration: int = 0,
    prompt_duration: int = 0,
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
        self.calls: list[dict] = []

    def chat(self, **kwargs):
        self.calls.append(kwargs)
        if not kwargs.get("stream"):
            return _chunk("summary")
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
        self.turn_id = "turn-fake"
        self.user_message_id = "u-1"
        self.assistant_message_id = "a-1"
        self.attachments: list[dict] = []
        self.cancel_event = threading.Event()
        self.deltas: list[str] = []
        self.statuses: list[str] = []
        self.tool_calls: list[tuple] = []
        self.tool_results: list[tuple] = []
        self.approvals: list[tuple] = []

    def is_cancelled(self) -> bool:
        return bool(self.cancel_event.is_set())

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


# --------------------------------------------------------------------------- #
# PARTH desktop slash parity
# --------------------------------------------------------------------------- #


def test_extra_desktop_slash_commands_skip_the_model(tmp_path, monkeypatch):
    P = _load_parth()
    fake = _FakeClient([])
    monkeypatch.setattr(P, "client", fake)
    monkeypatch.setattr(
        P, "list_models", lambda: [{"name": "model-a"}, {"name": "model-b"}]
    )
    monkeypatch.setattr(P, "read_persona", lambda: "PERSONA TEXT")
    monkeypatch.setattr(P, "recovery_info", lambda: "RECOVERY OK")
    monkeypatch.setattr(P, "unload_model", lambda: "UNLOADED OK")
    monkeypatch.setitem(P.state, "ctx", 4096)
    monkeypatch.setitem(P.state, "prompt_tokens", 123)
    monkeypatch.setitem(P.state, "eval_tokens", 45)
    monkeypatch.setenv("YUKTEVA_WORKSPACE", str(tmp_path))

    backend = AgentsBackend(
        journal_file=tmp_path / "journal" / "turn_events.jsonl",
        data_dir=tmp_path / "data",
    )
    conv = backend.create_conversation("parth", "Extra slash")
    cases = [
        ("/tokens", "Context 4096"),
        ("/chats", "sidebar"),
        ("/persona", "PERSONA TEXT"),
        ("/recovery", "RECOVERY OK"),
        ("/unload", "UNLOADED OK"),
        ("/bench", "not run in the desktop app"),
    ]
    for text, expected in cases:
        request = _FakeRequest("parth", text, conv["id"])
        result = backend.start_turn(request)

        assert expected in result.reply
        assert result.trace == []
        assert fake.calls == []
        assert request.deltas == [result.reply]


def test_desktop_model_slash_validates_installed_models_and_persists(
    tmp_path, monkeypatch
):
    P = _load_parth()
    fake = _FakeClient([[_chunk("model reply")]])
    monkeypatch.setattr(P, "client", fake)
    monkeypatch.setattr(
        P, "list_models", lambda: [{"name": "model-a"}, {"name": "model-b"}]
    )
    monkeypatch.setitem(P.state, "model", "model-a")
    monkeypatch.setenv("YUKTEVA_WORKSPACE", str(tmp_path))

    backend = AgentsBackend(
        journal_file=tmp_path / "journal" / "turn_events.jsonl",
        data_dir=tmp_path / "data",
    )
    conv = backend.create_conversation("parth", "Model slash")

    request = _FakeRequest("parth", "/model missing-model", conv["id"])
    result = backend.start_turn(request)
    assert "not installed" in result.reply
    assert "model-a" in result.reply
    assert "model-b" in result.reply
    assert fake.calls == []
    assert backend._prefs_snapshot().get("model") is None

    request = _FakeRequest("parth", "/model model-b", conv["id"])
    result = backend.start_turn(request)
    assert result.reply == "Model: model-b"
    assert request.deltas == ["Model: model-b"]
    assert fake.calls == []
    assert backend._prefs_snapshot()["model"] == "model-b"

    reloaded = AgentsBackend(
        journal_file=tmp_path / "journal" / "turn_events.jsonl",
        data_dir=tmp_path / "data",
    )
    assert reloaded._prefs_snapshot()["model"] == "model-b"

    request = _FakeRequest("parth", "hello", conv["id"])
    result = backend.start_turn(request)
    assert result.reply == "model reply"
    assert fake.calls[-1]["model"] == "model-b"
    assert P.state["model"] == "model-b"


def test_desktop_slash_command_helper_returns_none_for_unknown():
    P = _load_parth()
    assert P.desktop_slash_command("/not-a-command") is None
    assert P.desktop_slash_command("") is None
    assert "/model" in P._DESKTOP_EXTRA_COMMANDS
    assert "/study" not in P._DESKTOP_EXTRA_COMMANDS


# --------------------------------------------------------------------------- #
# NALA eval timing / token telemetry
# --------------------------------------------------------------------------- #


def test_build_usage_adds_timing_only_when_the_model_reports_it():
    base = _build_usage(
        prompt_tokens=100,
        completion_tokens=20,
        context_limit=1000,
        estimated=False,
        model="m",
    )
    assert base is not None
    assert "eval_duration_ms" not in base
    assert "prompt_eval_duration_ms" not in base
    assert "tokens_per_second" not in base

    timed = _build_usage(
        prompt_tokens=100,
        completion_tokens=20,
        context_limit=1000,
        estimated=False,
        model="m",
        eval_duration_ms=500.0,
        prompt_eval_duration_ms=250.4,
    )
    assert timed is not None
    assert timed["eval_duration_ms"] == 500
    assert timed["prompt_eval_duration_ms"] == 250
    assert timed["tokens_per_second"] == 40.0

    zero = _build_usage(
        prompt_tokens=100,
        completion_tokens=0,
        context_limit=1000,
        estimated=False,
        model="m",
        eval_duration_ms=0.0,
        prompt_eval_duration_ms=0.0,
    )
    assert zero is not None
    assert "eval_duration_ms" not in zero
    assert "prompt_eval_duration_ms" not in zero
    assert "tokens_per_second" not in zero

    multi = _build_usage(
        prompt_tokens=100,
        prompt_tokens_total=260,
        completion_tokens=20,
        context_limit=1000,
        estimated=False,
        model="m",
    )
    assert multi is not None
    assert multi["prompt_tokens"] == 100
    assert multi["prompt_tokens_total"] == 260
    assert "prompt_tokens_total" not in base


def test_cancel_aware_client_accumulates_non_stream_timing():
    class Client:
        def chat(self, **_kwargs):
            return _chunk(
                "x",
                prompt=10,
                evals=5,
                eval_duration=400_000_000,
                prompt_duration=100_000_000,
            )

    wrapped = _CancelAwareClient(Client(), threading.Event())
    wrapped.chat(model="m", messages=[])
    wrapped.chat(model="m", messages=[])
    assert wrapped.calls == 2
    assert wrapped.total_eval_tokens == 10
    assert wrapped.total_prompt_tokens == 20
    assert wrapped.total_eval_duration_ns == 800_000_000
    assert wrapped.total_prompt_eval_duration_ns == 200_000_000


def test_real_nala_turn_sums_eval_timing_across_tool_loop(tmp_path, monkeypatch):
    from runtime.agents_backend import _load_nala

    N = _load_nala()
    fake = _FakeClient(
        [
            [
                _chunk(
                    "",
                    tool_calls=[_tool_call("list_files", {})],
                    prompt=10,
                    evals=0,
                ),
                _chunk(
                    "",
                    prompt=10,
                    evals=4,
                    eval_duration=200_000_000,
                    prompt_duration=100_000_000,
                ),
            ],
            [
                _chunk("Done ", prompt=15, evals=0),
                _chunk(
                    "now",
                    prompt=15,
                    evals=6,
                    eval_duration=300_000_000,
                    prompt_duration=200_000_000,
                ),
            ],
        ]
    )
    monkeypatch.setattr(N, "client", fake)
    monkeypatch.setattr(N, "ensure_gpu_plan", lambda: None)
    monkeypatch.setattr(N, "call_tool", lambda *args, **kwargs: "a.txt\n")
    monkeypatch.setenv("YUKTEVA_WORKSPACE", str(tmp_path))

    backend = AgentsBackend(
        journal_file=tmp_path / "journal" / "turn_events.jsonl",
        data_dir=tmp_path / "data",
    )
    conv = backend.create_conversation("nala", "Timing")
    request = _FakeRequest("nala", "hello", conv["id"])
    result = backend.start_turn(request)

    assert result.reply == "Done now"
    usage = result.usage
    assert usage is not None
    assert usage["prompt_tokens"] == 15
    assert usage["prompt_tokens_total"] == 25
    assert usage["completion_tokens"] == 10
    assert usage["estimated"] is False
    assert usage["eval_duration_ms"] == 500
    assert usage["prompt_eval_duration_ms"] == 300
    assert usage["tokens_per_second"] == 20.0
    assert len(fake.calls) == 2
    assert backend.list_messages(conv["id"])[-1]["usage"] == usage


def test_nala_tokens_slash_reports_generation_speed(nala, monkeypatch, capsys):
    monkeypatch.setitem(nala.state, "ctx", 20480)
    monkeypatch.setitem(nala.state, "prompt_tokens", 100)
    monkeypatch.setitem(nala.state, "eval_tokens", 20)
    monkeypatch.setitem(nala.state, "eval_duration", 1_500_000_000)
    monkeypatch.setitem(nala.state, "tools", [])

    nala.handle_slash("/tokens")
    out = capsys.readouterr().out
    assert "Ollama last reported: prompt 100 tokens, answer 20 tokens" in out
    assert "Generation: 13.3 tok/s (20 tokens in 1.50s)" in out


def test_protocol_import_preserves_valid_timing_usage_fields():
    raw = {
        "prompt_tokens": 12,
        "prompt_tokens_total": 42,
        "completion_tokens": 6,
        "context_limit": 1000,
        "estimated": False,
        "model": "m",
        "eval_duration_ms": 500,
        "prompt_eval_duration_ms": 250.4,
        "tokens_per_second": 12.04,
    }
    usage = _import_usage(raw)
    assert usage is not None
    assert usage["prompt_tokens_total"] == 42
    assert usage["eval_duration_ms"] == 500
    assert usage["prompt_eval_duration_ms"] == 250
    assert usage["tokens_per_second"] == 12.0

    bad = _import_usage(
        {
            "prompt_tokens": 12,
            "prompt_tokens_total": -5,
            "completion_tokens": 6,
            "context_limit": 1000,
            "eval_duration_ms": -1,
            "prompt_eval_duration_ms": True,
            "tokens_per_second": "fast",
        }
    )
    assert bad is not None
    assert "prompt_tokens_total" not in bad
    assert "eval_duration_ms" not in bad
    assert "prompt_eval_duration_ms" not in bad
    assert "tokens_per_second" not in bad
