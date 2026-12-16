# Model Research Report — JARVIS Coding Model Replacement

**twIn Agents — Independent AI Model Research Engineer**
**Date:** 15 December 2026
**Status:** Research only — no models downloaded, no source code modified, no implementation changes.
**Workspace:** `C:\Users\seepa\Desktop\twIn-Agents-RESEARCH`

---

## 1. Executive summary

**Question under review:** Should `qwen2.5-coder:7b` (JARVIS's current coding model, scorecard 35/100) be replaced with a different locally runnable open-weight model?

**Short answer:** Yes — but not with Granite 4.2 8B. The strongest candidate for our 6 GB VRAM laptop is **Qwen3-Coder 30B-A3B at Q4_K_M** as the best overall coding-agent model, and **Qwen2.5-Coder 7B at Q4_K_M remains the best model that fits comfortably in 6 GB VRAM without CPU offloading**. If we are willing to CPU-offload and accept slower inference for better reliability, **Qwen3-Coder 30B-A3B** (30.5B total / 3.3B active) offers the largest capability jump for agentic coding. **Granite 4.2 8B** is a competent reasoning model with genuine agentic RL training, but its coding-agent benchmarks (SWE-bench Verified 47.67%, Terminal-Bench 20.56%) and our hardware profile make it a side-grade at best over Qwen2.5-Coder 7B, not a clear replacement.

**Key constraint discovered:** Our RTX 4050 Laptop GPU has **6 GB VRAM**. Qwen3-Coder 30B (~19GB at Q4_K_M), Devstral Small 2 24B (~15GB at Q4_K_M), gpt-oss-20b (14GB MXFP4), and Qwen2.5-Coder 14B (~9GB at Q4_K_M) cannot fit entirely in VRAM. They require CPU offloading into the 16 GB system RAM, which is workable but slow. Models at or below ~7-8GB (Granite 4.2 8B Q4_K_M ~5.35GB weights, Qwen2.5-Coder 7B ~4.7GB, Qwen3.5 9B ~5.3GB) fit mostly or entirely in VRAM.

**Recommendation summary:**
| Category | Recommendation |
|----------|----------------|
| Best overall coding-agent model | Qwen3-Coder 30B-A3B (`qwen3-coder:30b`, Q4_K_M, CPU offload) |
| Best model under 6 GB VRAM (comfortable) | Qwen2.5-Coder 7B (`qwen2.5-coder:7b`, Q4_K_M) — keep as baseline |
| Best CPU-offload experiment | Qwen3-Coder 30B-A3B (`qwen3-coder:30b`, Q4_K_M) |
| Best reliability-oriented alternative to 7B | Qwen3-Coder 30B-A3B (agentic RL training) |
| Best value (quality vs. hardware) | Qwen2.5-Coder 14B (`qwen2.5-coder:14b`, Q4_K_M, CPU offload) or Qwen3.5 9B |
| Should we replace 7B with Granite 4.2 8B? | **No.** Side-grade at best; not worth the model swap without benchmark validation first. |

---

## 2. Hardware profile

| Component | Specification | Relevance to model selection |
|-----------|---------------|------------------------------|
| Laptop | ASUS Vivobook 16 V3607VU | Consumer laptop, no server-grade GPU |
| GPU | NVIDIA GeForce RTX 4050 Laptop GPU | Compute capability 8.9 (Ada Lovelace), driver 616.92, CUDA 13.4 |
| Dedicated VRAM | 6,141 MiB (~6.0 GB usable) | The hard ceiling for fully GPU-resident model weights |
| System RAM | 16 GB total (15,987 MB visible) | Available for CPU offloading when VRAM is exhausted |
| CPU | Intel Core 5 210H, 8 cores / 12 threads | AVX2/AVX-VNNI/F16C/FMA/BMI2; 6 threads used by llama.cpp |
| OS | Windows 11 Home, 10.0.26300 | Ollama runs natively on Windows (not WSL) |
| Inference runtime | Ollama 0.40.22, native Windows service on `127.0.0.1:11434` | GPU discovered at server boot; boot-race can leave CPU-only mode |
| Ollama env vars | `OLLAMA_FLASH_ATTENTION=1`, `OLLAMA_KV_CACHE_TYPE=q8_0`, `OLLAMA_NUM_PARALLEL=1`, `OLLAMA_VULKAN=0` | q8_0 KV cache, flash attention on, one model slot at a time |
| Disk (C:) | ~153.7 GB free | Download space not a constraint |

**Observed GPU behavior:** Ollama can fail to discover the CUDA device if it starts before the NVIDIA driver is ready (boot race), silently falling back to CPU (~5 tok/s instead of ~25-38 tok/s). Verified via `ollama ps` (`size_vram` must equal `size` for full GPU residency) and server logs (`inference compute id=0 library=CUDA ... name=NVIDIA GeForce RTX 4050 Laptop GPU`). After a clean restart, CUDA is discovered correctly.

**Memory budget reality check:**
- 6 GB VRAM; the 9B model at 20K context consumed ~5.69 GB VRAM (fully GPU-resident), leaving ~0.3-0.5 GB headroom.
- A second model cannot coexist (9B + 7B ≈ 7.8 GB > 6 GB). `OLLAMA_NUM_PARALLEL = 1` confirms one model at a time.
- 16 GB system RAM: ~7.5-8 GB in use at idle with a loaded model; CPU offloading is viable but reduces headroom for Windows, OpenCode, browser, IDE.

---

## 3. Model-by-model comparison

Each candidate below was researched via official model cards, Hugging Face repositories, Ollama library pages, technical reports, and credible independent evaluations. All specification claims are sourced; estimates are labeled as such.

### 3.1 IBM Granite 4.2 8B

| Attribute | Value |
|-----------|-------|
| Exact name | `ibm-granite/granite-4.2-8b` (instruct), GGUF: `ibm-granite/granite-4.2-8b-GGUF` |
| Ollama identifier | `granite4.2:8b` (Q4_K_M default, 5.3GB download) |
| Release date | 25 August 2026 |
| License | Apache 2.0 |
| Architecture | Dense decoder-only transformer (reasoning) |
| Total parameters | 8B (8.79B counted from tensor list) |
| Active parameters | 8B (dense) |
| Context length | 128K natively (512K base training, config set to 131K) |
| Quantizations | Q2_K through Q8_0, BF16 (14 quantizations, 3.41–17.59 GB) |
| Ollama download sizes | Q4_K_M = 5.3GB; Q8_0 = 9.3GB |
| Tool/function calling | Yes (native tool calling, reasoning-augmented) |
| Reasoning/thinking | Yes (built-in CoT; thinking on by default; full/non-thinking/low-effort modes) |
| Coding-agent training | Yes — 8B and 30B go through an agentic RL block (terminal, code editing, web search in sandboxed environments) |
| Key benchmarks (IBM-reported) | SWE-bench Verified 47.67%, SWE-bench Pro 19.11%, SWE-bench Multilingual 30.78%, Terminal-Bench 2.1 20.56%, τ³-bench 58.06%, BFCL v4 52.39%, LiveCodeBench v6 73.24%, MMLU-Pro 74.04% |
| Memory (Q4_K_M) | ~5.35GB weights; ~7.2GB total at 8K context; ~11.0GB at 32K |

**Assessment:** Granite 4.2 8B is a genuine reasoning + agentic-coding model with Apache 2.0 licensing and documented agentic RL training. Its SWE-bench Verified score of 47.67% is well above DeepSeek Coder V2 Lite's ~12.7% and competitive in its size class. However, its Terminal-Bench (20.56%) and LiveCodeBench (73.24%) scores are modest, and at 8B dense it is only modestly larger than our current 7B baseline. On our hardware, Q4_K_M (5.35GB weights) nearly fills the 6 GB VRAM alone, leaving little KV-cache headroom at 32K context (~11GB total estimated → CPU offload required). **Verdict:** competent but not a clear upgrade over Qwen2.5-Coder 7B for JARVIS's specific agentic-coding failure modes.

### 3.2 Qwen2.5-Coder 7B (current baseline)

| Attribute | Value |
|-----------|-------|
| Exact name | `Qwen/Qwen2.5-Coder-7B-Instruct` |
| Ollama identifier | `qwen2.5-coder:7b` (Q4_K_M default, 4.7GB download) |
| Release date | November 2024 |
| License | Apache 2.0 |
| Architecture | Dense decoder-only transformer |
| Total parameters | 7.61B (7.62B per Ollama) |
| Active parameters | 7.61B (dense) |
| Context length | 128K natively (32K config default, YaRN-extendable) |
| Quantizations | Q2_K through Q8_0, BF16 |
| Ollama download sizes | Q4_K_M = 4.7GB |
| Tool/function calling | Yes |
| Reasoning/thinking | No dedicated thinking mode (code-focused instruct) |
| Coding-agent training | Yes — trained on 5.5T tokens including source code, text-code grounding, synthetic data; FIM support |
| Key benchmarks | HumanEval, LiveCodeBench, BigCodeBench (32B flagship); 7B-specific scores not published individually by Qwen |
| Memory (Q4_K_M) | ~4.7GB weights; fits comfortably in 6 GB VRAM at small-to-moderate context |

**Assessment:** The current baseline. Dense, code-specialized, fits comfortably in 6 GB VRAM, Apache 2.0. The JARVIS scorecard of 35/100 reflects real failures (incorrect edits, destructive replacements, test tampering, false completion claims), but these may be as much JARVIS orchestration/tooling defects as model capability. **Verdict:** keep as the "comfortable 6 GB VRAM" baseline and control group for benchmarking.

### 3.3 Qwen3.5 9B

| Attribute | Value |
|-----------|-------|
| Exact name | `Qwen/Qwen3.5-9B` |
| Ollama identifier | Not confirmed in official Ollama library at research time (Qwen3.5 family exists; exact Ollama tag TBD) |
| Release date | February/March 2026 |
| License | Apache 2.0 |
| Architecture | Dense hybrid (Gated DeltaNet + Gated Attention), 32 layers, vision-language (early fusion) |
| Total parameters | 9B |
| Active parameters | 9B (dense) |
| Context length | 262,144 natively, extensible to ~1,010,000 with YaRN |
| Quantizations | Q4_K_M expected ~5.3GB (not yet confirmed on Ollama) |
| Tool/function calling | Yes |
| Reasoning/thinking | Yes (thinking mode on by default, switchable) |
| Coding-agent training | General reasoning + code; not code-specialized like Qwen2.5-Coder |
| Key benchmarks | GPQA Diamond 81.7%, MMLU-Pro 82.5%, IFEval 91.5%, BFCL-V4 66.1%, LiveCodeBench v6 65.6% (9B vs 4B: 55.8%) |
| Memory (Q4_K_M est.) | ~5.3GB weights; fits in 6 GB VRAM with modest KV headroom |

**Assessment:** Strong general reasoning model with thinking mode and tool calling, but it is a vision-language generalist, not a code-specialized agent. LiveCodeBench 65.6% is below Granite 4.2 8B's 73.24% and far below Qwen3-Coder's agentic focus. **Verdict:** not recommended as a coding-agent replacement; better suited to FRIDAY conversation or general reasoning tasks.

### 3.4 Qwen2.5-Coder 14B

| Attribute | Value |
|-----------|-------|
| Exact name | `Qwen/Qwen2.5-Coder-14B-Instruct` |
| Ollama identifier | `qwen2.5-coder:14b` (Q4_K_M default, 9.0GB download) |
| Release date | November 2024 |
| License | Apache 2.0 |
| Architecture | Dense decoder-only transformer |
| Total parameters | 14.7B |
| Active parameters | 14.7B (dense) |
| Context length | 128K natively (32K config default, YaRN-extendable) |
| Quantizations | Q2_K through Q8_0 |
| Ollama download sizes | Q4_K_M = 9.0GB; Q3_K_M = 7.3GB |
| Tool/function calling | Yes |
| Reasoning/thinking | No dedicated thinking mode |
| Coding-agent training | Yes — same 5.5T token code training as the family |
| Key benchmarks | Family shares Qwen2.5-Coder-32B flagship results; 14B-specific scores not published individually |
| Memory (Q4_K_M) | ~9.0GB weights; exceeds 6 GB VRAM → CPU offload required (~11-12GB total at 8K) |

**Assessment:** Directly larger variant of our baseline, same architecture and training, stronger code capability expected but not individually benchmarked. Requires CPU offloading on our hardware (9GB > 6GB VRAM). **Verdict:** the best "value" upgrade if we accept CPU offloading — same tool schema and behavior as the 7B baseline, minimizing orchestration risk.

### 3.5 DeepSeek Coder V2 Lite

| Attribute | Value |
|-----------|-------|
| Exact name | `deepseek-ai/DeepSeek-Coder-V2-Lite-Instruct` |
| Ollama identifier | `deepseek-coder-v2:lite` (Q4_0, 8.9GB download) |
| Release date | 17 June 2024 |
| License | DeepSeek Model License (commercial use permitted; separate from MIT code repo) |
| Architecture | DeepSeekMoE mixture-of-experts |
| Total parameters | 16B |
| Active parameters | 2.4B per token (64 routed experts + 2 shared, 6 routed active) |
| Context length | 128K |
| Quantizations | Q4_0 default on Ollama (8.9GB); other GGUFs available |
| Tool/function calling | Not documented as a focus |
| Reasoning/thinking | **No reasoning mode** |
| Coding-agent training | Yes — continued pretraining on 6T tokens; 338 programming languages |
| Key benchmarks | HumanEval 81.1%, MBPP+ 68.8%, LiveCodeBench 24.3%, USACO 6.5%; SWE-bench ~12.7% |
| Memory (Q4_0) | ~8.9GB download; full 16B weights must reside in memory (MoE active params don't reduce memory footprint) |

**Assessment:** MoE model where only 2.4B params are active per token, but **all 16B weights must still fit in memory** — ~8.9GB at Q4_0, exceeding 6 GB VRAM. Older (2024), no reasoning mode, lower SWE-bench than newer models. **Verdict:** not recommended; the active-parameter savings apply to compute, not memory.

### 3.6 OpenAI gpt-oss-20b

| Attribute | Value |
|-----------|-------|
| Exact name | `openai/gpt-oss-20b` |
| Ollama identifier | `gpt-oss:20b` (MXFP4, 14GB download) |
| Release date | 5 August 2025 |
| License | Apache 2.0 |
| Architecture | MoE transformer (alternating dense + locally banded sparse attention) |
| Total parameters | 21B |
| Active parameters | 3.6B per token (32 experts, 4 active) |
| Context length | 128K |
| Quantizations | MXFP4 only (4.25 bits/param for MoE weights); no other quantization on Ollama |
| Ollama download size | 14GB |
| Tool/function calling | Yes (native function calling, Python tool calls, structured outputs) |
| Reasoning/thinking | Yes (configurable reasoning effort: low/medium/high; full CoT accessible) |
| Coding-agent training | Yes — designed for "powerful reasoning, agentic tasks, and versatile developer use cases" |
| Key benchmarks | Comparable to OpenAI o3-mini on common benchmarks (OpenAI-claimed); strong on Tau-Bench agentic suite and HealthBench |
| Memory (MXFP4) | 14GB download; OpenAI says "runs within 16GB memory"; CPU offload supported |

**Assessment:** OpenAI's first open-weight release since GPT-2, explicitly designed for agentic tasks with reasoning mode and tool calling. However, 14GB download and 16GB memory requirement mean it cannot fit in our 6 GB VRAM and would consume nearly all 16 GB system RAM even with CPU offloading — leaving almost no headroom for Windows, OpenCode, or Ollama overhead. **Verdict:** impractical on our hardware (Category C).

### 3.7 Gemma 4 E4B

| Attribute | Value |
|-----------|-------|
| Exact name | `google/gemma-4-E4B-it` (instruct) |
| Ollama identifier | Not confirmed in official Ollama library at research time |
| Release date | 31 March 2026 |
| License | Apache 2.0 |
| Architecture | Dense decoder-only transformer |
| Total parameters | 8B stored (4.5B effective; 2.82B per-layer embeddings loaded in host memory by llama.cpp) |
| Active parameters | 4.5B effective (dense) |
| Context length | 128K |
| Quantizations | Q4_0 (~4.5GB), SFP8 (~8.9GB), BF16 (~17.9GB) |
| Tool/function calling | Yes (built-in function-calling support) |
| Reasoning/thinking | Yes (configurable thinking modes) |
| Coding-agent training | Designed for reasoning and agentic workflows; coding-specific training not detailed |
| Key benchmarks | Not individually published for E4B at research time |
| Memory (Q4_0) | ~4.5GB weights; fits in 6 GB VRAM |

**Assessment:** Small, efficient, Apache 2.0, fits in VRAM. But coding-specific benchmarks and agentic training are not well documented; it's a generalist reasoning model. **Verdict:** plausible low-VRAM alternative but unproven for coding-agent workloads; lower priority than Qwen2.5-Coder 7B (which is code-specialized and already works with JARVIS's tool schema).

### 3.8 Gemma 4 12B

| Attribute | Value |
|-----------|-------|
| Exact name | `google/gemma-4-12B-it` (instruct) |
| Ollama identifier | Not confirmed in official Ollama library at research time |
| Release date | 3 June 2026 |
| License | Apache 2.0 |
| Architecture | Dense encoder-free unified transformer |
| Total parameters | 11.95B |
| Active parameters | 11.95B (dense) |
| Context length | 256K |
| Quantizations | Q4_0 (~6.7GB), SFP8 (~13.4GB), BF16 (~26.7GB) |
| Tool/function calling | Yes |
| Reasoning/thinking | Yes |
| Coding-agent training | "Benchmark performance nearing our 26B model" on agentic workflows; coding-specific training not detailed |
| Key benchmarks | Not individually published for 12B at research time |
| Memory (Q4_0) | ~6.7GB weights; slightly exceeds 6 GB VRAM → light CPU offload |

**Assessment:** Larger Gemma 4 variant, 256K context, Apache 2.0. Slightly over 6 GB VRAM at Q4_0 (~6.7GB). Coding-agent capability unproven relative to code-specialized models. **Verdict:** lower priority; plausible if CPU offload is acceptable, but unproven for JARVIS's failure modes.

### 3.9 Devstral Small 2 24B

| Attribute | Value |
|-----------|-------|
| Exact name | `mistralai/Devstral-Small-2-24B-Instruct-2512` |
| Ollama identifier | `devstral-small-2:24b` (Q4_K_M, 15GB download) |
| Release date | 9 December 2025 |
| License | Apache 2.0 |
| Architecture | Dense transformer (Ministral 3 architecture) |
| Total parameters | 24B |
| Active parameters | 24B (dense) |
| Context length | 256K (Ollama lists 384K; model card says 256K) |
| Quantizations | Q4_K_M (~15GB), Q8_0 (~26GB), FP16 (~48GB) |
| Tool/function calling | Yes |
| Reasoning/thinking | No (instruct, no thinking mode) |
| Coding-agent training | Yes — explicitly built for agentic software engineering; "explore codebases, editing multiple files" |
| Key benchmarks | SWE-bench Verified 68.0%, SWE-bench Multilingual 55.7%, Terminal-Bench 2 22.5% |
| Memory (Q4_K_M) | ~15GB weights; far exceeds 6 GB VRAM → heavy CPU offload (Category C) |

**Assessment:** Strong agentic-coding model (68.0% SWE-bench Verified is excellent), Apache 2.0, purpose-built for exactly JARVIS's workload. But 24B dense = ~15GB at Q4_K_M, far beyond our 6 GB VRAM; CPU offloading to 16 GB system RAM leaves almost no headroom. **Verdict:** best coding-agent capability per size, but impractical on our hardware (Category C — memory pressure likely).

### 3.10 Qwen3-Coder 30B-A3B

| Attribute | Value |
|-----------|-------|
| Exact name | `Qwen/Qwen3-Coder-30B-A3B-Instruct` |
| Ollama identifier | `qwen3-coder:30b` (Q4_K_M default, 19GB download) |
| Release date | July 2025 |
| License | Apache 2.0 |
| Architecture | Mixture-of-Experts (128 experts, 8 active per token) |
| Total parameters | 30.5B |
| Active parameters | 3.3B per token |
| Context length | 262,144 natively, extendable to ~1M with YaRN |
| Quantizations | Q4_K_M (~19GB), Q8_0 (~32GB), fp16 (~61GB) |
| Tool/function calling | Yes (specially designed function call format; works with Qwen Code, Cline, OpenHands, Aider) |
| Reasoning/thinking | **No thinking mode** (non-thinking only; no `</think>` blocks) |
| Coding-agent training | Yes — 7.5T token pretraining (70% code ratio), execution-driven RL on SWE-Bench and similar agentic benchmarks, multi-turn tool-use environments |
| Key benchmarks | SOTA open agentic coding; 61.8% Aider Polygot (Unsloth docs); designed to rival Claude Sonnet/GPT-4.1 |
| Memory (Q4_K_M) | ~19GB weights; far exceeds 6 GB VRAM → heavy CPU offload (Category B/C boundary) |

**Assessment:** Qwen's "most agentic code model to date" — purpose-built for exactly JARVIS's workflow (repository exploration, multi-file editing, tool use, recovery from failures). MoE means only 3.3B active per token (fast generation once loaded), but all 30.5B weights must reside in memory. ~19GB at Q4_K_M cannot fit in 6 GB VRAM; requires CPU offloading into 16 GB system RAM, which is workable but will be slow (CPU inference, not GPU). **Verdict:** best overall coding-agent capability and the best CPU-offload experiment, but slow on our hardware.

### 3.11 Other candidates considered and set aside

| Model | Reason for exclusion / lower priority |
|-------|--------------------------------------|
| Qwen2.5-Coder 32B | ~20GB at Q4_K_M; impractical on 6 GB VRAM. Same family as baseline; 7B is the comfortable fit. |
| Qwen3-Coder 480B | ~290GB; server-only. |
| DeepSeek Coder V2 full (236B) | ~471GB BF16; server-only. |
| gpt-oss-120b | 65GB; 80GB GPU required. |
| Gemma 4 26B-A4B / 31B | MoE/dense flagship; far exceeds 6 GB VRAM. |
| Devstral 2 123B | ~75GB Q4_K_M; impractical. |

---

## 4. Verified benchmark table

| Model | Size | Arch | Active params | Context | License | SWE-bench Verified | Terminal-Bench | LiveCodeBench | Source |
|-------|------|------|---------------|---------|---------|-------------------|----------------|---------------|--------|
| Qwen2.5-Coder 7B (baseline) | 7.6B | Dense | 7.6B | 128K | Apache 2.0 | Not published | Not published | Not published (family) | Qwen model card |
| IBM Granite 4.2 8B | 8B | Dense | 8B | 128K | Apache 2.0 | **47.67%** | 20.56% | 73.24% | IBM model card / HF |
| DeepSeek Coder V2 Lite | 16B | MoE | 2.4B | 128K | DeepSeek | ~12.7% (est.) | Not published | 24.3% | DeepSeek paper/GitHub |
| gpt-oss-20b | 21B | MoE | 3.6B | 128K | Apache 2.0 | Not published | Not published | Not published | OpenAI model card |
| Gemma 4 E4B | 8B (4.5B eff.) | Dense | 4.5B | 128K | Apache 2.0 | Not published | Not published | Not published | Gemma model card |
| Gemma 4 12B | 12B | Dense | 12B | 256K | Apache 2.0 | Not published | Not published | Not published | Gemma model card |
| Devstral Small 2 24B | 24B | Dense | 24B | 256K | Apache 2.0 | **68.0%** | 22.5% | Not published | Mistral model card |
| Qwen3-Coder 30B-A3B | 30.5B | MoE | 3.3B | 262K | Apache 2.0 | Not published (agentic focus) | Not published | Not published | Qwen model card/Ollama |
| Qwen2.5-Coder 14B | 14.7B | Dense | 14.7B | 128K | Apache 2.0 | Not published | Not published | Not published (family) | Qwen model card |

**JARVIS scorecard baseline:** 35/100 (six-task scorecard; t1 and t6 pass; t2/t3/t4/t5 fail). This is an internal project metric, not a public benchmark — not directly comparable to the table above.

**Source notes:** All benchmark figures are maker-reported from official model cards unless marked "(est.)". Do not compare across benchmarks (SWE-bench Verified ≠ Terminal-Bench ≠ LiveCodeBench measure different things).

---

## 5. Memory and offloading estimates

### Memory model (assumptions)
- Weights memory = quantization size × parameter count (dense) or total parameter count (MoE — all weights must reside in memory; active params reduce compute, not memory).
- KV cache (q8_0, our Ollama setting): ~17 KB/token measured on this hardware (9B at 20K → 340 MiB KV = 17 KB/token).
- Ollama + CUDA context overhead: ~170-580 MB observed.
- Windows + applications: ~2-3 GB system RAM.

### Per-model memory at 8K / 16K / 32K context

| Model | Quant | Weights | KV @ 8K | KV @ 16K | KV @ 32K | Est. total @ 32K | Fits 6 GB VRAM? |
|-------|-------|---------|---------|----------|----------|------------------|-----------------|
| Qwen2.5-Coder 7B | Q4_K_M | ~4.7 GB | ~136 MB | ~272 MB | ~544 MB | ~5.8 GB | **Yes** (comfortable) |
| Granite 4.2 8B | Q4_K_M | ~5.35 GB | ~136 MB | ~272 MB | ~544 MB | ~6.4 GB | **No** (barely over; light CPU offload) |
| Qwen3.5 9B | Q4_K_M (est.) | ~5.3 GB | ~136 MB | ~272 MB | ~544 MB | ~6.4 GB | **No** (barely over; light CPU offload) |
| Qwen2.5-Coder 14B | Q4_K_M | ~9.0 GB | ~136 MB | ~272 MB | ~544 MB | ~10.1 GB | **No** (CPU offload) |
| Devstral Small 2 24B | Q4_K_M | ~15 GB | ~435 MB | ~870 MB | ~1.7 GB | ~17.7 GB | **No** (heavy CPU offload) |
| gpt-oss-20b | MXFP4 | ~14 GB | ~136 MB | ~272 MB | ~544 MB | ~15.7 GB | **No** (nearly all system RAM) |
| Qwen3-Coder 30B-A3B | Q4_K_M | ~19 GB | ~544 MB | ~1.1 GB | ~2.2 GB | ~22.7 GB | **No** (exceeds system RAM comfort) |

### Feasibility categories

**A. Comfortable (fits in 6 GB VRAM at useful context):**
- Qwen2.5-Coder 7B Q4_K_M — the only model that fits comfortably with headroom.

**B. Usable with compromise (CPU offloading, slower inference):**
- Granite 4.2 8B Q4_K_M (~6.4GB at 32K — light offload)
- Qwen3.5 9B Q4_K_M (~6.4GB at 32K — light offload)
- Qwen2.5-Coder 14B Q4_K_M (~10GB — moderate offload)
- Qwen3-Coder 30B-A3B Q4_K_M (~22.7GB at 32K — exceeds 16GB system RAM comfort; large context not viable)

**C. Impractical (memory pressure / swapping likely):**
- Devstral Small 2 24B (~17.7GB at 32K)
- gpt-oss-20b (~15.7GB at 32K — nearly all system RAM)
- Qwen3-Coder 30B at long context (exceeds 16GB system RAM)

### KV-cache impact
Measured on this hardware: 17 KB/token (q8_0 + flash attention). At 32K context, KV ≈ 544 MB — small relative to model weights for small models, significant for large models. Long context (256K) would add ~4.4 GB KV — not viable on this hardware for any model; keep context ≤ 32K.

### Verifying GPU allocation
Run `ollama ps` and check `size_vram` equals `size` for full GPU residency. If `size_vram = 0`, Ollama is CPU-only (boot-race issue); restart Ollama server. Server logs show `inference compute id=0 library=CUDA ... name=NVIDIA GeForce RTX 4050 Laptop GPU` when GPU is active.

---

## 6. Ranked top five for our hardware

| Rank | Model | Ollama tag | Quant | Category | Justification |
|------|-------|------------|-------|----------|---------------|
| 1 | Qwen3-Coder 30B-A3B | `qwen3-coder:30b` | Q4_K_M | CPU offload | Purpose-built agentic coding model; execution-driven RL; works with Qwen Code/Cline/OpenHands/Aider; best capability jump. Slow (CPU inference) on our hardware. |
| 2 | Qwen2.5-Coder 7B (baseline) | `qwen2.5-coder:7b` | Q4_K_M | Comfortable VRAM | Fits in 6 GB VRAM; code-specialized; Apache 2.0; already integrated with JARVIS. Control group for benchmarking. |
| 3 | Qwen2.5-Coder 14B | `qwen2.5-coder:14b` | Q4_K_M | CPU offload | Directly larger baseline variant; same architecture/tool schema; minimal orchestration risk; better code quality expected but unproven at 14B. |
| 4 | IBM Granite 4.2 8B | `granite4.2:8b` | Q4_K_M | Light CPU offload | Genuine agentic RL + reasoning; SWE-bench Verified 47.67%; Apache 2.0. Side-grade over 7B, not a clear replacement. |
| 5 | Qwen3.5 9B | (TBD Ollama tag) | Q4_K_M (est.) | Light CPU offload | Strong reasoning + thinking mode; 262K context. Generalist, not code-specialized; LiveCodeBench 65.6% below Granite 4.2 8B. |

**Best overall coding-agent model:** Qwen3-Coder 30B-A3B (agentic RL, purpose-built for software engineering agents).

**Best model under 6 GB VRAM:** Qwen2.5-Coder 7B Q4_K_M (fits comfortably; everything else needs CPU offload).

**Best CPU-offload experiment:** Qwen3-Coder 30B-A3B Q4_K_M (largest capability jump; accept slow CPU inference).

**Best reliability-oriented alternative to Qwen2.5-Coder 7B:** Qwen3-Coder 30B-A3B (agentic training targets exact failure modes: multi-file edits, recovery, honest completion).

**Best value:** Qwen2.5-Coder 14B Q4_K_M (same family as baseline, minimal orchestration risk, moderate CPU offload).

---

## 7. Granite 4.2 8B vs Qwen2.5-Coder 7B — detailed comparison

**Question: Should we replace Qwen2.5-Coder 7B with Granite 4.2 8B?**

**Answer: No — not without benchmark validation first.** It is a side-grade at best.

| Dimension | Qwen2.5-Coder 7B | Granite 4.2 8B | Assessment |
|-----------|-----------------|----------------|------------|
| Parameters | 7.6B dense | 8B dense | Negligible difference |
| Context | 128K | 128K | Tie |
| License | Apache 2.0 | Apache 2.0 | Tie |
| Thinking/reasoning | No | Yes (built-in CoT) | Granite advantage for complex multi-step reasoning |
| Agentic RL training | No (code pretraining only) | Yes (8B/30B get terminal/code/web agentic RL) | Granite advantage for agentic workflows |
| SWE-bench Verified | Not published | 47.67% | Granite has published evidence; 7B unknown |
| Terminal-Bench | Not published | 20.56% | Granite has published evidence; modest score |
| LiveCodeBench | Not published (family only) | 73.24% | Granite has published evidence |
| Code-specialized | Yes (5.5T code tokens) | General reasoning + code | 7B advantage for pure code tasks |
| Fits 6 GB VRAM | Yes (comfortable) | Barely (6.4GB est. at 32K) | 7B advantage |
| Ollama integration | Proven with JARVIS | `granite4.2:8b` available | Tie |
| JARVIS tool schema compatibility | Proven | Untested with JARVIS | 7B advantage |

**Reasoning capability:** Granite 4.2 8B genuinely has built-in chain-of-thought and agentic RL, which addresses JARVIS's "reasoning through test failures" and "recovery from failed tool calls" weaknesses. Qwen2.5-Coder 7B has no thinking mode.

**Code capability:** Qwen2.5-Coder 7B is code-specialized (5.5T code tokens, FIM). Granite 4.2 8B is a general reasoning model with code as one capability. LiveCodeBench 73.24% for Granite is respectable but not directly comparable to any published 7B score.

**Memory:** 7B fits comfortably in 6 GB VRAM; Granite 4.2 8B at Q4_K_M (~5.35GB weights) nearly fills VRAM and needs CPU offloading at 32K context (~6.4GB total).

**Bottom line:** Granite 4.2 8B is not clearly better than Qwen2.5-Coder 7B for JARVIS. The thinking mode and agentic RL are attractive, but the model is only marginally larger, needs CPU offload on our hardware, and its coding-agent benchmarks (Terminal-Bench 20.56%) are modest. Replacing 7B with Granite 4.2 8B is a side-grade that adds risk (new tool schema, untested with JARVIS) for uncertain benefit.

**Recommended path:** Benchmark both models head-to-head using JARVIS's scorecard before any replacement decision. If Granite shows clear superiority on multi-file editing and test-integrity protection, consider it; otherwise keep 7B and focus on JARVIS orchestration fixes (F1/F2/F4 from the audit).

---

## 8. Other strong alternatives (summary)

- **Qwen3-Coder 30B-A3B:** Best raw coding-agent capability but requires heavy CPU offload (~19GB weights > 16GB system RAM comfort at long context). Recommended as the CPU-offload experiment only.
- **Devstral Small 2 24B:** Excellent SWE-bench Verified (68.0%) but ~15GB at Q4_K_M — impractical on our hardware.
- **gpt-oss-20b:** Strong agentic/reasoning credentials from OpenAI but 14GB MXFP4 download and 16GB memory requirement — impractical (leaves no RAM headroom).
- **Qwen2.5-Coder 14B:** Best "same family" upgrade; minimal orchestration risk; CPU offload required (~9GB).
- **Gemma 4 12B / E4B:** Unproven coding-agent benchmarks; lower priority.

---

## 9. Recommended Ollama model identifiers and quantizations

| Model | Ollama tag | Quant | Download | Notes |
|-------|-----------|-------|----------|-------|
| Qwen2.5-Coder 7B (baseline) | `qwen2.5-coder:7b` | Q4_K_M | 4.7GB | Default tag; fits VRAM |
| Qwen2.5-Coder 14B | `qwen2.5-coder:14b` | Q4_K_M | 9.0GB | CPU offload required |
| IBM Granite 4.2 8B | `granite4.2:8b` | Q4_K_M | 5.3GB | Default tag; light CPU offload at 32K |
| Qwen3-Coder 30B-A3B | `qwen3-coder:30b` | Q4_K_M | 19GB | Heavy CPU offload; slow on our hardware |
| Qwen3.5 9B | TBD (check Ollama library) | Q4_K_M | ~5.3GB est. | Verify Ollama availability |

**Quantization guidance:** Q4_K_M is the best quality/size trade-off for all candidates. Q3_K_M saves ~1GB but measurably reduces quality (FitMyLLM rates Q3_K_M "low/moderate" vs Q4_K_M "good"). Do not go below Q4_K_M for coding work. Q8_0 is lossless but roughly doubles weight memory — not viable on 6 GB VRAM for any model above 7B.

---

## 10. Controlled benchmark plan

See `MODEL_BENCHMARK_PLAN.md` in this workspace for the full experimental procedure and scoring methodology.

**Summary of design principles:**
- Identical JARVIS source version, tool definitions, system prompt, task descriptions, project fixtures, and verification procedures across all models.
- Measure: actual task success, correctness, destructive changes, test tampering, false completion claims, tool-call count, latency, peak VRAM, peak system RAM.
- Separate model capability from JARVIS implementation quality by holding everything except the model constant.
- Correct known evaluation defects (e.g., explanation task requiring literal word "pricing" when semantically correct).

---

## 11. Risks and limitations

1. **No live inference benchmarking performed.** All benchmark figures are maker-reported or from third-party aggregators (Artificial Analysis, Inference360, BenchLM). Model quality on JARVIS's specific tasks is unverified.
2. **Ollama boot-race GPU discovery** can cause silent CPU-only inference. Must verify `ollama ps` (`size_vram == size`) before each benchmark run.
3. **Qwen3-Coder 30B (~19GB) exceeds 16 GB system RAM comfort** at Q4_K_M with any meaningful context. CPU inference will be slow; may be unusable in practice despite fitting technically.
4. **Context length:** All models except Devstral/Qwen3-Coder are limited to 128K (configurable to 32K in Ollama by default). Long-context repository work requires explicit `num_ctx` setting and KV-cache headroom.
5. **Benchmark comparability:** SWE-bench Verified, Terminal-Bench, and LiveCodeBench measure different things. Do not compare scores across benchmarks as if directly comparable.
6. **License due diligence:** DeepSeek Coder V2 uses a separate model license (commercial use permitted but read the terms). All recommended models (Qwen, Granite, Gemma, Devstral, gpt-oss) are Apache 2.0.
7. **Model file size ≠ inference memory.** Must add KV cache, Ollama overhead, and OS overhead to weight memory.

---

## Source bibliography (direct links)

| Source | URL |
|--------|-----|
| IBM Granite 4.2 8B model card | https://huggingface.co/ibm-granite/granite-4.2-8b |
| Granite 4.2 technical blog | https://huggingface.co/blog/ibm-granite/granite-4-2 |
| Granite 4.2 GitHub | https://github.com/ibm-granite/granite-4.2-language-models |
| IBM Granite 4.2 announcement | https://research.ibm.com/blog/introducing-granite-4-2 |
| Granite 4.2 GGUF (quantizations) | https://huggingface.co/ibm-granite/granite-4.2-8b-GGUF |
| Ollama granite4.2 library | https://ollama.com/library/granite4.2 |
| Qwen2.5-Coder model card (7B) | https://huggingface.co/Qwen/Qwen2.5-Coder-7B-Instruct |
| Qwen2.5-Coder family blog | https://qwenlm.github.io/blog/qwen2.5-coder-family/ |
| Qwen2.5-Coder GitHub | https://github.com/QwenLM/Qwen2.5-Coder |
| Ollama qwen2.5-coder library | https://ollama.com/library/qwen2.5-coder |
| Qwen3.5-9B model card | https://huggingface.co/Qwen/Qwen3.5-9B |
| Qwen3.5 Modal page | https://modal.com/library/qwen/qwen3-5-9b |
| Qwen3.5 Together AI page | https://www.together.ai/models/qwen3-5-9b |
| DeepSeek-Coder-V2 GitHub | https://github.com/deepseek-ai/DeepSeek-Coder-V2 |
| DeepSeek-Coder-V2 paper | https://arxiv.org/abs/2406.11931 |
| DeepSeek-Coder-V2-Lite-Instruct HF | https://huggingface.co/deepseek-ai/DeepSeek-Coder-V2-Lite-Instruct |
| Ollama deepseek-coder-v2 library | https://ollama.com/library/deepseek-coder-v2 |
| OpenAI gpt-oss model card | https://huggingface.co/openai/gpt-oss-20b |
| Introducing gpt-oss (OpenAI) | https://openai.com/index/introducing-gpt-oss |
| Ollama gpt-oss library | https://ollama.com/library/gpt-oss |
| Gemma 4 model card | https://ai.google.dev/gemma/docs/core/model_card_4 |
| Gemma 4 technical report | https://arxiv.org/html/2607.02770 |
| Gemma 4 documentation | https://gemma.ai/models/gemma-4 |
| Devstral Small 2 model card | https://huggingface.co/mistralai/Devstral-Small-2-24B-Instruct-2512 |
| Devstral 2 announcement | https://mistral.ai/news/devstral-2-vibe-cli |
| Mistral Devstral Small 2 docs | https://docs.mistral.ai/models/devstral-small-2 |
| Qwen3-Coder model card (30B) | https://huggingface.co/Qwen/Qwen3-Coder-30B-A3B-Instruct |
| Qwen3-Coder blog | https://qwenlm.github.io/blog/qwen3-coder/ |
| Qwen3-Coder GitHub | https://github.com/QwenLM/Qwen3-Coder |
| Ollama qwen3-coder library | https://ollama.com/library/qwen3-coder |
| Granite benchmarks (BenchLM) | https://benchlm.ai/models/granite-4-2-8b |
| Granite benchmarks (Inference360) | https://www.inference360.ai/models/granite-4-2-8b |
| Granite VRAM (DoesItRun.ai) | https://doesitrun.ai/models/granite-4.2-8b |
| Granite GGUF sizes (ZXO) | https://www.zxo.com/gguf/ibm-granite/granite-4-2-8b-gguf |
| Devstral VRAM (tinyanalysis) | https://tinyanalysis.com/models/devstral-small-2 |
| Qwen2.5-Coder 14B sizes (FitMyLLM) | https://www.fitmyllm.com/model/qwen-coder-14.8b |
| gpt-oss hardware guide (Axiomi) | https://axiomi.si/guides/run-gpt-oss-locally |
| gpt-oss Ollama guide (OpenAI cookbook) | https://developers.openai.com/cookbook/articles/gpt-oss/run-locally-ollama |

---

## Status

Research complete. No models downloaded. No source code modified. Reports ready for review.

Next step: Review this report and `MODEL_BENCHMARK_PLAN.md`, then select the first candidate model to benchmark against JARVIS's scorecard.