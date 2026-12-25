"""Pure helpers in the context benchmark (no model needed)."""

import json
from types import SimpleNamespace

import evals.ctx_bench as B
import model_config


def test_parse_ctx_accepts_k_and_raw_ints():
    assert B.parse_ctx("32k") == 32768
    assert B.parse_ctx("42k") == 43008
    assert B.parse_ctx("48k") == 49152
    assert B.parse_ctx("43008") == 43008


def test_build_document_inserts_one_needle_at_the_requested_depth():
    doc = B.build_document(B.NEEDLE, target=100_000, depth=0.5)

    assert doc.count(B.NEEDLE) == 1
    pos = doc.index(B.NEEDLE) / len(doc)
    assert 0.35 < pos < 0.65


def test_build_document_depth_zero_is_near_the_start():
    doc = B.build_document(B.NEEDLE, target=100_000, depth=0.0)
    assert doc.index(B.NEEDLE) < len(doc) * 0.05


def test_build_document_depth_one_is_near_the_end():
    doc = B.build_document(B.NEEDLE, target=100_000, depth=1.0)
    assert doc.index(B.NEEDLE) > len(doc) * 0.95


def test_build_document_grows_with_the_context():
    small = B.build_document(B.NEEDLE, B.target_chars(32768), 0.5)
    big = B.build_document(B.NEEDLE, B.target_chars(49152), 0.5)
    assert len(big) > len(small)


def test_build_document_hits_the_target_length():
    target = 100_000
    doc = B.build_document(B.NEEDLE, target, 0.5)

    assert abs(len(doc) - target) < target * 0.03


def test_fit_tokens_per_char_recovers_a_linear_relationship():
    samples = [(4000, 1020), (20000, 5020)]

    slope, intercept = B.fit_tokens_per_char(samples)

    assert round(slope, 3) == 0.25
    assert round(intercept) == 20


def test_fit_tokens_per_char_rejects_noise_and_short_samples():
    assert B.fit_tokens_per_char([(1000, 0)]) is None
    assert B.fit_tokens_per_char([(1000, 500), (1000, 0)]) is None
    assert B.fit_tokens_per_char([(1000, 5000), (2000, 9000)]) is None


def test_target_chars_uses_the_measured_fit():
    fit = (0.25, 20.0)  # 4 chars per token

    chars = B.target_chars(4096, fit)

    assert abs(chars / 4 + 20 - B.TARGET_FILL * 4096) < 2


def test_target_chars_falls_back_without_a_fit():
    assert B.target_chars(4096) == B.target_chars(4096, None)
    assert B.target_chars(4096) > 1000


def test_chat_disables_thinking():
    seen = {}

    class Client:
        def chat(self, **kw):
            seen.update(kw)
            return "reply"

        def generate(self, **kw):
            return None

    got = B.chat(Client(), "m", [{"role": "user", "content": "hi"}],
                 num_ctx=4096)

    assert got == "reply"
    assert seen["think"] is False
    assert seen["options"]["num_ctx"] == 4096


def test_score_needle_is_exact_on_the_code():
    assert B.score_needle("The code is FALCON-7391.")
    assert B.score_needle("falcon-7391")
    assert not B.score_needle("FALCON-0000")
    assert not B.score_needle("")


def test_parse_ps_reads_gpu_and_context():
    text = ("NAME          ID     SIZE     PROCESSOR    CONTEXT    UNTIL\n"
            "qwen3.5:4b    d8b0    4.1 GB   100% GPU     32768      8 minutes from now\n")

    got = B.parse_ps(text, "qwen3.5:4b")

    assert got["processor"] == "100% GPU"
    assert got["context"] == 32768


def test_parse_ps_flags_cpu_spill():
    text = ("qwen3.5:4b    d8b0    5.2 GB   40%/60% CPU/GPU   49152   8 minutes\n")

    assert "CPU" in B.parse_ps(text, "qwen3.5:4b")["processor"]


def test_recommend_keeps_the_baseline_when_nothing_beats_it():
    base = {"ctx": 32768, "ok": True, "ps": {"processor": "100% GPU"},
            "vram": (5000, 800), "speed": {"gen_tps": 40.0}}
    slow = {"ctx": 49152, "ok": True, "ps": {"processor": "100% GPU"},
            "vram": (5800, 100), "speed": {"gen_tps": 12.0}}

    assert B.recommend([base, slow], 32768) == 32768


def test_recommend_picks_a_larger_context_that_holds_up():
    base = {"ctx": 32768, "ok": True, "ps": {"processor": "100% GPU"},
            "vram": (5000, 800), "speed": {"gen_tps": 40.0}}
    bigger = {"ctx": 43008, "ok": True, "ps": {"processor": "100% GPU"},
              "vram": (5400, 600), "speed": {"gen_tps": 36.0}}

    assert B.recommend([base, bigger], 32768) == 43008


