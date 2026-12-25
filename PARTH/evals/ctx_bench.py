"""Repeatable local context benchmark for the configured models.

Run it on the target Windows machine after an Ollama or model upgrade. It
measures, one model at a time, for each context size:
  * whether the model loads fully on the GPU at that context
  * the context window Ollama actually allocated (``ollama ps`` / ``client.ps``)
  * prompt-processing and generation latency / throughput
  * a needle-in-a-haystack check at several depths
  * GPU VRAM and system RAM after loading

Every other loaded Ollama model is unloaded before each run and the model is
unloaded after it, so two models are never loaded or generating at once. The
benchmark only reads Ollama's API and writes its own JSON report; it never
changes the app's selected model or its settings.

No model answer is scored by wording; the needle is a fixed code, so pass/fail
is exact. Results are printed and written to JSON for a later decision.

Usage:
    python PARTH/evals/ctx_bench.py
    python PARTH/evals/ctx_bench.py --model qwen3.5:4b --ctx 32k 42k 48k
    python PARTH/evals/ctx_bench.py --models qwen3.5-9b-text ornith-1.5-9b-text
"""
from __future__ import annotations

import argparse
import json
import platform
import re
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve()
_ROOT = HERE.parents[2]
for _path in (HERE.parents[1], _ROOT, _ROOT / "shared"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))
import model_config  # noqa: E402  (E3 measured per-model context defaults)

NEEDLE = "The vault access code is FALCON-7391."
NEEDLE_CODE = "FALCON-7391"

FILLER = (
    "The maintenance log continues with routine entries about inspection, "
    "cleaning, calibration, and inventory. Nothing unusual happened during "
    "this period, and all readings stayed inside the expected range. "
)
CHARS_PER_TOKEN = 3.4  # fallback estimate; the run calibrates on the real model
TARGET_FILL = 0.80     # leave room for the question, the reply, and estimate error
DEPTHS = (0.0, 0.25, 0.5, 0.75, 0.95)
EXTRA_OPTS = {}        # forced num_gpu / num_batch from the CLI, merged into every call


def parse_ctx(value):
    """'32k' -> 32768, '43008' -> 43008. Context sizes are binary multiples."""
    text = str(value).strip().lower().replace("_", "")
    if text.endswith("k"):
        return int(float(text[:-1]) * 1024)
    return int(text)


def default_sizes(model):
    """Context sizes to probe for ``model`` (configured default first)."""
    return list(model_config.benchmark_contexts(model))


def fit_tokens_per_char(samples):
    """Fit tokens = slope*chars + intercept from (chars, tokens) samples."""
    pts = [(float(c), float(t)) for c, t in samples if c and t]
    if len(pts) < 2:
        return None
    n = len(pts)
    mx = sum(c for c, _ in pts) / n
    my = sum(t for _, t in pts) / n
    den = sum((c - mx) ** 2 for c, _ in pts)
    if not den:
        return None
    slope = sum((c - mx) * (t - my) for c, t in pts) / den
    if not 0.05 <= slope <= 1.5:
        return None
    return slope, my - slope * mx


def target_chars(ctx, fit=None):
    """Characters that fill `ctx` at TARGET_FILL, using the measured fit."""
    if fit:
        slope, intercept = fit
        chars = (TARGET_FILL * ctx - intercept) / slope
        if chars > 1000:
            return int(chars)
    return max(1000, int(ctx * TARGET_FILL * CHARS_PER_TOKEN))


def chat(client, model, messages, **options):
    """Chat with the answer (not the reasoning) as content.

    qwen3.5 is a thinking model: without think=False the token budget is spent
    on reasoning and `content` comes back empty.
    """
    options = {**EXTRA_OPTS, **options}
    try:
        return client.chat(model=model, messages=messages, think=False,
                           keep_alive="10m", options=options)
    except TypeError:  # older ollama client without a think argument
        return client.chat(model=model, messages=messages,
                           keep_alive="10m", options=options)


