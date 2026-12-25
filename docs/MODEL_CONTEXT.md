# Model context defaults and local benchmark (E3)

The agents run local Ollama models on a modest GPU where only one model fits
at a time. Context windows are therefore explicit, per-model defaults in
`shared/model_config.py`, not values chosen by loading or probing another
model at runtime.

## Configured defaults

| Model | Agent / use | Default `ctx` | Basis |
| --- | --- | --- | --- |
| `qwen3.5-9b-text` | PARTH primary | 32768 | Existing measurement: ~30 tok/s generation holds through ~32k context (README also records ~28.6 tok/s at 20k) on the RTX 4050 Laptop 6 GB target. |
| `ornith-1.5-9b-text` | NALA | 25600 | Existing measurement: 100% GPU at 31.2 tok/s with all 34 layers (37.1 tok/s with 294 MB free and forced 29 layers). |
| `qwen3.5:4b` | PARTH vision / fallback | 32768 | Existing PARTH fallback window. OCR keeps its separate `OCR_NUM_CTX = 12288` and uses only the active vision model. |

`PARTH.NUM_CTX` and `NALA.NUM_CTX` read these defaults at import time. Unknown
model ids keep each agent's historical fallback instead of inheriting another
model's window. `model_config.context_for(model)` and
`model_config.benchmark_contexts(model)` are the single source of truth.

Changing a model in Settings still changes only the selected model for the
next turn; nothing auto-switches models, and OCR never loads a second model.

## Repeatable local benchmark

Run from the repository root on the target Windows machine with Ollama up:

```powershell
python PARTH/evals/ctx_bench.py
python PARTH/evals/ctx_bench.py --models qwen3.5-9b-text ornith-1.5-9b-text
python PARTH/evals/ctx_bench.py --model qwen3.5:4b --ctx 32k 42k 48k
```

- With no `--model`/`--models`, it benchmarks the configured models in
  `shared/model_config.py` one at a time, using each model's configured
  context set (default first, then two larger probes).
- Before every context run it unloads **all** loaded Ollama models, and after
  each model it unloads that model too. Two models are never loaded or
  generating at the same time.
- It only calls Ollama's API and writes a JSON report; it never changes the
  app's selected model, prefs, or `shared/model_config.py`.
- Models that are not installed are reported and skipped instead of failing
  the whole run.

Each row in `PARTH/evals/ctx_bench_results.json` records:

- `ps.processor` and `ps.context` — the actual loaded window/placement Ollama
  reports (`client.ps()` with `ollama ps` fallback), which can be smaller than
  the requested `num_ctx`;
- `speed` — `gen_tps`, `ttft_s`, `total_s`, plus per-probe `prompt_tps` and
  `total_s` latency;
- `vram` — `(used_mb, free_mb)` from `nvidia-smi`, and `ram` —
  `(used_mb, total_mb)` from Windows `GlobalMemoryStatusEx` (or
  `/proc/meminfo` on Linux);
- `probes` — needle-in-a-haystack pass/fail at the configured depths;
- `recommended_ctx` — largest context that passes every needle, stays 100%
  GPU, keeps ≥500 MB VRAM free, and retains ≥80% of the baseline generation
  speed.

After a model or Ollama upgrade, run the benchmark, review the report, and
update `MODEL_PROFILES` in `shared/model_config.py` by hand. Keep the measured
results and the reason for any default change in the commit message.
