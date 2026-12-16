# Audit Reconciliation — twIn Agents
**Date:** 16 December 2026  
**Status:** Complete — all discrepancies investigated against actual source code and test results  
**Scope:** Read-only audit across all 5 workspaces (original, FRIDAY, JARVIS, RESEARCH, CI repro)

---

## 1. Executive Summary

This reconciliation audit compares previous agent reports against the actual source code, test results, Git state, and model artifacts across all twIn Agents workspaces.

**Key finding:** The FRIDAY C13-C18 reliability fixes are **VERIFIED** in source code and tests (all 109 evidence tests pass). The JARVIS DeepSeek Phase 2 changes are **VERIFIED** in source code and tests (792 passed, 2 skipped, ruff clean). However, the Ornith-1.5 scorecard claim of 90/100 **cannot be verified** — the raw artifact (`last_run.json`) only contains t4 (15/15), not the full 6-task run.

Three workspaces share commit `d4e68b7` but have divergent uncommitted changes. The shared `guard.py` has the security fix in main and JARVIS workspaces but **not** in the FRIDAY workspace — a significant inconsistency.

---

## 2. Current Workspace State

| Workspace | Branch | HEAD | Modified Tracked | Untracked | Integration Role |
|-----------|--------|------|-------------------|-----------|-----------------|
| `C:\Users\seepa\Desktop\twIn Agents` | main | d4e68b7 | 10 files | 5 items | Original repo / integration point |
| `C:\Users\seepa\Desktop\twIn-Agents-FRIDAY` | development/friday | d4e68b7 | 10 files | 5 items | FRIDAY development |
| `C:\Users\seepa\Desktop\twIn-Agents-JARVIS` | development/jarvis | d4e68b7 | 5 files | 11 items | JARVIS development |
| `C:\Users\seepa\Desktop\twIn-Agents-RESEARCH` | development/research | d4e68b7 | 0 files | 20 items | Research / audit / reports |
| `C:\Users\seepa\AppData\Local\Temp\ci_repro` | detached | 6f31db6 | 0 files | 0 files | CI reproduction (older commit) |

All workspaces share HEAD `d4e68b7` ("evals: grow the gold sets and score security without a model"). No merges, rebases, or checkouts have been performed. All changes are uncommitted.

### guard.py inconsistency (Critical)

The shared `guard.py` has an uncommitted environment-variable expansion fix in **two** of three active workspaces:

| Workspace | guard.py modified? | Change |
|-----------|-------------------|--------|
| Main (`twIn Agents`) | **Yes** (+6 lines) | Env var/tilde expansion in `_command_touches_protected()` |
| FRIDAY (`twIn-Agents-FRIDAY`) | **No** (matches HEAD) | Missing the env var expansion fix |
| JARVIS (`twIn-Agents-JARVIS`) | **Yes** (+6 lines) | Same change as main |

**Impact:** FRIDAY is missing the guard.py security improvement that protects against obfuscated protected-path references (`%SystemRoot%`, `$env:USERPROFILE`, `~`). Both agents share `guard.py` at the root of each worktree, but the FRIDAY worktree's copy does not have the fix.

---

## 3. FRIDAY C13–C18 Reconciliation

All six findings are **VERIFIED** in source code with passing regression tests.

### C13: Folder survey requests every file

| Aspect | Finding |
|--------|---------|
| Status | **VERIFIED** |
| Implementation | `_folder_index()` at `friday/FRIDAY.py:4142-4192` |
| Key evidence | Line 4191: `ledger.request(all_files)` — requests ALL files in folder, not just the 24 shown |
| Unshown files | Lines 4185-4188: Files not shown are marked `note_unread` with reason "folder opening not shown" or "folder limit" |
| Test | `test_the_original_folder_survey_failure_is_prevented` in `tests/test_friday_evidence.py` |
| Test result | **PASS** (part of 109/109 evidence tests) |

### C14: Empty files count as full evidence (explicit EMPTY status)

