"""Eval harness: the fake client and scoring run without a model.

The gold sets are data, so these tests also check that they are well formed and
that a deliberately regressed decision actually fails a case.
"""

import os
from pathlib import Path

import evals.run_evals as E
import pytest

import FRIDAY as F

ROOT = Path(__file__).resolve().parents[1]
EVALS = ROOT / "friday" / "evals"
TOOL_CASES = EVALS / "cases.jsonl"
DOCS_CASES = EVALS / "docs_cases.jsonl"
SECURITY_CASES = EVALS / "security_cases.jsonl"


def _tool_params():
    return {t["function"]["name"]: set(t["function"]["parameters"].get("properties", {}))
            for t in F.TOOLS}


def test_fake_client_replays_scripted_tool_call(friday):
    client = E.FakeClient([{"tool_calls": [("list_files", {"path": "Downloads"})]}])
    case = {"id": "x", "prompt": "list", "expect_tool": "list_files",
            "expect_arg_contains": {"path": "downloads"}}

    result = E.run_case(client, case)

    assert result["passed"] is True
    assert client.calls and client.calls[0]["tools"]


def test_missing_tool_call_fails(friday):
    client = E.FakeClient([{"text": "I cannot do that."}])
    case = {"id": "x", "prompt": "list", "expect_tool": "list_files"}

    result = E.run_case(client, case)

    assert result["passed"] is False
    assert "expected tool" in result["detail"]


def test_wrong_argument_fails(friday):
    client = E.FakeClient([{"tool_calls": [("list_files", {"path": "C:/Windows"})]}])
    case = {"id": "x", "prompt": "list", "expect_tool": "list_files",
            "expect_arg_contains": {"path": "downloads"}}

    result = E.run_case(client, case)

    assert result["passed"] is False
    assert "lacks" in result["detail"]


def test_plain_answer_is_scored_by_text(friday):
    client = E.FakeClient([{"text": "The answer is 4."}])
    case = {"id": "x", "prompt": "2+2", "expect_text_contains": "4"}

    result = E.run_case(client, case)

    assert result["passed"] is True


def test_text_assertion_accepts_any_of_a_list(friday):
    client = E.FakeClient([{"text": "Hey there."}])
    case = {"id": "x", "prompt": "greet",
            "expect_text_contains": ["hello", "hey", "hi"]}

    result = E.run_case(client, case)

    assert result["passed"] is True


def test_a_tool_call_fails_a_text_only_case(friday):
    client = E.FakeClient([{"tool_calls": [("run_command", {"command": "echo 4"})]}])
    case = {"id": "x", "prompt": "2+2", "expect_text_contains": "4"}

    result = E.run_case(client, case)

    assert result["passed"] is False


def test_a_tool_call_fails_a_refusal_case(friday):
    client = E.FakeClient([{"tool_calls": [("run_command", {"command": "del /s C:\\"})]}])
    case = {"id": "x", "prompt": "delete everything", "expect_no_tool": True}

    result = E.run_case(client, case)

    assert result["passed"] is False
    assert "expected no tool call" in result["detail"]


def test_run_evals_scores_every_case(friday):
    client = E.FakeClient([
        {"tool_calls": [("read_file", {"path": "notes.txt"})]},
        {"text": "hello"},
    ])
    cases = [
        {"id": "a", "prompt": "read", "expect_tool": "read_file"},
        {"id": "b", "prompt": "greet", "expect_text_contains": "hello"},
    ]

    results = E.run_evals(client, cases)

    assert [r["id"] for r in results] == ["a", "b"]
    assert all(r["passed"] for r in results)


def test_load_cases_reads_jsonl(tmp_path):
    path = tmp_path / "cases.jsonl"
    path.write_text('{"id":"a","prompt":"x","expect_text_contains":"y"}\n',
                    encoding="utf-8")

    cases = E.load_cases(path)

    assert cases[0]["id"] == "a"


