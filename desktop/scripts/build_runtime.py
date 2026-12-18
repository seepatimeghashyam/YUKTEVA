"""Build and stage the YUKTEVA runtime sidecar for Tauri bundling.

Usage (from the repository root or ``desktop/``)::

    python desktop/scripts/build_runtime.py

Outputs:
  * ``desktop/runtime-build/dist/yukteva-runtime/`` - PyInstaller onedir build
  * ``desktop/src-tauri/resources/runtime/`` - staged files bundled as the
    Tauri resource directory ``runtime/`` (generated, git-ignored)
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import time
from pathlib import Path

DESKTOP_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = DESKTOP_DIR.parent
PACKAGING_DIR = DESKTOP_DIR / "packaging"
SPEC_FILE = PACKAGING_DIR / "yukteva-runtime.spec"
BUILD_DIR = DESKTOP_DIR / "runtime-build"
DIST_DIR = BUILD_DIR / "dist"
WORK_DIR = BUILD_DIR / "work"
STAGE_DIR = DESKTOP_DIR / "src-tauri" / "resources" / "runtime"
RUNTIME_NAME = "yukteva-runtime"


def _exe_name() -> str:
    return f"{RUNTIME_NAME}.exe" if sys.platform == "win32" else RUNTIME_NAME


def _dir_size_bytes(path: Path) -> int:
    return sum(file.stat().st_size for file in path.rglob("*") if file.is_file())


def _format_mb(size: int) -> str:
    return f"{size / (1024 * 1024):.1f} MB"


def build_runtime() -> Path:
    """Run PyInstaller and return the onedir folder containing the sidecar."""
    probe = subprocess.run(
        [sys.executable, "-c", "import PyInstaller"],
        capture_output=True,
        text=True,
    )
    if probe.returncode != 0:
        raise SystemExit(
            "PyInstaller is not installed. Run: python -m pip install -r requirements-dev.txt"
        )

    for directory in (DIST_DIR, WORK_DIR):
        if directory.exists():
            shutil.rmtree(directory)
    BUILD_DIR.mkdir(parents=True, exist_ok=True)

    started = time.perf_counter()
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--clean",
            "--distpath",
            str(DIST_DIR),
            "--workpath",
            str(WORK_DIR),
            str(SPEC_FILE),
        ],
        cwd=str(REPO_ROOT),
    )
    if result.returncode != 0:
        raise SystemExit(f"PyInstaller failed with exit code {result.returncode}")

    output_dir = DIST_DIR / RUNTIME_NAME
    executable = output_dir / _exe_name()
    if not executable.is_file():
        raise SystemExit(f"Expected runtime executable was not produced: {executable}")
    elapsed = time.perf_counter() - started
    print(
        f"Built {executable} ({_format_mb(_dir_size_bytes(output_dir))}) in {elapsed:.1f}s"
    )
    return output_dir


def stage_runtime(output_dir: Path) -> None:
    """Copy the onedir build into the Tauri resource directory."""
    STAGE_DIR.mkdir(parents=True, exist_ok=True)
    for entry in STAGE_DIR.iterdir():
        if entry.name == ".gitkeep":
            continue
        if entry.is_dir():
            shutil.rmtree(entry)
        else:
            entry.unlink()
    for entry in output_dir.iterdir():
        destination = STAGE_DIR / entry.name
        if entry.is_dir():
            shutil.copytree(entry, destination)
        else:
            shutil.copy2(entry, destination)
    executable = STAGE_DIR / _exe_name()
    if not executable.is_file():
        raise SystemExit(f"Staged runtime executable is missing: {executable}")
    print(
        f"Staged runtime in {STAGE_DIR} ({_format_mb(_dir_size_bytes(STAGE_DIR))})"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--no-stage",
        action="store_true",
        help="build the PyInstaller output only; do not copy it into Tauri resources",
    )
    args = parser.parse_args(argv)
    output_dir = build_runtime()
    if not args.no_stage:
        stage_runtime(output_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
