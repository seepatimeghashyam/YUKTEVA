"""
PARTH UI - a local web face for the PARTH agent (the mind of this laptop).

Run:  python parth/parth_ui.py   (from the repo root)
Then open  http://127.0.0.1:8765  (it opens automatically).

What it is:
  * a text-first chat window with an offline voice: no canvas, no animation
  * push-to-talk mic (local Whisper transcription) + spoken replies (offline neural voices)
  * full PARTH agent loop behind it: files, PowerShell, web, memory, her real body sensors
  * binds to 127.0.0.1 only; nothing leaves the machine except a web search she chooses to run
"""
import base64
import hmac
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import tts_speak

import PARTH as P

try:
    import stt  # optional local speech-to-text (faster-whisper)
except Exception:  # pragma: no cover - missing optional dependency
    stt = None

HOST = "127.0.0.1"
PORT = 8765
HERE = Path(__file__).resolve().parent
HTML_FILE = HERE / "chat.html"
MAX_SPEAK_CHARS = 2000
DEFAULT_TTS_RATE = 175
MAX_BODY_BYTES = 20 * 1024 * 1024  # a 12 MB image becomes ~16 MB of base64

# SEC-1: a page on another site must not be able to drive the full agent.
# A random token per launch is injected into the served HTML; every /api call
# must present it, and POSTs must be same-origin JSON.
TOKEN = os.environ.get("PARTH_TOKEN") or secrets.token_urlsafe(24)
ALLOWED_HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}
ALLOWED_ORIGINS = {f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}"}


ChatId = re.compile(r"^[0-9]{8}-[0-9]{6}-[0-9a-f]{4,12}$")


def chat_id_ok(cid):
    """Only ids this app creates, so an id can never become a path."""
    return bool(ChatId.match(str(cid or "")))


def same_token(got, want):
    """Constant-time compare that tolerates non-ASCII header junk instead of raising."""
    try:
        return hmac.compare_digest(str(got).encode("utf-8", "replace"),
                                   str(want).encode("utf-8", "replace"))
    except (TypeError, ValueError):
        return False


def upload_token_ok(query):
    """Uploaded images load via <img>, which cannot send headers, so the token is a query arg."""
    return same_token(parse_qs(query).get("t", [""])[0], TOKEN)


def stt_result(data):
    """Decode and transcribe one mic payload. Returns (status, json dict)."""
    if stt is None:
        return 200, {"ok": False, "error": "speech-to-text is not installed"}
    blob, mime, err = stt.decode_payload(data)
    if err:
        return 400, {"ok": False, "error": err}
    fd, path = tempfile.mkstemp(suffix=stt.suffix_for(mime))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(blob)
        text, err = stt.transcribe(path)
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass
    return 200, {"ok": bool(text), "text": text, "error": err}


