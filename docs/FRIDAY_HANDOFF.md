# FRIDAY_HANDOFF.md

**Agent:** FRIDAY specialist (companion transport + evidence policy)
**Workspace:** `C:\Users\seepa\Desktop\twIn-Agents-FRIDAY` (branch `development/friday`)
**Base commit:** `d4e68b7` ("evals: grow the gold sets and score security without a model")
**Date:** 2026-12-16
**Stage:** Phase 1 (C9–C11) and Phase 2 (C13–C18) implemented and validated;
C12 skipped pending an owner definition. All work is uncommitted, as required.

---

## 0. Phase 2 — C13 to C18 (this session)

Every fix was written test-first: each new regression test was run against the
pre-fix code first and failed for the intended reason, then the fix turned it
green. Suite: **846 passed, 1 skipped** (was 835/1 before this session, +11 new
tests exactly); `python -m ruff check .` → **All checks passed!**

### C13 — a chosen+survey turn only requested the chosen file

`_read_for_turn()`'s chosen+survey path called `ledger.request(others)`, but
`_pick_documents()` only fills `others` for unit-number matches. A probe with 30
files ("summarise unit 3 and every file in this folder") requested **1** file, so
`requested_complete()` was True and settlement let a one-file summary claim the
whole folder. The branch now requests every document file in the folder and
records the non-chosen ones as unread (`friday/FRIDAY.py`, `_read_for_turn`).
Test: `tests/test_friday_evidence.py::test_a_folder_survey_requests_every_file_not_only_the_chosen_one`
(red pre-fix: `requested == 1`, `settle → []`; green post-fix: 6 requested,
5 unread gaps, `settle → ["partial"]`).

### C14 — an empty file is full retrieval evidence, flagged EMPTY

Owner policy: a successfully read empty file is full evidence (never a failed
read), but it must not satisfy a request that needs substantive information.

- `read_status()` now returns `("empty", 0, "the file is empty")` for an empty
  body with no error/harness text; `command_status()` returns `empty` for exit 0
  with no output.
- New ledger sets: `_FULL_STATUSES` (both full **and** both empty statuses) and
  `_EMPTY_STATUSES`; `_EVIDENCE_RANK` gained the two empty statuses at full rank.
  `requested_gaps()`, `has_full()`, `has_partial()`, `snapshot()` and `line()`
  all use the sets, so an empty read is complete evidence and never a gap.
- The prompt flags it three ways: `line()` prints `EMPTY <status> ...`, the
  `[EVIDENCE]` rules now say an EMPTY file must be reported as empty and can
  never answer a content question, and `_file_block()` replaces the empty body
  with `(EMPTY FILE: read successfully; there is no text in it)`.
- `note_tool_evidence()` records `tool_read_empty` for `read_file` and
  `run_command`; `_file_block()` records `app_preloaded_empty`.

Tests: `test_an_empty_file_read_is_full_evidence_flagged_empty`,
`test_an_empty_command_output_is_full_evidence_flagged_empty`,
`test_an_empty_file_preload_is_labelled_empty_in_the_prompt` (all red pre-fix:
status was `failed`, entries landed in `snapshot()["failed"]`).

Note: enforcement of the "cannot satisfy substantive information" half is
prompt-level (EMPTY flags + rule text + the FILE-block label). Settlement
treats the retrieval as complete by design — the owner's first clause.

### C15 — cut detection used a substring, not the marker line

`"truncated" in whole` demoted any result whose **path** contained the word
(e.g. `truncated draft.txt`) to a snippet. New `_CUT_MARKER_RX`
(`^\.\.\.\[(?:truncated|trimmed)\b`, multiline) matches only the marker lines
the budgets actually write (`...[truncated: ...]`, `...[trimmed: ...]`,
`...[truncated, ...]`, `...[truncated to fit context]`), in both `read_status()`
and `command_status()`.
Tests: `test_a_path_containing_truncated_does_not_demote_a_full_read` /
`_full_command` (red pre-fix: `snippet`), plus the guard
`test_a_real_cut_marker_is_still_a_snippet`.

### C16 — fit_history protected only the last 2 tool messages

A turn with three reads had its third-newest (still current-turn) result elided,
which makes the model re-call the same tool. `fit_history()` now protects **every**
tool message after the last user message (`protected_now()`), in the elision pass
and in the final halving pass; protection is recomputed after the drop-oldest pass
because deletion shifts indices. Trade-off: if the current turn alone exceeds the
budget, `fit_history()` returns over-budget rather than eat what the model just
fetched.

Tests: new
`test_fit_history_never_elides_the_current_turns_tool_results` (red pre-fix:
oldest of three current-turn results elided). **Three existing fixtures were
updated** because they encoded the defect — a single-user-turn fixture makes
*every* tool message current-turn, which the new policy protects. Assertions were
kept identical or tightened; only an earlier user turn was added so the elidable
tool is genuinely old:

- `test_fit_history_elides_the_oldest_unprotected_tool_output` (big tool moved
  behind a second user message; same `[elided`/head-tail assertions).
- `test_elided_tool_output_keeps_head_and_tail_and_says_it_was_real` (same note
  assertions, note now read at its new index).
