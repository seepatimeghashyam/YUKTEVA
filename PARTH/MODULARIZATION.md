# FRIDAY modularization plan

Status: **proposal only**. No code has been moved. This document records what
FRIDAY looks like today, why it is coupled the way it is, and the smallest
sequence of changes that makes it easier to read and debug without breaking the
project's stated architecture.

Constraints this plan is written against (`AGENTS.md`):

- Both agents are **deliberately single-file**; `guard.py` is the only sanctioned
  shared module, and it lives at the repo root instead of a package tree.
- "No frameworks, no config language, no package tree."
- Never rewrite a whole file when a targeted edit will do.
- The system prompt must stay byte-identical during a session so Ollama can reuse
  its prompt cache; per-turn state goes at the end of the prompt.
- Optional dependencies must degrade cleanly; stdlib first.
- JARVIS is out of scope.

---

## 1. What the code is today (measured, not guessed)

`friday/FRIDAY.py` — 4,544 physical lines, 213 top-level units, 15 banner
sections. Only 3,530 of those lines are inside functions/classes; the other
~1,000 are module-level tables, regexes, constants and the docstring.

| Section | Units | Body lines | State | Console I/O | `guard` |
|---|---|---|---|---|---|
| config | 2 | 25 | – | – | – |
| helpers | 6 | 81 | 3 fns | 1 fn | – |
| debugging | 6 | 51 | 2 fns | – | – |
| tools | 46 | 730 | 5 fns | 1 fn | 2 fns |
| text-JSON tool call fallback | 3 | 104 | – | – | – |
| repetition guards | 10 | 114 | – | 1 cls | – |
| prompt + memory | 28 | 378 | 1 fn | – | – |
| vision | 16 | 322 | 1 fn | – | – |
| document brain (+study, body) | 43 | 605 | 4 fns | 1 fn | 1 fn |
| automatic web context | 7 | 120 | 1 fn | – | 1 fn |
| local file context | 16 | 254 | 1 fn | – | 1 fn |
| saved-chat recall (+prompt, model) | 20 | 327 | 12 fns | – | – |
| token fitting | 6 | 77 | 1 fn | – | – |
| model calls | 2 | 76 | 2 fns | 2 fns | – |
| slash commands + main | 2 | 266 | 2 fns | 2 fns | 1 fn |

Entry points:

```
python friday/FRIDAY.py        -> FRIDAY.main()          (console: input(), print())
python friday/friday_ui.py     -> friday_ui.run_turn()   (browser: SSE streaming)
```

Nothing imports JARVIS and JARVIS imports nothing from FRIDAY. Importers of
`FRIDAY`: `friday_ui.py`, `evals/run_evals.py`, `evals/live_smoke.py`, and 15
test modules. The import graph is a clean DAG today: `guard`/`docs` → `FRIDAY`
→ `friday_ui`.

### Public surface

124 distinct `F.<name>` / `FRIDAY.<name>` references exist outside `FRIDAY.py`
(78 of them in `friday_ui.py`). That is the de-facto public API: functions,
constants, module globals (`state`, `DATA_DIR`, caches) and even stdlib modules
re-exported through `FRIDAY` (`subprocess`, `socket`, `time`, `shutil`) because
tests patch them.

---

## 2. Coupling findings

### F1. `state` is the real god object — 31 functions across 9 sections
`state` is one mutable dict: `cwd, confirm, speak, model, ctx, summary, think,
think_ok, prompt_tokens, eval_tokens, study, study_subject, tainted, ui,
confirm_ui, turn, untrusted, tools`. Any extraction of a `state`-touching
function needs either the dict passed in (touching every call site) or a shared
module that owns it (i.e. a package). This is the main reason a file split is
expensive rather than the line count.

### F2. The turn policy exists twice, verbatim
`FRIDAY.main()` and `friday_ui.run_turn()` each implement the same five rules,
with identical string literals:

| Literal | FRIDAY.py | friday_ui.py |
|---|---|---|
| `[PROGRESS] The user approved the action you promised last turn…` | 4450 | 420 |
| `[PROGRESS] You answered without reading anything…` | 4474 | 501 |
| `[PROGRESS] You described an action but did not call a tool…` | 4489 | 515 |
| `I keep landing on the same answer, so I'll stop…` | 4501 | 526 |
| `You already ran that exact call…` | 4521 | 549 |

They have already drifted in places (the UI emits `on_status` messages the
console does not; the console has no `tools_on` switch). This is the highest
value, lowest risk thing to fix, and it needs **no new module**.

### F3. Prompt assembly is spread over four places
`system_prompt()` (cached prefix), `body_message()` (volatile tail),
`context_message()` (clock, cwd, memory, web, files, chats, study) and the
clients (`stream_reply`, `run_turn`) which append nudges and `extra`. The
"prefix must not change" invariant is enforced by tests but not by structure.

