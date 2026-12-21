"""Tests for the additive local voice tier (runtime.voice + /v1/voice routes)."""

from __future__ import annotations

import http.client
import io
import json
import sys
import tarfile
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from runtime import server as runtime_server  # noqa: E402
from runtime.protocol import ProtocolError  # noqa: E402
from runtime.voice import (  # noqa: E402
    LEXICON_ASSET,
    MAX_AUDIO_BYTES,
    STT_ASSET,
    TN_ASSET,
    TTS_ASSET,
    VoiceInstallError,
    VoiceManager,
    _Asset,
    _safe_extract,
    _safe_relative_parts,
    resolve_voice_dir,
)

TOKEN = "voice-test-token"


def _serve(srv):
    thread = threading.Thread(
        target=srv.serve_forever,
        kwargs={"poll_interval": 0.01},
        daemon=True,
    )
    thread.start()
    try:
        yield srv
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=2)


@pytest.fixture
def voice_server(tmp_path):
    srv = runtime_server.create_server(
        token=TOKEN,
        port=0,
        journal_file=tmp_path / "journal" / "turn_events.jsonl",
    )
    yield from _serve(srv)


def _http(
    port: int,
    method: str,
    path: str,
    *,
    body: bytes | None = None,
    json_body: object | None = None,
    token: str | None = TOKEN,
    content_type: str | None = None,
) -> tuple[int, dict[str, str], bytes]:
    headers: dict[str, str] = {}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    payload = body
    if json_body is not None:
        payload = json.dumps(json_body).encode("utf-8")
        content_type = content_type or "application/json"
    if content_type:
        headers["Content-Type"] = content_type
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request(method, path, body=payload, headers=headers)
        response = conn.getresponse()
        data = response.read()
        return response.status, {k.lower(): v for k, v in response.getheaders()}, data
    finally:
        conn.close()


def _json(data: bytes) -> dict:
    return json.loads(data.decode("utf-8"))


# --------------------------------------------------------------------------- #
# Unit tests
# --------------------------------------------------------------------------- #


def test_resolve_voice_dir_prefers_env_and_journal_sibling(tmp_path, monkeypatch):
    journal = tmp_path / "journal" / "turn_events.jsonl"
    assert resolve_voice_dir(journal) == (tmp_path / "journal" / "voice").resolve()

    override = tmp_path / "custom-voice"
    monkeypatch.setenv("YUKTEVA_VOICE_DIR", str(override))
    assert resolve_voice_dir(journal) == override.resolve()


def test_status_reports_missing_models_honestly(tmp_path):
    manager = VoiceManager(tmp_path / "voice")
    status = manager.status()
    assert status["tier"] == "lightweight"
    assert status["engine"]["name"] == "sherpa-onnx"
    assert status["limits"] == {
        "max_audio_seconds": 60,
        "max_text_chars": 4000,
        "sample_rate": 16000,
    }
    assert status["stt"]["installed"] is False
    assert status["stt"]["available"] is False
    assert set(status["stt"]["missing"]) == {"encoder", "decoder", "tokens"}
    assert status["tts"]["installed"] is False
    assert set(status["tts"]["missing"]) == {"model", "tokens", "lexicon"}
    assert status["install"]["active"] is False
    assert status["install"]["phase"] == "idle"
    assert status["voice_dir"] == str((tmp_path / "voice").resolve())


def test_status_reports_installed_models_ready_for_available_engine(tmp_path):
    root = tmp_path / "voice"
    (root / "stt").mkdir(parents=True)
    for name in ("encoder_model.ort", "decoder_model_merged.ort", "tokens.txt"):
        (root / "stt" / name).write_bytes(b"x")
    tts = root / "tts"
    (tts / "english-tn").mkdir(parents=True)
    (tts / "en_US-amy-low.onnx").write_bytes(b"x")
    (tts / "tokens.txt").write_bytes(b"x")
    (tts / "lexicon-en-us.txt").write_bytes(b"x")
    (tts / "english-tn" / "english_tn.fst").write_bytes(b"x")

    status = VoiceManager(root).status()
    assert status["stt"]["installed"] is True
    assert status["tts"]["installed"] is True
    assert status["stt"]["available"] is status["engine"]["available"]
    assert status["tts"]["available"] is status["engine"]["available"]
    if status["engine"]["available"]:
        assert status["stt"]["reason"] == "ready"
        assert status["tts"]["reason"] == "ready"
    else:
        assert status["stt"]["reason"] == "engine_unavailable"
        assert status["tts"]["reason"] == "engine_unavailable"


