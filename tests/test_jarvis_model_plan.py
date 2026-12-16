"""GPU planning has to read the model metadata Ollama actually returns.

Ollama's /api/show reports the GGUF keys under ``model_info``. JARVIS read
``modelinfo``, which is empty on the installed version, so ``model_gpu_layers()``
always returned None. That silently disabled the whole plan: no layer count was
forced, ``ensure_gpu_plan()`` returned early, and the context ladder that is
supposed to step 32K down to something that fits never ran. Ollama's own auto-fit
then decides, which is exactly the silent CPU spill the ladder exists to avoid.
"""

from types import SimpleNamespace


def _show(**fields):
    def fake(_model):
        return SimpleNamespace(**fields)

    return fake


def test_layer_count_is_read_from_model_info(jarvis, monkeypatch):
    """The key the installed Ollama actually uses."""
    jarvis._GPU_LAYERS.clear()
    monkeypatch.setattr(jarvis, "client", SimpleNamespace(
        show=_show(model_info={"qwen35.block_count": 33, "qwen35.context_length": 262144})))
    assert jarvis.model_gpu_layers("ornith-1.5-9b-text") == 34


def test_layer_count_still_works_from_the_older_key(jarvis, monkeypatch):
    jarvis._GPU_LAYERS.clear()
    monkeypatch.setattr(jarvis, "client", SimpleNamespace(
        show=_show(modelinfo={"llama.block_count": 31})))
    assert jarvis.model_gpu_layers("some-model") == 32


def test_unknown_model_returns_none_instead_of_guessing(jarvis, monkeypatch):
    jarvis._GPU_LAYERS.clear()
    monkeypatch.setattr(jarvis, "client", SimpleNamespace(show=_show(model_info={})))
    assert jarvis.model_gpu_layers("mystery") is None


def test_show_failure_returns_none(jarvis, monkeypatch):
    jarvis._GPU_LAYERS.clear()

    def boom(_model):
        raise RuntimeError("ollama down")

    monkeypatch.setattr(jarvis, "client", SimpleNamespace(show=boom))
    assert jarvis.model_gpu_layers("mystery") is None


def test_plan_forces_the_layer_count_once_it_is_known(jarvis, monkeypatch):
    """With a real layer count, the plan must actually pin it (no silent auto-fit)."""
    jarvis._GPU_LAYERS.clear()
    monkeypatch.setitem(jarvis.state, "model", "ornith-1.5-9b-text")
    monkeypatch.setitem(jarvis.state, "num_gpu", None)
    monkeypatch.setitem(jarvis.state, "gpu_checked", None)
    monkeypatch.setitem(jarvis.state, "ctx", 16384)
    monkeypatch.setattr(jarvis, "client", SimpleNamespace(
        show=_show(model_info={"qwen35.block_count": 33})))
    probed = []
    monkeypatch.setattr(jarvis, "_probe_ctx", lambda ctx, layers: probed.append((ctx, layers)))
    jarvis.ensure_gpu_plan()
    assert jarvis.state["num_gpu"] == 34
    assert probed == [(16384, 34)]
