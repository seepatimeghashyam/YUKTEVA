# JARVIS Code Audit — Reliability, Bugs, and Improvement Recommendations

**Date:** 16 December 2026  
**Scope:** `jarvis/JARVIS.py` (~4900 lines, single-file agent) + `guard.py` (shared security layer)  
**Context:** Uncommitted Phase 1 fixes are present in `guard.py`, `JARVIS.py`, `tests/conftest.py`  
**Status:** Read-only audit — no implementation source modified  

---

## Executive Summary

JARVIS is a well-engineered, single-file coding agent with strong safety architecture (transaction-style edits, test-integrity protection, auto-commit verification guard, guard.py permission system). The Phase 1 reliability fixes (F1–F4) are present and functional. However, several **reliability gaps** remain, primarily around **stale-read guards**, **tool-selection robustness**, **context management**, and **error recovery**. These gaps explain why the model scores only 40/100 on the core scorecard — the orchestration, not the model, is the bottleneck.

---

## 1. Architecture Overview

| Component | Location | Purpose |
|-----------|----------|---------|
| State management | `state` dict (~30 keys) | Session state, task tracking, verification evidence |
| Tool dispatch | `DISPATCH` dict (~34 functions) | Maps tool names to implementations |
| Tool specs | `CORE_TOOLS`, `WEB_TOOLS`, `SYS_TOOLS` | JSON schemas for Ollama tool calling |
| Tool selection | `select_tools()` | Adds edit/web/sys tool groups based on keywords |
| Auto-actions | `auto_actions()` | CPU-side pre-processing (paths, URLs, symbols) |
| Context budgeting | `fit_history()`, `volatile_state()` | Truncates history, injects per-turn context |
| Edit safety | `commit_write()`, `edit_many()`, `snapshot()` | Atomic writes, backups, undo, baseline tracking |
| Test integrity | `_is_verification_file()`, `_authorize_test_changes()` | Gates test-file modifications |
| Verification | `_execute_tests()`, `auto_commit()` | Runs pytest, gates commits on PASS + explicit approval |
| Guard system | `guard.py` | Shared permission/SSRF/tint rules for both agents |
| Model interface | `stream_reply()`, `collect_reply()`, `best_reply()` | Ollama client with streaming, native/tool-call parsing |
| Turn loop | `run_turn()` | Auto-actions → model/tool loop → verification → completion → auto-commit |

---

## 2. Bugs and Reliability Issues

### 2.1 Stale-Read Guards Missing on Several Edit Tools (Critical)

**`replace_lines`** (`_replace`, line 1756) and **`insert_after`** (line 1787) have **no stale-read guard**. They read the file, apply line-range changes, and write back via `commit_write`. But `commit_write` captures `expect = _sha_of(p)` *after* reading — yet `_replace` reads the file at line 1760 (`text = read_text(p)`), and `commit_write` re-reads it at line 1455 (`old = read_text(p)`). If another process modifies the file between those two reads, the write proceeds with stale content.

**`edit_file`** (line 1522) has a whitespace-flexible fallback (lines 1541–1554) that compares stripped lines. If the whitespace-insensitive pattern matches multiple locations, it correctly reports an error. But if it matches exactly once at a location the model didn't intend, the edit proceeds without warning.

**`edit_many`** (line 1834) correctly has an `old` anchor parameter for stale-read protection. **`edit_file`** does not — it relies on exact-text matching, which fails if trailing whitespace differs.

**Recommendation:** Add an optional `old`/`sha` anchor parameter to `replace_lines` and `insert_after`, matching `edit_many`'s pattern. Verify the SHA before writing in `_replace`.

### 2.2 Destructive Edit Threshold Too Permissive (High)

`_edit_is_destructive` (line 1811) refuses edits where the new text has <40% of the old text's non-empty lines. A 100-line file reduced to 41 lines passes. A 10-line file reduced to 4 lines passes. This is too permissive for accidental whole-file replacement.

**Recommendation:** Lower the threshold to 70% (new must retain at least 70% of old non-empty lines) or add a separate "whole-file rewrite" warning that requires explicit `--yes` confirmation.

### 2.3 Tool-Result Truncation Can Break JSON Parsing (Medium)

`fit_history` (line 3517) truncates old tool outputs to protect context. When it truncates a JSON tool result mid-structure (line 3538: `[elided N chars ...]`), the model sees malformed JSON and may fail to parse prior tool output, causing re-calls or incorrect reasoning.

**Recommendation:** When truncating tool output, preserve the first and last 200 characters and clearly mark the elision, so the model can still reason about what happened.

### 2.4 `_score_reply` Scoring Biases Toward Tool Calls (Medium)

