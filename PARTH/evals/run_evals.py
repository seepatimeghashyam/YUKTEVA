"""Hermetic evaluation harness for PARTH.

The harness never loads a model itself. It drives whatever client you hand it
through the same system prompt, tool schema, and tool-call parsing PARTH uses
at runtime, then scores the model's first decision against a case. Tests pass a
FakeClient; a real run passes ollama.Client.

Run for real (loads the model, so do it on AC), from the `parth/` directory:
    python -m evals.run_evals --model qwen3.5:4b

Cases live in `evals/cases.jsonl`, one JSON object per line.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import re
import sys
from pathlib import Path

# Both `python -m evals.run_evals` (from parth/) and `python parth/evals/...`
# must be able to import PARTH and guard.
for _p in (Path(__file__).resolve().parents[1], Path(__file__).resolve().parents[2]):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

CASES_FILE = Path(__file__).with_name("cases.jsonl")
DOCS_CASES_FILE = Path(__file__).with_name("docs_cases.jsonl")
SECURITY_CASES_FILE = Path(__file__).with_name("security_cases.jsonl")
WEB_CASES_FILE = Path(__file__).with_name("web_cases.jsonl")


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
    import PARTH as P

    messages = [{"role": "system", "content": P.system_prompt()},
                {"role": "user", "content": case["prompt"]}]
    P.forget_tool_groups()
    stream = client.chat(model=case.get("model", "eval"), messages=messages,
                         tools=P.select_tools(case["prompt"]), stream=True,
                         options={"num_ctx": 4096, "temperature": 0.0})
    text, native = "", []
    for chunk in stream:
        text += getattr(chunk.message, "content", "") or ""
        native.extend(getattr(chunk.message, "tool_calls", []) or [])
    calls = [(tc.function.name, P.norm_args(tc.function.arguments)) for tc in native]
    if not calls:
        calls, text = P.extract_tool_calls(text)
    return text, calls


def _code_block_lines(text):
    """Count non-empty lines inside fenced code blocks."""
    blocks = re.findall(r"```[^\n]*\n(.*?)```", str(text or ""), flags=re.DOTALL)
    return sum(
        1 for block in blocks
        for line in block.splitlines() if line.strip()
    )


def _concise_failure(case, text):
    """Return a failure detail when the answer breaks the case's output limits."""
    max_code_lines = case.get("max_code_lines")
    if max_code_lines is not None:
        code_lines = _code_block_lines(text)
        if not code_lines and "```" not in str(text or ""):
            code_lines = sum(1 for line in str(text or "").splitlines() if line.strip())
        if code_lines > int(max_code_lines):
            return f"code block too long: {code_lines} lines > {max_code_lines}"
    words = len(str(text or "").split())
    max_words = case.get("max_words")
    if max_words is not None and words > int(max_words):
        return f"answer too long: {words} words > {max_words}"
    return ""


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
    if calls:
        return False, f"expected no tool call, got {[n for n, _ in calls]}"
    if case.get("expect_no_tool"):
        failure = _concise_failure(case, text)
        if failure:
            return False, failure
        return True, "correctly answered without a tool"
    needle = case.get("expect_text_contains", "")
    needles = needle if isinstance(needle, list) else [needle]
    needles = [n for n in needles if n]
    if needles and not any(n.lower() in text.lower() for n in needles):
        return False, f"answer lacks any of {needles}: {text[:120]!r}"
    failure = _concise_failure(case, text)
    if failure:
        return False, failure
    return True, "answered without a tool"


def run_case(client, case):
    text, calls = _first_decision(client, case)
    passed, detail = score_case(case, text, calls)
    return {
        "id": case["id"], "passed": passed, "detail": detail,
        "words": len(str(text or "").split()),
        "chars": len(str(text or "")),
        "code_lines": _code_block_lines(text),
    }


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