def test_tts_reports_missing_lexicon_separately(tmp_path):
    root = tmp_path / "voice"
    tts = root / "tts"
    tts.mkdir(parents=True)
    (tts / "en_US-amy-low.onnx").write_bytes(b"x")
    (tts / "tokens.txt").write_bytes(b"x")
    status = VoiceManager(root).status()
    assert status["tts"]["missing"] == ["lexicon"]
    assert status["tts"]["reason"] == "missing_lexicon"


def test_pinned_manifest_hashes_and_sizes():
    for asset in (STT_ASSET, TTS_ASSET, LEXICON_ASSET, TN_ASSET):
        assert len(asset.sha256) == 64
        assert asset.sha256 == asset.sha256.lower()
        assert asset.size > 0
        assert asset.url.startswith("https://github.com/k2-fsa/sherpa-onnx/releases/download/")
    assert STT_ASSET.name == "sherpa-onnx-moonshine-tiny-en-quantized-2026-02-27.tar.bz2"
    assert TTS_ASSET.name == "vits-piper-en_US-amy-low-int8.tar.bz2"
    assert LEXICON_ASSET.kind == "file"
    assert TN_ASSET.kind == "archive"


def test_transcribe_rejects_invalid_audio_payloads(tmp_path):
    manager = VoiceManager(tmp_path / "voice")
    for payload in (b"", b"abc"):
        with pytest.raises(ProtocolError) as excinfo:
            manager.transcribe(payload)
        assert excinfo.value.status == 400
        assert excinfo.value.code == "invalid_request"
    with pytest.raises(ProtocolError) as excinfo:
        manager.transcribe(b"\x00" * (MAX_AUDIO_BYTES + 2))
    assert excinfo.value.status == 413
    assert excinfo.value.code == "payload_too_large"


def test_speak_rejects_invalid_text_and_speed(tmp_path):
    manager = VoiceManager(tmp_path / "voice")
    bad_calls = [
        (None, 1.0),
        ("   ", 1.0),
        ("a" * 4001, 1.0),
        ("hello", 0.25),
        ("hello", 3.0),
        ("hello", True),
        ("hello", float("nan")),
        ("hello", "fast"),
    ]
    for text, speed in bad_calls:
        with pytest.raises(ProtocolError) as excinfo:
            manager.speak(text, speed)
        assert excinfo.value.status == 400
        assert excinfo.value.code == "invalid_request"


def test_start_install_rejects_unknown_component(tmp_path):
    manager = VoiceManager(tmp_path / "voice")
    with pytest.raises(ProtocolError) as excinfo:
        manager.start_install("video")
    assert excinfo.value.status == 400
    assert excinfo.value.code == "invalid_request"


def test_start_install_with_models_already_present_finishes_immediately(tmp_path):
    root = tmp_path / "voice"
    (root / "stt").mkdir(parents=True)
    for name in ("encoder_model.ort", "decoder_model_merged.ort", "tokens.txt"):
        (root / "stt" / name).write_bytes(b"x")
    status = VoiceManager(root).start_install("stt")
    assert status["install"]["active"] is False
    assert status["install"]["phase"] == "done"
    assert status["install"]["percent"] == 100.0


