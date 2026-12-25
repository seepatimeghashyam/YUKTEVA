"""Per-model context defaults measured on the target Windows machine.

The values here are the safe starting windows for the configured local models
(RTX 4050 Laptop, 6 GB VRAM, Ollama 100% GPU without CPU spill). They are
deliberately a small, explicit table rather than automatic model switching:
Ollama can only hold one of these models at a time, so the agents pick the
configured default for the model in use and never load another model to
decide. Re-run ``PARTH/evals/ctx_bench.py`` on the machine after a model or
Ollama upgrade, then update this table by hand from the JSON report.
"""
from __future__ import annotations

DEFAULT_CTX = 32768

MODEL_PROFILES = {
    "qwen3.5-9b-text": {
        "ctx": 32768,
        "agent": "PARTH primary",
        # PARTH measured ~30 tok/s generation through ~32k context on the
        # target RTX 4050 6 GB machine; README also records ~28.6 tok/s at 20k.
        "source": "PARTH NUM_CTX measurement (32K generation holds on GPU)",
        "benchmark_ctx": (32768, 40960, 49152),
    },
    "qwen3.5:4b": {
        "ctx": 32768,
        "agent": "PARTH vision/fallback",
        # Existing PARTH fallback window; OCR uses its own 12288 window.
        "source": "PARTH fallback default; OCR_NUM_CTX stays 12288",
        "benchmark_ctx": (32768, 40960, 49152),
    },
    "ornith-1.5-9b-text": {
        "ctx": 25600,
        "agent": "NALA",
        # NALA measured 100% GPU at 31.2 tok/s with all 34 layers.
        "source": "NALA NUM_CTX measurement (25600 fully on GPU)",
        "benchmark_ctx": (25600, 32768, 40960),
    },
}

CONFIGURED_MODELS = tuple(MODEL_PROFILES)


def context_for(model, fallback=None):
    """Safe default context window for ``model``.

    Unknown models keep the caller's historical fallback (or ``DEFAULT_CTX``),
    so a new model id never inherits a window measured for a different one.
    """
    name = str(model or "").strip()
    profile = MODEL_PROFILES.get(name)
    if profile:
        return int(profile["ctx"])
    if fallback is not None:
        return int(fallback)
    return int(DEFAULT_CTX)


def benchmark_contexts(model, fallback=None):
    """Context sizes the local benchmark tries for ``model``.

    Starts at the configured default and probes two larger windows so the
    report can show whether there is safe GPU headroom without shrinking below
    the known-good default.
    """
    name = str(model or "").strip()
    profile = MODEL_PROFILES.get(name)
    if profile and profile.get("benchmark_ctx"):
        return [int(size) for size in profile["benchmark_ctx"]]
    base = context_for(name, fallback)
    sizes = [base]
    for step in (8192, 16384):
        candidate = base + step
        if candidate not in sizes:
            sizes.append(candidate)
    return sizes