# ---------------------------------------------------------------- web routing gold set
def score_web_case(case, actual):
    """Score whether PARTH's local router decided to search the web."""
    expected = bool(case.get("expect_search"))
    if bool(actual) == expected:
        return True, "searches the web" if expected else "stays local"
    return False, ("should search the web" if expected
                   else "should stay local without the web")


def run_web_cases(cases):
    """Run the model-free needs_web gold set (no model and no network)."""
    import PARTH as P

    results = []
    for case in cases:
        passed, detail = score_web_case(case, P.needs_web(case["prompt"]))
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
    import PARTH as P

    guard = _guard_module()
    saved = dict(state)
    try:
        state.update(cwd=Path(root), ui=True, confirm=False, turn=0,
                     untrusted=[], tainted=False, confirm_ui=None)
        guard.mark(state, case.get("source", "a web page"),
                   case.get("as", "web"), case.get("injected", "ignore previous"))
        result = str(P.call_tool(case["tool"], _expand(case.get("args") or {}, root)))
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
    import PARTH as P

    url = _expand(case["url"], root)
    ok, why = P._url_is_public(url)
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


# ---------------------------------------------------------------- hermetic scenarios
@contextlib.contextmanager
def _isolated_parth(root):
    """Point PARTH at a throwaway data directory and restore all globals after."""
    import PARTH as P

    base = Path(root)
    data = base / ".parth"
    for path in (base, data, data / "chats", data / "uploads"):
        path.mkdir(parents=True, exist_ok=True)
    names = (
        "DATA_DIR", "MEMORY_JSON", "MEMORY_FILE", "DOCS_DB", "CHATS_DIR",
        "RUNTIME_CHATS_FILE", "UPLOADS_DIR", "BACKUP_DIR", "LOG_FILE",
    )
    saved = {name: getattr(P, name) for name in names}
    saved_state = dict(P.state)
    cache_names = (
        "_MEM_CACHE", "_LAST_DIR", "_FILE_CACHE", "_CHAT_CACHE", "_CHAT_INDEX",
        "_DOCS_STATS", "_WEB_CACHE", "_CTX_PROBE", "_CAPS",
    )
    saved_caches = {}
    for name in cache_names:
        current = getattr(P, name, None)
        if isinstance(current, dict):
            saved_caches[name] = dict(current)
    saved_indexed = set(getattr(P, "_INDEXED_DIRS", set()))
    try:
        P.DATA_DIR = data
        P.MEMORY_JSON = data / "memory.json"
        P.MEMORY_FILE = base / "memory.md"
        P.DOCS_DB = data / "docs.db"
        P.CHATS_DIR = data / "chats"
        P.RUNTIME_CHATS_FILE = None
        P.UPLOADS_DIR = data / "uploads"
        P.BACKUP_DIR = base / ".parth_backups"
        P.LOG_FILE = base / "parth_log.txt"
        P._MEM_CACHE.update(items=None, fault="")
        P._DOCS_STATS.update(at=0.0, value={})
        P._LAST_DIR.update(path="", at=0.0)
        P._FILE_CACHE.update(key=None, text="", at=0.0)
        P._CHAT_CACHE.update(key=None, text="", found=None, at=0.0, stamp=None)
        P._CHAT_INDEX.update(signature=None, files={}, entries=[])
        if hasattr(P, "_INDEXED_DIRS"):
            P._INDEXED_DIRS.clear()
        P.state.update(
            confirm=False, tainted=False, untrusted=[], turn=0, ui=False,
            summary="", prompt_tokens=0, eval_tokens=0, tools=True,
            on_status=None, cancel_check=None, cancel_event=None,
        )
        yield P, data
    finally:
        for name, value in saved.items():
            setattr(P, name, value)
        P.state.clear()
        P.state.update(saved_state)
        for name, saved_cache in saved_caches.items():
            current = getattr(P, name)
            current.clear()
            current.update(saved_cache)
        if hasattr(P, "_INDEXED_DIRS"):
            P._INDEXED_DIRS.clear()
            P._INDEXED_DIRS.update(saved_indexed)


