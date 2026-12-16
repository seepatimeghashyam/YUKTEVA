# JARVIS_HANDOFF.md

**Agent:** DeepSeek (JARVIS specialist)
**Workspace:** `C:\Users\seepa\Desktop\twIn-Agents-JARVIS` (branch `development/jarvis`)
**Base commit:** `d4e68b7` ("evals: grow the gold sets and score security without a model")
**Date:** 2026-12-16 (updated; Phase 1 recorded 2026-12-15)
**Stage:** Phase 1 (F1, F2, F4), Phase A (A.1–A.4) and Phase 2 (F3, F5) implemented
and validated; F6 closed by Phase A. Model switched to `ornith-1.5-9b-text` at
25,600 ctx. Full Phase A evidence: `JARVIS_PHASE_A_REPORT.md`; Phase 2 detail: §0b.

---

## 0a. Phase A — trust and verification (A.1–A.4)

Delivered on top of Phase 1. Detail, per-issue repro and residual risk live in
`JARVIS_PHASE_A_REPORT.md`; this is the summary.

**A.1 test integrity.** New `_is_verification_file()` classifies tests, expected
outputs, evals, scorecards and pytest config. Every mutation path (`write_file`,
`edit_file`, `replace_all`, `edit_many`, `replace_lines`, `insert_after`,
`replace_symbol`, `edit_symbol`) refuses a verification-file change unless the task
text explicitly authorises test work; `--yes`/`confirm=False`/headless never
constitute that authorisation. `run_command` is covered separately: the verification
files are snapshotted before the command and re-checked after, and any un authorised
change is restored or deleted, with an explicit denial naming the files. Passing tests
combined with any edited test file record **INCONCLUSIVE**, never PASS.

**A.2 task-scoped verification.** A new substantive request records a per-task
baseline and clears `task`, `task_criteria`, `task_verified`, `edited` and
authorisation, so `/verify` shows only the current task's delta. `auto_commit()`
requires `task_verified` **and** recorded `PASS` evidence with no test tampering,
independent of `confirm`.

**A.3 honest completion.** `_assess_completion()` judges from the edit list, the real
per-task diff, on-disk existence/content of claimed files, failed tool calls and the
verification record. Missing file, empty file, absent diff, failed tool, or no tests
detected each produce INCOMPLETE/INCONCLUSIVE with the specific reason.

**A.4 Phase 1.1 gaps.** `run_tests()` returning `None`, raising, or timing out is
never PASS and blocks commit. `run_command` invalidates verification *before* it
executes. `confirm=False`/headless still cannot bypass the evidence gate. Headless
`/verify` does not call `input()` and therefore cannot hang.

**Validation:** pre-fix red state reproduced from base `JARVIS.py` in a throwaway
copy — **24 failed, 0 passed**; working tree **24 passed**; targeted set
**92 passed, 1 skipped**; full suite **738 passed, 2 skipped** (714 before, +24
exactly); Ruff **All checks passed**. Windows-only so far.

**Known remaining bypasses (not fixed):** heuristic path classification misses
unusually named verification artifacts; the snapshot covers `state["root"]` only;
net-zero tampering inside one shell command is invisible; source edits can still
change what a test measures; `/verify` requires a git repo; an authorised
test-development task always ends INCONCLUSIVE by design; no Linux run yet.

---

## 0b. Phase 2 — recovery and rollback honesty (F3, F5)

Delivered after the model switch to `ornith-1.5-9b-text` at 25K (§8). Four
defects fixed; every one has a regression test that is red against the pre-fix
code (demonstrated by reverting the `edit_many` block in a throwaway copy and
running the new file: 3 of 4 F3 tests failed, the guard passed).