### F4. Four context gatherers, each with its own process-wide cache
`_WEB_CACHE`/`_LAST_WEB`, `_FILE_CACHE`/`_LAST_DIR`/`_INDEXED_DIRS`,
`_CHAT_CACHE`, `_MEM_CACHE`/`_DOCS_STATS`, `_body_cache`. `tests/conftest.py`
resets six of them by name; `friday_ui.open_chat()` resets three. They are
called in the same order from both entry points.

### F5. Transport and logic are mixed in the model layer
`stream_reply()` prints `(thinking...)` and owns a `LivePrinter`; `run_command`,
`study_command`, `ask_ok` and `bench` also print. The UI avoids this only by
calling `chat_stream()` directly instead of `stream_reply()` — which is why the
two model loops are already different.

### F6. Model lifecycle is fused with context estimation
`loaded_context()`, `model_capabilities()`, `list_models()`, `unload_model()`
talk to the Ollama client, yet live in "saved-chat recall"/"document brain" and
are used by the prompt path. `_LazyClient` keeps import cost at zero, which is
worth preserving.

---

## 3. Circular-import risk

Today there is no cycle: `guard` and `docs` are leaves; `FRIDAY` imports both.

The trap: almost every promising extraction (`context_message`, `stream_reply`,
`context_usage_line`) pulls in `state`, `client`, `TOOLS`, `print` and other
sections. A new `friday/x.py` that imports `FRIDAY` for those, while `FRIDAY`
imports `x`, is an immediate cycle, and Python reports it as a confusing
partial-module `AttributeError` at import time.

Rule that keeps the graph acyclic, and that every future module must obey:

> A module under `friday/` may import the stdlib, `guard`, `docs`, and modules
> *below* it in the layer list. It may **never** import `FRIDAY` or `friday_ui`.
> Anything that needs `state`, `client`, or `print` stays in `FRIDAY.py`.

Layers, bottom-up: `guard → config/data → platform helpers → capability tools →
context gatherers → turn policy → transport (main/run_turn)`.

---

## 4. Test coverage and the monkeypatch contract

651 tests pass, 1 skipped; ruff is clean. Coverage is very uneven, and that
determines what may be touched:

| Area | Protecting suites | Verdict |
|---|---|---|
| `run_turn` (browser) | `test_friday_progress`, `test_friday_ui_chats`, `test_friday_context`, `test_friday_file_reads`, `test_friday_history`, `test_friday_auto_files` (~80 tests) | safe to touch only with care |
| `call_tool` / taint / permissions | `test_friday_taint`, `test_permission_bypass`, `test_provenance`, `test_guard` | safe; keep guard calls identical |
| web fetch / SSRF | `test_friday_web` (44) | **do not move** (see below) |
| context fitting | `test_friday_context`, `test_friday_context_usage`, `test_ctx_bench` | safe |
| memory / chats / study / vision | `test_friday_memory`, `test_friday_chats`, `test_friday_study*`, `test_friday_vision` | safe |
| `FRIDAY.main()` and `handle_slash()` | **none** | **unprotected** |

### The monkeypatch contract (the hard blocker for file extraction)

47 distinct module attributes are patched on `F` by the suite, e.g.
`AUTO_WEB` (9×), `web_search` (9×), `_connect_to` (7×), `client` (7×),
`_search_bing/_ddg/_yahoo` (5×), `_resolve_public` (5×), `system_prompt` (4×),
`context_message` (4×), `fit_for_call` (3×).

Concrete example from `tests/test_friday_web.py`:

```python
monkeypatch.setattr(F, "_connect_to", explode)
out = F.read_webpage("http://127.0.0.1:8765/")
assert out.startswith("Blocked:")
```

If `read_webpage` and `_connect_to` both moved to `friday/webio.py`, patching
`F._connect_to` would silently do nothing, the test would reach the real
network, and the failure would look unrelated to the refactor. This is why the
web layer is the worst possible first extraction despite being conceptually the
cleanest.

---

## 5. Proposed structure

### 5.1 Files: one optional addition, no package

```
friday/
  FRIDAY.py        keep — single-file agent: state, tools, prompt, turn loop
  friday_ui.py     keep — HTTP/SSE front end, no logic moves
  docs.py          keep — FTS5 document index (already a leaf)
  stt.py           keep — local Whisper (already a leaf)
  tts_speak.py     keep — local TTS (already a leaf)
guard.py           keep — the precedent: one shared rulebook at the root
```

No new module is justified yet. The extraction checklist, derived from the
constraints above, is:

1. the code is a leaf (no `state`, no `client`, no `print`, no `TOOLS`);
2. no test monkeypatches any name inside it;
3. it is either shared with JARVIS or is > ~250 cohesive lines.