def _tar_bytes(entries: list[tuple[str, bytes | None, str]]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:bz2") as archive:
        for name, data, kind in entries:
            info = tarfile.TarInfo(name)
            if kind == "file":
                assert data is not None
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
            elif kind == "dir":
                info.type = tarfile.DIRTYPE
                archive.addfile(info)
            elif kind == "symlink":
                info.type = tarfile.SYMTYPE
                info.linkname = "pkg/target.txt"
                archive.addfile(info)
    return buffer.getvalue()


def test_safe_relative_parts_rejects_unsafe_names():
    assert _safe_relative_parts("pkg/file.txt") == ["pkg", "file.txt"]
    assert _safe_relative_parts("./pkg//file.txt") == ["pkg", "file.txt"]
    assert _safe_relative_parts("../evil.txt") is None
    assert _safe_relative_parts("/abs/path.txt") is None
    assert _safe_relative_parts("C:/Windows/evil.txt") is None
    assert _safe_relative_parts("") is None


@pytest.mark.parametrize(
    "entries",
    [
        [("../evil.txt", b"boom", "file")],
        [("/abs/evil.txt", b"boom", "file")],
        [("pkg/ok.txt", b"ok", "file"), ("pkg/link", None, "symlink")],
    ],
)
def test_safe_extract_rejects_traversal_and_symlinks(tmp_path, entries):
    archive_path = tmp_path / "bad.tar.bz2"
    archive_path.write_bytes(_tar_bytes(entries))
    with pytest.raises(VoiceInstallError):
        _safe_extract(archive_path, tmp_path / "out")
    assert not (tmp_path / "evil.txt").exists()


def test_safe_extract_strips_single_root_directory(tmp_path):
    archive_path = tmp_path / "good.tar.bz2"
    archive_path.write_bytes(
        _tar_bytes(
            [
                ("pkg/", None, "dir"),
                ("pkg/hello.txt", b"hello", "file"),
                ("pkg/nested/world.txt", b"world", "file"),
            ]
        )
    )
    destination = tmp_path / "out"
    _safe_extract(archive_path, destination)
    assert (destination / "hello.txt").read_bytes() == b"hello"
    assert (destination / "nested" / "world.txt").read_bytes() == b"world"
    assert not (destination / "pkg").exists()


def test_install_asset_installs_stripped_archive(tmp_path):
    archive_path = tmp_path / "stt.tar.bz2"
    archive_path.write_bytes(
        _tar_bytes(
            [
                ("model/encoder_model.ort", b"enc", "file"),
                ("model/decoder_model_merged.ort", b"dec", "file"),
                ("model/tokens.txt", b"tok", "file"),
            ]
        )
    )
    manager = VoiceManager(tmp_path / "voice")
    asset = _Asset(
        name="fake-stt.tar.bz2",
        url="https://example.invalid/fake-stt.tar.bz2",
        sha256="0" * 64,
        size=archive_path.stat().st_size,
        kind="archive",
        destination="stt",
        strip_root=True,
    )
    manager._install_asset(asset, archive_path)
    status = manager.status()
    assert status["stt"]["installed"] is True
    assert (manager.root / "stt" / "encoder_model.ort").read_bytes() == b"enc"


# --------------------------------------------------------------------------- #
# HTTP route tests (additive /v1/voice/*)
# --------------------------------------------------------------------------- #


def test_voice_status_route_requires_token_and_reports_capabilities(voice_server):
    port = voice_server.server_port
    status, _, data = _http(port, "GET", "/v1/voice/status", token=None)
    assert status == 401
    assert _json(data)["error"]["code"] == "unauthorized"

    status, headers, data = _http(port, "GET", "/v1/voice/status")
    assert status == 200
    assert headers["content-type"].startswith("application/json")
    payload = _json(data)
    assert payload["tier"] == "lightweight"
    assert payload["engine"]["name"] == "sherpa-onnx"
    assert "stt" in payload and "tts" in payload and "install" in payload


def test_voice_transcribe_route_validates_raw_pcm(voice_server):
    port = voice_server.server_port
    status, _, data = _http(port, "POST", "/v1/voice/transcribe", body=b"")
    assert status == 400
    assert _json(data)["error"]["code"] == "invalid_request"

    status, _, data = _http(
        port,
        "POST",
        "/v1/voice/transcribe",
        body=b"abc",
        content_type="application/octet-stream",
    )
    assert status == 400
    assert _json(data)["error"]["code"] == "invalid_request"

    # A valid tiny PCM frame reaches the engine check and fails honestly
    # (either the model is not installed or the engine is unavailable).
    status, _, data = _http(
        port,
        "POST",
        "/v1/voice/transcribe",
        body=b"\x00\x00\x00\x00",
        content_type="application/octet-stream",
    )
    assert status in (409, 503)
    assert _json(data)["error"]["code"] in ("voice_not_installed", "voice_engine_unavailable")


def test_voice_speak_route_validates_json(voice_server):
    port = voice_server.server_port
    status, _, data = _http(port, "POST", "/v1/voice/speak", json_body={})
    assert status == 400
    assert _json(data)["error"]["code"] == "invalid_request"

    status, _, data = _http(port, "POST", "/v1/voice/speak", json_body={"text": "hi", "speed": 9})
    assert status == 400
    assert _json(data)["error"]["code"] == "invalid_request"

    status, _, data = _http(port, "POST", "/v1/voice/speak", json_body={"text": "hello"}, token=TOKEN)
    assert status in (409, 503)
    assert _json(data)["error"]["code"] in ("voice_not_installed", "voice_engine_unavailable")


def test_voice_install_route_and_method_guards(voice_server):
    port = voice_server.server_port
    status, _, data = _http(port, "POST", "/v1/voice/install", json_body={"component": "video"})
    assert status == 400
    assert _json(data)["error"]["code"] == "invalid_request"

    status, headers, data = _http(port, "GET", "/v1/voice/install")
    assert status == 405
    assert headers.get("allow") == "POST"
    assert _json(data)["error"]["code"] == "method_not_allowed"

    status, headers, _ = _http(port, "POST", "/v1/voice/status")
    assert status == 405
    assert headers.get("allow") == "GET, HEAD"
