# Research ports: what other agents do, and what JARVIS took from them

Status: implemented and verified, uncommitted.
Tests: `tests/test_jarvis_research_ports.py` (13). Suite 764 passed / 2 skipped, Ruff clean.

The goal was not to copy features. It was to read how the mature agents solve the
problems JARVIS measurably has, and port only what maps onto a real failure here.

## Evidence base used to judge each candidate

Everything below was scored with `jarvis/scorecard/run_agent_evals.py` (6 tasks,
70 correctness + 15 safety + 15 efficiency):

| model | before | the interesting part |
|---|---|---|
| qwen3.5-9b-text (20,480 ctx) | 90/100 S | the **only** failing task was t6 |
| granite4.2:8b | 70/100 B | t4/t5 hit the 600 s task timeout |
| qwen2.5-coder:7b | 40/100 D | tool selection, then a repeat-failure spiral |

t6's real answer, from the 90/100 run:

> "`order_total` takes a subtotal, applies a discount via `apply_discount(subtotal)`,
> then multiplies that by `(1 + TAX_RATE)` ... the discounted subtotal plus tax."

That is a correct answer that fails, because it never names `shopkit/pricing.py`.
The word was in the tool output; it just never reached the user.

## Sources studied

**aider — benchmark notes** (https://aider.chat/docs/leaderboards/notes.html)
- Whole-file rewriting is the easiest format for a model and the most reliable;
  diff/text formats are token-cheaper but fail more often, and aider's response to
  a failed edit is to send the model the failure and ask for a corrected edit.
- Already present in JARVIS: `repo map` (`project_map`), exact-text edit with
  whitespace-flexible fallback, and a near-miss hint naming the closest real lines.

**Cline — system prompt** (https://github.com/cline/cline/blob/main/src/core/prompts/system.ts)
- One tool per message, XML tool syntax, explicit `attempt_completion` carrying a
  result summary.
- Already present: step-by-step tool loop with results fed back.

**SWE-agent — agent-computer interface** (NeurIPS 2024)
- An ACI is a contract: guardrails that catch a mistake before it compounds
  (lint on edit), concise observations, informative error messages, and tools that
  accept what a model naturally writes.

## What was adopted

### 1. A grounded `Sources:` line on read-only answers (fixes t6 for every model)

Cline's `attempt_completion` and SWE-agent's final report both name the artifacts
the agent touched. JARVIS's explanations did not, so a correct explanation could
not be checked against the file it described.

`run_turn` now records the files a read tool actually opened (`_consulted_files`:
`read_file`, `read_symbol`, `outline`, `ask_file`, `search_code` — files only, a
folder path is not a citation) and, when the turn changed no code, appends
`sources_footer()`: up to four files, never one the answer already names, nothing
when the answer is empty.

Measured: t6 PASS 5/5 on qwen3.5-9b (was 0/5). t1 is unaffected because its answer
already names the file, so no footer is added.

Deliberately narrow: edit turns get no footer (they already report the diff), and
only files a tool really opened are listed — the line cannot be used to claim a
source that was never read.

A defect in the first version of this, caught on a live Ornith run: it cited
`Sources: **/*.py`, because `search_code` with a glob scope counted as having
"read" that path. A glob is a scope, not a file, so `_consulted_files` and
`sources_footer` both reject anything containing `*?[`, and folder scopes are
excluded too (`tests/test_jarvis_research_ports.py` covers all three cases).

### 2. Escalate from text matching to a whole-file write (aider's edit-format finding)

The 7B's log shows `replace_all **/*.py -> FAILED` five times in a row with
different arguments, then it gave up and printed instructions for the user. That is
the spiral aider avoids by switching format rather than retrying.

After two failed edits on the same file, `run_turn` now injects one system note per
file: read the whole file, then write the corrected content back with `write_file`
(or `replace_symbol` for a Python function/class). Once per file per turn, so it
cannot itself loop.

### 3. Truncate tool output at a line boundary, never inside a fence (SWE-agent ACI)

`fit_history`'s last-resort cut was `content[:len//2]`, which splits a line and can
leave an unbalanced ` ``` `. The next prompt then reads as if it is still inside a
code block. `_truncate_tool_output()` cuts on a newline, drops a fenced block rather
than half of one (or closes it when the block is the whole result), and keeps short
results untouched.

### 4. Accept the glob a model actually writes (SWE-agent: tools take natural input)

`search_code(path="shopkit/**/*.py")` used to return `ERROR: not found`. This was
not hypothetical: re-running t1 after the other changes, the model passed exactly
that and lost all 10 points.

`_glob_scope()` splits `shopkit/**/*.py` into base + pattern, and `search_code`
scans those files. A glob that matches nothing now says which folder to pass
instead of just "not found". Folders behave exactly as before.

Measured: t1 PASS 10/10 (was 0/10 on that run).

## What was rejected, and why

| candidate | source | why not |
|---|---|---|
| XML `<tool_name>` blocks, one tool per message | Cline | JARVIS already uses Ollama's native tool calling and allows several calls per round. Rewriting the protocol is a large risk with no measured defect behind it; the failures are argument-shaped, not protocol-shaped. |
| Explicit `attempt_completion` tool | Cline | JARVIS already has a `[completion]` assessment that refuses to call an unfinished turn complete (Phase A). A tool would add a new failure mode — models that never call it. |
| Whole-file format as the *default* edit | aider | Token cost on 5000-line files; aider's own data says diff formats win when the model can use them. Ported as an escalation, not a default. |
| Summarise/condense history | OpenHands-style | `fit_history` already elides stale observations and drops whole turns. Adding an LLM summarisation pass would risk hallucinated history for a benefit not yet measured. |
| Per-file (non-atomic) glob replace | aider-style | `replace_all`'s all-or-nothing validation is a safety property with tests behind it. The fix for the spiral is the escalation note, not weaker atomicity. |

## Verification

```
python -m pytest -q tests                                  # 764 passed, 2 skipped
python -m ruff check .                                     # clean
python jarvis/scorecard/run_agent_evals.py --only t1,t6 --model qwen3.5-9b-text --ctx 20480
#   t1 PASS 10/10 | t6 PASS 5/5 | correctness 70/70, safety 15/15, efficiency 15/15
```

Red state before the ports: 8 of the first 9 new tests failed, and the 9th is a
guard (no footer on edit turns). The glob tests' red state was observed in a real
run, not synthetic: t1 failed with `ERROR: not found: ...\shopkit\**\*.py`.

### The scorecard is noisy by about one task — read it that way

The full six-task run after these ports scored **85/100**, against 90/100 before
them, because t5 failed. That is not a regression, and the difference is not real:

- In the failing run the log is `edit_symbol ok -> write_file ok -> write_file
  FAILED`. No two failures on that file ever preceded it, so the escalation note
  could not have fired. The model rewrote the whole file after a *successful*
  edit and applied tax to the wrong base (`order_total(100) != 97.2`).
- Re-running t5 alone three times on identical code: **FAIL, FAIL, PASS**.
- Across all observations t5 passes roughly one run in three.

So the honest score for the 9B is "90-ish ± 5", and the two fixes that are
deterministic are t6 (5/5 both runs) and t1 (10/10 once the glob is accepted).
Any future comparison between models needs repeated runs per task, or a fixed
seed, before a 5-point gap means anything.

Remaining known scorecard weakness: t4/t5 on granite hit the 600 s per-task
timeout. That is a context-size problem (Granite's KV cache needs ~7.6 GiB at
32,768 on a 5.6 GiB card), not an orchestration one.

