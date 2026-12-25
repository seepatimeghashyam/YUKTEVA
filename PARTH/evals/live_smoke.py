"""Opt-in live smoke: the real model, OCR page, docs index, and runtime voice.

CI never runs this. Run it on the machine that has Ollama, the vision model
(qwen3.5:4b for OCR), and the speech models:

    python PARTH/evals/live_smoke.py             # from the repo root
    python -m evals.live_smoke                   # from PARTH/

It answers one question with the installed model, transcribes a generated
image-only PDF page with the active vision model, round-trips a temp file
through the docs index, and round-trips synthesized speech through the runtime
/v1/voice routes over loopback. Exit code 0 only when every check passes; a
missing optional package or model is reported as SKIP, not a failure.
"""

from __future__ import annotations

import array
import io
import json
import sys
import tempfile
import threading
import wave
from pathlib import Path

HERE = Path(__file__).resolve()
for _p in (HERE.parents[1], HERE.parents[2]):        # friday/, repo root
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

try:                                                 # imported as evals.live_smoke
    from . import run_evals
except ImportError:                                  # run as a plain script
    import run_evals

SKIP = None


def _tone_wav(seconds=1.0, rate=16000, hz=440.0):
    """A quiet mono 16-bit WAV, built in memory (no fixture file)."""
    import math

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        frames = bytearray()
        for i in range(int(rate * seconds)):
            sample = int(6000 * math.sin(2 * math.pi * hz * i / rate))
            frames += int(sample).to_bytes(2, "little", signed=True)
        wav.writeframes(bytes(frames))
    return buf.getvalue()


def check_model(model=None):
    """Ollama is up, the tag is installed, and it answers without a tool."""
    import ollama

    import PARTH as P

    names = [m.get("name", "") for m in P.list_models()]
    if not names:
        return False, "Ollama is not reachable at localhost:11434"
    tag = model or str(P.state.get("model") or "")
    if tag and not any(n == tag or n.split(":")[0] == tag.split(":")[0] for n in names):
        return False, f"{tag} is not installed (ollama pull {tag})"
    case = {"id": "live-answer", "model": tag or names[0],
            "prompt": "What is 2+2? Answer with just the number.",
            "expect_text_contains": "4"}
    result = run_evals.run_case(ollama.Client(host="http://localhost:11434"), case)
    return result["passed"], result["detail"]


def check_ocr_page(model="qwen3.5:4b"):
    """Transcribe a generated image-only PDF page with the active vision model."""
    try:
        import pymupdf
    except ImportError:
        try:
            import fitz as pymupdf
        except ImportError:
            return SKIP, "PyMuPDF is not installed"

    import PARTH as P

    if P._pdf_reader() is None:
        return SKIP, "pypdf is not installed"
    names = [m.get("name", "") for m in P.list_models()]
    tag = model or "qwen3.5:4b"
    if not names:
        return SKIP, f"Ollama is not reachable at localhost:11434 (needs {tag})"
    if not any(n == tag or n.split(":")[0] == tag.split(":")[0] for n in names):
        return SKIP, f"{tag} is not installed (ollama pull {tag})"

    previous = P.state.get("model")
    caps = getattr(P, "_CAPS", None)
    saved_caps = dict(caps) if isinstance(caps, dict) else None
    result = ""
    try:
        if previous and previous != tag:
            try:
                P.unload_model()
            except Exception:
                pass
        P.state["model"] = tag
        if isinstance(caps, dict):
            caps.update(model="", caps=frozenset())
        capabilities = P.model_capabilities()
        if capabilities and "vision" not in capabilities:
            return False, f"{tag} does not report vision capability"
        with tempfile.TemporaryDirectory(prefix="yukteva-ocr-") as tmp:
            pdf = Path(tmp) / "scan.pdf"
            source = pymupdf.open()
            page = source.new_page(width=595, height=842)
            page.insert_text((72, 120), "OCR SMOKE 4721", fontsize=36)
            image = page.get_pixmap(dpi=150).tobytes("png")
            source.close()
            scan = pymupdf.open()
            scan_page = scan.new_page(width=595, height=842)
            scan_page.insert_image(scan_page.rect, stream=image)
            scan.save(str(pdf))
            scan.close()
            result = P.ocr_pdf(str(pdf))
    except Exception as exc:
        return False, f"OCR raised {type(exc).__name__}: {exc}"
    finally:
        try:
            if P.state.get("model") == tag:
                P.unload_model()
        except Exception:
            pass
        P.state["model"] = previous
        if saved_caps is not None and isinstance(caps, dict):
            caps.clear()
            caps.update(saved_caps)
    if not isinstance(result, str) or result.startswith("ERROR:"):
        return False, f"OCR failed: {result}"
    low = result.lower()
    if "ocr smoke" not in low or "4721" not in low:
        return False, f"OCR transcript did not match the page: {result[:200]!r}"
    return True, f"transcribed an image-only page with {tag}"


