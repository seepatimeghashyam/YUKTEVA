# Research Handoff — JARVIS Coding Model Replacement

**twIn Agents — Independent AI Model Research Engineer**
**Date:** 15 December 2026
**Status:** Research complete. Ready for review. No implementation, no model downloads, no source changes.

## Deliverables in this workspace

| File | Purpose |
|------|---------|
| `MODEL_RESEARCH_2026-12-15.md` | Full model-by-model research report (11 candidates, benchmarks, memory estimates, ranked top 5, Granite vs Qwen2.5-Coder 7B analysis) |
| `MODEL_BENCHMARK_PLAN.md` | Controlled benchmark procedure and scoring methodology for comparing candidates against JARVIS's scorecard |
| `AUDIT_INTEGRATION_RISK.md` | Cross-agent integration risk matrix (FRIDAY × JARVIS × guard.py) |
| `AUDIT_JARVIS_PHASE1_2026-12-15.md` | Independent audit of JARVIS Phase 1 implementation (F1/F2/F4) |
| `AUDIT_FOLLOWUP_2026-12-15.md` | Follow-up audit (discrepancy resolution, implementation review status) |
| `JARVIS_AUDIT_2026-12-16.md` | JARVIS code audit — bugs, reliability issues, improvement recommendations (root cause of 40/100 scorecard score) |
| `FRIDAY_AUDIT_2026-12-16.md` | FRIDAY code audit — bugs, reliability issues, improvement recommendations (root cause of poor edit reliability) |
| `validate.py` / `test_validate.py` | Validation harness (21 tests passing, ruff clean) — verifies FRIDAY/JARVIS worktree state |
| `reports/validate_20261215_161209.{json,md}` | Latest validation run: FRIDAY 834 passed/1 skipped PASS; JARVIS 714 passed/2 skipped PASS |

## Key research finding (model replacement)

**Do not replace Qwen2.5-Coder 7B with Granite 4.2 8B without benchmark validation.** Granite 4.2 8B is a side-grade at best (SWE-bench Verified 47.67%, Terminal-Bench 20.56%, thinking mode, agentic RL) but needs CPU offload on our 6 GB VRAM hardware and is untested with JARVIS's tool schema.

**Ranked top 5 candidates:**
1. Qwen3-Coder 30B-A3B (`qwen3-coder:30b`, Q4_K_M) — best overall coding-agent, CPU offload required (~19GB)
2. Qwen2.5-Coder 7B (`qwen2.5-coder:7b`, Q4_K_M) — best under 6 GB VRAM, keep as baseline
3. Qwen2.5-Coder 14B (`qwen2.5-coder:14b`, Q4_K_M) — best value, same family as baseline, CPU offload
4. IBM Granite 4.2 8B (`granite4.2:8b`, Q4_K_M) — side-grade, light CPU offload
5. Qwen3.5 9B — generalist reasoning, not code-specialized, lower priority

**Should we replace Qwen2.5-Coder 7B with Granite 4.2 8B?** No — not without head-to-head benchmarking first using JARVIS's scorecard.

## Hardware constraints (RTX 4050 Laptop, 6 GB VRAM, 16 GB RAM)

- Only Qwen2.5-Coder 7B Q4_K_M fits comfortably in VRAM (~4.7GB weights).
- Granite 4.2 8B Q4_K_M (~5.35GB weights) and Qwen3.5 9B (~5.3GB) barely fit; need CPU offload at 32K context.
- Qwen2.5-Coder 14B (~9GB), Devstral Small 2 24B (~15GB), gpt-oss-20b (14GB MXFP4), Qwen3-Coder 30B (~19GB) all require CPU offloading into 16 GB system RAM; Qwen3-Coder 30B may exceed comfortable system-RAM limits at long context.
- Ollama boot-race can leave CPU-only mode; verify `ollama ps` (`size_vram == size`) before any benchmark run.

## Related audit context (for the reviewer)

- JARVIS Phase 1 (F1/F2/F4) implemented and audited: 714 tests passed, ruff clean. F1 fixed, F4 fixed, F2 partially fixed (run_command verification bypass noted as residual risk).
- FRIDAY evidence-ledger work complete: 805 tests passed previously; C9–C18 audit awaits MiMo's handoff.
- `guard.py` is the shared security layer; untouched in this research stage. Any `guard.py` change must re-run both full suites (FRIDAY 834 + JARVIS 714).

## Benchmark Complete — Model Replacement Decision

**Granite 4.2 8B vs Qwen2.5-Coder 7B: both score 40/100 (Grade D) on JARVIS's 6-task core scorecard.** Identical results on all 6 tasks — only `locate_symbol` passes; bug fix, implement, rename, refactor, and explain all fail for both models.

**Root cause:** The limitation is JARVIS orchestration, not model capability. Both models fail on write tasks (edit, implement, rename, refactor) because the model narrates without reliably calling edit tools, and there are stale-read guard gaps, missing cross-round tool deduplication, and scoring bias toward any tool call over correct tool selection.

**Recommendation: Retain Qwen2.5-Coder 7B.** No model replacement is warranted. Fix the orchestration issues first (see `JARVIS_AUDIT_2026-12-16.md` P1 priorities), then re-benchmark.

## Next Step (Awaiting Review)

Both code audits are complete:

**JARVIS** (`JARVIS_AUDIT_2026-12-16.md`):
1. Add stale-read guards to `replace_lines`/`insert_after` (and `edit_file`)
2. Lower destructive-edit threshold from 40% to 70%
3. Add cross-round tool-call deduplication
4. Penalize wrong tool selection in `_score_reply`

**FRIDAY** (`FRIDAY_AUDIT_2026-12-16.md`):
1. Add `expect_sha` to `write_text_preserve()`, verify before write in `write_file`
2. Add post-write persistence verification + rollback via backup
3. Add `edit_file(path, old, new)` with exact-text matching + stale-read guard
4. Add `_invalidate_verification()` before `run_command` execution

Then re-run the full test suite (`python -m pytest -q tests`) in both workspaces, followed by ruff in both. If all green, orchestration fixes are validated; model replacement remains unnecessary.

No commits, pushes, merges, or rebases performed in this research stage.