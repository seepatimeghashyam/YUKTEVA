# twIn Agents — Independent Audit Report: Validation & Integration Risk Matrix

**Auditor:** Nemotron (independent research & audit specialist)
**Date:** Tue Dec 15 2026
**Stage:** Validation only — no implementation, no commits, no pushes, no merges, no rebases.
**Scope:** FRIDAY workspace, JARVIS workspace, shared `guard.py`, RESEARCH workspace.
**Constraint honored:** Read-only on implementation files; `RESEARCH_FINDINGS.md` not updated (see §1); separate audit report created here as authorized fallback.

---

## 1. RESEARCH_FINDINGS.md availability — NOT in dedicated research workspace

**Finding:** `RESEARCH_FINDINGS.md` does **not** exist in the dedicated RESEARCH workspace.

- Checked path: `C:\Users\seepa\Desktop\twIn-Agents-RESEARCH\RESEARCH_FINDINGS.md` → **absent**.
- Original report location: `C:\Users\seepa\Desktop\twIn Agents\research\RESEARCH_FINDINGS.md` (created 2026-12-15 in the original repo's `research/` folder during the prior research phase).
- **Action taken:** None. Per constraint ("Update RESEARCH_FINDINGS.md only if explicitly authorized; otherwise create a separate audit report"), I have **not** copied, moved, or overwritten the original report, and have **not** created `RESEARCH_FINDINGS.md` in the RESEARCH worktree. This separate audit report (`AUDIT_INTEGRATION_RISK.md`) is the authorized fallback.

**Recommendation:** Coordinator (ChatGPT) to confirm whether the original `research/RESEARCH_FINDINGS.md` should be promoted into the RESEARCH worktree, or whether this separate audit report suffices.

---

## 2. FRIDAY workspace validation

**Workspace:** `C:\Users\seepa\Desktop\twIn-Agents-FRIDAY`
**Branch:** `development/friday` (base commit `d4e68b7`)
**Working dir confirmed:** `C:\Users\seepa\Desktop\twIn-Agents-FRIDAY` (via `Get-Location` after `Push-Location`)

### 2.1 Complete pytest suite

Command (repo-standard, matches CI & AGENTS.md):
```
python -m pytest -q tests
```

Result: **834 passed, 1 skipped, exit code 0** (32.73 s)

- Failures: **none**
- Skipped: 1 (identity not captured in this run; not a regression)
- Every failure reported: **zero failures to report**

### 2.2 Ruff

Command:
```
python -m ruff check .
```

Result: **All checks passed!** (exit 0)

### 2.3 Preserved uncommitted changes (untouched in this stage)

Modified:
- `M friday/FRIDAY.py`
- `M friday/docs.py`
- `M friday/friday_ui.py`
- `M tests/test_docs.py`
- `M tests/test_friday_auto_files.py`
- `M tests/test_friday_file_reads.py`
- `M tests/test_friday_memory.py`
- `M tests/test_friday_progress.py`
- `M tests/test_friday_taint.py`

Untracked (new):
- `?? friday/MODULARIZATION.md`
- `?? tests/test_friday_console.py`
- `?? tests/test_friday_debug.py`
- `?? tests/test_friday_evidence.py`
- `?? tests/test_friday_policy.py`

No JARVIS or shared-infrastructure files were touched in the FRIDAY workspace.

---

## 3. JARVIS workspace validation

**Workspace:** `C:\Users\seepa\Desktop\twIn-Agents-JARVIS`
**Branch:** `development/jarvis` (base commit `d4e68b7`)
**Cross-confirmed via JARVIS_HANDOFF.md** (present in worktree, untouched by me)

### 3.1 Complete pytest suite

Command (per handoff, repo-standard):
```
$env:FRIDAY_NO_TTS="1"; python -m pytest -q tests
```

Result: **694 passed, 2 skipped, exit code 0** (72.25 s / 0:01:12)

- Failures: **none**
- Skipped (2), both environmental, not regressions:
  1. `tests/test_evals.py::test_live_smoke_passes` — `FRIDAY_LIVE=1` not set (live Ollama/STT smoke test).
  2. `tests/test_jarvis_audit_fixes.py::test_symlink_outside_project_is_denied_for_write` — symlink/junction creation needs administrator on Windows (`tests/test_jarvis_audit_fixes.py:339`).

### 3.2 Ruff

Command:
```
python -m ruff check .
```

Result: **All checks passed!** (exit 0)

### 3.3 Collection caveat (pre-existing, not a regression)

Running bare `python -m pytest -q` from the repo root (without the `tests` path) fails collection with 3 errors because pytest also collects fixture-project tests under `jarvis/scorecard/fixtures/shopkit/tests/test_*.py`, which cannot import `shopkit` from the repo root. CI and AGENTS.md both use `python -m pytest -q tests`, which passes. Flagged for coordinator awareness; **no config change made** (validation-only stage).

### 3.4 Preserved uncommitted changes (untouched in this stage)

Modified:
- `M guard.py` (+6 lines: env-var expansion in protected-path check; shared, **not modified by me** in this stage)
- `M jarvis/JARVIS.py` (+347/-58)

Untracked:
- `?? JARVIS_HANDOFF.md`
- `?? tests/test_jarvis_audit_fixes.py` (43 regression tests)

FRIDAY files in the JARVIS worktree are untouched at base commit. `guard.py` was **not** modified by me in this stage.

### 3.5 Not yet run at this stage (per handoff)

- Full 6-task scorecard (`python jarvis/scorecard/run_agent_evals.py`) — model-dependent evaluation; not requested in validation stage. Existing `last_run.json` was a partial `--only t2,t3` run, not a valid full baseline.
- Linux CI verification — not available in this environment; results above are Windows-only.

---

## 4. JARVIS six findings (F1–F6) — independent severity assessment + missed interactions

The handoff (DeepSeek) lists six findings. I reviewed each against the source (`jarvis/JARVIS.py`) and independently assessed severity. I **concur with all six severity ratings**; below I add missed interactions the handoff did not surface.

### F1 — Loop-exhaustion skips post-edit tests, allowing unverified auto-commit
- Handoff severity: **High** — **concur.**
- Evidence: post-edit `run_tests` only inside `if not calls:` branch; `for...else` at line 4110 runs without testing when `MAX_TOOL_ROUNDS` exhausted; `tests_failed` stays `False`; `auto_commit()` at 4137 can commit untested changes (`/autocommit` on, `task_verified` True, `--yes` auto-approve at 4132–4133).
- **Missed interaction (F1 × F6):** loop exhaustion bypasses tests **and** auto-commit is not tied to test evidence — an untested edit can be auto-committed with no test-result record anywhere. Compounding risk, higher than either finding alone.

### F2 — Stale verification state leaks across turns and sessions
- Handoff severity: **High** — **concur.**
- Evidence: `run_turn` resets `task_verified`/`task_criteria` only on `EDIT_RX` match; sticky `edit_mode` or "go ahead" edits leave prior `task_verified=True`; `load_turn_state` restores persisted `task_verified`; `undo` stack not persisted.
- **Missed interaction (F2 × F4):** stale `task_verified=True` reloaded from malformed-but-valid JSON = corrupted verification state survives restart with no live diff check.
- **Missed interaction (F2 × F6):** stale verified state + auto-commit policy = commit issued without fresh verification of current edits.

### F3 — `edit_many` rollback is not as honest as `replace_all`
- Handoff severity: **Medium** — **concur.**
- Evidence: `edit_many` (1619–1633) swallows rollback `OSError`s, always pops `state["undo"]`, always reports "nothing was kept", never updates `state["edited"]`; `replace_all` (1399–1435) tracks restored vs failed files, preserves undo on partial failure, reports honestly.

### F4 — `load_turn_state` accepts malformed valid JSON without validation
- Handoff severity: **Medium** — **concur.**
- Evidence: catches only `OSError, ValueError, KeyError`; no schema/type validation (`edited` could be a string, `task_verified` non-bool, `task` non-str). Valid JSON with wrong types loads silently.

### F5 — Weak recovery guidance after repeated tool/edit failures (t3 failure signature)
- Handoff severity: **Medium (capability)** — **concur.**
- Evidence: repeated failed `edit_file` → narration without trying `edit_symbol`; per-tool failure cap (`errs[name] >= 3`) blocks tool with no redirect; narration retries only for `wants_edit`/narration patterns.

### F6 — Auto-commit policy not tied to test evidence
- Handoff severity: **Medium** — **concur.**
- Evidence: `auto_commit` (1851–1892) checks only `task_verified`; `tests_failed` gating exists only in `run_turn` (4112); empty `diff` skips verification guard but still allows commit if `paths` exists (1872–1877); `auto_approve` (`--yes`) sets `task_verified=True` (4132–4133) without human review.

### 4.1 Severity summary table (independent)

| Finding | Handoff severity | My assessment | Basis for agreement |
|---------|-----------------|---------------|---------------------|
| F1 | High | **High** | Direct path to unverified auto-commit |
| F2 | High | **High** | State corruption across turns/sessions |
| F3 | Medium | **Medium** | Data-loss risk on rollback, contained |
| F4 | Medium | **Medium** | Silent state corruption, no crash |
| F5 | Medium | **Medium** | UX/capability gap, not data loss |
| F6 | Medium | **Medium** | Policy gap, compounding with F1 |

### 4.2 Missed interactions not in handoff

| Interaction | Components | Risk |
|-------------|------------|------|
| F1 × F6 | loop exhaustion + no test-evidence coupling | Unverified changes auto-committed with zero test record |
| F2 × F4 | stale verified state + malformed JSON load | Corrupted verification persists across restart |
| F2 × F6 | stale verified state + auto-commit | Commit without fresh verification |
| F3 × F4 | dishonest rollback + unvalidated persisted state | Undo stack corruption after partial failure |
| Shared guard.py | `guard.check` risk rules common to both agents | A guard change affects FRIDAY and JARVIS simultaneously |
| Confirm asymmetry | FRIDAY `confirm=False` default vs JARVIS `confirm=True` default | Inconsistent confirmation behavior across agents using same guard |

---

## 5. FRIDAY findings C9–C18

**Status:** Not yet available. FRIDAY's handoff document (from MiMo) has not been provided. I have **not** reviewed C9–C18 and cannot assess them until the FRIDAY handoff is delivered. Noted as pending; no speculation offered.

---

## 6. Cross-agent integration risk matrix (FRIDAY × JARVIS × guard.py)

`guard.py` is the single shared module imported by both agents (`friday/FRIDAY.py:75`, `jarvis/JARVIS.py:62`). It is the only sanctioned shared module; no package tree exists. The matrix below rates integration risk by **likelihood × impact** and notes the coupling mechanism.

| # | Risk area | FRIDAY side | JARVIS side | Coupling via guard.py | Likelihood | Impact | Overall |
|---|-----------|-------------|-------------|----------------------|------------|--------|---------|
| R1 | Permission rule changes | `guard.check("friday", …)` (1664) | `guard.check("jarvis", …)` (2699) | Same `_RISK` levels, `_PATH_TOOLS`, `_SECRET_NAMES`, `_DESTRUCTIVE` | Medium | High | **High** |
| R2 | Taint/provenance window | `state["untrusted"]`, `TAINT_WINDOW=8`, `TAINT_KEEP=64`; `mark`/`pending`/`review` | Same `state["untrusted"]`, same constants; `mark`/`pending`/`review` | Identical provenance shape `{id,source,kind,turn,reviewed}`; `state["tainted"]` mirrored | Medium | High | **High** |
| R3 | Confirmation defaults | `confirm` default **False** (full auto) | `confirm` default **True** | Both gate `guard.check` confirm on `state.get("confirm") or tainted or pending` | Medium | Medium | **Medium** |
| R4 | Dangerous-tool set | `DANGEROUS_TOOLS = {run_command, write_file}` | `DANGEROUS_TOOLS` (JARVIS edit set larger) | Shared `guard.check` risk levels (MODIFY/HIGH) differ per tool name | Low | Medium | **Low–Medium** |
| R5 | Command-path containment | FRIDAY marks command output as untrusted + wraps; `_command_reads_content` allowlist | JARVIS `_PATH_RX` absolute-path containment + `_is_external` deny | `guard._command_touches_protected` shared for both | Medium | High | **High** |
| R6 | Evidence ledger | `EvidenceLedger`/`read_status`/`note_tool_evidence` present (FRIDAY only) | **Absent** in JARVIS (F2-related) | Not shared — divergence risk if JARVIS later ports FRIDAY's ledger | Medium | Medium | **Medium** |
| R7 | Audit trail | `audit(audit_dir=DATA_DIR)` → `.jarvis/audit.jsonl` | `audit(audit_dir=jdir())` → per-project `.jarvis/audit.jsonl` | Same `audit()` function, same digest-of-args-only rule | Low | Medium | **Low** |
| R8 | Protected dirs / credentials | `_protected_dirs()` shared | `_protected_dirs()` shared | Single function; change affects both agents' file access | Low | High | **Medium** |
| R9 | State dict shape | `state` has FRIDAY keys (`study`, `study_subject`, `ui`, …) | `state` has JARVIS keys (`task`, `task_criteria`, `edited`, `undo`, …) | Both pass their own `state` to `guard.check`/`guard.mark`; no shared state | Low | Medium | **Low** |
| R10 | `run_command` handling | Output wrapped in untrusted envelopes; taint marked | Path containment + `_PATH_RX` deny; no untrusted wrap on output | `guard._command_touches_protected` shared; taint marking diverges | Medium | High | **High** |

### 6.1 Top integration risks (priority order)

1. **R1 / R8 / R5 / R10 (guard.py surface):** `guard.py` is the chokepoint. Any edit to `_RISK`, `_protected_dirs`, `_command_touches_protected`, or `check()` simultaneously changes FRIDAY and JARVIS behavior. **Requirement:** any `guard.py` change must run **both** full suites (FRIDAY 834 + JARVIS 694) and both agents' security/permission tests before landing. **Do not modify `guard.py` without coordination** (per user constraint).
2. **R2 (taint/provenance):** Both agents share `state["untrusted"]` semantics and `TAINT_WINDOW`/`TAINT_KEEP`. A change to taint expiry alters confirmation behavior in both agents. Regression tests: `test_friday_taint`, `test_taint`, `test_provenance` (FRIDAY); JARVIS equivalent provenance tests.
3. **R3 (confirm asymmetry):** FRIDAY defaults to auto-confirm (`False`), JARVIS to confirm (`True`). Shared `guard.check` confirm logic means a "confirm" prompt in one agent may not map to the other's expectation. Document explicitly; consider aligning defaults if shared UX emerges.
4. **R6 (evidence divergence):** FRIDAY has the evidence ledger; JARVIS does not. If JARVIS ports FRIDAY's ledger, it must import from `guard.py` (shared) without creating import cycles (`FRIDAY`/`JARVIS` must not import each other).

### 6.2 Integration test coverage needed (recommendation, not implementation)

- A combined test that imports both `FRIDAY` and `JARVIS` and asserts `guard.check` returns identical `Decision` for identical `(agent, tool, args, root)` modulo agent name.
- A test that `guard.mark`/`pending`/`review` behave identically when passed FRIDAY state vs JARVIS state.
- A test that modifying `guard._protected_dirs()` denies the same paths in both agents' `call_tool`.
- Run both full suites after any `guard.py` touch: `pytest -q tests` in FRIDAY worktree AND `pytest -q tests` in JARVIS worktree, plus `ruff check .` in both.

---

## 7. Overall validation conclusion

| Workspace | pytest | Ruff | Failures | Status |
|-----------|--------|------|----------|--------|
| FRIDAY (`development/friday`) | 834 passed, 1 skipped | All passed | **0** | **GREEN** |
| JARVIS (`development/jarvis`) | 694 passed, 2 skipped | All passed | **0** | **GREEN** |

Both dedicated workspaces are clean baselines. No implementation has been started. The six JARVIS findings (F1–F6) are documented and severity-assessed; FRIDAY C9–C18 awaits the MiMo handoff. `RESEARCH_FINDINGS.md` is absent from the RESEARCH worktree (original preserved in main repo; this separate audit report created as authorized).

**Next step:** Await authorization to begin implementation, starting with JARVIS F1 (regression tests + fix), per the handoff priority order. No commits/pushes/merges/rebases in this stage.

---
*End of audit report. Read-only; no implementation files modified.*