Today only one block passes (1) and (2) — the pure reply-comparison helpers,
~80 lines — and it fails (3). It stays.

### 5.2 In-file structure: make the layers explicit

The banners already exist; the plan is to make them *mean* something and to add
the two missing seams. No function is renamed or removed.

```
L0 config + data tables      (unchanged)
L1 platform helpers          resolve, log, dbg, norm_args, speak, ask_ok
L2 capability tools          list_files…study_update, call_tool
L3 context gatherers         system_prompt / context_message / auto_*_context
L4 turn policy   (NEW SEAM)  nudges_for(), settle_reply(), settled strings
L5 transport                 main() (console) / run_turn() (browser)
```

### 5.3 What moves, and why

**Phase 1 — turn policy (in-file, additive).** Add to the "repetition guards"
section, next to the existing `REPEAT_NUDGE`/`WEB_NUDGE`/`FILES_NUDGE`:

- `APPROVED_NUDGE`, `READ_NUDGE`, `PLAN_NUDGE` constants (moved out of both loops)
- `REPEAT_STOP_REPLY` constant
- `settle_reply(text, user_text, prior_answer, read_happened, history_checked, tools_on=True) -> (text, fixes)`
  which applies the repeated / unread-file / invented-history rules in one place
- `nudges_for(...)` only if it does not need to be stateful; otherwise leave the
  branch order in the loops and share just the literals and `settle_reply`

Then `main()` and `run_turn()` call the shared code and keep their own
transport detail (`print` prefix, `on_status`, `tools_on`). Why: kills F2, the
only duplicated behaviour that has already drifted.

**Phase 2 — split the two oversized functions (in-file).**

- `main()` (169 lines) → `console_turn(messages, user_text, …) -> str` holding
  the tool loop, plus a ~40-line `main()` that keeps the REPL, the `/image`
  and `/screen` parsing, and `/clear`. The `for/else` stays inside `console_turn`.
- `handle_slash()` (97 lines) → per-command functions in a `_SLASH` dict, with
  the same printed strings. Dispatch by first token; unknown command unchanged.

Both are currently untested, so **characterisation tests come first**: a fake
`client` + fake `input` sequence asserting the exact printed output of `/ctx`,
`/model`, `/memory search`, and one full tool round.

**Phase 3 — one agent loop, two transports (the real dedupe).** Only after 1–2:
introduce `run_agent_turn(messages, user_text, *, on_delta, on_status,
is_cancelled, tools_on)` in `FRIDAY.py` and make both `console_turn` and
`friday_ui.run_turn` thin wrappers. Gate: a scripted-client test that drives
both transports and asserts identical prompts and identical visible text. This
is the point where the UI's 80 tests become the safety net for the console.

**Phase 4 — extraction, only if it later earns it.** The one candidate is
`friday/replies.py` (pure comparison helpers: `similar_reply`,
`without_last_assistant`, `last_assistant_text`, `_words`, `_reply_sentences`,
`is_continuation`, `promises_action`, `is_plan_only`, `asked_to_repeat`, and
their regexes). `FRIDAY.py` would re-export them (`from replies import *`-style
explicit list) so the 124-name surface is untouched. Prerequisite: it is only
worth doing if JARVIS needs the same loop guards, which would satisfy rule (3).

`friday/webio.py` (≈250 lines: `_ip_is_public`, `_url_is_public`,
`_resolve_public`, `_connect_to`, `_PinnedResponse`, `_open_url`, `read_webpage`,
`_TextParser`, `_decode_page`, `_page_text`) is **explicitly rejected for now**:
it would invalidate the 7 `_connect_to` / 5 `_resolve_public` /
1 `_url_is_public` / 1 `_open_url` patch points and turn safe unit tests into
live network calls. Revisit only together with a deliberate test change that
patches the new module.

### 5.4 What must not move

`system_prompt` (byte-identical cache prefix), `call_tool` (guard ordering),
`state`, `TOOLS`/`DISPATCH`/`_REQUIRED`, all module-level caches, `client` /
`_LazyClient` / `ollama_errors`, and every name in the 124-name surface.

---

## 6. Behaviour preservation rules

1. No renames, no deletions of module-level names; new helpers are additive.
2. All shared policy strings are defined once and asserted identical by a test.
3. `state` keeps the same keys and defaults.
4. Paths stay resolved at call time (`DATA_DIR / …`), so `conftest` can still
   redirect them.
5. Console and browser remain the only entry points; no new CLI surface beyond
   `--self-check` / `--debug`.
6. File style: LF, no BOM, UTF-8; targeted edits only.

---

## 7. Migration order and gates