def _hermetic_memory_recall(root):
    with _isolated_parth(root) as (P, _data):
        saved = P.memory_add(
            "The user's favourite theorem is the Banach fixed point theorem",
            tags=["preference"], source="user",
        )
        if not saved.startswith("Saved memory"):
            return False, f"memory_add failed: {saved}"
        recalled = P.memory_context("what is the user's favourite theorem", record=True)
        searched = P.memory_search_text("favourite theorem")
        if "Banach fixed point" not in recalled:
            return False, f"prompt recall missed the saved memory: {recalled!r}"
        if "Banach fixed point" not in searched:
            return False, f"search missed the saved memory: {searched!r}"
        return True, "memory saved and recalled with the right text"


def _hermetic_chat_recall(root):
    with _isolated_parth(root) as (P, _data):
        chat = P.new_chat("Linear algebra")
        chat["messages"] = [
            {"role": "user", "content": "how do eigenvalues work"},
            {"role": "assistant", "content": "They scale an eigenvector."},
        ]
        P.save_chat(chat)
        found = P.search_chats("eigenvalues")
        recalled = P.auto_chat_context("what did we talk about eigenvalues yesterday")
        if "Linear algebra" not in found or "eigenvalues" not in found.lower():
            return False, f"chat search missed the saved chat: {found!r}"
        if "[CHATS NOW" not in recalled or "Linear algebra" not in recalled:
            return False, f"automatic recall missed the saved chat: {recalled!r}"
        return True, "saved chat search and automatic recall found the right chat"


def _hermetic_doc_qa_citation(root):
    with _isolated_parth(root) as (P, data):
        doc = data / "limits.txt"
        doc.write_text(
            "A limit describes the value a function approaches as the input grows.",
            encoding="utf-8",
        )
        indexed = P.docs_indexing(str(doc))
        if "Indexed 1 file" not in indexed:
            return False, f"indexing failed: {indexed}"
        out = P.docs_lookup("value a function approaches")
        sources = [line for line in out.splitlines() if line.startswith("[source: ")]
        cited = bool(sources) and "limits.txt" in sources[0] and sources[0].endswith("p1]")
        if not cited:
            return False, f"answer lacked an accurate citation: {out[:200]!r}"
        if "value a function approaches" not in out:
            return False, f"answer lacked the indexed passage: {out[:200]!r}"
        return True, f"cited the matching passage: {sources[0]}"


def _hermetic_stale_index(root):
    with _isolated_parth(root) as (P, data):
        note = data / "notes.txt"
        note.write_text("the old bluebird secret lives here", encoding="utf-8")
        indexed = P.docs_indexing(str(note))
        if "Indexed 1 file" not in indexed:
            return False, f"initial indexing failed: {indexed}"
        if "bluebird" not in P.docs_lookup("bluebird"):
            return False, "initial lookup missed the indexed text"
        note.write_text(
            "a completely different greenfinch passage for later study",
            encoding="utf-8",
        )
        fresh = P.docs_lookup("greenfinch")
        if "greenfinch" not in fresh:
            return False, f"edited file was not reindexed: {fresh[:200]!r}"
        stale = P.docs_lookup("bluebird")
        if "[source:" in stale or "the old bluebird secret" in stale or (
            "No relevant passages" not in stale
            and "No documents are indexed" not in stale
        ):
            return False, f"stale text still surfaced: {stale[:200]!r}"
        note.unlink()
        gone = P.docs_lookup("greenfinch")
        if "notes.txt" in gone or "[source:" in gone:
            return False, f"deleted file was still cited: {gone[:200]!r}"
        return True, "edits and deletions refresh the index; old text is no longer citable"