`_score_reply` (line 3610) gives +60 for having tool calls when `want_tools=True`, +20 otherwise. It penalizes missing required args (-40) and missing calls when tools are wanted (-25). But it does **not** penalize **wrong tool selection** — calling `read_file` when `edit_file` was needed scores the same as calling the correct tool.

**Recommendation:** Add negative scoring for tool calls that produce `ERROR` results in the same turn. If a model calls `edit_file` with a non-existent path, the error result should lower the candidate's score.

### 2.5 No Cross-Round Tool Call Deduplication (Medium)

`run_turn` (line 4705) deduplicates exact duplicate calls **within a single round** (`seen[sig] > 2`). But across rounds, the model can repeat the same failing call indefinitely (up to `errs[name] >= 3` per tool, or `sum(errs.values()) >= 8` total). This wastes rounds and context.

**Recommendation:** Track `(tool_name, args_signature)` across all rounds in a turn. If the same call fails 2+ times across rounds, stop suggesting it and push the model to change approach.

### 2.6 `run_command` Doesn't Invalidate Verification Before Shell Tampering Check (Medium)

`run_command` (line 2431) calls `_invalidate_verification()` at line 2437, then takes a verification snapshot at line 2438. This is correct ordering. However, if `_run_process` raises an exception (line 2448), the shell tamper check (`_check_shell_test_changes`) at line 2450 still runs against the pre-exception snapshot, which is fine. But if the command partially modifies test files before timing out, those changes may not be detected.

**Recommendation:** Take the verification snapshot *before* running the command, and also capture git dirty paths before. Compare both after.

### 2.7 `save_turn_state` Doesn't Persist `test_edited` (Low — Intentional)

`save_turn_state` (line 3784) persists only `task`, `task_criteria`, `task_verified=False`, `edited`, `log`. It deliberately does **not** persist `test_edited`, `allow_test_edits`, or `task_baselines`. On reload, `load_turn_state` resets these (lines 3860–3862). This is by design (F2: verification is a live-session decision), but it means a long-running task interrupted by a session restart loses test-edit tracking.

**Recommendation:** Document this limitation clearly. For long tasks, advise users to complete verification in one session.

### 2.8 `best_reply` Temperature Ramp (Low)

`best_reply` (line 3632) uses temperature 0.2 for candidate 0 and 0.7 for candidates 1+. Higher temperature increases variance but also increases the chance of invalid tool calls. With 3 candidates, two will be at temperature 0.7, likely producing more errors.

**Recommendation:** Use temperature 0.2 for all candidates, vary `num_predict` or `top_p` instead, or limit best-of-N to 2 candidates.

---

## 3. Reliability Strengths (What Works Well)

| Area | Assessment |
|------|------------|
| **Transaction-style edits** | `commit_write`, `edit_many`, `replace_all` all use backups + SHA verification + rollback on failure |
| **Test-integrity protection** | `_is_verification_file` + `_authorize_test_changes` + `_execute_tests` INCONCLUSIVE when tests edited |
| **Auto-commit gate** | Requires `task_verified` + `verification.status == PASS` + no test edits |
| **Stale-read guard on `edit_many`** | `old` anchor parameter catches stale reads |
| **Guard.py SSRF protection** | `_url_is_public` resolves all addresses, blocks localhost/internal |
| **Context budgeting** | `fit_history` protects newest 2 tool outputs, shrinks oldest first |
| **Lesson learning** | `add_lesson` records fixes for future turns |
| **Completion assessment** | `_assess_completion` checks claimed files exist and have actual diffs |
| **Ollama boot-race handling** | `ensure_gpu_plan()` probes ctx ladder, falls back to auto-fit |

---

## 4. Improvement Recommendations (Prioritized)

### P1 — Do First (Reliability-Critical)

| # | Issue | Fix | Effort |
|---|-------|-----|--------|
| 1 | `replace_lines`/`insert_after` lack stale-read guards | Add `old`/`sha` anchor parameter, verify SHA before write in `_replace` | 2 hours |
| 2 | Destructive edit threshold (40%) too permissive | Lower to 70%, add whole-file rewrite warning | 1 hour |
| 3 | Cross-round tool call deduplication missing | Track `(tool, args)` across rounds, block after 2 failures | 2 hours |
| 4 | `_score_reply` doesn't penalize wrong tool selection | Subtract score when tool result is ERROR in same turn | 1 hour |

### P2 — Do Next (User Experience)

| # | Issue | Fix | Effort |
|---|-------|-----|--------|
| 5 | `best_reply` temperature ramp | Use 0.2 for all candidates | 30 min |
| 6 | `fit_history` can break JSON tool output | Preserve first/last 200 chars when truncating | 1 hour |
| 7 | `edit_file` lacks stale-read guard | Add optional `sha` parameter | 1 hour |
| 8 | `run_command` partial-timeout test file changes | Capture git dirty paths before + after | 1 hour |

### P3 — Do Later (Observability)