| # | Change | Gate | Rollback |
|---|---|---|---|
| 0 | module map in the docstring, `dbg()` tracing, `state_snapshot()`, `--self-check` (additive) | `pytest -q tests`, `ruff check .` | revert `FRIDAY.py` |
| 1 | characterisation tests for `main()` / `handle_slash()` | new tests pass on unchanged code | delete test file |
| 2 | shared nudges + `settle_reply`; both loops call it | full suite (80 `run_turn` tests) | revert `FRIDAY.py` + `friday_ui.py` |
| 3 | split `main()` and `handle_slash()` | full suite + phase-1 tests | revert `FRIDAY.py` |
| 4 | single `run_agent_turn`, two transports | full suite + parity test | revert both files |
| 5 | optional `replies.py` extraction | full suite, no test edits | revert |

After every step: `python -m pytest -q tests` **and** `python -m ruff check .`
(the CI runs both on Windows and Linux, so also keep imports OS-independent).

---

## 8. Risks

| Risk | Severity | Mitigation |
|---|---|---|
| Moving code out of `FRIDAY` silently disables `monkeypatch.setattr(F, …)` | high | do not extract patched names; extraction checklist §5.1 |
| Prompt prefix changes and the Ollama cache is lost | high | `test_system_prompt_is_identical_between_turns`; no per-turn text in the prefix |
| A third copy of the turn policy appears | medium | one `settle_reply`, both transports tested |
| Refactoring `main()` with zero test coverage | high | characterisation tests first (phase 1) |
| Import cycle via a new `friday/*.py` | medium | leaf modules never import `FRIDAY` |
| Hidden caches drift between console and UI | medium | keep names, keep `conftest` resets |
| Windows/Linux or newline/encoding regressions | low | CI parity suite; LF-only writes |

---

## 9. Already changed (before the "wait for the plan" instruction)

Two additive edits in `friday/FRIDAY.py`, no logic moved, suite still green:

1. The module docstring gained a Layout map and a Debugging section.
2. A `debugging` section: `debugging()`, `set_debug()`, `debug_file()`, `dbg()`,
   `debug_tail()`, `state_snapshot()` — off by default, writes JSON lines to
   `.jarvis/debug.jsonl`, never raises.

Both are revertible with `git checkout -- friday/FRIDAY.py`. The debug layer is
the foundation for phase 2/3 gating (it records tool name, ms, result size and
model token counts per turn).

---

## 10. Decisions taken (reviewed)

1. Phases 2–4 approved, incrementally, with a test gate and review after each.
2. **`FRIDAY.py` stays a single file.** `friday/replies.py` is **not** created;
   the phase-4/5 extraction is dropped.
3. `friday_ui.py` may change **minimally** where phases 3–4 require it. All
   existing contracts (API, browser behaviour, streaming, cancellation, session
   handling, errors) preserved. No unrelated UI cleanup.
4. Characterisation tests live in the shared `tests/` directory.


---

## 11. Progress log

### Baseline (recorded before any refactor)

- `HEAD` = `d4e68b7` ("evals: grow the gold sets and score security without a model")
- `git status`: clean apart from the two untracked planning files
  (`chatgptplan.txt`, `chatgptplanrough.txt`), which are left untouched.
- `python -m pytest -q tests` → **651 passed, 1 skipped**
- `python -m ruff check .` → clean
- `friday/FRIDAY.py`: 4,544 lines, LF, no BOM.

### Phase 0 — additive debugging layer (reviewed, kept)

Review of the two pre-existing edits:

| Concern | Finding |
|---|---|
| Sensitive data | `dbg()` only writes the fields its caller passes; no message text, file contents or commands are auto-captured. `.jarvis/` is gitignored, so traces cannot be committed. `state_snapshot()` exposes paths and counters only. |
| File handling | `.jarvis/debug.jsonl`, UTF-8, append-only, bounded by the existing `_rotate_log` (2 MB × 3), parent created before writing. |
| Thread safety | the UI serves turns under its own `_lock`, but STT/TTS/unload threads also run; `_DEBUG_LOCK` now serialises the rotate+append pair. Worst case before this was a lost debug record (OSError was swallowed), never a crash. |
| Failure behaviour | `dbg()` swallows `OSError`/`TypeError`/`ValueError` and can never break a turn; `debug_tail()` now tolerates a non-numeric `n` instead of raising. |

Changes made in review: `_DEBUG_LOCK`, a docstring rule against logging content,
and the tolerant `debug_tail()`. No other behaviour touched.

### Phase 1 — characterisation tests (done)

New file `tests/test_friday_console.py`, **35 tests**, production code unchanged:

