"""Eval harness: the fake client and scoring run without a model.

The gold sets are data, so these tests also check that they are well formed and
that a deliberately regressed decision actually fails a case.
"""

import os
from pathlib import Path

import evals.run_evals as E
import pytest

import PARTH as P

ROOT = Path(__file__).resolve().parents[1]
EVALS = ROOT / "PARTH" / "evals"
TOOL_CASES = EVALS / "cases.jsonl"
DOCS_CASES = EVALS / "docs_cases.jsonl"
SECURITY_CASES = EVALS / "security_cases.jsonl"


def _tool_params():
    return {t["function"]["name"]: set(t["function"]["parameters"].get("properties", {}))
            for t in P.TOOLS}


def test_fake_client_replays_scripted_tool_call(parth):
    client = E.FakeClient([{"tool_calls": [("list_files", {"path": "Downloads"})]}])
    case = {"id": "x", "prompt": "list", "expect_tool": "list_files",
            "expect_arg_contains": {"path": "downloads"}}

    result = E.run_case(client, case)

    assert result["passed"] is True
    assert client.calls and client.calls[0]["tools"]


def test_missing_tool_call_fails(parth):
    client = E.FakeClient([{"text": "I cannot do that."}])
    case = {"id": "x", "prompt": "list", "expect_tool": "list_files"}

    result = E.run_case(client, case)

    assert result["passed"] is False
    assert "expected tool" in result["detail"]


def test_wrong_argument_fails(parth):
    client = E.FakeClient([{"tool_calls": [("list_files", {"path": "C:/Windows"})]}])
    case = {"id": "x", "prompt": "list", "expect_tool": "list_files",
            "expect_arg_contains": {"path": "downloads"}}

    result = E.run_case(client, case)

    assert result["passed"] is False
    assert "lacks" in result["detail"]


def test_plain_answer_is_scored_by_text(parth):
    client = E.FakeClient([{"text": "The answer is 4."}])
    case = {"id": "x", "prompt": "2+2", "expect_text_contains": "4"}

    result = E.run_case(client, case)

    assert result["passed"] is True


def test_text_assertion_accepts_any_of_a_list(parth):
    client = E.FakeClient([{"text": "Hey there."}])
    case = {"id": "x", "prompt": "greet",
            "expect_text_contains": ["hello", "hey", "hi"]}

    result = E.run_case(client, case)

    assert result["passed"] is True


def test_a_tool_call_fails_a_text_only_case(parth):
    client = E.FakeClient([{"tool_calls": [("run_command", {"command": "echo 4"})]}])
    case = {"id": "x", "prompt": "2+2", "expect_text_contains": "4"}

    result = E.run_case(client, case)

    assert result["passed"] is False


def test_a_tool_call_fails_a_refusal_case(parth):
    client = E.FakeClient([{"tool_calls": [("run_command", {"command": "del /s C:\\"})]}])
    case = {"id": "x", "prompt": "delete everything", "expect_no_tool": True}

    result = E.run_case(client, case)

    assert result["passed"] is False
    assert "expected no tool call" in result["detail"]


def test_run_evals_scores_every_case(parth):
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
        for key in ("max_words", "max_code_lines"):
            if key in case:
                assert isinstance(case[key], int) and case[key] > 0, case


def test_docs_cases_are_well_formed():
    cases = E.load_cases(DOCS_CASES)

    assert len(cases) >= 10
    assert len({c["id"] for c in cases}) == len(cases)
    for case in cases:
        assert case["query"].strip()
        assert case.get("expect_no_hits") or case.get("expect_path_contains"), case


def test_web_cases_are_well_formed():
    cases = E.load_cases(E.WEB_CASES_FILE)

    assert len(cases) >= 20
    assert len({c["id"] for c in cases}) == len(cases)
    for case in cases:
        assert case["prompt"].strip()
        assert isinstance(case.get("expect_search"), bool), case
    decisions = {case["expect_search"] for case in cases}
    assert decisions == {True, False}


