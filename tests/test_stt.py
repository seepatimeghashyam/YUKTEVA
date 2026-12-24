"""Local speech-to-text: payload validation, device choice, fake-model transcription."""

import base64
import sys
import threading
import time
from types import SimpleNamespace

import pytest
import stt


def test_decode_payload_accepts_base64_and_mime():
    blob = b"RIFFfakewav"
    data = {"audio": base64.b64encode(blob).decode(), "mime": "audio/webm"}

    got, mime, err = stt.decode_payload(data)

    assert got == blob and mime == "audio/webm" and err == ""


def test_decode_payload_strips_a_data_url():
    blob = b"abc"
    data = {"audio": "data:audio/wav;base64," + base64.b64encode(blob).decode()}

    got, mime, err = stt.decode_payload(data)

    assert got == blob and mime == "audio/wav" and err == ""


@pytest.mark.parametrize("data,needle", [
    ({}, "no audio"),
    ({"audio": "%%%not-base64%%%"}, "bad audio data"),
    ({"audio": "data:audio/wav;base64,"}, "empty audio"),
])
def test_decode_payload_rejects_bad_input(data, needle):
    _, _, err = stt.decode_payload(data)
    assert needle in err


def test_decode_payload_enforces_the_size_cap(monkeypatch):
    monkeypatch.setattr(stt, "MAX_AUDIO_BYTES", 4)
    data = {"audio": base64.b64encode(b"12345").decode()}

    _, _, err = stt.decode_payload(data)

    assert "too long" in err


@pytest.mark.parametrize("mime,suffix", [
    ("audio/webm;codecs=opus", ".webm"),
    ("audio/ogg", ".ogg"),
    ("audio/wav", ".wav"),
    ("", ".wav"),
])
def test_suffix_for(mime, suffix):
    assert stt.suffix_for(mime) == suffix


def test_device_plan_honours_cpu_and_cuda(monkeypatch):
    monkeypatch.setattr(stt, "cuda_runtime_ok", lambda: True)
    monkeypatch.setenv("PARTH_STT_DEVICE", "cpu")
    assert stt._device_plan() == [("cpu", "int8")]

    monkeypatch.setenv("PARTH_STT_DEVICE", "cuda")
    assert stt._device_plan()[0] == ("cuda", "float16")
    assert stt._device_plan()[-1] == ("cpu", "int8")

    monkeypatch.delenv("PARTH_STT_DEVICE", raising=False)
    assert stt._device_plan()[0] == ("cuda", "float16")
    assert stt._device_plan()[-1] == ("cpu", "int8")


def test_cuda_probe_is_cached(monkeypatch):
    monkeypatch.setattr(stt, "_CUDA_OK", None)
    monkeypatch.setattr(stt, "_DLLS_ADDED", False)
    monkeypatch.setattr(stt.sys, "platform", "win32")
    calls = []
    monkeypatch.setattr(stt.ctypes, "CDLL", lambda name: calls.append(name))

    assert stt.cuda_runtime_ok() is True
    assert stt.cuda_runtime_ok() is True
    assert calls == ["cublas64_12.dll", "cublasLt64_12.dll"]


def test_cuda_probe_caches_a_missing_runtime(monkeypatch):
    monkeypatch.setattr(stt, "_CUDA_OK", None)
    monkeypatch.setattr(stt, "_DLLS_ADDED", False)
    monkeypatch.setattr(stt.sys, "platform", "win32")

    def boom(name):
        raise OSError(name)

    monkeypatch.setattr(stt.ctypes, "CDLL", boom)

    assert stt.cuda_runtime_ok() is False
    assert stt._CUDA_OK is False


def test_auto_stays_on_cpu_without_a_cuda_runtime(monkeypatch):
    monkeypatch.delenv("PARTH_STT_DEVICE", raising=False)
    monkeypatch.setattr(stt, "_cuda_failed", False)
    monkeypatch.setattr(stt, "cuda_runtime_ok", lambda: False)

    assert stt._device_plan() == [("cpu", "int8")]


def test_force_cpu_drops_the_gpu_model(monkeypatch):
    monkeypatch.setattr(stt, "_model", object())
    monkeypatch.setattr(stt, "_model_device", "cuda")
    monkeypatch.setattr(stt, "_cuda_failed", False)
    monkeypatch.setattr(stt, "cuda_runtime_ok", lambda: True)

    stt._force_cpu()

    assert stt._model is None and stt._model_device == ""
    assert stt._cuda_failed is True
    assert stt._device_plan() == [("cpu", "int8")]


def test_auto_skips_cuda_after_it_fails_once(monkeypatch):
    monkeypatch.setattr(stt, "_cuda_failed", True)
    monkeypatch.delenv("PARTH_STT_DEVICE", raising=False)

    assert stt._device_plan() == [("cpu", "int8")]


