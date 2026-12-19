# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller onedir spec for the YUKTEVA runtime sidecar.

Collects the runtime package, the shared reliability/journal modules and the
real PARTH/NALA agents (plus their read-only persona/memory resources) so the
bundled sidecar can run real turns. Lightweight core dependencies (ollama,
psutil, optional ddgs) are probed; heavy voice/STT extras (pyttsx3,
sherpa-onnx, faster-whisper, PyAV, torch, ...) are excluded from the base
installer. Models are never bundled; the runtime talks to local Ollama or
configured providers at run time.
"""

from importlib.util import find_spec
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

SPEC_DIR = Path(SPECPATH).resolve()
REPO_ROOT = SPEC_DIR.parents[1]

hiddenimports = ["shared.turn_journal"]
hiddenimports += collect_submodules("runtime")
# Phase 4: the real agents and every shared module they import at runtime.
# `reliability` must resolve NALA/reliability.py (PARTH loads its own adapter
# from PARTH/reliability.py via importlib at run time), so NALA comes before
# PARTH on pathex. `docs` resolves PARTH/docs.py.
hiddenimports += collect_submodules("shared")
hiddenimports += ["PARTH", "NALA", "docs", "process_runner", "reliability", "guard"]
try:
    if find_spec("ollama") is not None:
        hiddenimports += ["ollama"]
    if find_spec("psutil") is not None:
        hiddenimports += collect_submodules("psutil")
    if find_spec("ddgs") is not None:
        # Collect the search client and engines only; ddgs.cli / ddgs.api_server
        # would drag in FastAPI/Uvicorn and unrelated server extras.
        hiddenimports += ["ddgs", "ddgs.ddgs"]
        hiddenimports += collect_submodules("ddgs.engines")
except Exception:  # pragma: no cover - optional package probing
    pass

excludes = [
    "fastapi",
    "uvicorn",
    "starlette",
    "ddgs.api_server",
    "ddgs.cli",
    "numpy",
    "PIL",
    "grpc",
    "google",
    "opentelemetry",
    "pyttsx3",
    "sherpa_onnx",
    "faster_whisper",
    "av",
    "ctranslate2",
    "onnxruntime",
    "torch",
    "torchaudio",
    "transformers",
    "sounddevice",
    "pyaudio",
    "webrtcvad",
    "tkinter",
    "matplotlib",
    "scipy",
    "pandas",
]

datas = []
for source, dest in (
    (REPO_ROOT / "PARTH" / "persona.md", "PARTH"),
    (REPO_ROOT / "PARTH" / "memory.md", "PARTH"),
    (REPO_ROOT / "PARTH" / "reliability.py", "PARTH"),
    (REPO_ROOT / "PARTH" / "config.json", "PARTH"),
    (REPO_ROOT / "NALA" / "memory.md", "NALA"),
    (REPO_ROOT / "NALA" / "config.json", "NALA"),
):
    if source.is_file():
        datas.append((str(source), dest))

a = Analysis(
    [str(SPEC_DIR / "runtime_entry.py")],
    pathex=[
        str(REPO_ROOT),
        str(REPO_ROOT / "shared"),
        str(REPO_ROOT / "NALA"),
        str(REPO_ROOT / "PARTH"),
    ],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="yukteva-runtime",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="yukteva-runtime",
)