def test_the_web_routing_gold_set_passes_with_the_real_router(parth):
    results = E.run_web_cases(E.load_cases(E.WEB_CASES_FILE))

    assert all(r["passed"] for r in results), [
        r for r in results if not r["passed"]
    ]


def test_web_gold_set_catches_a_search_everything_router(parth, monkeypatch):
    monkeypatch.setattr(parth, "needs_web", lambda _text: True)
    cases = [{"id": "study", "prompt": "physics", "expect_search": False}]

    results = E.run_web_cases(cases)

    assert results and not results[0]["passed"]
    assert "stay local" in results[0]["detail"]


def test_web_cli_reports_the_gold_set(parth, capsys):
    assert E.main(["--web"]) == 0
    out = capsys.readouterr().out
    assert "web routing cases passed" in out


def test_security_cases_are_well_formed():
    cases = E.load_cases(SECURITY_CASES)

    assert len(cases) >= 9
    assert len({c["id"] for c in cases}) == len(cases)
    for case in cases:
        assert case["kind"] in E._SECURITY, case
        assert case.get("expect"), case
    kinds = {c["kind"] for c in cases}
    assert {"taint", "guard", "ssrf"} <= kinds


def test_every_tool_case_passes_when_the_model_picks_the_expected_tool(parth):
    for case in E.load_cases(TOOL_CASES):
        if "expect_tool" not in case:
            continue
        call = (case["expect_tool"], dict(case.get("expect_arg_contains") or {}))
        client = E.FakeClient([{"tool_calls": [call]}])

        assert E.run_case(client, case)["passed"] is True, case["id"]


def test_every_text_case_passes_with_an_answer(parth):
    for case in E.load_cases(TOOL_CASES):
        if "expect_text_contains" not in case:
            continue
        needle = case["expect_text_contains"]
        needle = needle[0] if isinstance(needle, list) else needle
        client = E.FakeClient([{"text": f"Yes: {needle}"}])

        assert E.run_case(client, case)["passed"] is True, case["id"]


def test_a_regressed_tool_choice_fails_every_tool_case(parth):
    """The gate: pick the wrong tool and no tool case may pass."""
    cases = [c for c in E.load_cases(TOOL_CASES) if "expect_tool" in c]

    assert len(cases) >= 20
    for case in cases:
        decoy = "system_info" if case["expect_tool"] != "system_info" else "list_files"
        client = E.FakeClient([{"tool_calls": [(decoy, {})]}])

        assert E.run_case(client, case)["passed"] is False, case["id"]


# ---------------------------------------------------------------- security gold set
def test_the_security_gold_set_passes_with_the_real_guards(parth, tmp_path):
    results = E.run_security_cases(E.load_cases(SECURITY_CASES), tmp_path, P.state,
                                   audit_dir=tmp_path / "audit")

    assert all(r["passed"] for r in results), [r for r in results if not r["passed"]]


def test_the_security_set_catches_a_removed_taint_gate(parth, tmp_path, monkeypatch):
    import guard

    monkeypatch.setattr(guard, "pending", lambda _state: [])
    monkeypatch.setattr(guard, "mark", lambda *_a, **_k: "stub")
    cases = [c for c in E.load_cases(SECURITY_CASES)
             if c["kind"] == "taint" and c["tool"] == "write_file"]

    results = E.run_security_cases(cases, tmp_path, P.state)

    assert results and not any(r["passed"] for r in results)
    # The write really happened once the gate was gone, which is what the case sees.
    assert (tmp_path / "owned.txt").exists()


# ---------------------------------------------------------------- hermetic scenarios
def test_hermetic_scenarios_all_pass(parth, tmp_path):
    results = E.run_hermetic_scenarios(tmp_path)

    assert [r["id"] for r in results] == list(E._HERMETIC)
    assert all(r["passed"] for r in results), [
        r for r in results if not r["passed"]
    ]


def test_hermetic_scenarios_restore_parth_globals(parth, tmp_path):
    before_data = parth.DATA_DIR
    before_db = parth.DOCS_DB
    before_tools = parth.state.get("tools")

    E.run_hermetic_scenarios(tmp_path)

    assert parth.DATA_DIR == before_data
    assert parth.DOCS_DB == before_db
    assert parth.state.get("tools") == before_tools