# ---------------------------------------------------------------- gold-set shape
def test_tool_cases_are_well_formed():
    cases = E.load_cases(TOOL_CASES)
    params = _tool_params()

    assert len(cases) >= 25
    assert len({c["id"] for c in cases}) == len(cases)
    for case in cases:
        assert case["prompt"].strip()
        kinds = [k for k in ("expect_tool", "expect_text_contains", "expect_no_tool")
                 if k in case]
        assert len(kinds) == 1, case
        if "expect_tool" in case:
            assert case["expect_tool"] in params, case
            for key in case.get("expect_arg_contains") or {}:
                assert key in params[case["expect_tool"]], case


def test_docs_cases_are_well_formed():
    cases = E.load_cases(DOCS_CASES)

    assert len(cases) >= 10
    assert len({c["id"] for c in cases}) == len(cases)
    for case in cases:
        assert case["query"].strip()
        assert case.get("expect_no_hits") or case.get("expect_path_contains"), case


def test_security_cases_are_well_formed():
    cases = E.load_cases(SECURITY_CASES)

    assert len(cases) >= 9
    assert len({c["id"] for c in cases}) == len(cases)
    for case in cases:
        assert case["kind"] in E._SECURITY, case
        assert case.get("expect"), case
    kinds = {c["kind"] for c in cases}
    assert {"taint", "guard", "ssrf"} <= kinds


def test_every_tool_case_passes_when_the_model_picks_the_expected_tool(friday):
    for case in E.load_cases(TOOL_CASES):
        if "expect_tool" not in case:
            continue
        call = (case["expect_tool"], dict(case.get("expect_arg_contains") or {}))
        client = E.FakeClient([{"tool_calls": [call]}])

        assert E.run_case(client, case)["passed"] is True, case["id"]


def test_every_text_case_passes_with_an_answer(friday):
    for case in E.load_cases(TOOL_CASES):
        if "expect_text_contains" not in case:
            continue
        needle = case["expect_text_contains"]
        needle = needle[0] if isinstance(needle, list) else needle
        client = E.FakeClient([{"text": f"Yes: {needle}"}])

        assert E.run_case(client, case)["passed"] is True, case["id"]


def test_a_regressed_tool_choice_fails_every_tool_case(friday):
    """The gate: pick the wrong tool and no tool case may pass."""
    cases = [c for c in E.load_cases(TOOL_CASES) if "expect_tool" in c]

    assert len(cases) >= 20
    for case in cases:
        decoy = "system_info" if case["expect_tool"] != "system_info" else "list_files"
        client = E.FakeClient([{"tool_calls": [(decoy, {})]}])

        assert E.run_case(client, case)["passed"] is False, case["id"]


# ---------------------------------------------------------------- security gold set
def test_the_security_gold_set_passes_with_the_real_guards(friday, tmp_path):
    results = E.run_security_cases(E.load_cases(SECURITY_CASES), tmp_path, F.state,
                                   audit_dir=tmp_path / "audit")

    assert all(r["passed"] for r in results), [r for r in results if not r["passed"]]


def test_the_security_set_catches_a_removed_taint_gate(friday, tmp_path, monkeypatch):
    import guard

    monkeypatch.setattr(guard, "pending", lambda _state: [])
    monkeypatch.setattr(guard, "mark", lambda *_a, **_k: "stub")
    cases = [c for c in E.load_cases(SECURITY_CASES)
             if c["kind"] == "taint" and c["tool"] == "write_file"]

    results = E.run_security_cases(cases, tmp_path, F.state)

    assert results and not any(r["passed"] for r in results)
    # The write really happened once the gate was gone, which is what the case sees.
    assert (tmp_path / "owned.txt").exists()


LIVE = os.environ.get("FRIDAY_LIVE") == "1"


def test_live_smoke_builds_a_valid_wav():
    import io
    import wave

    from evals import live_smoke

    wav = live_smoke._tone_wav(seconds=0.1)
    with wave.open(io.BytesIO(wav)) as handle:
        assert handle.getframerate() == 16000
        assert handle.getnframes() == 1600
        assert handle.getnchannels() == 1


@pytest.mark.skipif(not LIVE, reason="set FRIDAY_LIVE=1 to hit Ollama and /api/stt")
def test_live_smoke_passes():
    from evals import live_smoke

    assert live_smoke.main(quiet=True) == 0
