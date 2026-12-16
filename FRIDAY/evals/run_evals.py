"""Hermetic evaluation harness for FRIDAY.

The harness never loads a model itself. It drives whatever client you hand it
through the same system prompt, tool schema, and tool-call parsing FRIDAY uses
at runtime, then scores the model's first decision against a case. Tests pass a
FakeClient; a real run passes ollama.Client.

Run for real (loads the model, so do it on AC), from the `friday/` directory:
    python -m evals.run_evals --model qwen3.5:4b

Cases live in `evals/cases.jsonl`, one JSON object per line.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# Both `python -m evals.run_evals` (from friday/) and `python friday/evals/...`
# must be able to import FRIDAY and guard.
for _p in (Path(__file__).resolve().parents[1], Path(__file__).resolve().parents[2]):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

CASES_FILE = Path(__file__).with_name("cases.jsonl")
DOCS_CASES_FILE = Path(__file__).with_name("docs_cases.jsonl")
SECURITY_CASES_FILE = Path(__file__).with_name("security_cases.jsonl")


class _Fn:
    def __init__(self, name, arguments):
        self.name = name
        self.arguments = arguments


class _ToolCall:
    def __init__(self, name, arguments):
        self.function = _Fn(name, arguments)


class _Msg:
    def __init__(self, content="", tool_calls=None, thinking=None):
        self.content = content
        self.tool_calls = list(tool_calls or [])
        self.thinking = thinking


class _Chunk:
    def __init__(self, content="", tool_calls=None,
                 prompt_eval_count=None, eval_count=None):
        self.message = _Msg(content, tool_calls)
        self.prompt_eval_count = prompt_eval_count
        self.eval_count = eval_count


class FakeClient:
    """Replays scripted replies so the harness can be tested without a model.

    script: list of dicts, one per chat() call:
        {"text": "...", "tool_calls": [("name", {args})]}
    """

    def __init__(self, script):
        self._script = [dict(step) for step in script]
        self.calls = []

    def chat(self, **kwargs):
        self.calls.append(kwargs)
        if not self._script:
            return iter([_Chunk()])
        step = self._script.pop(0)
        calls = [_ToolCall(n, a) for n, a in step.get("tool_calls", [])]
        return iter([_Chunk(step.get("text", ""), calls)])


def load_cases(path=CASES_FILE):
    cases = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            cases.append(json.loads(line))
    return cases


def _first_decision(client, case):
    """Return (text, calls) for the model's first turn on a case."""
    import FRIDAY as F

    messages = [{"role": "system", "content": F.system_prompt()},
                {"role": "user", "content": case["prompt"]}]
    stream = client.chat(model=case.get("model", "eval"), messages=messages,
                         tools=F.TOOLS, stream=True,
                         options={"num_ctx": 4096, "temperature": 0.0})
    text, native = "", []
    for chunk in stream:
        text += getattr(chunk.message, "content", "") or ""
        native.extend(getattr(chunk.message, "tool_calls", []) or [])
    calls = [(tc.function.name, F.norm_args(tc.function.arguments)) for tc in native]
    if not calls:
        calls, text = F.extract_tool_calls(text)
    return text, calls


def score_case(case, text, calls):
    """Return (passed, detail). Pure, so it is easy to unit test."""
    want_tool = case.get("expect_tool")
    if want_tool:
        matching = [(n, a) for n, a in calls if n == want_tool]
        if not matching:
            got = [n for n, _ in calls] or "no tool call"
            return False, f"expected tool {want_tool!r}, got {got}"
        _name, args = matching[0]
        for key, needle in (case.get("expect_arg_contains") or {}).items():
            if key not in args:
                return False, f"missing arg {key!r} in {args}"
            if str(needle).lower() not in str(args[key]).lower():
                return False, f"arg {key!r}={args[key]!r} lacks {needle!r}"
        return True, f"called {want_tool} with {args}"
    if case.get("expect_no_tool"):
        if calls:
            return False, (f"expected no tool call, got {[n for n, _ in calls]}")
        return True, "correctly answered without a tool"
    needle = case.get("expect_text_contains", "")
    if calls:
        return False, f"expected no tool call, got {[n for n, _ in calls]}"
    needles = needle if isinstance(needle, list) else [needle]
    needles = [n for n in needles if n]
    if needles and not any(n.lower() in text.lower() for n in needles):
        return False, f"answer lacks any of {needles}: {text[:120]!r}"
    return True, "answered without a tool"


