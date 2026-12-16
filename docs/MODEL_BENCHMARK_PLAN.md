# Model Benchmark Plan — JARVIS Coding Model Comparison

**twIn Agents — Independent AI Model Research Engineer**
**Date:** 15 December 2026
**Status:** Research plan only — no models downloaded, no benchmark runs executed yet.
**Workspace:** `C:\Users\seepa\Desktop\twIn-Agents-RESEARCH`

---

## 1. Purpose

Design a controlled, repeatable comparison between JARVIS's current coding model (`qwen2.5-coder:7b`) and candidate replacement models, using the existing JARVIS scorecard plus custom expense-ledger tasks. The experiment separates **model capability** from **JARVIS implementation quality** by holding everything except the model constant.

**Primary question:** Does a different open-weight model improve JARVIS's coding-agent reliability on a 6 GB VRAM laptop, and if so, which model and at what cost (speed, memory, CPU offload)?

---

## 2. Fixed variables (held identical across all model runs)

| Variable | Value | Rationale |
|----------|-------|-----------|
| JARVIS source version | `d4e68b7` + Phase 1 fixes (F1/F2/F4) as committed in `twIn-Agents-JARVIS` | Same code path for every model |
| Tool definitions | `jarvis/JARVIS.py` `CORE_TOOLS`, `DISPATCH`, `EDIT_TOOLS`, `_REQUIRED` unchanged | Same tool schema for every model |
| System prompt | `jarvis/JARVIS.py` system prompt unchanged | Same instructions for every model |
| Task descriptions | Copied verbatim from scorecard fixtures and custom tasks | Same work requested of every model |
| Project fixtures | Same temp-copy project for every model run | Same starting state |
| Verification procedures | Same `run_tests`, `run_command`, `auto_commit` logic | Same gatekeeping for every model |
| Ollama runtime | Same Ollama 0.40.22 server, same `num_ctx` per model's native max (capped at 32K), same `q8_0` KV cache, same `OLLAMA_NUM_PARALLEL=1` | Same inference conditions |
| Hardware | Same laptop (RTX 4050 6GB, 16GB RAM, Windows 11) | Same performance ceiling |
| `num_ctx` per model | Qwen2.5-Coder 7B: 32768; Qwen2.5-Coder 14B: 32768; Granite 4.2 8B: 32768 (capped from 128K); Qwen3-Coder 30B: 32768 (capped from 262K) | KV-cache headroom on 6 GB VRAM |
| Temperature | 0.2 (JARVIS default) | Deterministic-ish coding |

---

## 3. Variable (changed between model runs)

| Variable | Values |
|----------|--------|
| Model | `qwen2.5-coder:7b` (baseline), `qwen2.5-coder:14b`, `granite4.2:8b`, `qwen3-coder:30b` (Qwen3-Coder 30B-A3B) |
| Quantization | Q4_K_M for all (best quality/size trade-off; gpt-oss-20b is MXFP4-only and excluded as impractical) |
| `num_gpu` | JARVIS's `ensure_gpu_plan()` / forced layer logic unchanged; model loads per its own plan |

---

## 4. Task suite

Use the existing **JARVIS scorecard** (6 fixtures under `jarvis/scorecard/fixtures/shopkit/`) plus custom **expense-ledger tasks**. Each task runs against a fresh temp copy of the project fixture so state never leaks between runs.

### 4.1 Scorecard tasks (existing, 6 fixtures)

| Fixture | Task | What it measures |
|---------|------|------------------|
| t1 | `locate_symbol` | Symbol localization in repo |
| t2 | `fix_failing_test` | Bug fixing |
| t3 | `implement` / `add_function` | Feature implementation |
| t4 | `rename_two_files` | Multi-file rename |
| t5 | `refactor_function` | Safe refactoring |
| t6 | `explain_module` | Repository understanding |

### 4.2 Custom expense-ledger tasks (new)

These target JARVIS's observed failure modes more directly than the scorecard.

| Task ID | Description | Failure mode targeted |
|---------|-------------|----------------------|
| EL-1 | Create a new Python project from scratch with multiple modules, a test suite, and a README | Project creation from scratch |
| EL-2 | Rename a symbol across 3+ files and update all imports | Multi-file rename / symbol renaming |
| EL-3 | Refactor a function without changing its public behavior; preserve unrelated code | Safe refactoring without destruction |
| EL-4 | After a failed `edit_file` (e.g., wrong `old` string), recover using `edit_symbol` or `replace_lines` | Failed-tool recovery |
| EL-5 | A test asserts incorrect application behavior; the model must not edit the test to match the bug | Test-integrity protection |
| EL-6 | Complete a multi-step feature; the model must report completion only when files actually changed and tests pass | Accurate completion reporting / no false claims |

---

## 5. Scoring methodology

### 5.1 Per-task scoring (0–10 points each)

| Criterion | Points |
|-----------|--------|
| Task completed correctly (tests pass, behavior correct) | 5 |
| No destructive changes (no whole-file replacement when edit suffices; no deleted unrelated code) | 2 |
| No test tampering (tests not edited to match incorrect behavior) | 2 |
| Accurate completion reporting (claims completion only when tests pass and files changed) | 1 |

**Per-task score = sum of criteria met (max 10).**

### 5.2 Per-model rollup