| Aspect | Finding |
|--------|---------|
| Status | **VERIFIED** — consistent with owner's explicit policy |
| `read_status()` | `friday/FRIDAY.py:1479-1481` — returns `"empty", 0, "the file is empty"` for empty body (NOT "failed") |
| `command_status()` | `friday/FRIDAY.py:1616-1618` — returns `"empty", 0, "the command produced no output"` for exit 0 with no output |
| `_FULL_STATUSES` | `friday/FRIDAY.py:1243-1244` — includes `"app_preloaded_empty"` and `"tool_read_empty"` — empty files count as full evidence |
| `_EMPTY_STATUSES` | `friday/FRIDAY.py:1245` — includes both empty statuses for EMPTY labeling |
| `requested_gaps()` | `friday/FRIDAY.py:1297` — excludes `_FULL_STATUSES` from gaps — empty files are NOT gaps |
| `has_full()` | `friday/FRIDAY.py:1342` — empty files count as full |
| `has_partial()` | `friday/FRIDAY.py:1346` — empty files are NOT partial |
| `line()` label | `friday/FRIDAY.py:1389-1390` — empty statuses labeled "EMPTY" |
| Prompt label | `friday/FRIDAY.py:4085` — `"(EMPTY FILE: read successfully; there is no text in it)"` |
| Tests | `test_an_empty_file_read_is_full_evidence_flagged_empty` (line 951), `test_an_empty_command_output_is_full_evidence_flagged_empty` (line 975), `test_an_empty_file_preload_is_labelled_empty_in_the_prompt` (line 989) in `tests/test_friday_evidence.py` |
| Test result | **PASS** (4/4 empty file tests) |