def request_ok(method, path, headers):
    """Return (ok, reason). Loopback Host, same-origin JSON POSTs, per-launch token."""
    host = (headers.get("Host") or "").strip().lower()
    if host not in ALLOWED_HOSTS:
        return False, "bad Host"
    if method == "POST":
        ctype = (headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            return False, "Content-Type must be application/json"
        origin = (headers.get("Origin") or "").strip().lower()
        if origin and origin not in ALLOWED_ORIGINS:
            return False, "bad Origin"
    if urlparse(path).path.startswith("/api/"):
        token = headers.get("X-PARTH-Token") or ""
        if not same_token(token, TOKEN):
            return False, "missing or bad token"
    return True, ""

_lock = threading.Lock()
P.state["ui"] = True
STATE = {"chat_id": None, "messages": [], "summary": "",
         "last_seen": time.time(), "model_loaded": False, "unload_at": None,
         "turn": 0, "cancel_turn": None}
# Keep the model resident while the page is in use, then release the GPU.
ACTIVE_KEEP_ALIVE = os.environ.get("PARTH_KEEP_ALIVE", "10m")
IDLE_UNLOAD = float(os.environ.get("PARTH_IDLE_UNLOAD", "300"))


def should_unload(now, last, loaded):
    """Pure idle rule: only unload something that was actually loaded."""
    return bool(loaded) and (now - last) > IDLE_UNLOAD


def cancel_unload():
    """A page load or a new message cancels a pending tab-close unload."""
    STATE["unload_at"] = None


def reap(now):
    """Unload after a tab-close grace period or IDLE_UNLOAD seconds of quiet.

    Returns True when the model was released. Safe to call when nothing is loaded.
    """
    if not STATE.get("model_loaded"):
        STATE["unload_at"] = None
        return False
    at = STATE.get("unload_at")
    due = at is not None and now >= at
    if not (due or should_unload(now, STATE.get("last_seen", 0), True)):
        return False
    with _lock:
        if not STATE.get("model_loaded"):
            STATE["unload_at"] = None
            return False
        P.unload_model()
        STATE["model_loaded"] = False
        STATE["unload_at"] = None
    return True

# ---------------------------------------------------------------- TTS backend
class TTS:
    """Speak PARTH's replies with whichever offline voice engine is installed."""

    def __init__(self):
        self.voice = os.environ.get("PARTH_VOICE", "")
        self.speed = float(os.environ.get("PARTH_TTS_SPEED", "1.0"))
        self._voices = []
        self._neural = None
        self._neural_lock = threading.Lock()
        self.backend, self.label = self._probe()
        if self.backend == "neural":
            self.voice = "neural"
            print(f"[tts] {self.label}")
        elif self.backend == "sapi":
            self._init_sapi()
        else:
            print("[tts] no engine - replies will be text only")

    def _probe(self):
        """Decide the engine in-process: sherpa/pyttsx3 get imported here anyway."""
        try:
            requested = os.environ.get("PARTH_TTS_ENGINE", "")
            engine = tts_speak.pick_engine(
                requested, tts_speak._sherpa_ok(), tts_speak._model_ready(), tts_speak._sapi_ok())
            return engine, tts_speak._engine_label(engine)
        except Exception as e:
            print(f"[tts] probe failed ({e})")
        return "none", "none"

    # ---- pyttsx3 (Windows native, offline, instant) ----
    def _init_sapi(self):
        try:
            import pyttsx3
            eng = pyttsx3.init()
            self._voices = self._safe_voices(eng)
            pick = None
            for v in self._voices:
                n = (v.get("label", "") or "").lower()
                if any(k in n for k in ("zira", "aria", "jenny", "female", "samantha", "neerja")):
                    pick = v["id"]
                    break
            if pick:
                if not self.voice:
                    self.voice = pick
            label = next((v["label"] for v in self._voices if v["id"] == self.voice), None)
            print(f"[tts] pyttsx3 active: {label or self.voice or (self._voices[0]['label'] if self._voices else 'default')}")
        except Exception as e:
            print(f"[tts] pyttsx3 unavailable ({e})")
            self.backend = "none"

    @staticmethod
    def _safe_voices(engine):
        """Sapi5 voices() can throw COMError on some Windows configs; never let it crash the UI."""
        try:
            vs = engine.getProperty("voices") or []
            return [{"id": getattr(v, "id", ""), "label": getattr(v, "name", "") or getattr(v, "id", "")} for v in vs]
        except Exception as e:
            print(f"[tts] voices enumeration failed ({e})")
            return []

    def available(self):
        return self.backend != "none"

    def voices(self):
        """Return voice options for the UI (cached at startup)."""
        if self.backend == "neural":
            return [{"id": "neural", "label": self.label}]
        return list(self._voices[:8])

    @staticmethod
    def _clean(text):
        """Strip markdown/code noise so speech sounds natural."""
        text = re.sub(r"```.*?```", " ", text, flags=re.DOTALL)
        text = re.sub(r"`([^`]*)`", r"\1", text)
        text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
        text = re.sub(r"(?m)^\s*[-*]\s+", "", text)
        text = re.sub(r"https?://\S+", " ", text)
        text = re.sub(r"[*_#>~|]+", " ", text)
        text = re.sub(r"\s+", " ", text)
        return text.strip()[:MAX_SPEAK_CHARS]

    def _neural_audio(self, text):
        """Render in-process so the 8 s model load is paid only once per launch."""
        with self._neural_lock:
            if self._neural is None:
                self._neural = tts_speak.build_neural()
            audio = self._neural.generate(text, sid=0, speed=float(self.speed or 1.0))
        return tts_speak.samples_to_wav(audio)

    def speak(self, text):
        """Return (audio_bytes, mime) or None if no TTS."""
        text = self._clean(text or "")
        if not text or not self.available():
            return None
        if self.backend == "neural":
            try:
                data = self._neural_audio(text)
                if data:
                    return data, "audio/wav"
                print("[tts] neural voice produced no audio")
            except Exception as e:
                print(f"[tts] neural engine failed ({e})")
            return None
        # SAPI/pyttsx3 is not thread-safe: keep it in a separate process.
        try:
            cmd = [sys.executable, str(HERE / "tts_speak.py"), text]
            if self.voice:
                cmd.append(self.voice)
            cmd.append(str(int(DEFAULT_TTS_RATE * self.speed)))
            p = subprocess.run(cmd, capture_output=True, check=False, timeout=90)
            if p.stdout:
                return p.stdout, "audio/wav"
            err = (p.stderr or b"").decode("utf-8", errors="replace").strip()
            if err:
                print(f"[tts] subprocess: {err[:200]}")
        except Exception as e:
            print(f"[tts] subprocess failed ({e})")
        return None


if os.environ.get("PARTH_NO_TTS"):
    class _NoTTS:
        voice = ""
        def available(self):
            return False
        def voices(self):
            return []
        def speak(self, text):
            return None
    TTS_ENGINE = _NoTTS()
else:
    TTS_ENGINE = TTS()


def prewarm_voice():
    """Load the neural voice and Whisper once in the background at startup."""
    if getattr(TTS_ENGINE, "backend", "none") == "neural":
        try:
            TTS_ENGINE._neural_audio("Hello.")
            print("[tts] neural voice warm")
        except Exception as e:
            print(f"[tts] prewarm failed ({e})")
    if stt is not None:
        try:
            if stt.available():
                stt._load()
                print("[stt] speech model warm")
        except Exception as e:
            print(f"[stt] prewarm failed ({e})")


if (not os.environ.get("PARTH_NO_TTS")
        and not os.environ.get("PARTH_NO_PREWARM")
        and (TTS_ENGINE.available() or stt is not None)):
    threading.Thread(target=prewarm_voice, daemon=True).start()


_TRACE_MARKER_RX = re.compile(r"<<<[^>]*>>>")


def trace_line(result, limit=200):
    """One clean line for the UI: no untrusted delimiters, no newlines."""
    text = _TRACE_MARKER_RX.sub(" ", str(result or ""))
    return " ".join(text.split())[:limit]


def _looks_cut_off(text):
    """True when the reply stops mid-thought rather than on a finished sentence."""
    tail = (text or "").rstrip()
    if not tail:
        return False
    return tail[-1] not in ".!?…\"'”’)]}`"


def _extend_answer(text, msgs, summary, emit, on_status, is_cancelled, rounds=2,
                   ledger=None):
    """Continue an answer that hit the token ceiling instead of cutting it mid-sentence.

    Ollama stops a reply dead at num_predict. Rather than tell the user to ask again,
    re-ask from the partial answer with an explicit "continue, do not repeat"
    instruction. Bounded: at most `rounds` extra calls, each itself capped.
    """
    for _ in range(rounds):
        cont = msgs + [{"role": "user", "content": (
            "Your previous answer was cut off at the reply limit. Continue from exactly "
            "where it stopped. Do not repeat anything you already wrote, do not restart, "
            "and do not add a preamble.")}]
        sys_text = P.system_prompt()
        ctx = P.context_message(cont, P.state.get("study"), summary, ledger)
        call = P.fit_for_call(cont, sys_text, ctx["content"])
        if emit:
            emit("\n\n")
        piece, generated = [], 0
        for chunk in P.chat_stream(
                think=False,
                model=P.state["model"],
                messages=[{"role": "system", "content": sys_text}] + call + [ctx],
                keep_alive=ACTIVE_KEEP_ALIVE,
                options={"num_ctx": P.state["ctx"], "temperature": P.TEMPERATURE,
                         "num_predict": P.MAX_REPLY_TOKENS}):
            if is_cancelled and is_cancelled():
                break
            if chunk.message.content:
                piece.append(chunk.message.content)
                if emit:
                    emit(chunk.message.content)
            if getattr(chunk, "eval_count", None):
                generated = chunk.eval_count
        part = "".join(piece).strip()
        if not part:
            break
        text = text.rstrip() + "\n\n" + part
        msgs[-1]["content"] = text
        if generated < P.MAX_REPLY_TOKENS:
            break
        if on_status:
            on_status("reply was long - still writing...")
    return text


def run_turn(user_text, on_delta=None, on_status=None, image=None, image_label="",
             is_cancelled=None):
    """One browser turn inside its own isolated turn context.

    The context carries PARTH's agent/turn/conversation identity plus a private
    copy of ``state`` for this turn, and it is torn down on success, on an
    exception and on cancellation (the early returns below), so a stopped turn
    leaves nothing behind for the next one. The body itself lives in _run_turn.
    """
    with P.reliability.turn_scope(agent="parth",
                                  conversation_id=STATE.get("chat_id") or None) as ctx:
        P.state["conversation_id"] = ctx.conversation_id
        P.state["turn_id"] = ctx.turn_id
        return _run_turn(user_text, on_delta, on_status, image, image_label,
                         is_cancelled)


def _run_turn(user_text, on_delta=None, on_status=None, image=None, image_label="",
              is_cancelled=None):
    """One full agent turn, reusing PARTH's tools + prompt. Returns (reply, trace).

    on_delta, when given, receives text as the model produces it (used by the
    streaming UI endpoint). on_status announces slow work such as a web lookup.
    Without on_delta the turn still streams from Ollama, just without forwarding
    the tokens anywhere. image names a saved attachment from /api/upload.
    """
    # Work on a copy so a failed turn never leaves a half-written conversation behind.
    # Compact first: the browser UI otherwise grows until the context overflows (F-2).
    P.new_turn()
    ledger = P.EvidenceLedger()
    tools_on = bool(P.state.get("tools", True))
    image = (image or "").strip()
    image_dropped = ""
    if image and not P.can_see_images():
        # Sending a picture to a text-only model fails the whole turn; say it instead.
        image_dropped = (f"[IMAGE] {image_label or image} was attached, but this model cannot "
                         f"read images. Say so plainly, and ask for a description or its text.")
        image = ""
    if not image and tools_on and P.can_see_images():
        image, image_label, err = P.auto_image_for(
            user_text, lambda: on_status and on_status("looking at your screen..."))
        if err:
            if on_status:
                on_status(err)
            image = ""
    if tools_on and on_status and P.AUTO_WEB and P.needs_web(user_text):
        on_status("searching the web...")
    web_ctx = P.auto_web_context(user_text) if tools_on else ""
    file_ctx = P.auto_file_context(user_text, on_status, ledger) if tools_on else ""
    msgs, summary = P.compact_with(list(STATE["messages"]), STATE.get("summary", ""))
    prior_answer = P.last_assistant_text(msgs)
    entry = {"role": "user", "content": user_text}
    if image:
        entry["image"] = image
        entry["image_name"] = image_label or image
        P.guard.mark(P.state, image_label or image, "image", image)
    msgs.append(entry)
    trace, final_text, seen = [], "", {}
    final_truncated = False
    settled = []                 # settle rules that fired this turn, in order
    answered = False             # a round ended with a plain, settled answer
    turn_chars = 0
    streamed = [False]
    policy = P.TurnPolicy(user_text, prior_answer, file_ctx, web_ctx,
                          tools_on=tools_on, ledger=ledger).start()
    if image_dropped:
        policy.nudges.insert(0, image_dropped)
    nudges = policy.nudges

    def push(chunk):
        if on_delta and chunk:
            streamed[0] = True
            on_delta(chunk)

    for round_no in range(P.MAX_TOOL_ROUNDS):
        if round_no and streamed[0]:
            on_delta("\n\n")
        sys_text = P.system_prompt()
        ctx = P.context_message(msgs, P.state.get("study"), summary, ledger)
        if not tools_on:
            ctx = {"role": "system", "content": ctx["content"] +
                   "\n\n[TOOLS OFF] Laptop tools are switched off for this chat. Answer from "
                   "the conversation and your own knowledge. If the request needs a file, the "
                   "screen, the web, or a command, say which tool you would need and that it is "
                   "off - never pretend you ran it."}
        if nudges:
            ctx = {"role": "system", "content": ctx["content"] + "\n\n" + "\n".join(nudges)}
        call_source = (P.without_last_assistant(msgs) if policy.drop_repeat else msgs)
        policy.drop_repeat = False
        call_msgs = P.fit_for_call(call_source, sys_text, ctx["content"])
        full_call = ([{"role": "system", "content": sys_text}] + call_msgs + [ctx])
        truncated = False
        for attempt in range(2):
            parts, native = [], []
            printer = P.LivePrinter(emit=push) if on_delta else None
            generated = 0
            for chunk in P.chat_stream(
                think=False if attempt else None,
                model=P.state["model"],
                messages=full_call,
                tools=P.TOOLS if tools_on else None,
                keep_alive=ACTIVE_KEEP_ALIVE,
                options={"num_ctx": P.state["ctx"], "temperature": P.TEMPERATURE,
                         "num_predict": P.MAX_REPLY_TOKENS},
            ):
                if is_cancelled and is_cancelled():
                    # The person pressed Stop: keep no part of this turn.
                    return "", trace
                m = chunk.message
                STATE["model_loaded"] = True
                if m.content:
                    parts.append(m.content)
                    if printer:
                        printer.feed(m.content)
                native.extend(m.tool_calls or [])
                if getattr(chunk, "prompt_eval_count", None):
                    P.state["prompt_tokens"] = chunk.prompt_eval_count
                    P.state["usage_estimated"] = False
                if getattr(chunk, "eval_count", None):
                    P.state["eval_tokens"] = chunk.eval_count
                    generated = chunk.eval_count
            if printer:
                printer.finish()
            truncated = generated >= P.MAX_REPLY_TOKENS
            # A thinking model can spend the whole budget reasoning and answer nothing.
            if "".join(parts).strip() or native or attempt:
                break
            if not (P.state["think"] and P.state["think_ok"]):
                break
            if on_status:
                on_status("thinking filled the reply - answering directly...")
        text = "".join(parts).strip()
        # Some models leak the tool result back into the visible text.
        text = re.sub(r"<tool_response>.*?(?:</tool_response>|$)", "", text, flags=re.DOTALL).strip()
        calls = [(tc.function.name, P.norm_args(tc.function.arguments)) for tc in native]
        if not calls:
            calls, text = P.extract_tool_calls(text)
        if not tools_on:
            calls = []          # never run a tool the person switched off
        if not calls:
            if policy.retry(text):
                continue
            text, settled = policy.settle(text)
            if "repeat_stop" in settled and on_status:
                on_status("stopped a repeated answer")
            answered = True
        entry = {"role": "assistant", "content": "" if calls else text}
        if calls:
            entry["tool_calls"] = [{"function": {"name": n, "arguments": a}} for n, a in calls]
        msgs.append(entry)
        final_text, final_truncated = text, truncated
        if not calls:
            break
        for name, args in calls:
            sig = (name, json.dumps(args, sort_keys=True, default=str))
            seen[sig] = seen.get(sig, 0) + 1
            if seen[sig] >= 2:
                result = P.DUPLICATE_CALL
            else:
                result = P.label_result(name, args, P.call_tool(name, args))
                result, turn_chars = P.trim_tool_output(result, turn_chars)
                P.note_tool_evidence(name, args, result, ledger)
                policy.tool_ran(name, args)
            first = next((ln for ln in str(result).splitlines() if ln.strip()), "")
            trace.append({"tool": name, "result": trace_line(first)})
            msgs.append({"role": "tool", "tool_name": name, "content": str(result)})
    if is_cancelled and is_cancelled():
        return "", trace
    if not answered:
        # The round limit hit with tool calls the whole way: whatever draft the
        # model left behind still has to pass the settle rules before it is
        # shown - an unsettled guess must not reach the person as an answer.
        final_text, settled = policy.settle(final_text)
        if settled and final_text:
            msgs.append({"role": "assistant", "content": final_text})
            if "repeat_stop" in settled and on_status:
                on_status("stopped a repeated answer")
    # A plain answer that hit the ceiling would reach the user mid-sentence.
    # Never continue a settled reply: its note ends "...and N more" with no
    # sentence punctuation, so the cut-off detector would fire on policy text
    # and ask the model to write prose after the note that replaced it.
    if (answered and final_truncated and final_text and not settled
            and _looks_cut_off(final_text)):
        final_text = _extend_answer(final_text, msgs, summary, push if on_delta else None,
                                    on_status, is_cancelled, ledger=ledger)
        if is_cancelled and is_cancelled():
            return "", trace
        msgs[-1]["content"] = final_text
    STATE["messages"] = msgs
    STATE["summary"] = summary
    P.state["summary"] = summary
    persist_chat()
    if final_text:
        return final_text, trace
    if trace:
        return "(I hit my tool limit without a final answer.)", trace
    return "(The model returned no answer. Try again, or switch thinking off and resend.)", trace


def open_chat(cid=None):
    """Load a saved chat into the live state, or start a fresh one."""
    chat = P.load_chat(cid) if cid else None
    if not chat:
        chat = P.new_chat()
    P.forget_web_topic()
    P.forget_file_topic()
    P.forget_chat_topic()
    P.seed_web_topic(chat.get("messages"))
    P.seed_file_dir(chat.get("messages"))
    STATE["chat_id"] = chat["id"]
    STATE["messages"] = list(chat.get("messages") or [])
    STATE["summary"] = chat.get("summary") or ""
    # This conversation replaces the committed state. A turn that is still
    # running on the old copy must not write it back over these records, or the
    # previous chat's untrusted sources would leak into this one.
    P.reliability.mark_state_reseeded()
    P.state["summary"] = STATE["summary"]
    # Provenance travels with the chat: a reopened conversation still knows
    # which untrusted sources are in its context window.
    P.state["untrusted"] = [dict(r) for r in (chat.get("untrusted") or [])
                            if isinstance(r, dict)]
    P.state["turn"] = int(chat.get("turn") or 0)
    P.state["tainted"] = bool(P.guard.pending(P.state))
    # The header reports context use immediately; Ollama corrects it on the next turn.
    P.state["prompt_tokens"] = P.est(P.system_prompt()) + sum(
        P.msg_tokens(m) for m in STATE["messages"])
    P.state["eval_tokens"] = 0
    P.state["usage_estimated"] = True
    return chat


def open_fresh_chat():
    """Start clean on open without accumulating empty chats on every restart."""
    for row in P.list_saved_chats():
        chat = P.load_chat(row["id"])
        if chat is not None and not chat.get("messages"):
            return open_chat(chat["id"])
    return open_chat(None)


def current_chat():
    if not STATE.get("chat_id"):
        return open_chat()
    chat = P.load_chat(STATE["chat_id"]) or {"id": STATE["chat_id"], "title": "New chat"}
    chat["messages"] = STATE["messages"]
    chat["summary"] = STATE["summary"]
    chat["untrusted"] = [dict(r) for r in P.state.get("untrusted") or []]
    chat["turn"] = int(P.state.get("turn") or 0)
    return chat


def persist_chat():
    cid = STATE.get("chat_id")
    if not cid:
        return None
    chat = P.load_chat(cid)
    if chat is None:
        # The conversation was deleted while this turn ran: do not recreate it.
        return None
    chat["messages"] = STATE["messages"]
    chat["summary"] = STATE["summary"]
    chat["untrusted"] = [dict(r) for r in P.state.get("untrusted") or []]
    chat["turn"] = int(P.state.get("turn") or 0)
    if chat.get("title") in (None, "", "New chat"):
        chat["title"] = P.auto_title(chat["messages"])
    return P.save_chat(chat)


def reset():
    return open_chat(None)


def sse_event(obj):
    """Encode one Server-Sent Event frame."""
    return ("data: " + json.dumps(obj, ensure_ascii=False) + "\n\n").encode("utf-8")


class DeltaSink:
    """Forward text as SSE frames, and stop quietly once the browser goes away."""

    def __init__(self, handler):
        self.handler = handler
        self.alive = True

    def __call__(self, text):
        if not self.alive or not text:
            return
        try:
            self.handler.event({"type": "delta", "text": text})
        except OSError:
            # Broken pipe / reset: let the turn finish and persist without a reader.
            self.alive = False

    def status(self, text):
        if not self.alive or not text:
            return
        try:
            self.handler.event({"type": "status", "text": text})
        except OSError:
            self.alive = False


_CONFIRM_LOCK = threading.Lock()
_CONFIRM_WAITERS = {}


def request_confirmation(prompt, handler, timeout=120.0):
    """Ask the browser and wait for Allow/Deny. Timeout or a closed tab is a deny."""
    cid = secrets.token_hex(8)
    event = threading.Event()
    with _CONFIRM_LOCK:
        _CONFIRM_WAITERS[cid] = {"event": event, "allow": False}
    try:
        handler.event({"type": "confirm", "id": cid, "prompt": str(prompt)})
        event.wait(timeout)
        with _CONFIRM_LOCK:
            return bool(_CONFIRM_WAITERS.get(cid, {}).get("allow"))
    except OSError:
        return False
    finally:
        with _CONFIRM_LOCK:
            _CONFIRM_WAITERS.pop(cid, None)


def resolve_confirmation(cid, allow):
    """Called by /api/confirm; returns False for an unknown or expired id."""
    with _CONFIRM_LOCK:
        waiter = _CONFIRM_WAITERS.get(cid)
        if not waiter:
            return False
        waiter["allow"] = bool(allow)
    waiter["event"].set()
    return True


def _can_think():
    """True unless the model positively reports it has no thinking mode."""
    caps = P.model_capabilities()
    return (not caps) or ("thinking" in caps)


def context_usage():
    """How full the context window is, in the shape both the UI and the page want."""
    used = int(P.state.get("prompt_tokens") or 0)
    ctx = int(P.effective_ctx() or 0)
    percent = round(min(100.0, used * 100.0 / ctx), 1) if ctx else 0.0
    return {"prompt_tokens": used, "ctx": ctx, "percent": percent,
            "eval_tokens": int(P.state.get("eval_tokens") or 0),
            "estimated": bool(P.state.get("usage_estimated"))}


def state_payload():
    chat = current_chat()
    return json.dumps({
        "name": P.NAME, "model": P.state["model"], "ctx": P.state["ctx"],
        "body": P.body_status(), "tts": TTS_ENGINE.available(),
        "voices": TTS_ENGINE.voices(), "current_voice": TTS_ENGINE.voice,
        "stt": stt.info() if stt else {"available": False},
        "model_loaded": bool(STATE.get("model_loaded")),
        "tools": bool(P.state.get("tools", True)),
        "think": bool(P.state.get("think", False)),
        "can_think": _can_think(),
        "can_see": P.can_see_images(),
        "chat": {"id": chat["id"], "title": chat.get("title") or "New chat"},
        "study": P.state.get("study"),
        "docs": P.docs_stats_dict(),
        "usage": context_usage(),
    })


def _html_with_token(path):
    html = path.read_text(encoding="utf-8")
    snippet = f"<script>window.PARTH_TOKEN={json.dumps(TOKEN)};</script>"
    if "</head>" in html:
        return html.replace("</head>", snippet + "\n</head>", 1)
    return snippet + html


SECURITY_HEADERS = (
    ("Content-Security-Policy", "frame-ancestors 'none'; base-uri 'none'"),
    ("X-Frame-Options", "DENY"),
)


def _add_security_headers(handler):
    for name, value in SECURITY_HEADERS:
        handler.send_header(name, value)


class LoopbackServer(ThreadingHTTPServer):
    """A second copy has to notice that the port is taken.

    The stdlib default sets SO_REUSEADDR, and on Windows that lets a second
    socket listen on the same port, so two windows would both answer. Reuse is
    off there; on POSIX it is safe (a live listener still refuses) and keeps a
    quick restart from tripping over a closing socket.
    """

    allow_reuse_address = os.name != "nt"


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        _add_security_headers(self)
        self.end_headers()
        self.wfile.write(data)

    def begin_stream(self):
        """Start an SSE response. HTTP/1.0 close delimits the body (no length)."""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        _add_security_headers(self)
        self.end_headers()

    def event(self, obj):
        self.wfile.write(sse_event(obj))
        self.wfile.flush()

    def do_GET(self):
        ok, why = request_ok("GET", self.path, self.headers)
        if not ok:
            self._send(403, why, "text/plain; charset=utf-8")
            return
        STATE["last_seen"] = time.time()
        route = urlparse(self.path).path
        if route in ("/", "/index.html", "/chat"):
            cancel_unload()
        if route in ("/", "/index.html", "/chat"):
            try:
                self._send(200, _html_with_token(HTML_FILE), "text/html; charset=utf-8")
            except Exception as e:
                self._send(500, f"Missing chat.html: {e}", "text/plain; charset=utf-8")
        elif route == "/api/state":
            self._send(200, state_payload())
        elif route == "/api/models":
            self._send(200, json.dumps({
                "models": P.list_models(), "current": P.state["model"]}))
        elif route == "/api/chats":
            self._send(200, json.dumps({
                "chats": P.list_saved_chats(),
                "current": STATE.get("chat_id"),
            }))
        elif route == "/api/chat/current":
            chat = current_chat()
            self._send(200, json.dumps({"chat": chat}))
        elif route.startswith("/uploads/"):
            # <img> cannot send the auth header, so the token rides in the query.
            name = unquote(route[len("/uploads/"):])
            if not upload_token_ok(urlparse(self.path).query):
                self._send(403, "missing or bad token", "text/plain; charset=utf-8")
                return
            blob = P.image_bytes(name)
            if not blob:
                self._send(404, "not found", "text/plain; charset=utf-8")
            else:
                ext = Path(name).suffix.lower()
                mime = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                        ".webp": "image/webp", ".gif": "image/gif",
                        ".bmp": "image/bmp"}.get(ext, "application/octet-stream")
                self._send(200, blob, mime)
        elif route == "/api/study/list":
            study = P.state.get("study")
            self._send(200, json.dumps({
                "subjects": P.study_list(),
                "active": study,
                "status": P.study_status(study),
            }))
        elif route == "/api/speak":
            # GET ?text=...  -> returns WAV audio
            qs = parse_qs(urlparse(self.path).query)
            text = (qs.get("text", [""])[0] or "").strip()
            out = TTS_ENGINE.speak(text)
            if out is None:
                self._send(204, "", "audio/wav")
                return
            audio, mime = out
            self._send(200, audio, mime)
        else:
            self._send(404, "not found", "text/plain; charset=utf-8")

    def do_POST(self):
        ok, why = request_ok("POST", self.path, self.headers)
        if not ok:
            code = 415 if "Content-Type" in why else 403
            self._send(code, why, "text/plain; charset=utf-8")
            return
        try:
            length = int(self.headers.get("Content-Length", 0) or 0)
        except (TypeError, ValueError):
            length = -1
        if length < 0 or length > MAX_BODY_BYTES:
            self.close_connection = True
            self._send(413, "request body too large", "text/plain; charset=utf-8")
            return
        raw = self.rfile.read(length) if length else b"{}"
        try:
            data = json.loads(raw or b"{}")
        except Exception:
            data = {}
        route = urlparse(self.path).path
        STATE["last_seen"] = time.time()
        if route == "/api/chat":
            cancel_unload()
            text = (data.get("text") or "").strip()
            image = (data.get("image") or "").strip()
            image_label = (data.get("image_name") or "").strip()
            if image and not P.image_bytes(image):
                image = ""
            if not text and image:
                text = "What is in this image? Be specific and only describe what is visible."
            if data.get("stream"):
                self.begin_stream()
                sink = DeltaSink(self)
                try:
                    if not text:
                        self.event({"type": "done", "reply": "", "trace": [],
                                    "body": P.body_status()})
                        return
                    with _lock:
                        STATE["turn"] = STATE.get("turn", 0) + 1
                        this_turn = STATE["turn"]
                        previous_confirm = P.state.get("confirm_ui")
                        P.state["confirm_ui"] = (
                            lambda prompt: request_confirmation(prompt, self))
                        try:
                            reply, trace = run_turn(
                                text, on_delta=sink, on_status=sink.status,
                                image=image, image_label=image_label,
                                is_cancelled=lambda: STATE.get("cancel_turn") == this_turn)
                        finally:
                            P.state["confirm_ui"] = previous_confirm
                        chat = current_chat()
                    self.event({
                        "type": "done", "reply": reply, "trace": trace, "body": P.body_status(),
                        "usage": context_usage(),
                        "chat": {"id": chat["id"], "title": chat.get("title") or "New chat"},
                    })
                except OSError:
                    pass
                except Exception as e:
                    try:
                        self.event({"type": "error", "text": str(e)})
                    except OSError:
                        pass
                return
            if not text:
                self._send(200, json.dumps({"reply": "", "trace": [], "body": P.body_status(),
                                            "usage": context_usage()}))
                return
            with _lock:
                try:
                    reply, trace = run_turn(text, image=image, image_label=image_label)
                except Exception as e:
                    reply, trace = f"My brain slipped: {e}", []
                chat = current_chat()
            self._send(200, json.dumps({
                "reply": reply, "trace": trace, "body": P.body_status(),
                "usage": context_usage(),
                "chat": {"id": chat["id"], "title": chat.get("title") or "New chat"},
            }))
        elif route == "/api/speak":
            text = (data.get("text") or "").strip()
            voice = data.get("voice")
            if voice:
                TTS_ENGINE.voice = voice
            out = TTS_ENGINE.speak(text)
            if out is None:
                self._send(204, "", "audio/wav")
                return
            audio, mime = out
            self._send(200, audio, mime)
        elif route == "/api/stt":
            code, payload = stt_result(data)
            self._send(code, json.dumps(payload))
        elif route == "/api/upload":
            name = (data.get("name") or "upload.png").strip()
            raw = (data.get("data") or "").strip()
            if "," in raw and raw.lower().startswith("data:"):
                raw = raw.split(",", 1)[1]
            try:
                blob = base64.b64decode(raw, validate=True)
            except Exception:
                self._send(400, json.dumps({"ok": False, "error": "bad image data"}))
                return
            if not blob:
                self._send(400, json.dumps({"ok": False, "error": "empty image"}))
                return
            if len(blob) > P.MAX_IMAGE_BYTES:
                self._send(413, json.dumps({
                    "ok": False,
                    "error": f"image is larger than {P.MAX_IMAGE_BYTES // 2**20} MB"}))
                return
            if Path(name).suffix.lower() not in P.IMAGE_EXTS:
                name = (Path(name).stem or "upload") + ".png"
            try:
                fname = P.save_attachment(blob, name)
            except ValueError as e:
                self._send(400, json.dumps({"ok": False, "error": str(e)}))
                return
            self._send(200, json.dumps({"ok": True, "name": fname, "label": Path(name).name,
                                        "url": f"/uploads/{fname}?t={TOKEN}"}))
        elif route == "/api/screen":
            name, label, err = P.attach_screen()
            self._send(200 if name else 500, json.dumps({
                "ok": bool(name), "name": name, "label": label,
                "url": f"/uploads/{name}?t={TOKEN}" if name else "",
                "error": err}))
        elif route == "/api/model":
            name = (data.get("model") or "").strip()
            installed = {m["name"] for m in P.list_models()}
            if name not in installed:
                self._send(400, "that model is not installed", "text/plain; charset=utf-8")
                return
            with _lock:
                P.state["model"] = name
                # A new model gets a clean thinking probe.
                P.state["think_ok"] = True
            self._send(200, json.dumps({"ok": True, "model": name}))
        elif route == "/api/stop":
            # The turn is still inside _lock, so mark the running turn instead
            # of waiting for it; run_turn drops its partial output.
            STATE["cancel_turn"] = STATE.get("turn")
            self._send(200, json.dumps({"ok": True}))
        elif route == "/api/confirm":
            cid = (data.get("id") or "").strip()
            ok = bool(re.fullmatch(r"[0-9a-f]{8,64}", cid)) and resolve_confirmation(
                cid, data.get("allow"))
            self._send(200, json.dumps({"ok": ok}))
        elif route == "/api/settings":
            if "tools" in data:
                P.state["tools"] = bool(data.get("tools"))
            if "think" in data:
                on = bool(data.get("think"))
                P.state["think"] = on
                if on:
                    # Turning it on is a fresh probe: the last model may have refused it.
                    P.state["think_ok"] = True
            self._send(200, json.dumps({"ok": True,
                                        "tools": bool(P.state.get("tools", True)),
                                        "think": bool(P.state.get("think", False))}))
        elif route == "/api/reset":
            with _lock:
                chat = reset()
            self._send(200, json.dumps({"ok": True, "chat": {"id": chat["id"],
                                                             "title": chat.get("title")}}))
        elif route == "/api/chats/new":
            with _lock:
                chat = open_chat(None)
            self._send(200, json.dumps({"chat": chat}))
        elif route == "/api/chats/open":
            cid = (data.get("id") or "").strip()
            if not chat_id_ok(cid):
                self._send(400, "bad chat id", "text/plain; charset=utf-8")
                return
            with _lock:
                chat = open_chat(cid)
            self._send(200, json.dumps({"chat": chat}))
        elif route == "/api/chats/delete":
            cid = (data.get("id") or "").strip()
            if not chat_id_ok(cid):
                self._send(400, "bad chat id", "text/plain; charset=utf-8")
                return
            # Serialize with a running turn, then move off the deleted chat so
            # persist_chat() cannot recreate the file it just removed.
            with _lock:
                ok = P.delete_chat(cid)
                if cid == STATE.get("chat_id"):
                    open_chat(None)
            self._send(200, json.dumps({"ok": ok}))
        elif route == "/api/chats/rename":
            cid = (data.get("id") or "").strip()
            if not chat_id_ok(cid):
                self._send(400, "bad chat id", "text/plain; charset=utf-8")
                return
            chat = P.rename_chat(cid, data.get("title") or "")
            self._send(200, json.dumps({"chat": chat}))
        elif route == "/api/study/start":
            path = (data.get("path") or "").strip()
            exam = (data.get("exam") or "").strip()
            subject, msg = P.study_start(path, exam or None)
            if subject:
                with _lock:
                    P.state["study"] = {"slug": subject["slug"], "current": 0, "mode": "learn"}
                    P.state["study_subject"] = subject["slug"]
            self._send(200, json.dumps({
                "ok": bool(subject), "message": msg,
                "status": P.study_status(P.state.get("study")),
            }))
        elif route == "/api/study/exam":
            with _lock:
                msg = P.set_study_exam((P.state.get("study") or {}).get("slug"),
                                       data.get("exam") or "")
            self._send(200, json.dumps({"message": msg,
                                        "status": P.study_status(P.state.get("study"))}))
        elif route == "/api/study/open":
            slug = (data.get("slug") or "").strip()
            subject = P.study_load(slug)
            if not subject:
                matches = [r for r in P.study_list()
                           if r["slug"].startswith(slug) or slug.lower() in r["title"].lower()]
                subject = P.study_load(matches[0]["slug"]) if matches else None
            if subject:
                with _lock:
                    P.state["study"] = {"slug": subject["slug"], "current": 0, "mode": "learn"}
                    P.state["study_subject"] = subject["slug"]
            self._send(200, json.dumps({
                "ok": bool(subject),
                "message": f"Opened {subject['title']}" if subject else f"No subject '{slug}'.",
                "status": P.study_status(P.state.get("study")),
            }))
        elif route == "/api/study/next":
            with _lock:
                msg = P.study_next(P.state.get("study"))
            self._send(200, json.dumps({"message": msg,
                                        "status": P.study_status(P.state.get("study"))}))
        elif route == "/api/study/review":
            with _lock:
                msg = P.study_review(P.state.get("study"))
            self._send(200, json.dumps({"message": msg,
                                        "status": P.study_status(P.state.get("study"))}))
        elif route == "/api/study/checklist":
            study = P.state.get("study") or {}
            subject = P.study_load(study.get("slug")) if study.get("slug") else None
            self._send(200, json.dumps({
                "message": P.study_checklist(subject) if subject else "No active subject.",
                "status": P.study_status(P.state.get("study"))}))
        elif route == "/api/study/grade":
            with _lock:
                msg = P.study_grade_current(P.state.get("study"),
                                            data.get("result") or "partial",
                                            data.get("note") or "")
            self._send(200, json.dumps({"message": msg,
                                        "status": P.study_status(P.state.get("study"))}))
        elif route == "/api/study/off":
            with _lock:
                P.state["study"] = None
                P.state["study_subject"] = None
            self._send(200, json.dumps({"ok": True, "status": "Study mode off."}))
        elif route == "/api/unload":
            try:
                grace = float(data.get("grace") or 0)
            except (TypeError, ValueError):
                grace = 0
            with _lock:
                if grace > 0 and STATE.get("model_loaded"):
                    STATE["unload_at"] = time.time() + grace
                    pending = True
                else:
                    P.unload_model()
                    STATE["model_loaded"] = False
                    STATE["unload_at"] = None
                    pending = False
            self._send(200, json.dumps({"ok": True, "pending": pending}))
        else:
            self._send(404, "not found", "text/plain; charset=utf-8")

    def log_message(self, *args):
        pass