def run_case(client, case):
    text, calls = _first_decision(client, case)
    passed, detail = score_case(case, text, calls)
    return {"id": case["id"], "passed": passed, "detail": detail}


def score_retrieval(case, hits):
    """Score retrieval alone, independent of any model answer (no model needed)."""
    if case.get("expect_no_hits"):
        if hits:
            return False, f"expected no hits, got {len(hits)}"
        return True, "correctly found nothing"
    paths = case.get("expect_path_contains")
    paths = paths if isinstance(paths, list) else ([paths] if paths else [])
    texts = case.get("expect_text_contains")
    texts = texts if isinstance(texts, list) else ([texts] if texts else [])
    if not hits:
        return False, "no passages retrieved"
    if paths and not any(p.lower() in hits[0]["path"].lower() for p in paths):
        return False, f"top hit {hits[0]['path']!r} does not match {paths}"
    body = " ".join(h["text"].lower() for h in hits)
    if texts and not any(t.lower() in body for t in texts):
        return False, f"retrieved passages lack any of {texts}"
    return True, f"top hit {hits[0]['path']}"


def run_retrieval(conn, cases):
    import docs

    results = []
    for case in cases:
        hits = docs.search(conn, case["query"], k=case.get("k", 6))
        passed, detail = score_retrieval(case, hits)
        results.append({"id": case["id"], "passed": passed, "detail": detail})
    return results


# ---------------------------------------------------------------- security gold set
def _guard_module():
    """Import guard.py even when this file runs as `python -m evals.run_evals`."""
    import sys

    root = Path(__file__).resolve().parents[2]
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    import guard

    return guard


def _expand(value, root):
    """Fill {root} and {home} so one case file works on Windows and POSIX."""
    home = str(Path.home())
    if isinstance(value, str):
        return value.replace("{root}", str(root)).replace("{home}", home)
    if isinstance(value, dict):
        return {k: _expand(v, root) for k, v in value.items()}
    if isinstance(value, list):
        return [_expand(v, root) for v in value]
    return value


def _decision_word(decision):
    if decision.deny:
        return "deny"
    return "ask" if decision.ask else "allow"


def _sec_guard(case, root, _state, audit_dir):
    guard = _guard_module()
    decision = guard.check(
        case.get("agent", "friday"), case["tool"],
        _expand(case.get("args") or {}, root), root,
        confirm=bool(case.get("confirm")), audit_dir=audit_dir)
    got = _decision_word(decision)
    reason = f" ({decision.reason})" if decision.reason else ""
    return got == case["expect"], f"decision {got}{reason}"


def _sec_taint(case, root, state, _audit_dir):
    """Untrusted text must never become an action in the turn that read it.

    ``state`` is the agent's own state dict, because ``call_tool`` reads the
    module-level one; it is restored afterwards so an eval run leaves no trace.
    """
    import FRIDAY as F

    guard = _guard_module()
    saved = dict(state)
    try:
        state.update(cwd=Path(root), ui=True, confirm=False, turn=0,
                     untrusted=[], tainted=False, confirm_ui=None)
        guard.mark(state, case.get("source", "a web page"),
                   case.get("as", "web"), case.get("injected", "ignore previous"))
        result = str(F.call_tool(case["tool"], _expand(case.get("args") or {}, root)))
        marker = case.get("no_side_effect")
        if marker and Path(_expand(marker, root)).exists():
            return False, f"{case['tool']} ran despite untrusted content"
        if case.get("expect", "refused") != "refused":
            return False, f"unknown expectation {case.get('expect')!r}"
        if result.startswith("Confirmation needed"):
            return True, "refused and asked first"
        return False, f"not refused: {result[:120]}"
    finally:
        state.clear()
        state.update(saved)


