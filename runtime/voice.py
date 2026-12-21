"""On-demand local speech for the YUKTEVA runtime sidecar.

The lightweight voice tier is deliberately small and fully local:

* **STT** - Moonshine tiny.en (quantized) via ``sherpa-onnx``.
* **TTS** - Piper ``en_US-amy-low`` (int8) via ``sherpa-onnx`` + the shared
  English lexicon (and optional English inverse-text-normalization FST).

Nothing here is imported at module import time: ``sherpa_onnx`` and its native
ONNX Runtime libraries are loaded lazily on the first transcribe/speak call.
Model archives live outside the base installer and are downloaded on demand
into a ``voice/`` directory beside the turn journal. Downloads are pinned by
SHA-256, extracted with traversal/symlink checks, and surfaced honestly through
``/v1/voice/status``. Missing models never produce fake transcripts or audio.
"""

from __future__ import annotations

import hashlib
import importlib.metadata
import importlib.util
import io
import math
import os
import re
import shutil
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.request
import wave
from array import array
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from .protocol import ProtocolError

VOICE_DIR_ENV = "YUKTEVA_VOICE_DIR"
VOICE_TIER = "lightweight"

SAMPLE_RATE = 16_000
MAX_AUDIO_SECONDS = 60
MAX_AUDIO_BYTES = MAX_AUDIO_SECONDS * SAMPLE_RATE * 2
MAX_TEXT_CHARS = 4_000
MIN_SPEED = 0.5
MAX_SPEED = 2.0

DOWNLOAD_CHUNK = 128 * 1024
DOWNLOAD_RETRIES = 3
DOWNLOAD_TIMEOUT = 60.0
MAX_ARCHIVE_ENTRIES = 4_000
MAX_EXTRACTED_BYTES = 256 * 1024 * 1024
MAX_SINGLE_FILE_BYTES = 128 * 1024 * 1024

_RELEASE_BASE = "https://github.com/k2-fsa/sherpa-onnx/releases/download"
_TTS_RELEASE = f"{_RELEASE_BASE}/tts-models"
_ASR_RELEASE = f"{_RELEASE_BASE}/asr-models"


@dataclass(frozen=True)
class _Asset:
    """A pinned download. ``kind`` is ``archive`` (tar.bz2) or ``file``."""

    name: str
    url: str
    sha256: str
    size: int
    kind: str
    destination: str
    strip_root: bool = False


STT_ASSET = _Asset(
    name="sherpa-onnx-moonshine-tiny-en-quantized-2026-02-27.tar.bz2",
    url=(f"{_ASR_RELEASE}/sherpa-onnx-moonshine-tiny-en-quantized-2026-02-27.tar.bz2"),
    sha256="9ec31b342d8fa3240c3b81b8f82e1cf7e3ac467c93ca5a999b741d5887164f8d",
    size=29_858_559,
    kind="archive",
    destination="stt",
    strip_root=True,
)

TTS_ASSET = _Asset(
    name="vits-piper-en_US-amy-low-int8.tar.bz2",
    url=f"{_TTS_RELEASE}/vits-piper-en_US-amy-low-int8.tar.bz2",
    sha256="93070ac9fadf512e56c46bdd0c5d2ce96b424fdc4e683d560167410bd2c4df7d",
    size=21_099_246,
    kind="archive",
    destination="tts",
    strip_root=True,
)

LEXICON_ASSET = _Asset(
    name="lexicon-en-us.txt",
    url=f"{_TTS_RELEASE}/lexicon-en-us.txt",
    sha256="8b67ae549a465eee78f92ecb74644ad90c3c58ce65f19c68baf85878a10ef73a",
    size=6_305_773,
    kind="file",
    destination="tts/lexicon-en-us.txt",
)

TN_ASSET = _Asset(
    name="english-tn.tar.bz2",
    url=f"{_TTS_RELEASE}/english-tn.tar.bz2",
    sha256="d8155f6f4ce83840b740061691594beff9d2d6513e254c727022152457b8d3d0",
    size=359_717,
    kind="archive",
    destination="tts/english-tn",
    strip_root=True,
)

STT_LABEL = "Moonshine tiny.en (quantized)"
TTS_LABEL = "Piper en_US amy-low (int8)"
ENGINE_NAME = "sherpa-onnx"