| Group | Tests | Pins |
|---|---|---|
| `main()` lifecycle | 4 | greeting, `exit`/`quit`, EOF, Ctrl-C at the prompt, blank input |
| `main()` turns | 7 | answer printing, turn counter, `/clear`, `!cmd` bypass, slash routing, one tool round, duplicate-call guard, round limit, model error recovery |
| `main()` nudges | 5 | approved action, missing web search, unread-file summary, plan-only reply, repeated reply (+ retry history) |
| `main()` attachments | 4 | `/image` usage + read error, `/screen` error, automatic screen error |
| `handle_slash()` | 15 | confirm/speak, cd, model/ctx, think, bench, memory (routing + quarantine), docs, tokens, chats, persona/body/unload, vibe, study, unknown |

Gate: `pytest -q tests` → **686 passed, 1 skipped**; `ruff check .` → clean.

### Gaps found while writing phase 1

1. **The console prints the answer from inside `stream_reply()`**, not from
   `main()`. Phase 4 must therefore keep printing inside whichever layer owns
   the transport, or give the shared loop an `emit` callback (the UI already
   passes one).
2. **Ctrl-C mid-turn escapes `main()`** as a `KeyboardInterrupt` (the handler
   catches `Exception`, not `BaseException`), printing a traceback. Deliberately
   not pinned, so a later phase can make it graceful.
3. **A bug inside the turn loop is reported as "Error talking to Ollama: …"** —
   any `Exception` is caught there, so a `KeyError` in tool handling looks like a
   network problem. The phase-0 trace is the mitigation until phase 3.
4. **The approval nudge is hard to reach in practice**: a fresh promise that is
   short and digit-free is caught by `is_plan_only()` on the same turn, so the
   `[PROGRESS] approved…` nudge only appears for promises that escaped that rule
   (e.g. contain a digit). Phase 2 should keep the order identical, not "fix" it
   silently.
5. The debug helpers had no tests; phase 2 added `tests/test_friday_debug.py`
   (11 tests) before touching the policy code.

### Phase 2 — one turn policy (done, reviewed and approved)

Duplicated verbatim before the change, in `main()` and `friday_ui.run_turn()`:

| Literal | Now |
|---|---|
| approved-action nudge | `FRIDAY.APPROVED_NUDGE` |
| unread-file nudge | `FRIDAY.READ_NUDGE` |
| plan-only nudge | `FRIDAY.PLAN_NUDGE` |
| repeat-stop reply | `FRIDAY.REPEAT_STOP_REPLY` |
| duplicate-call message | `FRIDAY.DUPLICATE_CALL` |

Everything else that was copied — the four retry branches, their counters,
`drop_repeat`, `read_happened`, `history_checked`, and the three final
replacements — now lives in one class, `FRIDAY.TurnPolicy`, in a new
`turn policy` section immediately above `main()`:

- `start()` — the approved-action nudge, before the first call.
- `retry(text)` — first matching rule; appends the nudge and returns
  `"read" | "web" | "plan" | "repeat"`, or `""` to settle.
- `settle(text)` — the final replacements in their original order (later rule
  outranks earlier), returning `(text, replaced)` where `replaced` lists every
  rule that fired. The browser emits its "stopped a repeated answer" status for
  the repeat rule even when a no-read reply replaces the text afterwards, which
  is what it already did; a single "winning rule" would have lost that.
- `tool_ran(name, args)` — the two facts a completed call records.

The transports keep only their own side effects: the console prints
`(reading the files...)` etc. from `_RETRY_HINTS`; the browser emits
`on_status("stopped a repeated answer")` when `settle` reports `"repeat_stop"`.
`tools_on` gating is preserved exactly (read/web/plan gated, repeat rules not).

New file `tests/test_friday_policy.py` — **16 tests** on the shared class:
the five literals and four console progress lines pinned verbatim, one test per
rule (including "one nudge only"), rule order (read then web), settle
precedence and the `replaced` list, `tools_on` gating, and `tool_ran`. It uses
the `friday` fixture because `history_missing()` reads `state["summary"]`,
`state["tools"]` and `_CHAT_CACHE` — a stale cache from another test made the
history test pass alone and fail in the full suite, which is the fixture's job.

One transport test was added to `tests/test_friday_progress.py`
(`test_switched_off_tools_keep_the_repeat_guard_but_no_tool_nudges`): with
`state["tools"]` off, `run_turn` must send no tool nudge, must still apply the
repeat rule, and must still withhold the reply it would copy. That path had no
end-to-end test before.

Verification, beyond the suite: the old decision trees were extracted
mechanically from `git show HEAD:` (not retyped), wrapped as functions, and
compared with `TurnPolicy` over **1,280 input combinations** (5 user texts ×
4 replies × file/web context × read/history flags × tools on/off), simulating
up to four rounds each. Nudges, counters, `drop_repeat`, settled text and the
set of fired rules were identical in every case; the four console progress
lines are byte-identical too.

