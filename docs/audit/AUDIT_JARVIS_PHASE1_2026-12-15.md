# Independent Audit Report — JARVIS Phase 1 (F1, F2, F4)

**Date:** Tue Dec 15 2026
**Workspace:** `C:\Users\seepa\Desktop\twIn-Agents-JARVIS` (branch `development/jarvis`)
**Role:** Independent research/audit agent — read-only, no implementation changes.
**Base commit:** `d4e68b7`

## Overall baseline

| Command | Result |
|---------|--------|
| `python -m pytest -q tests` | **714 passed, 2 skipped, exit 0** (65.95s) |
| `python -m ruff check .` | **All checks passed, exit 0** |

The 2 skips are environmental (live smoke test needs `FRIDAY_LIVE=1`; symlink test needs admin on Windows). No regressions introduced.

---

## F1 — Loop exhaustion

### Confirmed fixed

**Root cause (from handoff):** When the model kept issuing tool calls until `MAX_TOOL_ROUNDS` was exhausted, the `for...else` block ran without calling `run_tests()`, so `tests_failed` stayed `False` and `auto_commit()` could commit untested changes.

**Implementation (verified in source):**

- `stopped_early = False` initialized before the tool loop (JARVIS.py:4072)
- `stopped_early = True` on error break (line 4168) and on loop exhaustion via `else` clause (line 4173)
- `edits_this_turn = True` set whenever an `EDIT_TOOL` succeeds (line 4158–4159)
- Post-loop test run: `if edits_this_turn and state.get("test_on", True): tested = run_tests()` (line 4178–4180) — runs even when the loop was exhausted
- Auto-commit gated on `if not tests_failed and not stopped_early:` (line 4186)
- When stopped early: `elif stopped_early and state.get("auto_commit") and state.get("edited"):` prints skip message instead of committing (line after 4214)

**Test coverage (3 tests):**

| Test | What it verifies |
|------|-----------------|
| `test_loop_exhaustion_runs_tests_and_blocks_failed_commit` | Exhausted loop runs `run_tests()` once; failing test blocks `auto_commit` (commits=0) |
| `test_loop_exhaustion_blocks_commit_even_when_tests_pass` | Exhausted loop blocks commit even when tests pass |
| `test_normal_completion_still_runs_tests_and_commits` | Normal completion (model says "Done.") still commits — no regression |

All 3 pass.

**Missing regression tests:**
- `run_tests()` returning `None` (no tests found): `tests_failed` stays `False`, auto-commit proceeds if not stopped early — untested
- `run_tests()` raising an exception: not wrapped in try/except; propagates to the outer `run_turn` handler — untested
- Test timeout/hang: no timeout test

**Remaining risks:**
- `run_tests()` exception could leave edits untested with `tests_failed=False` (caught by outer handler, but `stopped_early` depends on loop exit mode)
- `run_tests()` returning `None` allows auto-commit without any test evidence

**Severity:** Fixed (was High)
**Confidence:** High

---

## F2 — Verification lifecycle

### Partially fixed

**Root cause (from handoff):** `task_verified=True` persisted across edits, turns, and sessions, allowing `auto_commit()` to commit unreviewed changes.

**Implementation (verified in source):**

- New `_invalidate_verification()` sets `task_verified = False` (JARVIS.py:1180–1181)
- Called in `commit_write` (line 1201), `replace_all` (line 1389), `edit_many` (line 1622), `undo` (line 3474)
- All edit tools route through `commit_write` (write_file, edit_file, replace_lines, insert_after, replace_symbol, edit_symbol) or call `_invalidate_verification()` directly (replace_all, edit_many)
- `run_turn` clears `task_criteria` and `task_verified` on new task / `EDIT_RX` match (lines 4044–4047)
- `/verify` sets `task_verified=True` only on non-empty diff + "yes" answer; clears to `False` on empty diff, non-git, no diff, or "no" (lines 3727+)
- `auto_commit()` requires `task_verified=True` when `confirm=True` (lines 1877–1880), and clears it after commit (line 1899)
- `save_turn_state()` always writes `task_verified: False` (line 3331)
- `load_turn_state()` forces `task_verified=False` in validated payload (line 3391)