| # | Issue | Fix | Effort |
|---|-------|-----|--------|
| 9 | No dry-run mode for edits | Add `--dry-run` CLI flag | 2 hours |
| 10 | Limited model decision logging | Log model tool-call reasoning per turn | 2 hours |
| 11 | No context-size auto-shrink on repeated failures | Reduce `state["ctx"]` after N failed turns | 3 hours |

---

## 5. Why the Model Scores 40/100 (Root Cause Analysis)

The core scorecard results (Qwen2.5-Coder 7B: 40/100, Granite 4.2 8B: 40/100 — **identical**) show that **only t1 (locate_symbol) passes**; t2–t6 all fail for both models.

**Root cause:** The model can locate code (t1 reads-only, uses `project_map` + `read_file`) but cannot reliably **edit** code. The failure modes are:

| Task | Failure | Likely Cause |
|------|---------|--------------|
| t2 fix_bug | `apply_discount(100)` still wrong | Model reads, describes fix, but doesn't call edit tools reliably |
| t3 implement | `Cart.remove` still broken | Same — narration without tool calls |
| t4 rename | Still uses `.price` | `replace_all` not called or called incorrectly |
| t5 refactor | Traceback error | Edit produced broken code, auto-repair failed |
| t6 explain | Missed discount/tax/pricing | Reading comprehension issue or context truncation |

**The pattern is clear:** t1 is read-only and passes. All write tasks fail. This is an **orchestration problem**, not a model problem. Both Qwen2.5-Coder 7B and Granite 4.2 8B fail identically because:

1. **Narration without tool calls:** The model reads files, describes what needs to change, but stops before calling edit tools. The `_assess_completion` function catches this ("no file was changed for this edit request") but by then the turn is already wasted.

2. **No cross-round deduplication:** The model may repeat failing edit calls across rounds.

3. **Context pressure:** Large files consume context, leaving less room for the model to reason about the edit.

**Fix priority:** Address P1 items above (stale-read guards, deduplication, scoring, destructive threshold) — these directly improve the model's ability to successfully complete edit tasks.

---

## 6. Guard.py Observations

`guard.py` is the shared security layer. Current state:

| Rule | Coverage | Status |
|------|----------|--------|
| SSRF protection (`_url_is_public`) | Blocks localhost/internal/private IPs | ✅ Strong |
| Protected directories | `.ssh`, `.aws`, credentials, system dirs | ✅ Strong |
| Destructive commands | `rm -rf /`, `format`, `diskpart`, `shutdown`, `Remove-Item -Recurse` | ✅ Strong |
| Tool risk levels | READ/LOW/MODIFY/HIGH classification | ✅ Good |
| Provenance tracking | Untrusted web/file/command content marked | ✅ Good |
| Pending guard review | `guard.pending()` / `guard.review()` | ✅ Integrated |

**No changes recommended to guard.py** — it is well-designed and the Phase 1 fixes are already applied. Per project instructions: "Do not modify guard.py without coordination."

---

## 7. Files Modified (Uncommitted — Do Not Commit)

| File | Changes | Risk |
|------|---------|------|
| `guard.py` | +6 lines | Security layer — do not modify without coordination |
| `jarvis/JARVIS.py` | +399 lines / -? lines | Phase 1 reliability fixes (F1–F4) |
| `tests/conftest.py` | +14 lines | Test state defaults |
| Other test files | Various | Test coverage for new features |

**All uncommitted changes must be preserved** — do not commit, push, merge, or rebase.

---

## 8. Immediate Action Plan

1. **Apply P1 fixes** (stale-read guards, dedup, scoring, destructive threshold) — these address the root cause of the 40/100 score.
2. **Re-run core scorecard** against Qwen2.5-Coder 7B baseline after fixes.
3. **Compare against Granite 4.2 8B** (already tested, identical results).
4. **If score improves** (≥55/100 core threshold), the orchestration fixes are validated; model replacement is not needed.
5. **Document any remaining gaps** for future Phase work.

---

## 9. Related Artifacts

| File | Location | Relevance |
|------|----------|-----------|
| Granite experiment report | `RESEARCH/GRANITE_42_EXPERIMENT_REPORT.md` | Shows identical 40/100 for both models |
| Model benchmark plan | `RESEARCH/MODEL_BENCHMARK_PLAN.md` | Scoring methodology and task definitions |
| Model research report | `RESEARCH/MODEL_RESEARCH_2026-12-15.md` | Model comparison and hardware constraints |
| Audit follow-up | `RESEARCH/AUDIT_FOLLOWUP_2026-12-15.md` | Previous audit discrepancy resolution |
| JARVIS Phase 1 audit | `RESEARCH/AUDIT_JARVIS_PHASE1_2026-12-15.md` | F1/F2/F4 findings assessment |