def calibrate(client, model, sizes=(4000, 20000)):
    """Measure tokens-per-char on the actual tokenizer with two cheap prompts."""
    samples = []
    for chars in sizes:
        unit = "Entry: " + FILLER
        doc = unit * max(1, int(chars) // len(unit))
        r = chat(client, model, [{"role": "user",
                                  "content": doc + "\n\nReply with OK."}],
                 num_ctx=8192, temperature=0.0, num_predict=8)
        samples.append((len(doc), int(getattr(r, "prompt_eval_count", 0) or 0)))
    return samples, fit_tokens_per_char(samples)


def build_document(needle, target, depth):
    """A long numbered log with the needle inserted at `depth` (0..1)."""
    depth = min(max(float(depth), 0.0), 1.0)
    # Room for the "Entry 9999: " prefix so the total stays close to `target`.
    blocks = max(4, int(target) // (len(FILLER) + 12))
    at = min(int(blocks * depth), blocks - 1)
    parts = []
    for i in range(blocks):
        if i == at:
            parts.append(needle + "\n")
        parts.append(f"Entry {i}: {FILLER}")
    return "".join(parts)


def score_needle(answer, code=NEEDLE_CODE):
    return code.lower() in (answer or "").lower()


def needle_question():
    return ("Read the log above. What is the vault access code? "
            "Reply with only the code.")


def parse_ps(text, model):
    """Read the PROCESSOR and CONTEXT columns for `model` from `ollama ps`."""
    for line in (text or "").splitlines():
        if not line.strip().lower().startswith(model.lower()):
            continue
        low = line.lower()
        if "100% gpu" in low:
            return {"processor": "100% GPU", "context": _last_int(line)}
        if "cpu" in low:
            return {"processor": "CPU (spilled)", "context": _last_int(line)}
        return {"processor": "unknown", "context": _last_int(line)}
    return {"processor": "not loaded", "context": 0}


def _last_int(line):
    # The context column is the last four-plus-digit integer; skip "8 minutes".
    nums = re.findall(r"\b(\d{4,7})\b", line)
    return int(nums[-1]) if nums else 0


def gpu_memory():
    """(used_mb, free_mb) from nvidia-smi, or None when unavailable."""
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used,memory.free",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=20, check=False)
        if out.returncode != 0:
            return None
        used, free = out.stdout.strip().splitlines()[0].split(",")
        return int(used), int(free)
    except Exception:
        return None


def parse_meminfo(text):
    """(used_mb, total_mb) from Linux /proc/meminfo text, or None."""
    values = {}
    for line in (text or "").splitlines():
        match = re.match(r"^(MemTotal|MemAvailable|MemFree):\s+(\d+)\s+kB", line)
        if match:
            values[match.group(1)] = int(match.group(2))
    total_kb = values.get("MemTotal")
    avail_kb = values.get("MemAvailable", values.get("MemFree"))
    if not total_kb or avail_kb is None:
        return None
    return (round((total_kb - avail_kb) / 1024), round(total_kb / 1024))


def system_memory():
    """(used_mb, total_mb) for system RAM on Windows or Linux, or None."""
    try:
        if sys.platform == "win32":
            import ctypes

            class _MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            status = _MEMORYSTATUSEX()
            status.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
            if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return None
            used = status.ullTotalPhys - status.ullAvailPhys
            return (round(used / (1024 * 1024)),
                    round(status.ullTotalPhys / (1024 * 1024)))
        return parse_meminfo(Path("/proc/meminfo").read_text(encoding="utf-8"))
    except Exception:
        return None


def ps_snapshot(model, client=None):
    """Actual loaded window/processor for ``model``, preferring the API."""
    wanted = str(model or "").strip().lower()
    if client is not None:
        try:
            rows = getattr(client.ps(), "models", None) or []
        except Exception:
            rows = []
        for m in rows:
            name = str(
                getattr(m, "model", "") or getattr(m, "name", "") or ""
            ).strip()
            if not name or name.lower() != wanted:
                continue
            context = int(getattr(m, "context_length", 0) or 0)
            size = int(getattr(m, "size", 0) or 0)
            vram = int(getattr(m, "size_vram", 0) or 0)
            if size and vram >= size:
                processor = "100% GPU"
            elif size:
                processor = "CPU (spilled)"
            else:
                processor = "unknown"
            return {"processor": processor, "context": context}
    try:
        out = subprocess.run(["ollama", "ps"], capture_output=True, text=True,
                             timeout=30, check=False)
        return parse_ps(out.stdout, model)
    except Exception:
        return {"processor": "unknown", "context": 0}


def loaded_models(client):
    """Names of every model Ollama currently holds loaded, in list order."""
    try:
        rows = getattr(client.ps(), "models", None) or []
    except Exception:
        return []
    names = []
    for m in rows:
        name = str(
            getattr(m, "model", "") or getattr(m, "name", "") or ""
        ).strip()
        if name and name not in names:
            names.append(name)
    return names


def unload(client, model):
    try:
        client.generate(model=model, prompt=" ", keep_alive=0)
    except Exception:
        pass


def unload_all(client):
    """Unload every model Ollama has loaded so the next run is alone in VRAM."""
    for name in loaded_models(client):
        unload(client, name)


def toks_per_sec(count, duration_ns):
    if not count or not duration_ns:
        return 0.0
    return round(count / (duration_ns / 1e9), 1)


def measure_probe(client, model, ctx, depth, fit=None):
    doc = build_document(NEEDLE, target_chars(ctx, fit), depth)
    messages = [
        {"role": "system", "content": "Answer only from the document. Never guess."},
        {"role": "user", "content": doc + "\n\n" + needle_question()},
    ]
    t0 = time.time()
    r = chat(client, model, messages,
             num_ctx=ctx, temperature=0.0, num_predict=32)
    elapsed = round(time.time() - t0, 1)
    answer = (getattr(r.message, "content", "") or "").strip()
    tokens = getattr(r, "prompt_eval_count", 0) or 0
    return {
        "depth": depth,
        "passed": score_needle(answer),
        "answer": answer[:80],
        "prompt_tokens": tokens,
        "fill": round(tokens / ctx, 3) if ctx else 0.0,
        "prompt_tps": toks_per_sec(getattr(r, "prompt_eval_count", 0),
                                   getattr(r, "prompt_eval_duration", 0)),
        "total_s": elapsed,
    }


def measure_speed(client, model, ctx):
    messages = [
        {"role": "system", "content": "Be concise."},
        {"role": "user", "content": "List five short tips for staying focused while studying."},
    ]
    t0 = time.time()
    r = chat(client, model, messages,
             num_ctx=ctx, temperature=0.0, num_predict=180)
    elapsed = round(time.time() - t0, 1)
    return {
        "gen_tokens": getattr(r, "eval_count", 0) or 0,
        "gen_tps": toks_per_sec(getattr(r, "eval_count", 0),
                                getattr(r, "eval_duration", 0)),
        "ttft_s": round(getattr(r, "prompt_eval_duration", 0) / 1e9, 2),
        "total_s": elapsed,
    }


def run_ctx(client, model, ctx, depths=DEPTHS, fit=None):
    row = {"ctx": ctx, "ok": False}
    try:
        speed = measure_speed(client, model, ctx)
    except Exception as e:
        row["error"] = f"load/speed failed: {e}"
        return row
    row["speed"] = speed
    row["ps"] = ps_snapshot(model, client)
    row["vram"] = gpu_memory()
    row["ram"] = system_memory()
    probes = []
    for depth in depths:
        try:
            probes.append(measure_probe(client, model, ctx, depth, fit))
        except Exception as e:
            probes.append({"depth": depth, "passed": False, "error": str(e)})
    row["probes"] = probes
    row["passed"] = sum(1 for p in probes if p.get("passed"))
    row["precision"] = round(row["passed"] / len(probes), 2) if probes else 0.0
    row["ok"] = row["passed"] == len(probes)
    return row


def recommend(rows, baseline_ctx):
    """Largest context that keeps all needle hits and >=80% of baseline speed."""
    base = next((r for r in rows if r["ctx"] == baseline_ctx), None)
    if not base or not base.get("speed"):
        return None
    base_tps = base["speed"].get("gen_tps") or 0.0
    eligible = []
    for r in rows:
        if not r.get("ok") or r.get("ps", {}).get("processor") != "100% GPU":
            continue
        if not r.get("vram") or r["vram"][1] < 500:
            continue
        if r["speed"].get("gen_tps", 0.0) < 0.8 * base_tps:
            continue
        eligible.append(r["ctx"])
    return max(eligible) if eligible else baseline_ctx


def installed_models(client):
    """Installed Ollama model names, or raise when Ollama is unreachable."""
    rows = getattr(client.list(), "models", None) or []
    names = set()
    for m in rows:
        name = str(
            getattr(m, "model", "") or getattr(m, "name", "") or ""
        ).strip()
        if name:
            names.add(name)
    return names


def _installed(model, installed):
    if model in installed:
        return True
    base = str(model).split(":", 1)[0]
    return any(name.split(":", 1)[0] == base for name in installed)


def run_model(client, model, sizes, depths=DEPTHS, fit=None):
    """Benchmark one model across ``sizes``, unloading others before each run."""
    rows = []
    for ctx in sizes:
        unload_all(client)
        row = run_ctx(client, model, ctx, depths, fit)
        rows.append(row)
    unload(client, model)
    return rows


def run_models(client, models, ctx_map=None, depths=DEPTHS, installed=None,
               calibrate_fn=None):
    """Benchmark ``models`` sequentially, never keeping two loaded."""
    reports = []
    for model in models:
        default_ctx = model_config.context_for(model)
        if ctx_map and model in ctx_map:
            sizes = list(ctx_map[model])
        else:
            sizes = default_sizes(model)
        if installed is not None and not _installed(model, installed):
            reports.append({
                "model": model, "rows": [], "recommended_ctx": None,
                "tokens_per_char": None, "default_ctx": default_ctx,
                "error": f"{model} is not installed (ollama pull {model})",
            })
            continue
        # Calibration loads the model too, so free VRAM before doing it.
        unload_all(client)
        fit = None
        if calibrate_fn is not False:
            try:
                calibrate_call = calibrate_fn or calibrate
                samples, fit = calibrate_call(client, model)
                print(f"calibration {model}: {samples}"
                      + (f" -> {fit[0]:.3f} tok/char" if fit else " (fallback)"),
                      flush=True)
            except Exception as e:
                print(f"calibration failed for {model} ({e}); "
                      "using the fallback estimate", flush=True)
        rows = run_model(client, model, sizes, depths, fit)
        pick = recommend(rows, sizes[0])
        reports.append({
            "model": model,
            "rows": rows,
            "recommended_ctx": pick,
            "tokens_per_char": fit[0] if fit else None,
            "default_ctx": default_ctx,
        })
    unload_all(client)
    return reports


def build_report(reports, configured_defaults):
    report = {
        "measured_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "machine": {
            "platform": platform.platform(),
            "machine": platform.machine(),
            "processor": platform.processor(),
            "python": platform.python_version(),
        },
        "configured_defaults": dict(configured_defaults),
        "models": reports,
    }
    if len(reports) == 1:
        single = reports[0]
        for key in ("model", "rows", "recommended_ctx", "tokens_per_char"):
            report[key] = single.get(key)
    return report


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--model", default=None,
                    help="single model tag (backward compatible alias for --models)")
    ap.add_argument("--models", nargs="+", default=None,
                    help="configured model tags to benchmark one at a time")
    ap.add_argument("--ctx", nargs="+", default=None,
                    help="explicit context sizes for every model "
                         "(default: configured per-model set)")
    ap.add_argument("--depths", nargs="+", type=float, default=list(DEPTHS))
    ap.add_argument("--out", default=str(Path(__file__).resolve().parent / "ctx_bench_results.json"))
    ap.add_argument("--no-calibrate", action="store_true",
                    help="skip the tokenizer fit and use the fallback estimate")
    ap.add_argument("--num-gpu", type=int, default=None,
                    help="force this many layers onto the GPU (overrides auto-fit)")
    ap.add_argument("--num-batch", type=int, default=None,
                    help="smaller batch shrinks the compute buffer (default 512)")
    args = ap.parse_args(argv)

    if args.num_gpu is not None:
        EXTRA_OPTS["num_gpu"] = args.num_gpu
    if args.num_batch is not None:
        EXTRA_OPTS["num_batch"] = args.num_batch
    if EXTRA_OPTS:
        print(f"forced options: {EXTRA_OPTS}", flush=True)

    import ollama

    models = list(args.models or ([args.model] if args.model else
                                  model_config.CONFIGURED_MODELS))
    # Preserve order while dropping duplicates.
    models = list(dict.fromkeys(m for m in models if str(m or "").strip()))
    ctx_map = None
    if args.ctx is not None:
        sizes = [parse_ctx(v) for v in args.ctx]
        ctx_map = {model: sizes for model in models}

    client = ollama.Client(host="http://localhost:11434", timeout=1800)
    try:
        installed = installed_models(client)
    except Exception as exc:
        print(f"Ollama is not reachable at localhost:11434: {exc}")
        return 1

    reports = run_models(
        client, models, ctx_map=ctx_map, depths=args.depths,
        installed=installed,
        calibrate_fn=False if args.no_calibrate else None,
    )

    for item in reports:
        print(f"\n=== {item['model']} "
              f"(default {item['default_ctx']} / recommended {item['recommended_ctx']}) ===",
              flush=True)
        if item.get("error"):
            print("  ERROR:", item["error"])
            continue
        for row in item["rows"]:
            if row.get("error"):
                print(f"  ctx {row['ctx']}: ERROR {row['error']}")
                continue
            prompt_tps = row["probes"][0].get("prompt_tps") if row["probes"] else 0
            vram = row.get("vram")
            ram = row.get("ram")
            print(f"  ctx {row['ctx']} ({row['ctx'] // 1024}K): "
                  f"loaded={row['ps'].get('context')} "
                  f"processor={row['ps'].get('processor')} "
                  f"vram_free={vram[1] if vram else '?'} MB "
                  f"ram={ram[0] if ram else '?'}/{ram[1] if ram else '?'} MB "
                  f"gen={row['speed']['gen_tps']} tok/s "
                  f"prompt={prompt_tps} tok/s", flush=True)
            for p in row["probes"]:
                mark = "PASS" if p.get("passed") else "FAIL"
                print(f"    depth {p['depth']:.2f}: {mark} "
                      f"{p.get('prompt_tokens', '?')} tok "
                      f"({p.get('fill', '?')} filled) "
                      f"({p.get('answer', p.get('error', ''))})")

    report = build_report(
        reports, {model: model_config.context_for(model) for model in models}
    )
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=2)
    print(f"\nreport -> {args.out}", flush=True)
    for item in reports:
        if item.get("recommended_ctx"):
            pick = int(item["recommended_ctx"])
            print(f"  {item['model']}: recommended ctx {pick} "
                  f"({pick // 1024}K), configured default {item['default_ctx']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