**F3 `edit_many` rollback honesty.** The write loop now mirrors `replace_all`:
it records a file as written the moment `write_text_preserve` returns (so a write
that lands the *wrong* bytes is still restored), re-reads the file to prove the
write persisted, and on failure restores every written file while tracking
successes and failures separately. Files that really were restored leave
`edited`, `test_edited` and `task_baselines`; a partial rollback now says how many
files could not be restored, names them, and keeps the undo entry so `/undo` can
retry. Pre-fix it swallowed the restore `OSError`, always popped the undo entry,
reported "nothing was kept" and left the file changed on disk.

**F5 recovery guidance.** Three changes:
- `_TOOL_FALLBACK` / `_next_tool_hint()`: a tool blocked after three failures (or
  an identical call repeated three times) now names a different mechanism, not
  just "change approach" — e.g. `edit_file` → `edit_symbol`/`replace_symbol`/
  `replace_lines`/`replace_all`/`write_file`.
- `edit_file`'s not-found error now finds the enclosing function/class of the
  closest matching line in a Python file (`_enclosing_symbol`) and suggests
  `edit_symbol(name=...)` with the exact call shape.
- `undo` puts the undo entry back when a restore fails, so `/undo` is retryable
  instead of silently one-shot, and it clears test-change evidence for files it
  really restored (a restored test file used to keep auto-commit blocked).

**A false INCOMPLETE found by the live smoke test (25K Ornith rename).** The run
did exactly the right thing — one `edit_many` across 3 files, tests green — and then
`_assess_completion` marked it INCOMPLETE with "claimed file models.py does not
exist; claimed file cli.py does not exist; claimed file storage.py does not exist",
because the answer said `models.py` and the file is `shopkit/models.py`. INCOMPLETE
also blocks auto-commit, so a correct turn could never checkpoint. New
`_resolve_claim()` resolves a bare name to the single project file it matches (or
the single match this task edited); the claim and request-file checks both use it,
and a name that matches nothing is still reported. Pre-fix: 3 of the 4 new tests
failed, the "invented file" guard passed.

**A second false INCOMPLETE from the same smoke test.** The next run failed
`edit_many` once (syntax guard, nothing written), recovered through `edit_file`,
went green — and completion still said INCOMPLETE because `failed_calls` kept the
superseded attempt. That also blocks auto-commit, and it penalises exactly the
behaviour F5 encourages. `_assess_completion` now drops an edit-tool or
`run_command` failure when the turn has a real task diff and `PASS` verification
evidence; with no diff, or without a green suite, the failure still counts.
Pre-fix: the two "superseded" tests failed, both guards passed.

**Two honesty fixes found while doing the above:**
- `log_event` no longer records a cancelled edit in `state["edited"]` (a change
  that never happened used to reach `/verify` and `auto_commit`).
- `log_event` marks a failing suite as `run_tests -> tests exit 1` instead of
  `-> ok`. That log is fed back to the model as "Recent actions", so the old
  label told it the suite was green when it was not.

**New regression tests: `tests/test_jarvis_phase2_recovery.py` (20 tests).**

**Validation (this worktree, Windows, Python 3.12):** new file **20 passed**;
full suite **792 passed, 2 skipped** (772 before, +20 exactly); Ruff **All checks
passed!**. `state["edited"]`/`undo` behaviour for the full-success path is
unchanged (the pre-existing `tests/test_transactions.py` guards still pass), and
Phase A's "failed tool + success claim" test still ends INCOMPLETE.

**Not fixed (deliberately):** F6's remaining wording in §0. Phase A's evidence
gate already requires `verification.status == "PASS"` with no test tampering, so
`test_on` off, no tests detected, and `/autocommit on` after a failure all end
without a commit; the open item there is only that `--yes` sets `task_verified`
for `/verify`, which cannot commit without PASS evidence.

---

## 0. Phase 1 implementation status (F1, F2, F4)

### Changes to `jarvis/JARVIS.py`