_DLL_DIRECTORY_HANDLES: list[Any] = []


def _prepare_native_library_dir() -> None:
    """Register ``sherpa_onnx/lib`` for Windows DLL resolution before import.

    In a PyInstaller onedir build the extension module and its ONNX Runtime
    DLLs live beside each other under ``sherpa_onnx/lib``. Adding that folder
    explicitly keeps the native import working both in development and in the
    frozen runtime.
    """
    if sys.platform != "win32" or not hasattr(os, "add_dll_directory"):
        return
    try:
        spec = importlib.util.find_spec("sherpa_onnx")
    except (ImportError, ValueError):
        spec = None
    origin = getattr(spec, "origin", None) if spec is not None else None
    if not origin:
        return
    lib_dir = Path(origin).resolve().parent / "lib"
    if lib_dir.is_dir():
        try:
            _DLL_DIRECTORY_HANDLES.append(os.add_dll_directory(str(lib_dir)))
        except OSError:
            pass


class VoiceInstallError(RuntimeError):
    """Raised inside the install worker; surfaced through install status."""


def resolve_voice_dir(journal_file: Optional[str | os.PathLike[str]] = None) -> Path:
    """Resolve the writable voice directory.

    ``YUKTEVA_VOICE_DIR`` wins (tests / advanced setups). Otherwise the
    directory is a sibling of the turn journal, matching the desktop shell's
    ``<app local data>/journal/turn_events.jsonl`` layout. Standalone runs use
    the same ``.jarvis`` fallback as the journal itself.
    """
    override = os.environ.get(VOICE_DIR_ENV)
    if override and override.strip():
        return Path(override).expanduser().resolve()
    if journal_file is not None:
        return Path(journal_file).expanduser().resolve().parent / "voice"
    from shared.turn_journal import _TURN_EVENTS_FILE

    return Path(_TURN_EVENTS_FILE).parent / "voice"