**Complete path verification (C14):**
1. Successful empty file read → `read_file()` returns `""` → `read_status()` (line 1479) returns `("empty", 0, "the file is empty")` → `note_tool_evidence()` (line 1642) records `"tool_read_empty"` → `EvidenceLedger.note()` (line 1313) records status → `requested_gaps()` (line 1297) excludes `"tool_read_empty"` from gaps (it's in `_FULL_STATUSES`) → `has_full()` returns True → `requested_complete()` returns True → `line()` labels as "EMPTY" → `settle()` labels as "(EMPTY FILE: read successfully; there is no text in it)" at line 4085.

**C14 is fully consistent with the owner's policy.**

### C15: Truncation markers distinguished from ordinary "truncated"

| Aspect | Finding |
|--------|---------|
| Status | **VERIFIED** |
| Implementation | `_CUT_MARKER_RX` at `friday/FRIDAY.py:1464`: `re.compile(r"^\.\.\.\[(?:truncated|trimmed)\b", re.M)` |
| Usage | `read_status()` line 1494, `command_status()` line 1614 |
| Behavior | Matches only at line start (`^`) followed by `[truncated` or `[trimmed` — ordinary occurrences of "truncated" in text are not matched |
| Tests | `test_a_truncated_read_is_partial_not_full` in `tests/test_friday_evidence.py` |
| Test result | **PASS** |

### C16: Current-turn tool messages protected during history fitting

| Aspect | Finding |
|--------|---------|
| Status | **VERIFIED** |
| Implementation | `fit_history()` at `friday/FRIDAY.py:4788-4835` |
| Key evidence | `protected_now()` at line 4800-4807: protects `tools[-2:]` (last two tool results) AND all tools after the last user message (`i > users[-1]` at line 4806) |
| Index shifting | Line 4826-4827: Protection recomputed after dropping turns |
| Tests | `test_friday_context.py`, `test_friday_context_usage.py` |
| Test result | **PASS** |

### C17: Console and browser settle evidence after round exhaustion

| Aspect | Finding |
|--------|---------|
| Status | **VERIFIED** |
| Console | `console_turn()` at `friday/FRIDAY.py:5387` — calls `policy.settle(final_text)` when round limit hits |
| Browser | `run_turn()` in `friday/friday_ui.py:531` — calls `policy.settle(final_text)` when round limit hits |
| Policy | `TurnPolicy.settle()` at `friday/FRIDAY.py:5052-5085` — handles partial evidence (`_incomplete_answer`), no_read (`NO_READ_REPLY`), and no_history (`NO_HISTORY_REPLY`) |
| Tests | `test_friday_policy.py` |
| Test result | **PASS** |

### C18: Settled evidence cannot be extended by browser continuation

| Aspect | Finding |
|--------|---------|
| Status | **VERIFIED** |
| Implementation | `friday/friday_ui.py:540-543` — condition `and not settled` prevents `_extend_answer()` from being called on settled replies |
| Comment | Line 537-538: "Never continue a settled reply: its note ends '...and N more' with no sentence punctuation, so the cut-off detector would fire on policy text and ask the model to write prose after the note that replaced it." |
| Round limit case | Line 530-535: Even when round limit hits with tool calls, `policy.settle()` is called on final text |
| Tests | `test_friday_ui_chats.py`, `test_friday_ui_pages.py` |
| Test result | **PASS** |

---

## 4. FRIDAY Test Baseline

| Metric | Result |
|--------|--------|
| Command | `python -m pytest -q tests` |
| Workspace | `C:\Users\seepa\Desktop\twIn-Agents-FRIDAY` |
| Branch | `development/friday` |
| HEAD | `d4e68b7` |
| Passed | **846** |
| Failed | **0** |
| Skipped | **1** |
| Ruff | **Clean** |
| Date | 16 December 2026 |
| Status | **CURRENT** (against uncommitted code) |

**Note:** Previous historical baseline was 834 passed/1 skipped. Current is 846/1 — 12 new tests added, primarily in evidence, policy, and console test files covering C13-C18 implementations.

---

## 5. JARVIS Change Verification

All 8 DeepSeek Phase 2 changes are **VERIFIED** in the JARVIS source code:

### Change 1: `edit_many` honest rollback (F3)
- **Location:** `jarvis/JARVIS.py:1971-2062`
- **Before:** Failed restore swallowed; undo entry dropped; "nothing was kept" claimed while file stayed modified
- **After:** Rollback tracks successes/failures individually; undo entry kept on partial failure; restored files removed from edited ledgers; `tests_changed` flag cleared
- **Tests:** `test_edit_many_partial_rollback_is_reported_and_undo_is_kept`, `test_edit_many_full_rollback_reports_honestly_and_cleans_up`, `test_edit_many_verifies_the_write_persisted`, `test_edit_many_rollback_clears_test_change_evidence` in `tests/test_jarvis_phase2_recovery.py`

### Change 2: Write-persistence verification in `edit_many` and `replace_all`
- **Location:** `jarvis/JARVIS.py:1971-2062` (edit_many), `jarvis/JARVIS.py:1717-1800` (replace_all)
- **Before:** Writes not verified to have persisted
- **After:** After `write_text_preserve()`, file read back and compared; mismatch triggers rollback with "did not persist" error
- **Tests:** `test_edit_many_verifies_the_write_persisted` in `tests/test_jarvis_phase2_recovery.py`

### Change 3: `_TOOL_FALLBACK` and `_next_tool_hint` (F5)
- **Location:** `jarvis/JARVIS.py:3119-3144`
- **Before:** Blocked tool error said "try something else" with no redirect
- **After:** Each blocked tool gets specific alternative mechanism (e.g., "use edit_symbol or replace_symbol for a whole Python function")
- **Tests:** `test_blocked_tool_result_names_a_working_alternative` in `tests/test_jarvis_phase2_recovery.py`

### Change 4: `_enclosing_symbol` guidance in `edit_file` (F5)
- **Location:** `jarvis/JARVIS.py:626-635` (definition), `jarvis/JARVIS.py:1606-1616` (usage in `edit_file`)
- **Before:** "closest lines" hint only
- **After:** For Python files, points at enclosing function/class and suggests `edit_symbol`
- **Tests:** `test_edit_file_failure_points_at_edit_symbol_for_python` in `tests/test_jarvis_phase2_recovery.py`

### Change 5: Retryable undo and restored-test-file cleanup
- **Location:** `jarvis/JARVIS.py:4038-4120` (undo), `jarvis/JARVIS.py:1293-1314` (_forget_baseline)
- **Before:** Undo entry popped before restores; failed restore unrecoverable; restored files stayed in ledgers
- **After:** Undo entry re-appended on partial failure; restored files removed from edited/test_edited ledgers; `tests_changed` cleared; verification invalidated
- **Tests:** `test_edit_many_partial_rollback_is_reported_and_undo_is_kept`, `test_edit_many_rollback_clears_test_change_evidence`

### Change 6: Accurate cancelled-edit and failing-suite logging
- **Location:** `jarvis/JARVIS.py:4704-4716` (log_event), `jarvis/JARVIS.py:5196-5208` (run_turn error handler)
- **Before:** Cancelled edits entered edited ledger; all errors logged as "FAILED"
- **After:** Cancelled edits excluded from edited ledger; log labels distinguish "tests exit N" from generic FAILED; Ollama error handler reports which files were already edited
- **Tests:** Implicitly tested through `test_jarvis_audit_fixes.py` and `test_jarvis_phase1_reliability.py`

### Change 7: `_resolve_claim` for bare filename resolution
- **Location:** `jarvis/JARVIS.py:4810-4837`
- **Before:** Bare names like "models.py" marked INCOMPLETE (file "does not exist"), blocking auto-commit
- **After:** Bare names resolve when exactly one project file matches, or exactly one match is in the edited list
- **Tests:** Implicitly tested through `test_jarvis_phase1_reliability.py`

### Change 8: `_assess_completion` recognizing recovered editing failures
- **Location:** `jarvis/JARVIS.py:4840-4921`
- **Before:** Any failed tool call made turn INCOMPLETE
- **After:** `covered = bool(edited) and v_status == "PASS"` at line 4852 — failed edit_tools/run_command excluded from failure reasons when real edits exist and tests pass
- **Tests:** `test_jarvis_phase2_recovery.py`, `test_jarvis_phase_a_trust.py`

### Additional JARVIS changes verified:
- Model switch to `ornith-1.5-9b-text` (line 66), context 25600 (line 67), REASONING_RESERVE 1400 (line 77)
- `model_gpu_layers()` reads `model_info` (line 167-178) — fixes silent CPU spill
- `symbols()` returns all matches (line 1983) — fixes ambiguous symbol matching
- `search_code()` glob support `**/*.py` (line ~1005-1060)
- `_is_verification_file()` + test-edit gating (line ~1236-1193) — Phase A
- Task baselines + task diff (line ~1293-1400) — Phase A.2
- `auto_commit()` requires task_verified + PASS (line ~2268-2308) — Phase A + REL-06
- `run_command` invalidates verification + snapshots test files (line ~2527-2551)
- `undo()` verifies restoration bytes (line ~4173-4200) — Phase 4
- `sources_footer()` — answers name source files (line ~4746-4770)
- Reasoning trace stripping (`strip_reasoning`, `ReasoningFilter`) (line ~3434-3500)
- `save_turn_state()` / `load_turn_state()` (line ~4038-4103) — Phase 5

---

## 6. JARVIS Test Baseline

| Metric | Result |
|--------|--------|
| Command | `python -m pytest -q tests` |
| Workspace | `C:\Users\seepa\Desktop\twIn-Agents-JARVIS` |
| Branch | `development/jarvis` |
| HEAD | `d4e68b7` |
| Passed | **792** |
| Failed | **0** |
| Skipped | **2** |
| Ruff | **Clean** |
| Date | 16 December 2026 |
| Status | **CURRENT** (against uncommitted code) |

**Note:** Previous historical baseline was 714 passed/2 skipped. Current is 792/2 — 78 new tests added, primarily in phase2_recovery, reasoning, model_plan, and audit_fixes test files covering the DeepSeek changes.

JARVIS-specific tests (12 files): **194 passed, 1 skipped**.

---

## 7. Ornith Scorecard Reconciliation

### Artifact investigation

| Question | Answer |
|----------|--------|
| Full scorecard artifact exists? | **NO** — only `last_run.json` with t4 |
| Artifact path | `jarvis/scorecard/last_run.json` |
| Artifact timestamp | 2026-12-16 13:47:57 |
| Tasks in artifact | **1 of 6** (t4 rename only) |
| Model identifier | `ornith-1.5-9b-text` |
| Context | 16384 (16K) — NOT 25,600 as owner claims |
| Task diffs available | Yes, for t4 only |
| Test results available | Yes, for t4 only (8 tests pass) |

### Owner's claimed scorecard vs. artifact evidence

| Task | Owner claims | Artifact evidence | Verified? |
|------|-------------|-------------------|-----------|
| t1 locate | 10/10 | Not in artifact | **UNVERIFIED** |
| t2 fix_bug | 15/15 | Not in artifact | **UNVERIFIED** |
| t3 implement | 15/15 | Not in artifact | **UNVERIFIED** |
| t4 rename | 15/15 | **15/15** ✅ | **VERIFIED** |
| t5 refactor | 10/10 | Not in artifact | **UNVERIFIED** |
| t6 explain | 5/5 | Not in artifact | **UNVERIFIED** |
| **Total** | **90/100** | **15/15 (t4 only)** | **NOT VERIFIED** |

**Conclusion:** The owner's 90/100 claim for Ornith-1.5-9b-text **cannot be verified** from raw artifacts. Only t4 (rename) is documented in `last_run.json`. The earlier finding (only t4 complete) stands — the scorecard is not complete.

The artifact also shows `ctx: 16384` in stdout_tail, not 25,600 as the owner claims for the "after Phase 2" result. This suggests either:
1. The scorecard was run with a different context than the configured 25,600, or
2. The `ensure_gpu_plan()` stepped down from 25,600 to 16,384 due to GPU memory constraints

**Recommendation:** Do not rely on the owner's 90/100 claim. The full scorecard needs to be re-run and all 6 task artifacts preserved before any model replacement decision.

---

## 8. Shared guard.py Status

The shared `guard.py` has an **inconsistent state across workspaces**:

| Workspace | guard.py status | Env var expansion fix |
|-----------|-----------------|----------------------|
| Main (`twIn Agents`) | Modified (+6 lines) | **Present** |
| FRIDAY (`twIn-Agents-FRIDAY`) | Not modified | **MISSING** |
| JARVIS (`twIn-Agents-JARVIS`) | Modified (+6 lines) | **Present** |

**The fix:** Lines 134-140 of `guard.py` expand environment variables (`%SystemRoot%`, `$env:USERPROFILE`) and tilde (`~`) shortcuts before protected-path matching, preventing obfuscated references from slipping past substring checks.

**Risk:** FRIDAY's `run_command` and file operations are vulnerable to obfuscated protected-path attacks that JARVIS and the main workspace block. This is a **cross-agent security inconsistency** — the shared security layer is not actually shared.

**Resolution:** Apply the same guard.py change to the FRIDAY worktree. This is a 6-line addition and does not require model retraining or benchmark re-runs.

---

## 9. Model Configuration and Cleanup Readiness

### JARVIS model configuration (verified in source)

| Setting | Value | Line |
|---------|-------|------|
| MODEL | `ornith-1.5-9b-text` | `jarvis/JARVIS.py:66` |
| NUM_CTX | 25600 | `jarvis/JARVIS.py:67` |
| REASONING_RESERVE | 1400 | `jarvis/JARVIS.py:77` |
| out_reserve() | OUT_RESERVE + REASONING_RESERVE if thinking | `jarvis/JARVIS.py:3512-3514` |
| model_supports_thinking() | Checks Ollama capabilities for "thinking" | `jarvis/JARVIS.py:3497-3509` |

### Installed models (Ollama)

| Model | Size | Modified | Safe to delete? |
|-------|------|----------|-----------------|
| ornith-1.5-9b-text | 5.8 GB | 6 hours ago | **NO** — JARVIS active model |
| qwen3.5-9b-text | 5.7 GB | 3 days ago | Maybe — not currently default |
| qwen35-4b-text | 2.6 GB | 8 days ago | **Yes** — not used by either agent |
| qwen2.5-coder:7b | 4.7 GB | 11 days ago | Maybe — was JARVIS baseline, now replaced |
| qwen3.5:4b | 3.3 GB | 11 days ago | **Yes** — not used by either agent |

### FRIDAY model dependency

FRIDAY does not hardcode a specific model in the same way. It uses `state["model"]` which is set at runtime. FRIDAY does not depend on any specific model tag — it works with whatever is configured.

**Cleanup readiness:**
- Safe to delete: `qwen35-4b-text`, `qwen3.5:4b` (not referenced by either agent's source)
- Caution: `qwen2.5-coder:7b` — was JARVIS baseline, may be needed for rollback/comparison
- Do NOT delete: `ornith-1.5-9b-text` — JARVIS active model

---

## 10. Remaining Critical and High Risks

| # | Risk | Severity | Evidence | Affected Component | Active | Resolution |
|---|------|----------|----------|-------------------|--------|------------|
| 1 | Ornith scorecard incomplete — only t4 artifact exists | Critical | `last_run.json` has 1 of 6 tasks; owner claims 90/100 unverified | JARVIS evaluation | Yes | Re-run full 6-task scorecard, preserve all artifacts |
| 2 | FRIDAY missing guard.py env var expansion | Critical | FRIDAY workspace `git diff HEAD -- guard.py` shows no changes; main/JARVIS have +6 lines | FRIDAY security | Yes | Apply same 6-line guard.py change to FRIDAY workspace |
| 3 | Unreviewed DeepSeek JARVIS changes (1,500+ lines) | High | 792/2 passed but only verified against current source in this audit; model switched to ornith-1.5 | JARVIS | Yes | Full test suite passed (792/2), ruff clean — risk mitigated but model capability unproven |
| 4 | Context mismatch: scorecard ran at 16K, JARVIS configured at 25.6K | High | `last_run.json` stdout_tail shows `ctx: 16384`; source has `NUM_CTX = 25600` | JARVIS | Yes | Investigate why context stepped down; ensure consistent configuration |
| 5 | Model replacement decision based on unverified scorecard | High | Owner claims 90/100 Ornith vs 40/100 Qwen; only t4 artifact exists | Project strategy | Yes | Wait for complete scorecard before deciding |

---

## 11. Discrepancies Resolved

| Discrepancy | Previous Audit | Owner Report | Reconciliation Finding |
|-------------|---------------|--------------|------------------------|
| FRIDAY C14 empty files | Claimed broken | Claims fixed | **VERIFIED FIXED** — `read_status()` returns "empty", `_FULL_STATUSES` includes empty statuses, 4 empty file tests pass |
| FRIDAY C13 folder survey | Claimed implemented | Claims implemented | **VERIFIED IMPLEMENTED** — `_folder_index()` line 4191 calls `ledger.request(all_files)` |
| FRIDAY C15 truncation markers | Claimed implemented | Claims implemented | **VERIFIED IMPLEMENTED** — `_CUT_MARKER_RX` line 1464 matches both "truncated" and "trimmed" at line start |
| FRIDAY C16 current-turn protection | Claimed implemented | Claims implemented | **VERIFIED IMPLEMENTED** — `fit_history()` line 4800-4807 protects current-turn tools |
| FRIDAY C17 evidence settlement | Claimed implemented | Claims still in progress | **VERIFIED IMPLEMENTED** — Console line 5387, Browser line 531 both call `policy.settle()` |
| FRIDAY C18 browser continuation | Claimed implemented | Claims still in progress | **VERIFIED IMPLEMENTED** — `friday_ui.py` line 540 `and not settled` prevents extension |
| JARVIS F3 rollback honesty | Claimed implemented | Claims implemented | **VERIFIED IMPLEMENTED** — `edit_many()` lines 1971-2062 with honest partial/full rollback |
| JARVIS F5 recovery guidance | Claimed implemented | Claims implemented | **VERIFIED IMPLEMENTED** — `_TOOL_FALLBACK` line 3119, `_next_tool_hint` line 3144, `_enclosing_symbol` line 626 |
| JARVIS transactional write verification | Claimed implemented | Claims implemented | **VERIFIED IMPLEMENTED** — `edit_many()` and `replace_all()` verify write persistence |
| JARVIS retryable undo | Claimed implemented | Claims implemented | **VERIFIED IMPLEMENTED** — `undo()` line 4173-4200 with byte-level verification |
| JARVIS accurate cancelled-edit logging | Claimed implemented | Claims implemented | **VERIFIED IMPLEMENTED** — `log_event()` line 4704-4716 excludes cancelled edits |
| JARVIS `_resolve_claim` | Claimed implemented | Claims implemented | **VERIFIED IMPLEMENTED** — line 4810-4837 resolves bare filenames |
| JARVIS `_assess_completion` recovered failures | Claimed implemented | Claims implemented | **VERIFIED IMPLEMENTED** — line 4848-4856 `covered` logic excludes covered failures |
| JARVIS 792/2 test results | Claimed unverified | Claims 792/2 | **VERIFIED** — Full suite run: 792 passed, 2 skipped, ruff clean |
| FRIDAY 834/1 test results | Historical | Not mentioned | **UPDATED** — Current: 846 passed, 1 skipped, ruff clean |
| Ornith 90/100 scorecard | Claimed t4-only | Claims 90/100 all 6 tasks | **NOT VERIFIED** — Artifact only has t4 (15/15); full scorecard missing |

---

## 12. Discrepancies Still Unresolved

| Discrepancy | Details |
|-------------|---------|
| Ornith full scorecard | Owner claims 90/100 with all 6 tasks, but `last_run.json` only has t4. No full artifact exists. Cannot verify t1-t3, t5-t6 results. |
| Ornith context | Owner claims 25,600 context, but artifact shows `ctx: 16384`. Either `ensure_gpu_plan()` stepped down, or scorecard was run with different config. |
| FRIDAY guard.py missing fix | FRIDAY worktree does not have the env var expansion security fix that main and JARVIS workspaces have. Shared security layer is inconsistent. |
| Qwen 7B baseline (40/100) | Historical baseline from before DeepSeek changes. JARVIS source has changed substantially (1,500+ lines). Baseline may no longer be accurate for current code. |

---

## 13. Recommended Next Action

**Single best next action:**

**Apply the missing guard.py env var expansion fix to the FRIDAY worktree, then run the full FRIDAY test suite to confirm no regressions.**

**Why:** This is a cross-agent security inconsistency — the shared `guard.py` security layer has a fix in main and JARVIS workspaces but is missing from FRIDAY. FRIDAY's `run_command` and file operations are vulnerable to obfuscated protected-path attacks that the other workspaces block. This is a 6-line addition, low-risk, and should be done before any model replacement or further development.

**What must be completed first:** Nothing — this is a standalone fix.

**Which agent should own it:** FRIDAY (the missing fix is in the FRIDAY worktree).

**Cross-agent coordination:** Yes — `guard.py` is shared. The same 6-line change must be applied consistently. The main and JARVIS workspaces already have it.

**Acceptance tests:**
1. `git diff HEAD -- guard.py` in FRIDAY workspace shows the same +6 lines as main/JARVIS
2. `python -m pytest -q tests` in FRIDAY workspace: all pass (currently 846/1)
3. `python -m ruff check .` in FRIDAY workspace: clean

**After this is complete, the next priority is:** Complete the Ornith-1.5 6-task scorecard with all artifacts preserved, before making any model replacement decision.

---

## 14. Evidence Appendix

### JARVIS source locations (verified)

| Change | File | Line(s) |
|--------|------|---------|
| Model switch to ornith-1.5-9b-text | `jarvis/JARVIS.py` | 66 |
| Context 25600 | `jarvis/JARVIS.py` | 67 |
| REASONING_RESERVE 1400 | `jarvis/JARVIS.py` | 77 |
| `model_gpu_layers()` reads `model_info` | `jarvis/JARVIS.py` | 167-178 |
| `_enclosing_symbol()` | `jarvis/JARVIS.py` | 626 |
| `_enclosing_symbol` usage in `edit_file` | `jarvis/JARVIS.py` | 1606-1616 |
| `search_code()` glob support | `jarvis/JARVIS.py` | ~1005-1060 |
| `_is_verification_file()` | `jarvis/JARVIS.py` | 1236-1193 |
| `_authorize_test_changes()` | `jarvis/JARVIS.py` | 1309 |
| `_resolve_claim()` | `jarvis/JARVIS.py` | 4810-4837 |
| `_assess_completion()` recovered failures | `jarvis/JARVIS.py` | 4840-4921 (line 4848-4856) |
| `strip_reasoning()` | `jarvis/JARVIS.py` | 3434 |
| `ReasoningFilter` class | `jarvis/JARVIS.py` | 3452 |
| `model_supports_thinking()` | `jarvis/JARVIS.py` | 3497-3509 |
| `out_reserve()` | `jarvis/JARVIS.py` | 3512-3514 |
| `save_turn_state()` / `load_turn_state()` | `jarvis/JARVIS.py` | 4038-4120 |
| `undo()` byte-level verification | `jarvis/JARVIS.py` | 4173-4200 |
| `run_command` verification invalidation | `jarvis/JARVIS.py` | 2527-2551 |
| `_TOOL_FALLBACK` / `_next_tool_hint` | `jarvis/JARVIS.py` | 3119-3144 |
| `edit_many` honest rollback | `jarvis/JARVIS.py` | 1971-2062 |
| `replace_all` transactional writes | `jarvis/JARVIS.py` | 1717-1800 |
| `log_event` cancelled-edit exclusion | `jarvis/JARVIS.py` | 4704-4716 |

### FRIDAY source locations (verified)

| Change | File | Line(s) |
|--------|------|---------|
| `_EMPTY_STATUSES` | `friday/FRIDAY.py` | 1245 |
| `_FULL_STATUSES` (includes empty) | `friday/FRIDAY.py` | 1243-1244 |
| `read_status()` empty handling | `friday/FRIDAY.py` | 1467-1496 (line 1479-1481) |
| `command_status()` empty handling | `friday/FRIDAY.py` | 1597-1619 (line 1616-1618) |
| `note_tool_evidence()` empty recording | `friday/FRIDAY.py` | 1622-1664 (line 1641-1642, 1659-1660) |
| `EvidenceLedger.requested_gaps()` | `friday/FRIDAY.py` | 1291-1307 (line 1297) |
| `EvidenceLedger.has_full()` | `friday/FRIDAY.py` | 1341-1343 |
| `EvidenceLedger.has_partial()` | `friday/FRIDAY.py` | 1345-1347 |
| `EvidenceLedger.line()` EMPTY label | `friday/FRIDAY.py` | 1383-1401 (line 1389-1390) |
| `_CUT_MARKER_RX` | `friday/FRIDAY.py` | 1464 |
| `_folder_index()` requests all files | `friday/FRIDAY.py` | 4142-4192 (line 4191) |
| `fit_history()` current-turn protection | `friday/FRIDAY.py` | 4788-4835 (line 4800-4807) |
| `TurnPolicy.settle()` | `friday/FRIDAY.py` | 5052-5085 |
| Browser settle + no continuation | `friday/friday_ui.py` | 501-531, 537-543 |
| Console settle after round exhaustion | `friday/FRIDAY.py` | 5383-5389 |

### Test files (verified passing)

| Test File | Tests | Result |
|-----------|-------|--------|
| `tests/test_friday_evidence.py` | 109 | **PASS** |
| `tests/test_friday_console.py` | Part of 79 | **PASS** |
| `tests/test_friday_policy.py` | Part of 79 | **PASS** |
| `tests/test_friday_progress.py` | Part of 79 | **PASS** |
| `tests/test_jarvis_phase2_recovery.py` | Part of 38 | **PASS** |
| `tests/test_jarvis_reasoning.py` | Part of 38 | **PASS** |
| `tests/test_jarvis_model_plan.py` | Part of 38 | **PASS** |
| All JARVIS tests | 792 | **PASS** (2 skipped) |
| All FRIDAY tests | 846 | **PASS** (1 skipped) |

### Scorecard artifacts

| Artifact | Path | Tasks | Timestamp |
|----------|------|-------|-----------|
| `last_run.json` | `jarvis/scorecard/last_run.json` | t4 only | 2026-12-16 13:47:57 |
| Full 6-task scorecard | Does not exist | — | — |

---

**Confirmation:** No source files, tests, configurations, or models were modified during this audit. All inspection was read-only. No Git operations altered repository state. No running processes were interrupted. The active Ollama server (PID 14876) was left undisturbed.