def check_docs_index_roundtrip():
    """Index a temp file through /docs, cite it, edit it, and drop the stale text."""
    import PARTH as P

    if getattr(P, "docs", None) is None:
        return SKIP, "docs index is unavailable"
    with tempfile.TemporaryDirectory(prefix="yukteva-docs-") as tmp:
        base = Path(tmp)
        doc = base / "smoke.txt"
        doc.write_text(
            "The YUKTEVA smoke test codename is bluebird.", encoding="utf-8"
        )
        saved_db = P.DOCS_DB
        stats = getattr(P, "_DOCS_STATS", None)
        saved_stats = dict(stats) if isinstance(stats, dict) else None
        try:
            P.DOCS_DB = base / "docs.db"
            if isinstance(stats, dict):
                stats.update(at=0.0, value={})
            indexed = P.docs_command(f"add {doc}")
            if "Indexed 1 file" not in indexed:
                return False, f"/docs add failed: {indexed}"
            hit = P.docs_lookup("bluebird")
            if (
                "smoke.txt" not in hit
                or "bluebird" not in hit
                or "[source: " not in hit
            ):
                return False, f"docs lookup missed the file: {hit[:200]!r}"
            doc.write_text(
                "The YUKTEVA smoke test codename is now greenfinch for the roundtrip.",
                encoding="utf-8",
            )
            fresh = P.docs_lookup("greenfinch")
            if "greenfinch" not in fresh or "smoke.txt" not in fresh:
                return False, f"docs lookup missed the edited text: {fresh[:200]!r}"
            stale = P.docs_lookup("bluebird")
            if "[source:" in stale or (
                "No relevant passages" not in stale
                and "No documents are indexed" not in stale
            ):
                return False, f"docs lookup returned stale text: {stale[:200]!r}"
        except Exception as exc:
            return False, f"docs roundtrip raised {type(exc).__name__}: {exc}"
        finally:
            P.DOCS_DB = saved_db
            if saved_stats is not None and isinstance(stats, dict):
                stats.clear()
                stats.update(saved_stats)
    return True, "docs add, cited lookup and edit refresh roundtrip passed"


def _wav_to_pcm16k(data):
    """Convert mono/stereo 16-bit WAV bytes to raw 16 kHz mono PCM."""
    with wave.open(io.BytesIO(data), "rb") as wav:
        channels = wav.getnchannels()
        width = wav.getsampwidth()
        rate = wav.getframerate()
        frames = wav.readframes(wav.getnframes())
    if width != 2:
        raise ValueError(f"expected 16-bit WAV, got {width * 8}-bit")
    samples = array.array("h")
    samples.frombytes(frames)
    if sys.byteorder != "little":
        samples.byteswap()
    if channels > 1:
        samples = samples[::channels]
    if rate != 16000 and len(samples) > 1:
        count = max(1, int(len(samples) * 16000 / rate))
        step = rate / 16000.0
        resampled = array.array("h")
        for i in range(count):
            pos = i * step
            lo = min(int(pos), len(samples) - 1)
            hi = min(lo + 1, len(samples) - 1)
            frac = pos - int(pos)
            resampled.append(int(samples[lo] * (1.0 - frac) + samples[hi] * frac))
        samples = resampled
    if sys.byteorder != "little":
        samples.byteswap()
    return samples.tobytes()