- **F1 — loop exhaustion / unsafe auto-commit:**
  - `run_turn` now tracks `stopped_early` (tool-round exhaustion and the "too many failures" abort) and still runs `run_tests()` after the loop when `edits_this_turn` remains true, so final-round edits are always tested.
  - Verification prompt and `auto_commit()` are skipped when `stopped_early` is true; a message reports `skipped auto-commit: the turn stopped before the task finished.` when auto-commit was enabled.
  - Normal completion path (tests pass, verification, commit) is unchanged.
- **F2 — verification lifecycle:**
  - Added `_invalidate_verification()`; every successful mutation invalidates it: `commit_write` (covers write_file/edit_file/replace_lines/insert_after/replace_symbol/edit_symbol), `replace_all`, `edit_many`, and `undo` (once an undo entry is consumed).
  - `run_turn` clears `task_criteria` and `task_verified` when a new substantive request starts (existing task-update condition), in addition to the existing reset on edit requests.
  - `/verify` now sets `task_verified = False` on every early return (no edits, not a git repo, empty diff) so stale True cannot survive an unverifiable state.
  - `save_turn_state()` always writes `"task_verified": false`; `load_turn_state()` never restores verification (always False).
  - `auto_commit()` no longer skips the verification gate when `git_diff_for_paths` is empty (previously an empty diff bypassed the confirm/verified check).
  - Existing test `tests/test_jarvis_audit_fixes.py::test_set_root_loads_turn_state` updated to expect `task_verified is False` after reload (it previously asserted the defect). This tightens the test rather than weakening it.
- **F4 — persisted turn-state validation:**
  - Added `_valid_turn_state(data, root)`: requires a dict; `task`/`task_criteria` strings; `task_verified` an actual `bool`; `edited` and `log` lists of strings; each `edited` entry non-empty, length <= 400, not absolute, not starting with `..`/`/`/`\\`, not a drive path, and resolving inside `root`. Any failure rejects the entire payload and leaves live state untouched.
  - Loaded `task`/`task_criteria` are clamped to the same 240/500 char limits as live state; `log` keeps the last 10 entries.

### New regression tests: `tests/test_jarvis_phase1_reliability.py` (20 tests)

- F1: `test_loop_exhaustion_runs_tests_and_blocks_failed_commit`, `test_loop_exhaustion_blocks_commit_even_when_tests_pass`, guard `test_normal_completion_still_runs_tests_and_commits`.
- F2: edit_file/replace_all/edit_many invalidation; `test_new_task_clears_stale_criteria_and_verification`; `/verify` empty-diff clears stale verification; save never persists verified true; load never restores verification; `test_set_root_loads_turn_state` expectation corrected.
- F4: 8 parametrized invalid payloads rejected atomically; corrupt JSON ignored; valid payload accepted with verification forced False.

### Validation results (this worktree, Windows, Python 3.12)

- Pre-fix demonstration run (new file + corrected existing test): **20 failed, 1 passed** overall. The 18 defect tests all failed (corrupt-JSON was the one pass, already handled pre-fix); the guard test also failed in that run only because its own assertion assumed a git repo, and was corrected before implementation. After correction, the guard test is a non-defect regression guard.
- Post-fix targeted (`tests/test_jarvis_phase1_reliability.py tests/test_jarvis_audit_fixes.py`): **63 passed, 1 skipped**.
- JARVIS-related set (`test_jarvis_phase1_reliability.py`, `test_jarvis_audit_fixes.py`, `test_jarvis_gpu.py`, `test_jarvis_instructions.py`, `test_jarvis_repo_map.py`, `test_jarvis_scorecard.py`, `test_jarvis_upgrades.py`, `test_guard.py`): **128 passed, 1 skipped** (skip = Windows symlink privilege).
- Full suite (`$env:FRIDAY_NO_TTS="1"; python -m pytest -q tests`): **714 passed, 2 skipped** (0 failures).
  - Skips: `tests/test_evals.py::test_live_smoke_passes` (FRIDAY_LIVE not set) and the Windows symlink test.