**Test coverage (5 tests):**

| Test | What it verifies |
|------|-----------------|
| `test_edit_file_invalidates_prior_verification` | `task_verified` → False after `edit_file` |
| `test_replace_all_invalidates_prior_verification` | `task_verified` → False after `replace_all` |
| `test_edit_many_invalidates_prior_verification` | `task_verified` → False after `edit_many` |
| `test_new_task_clears_stale_criteria_and_verification` | Non-edit request clears criteria + verification |
| `test_verify_command_clears_stale_verification_when_diff_is_empty` | `/verify` on empty diff clears `task_verified` |

All 5 pass.

**Gap identified — `run_command` bypasses verification invalidation:**

`run_command` is NOT in `EDIT_TOOLS` (JARVIS.py:2592) and does **not** call `_invalidate_verification()`. A `run_command` that modifies files (e.g., `del file.txt`, PowerShell file writes, `git checkout`) leaves `task_verified` unchanged. If `task_verified=True` from a prior `/verify`, the verified state survives a `run_command` file modification.

However, this is partially mitigated: `state["edited"]` is only populated for `EDIT_TOOLS` via `log_event` (line 3963–3972), so `run_command` targets don't reach `auto_commit()`'s commit list. The residual risk is narrow: a stale `task_verified=True` combined with a subsequent edit-tool call that doesn't re-verify... but any edit tool call invalidates verification (F2 fix), so the gap is theoretical rather than practical.

**Missing regression tests:**
- `run_command` modifying files without invalidating verification — **no test**
- `auto_commit()` refusing when `task_verified=False` and `confirm=True` — tests monkeypatch `auto_commit` away, so the real function's guard is never exercised
- `/verify` with `auto_approve=True` in headless mode sets `task_verified=True` without showing a diff — untested

**Remaining risks:**
- `confirm=False` bypasses `task_verified` check in `auto_commit()` entirely (line 1877: `if state.get("confirm") and not state.get("task_verified")`) — with confirm off, no verification gate exists in `auto_commit`
- `run_command` file modification doesn't invalidate verification (narrow residual risk as analyzed above)

**Severity:** Partially fixed (was High)
**Confidence:** High

---

## F4 — Persisted state

### Confirmed fixed

**Root cause (from handoff):** `load_turn_state()` accepted malformed valid JSON without validation; `save_turn_state()` persisted `task_verified=True`, allowing corrupted or spoofed state to restore trust.

**Implementation (verified in source):**