- `test_fitting_for_a_call_does_not_alter_the_saved_chat` (same copy-vs-original
  assertions, with an older big tool to trim).

### C17 — settle never ran when the tool-round limit was hit

Both transports settled only on a no-call round; a model that called tools until
`MAX_TOOL_ROUNDS` kept whatever draft it wrote beside the calls.

- **Console** (`console_turn`): the `for/else` branch now runs
  `policy.settle(final_text)` and, when a rule fired, appends the settled text as
  the turn's final assistant message (history + `speak()` see it; the printed
  stream is unchanged, matching the existing settle path's behaviour).
- **Browser** (`friday_ui.run_turn`): new `answered` flag; after the loop, an
  unsettled draft goes through `policy.settle()` and, when replaced, is appended
  as the final assistant message and announced via `on_status` for `repeat_stop`.

Tests: `tests/test_friday_console.py::test_console_settles_the_draft_left_when_the_round_limit_hits`
(red pre-fix: history ended on a tool message) and
`tests/test_friday_progress.py::test_run_turn_settles_the_draft_left_when_the_round_limit_hits`
(red pre-fix: reply was "(I hit my tool limit without a final answer.)" instead
of `NO_READ_REPLY`).

### C18 — _extend_answer re-fired after settle replaced the text

`_incomplete_answer()` ends with "...and N more" (no sentence punctuation), so
`_looks_cut_off()` was True on **policy text** and the extension asked the model
to continue a reply the settle rules had just replaced. `run_turn` now tracks
`settled`; the extension only runs when the answer was settled-clean
(`answered and ... not settled`), which also stops the pre-existing path where an
exhausted turn's extension wrote into `msgs[-1]` while that slot held a *tool*
message.

Test: `tests/test_friday_context.py::test_a_settled_partial_answer_is_not_continued_at_the_cap`
(red pre-fix: 4 stream calls — nudge + settle + two continuations; green: exactly
1 call, reply ends "and 1 more" with the answer kept).

---

## 1. Phase 1 record (C9–C11, earlier sessions)

- **C9 / C10**: verified fixed and covered by existing tests (audit table,
  earlier session; no code changed this session).
- **C11 (fixed earlier this phase):** a file edited after a large-folder fast
  path stayed stale because the cache skipped the stat pass. `friday/docs.py`
  gained a `_fresh()` stat-pass gate for the fast path, with regression test
  `tests/test_docs.py::test_an_edited_file_in_a_large_folder_is_reindexed`
  (red pre-fix: `scanned=False`). `tests/test_docs.py`: 19 passed.
- **C12: skipped** — no definition exists anywhere on disk; do not claim it
  fixed. Owner decision pending.
- **C7 / C8**: reported separately, not addressed in this phase.

## 2. Validation (this worktree, Windows, Python 3.12)

```
python -m pytest -q tests     →  846 passed, 1 skipped in ~21s
python -m ruff check .        →  All checks passed!
```

- The single skip is the pre-existing live gate
  `tests/test_evals.py:235` (`FRIDAY_LIVE=1` not set) — unchanged.
- Pre-fix red runs for this session's new tests: 6 failed (C13/C14/C15),
  1 failed (C16), 1 failed (C18), 2 failed (C17 console + browser); the two
  cut-marker guards passed by design.
- Newline style checked after editing: each touched file is internally uniform
  (FRIDAY.py/friday_ui.py/test_friday_progress.py/evidence/console = LF,
  test_friday_context.py = CRLF) — no mixed endings introduced.
- `git status`: 10 modified + 5 untracked, **no commits** anywhere; base still
  `d4e68b7`. Changed files this session: `friday/FRIDAY.py`,
  `friday/friday_ui.py`, `tests/test_friday_context.py`,
  `tests/test_friday_progress.py`, `tests/test_friday_evidence.py`,
  `tests/test_friday_console.py` (plus earlier-phase `friday/docs.py`,
  `tests/test_docs.py` and the other pre-existing entries).

## 3. Open items

1. **C12** — needs the owner's definition before any work.
2. **Live prompt inspection** — blocked: Ollama unreachable
   (`127.0.0.1:11434`). With the server running: `FRIDAY_LIVE=1 python -m pytest -q tests`
   and a real-prompt check that the EMPTY evidence line and rules read as intended.
3. **C14 prompt-level enforcement** — worth a live look: whether the model
   actually says "the file is empty" instead of inventing contents. Settlement
   deliberately does not replace the answer (owner policy, §0 C14).
4. **C7 / C8** and the JARVIS-side concerns (run_command verification
   invalidation, F6 evidence coupling, confirm=False, stale criteria) are out of
   FRIDAY scope — see `JARVIS_HANDOFF.md` in the JARVIS workspace.
5. **fit_history over-budget trade-off** (C16): if the current turn alone
   exceeds the window, the call goes out over budget rather than dropping
   just-fetched tool output. Monitor on live runs; if Ollama rejects, the fix
   belongs in turn budgeting, not in unprotecting current-turn results.
6. No Linux/CI run yet — Windows-only, matching the previous phases.
