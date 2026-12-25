"""P4-4: concise output policy stays in the stable prompt and is measured by evals."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_parth_prompt_tightens_concise_and_code_output_policy(parth):
    prompt = parth.system_prompt()

    assert "OUTPUT POLICY:" in prompt
    assert "under ~120 words or 5 bullets" in prompt
    assert "no preamble, recap" in prompt
    assert "never paste" in prompt and "whole file" in prompt


def test_nala_prompt_tightens_concise_and_code_output_policy(nala):
    prompt = nala.system_prompt()

    assert "OUTPUT POLICY:" in prompt
    assert "under ~120 words" in prompt
    assert "smallest targeted edit" in prompt
    assert "never paste a whole file" in prompt


def test_parth_output_policy_is_inside_the_stable_cached_prefix(parth, monkeypatch):
    monkeypatch.setattr(parth, "read_persona", lambda: "persona")
    monkeypatch.setitem(parth.state, "cwd", "C:/one")
    first = parth.system_prompt()
    monkeypatch.setitem(parth.state, "cwd", "C:/two")
    second = parth.system_prompt()

    assert first == second
    assert "OUTPUT POLICY:" in first
    assert "C:/one" not in first and "C:/two" not in first
    assert "[CLOCK]" not in first


def test_eval_cases_measure_concise_answers(parth):
    import evals.run_evals as E

    cases = {case["id"]: case for case in E.load_cases(ROOT / "PARTH" / "evals" / "cases.jsonl")}
    for case_id in ("math-one-word", "no-tool-greeting", "no-tool-capital",
                    "no-tool-explain", "no-tool-opinion"):
        case = cases[case_id]
        assert isinstance(case.get("max_words"), int) and case["max_words"] > 0, case_id
    code_case = cases["code-one-liner"]
    assert code_case["max_code_lines"] > 0
    assert code_case["max_words"] > 0

    short = E.run_case(
        E.FakeClient([{"text": "4"}]), cases["math-one-word"]
    )
    assert short["passed"] is True
    assert short["words"] == 1
    assert short["code_lines"] == 0

    long = E.run_case(
        E.FakeClient([{"text": "The answer is 4. " + ("because " * 30)}]),
        cases["math-one-word"],
    )
    assert long["passed"] is False
    assert "too long" in long["detail"]

    dump = E.run_case(
        E.FakeClient([{"text": "```python\n" + "\n".join(f"x{i} = {i}" for i in range(12)) + "\n```"}]),
        code_case,
    )
    assert dump["passed"] is False
    assert "code block" in dump["detail"]