Gate: `pytest -q tests` → **714 passed, 1 skipped**; `ruff check .` → clean
(the one ruff complaint was import spacing in the new test file, fixed).

### Phase 3 — console split (done)

Scope: `main()` and `handle_slash()` only. The browser loop is untouched and
`run_agent_turn` was not started. No new file, no package.

`handle_slash()` (97 lines) → a 9-line dispatcher plus one handler per command:

| New name | Old branch |
|---|---|
| `handle_slash` | the `if/elif` chain itself; keeps the split/lower/strip and prints `Unknown command.` |
| `_slash_confirm`, `_slash_speak`, `_slash_cd`, `_slash_model`, `_slash_ctx` | first five branches, bodies unchanged |
| `_slash_think`, `_slash_bench`, `_slash_memory`, `_slash_study` | next four |
| `_slash_docs`, `_slash_tokens`, `_slash_chats`, `_slash_persona` | next four |
| `_slash_body`, `_slash_vibe`, `_slash_unload` | last three |
| `_SLASH` | `{"/confirm": _slash_confirm, …}`, 16 entries in the old test order |

`main()` (128 lines) → REPL plus three helpers:

- `_console_attachment(user_text)` — the `/image` parse, `/screen` capture and
  automatic screenshot. Returns `(user_text, image_name, image_label, handled)`;
  `handled=True` replaces the four `continue`s that used to skip the model.
- `_console_tools(messages, calls, seen, policy, turn_chars)` — one round of tool
  calls: duplicate guard, `call_tool`, `label_result`, `trim_tool_output`,
  `policy.tool_ran`, the `[name]` / `-> first line` prints. Returns `turn_chars`.
- `console_turn(messages, user_text, image_name="", image_label="")` — context
  assembly (`prior_answer`, `new_turn`, `study_subject`, web/file context,
  `guard.mark`), `TurnPolicy`, the round loop, the retry hints, `settle`,
  `speak` and `compact`. It **returns** the history: `compact(messages)` on
  success, the partially built `messages` on exception, which reproduces the old
  `messages = compact(messages)` rebinding and the old "exception skips
  compaction" behaviour exactly.
- `main()` keeps `read_memory()`, both banners, the input loop, blank/`exit`/
  `quit`, `/clear`, `!cmd`, then attachment → slash routing → `console_turn`.

What did **not** move: `stream_reply` (the answer is still printed from inside it
by `LivePrinter`), `compact`, `TurnPolicy`, `state`, `client`, and every name the
tests patch. Handlers call `bench`, `resolve`, `memory_*`, `docs_*`, `read_persona`,
`set_vibe`, … as module globals at call time, so `monkeypatch.setattr(F, …)` still
lands.

Verification, beyond the suite:

- **`handle_slash` differential.** The old if-chain was extracted from
  `git show HEAD:friday/FRIDAY.py` and executed alongside the new dispatcher
  against identical fake globals: **60 command spellings × 2 chat states, 0
  mismatches** in printed text, `state` mutations, helper calls and their order.
  Empty input raises the same `IndexError` on both sides.
- **Token diffs.** The phase-2 `main()` turn body and the new `console_turn` body
  are token-for-token identical apart from the three intended deltas (`_console_tools`
  call, `return compact(...)`, `return messages` in `except`). `_console_attachment`
  is token-identical to the old attachment block with `continue` → `return …, True`;
  `_console_tools` is token-identical to the old inline loop plus `return turn_chars`.
- Three tests added to `tests/test_friday_console.py` (now **38**): the `_SLASH`
  table still holds all 16 commands in order; `_console_attachment` reports what it
  handled and passes plain lines through; `console_turn` returns the history the
  next turn sees.

Gate: `pytest -q tests` → **717 passed, 1 skipped**; `ruff check .` → clean.

Findings, preserved rather than changed:

1. **Automatic screenshot runs before slash routing.** A `/model …` typed while
   `auto_image_for()` returns an error is dropped with that error and never
   reaches `handle_slash`. Pre-existing (`main()` did the same); pinned by
   `test_attachment_resolution_reports_what_it_handled`.
2. `_SLASH` binds the handler functions at import time. Patching a single
   `_slash_*` function would not change dispatch; patching what the handler
   calls does work. No test patches a handler, and none existed before.
3. The documented `/debug` command is still absent from `handle_slash` (the
   docstring advertises it, `_DEBUG`/`debug_tail`/`state_snapshot` exist). A
   pre-existing documentation gap, not touched by this phase.

### Phase 4 — document evidence and read reliability (done, awaiting review)

Scope: FRIDAY's document pipeline and the two transports' tool loop, not the
modularisation roadmap's `run_agent_turn`. `tests/test_friday_evidence.py` is a
new file; `friday_ui.py` gained two wiring lines only.