def watch_idle(stop):
    """Release the GPU once the UI is quiet or a closed tab's grace period ends."""
    while not stop.wait(5.0):
        if reap(time.time()):
            print("[body] released the GPU")


def startup_report():
    """One line per problem found before serving, and never a traceback."""
    try:
        names = [m.get("name", "") for m in P.list_models()]
    except Exception:
        names = []
    model = str(P.state.get("model") or "")
    if not names:
        print("[ollama] not reachable - start Ollama, then reload this page")
    elif model and not any(n == model or n.split(":")[0] == model.split(":")[0]
                           for n in names):
        print(f"[ollama] model {model} is not installed: ollama pull {model}")
    try:
        if P.DOCS_DB.exists():
            conn = P._docs_connect()
            try:
                state = conn.execute("PRAGMA quick_check").fetchone()[0]
            finally:
                conn.close()
            if str(state).lower() != "ok":
                print(f"[docs] index check reported {state!r} - rebuild it with /docs rebuild")
    except Exception:
        print("[docs] index could not be checked; it will rebuild on the next question")


def bind_ui():
    """Bind the UI port, or return None when another copy already owns it."""
    try:
        return LoopbackServer((HOST, PORT), Handler)
    except OSError:
        return None


def main():
    P.read_memory()
    try:
        removed = P.prune_uploads()
        if removed:
            print(f"[uploads] pruned {removed} old attachment(s)")
    except Exception as e:
        print(f"[uploads] cleanup skipped: {e}")
    open_fresh_chat()
    url = f"http://{HOST}:{PORT}/"
    startup_report()
    print(f"{P.NAME} UI: {url}")
    print(f"Model {P.state['model']} | ctx {P.state['ctx']} | 'Ctrl+C' to stop")
    if TTS_ENGINE.available():
        print(f"[tts] voice: {TTS_ENGINE.voice}")
    else:
        print("[tts] no engine - replies will be text only")
    if not os.environ.get("PARTH_NO_BROWSER"):
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    stop = threading.Event()
    threading.Thread(target=watch_idle, args=(stop,), daemon=True).start()
    server = bind_ui()
    if server is None:
        print(f"{P.NAME} is already running at {url} (port {PORT} is in use).")
        print("Close that window, or stop the other copy, then start this one again.")
        return
    try:
        server.serve_forever()
    finally:
        stop.set()
        server.server_close()


if __name__ == "__main__":
    main()
