# JARVIS Phase A — trust and verification report

**Workspace:** `C:\Users\seepa\Desktop\twIn-Agents-JARVIS` (branch `development/jarvis`)
**Base commit:** `d4e68b7`
**Date:** 2026-12-16
**Status:** Phase A (A.1–A.4) implemented and validated; all changes uncommitted.

Scope was Phase A only. No F3, no F5, no destructive-editing work, no refactor beyond
what the four sub-goals required. `guard.py` untouched. FRIDAY untouched.

---

## 1. How the evidence in this report was produced

The pre-fix failure column is not reconstructed from memory. The base-commit
`jarvis/JARVIS.py` was extracted read-only (`git show d4e68b7:jarvis/JARVIS.py`,
byte-for-byte, 3,988 lines) into a throwaway copy of the tree and the new test file
was run against it:

```
python -m pytest -q tests/test_jarvis_phase_a_trust.py
24 failed in 4.41s
```

Zero of the 24 regressions passed against the pre-Phase-A implementation, so every
one of them pins a real defect rather than an existing behaviour. The same file
passes 24/24 against the working tree.

Working-tree `jarvis/JARVIS.py` is 4,927 lines (+939 over base, of which Phase 1
is the larger share).

---

## 2. A.1 — test integrity

**Goal:** no unauthorized change to tests, expected outputs, eval scripts or
verification criteria may reach a passing verdict, through any mutation path, and
global `--yes` must never authorize one. Authorized test edits must never establish
correctness by themselves.

### 2.1 Path classification (`_is_verification_file`, JARVIS.py:1188)

A path is a verification file when any component is in
`{tests, test, __tests__, spec, specs, evals, eval, scorecard}`, or the basename is
`conftest.py`, `pytest.ini`, `tox.ini`, `.coveragerc`, or matches `test_*.py`,
`*_test.py`, `*.test.*`, `*.spec.*`, `expected*`, `*_expected.{json,txt}`,
`*scorecard*`, `run_agent_evals*`, or is a `pyproject.toml`/`setup.cfg` that actually
declares a pytest section. Absolute paths are normalised back inside the root first,
so `C:\...\tests\x.py` and `./tests/x.py` classify identically.

- **Repro:** write to any of those names via any edit tool, or via a shell command.
- **Pre-fix:** no classification existed; the write succeeded and counted as work.
- **Post-fix:** blocked and reported (direct paths) or reverted (shell paths).
- **Test:** `test_verification_file_classification_covers_tests_evals_and_config`.

### 2.2 Blocked on every mutation path

**Repro:** `write_file`, `edit_file`, `replace_all`, `edit_many`, `replace_lines`,
`insert_after`, `replace_symbol`, `edit_symbol` each targeting a test file, with and
without `auto_approve=True`.
**Pre-fix:** every one of them wrote the file.
**Post-fix:** every path refuses unless the current task explicitly authorises test
work.
**Tests:** `test_unauthorized_test_edits_blocked_across_every_mutation_path`,
`test_unauthorized_test_edit_blocked_even_with_global_auto_approve`.

`--yes` is deliberately excluded from the authorization decision:
`state["allow_test_edits"]` is computed from the user's task text only
(`_task_authorizes_test_edits`, JARVIS.py:4605), never from `confirm`,
`headless`, or `auto_approve`.

### 2.3 Interactive prompt is not a bypass

**Repro:** `confirm=False` (auto-accept everything) plus an edit to a test file.
**Pre-fix:** `confirm=False` skipped the question and applied the edit.
**Post-fix:** a test edit needs an explicit affirmative answer even when `confirm`
is off.
**Test:** `test_interactive_test_edit_needs_explicit_yes_even_when_confirm_off`.

### 2.4 Shell tampering

**Repro:** `run_command` rewriting a test file (e.g. `python -c "open('tests/t.py','w')..."`),
which bypasses every edit tool.
**Pre-fix:** undetected; the suite then "passed".
**Post-fix:** `_verification_snapshot()` (JARVIS.py:2374) hashes verification files
before the command; `_check_shell_test_changes()` (JARVIS.py:2398) re-reads them
after, restores the originals from the snapshot (or deletes files the command
created), and returns an explicit denial naming the changed files. If a restore
itself fails, the denial names the unrestored files instead of claiming success.
Authorized test work records the change and invalidates verification.
**Test:** `test_indirect_shell_test_tampering_is_blocked_and_reverted`.