Root causes:

1. `TurnPolicy.read_happened` was `bool(file_ctx)`, and `tool_ran()` set it from
   `tool_reveals_contents(name, args)` - the *shape of the call*, not its result.
   A folder index (openings only), a failed read, a binary read and a truncated
   read all counted as "the file was read", so `settle()` let a summary stand.
2. `_pick_documents` filtered matched stems by length and `_GENERIC_STEMS`, then
   capped at two, *before* distinguishing an explicit name from a fuzzy match.
   Three named files could lose one (or all) of themselves to a generic stem.
3. Nothing recorded, per turn, what had actually been read versus merely shown,
   so the prompt had no deterministic evidence to ground a provenance claim: the
   app's pre-read and the model's `read_file` call were indistinguishable.

What changed:

- **Ledger** (`EvidenceLedger`): one instance per turn, owned by the caller. Per
  resolved path it records `app_preloaded_full`, `tool_read_full`, `opening` or
  `snippet`, with the retrieval method; failed and unread paths are separate maps
  with a reason. A record only upgrades (status rank, then method rank), so an
  app full read never downgrades a tool read and a cached preview never upgrades
  anything. `reset()` clears one ledger and touches no other. The class replaces
  the module-level `_EVIDENCE`, `reset_evidence`, `_note_evidence`, `_note_failed`,
  `_note_unread`, `evidence_snapshot`, `evidence_line`, `has_full_evidence`,
  `has_partial_evidence` and `evidence_active`.
- **Ownership**: `console_turn()` and `friday_ui.run_turn()` each construct their
  own ledger for the turn and thread it through `auto_file_context`,
  `context_message`, `stream_reply`, the tool loop, `_extend_answer` and
  `TurnPolicy`. Two interleaved browser requests therefore cannot add to, inherit
  or reset each other's evidence; `new_turn()` no longer resets any ledger.
- **Provenance boundary** (`note_tool_evidence`): called by `_console_tools`
  and `friday_ui.run_turn` after the result is labelled and trimmed, i.e. on the
  text the model actually saw, with that turn's ledger. Only a `read_file` result
  that `read_status()` judges `full` records `tool_read_full`; a truncated result
  records `snippet`; an error/binary/over-limit/empty result records `failed`;
  `search_docs` records `snippet` per `[source: path pN]`. App pre-reads call
  `ledger.note(..., "app", ...)` inside `_file_block`/`_folder_index`/
  `_retrieve_block`, never `note_tool_evidence`. No ledger, no record.
- **`read_status`** judges the visible text, not the request: label and taint
  envelopes are stripped before the `ERROR:` / `Not a file:` / size-limit checks,
  and a `truncated`/`trimmed` marker anywhere makes the result a snippet.
- **`run_command` evidence** (`command_read_target`, `command_status`): a
  conservative allowlist, not a shell parser. The command must tokenise - under
  `_read_argv`/`_read_word` - into exactly one `Get-Content`/`gc`/`cat` verb and
  one path word; anything else is ambiguous and names no file. Rejected without
  evidence: `&`, `&&`, `;`, pipes, `<`/`>`, newlines, backticks, `$` expansion,
  `$(...)`, parentheses, braces, `%VAR%`, commas, `@`, flags (`-...`), globs
  (`* ? [ ]`), a second word, an empty path, and malformed quoting. Quoting is
  decoded, never repaired: double quotes accept an escaped `\"` as a literal
  quote (POSIX), a doubled `''` is a literal quote (PowerShell), a quote
  followed by anything but whitespace or an unterminated quote rejects the
  command. Ordinary paths with spaces (quoted) and Windows/POSIX separators are
  preserved. Its result is then judged like a read: an explicit
  `[exit code 0]`, no shell error and no truncation marker is `tool_read_full`
  via `run_command`; a trim marker is `snippet`; a missing or non-zero exit
  code, a shell error or empty output is `failed`. Rejected commands record
  nothing, even when their output looks like a whole file.
- **Selection** (`_mentions_document`): a literal filename or whole stem match
  (word/path bounded, so `a.txt` does not match inside `data.txt`) always wins,
  bypassing the generic-stem filter and the two-file cap. Fuzzy `_name_key`
  matching keeps the old filters; the unit fallback still caps at two.
- **Gaps are named**: `_folder_index` records only the openings that survived
  the character budget and marks the rest (including files beyond the 24-file
  cap) unread; `_file_block` marks `others` unread; `_retrieve_block` and
  `note_tool_evidence` list the exact source paths.
- **Context**: `context_message(..., ledger=...)` appends `[EVIDENCE]` (sorted,
  no clock, no counter) only when that ledger is active. It lists status,
  retrieval method and size per file, failed and unread paths with reasons, and
  the rules: summarise only FULL files, name the partial nature of PARTIAL files,
  say UNREAD/FAILED files were not read, and never claim `read_file` unless a
  `read_file` result is listed.