def test_local_model_folder_is_preferred(tmp_path, monkeypatch):
    d = tmp_path / "base.en"
    d.mkdir()
    (d / "model.bin").write_bytes(b"x")
    monkeypatch.setattr(stt, "STT_DIR", tmp_path)
    monkeypatch.delenv("PARTH_STT_MODEL", raising=False)

    assert stt.find_local_model() == str(d)
    assert stt.model_ref() == str(d)


def test_env_model_beats_the_local_folder(tmp_path, monkeypatch):
    d = tmp_path / "base.en"
    d.mkdir()
    (d / "model.bin").write_bytes(b"x")
    monkeypatch.setattr(stt, "STT_DIR", tmp_path)
    monkeypatch.setenv("PARTH_STT_MODEL", "small.en")

    assert stt.model_ref() == "small.en"


def test_no_local_model_falls_back_to_the_hf_id(tmp_path, monkeypatch):
    monkeypatch.setattr(stt, "STT_DIR", tmp_path / "missing")
    monkeypatch.delenv("PARTH_STT_MODEL", raising=False)

    assert stt.find_local_model() is None
    assert stt.model_ref() == "base.en"


def test_available_is_false_without_faster_whisper(monkeypatch):
    monkeypatch.setitem(sys.modules, "faster_whisper", None)

    assert stt.available() is False
    text, err = stt.transcribe("x.wav")
    assert text == "" and "faster-whisper" in err


def test_transcribe_joins_segments_and_uses_fast_options(monkeypatch):
    class FakeModel:
        def __init__(self):
            self.calls = []

        def transcribe(self, path, **kw):
            self.calls.append((path, kw))
            return iter([SimpleNamespace(text=" hello "), SimpleNamespace(text="world")]), None

    model = FakeModel()
    monkeypatch.setattr(stt, "available", lambda: True)
    monkeypatch.setattr(stt, "_load", lambda: (model, "cpu"))

    text, err = stt.transcribe("clip.webm")

    assert (text, err) == ("hello world", "")
    assert model.calls[0][0] == "clip.webm"
    assert model.calls[0][1]["beam_size"] == 1
    assert model.calls[0][1]["vad_filter"] is True


def test_transcribe_reports_silence(monkeypatch):
    class FakeModel:
        def transcribe(self, path, **kw):
            return iter([]), None

    monkeypatch.setattr(stt, "available", lambda: True)
    monkeypatch.setattr(stt, "_load", lambda: (FakeModel(), "cpu"))

    text, err = stt.transcribe("clip.webm")

    assert text == "" and "did not hear" in err


def test_transcribe_retries_on_cpu_when_cuda_inference_fails(monkeypatch):
    class BadModel:
        def transcribe(self, path, **kw):
            raise RuntimeError("Library cublas64_12.dll is not found")

    class GoodModel:
        def transcribe(self, path, **kw):
            return iter([SimpleNamespace(text="hello there")]), None

    loads = []

    def fake_load():
        loads.append(1)
        return (BadModel(), "cuda") if len(loads) == 1 else (GoodModel(), "cpu")

    monkeypatch.setattr(stt, "available", lambda: True)
    monkeypatch.setattr(stt, "_load", fake_load)
    monkeypatch.setattr(stt, "_model", None)
    monkeypatch.setattr(stt, "_cuda_failed", False)

    text, err = stt.transcribe("clip.webm")

    assert (text, err) == ("hello there", "")
    assert len(loads) == 2
    assert stt._cuda_failed is True


def test_transcribe_never_raises_on_engine_error(monkeypatch):
    class FakeModel:
        def transcribe(self, path, **kw):
            raise RuntimeError("decoder exploded")

    monkeypatch.setattr(stt, "available", lambda: True)
    monkeypatch.setattr(stt, "_load", lambda: (FakeModel(), "cpu"))

    text, err = stt.transcribe("clip.webm")

    assert text == "" and "decoder exploded" in err


def test_idle_seconds_reads_env_and_disables(monkeypatch):
    monkeypatch.delenv("PARTH_STT_IDLE_SECONDS", raising=False)
    assert stt.idle_seconds() == 300.0

    monkeypatch.setenv("PARTH_STT_IDLE_SECONDS", " 12.5 ")
    assert stt.idle_seconds() == 12.5

    monkeypatch.setenv("PARTH_STT_IDLE_SECONDS", "0")
    assert stt.idle_seconds() == 0.0
    monkeypatch.setenv("PARTH_STT_IDLE_SECONDS", "-5")
    assert stt.idle_seconds() == 0.0
    monkeypatch.setenv("PARTH_STT_IDLE_SECONDS", "not-a-number")
    assert stt.idle_seconds() == 300.0