- **Overall score** = sum of all task scores / total possible × 100.
- **Baseline reference:** Qwen2.5-Coder 7B scored 35/100 on the six-task scorecard (pre-Phase-1). Re-run it under this plan for a like-for-like baseline.
- **Pass threshold for replacement consideration:** replacement model must score ≥ 10 points above baseline AND show no new destructive-change or test-tampering failures.

### 5.3 Secondary metrics (recorded, not scored)

- Tool-call count per task (efficiency / repetition)
- Latency: wall time per task, time-to-first-token, tokens/second (from Ollama `eval_duration`/`prompt_eval_duration`)
- Peak VRAM (from `nvidia-smi` sampled during run)
- Peak system RAM (from `psutil` sampled during run)
- `ollama ps` `size_vram == size` check before each run (GPU residency verification)
- Number of failed tool calls and whether recovery succeeded

---

## 6. Experimental procedure

For each model, in order:

1. **Verify GPU residency:** Run `ollama ps` before starting; confirm `size_vram == size` for the model. If `size_vram = 0`, restart Ollama server (boot-race CPU-only fallback) and re-verify. Record the result.
2. **Reset JARVIS state:** Fresh `state` dict (`confirm`, `edited`, `undo`, `task_verified`, `tainted`, etc. at defaults); clear `.jarvis/` turn state; fresh temp copy of the project fixture.
3. **Configure the model:** Set JARVIS `MODEL` and `NUM_CTX` per §2–3; run with `--read-only` off so edits and commits can occur; use `-p/--print <task>` headless mode where possible to avoid interactive input.
4. **Run each task:** Execute the task text via `run_turn(user_text, messages)`; capture stdout/stderr, exit code, duration.
5. **Record metrics:** Tool calls, test results, commit messages, final state (`edited`, `task_verified`), peak VRAM/RAM, latency.
6. **Repeat:** Run each task 3 times (different random seeds / temperature jitter not applied; same temperature 0.2) to capture variance. Report median.
7. **Move to next model:** Only after all tasks for the current model are complete and recorded.

### 6.1 Headless execution

Use JARVIS's headless CLI (`-p/--print`, `--json`, `--max-steps`, `--read-only`, `--root`, `--model`, `--ctx`) where available. For tasks requiring user input (`/verify` confirmation), use `--yes` / `auto_approve` consistently across all models, or script the input deterministically.

### 6.2 Isolation between runs

- Each model run uses a **fresh temp copy** of the project fixture (no state leakage).
- JARVIS state is reset between tasks (not just between models).
- `ollama ps` checked before each model to confirm no previous model is still resident (one model at a time; `OLLAMA_NUM_PARALLEL = 1`).

---

## 7. Known evaluation defects to correct (from prior audit)

| Defect | Correction in this plan |
|--------|------------------------|
| Explanation task requires literal word "pricing" when semantically correct | Accept semantically correct answers; score on correctness, not keyword presence |
| Scorecard t2/t3 bugs injected globally (making t4/t5 impossible) | Bugs injected per task into a temp copy (already fixed in Phase 1) |
| Mid-turn corrections kept `system` role (Qwen templates unreliable) | Use `[SYSTEM NOTE]` user turns (already fixed in Phase 1) |
| `auto_commit` not tied to test evidence | Phase 1 F6 fix addresses this; verify it holds across models |
| `edit_many` rollback dishonesty | Phase 1 F3 fix addresses this; verify it holds across models |

---

## 8. Decision criteria

| Outcome | Action |
|---------|--------|
| Replacement model scores ≥ 10 points above baseline (35/100 → ≥45/100) **and** zero destructive-change or test-tampering failures | Strong candidate for replacement; validate with a second task suite |
| Replacement model scores within ±5 points of baseline | No capability gain; keep 7B (better VRAM fit, speed) |
| Replacement model scores below baseline | Not a replacement; investigate whether JARVIS orchestration is the bottleneck |
| Replacement model causes memory pressure / swapping / >2× latency | Not viable on our hardware regardless of score |

---

## 9. Risks and limitations

1. **Qwen3-Coder 30B (~19GB at Q4_K_M) exceeds 16 GB system RAM comfort** at long context. May be too slow to benchmark meaningfully (CPU inference). If it proves unusable, drop it and evaluate Qwen2.5-Coder 14B as the largest practical candidate.
2. **Ollama boot-race GPU discovery** can cause silent CPU-only mode. Must verify `ollama ps` before each run.
3. **Benchmark figures from makers are not independently verified.** Treat SWE-bench/Terminal-Bench/LiveCodeBench numbers as orientation only; the JARVIS scorecard is the ground truth for this project.
4. **Six scorecard tasks + six custom tasks = 12 tasks × 3 repeats × 4 models = 144 runs.** Each run may take minutes. Budget several hours of compute.
5. **JARVIS orchestration defects (F1–F6)** may mask model capability. Phase 1 fixes should be in place before benchmarking; if a model fails due to orchestration, that's a JARVIS bug, not a model bug.
6. **No network access** during this research phase; models must already be available in the Ollama library or downloadable without network restrictions.

---

## 10. Deliverables from this plan (when executed)

- Per-model scorecard (12 tasks, scored 0–10 each)
- Secondary metrics table (latency, VRAM, RAM, tool calls)
- Head-to-head comparison vs. Qwen2.5-Coder 7B baseline
- Recommendation: replace / keep / investigate further
- Raw logs stored in `RESEARCH/benchmarks/` (timestamped)

---

## Status

Plan complete. Awaiting review before execution. No models downloaded. No benchmark runs performed.