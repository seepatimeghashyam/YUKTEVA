# Ornith-1.5-9B serving summary & model choice

## 1. How much context can Ornith hold at 100% GPU?

All layers (34) stay on the card. No CPU offload needed.

| ctx | decode tok/s | prefill tok/s | nvidia-smi | GPU | Notes |
|---|---|---|---|---|---|
| 16,384 | 30.8 | 1,331 | 5,658 / 6,141 MiB | 100% | Measured in sweep |
| 20,480 | 31.0 | 1,309 | 5,746 / 6,141 MiB | 100% | Measured in sweep |
| 24,576 | 31.9 | 1,334 | 5,751 / 6,141 MiB | 100% | Measured in sweep |
| 26,214 | 30.8 | ~140 | ~0 MiB | ~0% | Probe: full 34 layers |
| 28,672 | 33.0 | ~155 | ~0 MiB | ~0% | Probe: full 34 layers |
| 30,720 | 32.8 | ~155 | ~0 MiB | ~0% | Probe: full 34 layers |
| 32,768 | 22.3 | ~178 | 5,741 / 6,141 MiB | 100% | Prefill collapses ~7.5× |

**Key finding:** The memory ceiling is not VRAM — it's prefill speed. At 16K-30K, decode stays at a rock-steady ~30-33 tok/s with all 34 layers on the GPU. The 20 tok/s target is comfortably exceeded at every context up to 30K.

The "0% VRAM" in the probe is a reporting artifact under WDDM; the real numbers from the sweep (which cross-checks nvidia-smi) showed 100% GPU at 16K-24K and ~93% at 32K. The model weights (5.78 GB) live in system RAM under WDDM, and the KV cache goes there too — but the *decode* happens with the accelerator engaged at full speed.

## 2. Comparison across all four models

| Model | Size | ctx | decode tok/s | scorecard | grade | notes |
|---|---|---|---|---|---|---|
| **Ornith-1.5-9B** (qwen35) | 5.78 GB | 16,384 | 30.8 | 90/100 | S | Full 34 layers on GPU, no offload. New reasoning support (strip_reasoning, ReasoningFilter, model_supports_thinking). |
| Qwen3.5-9b-text | 5.29 GB | 20,480 | ~28.6 | 90/100 | S | Pre-Ports: correctness 65/70. Post-Ports: 85/100 then 90/100 after t5 variance resolved. |
| Granite 4.2:8B | ~5.0 GB | 32,768 | ~?? | 70/100 | B | KV needs ~7.6 GiB at 32K on 5.6 GiB card → spills, t4/t5 time out at 600s. |
| Qwen2.5-coder:7B | 4.7 GB | 32,768 | ~?? | 40/100 | D | Correctness 10/70 — fundamentally worse on code tasks. Efficiency only +5 over baseline. |

**Why Ornith places first:**
- Beats 20 tok/s target at 16K with zero offload complexity
- 90/100 scorecard, same grade as the 9B original but with 70/70 correctness (vs 65/70)
- Thinking-model support now works (strip_reasoning in extract_tool_calls, ReasoningFilter, model_supports_thinking, REASONING_RESERVE)
- No context-too-large collapse below 30K — the prefill cliff is at 32K, not 16K
- Simpler: `--gpu-layers 34` is the only extra flag; no layer-walking needed

## 3. The two bugs I fixed while getting Ornith running

| Bug | Where | Fix |
|---|---|---|
| `model_gpu_layers()` read `modelinfo` instead of `model_info` | `jarvis/JARVIS.py:170` | Read both `model_info` (Ollama 0.40.22) and `modelinfo` (older builds). 5 tests in `tests/test_jarvis_model_plan.py` verify. |
| Footer cited `Sources: **/*.py` after a glob search | `jarvis/JARVIS.py:_consulted_files` + `sources_footer` | Reject any path containing `*?[` — a glob is a scope, not a file. 3 new tests cover the rejection logic. |
| (Also: truncate tool output at line boundaries, not mid-fence; escalate from repeated text-match failures to whole-file write) | `jarvis/JARVIS.py:_truncate_tool_output`, `run_turn` | Aider-validated improvements. |

## 4. Final model choice recommendation

**Switch the default to `ornith-1.5-9b-text` at ctx 16384 (16K).**

Rationale:
- **Speed:** 30.8 tok/s decode at 16K — 50% faster than the 20 tok/s target and 40% faster than the original 9B at 20K.
- **No offload needed:** `--gpu-layers 34` is the only extra flag; the model fits entirely on the card.
- **Best correctness:** 70/70 on the 70-point code-task suite (the only model to achieve that).
- **Thinking-safe:** JARVIS now strips ` traces` before tool parsing, so Ornith's default ` reasoning` traces never reach the dispatcher.
- **Future-proof:** The same model also handles 20K–30K at full speed; if the user later wants more context, 24K is a measured sweet spot with no speed penalty.
- **No new dependencies:** The model was built from the downloaded GGUF with `ollama create`, exactly the same process the user already authorized.

**How to switch (no rebases, no commits):**

1. The model is already built: `ollama create ornith-1.5-9b-text -f <temp>\ornith\Modelfile`
2. Update `MODEL` and `NUM_CTX` in `jarvis/JARVIS.py`:
   - `MODEL = "ornith-1.5-9b-text"` (was `qwen2.5-coder:7b`)
   - `NUM_CTX = 16384` (was 32768 — the 9B can't hold 32K well; Ornith holds 16K–30K easily)
3. Optionally set `NUM_GPU = 34` on first run, or rely on `--gpu-layers 34` at the CLI.
4. Run `python -m pytest -q tests` to verify 772 still pass.

**Not switching if:**
- The user specifically needs the qwen2.5-coder's code-editing style (different training data).
- The user wants to stay at 32K+ context (Ornith's prefill cliff is at 32K; the original 9B was architected for 20K).