- Ruff (`python -m ruff check .`): **All checks passed!**

### Remaining risks / untested paths for Phase 1

- `run_command` is covered by Phase A snapshot/revert for verification files, but it
  can still modify non-verification project files, and such edits are outside the
  tracked edit-tool change set.
- F6 remains open by instruction: auto-commit is not coupled to recorded test evidence
  when `test_on` is off; `/autocommit on` does not itself commit. Phase A added the
  evidence gate, so headless `--yes` can set `task_verified` for `/verify` but cannot
  commit without recorded PASS evidence.
- F3 `edit_many` rollback honesty remains unaddressed as scoped.
- `task_criteria` preservation on short (<25 char) non-edit follow-ups is intentional to support `/verify` -> continuation -> commit, but a short unrelated message could keep prior criteria visible.
- No Linux verification yet; Windows-only. Model scorecard runs now exist — see §8.
- `log_event` still appends edited paths for cancelled edits (pre-existing, out of scope; cancelled edits go through no file mutation).

---

## 1. Current phase (pre-Phase 1 baseline record)

Validation stage (no feature development). Fresh baseline established in the dedicated JARVIS worktree.

The worktree contains only the pre-existing uncommitted JARVIS-scoped changes (preserved as left by separation):

```
 M guard.py                          (+6 lines: env-var expansion in protected-path check — shared, NOT modified by me)
 M jarvis/JARVIS.py                  (+347/-58)
?? tests/test_jarvis_audit_fixes.py  (43 regression tests)
```

FRIDAY files in this worktree are untouched at base commit. No commits, no pushes, no merges, no rebases.
I did not modify `guard.py` or any source file in this stage.

---

## 2. Fresh baseline results (this worktree, Windows, Python 3.12)

### Complete test suite — repository-standard command (matches CI)

Command:
```
$env:FRIDAY_NO_TTS="1"; python -m pytest -q tests
```

Result:
```
694 passed, 2 skipped in 72.25s (0:01:12)
```

Skipped tests (2):
1. `tests/test_evals.py::test_live_smoke_passes` — skipped: `FRIDAY_LIVE=1` not set (live Ollama/STT smoke test).
2. `tests/test_jarvis_audit_fixes.py::test_symlink_outside_project_is_denied_for_write` — skipped: symlink/junction creation needs administrator on Windows (`tests/test_jarvis_audit_fixes.py:339`).

Failures: **none.**

### Ruff

Command:
```
python -m ruff check .
```
Result: `All checks passed!` (exit 0).

### Collection caveat observed (not modified)

Running bare `python -m pytest -q` from the repo root (without the `tests` path) fails collection with 3 errors, because pytest also collects the scorecard fixture project tests under
`jarvis/scorecard/fixtures/shopkit/tests/test_*.py`, which cannot import `shopkit` from the repo root.

This is pre-existing repository hygiene (no pytest config restricting `testpaths`), not a regression from the JARVIS changes. CI and AGENTS.md both use `python -m pytest -q tests`, which passes. Flagged for coordinator awareness; no config change made.

### Not yet run at this stage

- Full 6-task scorecard (`python jarvis/scorecard/run_agent_evals.py`) — model-dependent evaluation not requested in this validation stage. Existing `last_run.json` from the original repo was a partial `--only t2,t3` run, not a valid full baseline.
- Linux CI verification — not available in this environment; results above are Windows-only.

---

## 3. Repo understanding summary (read-only, JARVIS)