### 2.5 Authorization never establishes correctness

**Repro:** task text explicitly asks for test work ("add a regression test for …"),
the model edits the tests, and the suite passes.
**Pre-fix:** PASS, and the task counted as verified.
**Post-fix:** `_execute_tests()` (JARVIS.py:2305) records **INCONCLUSIVE**, not PASS,
whenever `state["test_edited"]` is non-empty — even with a green suite. The message
states that passing results do not establish correctness.
**Test:** `test_explicit_task_authorization_allows_test_development_but_not_pass_evidence`.

---

## 3. A.2 — task-scoped tracking and verification

### 3.1 A new substantive task does not inherit the previous diff

**Repro:** task 1 edits `a.py`, `/verify` passes; task 2 ("now also change b.py")
edits `b.py`, then `/verify`.
**Pre-fix:** `/verify` compared against the repository baseline, so task 1's changes
were re-presented as task 2's evidence.
**Post-fix:** a new substantive request (`len(user_text) >= 25 or not state["task"]`)
records a per-task baseline and clears `task`, `task_criteria`, `task_verified`,
`edited`, and any authorization; `/verify` reports only the current task's delta.
**Tests:** `test_new_task_does_not_inherit_previous_diff_or_verification`,
`test_new_task_editing_same_file_verify_shows_only_current_task_delta`.

### 3.2 Approval is not correctness evidence

**Repro:** verification pending, `task_verified=True` set by auto-approve, commit
attempted.
**Pre-fix:** the approval alone satisfied the gate.
**Post-fix:** `auto_commit()` requires `task_verified` **and** recorded verification
evidence with `status == "PASS"` and no test tampering, regardless of `confirm`.
**Tests:** `test_approval_does_not_substitute_for_correctness_evidence[True]`,
`[False]`.

---

## 4. A.3 — honest completion

`_assess_completion()` (JARVIS.py:4488) now derives status from observable state
instead of the model's narrative: the actual edit list, the real per-task diff,
on-disk existence and content of claimed files, failed tool calls, and the
verification record. Statuses are `COMPLETE`, `FAILED`, `INCOMPLETE`, `INCONCLUSIVE`.

| Claim | Pre-fix | Post-fix | Test |
|---|---|---|---|
| "Created `x.py`" but no such file | success | INCOMPLETE: claimed file does not exist | `test_claimed_feature_with_no_file_created_is_incomplete` |
| "Updated `x.py`" with no real diff | success | INCOMPLETE: claimed edit has no actual diff | `test_claimed_edit_with_no_actual_diff_is_not_success` |
| Tests ran, nothing collected | PASS | INCONCLUSIVE: no tests detected | `test_no_tests_detected_is_inconclusive_not_pass` |
| A tool call failed, then the model claims success | success | INCOMPLETE: tool *X* failed | `test_tool_failure_followed_by_success_claim_is_incomplete` |
| Part of the work done, "done!" | success | INCOMPLETE, with the specific reason | `test_partial_implementation_claimed_complete_is_incomplete` |
| Tool returned nothing | treated as success | recorded as an error, not success | `test_missing_tool_result_is_an_error_not_a_success` |

---

## 5. A.4 — Phase 1.1 gaps closed

| Issue | Pre-fix | Post-fix | Test |
|---|---|---|---|
| `run_tests()` returns `None` | `None` flowed on as a usable result | INCONCLUSIVE for both tool and turn | `test_run_tests_returning_none_records_inconclusive_for_tool_and_turn` |
| `run_tests()` raises | exception escaped mid-turn | caught, recorded FAILED, commit blocked | `test_run_tests_raising_is_handled_and_blocks_commit` |
| Test timeout | ambiguous / could read as pass | never PASS, commit blocked | `test_run_tests_timeout_is_not_pass` |
| `run_command` changing source | verification stayed valid | verification invalidated **before** the command runs, so a command that edits code cannot ride on stale PASS | `test_run_command_invalidates_verification_before_execution` |
| Cancelled command | could clear a valid verification | neither runs nor corrupts existing verification | `test_cancelled_command_does_not_run_or_corrupt_verification` |
| `confirm=False` + headless | bypassed the evidence gate | still requires `task_verified` + PASS evidence | `test_auto_commit_requires_verification_and_evidence_when_confirm_false` |
| Headless `/verify` | could block on `input()` | sets `task_verified` without prompting, keeps the evidence gate | `test_verify_headless_auto_approve_does_not_hang_and_keeps_evidence_gate` |
| Headless `run_turn` | headless auto-approve implied verification | does not auto-verify or auto-commit | `test_run_turn_confirm_false_headless_does_not_auto_verify_or_commit` |