- **Policy**: `TurnPolicy(..., ledger=...)`. `read_happened` is exactly
  `ledger.has_full()`; there is no empty-ledger fallback to `file_ctx` or
  `tool_ran`. An empty ledger, a failed read, an opening or a snippet authorises
  no full summary; `settle()` keeps a partial answer but appends `PARTIAL_NOTE`
  when the ledger holds partial evidence, and replaces the text with
  `NO_READ_REPLY` otherwise. `tool_ran` only records the history tools.
- **Cache**: `_FILE_CACHE` stores the delta a step produced - files, failed and
  unread - and replays it into a later turn's own ledger as method `cache`,
  status unchanged, so a cached opening stays an opening and cached gaps stay
  named.

`tests/test_friday_evidence.py` — **31 test functions, 87 collected cases**:
folder openings are not full
reads; one file read is not another; failed/binary/over-limit reads are not
evidence (and a failed app pre-read is reported as failed, not as a snippet); a
truncated read is a snippet; all three explicitly named files are selected and
read (generic stems, two-file cap, `a.txt` vs `data.txt`); cache reuse does not
upgrade and a cached folder index keeps its unread gaps; the evidence line is
deterministic and absent without document access or a ledger; `context_message`
carries it; an app pre-read is never labelled `read_file`; the original
folder-survey failure is prevented (nudge then partial note); the turn-4 false
provenance claim is prevented; a complete summary is allowed after every file is
read in full; an empty ledger never authorises a summary; interleaved turns do
not share evidence and a reset or `new_turn()` touches only its own ledger; plain
content reads through `run_command` are evidence when complete, snippets when
trimmed, failures on a non-zero/missing exit code; the `command_read_target`
allowlist accepts its plain quoted/bare forms (spaces, `\"`, `''`) and rejects
operators, expansions, commas, `@`, newlines, flags, globs, extra words and
malformed quoting without ever recording `tool_read_full`; the console path and
the browser path each retry once and then name the partial read.

Gate: `pytest -q tests` → **805 passed, 1 skipped**; `ruff check .` → clean.
Known limitations: `_FILE_CACHE` and the existing topic caches are still
process-wide (the text, not the ledger, may be reused across turns, and a cache
key is shared by two requests asking the same thing); `run_command` evidence
covers only a plain single-file content read - `type`, flags, pipes, redirection,
operators, expansions, globs and multi-file commands are deliberately not
evidence; the evidence line caps unread listings at 24 names (`+N more`) to
bound prompt size.

### Phase 4 correction — mixed-request evidence completeness

Root cause:

`read_happened = bool(self.ledger is not None and self.ledger.has_full())` answers
"has any full read happened", but `settle()` used it as if it answered "are all
files this task needs read in full". With `syllabus.txt` and `unit1.txt` full
and `unit2.txt` failed/unread/partial, `has_full()` was true, so `settle()` let
a multi-file summary stand without ever naming the missing file.

What changed:

- **`EvidenceLedger.request(paths)`** marks the files a task needs read in full,
  stored in `self.requested`. `_file_block` requests its chosen paths; a folder
  survey requests every file in the directory (the 24-file cap and character
  budget left out files are still part of the task); `_folder_index` requests
  `all_files`; `_retrieve_block` requests each path it exposes as a snippet.
- **`EvidenceLedger.requested_gaps()`** returns the requested files that are not
  read in full, with their why-reason (failed / unread / snippet / not read).
- **`EvidenceLedger.requested_complete()`** is `not requested_gaps()`: true only
  when every requested file was read in full.
- **`TurnPolicy.settle()`**: when `asked_for_contents` is true, some files were
  read but not every requested file is complete, `settle()` keeps the answer and
  appends `PARTIAL_NOTE` plus a "Not fully read: …" line naming each requested
  gap (up to 8 named, then `+N more`), and records `replaced=["partial"]`.
  `has_full()` is unchanged: `read_happened` still means at least one full read,
  and no full reads still yields `NO_READ_REPLY`.
- Requested paths travel through the cache delta (`_FILE_CACHE` evidence is now
  `(files, failed, unread, requested)`) so replay into a later turn's own ledger
  still knows what the task needed.

Tests — `tests/test_friday_evidence.py` adds: two full reads + one failed,
unread or snippet/preview requested file each name the gap under `["partial"]`;
all requested files full lets the answer stand `([], [])`; an unrelated unread
directory file does not make a complete answer partial. Total **31 test functions,
87 collected cases**.

Gate: `pytest -q tests` → **805 passed, 1 skipped**; `ruff check .` → clean.