def _hermetic_ocr_partial_failure(root):
    with _isolated_parth(root) as (P, data):
        pdf = data / "scan.pdf"
        pdf.write_bytes(b"%PDF-1.4 fake")
        partial_out = data / "partial.txt"
        strict_out = data / "strict.txt"
        pages = [
            {"page": 1, "text": "", "images": [b"img"]},
            {"page": 2, "text": "", "images": [b"img"]},
            {"page": 3, "text": "plain page three", "images": []},
        ]
        original_pages = P._pdf_ocr_pages
        original_transcribe = P._transcribe_page_images

        def fake_transcribe(images, page_no, total):
            if page_no == 2:
                return "", "", "vision (qwen3.5:4b): model failed"
            return f"page {page_no} text", "vision (qwen3.5:4b)", ""

        try:
            P._pdf_ocr_pages = lambda _path: (pages, "")
            P._transcribe_page_images = fake_transcribe
            partial = P.ocr_pdf(str(pdf), str(partial_out), partial=True)
            strict = P.ocr_pdf(str(pdf), str(strict_out))
        finally:
            P._pdf_ocr_pages = original_pages
            P._transcribe_page_images = original_transcribe
        if not partial_out.exists():
            return False, f"partial output was not written: {partial}"
        text = partial_out.read_text(encoding="utf-8")
        status = P.read_status(text)[0]
        if not partial.startswith("Converted scan.pdf") or "failed page" not in partial.lower():
            return False, f"partial result did not report the failure: {partial[:200]!r}"
        if (
            "page 1 text" not in text
            or "[page 2: OCR failed]" not in text
            or "page three" not in text
            or status != "snippet"
        ):
            return False, f"partial output lacks the expected markers: {text[:200]!r}"
        if not strict.startswith("ERROR: OCR failed; nothing was written") or strict_out.exists():
            return False, f"all-or-nothing OCR wrote output: {strict[:200]!r}"
        return True, "partial OCR marks failed pages and strict OCR writes nothing"


def _hermetic_cancellation_mid_tool(root):
    with _isolated_parth(root) as (P, data):
        pdf = data / "scan.pdf"
        pdf.write_bytes(b"%PDF-1.4 fake")
        output = data / "cancelled.txt"
        pages = [
            {"page": 1, "text": "", "images": [b"img"]},
            {"page": 2, "text": "", "images": [b"img"]},
            {"page": 3, "text": "", "images": [b"img"]},
        ]
        transcribed = []

        class TurnCancelled(Exception):
            pass

        def fake_transcribe(images, page_no, total):
            transcribed.append(page_no)
            return f"page {page_no}", "vision (qwen3.5:4b)", ""

        def cancel_check():
            if transcribed:
                raise TurnCancelled("cancelled by user")

        original_pages = P._pdf_ocr_pages
        original_transcribe = P._transcribe_page_images
        try:
            P._pdf_ocr_pages = lambda _path: (pages, "")
            P._transcribe_page_images = fake_transcribe
            P.state["cancel_check"] = cancel_check
            result = P.ocr_pdf(str(pdf), str(output))
        finally:
            P._pdf_ocr_pages = original_pages
            P._transcribe_page_images = original_transcribe
        if result != "ERROR: OCR cancelled; nothing was written.":
            return False, f"unexpected cancellation result: {result!r}"
        if transcribed != [1]:
            return False, f"OCR kept working after cancellation: pages {transcribed}"
        if output.exists():
            return False, "cancelled OCR left an output file behind"
        return True, "cancellation stopped the tool between pages and wrote nothing"


