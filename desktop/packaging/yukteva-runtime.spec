# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller onedir spec for the YUKTEVA runtime sidecar.

Collects the runtime package, the shared reliability/journal modules and the
real PARTH/NALA agents (plus their read-only persona/memory resources) so the
bundled sidecar can run real turns. PARTH also loads the staged
``NALA/process_runner.py`` by file path for tree-aware command cancellation. Lightweight core dependencies (ollama,
psutil, optional ddgs, pypdf, Pillow, python-docx, python-pptx) are probed; heavy extras (pyttsx3, faster-whisper, PyAV,
torch, ...) are excluded from the base installer. The lightweight local voice
engine (``sherpa_onnx`` and its native libraries, without ``numpy``) is bundled
and imported lazily by ``runtime/voice.py``; voice models themselves are never
bundled and are downloaded on demand. The runtime talks to local Ollama or
configured providers at run time.
"""

from importlib.util import find_spec
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata

SPEC_DIR = Path(SPECPATH).resolve()
REPO_ROOT = SPEC_DIR.parents[1]

hiddenimports = ["shared.turn_journal"]
hiddenimports += collect_submodules("runtime")
# Phase 4: the real agents and every shared module they import at runtime.
# `reliability` must resolve NALA/reliability.py (PARTH loads its own adapter
# from PARTH/reliability.py via importlib at run time), so NALA comes before
# PARTH on pathex. `docs` resolves PARTH/docs.py.
hiddenimports += collect_submodules("shared")
hiddenimports += ["PARTH", "NALA", "docs", "process_runner", "reliability", "guard",
                  "file_ranges", "windows_actions"]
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
    if find_spec("pypdf") is not None:
        hiddenimports += ["pypdf"]
    if find_spec("PyPDF2") is not None:
        hiddenimports += ["PyPDF2"]
    if find_spec("PIL") is not None:
        # pypdf's page.images needs Pillow to extract scanned page images for
        # PARTH's ocr_pdf tool. Pillow's PyInstaller hook collects its plugins.
        hiddenimports += ["PIL", "PIL.Image"]
    # N1: DOCX/PPTX extraction uses python-docx (module ``docx``) and
    # python-pptx (module ``pptx``). Both stay optional: when missing, PARTH
    # returns a clean "pip install ..." error instead of failing to build.
    if find_spec("docx") is not None:
        hiddenimports += collect_submodules("docx")
    if find_spec("pptx") is not None:
        hiddenimports += collect_submodules("pptx")
except Exception:  # pragma: no cover - optional package probing
    pass

# Lightweight local voice engine (sherpa-onnx). It is imported lazily by
# ``runtime/voice.py`` only when speech is used, but its native library and
# extension module must ship with the runtime so the feature works offline once
# the small voice models are installed on demand. Models themselves are never
# bundled. ``numpy`` is intentionally not required or collected.
binaries = []
_sherpa_spec = find_spec("sherpa_onnx")
if _sherpa_spec is not None and _sherpa_spec.origin:
    _sherpa_dir = Path(_sherpa_spec.origin).resolve().parent
    hiddenimports += collect_submodules("sherpa_onnx")
    hiddenimports += ["sherpa_onnx.lib._sherpa_onnx"]
    _sherpa_lib = _sherpa_dir / "lib"
    if _sherpa_lib.is_dir():
        for _pattern in ("*.pyd", "*.dll", "*.so", "*.dylib"):
            for _library in sorted(_sherpa_lib.glob(_pattern)):
                binaries.append((str(_library), "sherpa_onnx/lib"))

excludes = [
    "fastapi",
    "uvicorn",
    "starlette",
    "ddgs.api_server",
    "ddgs.cli",
    "numpy",
    "grpc",
    "google",
    "opentelemetry",
    "pyttsx3",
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
    # N15: pypdf is the PDF reader; no PyMuPDF/pypdfium2 backend is bundled.
    # PARTH still tries PyMuPDF lazily when a developer has it installed and
    # otherwise reports an actionable unrenderable-page message.
    "pymupdf",
    "fitz",
]

datas = []
# N1: python-docx and python-pptx carry template parts as package data and
# read their distribution metadata at run time; ship both when installed.
try:
    if find_spec("docx") is not None:
        datas += collect_data_files("docx")
        datas += copy_metadata("python-docx")
    if find_spec("pptx") is not None:
        datas += collect_data_files("pptx")
        datas += copy_metadata("python-pptx")
except Exception:  # pragma: no cover - optional package probing
    pass
for source, dest in (
    # Stage the agent sources beside their resources. The runtime hook loads
    # PARTH/NALA from these copies so ``Path(__file__).parent`` resolves to
    # each agent's own folder (distinct memory/persona/config/log paths and
    # PARTH's ``reliability.py`` / ``NALA/process_runner.py`` importlib lookups).
    (REPO_ROOT / "PARTH" / "PARTH.py", "PARTH"),
    (REPO_ROOT / "PARTH" / "persona.md", "PARTH"),
    (REPO_ROOT / "PARTH" / "memory.md", "PARTH"),
    (REPO_ROOT / "PARTH" / "reliability.py", "PARTH"),
    (REPO_ROOT / "PARTH" / "config.json", "PARTH"),
    (REPO_ROOT / "NALA" / "NALA.py", "NALA"),
    # NALA imports the top-level ``reliability`` / ``process_runner`` names,
    # and PARTH loads its own adapter plus this process_runner by file path.
    # Its folder sits ahead of ``PARTH/`` on sys.path at run time, so staging
    # its own copies keeps PARTH's reliability adapter from being picked up.
    (REPO_ROOT / "NALA" / "reliability.py", "NALA"),
    (REPO_ROOT / "NALA" / "process_runner.py", "NALA"),
    (REPO_ROOT / "NALA" / "memory.md", "NALA"),
    (REPO_ROOT / "NALA" / "config.json", "NALA"),
):
    if source.is_file():
        datas.append((str(source), dest))
personas = REPO_ROOT / "PARTH" / "personas"
if personas.is_dir():
    for preset in sorted(personas.glob("*.md")):
        datas.append((str(preset), "PARTH/personas"))

a = Analysis(
    [str(SPEC_DIR / "runtime_entry.py")],
    pathex=[
        str(REPO_ROOT),
        str(REPO_ROOT / "shared"),
        str(REPO_ROOT / "NALA"),
        str(REPO_ROOT / "PARTH"),
    ],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[str(SPEC_DIR / "runtime_hook_agents.py")],
    excludes=excludes,
    noarchive=False,
    optimize=1,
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