def test_default_sizes_follow_the_configured_model_default():
    for model in model_config.CONFIGURED_MODELS:
        sizes = B.default_sizes(model)
        assert sizes[0] == model_config.context_for(model)


def test_ps_snapshot_reads_the_actual_loaded_window_from_client_ps():
    class Client:
        def ps(self):
            return SimpleNamespace(models=[SimpleNamespace(
                model="qwen3.5:4b", context_length=20480,
                size=4_000, size_vram=4_000)])

    assert B.ps_snapshot("qwen3.5:4b", Client()) == {
        "processor": "100% GPU", "context": 20480,
    }


def test_ps_snapshot_flags_client_side_cpu_spill():
    class Client:
        def ps(self):
            return SimpleNamespace(models=[SimpleNamespace(
                model="qwen3.5:4b", context_length=49152,
                size=5_000, size_vram=2_000)])

    got = B.ps_snapshot("qwen3.5:4b", Client())

    assert "CPU" in got["processor"]
    assert got["context"] == 49152


def test_parse_meminfo_reports_used_and_total_mb():
    text = ("MemTotal:       16384000 kB\n"
            "MemFree:         2000000 kB\n"
            "MemAvailable:    6144000 kB\n")

    assert B.parse_meminfo(text) == (10_000, 16_000)


def test_unload_all_frees_every_loaded_model():
    events = []

    class Client:
        loaded = ["other:7b", "qwen3.5-9b-text"]

        def ps(self):
            return SimpleNamespace(models=[
                SimpleNamespace(model=name) for name in list(self.loaded)
            ])

        def generate(self, **kw):
            events.append(kw["model"])
            self.loaded.remove(kw["model"])

    client = Client()
    B.unload_all(client)

    assert client.loaded == []
    assert events == ["other:7b", "qwen3.5-9b-text"]


def test_run_model_unloads_before_every_context_and_after(monkeypatch):
    events = []

    class Client:
        pass

    monkeypatch.setattr(B, "unload_all", lambda _c: events.append("unload_all"))
    monkeypatch.setattr(B, "unload", lambda _c, m: events.append(f"unload:{m}"))

    def fake_run_ctx(_client, model, ctx, depths, fit):
        events.append(f"run:{model}:{ctx}")
        return {"ctx": ctx, "ok": True}

    monkeypatch.setattr(B, "run_ctx", fake_run_ctx)

    rows = B.run_model(Client(), "m1", [1024, 2048])

    assert [row["ctx"] for row in rows] == [1024, 2048]
    assert events == [
        "unload_all", "run:m1:1024",
        "unload_all", "run:m1:2048",
        "unload:m1",
    ]


def test_run_models_reports_each_model_and_never_overlaps(monkeypatch):
    calls = []
    events = []

    class Client:
        pass

    def fake_calibrate(_client, model):
        events.append(("calibrate", model))
        return ([(4000, 1000)], (0.25, 0.0))

    monkeypatch.setattr(B, "calibrate", fake_calibrate)
    monkeypatch.setattr(B, "unload_all", lambda _c: events.append(("unload", "")))

    def fake_run_model(_client, model, sizes, depths=None, fit=None):
        calls.append((model, list(sizes)))
        events.append(("run", model))
        return [{"ctx": size, "ok": size == sizes[0],
                 "ps": {"processor": "100% GPU"},
                 "vram": (5000, 800), "speed": {"gen_tps": 40.0}}
                for size in sizes]

    monkeypatch.setattr(B, "run_model", fake_run_model)

    reports = B.run_models(Client(), ["qwen3.5-9b-text", "ornith-1.5-9b-text"])

    assert [r["model"] for r in reports] == [
        "qwen3.5-9b-text", "ornith-1.5-9b-text",
    ]
    assert [c[0] for c in calls] == ["qwen3.5-9b-text", "ornith-1.5-9b-text"]
    assert all(r["recommended_ctx"] == r["default_ctx"] for r in reports)
    assert reports[0]["default_ctx"] == model_config.context_for("qwen3.5-9b-text")
    assert events == [
        ("unload", ""), ("calibrate", "qwen3.5-9b-text"), ("run", "qwen3.5-9b-text"),
        ("unload", ""), ("calibrate", "ornith-1.5-9b-text"),
        ("run", "ornith-1.5-9b-text"), ("unload", ""),
    ]


def test_build_report_is_json_ready_and_records_machine_info():
    reports = [{
        "model": "m1", "rows": [], "recommended_ctx": 32768,
        "tokens_per_char": 0.25, "default_ctx": 32768,
    }]

    report = B.build_report(reports, {"qwen3.5-9b-text": 32768})
    encoded = json.dumps(report)

    assert reports[0]["default_ctx"] == 32768
    assert report["models"] == reports
    assert report["configured_defaults"] == {"qwen3.5-9b-text": 32768}
    assert report["machine"]["platform"]
    assert "m1" in encoded