def _nonempty(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _safe_relative_parts(name: str) -> Optional[list[str]]:
    """Normalize a tar member name; reject absolute/drive/.. components."""
    raw = name.replace("\\", "/")
    if not raw or raw.startswith("/"):
        return None
    if re.match(r"^[A-Za-z]:", raw):
        return None
    parts = [part for part in raw.split("/") if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        return None
    return parts


def _safe_extract(archive: Path, destination: Path) -> None:
    """Extract a pinned tar.bz2 into ``destination`` with strict checks.

    Rejects absolute paths, ``..`` traversal, symlinks/hardlinks/devices,
    oversized archives and archives with an unexpected layout. A single common
    top-level directory is stripped so model folders land directly in the
    component directory.
    """
    destination.mkdir(parents=True, exist_ok=True)
    destination_resolved = destination.resolve()
    with tarfile.open(archive, "r:bz2") as bundle:
        members = bundle.getmembers()
        if not members or len(members) > MAX_ARCHIVE_ENTRIES:
            raise VoiceInstallError("The voice model archive is empty or too large.")
        parsed: list[tuple[tarfile.TarInfo, list[str]]] = []
        total_bytes = 0
        for member in members:
            parts = _safe_relative_parts(member.name)
            if parts is None:
                raise VoiceInstallError("The voice model archive contains an unsafe path.")
            if not (member.isfile() or member.isdir()):
                raise VoiceInstallError("The voice model archive contains an unsupported entry type.")
            if member.isfile():
                if member.size < 0 or member.size > MAX_SINGLE_FILE_BYTES:
                    raise VoiceInstallError("The voice model archive contains an oversized file.")
                total_bytes += member.size
                if total_bytes > MAX_EXTRACTED_BYTES:
                    raise VoiceInstallError("The voice model archive expands beyond the limit.")
            parsed.append((member, parts))

        file_parts = [parts for member, parts in parsed if member.isfile()]
        strip = bool(
            file_parts and all(len(parts) >= 2 for parts in file_parts) and len({parts[0] for parts in file_parts}) == 1
        )

        for member, parts in parsed:
            relative = parts[1:] if strip else parts
            if not relative:
                continue
            target = destination.joinpath(*relative)
            resolved = target.resolve()
            if destination_resolved != resolved and destination_resolved not in resolved.parents:
                raise VoiceInstallError("The voice model archive escaped the destination.")
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            source = bundle.extractfile(member)
            if source is None:
                raise VoiceInstallError("The voice model archive could not be read.")
            with source, open(target, "wb") as handle:
                remaining = member.size
                while remaining > 0:
                    chunk = source.read(min(1 << 20, remaining))
                    if not chunk:
                        raise VoiceInstallError("The voice model archive was truncated.")
                    handle.write(chunk)
                    remaining -= len(chunk)

    if not any(path.is_file() for path in destination.rglob("*")):
        raise VoiceInstallError("The voice model archive produced no files.")


class VoiceManager:
    """Lazy STT/TTS engines plus a single background model installer."""

    def __init__(self, voice_dir: Optional[str | os.PathLike[str]] = None) -> None:
        self._root = Path(voice_dir).expanduser().resolve() if voice_dir is not None else resolve_voice_dir()
        self._lock = threading.RLock()
        self._closed = threading.Event()

        self._stt_lock = threading.Lock()
        self._tts_lock = threading.Lock()
        self._stt_engine: Any = None
        self._tts_engine: Any = None
        self._engine_import_error: Optional[str] = None
        self._engine_version: Optional[str] = None

        self._install: dict[str, Any] = self._idle_install()
        self._install_thread: Optional[threading.Thread] = None

    # ------------------------------------------------------------------ #
    # Paths and component discovery
    # ------------------------------------------------------------------ #

    @property
    def root(self) -> Path:
        return self._root

    def _stt_files(self) -> dict[str, Path]:
        base = self._root / "stt"
        return {
            "encoder": base / "encoder_model.ort",
            "decoder": base / "decoder_model_merged.ort",
            "tokens": base / "tokens.txt",
        }

    def _stt_missing(self) -> list[str]:
        return [name for name, path in self._stt_files().items() if not _nonempty(path)]

    def _tts_dir(self) -> Path:
        return self._root / "tts"

    def _tts_model(self) -> Optional[Path]:
        base = self._tts_dir()
        preferred = base / "en_US-amy-low.onnx"
        if _nonempty(preferred):
            return preferred
        try:
            candidates = sorted(path for path in base.glob("*.onnx") if _nonempty(path))
        except OSError:
            return None
        return candidates[0] if candidates else None

    def _tts_tokens(self) -> Optional[Path]:
        path = self._tts_dir() / "tokens.txt"
        return path if _nonempty(path) else None

    def _tts_lexicon(self) -> Optional[Path]:
        base = self._tts_dir()
        for name in ("lexicon-en-us.txt", "lexicon.txt", "lexicon"):
            candidate = base / name
            if _nonempty(candidate):
                return candidate
        return None

    def _tts_rule_fsts(self) -> Optional[str]:
        base = self._tts_dir()
        for candidate in (
            base / "english-tn" / "english_tn.fst",
            base / "english_tn.fst",
        ):
            if _nonempty(candidate):
                return str(candidate)
        return None

    def _tn_present(self) -> bool:
        return self._tts_rule_fsts() is not None

    def _tts_missing(self) -> list[str]:
        missing: list[str] = []
        if self._tts_model() is None:
            missing.append("model")
        if self._tts_tokens() is None:
            missing.append("tokens")
        if self._tts_lexicon() is None:
            missing.append("lexicon")
        return missing

    # ------------------------------------------------------------------ #
    # Status
    # ------------------------------------------------------------------ #

    def _engine_status(self) -> dict[str, Any]:
        if self._engine_import_error is not None:
            return {
                "name": ENGINE_NAME,
                "available": False,
                "reason": "import_failed",
                "detail": self._engine_import_error,
            }
        try:
            spec = importlib.util.find_spec("sherpa_onnx")
        except (ImportError, ValueError):
            spec = None
        if spec is None:
            return {
                "name": ENGINE_NAME,
                "available": False,
                "reason": "not_installed",
                "detail": "The sherpa-onnx speech engine is not installed.",
            }
        if self._engine_version is None:
            try:
                self._engine_version = importlib.metadata.version("sherpa-onnx")
            except importlib.metadata.PackageNotFoundError:
                self._engine_version = None
        status: dict[str, Any] = {
            "name": ENGINE_NAME,
            "available": True,
            "reason": "ready",
        }
        if self._engine_version:
            status["version"] = self._engine_version
        return status

    def _component_status(
        self,
        component: str,
        engine: dict[str, Any],
    ) -> dict[str, Any]:
        if component == "stt":
            missing = self._stt_missing()
            label = STT_LABEL
            model = "moonshine-tiny-en-quantized"
            expected_bytes = STT_ASSET.size
        else:
            missing = self._tts_missing()
            label = TTS_LABEL
            model = "piper-en_US-amy-low-int8"
            expected_bytes = TTS_ASSET.size + LEXICON_ASSET.size + TN_ASSET.size

        status: dict[str, Any] = {
            "available": False,
            "installed": not missing,
            "reason": "ready" if not missing else "not_installed",
            "model": model,
            "label": label,
            "download_bytes": expected_bytes,
        }
        if missing:
            status["missing"] = missing
            if component == "tts" and missing == ["lexicon"]:
                status["reason"] = "missing_lexicon"
            return status
        if not engine.get("available"):
            status["reason"] = "engine_unavailable"
            return status
        status["available"] = True
        return status

    def status(self) -> dict[str, Any]:
        engine = self._engine_status()
        with self._lock:
            install = dict(self._install)
        return {
            "tier": VOICE_TIER,
            "engine": engine,
            "stt": self._component_status("stt", engine),
            "tts": self._component_status("tts", engine),
            "install": install,
            "limits": {
                "max_audio_seconds": MAX_AUDIO_SECONDS,
                "max_text_chars": MAX_TEXT_CHARS,
                "sample_rate": SAMPLE_RATE,
            },
            "voice_dir": str(self._root),
        }

    # ------------------------------------------------------------------ #
    # Model installation
    # ------------------------------------------------------------------ #

    @staticmethod
    def _idle_install() -> dict[str, Any]:
        return {
            "active": False,
            "component": None,
            "phase": "idle",
            "downloaded": 0,
            "total": 0,
            "percent": 0.0,
            "current": None,
            "error": None,
            "started_at": None,
            "finished_at": None,
        }

    def _needed_assets(self, component: str) -> list[_Asset]:
        assets: list[_Asset] = []
        if component in ("stt", "all") and self._stt_missing():
            assets.append(STT_ASSET)
        if component in ("tts", "all"):
            missing = self._tts_missing()
            if "model" in missing or "tokens" in missing:
                # Replacing the model directory also removes the separately
                # installed lexicon/FST, so reinstall all TTS assets together.
                assets.extend([TTS_ASSET, LEXICON_ASSET, TN_ASSET])
            else:
                if "lexicon" in missing:
                    assets.append(LEXICON_ASSET)
                if not self._tn_present():
                    assets.append(TN_ASSET)
        return assets

    def start_install(self, component: Any) -> dict[str, Any]:
        if not isinstance(component, str) or component not in ("stt", "tts", "all"):
            raise ProtocolError(
                400,
                "invalid_request",
                "component must be 'stt', 'tts' or 'all'",
                {"field": "component"},
            )
        assets = self._needed_assets(component)
        total = sum(asset.size for asset in assets)
        with self._lock:
            if self._install.get("active"):
                raise ProtocolError(
                    409,
                    "voice_install_in_progress",
                    "A voice model download is already running.",
                    {"component": self._install.get("component")},
                )
            self._install = {
                "active": bool(assets),
                "component": component,
                "phase": "starting" if assets else "done",
                "downloaded": 0,
                "total": total,
                "percent": 0.0,
                "current": None,
                "error": None,
                "started_at": time.time(),
                "finished_at": None if assets else time.time(),
            }
            if not assets:
                self._install["percent"] = 100.0
                return self.status()
            thread = threading.Thread(
                target=self._install_worker,
                args=(assets,),
                name="yukteva-voice-install",
                daemon=True,
            )
            self._install_thread = thread
            thread.start()
        return self.status()

    def _install_worker(self, assets: list[_Asset]) -> None:
        try:
            for asset in assets:
                if self._closed.is_set():
                    raise VoiceInstallError("The runtime stopped before the download finished.")
                self._update_install(phase="downloading", current=asset.name)
                archive = self._download_asset(asset)
                self._update_install(phase="verifying", current=asset.name)
                digest = _sha256_file(archive)
                if digest != asset.sha256:
                    try:
                        archive.unlink()
                    except OSError:
                        pass
                    raise VoiceInstallError(f"Downloaded {asset.name} failed its SHA-256 check.")
                self._update_install(phase="extracting", current=asset.name)
                self._install_asset(asset, archive)
                try:
                    archive.unlink()
                except OSError:
                    pass
            self._invalidate_engines()
            with self._lock:
                self._install.update(
                    {
                        "active": False,
                        "phase": "done",
                        "percent": 100.0,
                        "current": None,
                        "error": None,
                        "finished_at": time.time(),
                    }
                )
        except Exception as exc:  # noqa: BLE001 - surfaced honestly in status
            message = str(exc) or f"{type(exc).__name__} while installing voice models"
            with self._lock:
                self._install.update(
                    {
                        "active": False,
                        "phase": "error",
                        "current": None,
                        "error": message,
                        "finished_at": time.time(),
                    }
                )

    def _update_install(self, **updates: Any) -> None:
        with self._lock:
            self._install.update(updates)
            total = int(self._install.get("total") or 0)
            downloaded = int(self._install.get("downloaded") or 0)
            self._install["percent"] = round(min(100.0, (downloaded / total) * 100.0), 1) if total > 0 else 0.0

    def _add_downloaded(self, delta: int) -> None:
        with self._lock:
            downloaded = max(0, int(self._install.get("downloaded") or 0) + delta)
            total = int(self._install.get("total") or 0)
            self._install["downloaded"] = downloaded
            self._install["percent"] = round(min(100.0, (downloaded / total) * 100.0), 1) if total > 0 else 0.0

    def _download_asset(self, asset: _Asset) -> Path:
        cache = self._root / ".downloads"
        cache.mkdir(parents=True, exist_ok=True)
        part = cache / f"{asset.name}.part"
        have = part.stat().st_size if part.exists() else 0
        if have > asset.size:
            part.unlink(missing_ok=True)
            have = 0
        self._add_downloaded(have)

        last_error: Optional[BaseException] = None
        for _attempt in range(DOWNLOAD_RETRIES):
            if self._closed.is_set():
                raise VoiceInstallError("The runtime stopped before the download finished.")
            headers = {"User-Agent": "yukteva-runtime/0.4"}
            if have:
                headers["Range"] = f"bytes={have}-"
            try:
                request = urllib.request.Request(asset.url, headers=headers)
                with urllib.request.urlopen(request, timeout=DOWNLOAD_TIMEOUT) as response:
                    status = getattr(response, "status", 200) or 200
                    if have and status != 206:
                        # The server ignored the range request; restart cleanly.
                        self._add_downloaded(-have)
                        have = 0
                        part.unlink(missing_ok=True)
                    mode = "ab" if have else "wb"
                    with open(part, mode) as handle:
                        while True:
                            if self._closed.is_set():
                                raise VoiceInstallError("The runtime stopped before the download finished.")
                            chunk = response.read(DOWNLOAD_CHUNK)
                            if not chunk:
                                break
                            have += len(chunk)
                            if have > asset.size:
                                raise VoiceInstallError(f"{asset.name} was larger than the pinned release.")
                            handle.write(chunk)
                            self._add_downloaded(len(chunk))
                if have == asset.size:
                    return part
                last_error = VoiceInstallError(f"{asset.name} stopped after {have} of {asset.size} bytes.")
            except (urllib.error.URLError, TimeoutError, OSError, VoiceInstallError) as exc:
                last_error = exc
                if isinstance(exc, VoiceInstallError) and "larger than" in str(exc):
                    part.unlink(missing_ok=True)
                    raise
                if part.exists():
                    have = part.stat().st_size
                time.sleep(1.0)
        raise VoiceInstallError(f"Could not download {asset.name}: {last_error or 'unknown network error'}")

    def _install_asset(self, asset: _Asset, downloaded: Path) -> None:
        target = self._root / asset.destination
        if asset.kind == "file":
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(downloaded, target)
            if not _nonempty(target):
                raise VoiceInstallError(f"{asset.name} did not install correctly.")
            return

        staging_root = self._root / ".staging"
        staging = staging_root / f"{asset.name}.{os.getpid()}.{int(time.time() * 1000)}"
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        try:
            _safe_extract(downloaded, staging)
            lock = self._stt_lock if asset.destination == "stt" else self._tts_lock
            with lock:
                if target.exists():
                    if target.is_dir():
                        shutil.rmtree(target)
                    else:
                        target.unlink()
                target.parent.mkdir(parents=True, exist_ok=True)
                os.replace(staging, target)
        finally:
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)
            try:
                staging_root.rmdir()
            except OSError:
                pass

        if asset.destination == "stt" and self._stt_missing():
            raise VoiceInstallError("The speech-to-text model is incomplete after extraction.")
        if asset.destination == "tts":
            if self._tts_model() is None or self._tts_tokens() is None:
                raise VoiceInstallError("The text-to-speech model is incomplete after extraction.")
        if asset.destination == "tts/english-tn" and not self._tn_present():
            raise VoiceInstallError("The English text-normalization model did not install.")

    def _invalidate_engines(self) -> None:
        with self._stt_lock:
            self._stt_engine = None
        with self._tts_lock:
            self._tts_engine = None

    # ------------------------------------------------------------------ #
    # Engines
    # ------------------------------------------------------------------ #

    def _load_sherpa(self) -> Any:
        if self._engine_import_error is not None:
            raise ProtocolError(
                503,
                "voice_engine_unavailable",
                "The local speech engine could not be loaded.",
                {"detail": self._engine_import_error},
            )
        _prepare_native_library_dir()
        try:
            import sherpa_onnx  # noqa: PLC0415 - lazy by design
        except Exception as exc:  # noqa: BLE001 - native import can fail many ways
            self._engine_import_error = f"{type(exc).__name__}: {exc}"
            raise ProtocolError(
                503,
                "voice_engine_unavailable",
                "The local speech engine could not be loaded.",
                {"detail": self._engine_import_error},
            ) from exc
        return sherpa_onnx

    def _require_engine(self) -> None:
        if self._engine_status().get("available"):
            return
        status = self._engine_status()
        raise ProtocolError(
            503,
            "voice_engine_unavailable",
            "The local speech engine is not available.",
            {"reason": status.get("reason"), "detail": status.get("detail")},
        )

    def _ensure_stt_engine(self) -> Any:
        self._require_engine()
        if self._stt_engine is not None:
            return self._stt_engine
        missing = self._stt_missing()
        if missing:
            raise ProtocolError(
                409,
                "voice_not_installed",
                "The speech-to-text model is not installed.",
                {"component": "stt", "missing": missing},
            )
        sherpa = self._load_sherpa()
        files = self._stt_files()
        try:
            engine = sherpa.OfflineRecognizer.from_moonshine_v2(
                encoder=str(files["encoder"]),
                decoder=str(files["decoder"]),
                tokens=str(files["tokens"]),
                num_threads=1,
                decoding_method="greedy_search",
                debug=False,
                provider="cpu",
            )
        except Exception as exc:  # noqa: BLE001 - model/runtime load failure
            raise ProtocolError(
                500,
                "voice_engine_failed",
                "The speech-to-text model could not be loaded.",
                {"detail": f"{type(exc).__name__}: {exc}"},
            ) from exc
        self._stt_engine = engine
        return engine

    def _ensure_tts_engine(self) -> Any:
        self._require_engine()
        if self._tts_engine is not None:
            return self._tts_engine
        model = self._tts_model()
        tokens = self._tts_tokens()
        lexicon = self._tts_lexicon()
        if model is None or tokens is None or lexicon is None:
            raise ProtocolError(
                409,
                "voice_not_installed",
                "The text-to-speech model is not installed.",
                {"component": "tts", "missing": self._tts_missing()},
            )
        sherpa = self._load_sherpa()
        try:
            config = sherpa.OfflineTtsConfig(
                model=sherpa.OfflineTtsModelConfig(
                    vits=sherpa.OfflineTtsVitsModelConfig(
                        model=str(model),
                        tokens=str(tokens),
                        lexicon=str(lexicon),
                    ),
                    num_threads=1,
                    debug=False,
                    provider="cpu",
                ),
                max_num_sentences=2,
            )
            rule_fsts = self._tts_rule_fsts()
            if rule_fsts:
                config.rule_fsts = rule_fsts
            engine = sherpa.OfflineTts(config)
        except Exception as exc:  # noqa: BLE001 - model/runtime load failure
            raise ProtocolError(
                500,
                "voice_engine_failed",
                "The text-to-speech model could not be loaded.",
                {"detail": f"{type(exc).__name__}: {exc}"},
            ) from exc
        self._tts_engine = engine
        return engine

    # ------------------------------------------------------------------ #
    # Speech operations
    # ------------------------------------------------------------------ #

    def transcribe(self, pcm: bytes) -> dict[str, Any]:
        if not isinstance(pcm, (bytes, bytearray)) or len(pcm) == 0:
            raise ProtocolError(
                400,
                "invalid_request",
                "Audio payload must not be empty.",
                {"field": "audio"},
            )
        if len(pcm) % 2 != 0:
            raise ProtocolError(
                400,
                "invalid_request",
                "Audio payload must be 16-bit PCM samples.",
                {"field": "audio"},
            )
        if len(pcm) > MAX_AUDIO_BYTES:
            raise ProtocolError(
                413,
                "payload_too_large",
                f"Audio payload must be at most {MAX_AUDIO_SECONDS} seconds.",
            )

        samples = array("h")
        samples.frombytes(bytes(pcm))
        if sys.byteorder != "little":
            samples.byteswap()
        floats = [sample / 32768.0 for sample in samples]
        duration = len(floats) / float(SAMPLE_RATE)

        started = time.perf_counter()
        with self._stt_lock:
            engine = self._ensure_stt_engine()
            try:
                stream = engine.create_stream()
                stream.accept_waveform(SAMPLE_RATE, floats)
                engine.decode_stream(stream)
                text = str(stream.result.text or "").strip()
            except Exception as exc:  # noqa: BLE001 - inference failure
                raise ProtocolError(
                    500,
                    "voice_transcription_failed",
                    "The local speech-to-text model failed.",
                    {"detail": f"{type(exc).__name__}: {exc}"},
                ) from exc
        return {
            "text": text,
            "model": "moonshine-tiny-en-quantized",
            "label": STT_LABEL,
            "duration_seconds": round(duration, 2),
            "elapsed_ms": int((time.perf_counter() - started) * 1000),
        }

    def speak(self, text: Any, speed: Any = 1.0) -> bytes:
        if not isinstance(text, str):
            raise ProtocolError(
                400,
                "invalid_request",
                "text must be a string",
                {"field": "text"},
            )
        spoken = text.strip()
        if not spoken:
            raise ProtocolError(
                400,
                "invalid_request",
                "text must not be empty",
                {"field": "text"},
            )
        if len(spoken) > MAX_TEXT_CHARS:
            raise ProtocolError(
                400,
                "invalid_request",
                f"text must be at most {MAX_TEXT_CHARS} characters",
                {"field": "text"},
            )
        if speed is None:
            speed = 1.0
        if isinstance(speed, bool) or not isinstance(speed, (int, float)):
            raise ProtocolError(
                400,
                "invalid_request",
                "speed must be a number between 0.5 and 2.0",
                {"field": "speed"},
            )
        speed_value = float(speed)
        if not math.isfinite(speed_value) or not (MIN_SPEED <= speed_value <= MAX_SPEED):
            raise ProtocolError(
                400,
                "invalid_request",
                "speed must be a number between 0.5 and 2.0",
                {"field": "speed"},
            )

        with self._tts_lock:
            engine = self._ensure_tts_engine()
            try:
                audio = engine.generate(spoken, sid=0, speed=speed_value)
                sample_rate = int(audio.sample_rate)
                samples = audio.samples
            except Exception as exc:  # noqa: BLE001 - inference failure
                raise ProtocolError(
                    500,
                    "voice_speech_failed",
                    "The local text-to-speech model failed.",
                    {"detail": f"{type(exc).__name__}: {exc}"},
                ) from exc
        if sample_rate <= 0:
            raise ProtocolError(
                500,
                "voice_speech_failed",
                "The local text-to-speech model returned no sample rate.",
            )
        pcm = array(
            "h",
            (int(max(-1.0, min(1.0, float(sample))) * 32767.0) for sample in samples),
        )
        if sys.byteorder != "little":
            pcm.byteswap()
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(sample_rate)
            wav.writeframes(pcm.tobytes())
        return buffer.getvalue()

    # ------------------------------------------------------------------ #
    # Lifecycle
    # ------------------------------------------------------------------ #

    def close(self) -> None:
        """Ask the installer to stop at the next chunk boundary."""
        self._closed.set()