def test_unload_if_idle_unloads_after_timeout_and_preserves_cuda_flag(monkeypatch):
    fake_model = object()
    monkeypatch.setattr(stt, "_model", fake_model)
    monkeypatch.setattr(stt, "_model_device", "cuda")
    monkeypatch.setattr(stt, "_last_used", 100.0)
    monkeypatch.setattr(stt, "_cuda_failed", True)
    monkeypatch.setenv("PARTH_STT_IDLE_SECONDS", "60")

    assert stt.unload_if_idle(now=130.0) is False
    assert stt._model is fake_model
    assert stt.unload_if_idle(now=161.0) is True
    assert stt._model is None
    assert stt._model_device == ""
    assert stt._cuda_failed is True


def test_unload_if_idle_is_disabled_when_setting_is_zero(monkeypatch):
    fake_model = object()
    monkeypatch.setattr(stt, "_model", fake_model)
    monkeypatch.setattr(stt, "_last_used", 0.0)
    monkeypatch.setenv("PARTH_STT_IDLE_SECONDS", "0")

    assert stt.unload_if_idle(now=10**9) is False
    assert stt._model is fake_model


def test_mark_used_reschedules_the_idle_timer(monkeypatch):
    created = []

    class FakeTimer:
        def __init__(self, interval, fn, *args, **kwargs):
            self.interval = interval
            self.fn = fn
            self.daemon = False
            self.cancelled = False
            self.started = False
            created.append(self)

        def start(self):
            self.started = True

        def cancel(self):
            self.cancelled = True

    monkeypatch.setattr(stt.threading, "Timer", FakeTimer)
    monkeypatch.setattr(stt, "_model", object())
    monkeypatch.setattr(stt, "_idle_timer", None)
    monkeypatch.setattr(stt, "_last_used", 0.0)
    monkeypatch.setenv("PARTH_STT_IDLE_SECONDS", "30")

    stt._mark_used()
    first = created[-1]
    assert first.interval == 30
    assert first.started is True
    assert first.daemon is True
    assert stt._idle_timer is first
    assert stt._last_used > 0

    stt._mark_used()
    second = created[-1]
    assert first.cancelled is True
    assert second is not first
    assert second.started is True
    assert stt._idle_timer is second


def test_transcribe_schedules_idle_unload_even_when_inference_fails(monkeypatch):
    timers = []

    class FakeTimer:
        def __init__(self, interval, fn, *args, **kwargs):
            self.interval = interval
            self.fn = fn
            self.daemon = False
            self.started = False
            timers.append(self)

        def start(self):
            self.started = True

        def cancel(self):
            pass

    class BadModel:
        def transcribe(self, path, **kw):
            raise RuntimeError("decoder exploded")

    model = BadModel()
    monkeypatch.setattr(stt.threading, "Timer", FakeTimer)
    monkeypatch.setattr(stt, "_model", model)
    monkeypatch.setattr(stt, "_idle_timer", None)
    monkeypatch.setattr(stt, "_last_used", 0.0)
    monkeypatch.setattr(stt, "available", lambda: True)
    monkeypatch.setattr(stt, "_load", lambda: (model, "cpu"))
    monkeypatch.setenv("PARTH_STT_IDLE_SECONDS", "30")

    text, err = stt.transcribe("clip.webm")

    assert text == "" and "decoder exploded" in err
    assert timers and timers[-1].started is True
    assert stt._last_used > 0


def test_unload_if_idle_waits_for_a_running_transcription(monkeypatch):
    clock = {"now": 100.0}
    timers = []

    class FakeTimer:
        def __init__(self, interval, fn, *args, **kwargs):
            self.interval = interval
            self.daemon = False
            timers.append(self)

        def start(self):
            pass

        def cancel(self):
            pass

    started = threading.Event()
    release = threading.Event()

    class SlowModel:
        def transcribe(self, path, **kw):
            started.set()
            release.wait(2.0)
            return iter([SimpleNamespace(text="hello")]), None

    model = SlowModel()
    monkeypatch.setattr(stt.threading, "Timer", FakeTimer)
    monkeypatch.setattr(stt, "_now", lambda: clock["now"])
    monkeypatch.setattr(stt, "_model", model)
    monkeypatch.setattr(stt, "_model_device", "cpu")
    monkeypatch.setattr(stt, "_idle_timer", None)
    monkeypatch.setattr(stt, "_last_used", 100.0)
    monkeypatch.setattr(stt, "available", lambda: True)
    monkeypatch.setattr(stt, "_load", lambda: (model, "cpu"))
    monkeypatch.setenv("PARTH_STT_IDLE_SECONDS", "5")

    result = {}
    worker = threading.Thread(target=lambda: result.update(r=stt.transcribe("clip.webm")))
    worker.start()
    assert started.wait(2.0)

    idle_result = {}
    checker = threading.Thread(
        target=lambda: idle_result.update(v=stt.unload_if_idle(now=107.0))
    )
    checker.start()
    time.sleep(0.05)
    assert stt._model is model
    assert checker.is_alive()

    clock["now"] = 105.0
    release.set()
    worker.join(2.0)
    checker.join(2.0)

    assert result["r"] == ("hello", "")
    assert idle_result["v"] is False
    assert stt._model is model