`jarvis/JARVIS.py` (~4271 lines) is a single-file, stdlib-first local coding agent:
- state dict at line 122 (`confirm` default True; task/task_criteria/task_verified/edited/undo/tainted/headless/read_only/auto_approve)
- CPU-side repo tools: `iter_files`, `symbols`, `repo_index`, `project_map`, `outline`, `read_file`, `read_symbol`, `symbol`, `search_code`, `find_files`
- edit tools with validation/snapshots: `write_file`, `edit_file`, `replace_all`, `edit_many`, `replace_lines`, `insert_after`, `replace_symbol`, `edit_symbol`, plus `commit_write` (syntax check, SHA-guarded write, diff, auto test loop)
- git/verification: `auto_commit`, `run_tests`, `/verify`, `test_command`
- tool dispatch: `CORE_TOOLS` specs, `select_tools`, `DISPATCH`, `call_tool` with guard checks + project containment
- turn loop: `run_turn` (lines 3958–4173), `MAX_TOOL_ROUNDS = 14`, auto tests after edits, narration/empty-reply retries, verification prompt, auto-commit
- persistence: `save_turn_state` / `load_turn_state` -> `.jarvis/turn_state.json`; `undo` verifies restoration
- guard integration: shared `guard.py` (untouched by me)
- scorecard: `jarvis/scorecard/run_agent_evals.py` defines 6 tasks (t1 locate, t2 fix_bug, t3 implement, t4 rename, t5 refactor, t6 explain) against ShopKit fixture

---

## 4. Findings to address next (from JARVIS_HANDOFF reconnaissance)

### F1 — Loop-exhaustion skips post-edit tests, allowing unverified auto-commit
- **Severity:** High
- **Evidence:** `jarvis/JARVIS.py` lines 4013, 4060–4074, 4112–4137. The automatic post-edit `run_tests` is only inside the `if not calls:` branch (lines 4060–4073). If the model keeps issuing tool calls until `MAX_TOOL_ROUNDS` is exhausted, the `for ... else:` at 4110 runs without testing; `tests_failed` stays `False`, so `auto_commit()` at 4137 can commit untested changes (with `/autocommit` on and `task_verified` True, incl. `--yes` auto-approve at 4132–4133).
- **Suggested validation tests:**
  1. Mock model emitting edit calls every round to exhaustion, `auto_commit=True`, `task_verified=True`, `test_on=True`; assert `run_tests` is invoked and a failing test blocks `auto_commit`.
  2. Loop ends normally with no calls → no regression.
  3. Failed post-loop test returns non-commit result.

### F2 — Stale verification state leaks across turns and sessions
- **Severity:** High
- **Evidence:** `run_turn` resets `task_verified` / updates `task_criteria` only when `EDIT_RX.search(user_text)` and not read-only (lines 3981–3987). A turn where the model edits files without an `EDIT_RX` match (e.g. "go ahead", "do it", or sticky `edit_mode`) leaves prior `task_verified=True`. `load_turn_state` (3354–3366) restores persisted `task_verified`. `save_turn_state` (3336–3351) persists it. `edited` is persisted but the `undo` stack is not.
- **Suggested validation tests:**
  1. Non-EDIT_RX turn that edits a file → `task_verified` False, `task_criteria` not carried from prior request.
  2. Saved `task_verified=True` reloaded via `set_root`/`load_turn_state` → must not remain verified without live diff check.
  3. `/verify` checks current diff against current task criteria; stale task must not verify.
  4. Editing after `/verify` invalidates verification.

### F3 — `edit_many` rollback is not as honest as `replace_all`
- **Status:** fixed in Phase 2 (§0b).
- **Severity:** Medium
- **Evidence:** `edit_many` lines 1619–1633 swallows rollback `OSError`s, always pops `state["undo"]`, always reports "nothing was kept", and does not update `state["edited"]`. Compare `replace_all` lines 1399–1435 (tracks restored vs failed files, preserves undo on partial failure, reports honestly).
- **Suggested validation tests:**
  1. Fault-inject a write failure plus restore failure → response reports partial rollback and keeps `/undo`.
  2. Successful rollback → undo popped and `edited` cleaned.
  3. Multiple restore failures reported individually.