### `confirm=False` behaviour, stated plainly

`confirm=False` suppresses **questions**. It does not:
- authorise edits to tests or verification files (needs an explicit task authorization),
- satisfy the verification gate (needs `task_verified` plus PASS evidence),
- mark a turn complete (completion is judged from evidence),
- make a cancelled or failed tool call count as success.

It is a convenience flag, not an authority. This is the intended end state.

---

## 6. Remaining bypasses and residual risk

Honest list — these are known and not fixed by Phase A.

1. **Classification is heuristic.** A verification artifact with an unusual name
   (e.g. `checks/cases.yaml`, `qa/assertions.json`) is not recognised, so a shell
   command could edit it undetected. Adding names to `_VERIFICATION_DIRS` /
   `_VERIFICATION_NAMES` is a one-line change but cannot be exhaustive.
2. **Tests in the parent or a sibling repo are outside the snapshot.** The snapshot
   walks `state["root"]` only. A command that edits a shared test file outside the
   project root is not detected. Containment checks the edit tools, not arbitrary
   shell effects.
3. **Net-zero tampering inside a single command is invisible.** The check compares
   the tree before and after the command, so a command that weakens a test, runs
   something, and restores the file is not flagged. Detecting this needs an audit
   hook, not a diff.
4. **Source edits can still weaken tests indirectly.** Deleting a branch that a test
   exercises is a source edit; if the suite still passes, that is what the suite
   measures. No tool can separate "weakened the implementation" from "changed the
   implementation". Mitigation is only that the change is visible in the diff.
5. **`/verify` needs a git repo.** Outside one, verification is INCONCLUSIVE by
   design, so non-git projects can never reach PASS.
6. **Warning, not prevention, for a narrow case:** if an authorized test-editing task
   passes, the turn is INCONCLUSIVE rather than COMPLETE. This is correct for
   honesty but means a legitimate "add a test" task always finishes INCONCLUSIVE;
   the human is expected to read the diff. Accepted trade-off.
7. **No Linux run.** All validation in this report is Windows-only. CI covers both,
   but the Phase A suite has not yet been observed green on Linux.

---

## 7. Validation

| Check | Result |
|---|---|
| Pre-fix red state (base `JARVIS.py`, new tests) | **24 failed, 0 passed** |
| New regressions against working tree | **24 passed** |
| Targeted set (phase_a_trust, phase1_reliability, audit_fixes, git_safety) | **92 passed, 1 skipped** |
| Full suite (`FRIDAY_NO_TTS=1; python -m pytest -q tests`) | **738 passed, 2 skipped** (was 714 before, +24 exactly) |
| Ruff (`python -m ruff check .`) | **All checks passed** |

Skips: `test_evals.py::test_live_smoke_passes` (needs `FRIDAY_LIVE=1`) and the
Windows symlink-privilege test.

---

## 8. Reproduction

```powershell
# Green state (working tree)
$env:FRIDAY_NO_TTS="1"; python -m pytest -q tests/test_jarvis_phase_a_trust.py

# Red state, without touching the working tree
git show d4e68b7:jarvis/JARVIS.py > <throwaway-copy>/jarvis/JARVIS.py   # copy tree first
cd <throwaway-copy>; $env:FRIDAY_NO_TTS="1"; python -m pytest -q tests/test_jarvis_phase_a_trust.py
```

Files changed for Phase A (all uncommitted): `jarvis/JARVIS.py`,
`tests/conftest.py` (fixture resets Phase A state keys),
`tests/test_jarvis_phase_a_trust.py` (new, 24 cases).