- `save_turn_state()` always writes `"task_verified": False` (JARVIS.py:3331) — verification is never persisted
- `_valid_turn_state()` strict validation (lines 3355–3410):
  - `task`: `str`, truncated to 240 chars
  - `task_criteria`: `str`, truncated to 500 chars
  - `task_verified`: must be `bool`
  - `edited`: `list` of `str`; each entry checked for non-empty, length ≤ 400, non-absolute, no `..`/`/`/`\`, no Windows drive letter, and `resolve().relative_to(base)` containment
  - `log`: `list` of `str`, last 10 entries
  - Returns `None` for any invalid field (whole payload refused, no partial load)
- `load_turn_state()` returns `False` for corrupt JSON, invalid payload, or missing file — live state is **not** partially updated (line 3411–3420)
- `set_root()` calls `load_turn_state()` when switching to a project with `.jarvis/` (line 3332)

**Test coverage (5 test functions, 10 parametrized cases):**

| Test | What it verifies |
|------|-----------------|
| `test_save_turn_state_never_persists_verified_true` | Saved file always has `task_verified: False` |
| `test_load_turn_state_does_not_restore_verification` | Loaded state forces `task_verified=False` even if file says True |
| `test_load_turn_state_rejects_invalid_payload` (10 cases) | Non-dict, wrong types, escaping paths, int-as-bool, non-list edited/log all rejected |
| `test_load_turn_state_ignores_corrupt_json` | Malformed JSON returns False, live state untouched |
| `test_load_turn_state_accepts_valid_payload_and_forces_unverified` | Valid payload restores task/criteria/edited but not verification |

All pass.

**Missing regression tests:**
- Task/criteria truncation: valid long payloads are *truncated* (not rejected) — no test confirms truncation behavior
- Oversized JSON payload (memory/DoS): no size limit on the state file itself
- Path obfuscation beyond basic cases (Unicode tricks, encoded separators)

**Remaining risks:**
- TOCTOU on path validation (minor — this is JSON validation, not live filesystem access)
- No file size cap on `turn_state.json` itself

**Severity:** Fixed (was Medium)
**Confidence:** High

---

## Cross-finding interactions

### F1 × F6

F1 blocks auto-commit when the loop was exhausted (`stopped_early=True`) or tests failed. F6 requires `task_verified=True` when `confirm=True`. These are complementary gates — both must pass for auto-commit.

**Residual gap:** When `confirm=False`, F6's gate in `auto_commit()` does not apply (`if state.get("confirm") and not state.get("task_verified")` is skipped). Only F1's gate (`not tests_failed and not stopped_early`) applies. A normally-completed turn with passing tests and `confirm=False` would auto-commit without verification that the diff matches the request. This is by design (`confirm=False` means "trust the model"), but it means F6's protection is conditional on the confirmation policy.

### F2 × F4

F2 invalidates verification on every edit and never persists it. F4 forces `task_verified=False` on load and validates all persisted fields. These are complementary: even if `turn_state.json` is hand-edited to claim `task_verified=True`, `load_turn_state()` forces it to `False`. And within a session, any new edit invalidates verification. Well covered by tests.

### F2 × F6

F2 keeps verification per-session and invalidated on edits. F6 requires `task_verified` for `auto_commit()` when `confirm=True`. Combined: `auto_commit()` can only commit verified changes (when `confirm=True`). Residual gap is the same `confirm=False` bypass noted in F1×F6.

---

## guard.py change (shared infrastructure)

The diff adds environment-variable and home-shortcut expansion (`%SystemRoot%`, `$env:USERPROFILE`, `~`) before protected-path checks in `_command_touches_protected()` (guard.py lines 137–142). This prevents obfuscated protected-path references from slipping past substring checks. This is shared by both FRIDAY and JARVIS — any future `guard.py` change must re-run both full suites.

---

## Test quality assessment

**6 new test functions, 25 collected cases** (including 10 parametrized F4 cases).

| Aspect | Assessment |
|--------|-----------|
| Reproduce original bugs | Yes — docstrings note "Pre-fix:" failure modes; tests target the exact defects |
| Assertions check actual behavior | Yes — state flags (`task_verified`), call counts (`tested["n"]`, `commits["n"]`), and saved-file contents are asserted |
| False confidence | Tests monkeypatch `run_tests` and `auto_commit`, so they exercise `run_turn`'s decision logic but not the real `run_tests()`/`auto_commit()` implementations. A bug in the real `run_tests` (e.g., wrong test detection) would not be caught. |
| Missing edge cases | `run_tests()` → `None`, `run_tests()` exception, test timeout, `run_command` verification bypass, `confirm=False` auto-commit without verification |

---

## Summary

| Finding | Status | Severity | Confidence |
|---------|--------|----------|------------|
| F1 Loop exhaustion | **Fixed** | — (was High) | High |
| F2 Verification lifecycle | **Partially fixed** | — (was High) | High |
| F4 Persisted state | **Fixed** | — (was Medium) | High |

**Recommendation:** Do not approve automatically. Before implementation sign-off, DeepSeek should add tests for: `run_tests()` → `None`/exception, `run_command` verification bypass, and `confirm=False` auto-commit behavior. The `run_command` gap is narrow (run_command targets don't enter `state["edited"]`), but it should be documented as a known residual risk.

**No commits, pushes, or source modifications were made in this audit.**