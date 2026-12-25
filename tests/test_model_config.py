"""Measured per-model context defaults shared by the agents and benchmark."""

import model_config


def test_configured_models_have_safe_context_defaults(parth, nala):
    assert "qwen3.5-9b-text" in model_config.CONFIGURED_MODELS
    assert "qwen3.5:4b" in model_config.CONFIGURED_MODELS
    assert "ornith-1.5-9b-text" in model_config.CONFIGURED_MODELS
    assert parth.NUM_CTX == model_config.context_for(
        "qwen3.5-9b-text", fallback=32768
    )
    assert nala.NUM_CTX == model_config.context_for(
        "ornith-1.5-9b-text", fallback=25600
    )


def test_context_for_uses_fallback_for_unknown_models():
    assert model_config.context_for("unlisted:7b", fallback=20480) == 20480
    assert model_config.context_for("", fallback=20480) == 20480
    assert model_config.context_for("qwen3.5-9b-text") > 0


def test_benchmark_contexts_start_at_the_configured_default():
    for model in model_config.CONFIGURED_MODELS:
        sizes = model_config.benchmark_contexts(model)
        assert sizes
        assert sizes[0] == model_config.context_for(model)
        assert len(set(sizes)) == len(sizes)
        assert all(isinstance(size, int) and size >= 512 for size in sizes)
    assert model_config.benchmark_contexts("unlisted:7b", fallback=16384)[0] == 16384