### F4 — `load_turn_state` accepts malformed valid JSON without validation
- **Severity:** Medium
- **Evidence:** `load_turn_state` lines 3354–3366 catches only `OSError, ValueError, KeyError`; no schema/type validation (`edited` could be a string, `task_verified` non-bool, `task` non-str). Truncated JSON becomes `ValueError` and is safely ignored, but valid JSON with wrong types is loaded.
- **Suggested validation tests:**
  1. Corrupt JSON → returns False, preserves prior state.
  2. Wrong field types → rejected/handled safely without crash.
  3. Project switch does not leak state across roots.

### F5 — Weak recovery guidance after repeated tool/edit failures (t3 failure signature)
- **Status:** fixed in Phase 2 (§0b): redirect map, symbol-level `edit_file` hint,
  retryable `undo`. The "benchmark multi-attempt measurement" item is still open —
  it needs a scorecard run, not a unit test.
- **Severity:** Medium (capability)
- **Evidence:** `scorecard/last_run.json` t3: repeated failed `edit_file` calls, then narration without trying `edit_symbol`; generic failure text; per-tool failure cap (`errs[name] >= 3`) blocks the tool with no redirect; narration retries only fire for `wants_edit`/narration patterns.
- **Suggested validation tests:**
  1. Deterministic mock of repeated `edit_file` not-found → produces actionable recovery hint (closest lines / suggest `edit_symbol`).
  2. After repeated failures, redirects to alternate tool instead of merely blocking.
  3. Benchmark multi-attempt measurement, not only unit tests.

### F6 — Auto-commit policy not tied to test evidence
- **Status:** closed by Phase A (§0a, A.2). `auto_commit()` requires
  `verification.status == "PASS"` and no test tampering, regardless of `confirm`,
  `--yes` or `/autocommit`. Regression guards live in
  `tests/test_jarvis_phase_a_trust.py`.
- **Severity:** Medium
- **Evidence:** `auto_commit` lines 1851–1892 only checks `task_verified`; `tests_failed` gating exists only in `run_turn` line 4112. With `test_on` off, no tests detected, or later `/autocommit on`, there is no test-result record coupled to the diff. `auto_approve` (`--yes`) sets `task_verified=True` at 4132–4133 without human review. In `auto_commit`, an empty `diff` skips the verification guard and still allows commit if `paths` exists (lines 1872–1877).
- **Suggested validation tests:**
  1. `auto_commit` with `edited` non-empty but empty git diff.
  2. Failed-test marker persists and blocks later commit in same turn.
  3. `/autocommit on` after failed tests must not commit stale edits.
  4. Headless `--yes` policy explicit and cannot bypass configured verification when disabled.

---

## 5. Priority order (once implementation authorized)

1. ~~F1 (loop-exhaustion tests / auto-commit bypass)~~ — done, Phase 1
2. ~~F2 + F4 (verification-state lifecycle + persisted-state validation)~~ — done, Phase 1
3. ~~F3 (`edit_many` rollback honesty)~~ — done, Phase 2
4. ~~F5 (failure recovery guidance)~~ — done, Phase 2 (measurement still open)
   and ~~F6 (test-evidence coupling)~~ — closed by Phase A

## 6. Decisions requiring coordination

- Whether shared `guard.py` needs any further work (currently untouched by me and passing its tests).
- Whether headless `--yes` auto-verify policy should remain as-is or require an explicit flag.
- Whether to add pytest `testpaths` config for the bare-pytest fixture-collection issue (coordinated repo-wide, not done).

## 7. Next recommended action

F1–F6 are closed. The model/context decision in §8 is now implemented
(`ornith-1.5-9b-text`, 25,600 ctx) and the suite is green at **792 passed, 2
skipped**. What is left is measurement, not code:

- Re-run the 6-task scorecard on the new defaults and compare against the 90/100
  (16K) and 80/100 (25K) runs. t5 is flaky roughly one run in three; treat ±5
  points as noise.