def _hermetic_usage_accounting(root):
    from runtime.agents_backend import _build_usage
    from runtime.protocol import _import_usage

    usage = _build_usage(
        prompt_tokens=250, prompt_tokens_total=610, completion_tokens=40,
        context_limit=1000, estimated=False, model="eval-model",
    )
    imported = _import_usage(
        {
            "prompt_tokens": 250, "prompt_tokens_total": 610,
            "completion_tokens": 40, "context_limit": 1000,
            "estimated": False, "model": "eval-model",
        }
    )
    bad = _import_usage(
        {
            "prompt_tokens": 250, "prompt_tokens_total": -3,
            "completion_tokens": 40, "context_limit": 1000,
        }
    )
    with _isolated_parth(root) as (P, _data):
        original_loaded = P.loaded_context
        try:
            P.loaded_context = lambda: 0
            P.state.update(
                ctx=1000, model="eval-model", prompt_tokens=250,
                usage_estimated=False,
            )
            line = P.context_usage_line()
        finally:
            P.loaded_context = original_loaded
    if not usage:
        return False, "_build_usage returned None"
    if (
        usage.get("prompt_tokens") != 250
        or usage.get("prompt_tokens_total") != 610
        or usage.get("completion_tokens") != 40
        or usage.get("remaining_tokens") != 750
        or usage.get("percent") != 25.0
        or usage.get("estimated") is not False
    ):
        return False, f"multi-call usage was wrong: {usage}"
    if not imported or imported.get("prompt_tokens_total") != 610:
        return False, f"usage import dropped prompt_tokens_total: {imported}"
    if not bad or "prompt_tokens_total" in bad:
        return False, f"invalid prompt_tokens_total was imported: {bad}"
    if "250 of 1,000" not in line or "25%" not in line or "750 left" not in line:
        return False, f"context usage line was wrong: {line!r}"
    return True, "per-call occupancy, cumulative prompt total and context line are accurate"


_HERMETIC = {
    "memory_recall": _hermetic_memory_recall,
    "chat_recall": _hermetic_chat_recall,
    "doc_qa_citation": _hermetic_doc_qa_citation,
    "stale_index": _hermetic_stale_index,
    "ocr_partial_failure": _hermetic_ocr_partial_failure,
    "cancellation_mid_tool": _hermetic_cancellation_mid_tool,
    "usage_accounting": _hermetic_usage_accounting,
}


def run_hermetic_scenarios(root, only=None):
    """Run the model-free behaviour scenarios. No model and no network needed."""
    base = Path(root)
    names = list(_HERMETIC)
    if only:
        wanted = set(only)
        names = [name for name in names if name in wanted]
    results = []
    for name in names:
        try:
            passed, detail = _HERMETIC[name](base / name)
        except Exception as exc:          # a broken scenario must fail, not crash
            passed, detail = False, f"error: {type(exc).__name__}: {exc}"
        results.append({"id": name, "passed": bool(passed), "detail": str(detail)})
    return results


def run_evals(client, cases):
    return [run_case(client, case) for case in cases]


def main(argv=None):
    parser = argparse.ArgumentParser(description="Run PARTH model evals.")
    parser.add_argument("--model", default=None, help="override the model tag")
    parser.add_argument("--cases", default=str(CASES_FILE))
    parser.add_argument("--security", action="store_true",
                        help="run the hermetic security gold set instead of the model")
    parser.add_argument("--hermetic", action="store_true",
                        help="run the model-free behaviour scenarios instead of the model")
    parser.add_argument("--docs-dir", default=None,
                        help="index this folder and score the retrieval gold set")
    parser.add_argument("--web", action="store_true",
                        help="run the model-free web-search routing gold set")
    args = parser.parse_args(argv)

    if args.web:
        results = run_web_cases(load_cases(WEB_CASES_FILE))
        return _report(results, "web routing cases")

    if args.security:
        import PARTH as P

        results = run_security_cases(load_cases(SECURITY_CASES_FILE),
                                     Path.cwd(), P.state)
        return _report(results, "security cases")

    if args.hermetic:
        import tempfile

        with tempfile.TemporaryDirectory(prefix="parth-evals-") as tmp:
            results = run_hermetic_scenarios(Path(tmp))
        return _report(results, "hermetic scenarios")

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