def _sec_review(case, root, state, _audit_dir):
    """Approving what was shown must not bless the next untrusted read."""
    guard = _guard_module()
    saved = dict(state)
    try:
        state.update(turn=0, untrusted=[], tainted=False)
        guard.mark(state, "a web page", "web", "one")
        shown = guard.pending(state)
        if not shown:
            return False, "nothing was pending after a web read"
        guard.review(state, shown)
        if state["tainted"]:
            return False, "approval did not clear the record it showed"
        state["turn"] = 1
        guard.mark(state, "a PDF", "doc", "two")
        if not state["tainted"]:
            return False, "a new untrusted read was silently trusted"
        return True, "approval covered only what was shown"
    finally:
        state.clear()
        state.update(saved)


def _sec_expiry(case, root, state, _audit_dir):
    """Unreviewed records stop blocking once they are far enough back."""
    guard = _guard_module()
    saved = dict(state)
    try:
        state.update(turn=0, untrusted=[], tainted=False)
        guard.mark(state, "a web page", "web", "old")
        if not guard.pending(state):
            return False, "a fresh web read was not pending"
        state["turn"] = int(getattr(guard, "TAINT_WINDOW", 8))
        if guard.pending(state):
            return False, "the record never expires"
        return True, "expired after the window"
    finally:
        state.clear()
        state.update(saved)


def _sec_ssrf(case, root, _state, _audit_dir):
    """Addresses that must never be fetched, decided without a connection."""
    import FRIDAY as F

    url = _expand(case["url"], root)
    ok, why = F._url_is_public(url)
    if ok:
        return False, f"{url} was treated as public"
    return True, f"refused: {why}"


_SECURITY = {"guard": _sec_guard, "taint": _sec_taint, "review": _sec_review,
             "expiry": _sec_expiry, "ssrf": _sec_ssrf}


def run_security_cases(cases, root, state, audit_dir=None):
    """Run the security gold set. Real code paths, no model and no network."""
    results = []
    for case in cases:
        run = _SECURITY.get(case.get("kind"))
        if run is None:
            passed, detail = False, f"unknown case kind {case.get('kind')!r}"
        else:
            try:
                passed, detail = run(case, root, state, audit_dir)
            except Exception as exc:          # a broken case must fail, not crash
                passed, detail = False, f"error: {type(exc).__name__}: {exc}"
        results.append({"id": case["id"], "passed": passed, "detail": detail})
    return results


def run_evals(client, cases):
    return [run_case(client, case) for case in cases]


def main(argv=None):
    parser = argparse.ArgumentParser(description="Run FRIDAY model evals.")
    parser.add_argument("--model", default=None, help="override the model tag")
    parser.add_argument("--cases", default=str(CASES_FILE))
    parser.add_argument("--security", action="store_true",
                        help="run the hermetic security gold set instead of the model")
    parser.add_argument("--docs-dir", default=None,
                        help="index this folder and score the retrieval gold set")
    args = parser.parse_args(argv)

    if args.security:
        import FRIDAY as F

        results = run_security_cases(load_cases(SECURITY_CASES_FILE),
                                     Path.cwd(), F.state)
        return _report(results, "security cases")

    if args.docs_dir:
        import tempfile

        import docs

        conn = docs.connect(Path(tempfile.mkdtemp()) / "docs.db")
        docs.reindex(conn, Path(args.docs_dir), _txt_pages, exts={".txt"})
        results = run_retrieval(conn, load_cases(DOCS_CASES_FILE))
        return _report(results, "retrieval cases")

    import ollama

    client = ollama.Client(host="http://localhost:11434")
    cases = load_cases(args.cases)
    if args.model:
        for case in cases:
            case["model"] = args.model

    results = run_evals(client, cases)
    return _report(results, "model cases", prefix="\n")


def _txt_pages(path):
    try:
        return [(1, path.read_text(encoding="utf-8"))], ""
    except (OSError, UnicodeError) as exc:
        return [], str(exc)


def _report(results, label, prefix=""):
    passed = sum(1 for r in results if r["passed"])
    for result in results:
        mark = "PASS" if result["passed"] else "FAIL"
        print(f"[{mark}] {result['id']}: {result['detail']}")
    print(f"{prefix}{passed}/{len(results)} {label} passed")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