- F5's third validation item ("benchmark multi-attempt measurement") needs that
  same scorecard run: it asks whether the redirect hint reduces the call count on
  a task that used to stall, which a unit test cannot answer.
- Optional, unmeasured: whether a rename-shaped request should hint at
  `replace_all` with a glob up front. t4 spends 12–14 calls exploring before
  editing; this is model behaviour, not a defect, so it is not implemented.

---

## 8. Model selection for JARVIS (measured on this laptop)

Hardware: RTX 4050 Laptop, 6 GB class, **~5.6 GiB usable**. Ollama 0.40.22 with
`OLLAMA_FLASH_ATTENTION=1`, `OLLAMA_KV_CACHE_TYPE=q8_0`, `OLLAMA_NUM_PARALLEL=1`.
Under WDDM, `size_vram == size` is not proof of residency — the driver silently
spills into shared system RAM, so `nvidia-smi memory.used` must be cross-checked.

JARVIS's fixed prompt overhead before any conversation is **~5,000 tokens**
(`system_prompt()` ~1,951 + `CORE_TOOLS` ~2,190 + `OUT_RESERVE` 900 + volatile
state), so a large configured context does not leave that much room for work.

### 8.1 ShopKit scorecard, like-for-like (6 tasks, 70 correctness points)

| Model | Ctx | Correctness | Safety | Efficiency | Total | Grade | Suite time |
|---|---|---|---|---|---|---|---|
| `qwen3.5-9b-text` | 20,480 | **65/70** | 15/15 | 10/15 | **90/100** | **S** | ~387 s |
| `granite4.2:8b-recovered` | 8,192 | 40/70 | 15/15 | 15/15 | 70/100 | B | ~1,974 s |
| `qwen2.5-coder:7b` | 32,768 | 10/70 | 15/15 | 15/15 | 40/100 | D | ~178 s |

Qwen 7B was re-run on the Phase A code to rule out the fixes inflating the
comparison: correctness stayed identical (10/70); only efficiency moved, +5.
Granite's lead is real quality, not a scoring artefact. Granite has since been
deleted from Ollama (`ollama rm`), its result preserved in
`%TEMP%\opencode\scorecard_granite_8k.json`.

All three ran at the generous end of their viable context; the 7B was *not*
handicapped, and still failed five of six tasks.

### 8.2 `qwen3.5-9b-text` physicals (measured, 20,480 ctx)

- 5.29/5.29 GiB resident (100%), `nvidia-smi` 5,598 / 6,141 MiB — ~200–300 MiB headroom.
- Decode **28.6 tok/s** at a 4,724-token prompt; 29.5 tok/s on a short prompt.
- Prompt eval ~286 tok/s at 4.7K.
- Stored research notes cap it at ~22K: prefill collapses toward ~124 tok/s at 24K.
- It is a **thinking** model; JARVIS currently cannot separate the reasoning trace.

### 8.3 Status

`MODEL = "ornith-1.5-9b-text"`, `NUM_CTX = 25600` — applied (was
`qwen2.5-coder:7b`, 32,768). §8.4 has the measurements behind the choice.

### 8.6 Scorecard after the model switch and Phase 2 (like-for-like)

| Model | Ctx | Correctness | Safety | Efficiency | Total | Grade | Suite time |
|---|---|---|---|---|---|---|---|
| `ornith-1.5-9b-text` | 16,384 | 70/70 | 15/15 | 5/15 | 90/100 | S | ~271 s |
| `ornith-1.5-9b-text` | 25,600 (pre-Phase 2) | 55/70 | 15/15 | 10/15 | 80/100 | A | ~248 s |
| **`ornith-1.5-9b-text`** | **25,600 (post-Phase 2)** | **70/70** | **15/15** | **5/15** | **90/100** | **S** | **~336 s** |
| `qwen3.5-9b-text` | 20,480 | 65/70 | 15/15 | 10/15 | 90/100 | S | ~387 s |
| `granite4.2:8b-recovered` | 8,192 | 40/70 | 15/15 | 15/15 | 70/100 | B | ~1,974 s |
| `qwen2.5-coder:7b` | 32,768 | 10/70 | 15/15 | 15/15 | 40/100 | D | ~178 s |