def check_stt():
    """Round-trip speech through the runtime /v1/voice routes."""
    import http.client

    from runtime import server as runtime_server
    from runtime.backend import RuntimeBackend

    root = HERE.parents[2]
    voice_dir = root / "models" / "voice"
    token = "live-smoke-token"
    with tempfile.TemporaryDirectory(prefix="yukteva-voice-") as tmp:
        try:
            server = runtime_server.create_server(
                token=token,
                port=0,
                backend=RuntimeBackend(),
                journal_file=Path(tmp) / "turn_events.jsonl",
                voice_dir=voice_dir if voice_dir.is_dir() else None,
            )
        except Exception as exc:
            return False, f"runtime server failed: {type(exc).__name__}: {exc}"
        thread = threading.Thread(
            target=server.serve_forever,
            kwargs={"poll_interval": 0.01},
            daemon=True,
        )
        thread.start()

        def request(method, path, body=None, content_type=None):
            headers = {"Authorization": f"Bearer {token}"}
            if content_type:
                headers["Content-Type"] = content_type
            conn = http.client.HTTPConnection(
                "127.0.0.1", server.server_port, timeout=180
            )
            try:
                conn.request(method, path, body=body, headers=headers)
                response = conn.getresponse()
                return response.status, response.read()
            finally:
                conn.close()

        try:
            status, raw = request("GET", "/v1/voice/status")
            if status != 200:
                return False, f"/v1/voice/status answered {status}: {raw[:200]!r}"
            voice_status = json.loads(raw.decode("utf-8") or "{}")
            stt = voice_status.get("stt") or {}
            if not stt.get("available"):
                return SKIP, f"speech-to-text unavailable: {stt.get('reason', 'unknown')}"
            tts = voice_status.get("tts") or {}
            if not tts.get("available"):
                return SKIP, f"text-to-speech unavailable: {tts.get('reason', 'unknown')}"

            phrase = "Hello, this is a microphone test."
            status, wav = request(
                "POST",
                "/v1/voice/speak",
                body=json.dumps({"text": phrase}),
                content_type="application/json",
            )
            if status != 200:
                return False, f"/v1/voice/speak answered {status}: {wav[:200]!r}"
            status, raw = request(
                "POST",
                "/v1/voice/transcribe",
                body=_wav_to_pcm16k(wav),
                content_type="application/octet-stream",
            )
            if status != 200:
                return False, f"/v1/voice/transcribe answered {status}: {raw[:200]!r}"
            payload = json.loads(raw.decode("utf-8") or "{}")
            if "text" not in payload:
                return False, f"/v1/voice/transcribe payload has no text: {payload}"
            heard = str(payload.get("text") or "").lower()
            if not heard:
                return False, "speech was not transcribed"
            words = {"hello", "microphone", "test", "this", "is", "a"}
            if not any(word in heard for word in words):
                return False, f"transcript does not match {phrase!r}: {heard!r}"
            return True, f"transcribed {phrase!r} as {payload['text']!r}"
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


def main(argv=None, quiet=False):
    argv = list(argv or [])
    model = None
    if "--model" in argv:
        model = argv[argv.index("--model") + 1]
    checks = [
        ("model", lambda: check_model(model)),
        ("ocr", check_ocr_page),
        ("docs", check_docs_index_roundtrip),
        ("stt", check_stt),
    ]
    failed = 0
    for name, run in checks:
        passed, detail = run()
        mark = "SKIP" if passed is SKIP else ("PASS" if passed else "FAIL")
        if passed is False:
            failed += 1
        if not quiet:
            print(f"[{mark}] {name}: {detail}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
