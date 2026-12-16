"""Opt-in live smoke: the real model, and a synthesized WAV through /api/stt.

CI never runs this. Run it on the machine that has Ollama and the speech model:

    python friday/evals/live_smoke.py            # from the repo root
    python -m evals.live_smoke                   # from friday/

It answers one question with the installed model and posts a one-second tone to
the real /api/stt route over loopback, so the token check, the JSON shape and
the transcription path are all exercised. Exit code 0 only when every check
passes; a missing optional package is reported as SKIP, not a failure.
"""

from __future__ import annotations

import base64
import io
import json
import socket
import sys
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


def _free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def check_model(model=None):
    """Ollama is up, the tag is installed, and it answers without a tool."""
    import ollama

    import FRIDAY as F

    names = [m.get("name", "") for m in F.list_models()]
    if not names:
        return False, "Ollama is not reachable at localhost:11434"
    tag = model or str(F.state.get("model") or "")
    if tag and not any(n == tag or n.split(":")[0] == tag.split(":")[0] for n in names):
        return False, f"{tag} is not installed (ollama pull {tag})"
    case = {"id": "live-answer", "model": tag or names[0],
            "prompt": "What is 2+2? Answer with just the number.",
            "expect_text_contains": "4"}
    result = run_evals.run_case(ollama.Client(host="http://localhost:11434"), case)
    return result["passed"], result["detail"]


def _speech_wav():
    """Render a short phrase with the installed voice, so STT hears real words."""
    import tts_speak

    text = "Hello Friday, this is a microphone test."
    for render in (lambda: tts_speak._neural_wav(text, 1.0),
                   lambda: tts_speak._sapi_wav(text, "", 150)):
        try:
            wav = render()
        except Exception:
            wav = None
        if wav:
            return wav, text
    return None, ""


def check_stt():
    """Post a WAV to the real route; the reply must be JSON with a text field."""
    import friday_ui as ui

    if ui.stt is None:
        return SKIP, "faster-whisper is not installed"
    if not ui.stt.available():
        return SKIP, "no speech model is available locally"

    wav, phrase = _speech_wav()
    if wav is None:
        # No voice engine: still exercise the route, but expect "heard nothing".
        wav, phrase = _tone_wav(), ""

    port = _free_port()
    saved = (ui.PORT, ui.ALLOWED_HOSTS, ui.ALLOWED_ORIGINS)
    ui.PORT = port
    ui.ALLOWED_HOSTS = {f"127.0.0.1:{port}", f"localhost:{port}"}
    ui.ALLOWED_ORIGINS = {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}
    server = ui.bind_ui()
    if server is None:
        ui.PORT, ui.ALLOWED_HOSTS, ui.ALLOWED_ORIGINS = saved
        return False, f"could not bind port {port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        import http.client

        body = json.dumps({"mime": "audio/wav",
                           "audio": base64.b64encode(wav).decode()})
        conn = http.client.HTTPConnection(ui.HOST, port, timeout=180)
        conn.request("POST", "/api/stt", body, {
            "Content-Type": "application/json",
            "Origin": f"http://{ui.HOST}:{port}",
            "X-FRIDAY-Token": ui.TOKEN,
        })
        reply = conn.getresponse()
        payload = json.loads(reply.read().decode("utf-8") or "{}")
        conn.close()
    finally:
        server.shutdown()
        server.server_close()
        ui.PORT, ui.ALLOWED_HOSTS, ui.ALLOWED_ORIGINS = saved
    if reply.status != 200:
        return False, f"/api/stt answered {reply.status}: {payload}"
    if "text" not in payload:
        return False, f"/api/stt payload has no text: {payload}"
    if not phrase:
        return True, ("route answered correctly and heard nothing from a tone"
                      if payload.get("error") else "tone transcribed, which is fine")
    heard = (payload.get("text") or "").lower()
    if not heard:
        return False, f"speech was not transcribed: {payload.get('error')}"
    words = {"hello", "friday", "microphone", "test", "this", "is", "a"}
    if not any(w in heard for w in words):
        return False, f"transcript does not match {phrase!r}: {heard!r}"
    return True, f"transcribed {phrase!r} as {payload['text']!r}"


def main(argv=None, quiet=False):
    argv = list(argv or [])
    model = None
    if "--model" in argv:
        model = argv[argv.index("--model") + 1]
    checks = [("model", lambda: check_model(model)), ("stt", check_stt)]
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