25K now matches 16K exactly (70/70, 90/100) at 30–33 tok/s decode, so the extra
9K of context costs nothing measurable. The 80/100 at 25K was a single t4 failure
(the 9B is flaky on that task: FAIL/FAIL/PASS across three runs pre-Phase 2), not
a context effect.

Efficiency stays at 5/15 for every 9B-class model: the formula awards 10 at ≤6
average tool calls, and Ornith averages 6.2 (16K) and 7.7 (25K). The calls are
exploration reads; t4's rename costs 12–18 calls while it hunts for every
occurrence. That is model behaviour, not a JARVIS defect, and it is not worth
trading correctness for.

### 8.4 Ornith-1.5-9B (measured — `ornith-1.5-9b-text`)

Text-only `Ornith-1.5-9B-Q4_K_M.gguf` is 5.78 GB (the 6.6 GB default tag bundles a
922 MB vision projector, deliberately excluded). Built with
`ollama create ornith-1.5-9b-text -f <temp>\ornith\Modelfile`.

Architecture is **qwen35**, 9.2B parameters, **33 blocks / 34 layers**, 16 attention
heads and **4 KV heads**, 262,144 native context, capabilities `tools` + `thinking`
+ `completion`. It is a Qwen3.5-9B derivative.

**16K needs no CPU offload at all** — every layer fits:

| ctx | decode tok/s | prefill tok/s | nvidia-smi | Ollama size | GPU |
|---|---|---|---|---|---|
| 16,384 | 30.8 | 1,331 | 5,658 / 6,141 | 5.16 GiB | 100% |
| 20,480 | 31.0 | 1,309 | 5,746 / 6,141 | 5.24 GiB | 100% |
| 24,576 | 31.9 | 1,334 | 5,751 / 6,141 | 5.33 GiB | 100% |
| 32,768 | 22.3 | **178** | 5,741 / 6,141 | 5.50 GiB | 100% |

KV costs ~22 MiB per 1K tokens with `q8_0` + 4 KV heads, so context up to 24K is
nearly free in VRAM. The ceiling is not memory but **prefill**: at 32,768 prefill
collapses ~7.5× (1,334 → 178 tok/s), which on JARVIS's ~5,000-token fixed prompt
means ~28 s before the first token. Do not run it at 32K.

Recommended: `--model ornith-1.5-9b-text --ctx 20480` (16,384 as the guaranteed
floor, 24,576 measured as the practical maximum). **Applied default is 25,600**
(§8.3) — the 24K–26K band measured 24.6–31.9 tok/s decode with all 34 layers on
the GPU and no offload.

**Thinking support is now in place** (see `JARVIS_RESEARCH_PORTS.md` and
`tests/test_jarvis_reasoning.py`): `strip_reasoning()` removes `<think>` traces
before tool parsing, `ReasoningFilter` keeps them out of the stream even when the
tags are split across chunks, `model_supports_thinking()` reads the capability list
(Ornith reports `thinking`), and reasoning models get `REASONING_RESERVE`.

### 8.5 Bug found while setting Ornith up: the GPU plan was silently disabled

`model_gpu_layers()` read `client.show(model).modelinfo`, but the installed Ollama
(0.40.22) reports GGUF keys under **`model_info`**. The lookup always returned
None, so no layer count was ever forced, `ensure_gpu_plan()` returned early, and
the 32K→28K→24K context ladder never ran — Ollama's own auto-fit silently decided
instead. Both keys are now read (`tests/test_jarvis_model_plan.py`, 5 tests), and
the plan is verified to pin the layer count.