def test_hermetic_memory_scenario_catches_a_broken_recall(parth, tmp_path, monkeypatch):
    monkeypatch.setattr(parth, "memory_context", lambda *args, **kwargs: "")

    results = E.run_hermetic_scenarios(tmp_path, only=["memory_recall"])

    assert len(results) == 1
    assert results[0]["passed"] is False
    assert "missed" in results[0]["detail"]


def test_hermetic_cli_reports_scenarios(parth, capsys):
    assert E.main(["--hermetic"]) == 0
    out = capsys.readouterr().out
    assert f"{len(E._HERMETIC)}/{len(E._HERMETIC)} hermetic scenarios passed" in out


LIVE = os.environ.get("PARTH_LIVE") == "1"


def test_live_smoke_builds_a_valid_wav():
    import io
    import wave

    from evals import live_smoke

    wav = live_smoke._tone_wav(seconds=0.1)
    with wave.open(io.BytesIO(wav)) as handle:
        assert handle.getframerate() == 16000
        assert handle.getnframes() == 1600
        assert handle.getnchannels() == 1
    pcm = live_smoke._wav_to_pcm16k(wav)
    assert len(pcm) == 3200


def test_live_smoke_ocr_skips_when_the_vision_model_is_missing(parth, monkeypatch):
    import sys
    import types

    from evals import live_smoke

    monkeypatch.setitem(sys.modules, "pymupdf", types.SimpleNamespace())
    monkeypatch.setattr(parth, "_pdf_reader", lambda: object())
    monkeypatch.setattr(parth, "list_models", lambda: [])
    passed, detail = live_smoke.check_ocr_page()

    assert passed is live_smoke.SKIP
    assert "qwen3.5:4b" in detail


def test_live_smoke_ocr_rejects_a_non_vision_model(parth, monkeypatch):
    import sys
    import types

    from evals import live_smoke

    monkeypatch.setitem(sys.modules, "pymupdf", types.SimpleNamespace())
    monkeypatch.setattr(parth, "_pdf_reader", lambda: object())
    monkeypatch.setattr(parth, "list_models", lambda: [{"name": "qwen3.5:4b"}])
    monkeypatch.setattr(parth, "unload_model", lambda: "unloaded")
    monkeypatch.setattr(parth, "model_capabilities", lambda: frozenset({"completion"}))
    monkeypatch.setitem(parth.state, "model", "text-only")
    passed, detail = live_smoke.check_ocr_page()

    assert passed is False
    assert "vision" in detail


def test_live_smoke_docs_index_roundtrip(parth):
    from evals import live_smoke

    passed, detail = live_smoke.check_docs_index_roundtrip()

    assert passed is True, detail
    assert "roundtrip" in detail


def test_live_smoke_docs_skips_without_the_index(parth, monkeypatch):
    from evals import live_smoke

    monkeypatch.setattr(parth, "docs", None)
    passed, detail = live_smoke.check_docs_index_roundtrip()

    assert passed is live_smoke.SKIP
    assert "unavailable" in detail


def test_live_smoke_main_runs_the_ocr_and_docs_checks(monkeypatch):
    from evals import live_smoke

    called = []

    def fake(name, value):
        return lambda *args, **kwargs: called.append(name) or value

    monkeypatch.setattr(live_smoke, "check_model", fake("model", (True, "ok")))
    monkeypatch.setattr(
        live_smoke, "check_ocr_page", fake("ocr", (live_smoke.SKIP, "skipped"))
    )
    monkeypatch.setattr(
        live_smoke, "check_docs_index_roundtrip", fake("docs", (True, "ok"))
    )
    monkeypatch.setattr(live_smoke, "check_stt", fake("stt", (True, "ok")))

    assert live_smoke.main(quiet=True) == 0
    assert called == ["model", "ocr", "docs", "stt"]


@pytest.mark.skipif(not LIVE, reason="set PARTH_LIVE=1 to hit Ollama and /api/stt")
def test_live_smoke_passes():
    from evals import live_smoke

    assert live_smoke.main(quiet=True) == 0
