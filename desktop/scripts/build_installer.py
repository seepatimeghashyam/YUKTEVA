"""Compile the YUKTEVA NSIS installer from the release build.

Run after the release executable and runtime sidecar exist. The normal entry
point is ``npm run tauri:build`` from ``desktop/`` (which runs
``tauri build --no-bundle`` first, then this script).

Why not let Tauri invoke NSIS itself? Tauri's bundler always wants to fetch
its ``nsis_tauri_utils`` helper plugin; on this machine Windows Defender
blocks that download. The repository's own installer template uses only stock
NSIS/MUI2 instructions, so the same per-user installer is produced without any
third-party NSIS plugins.

Output:
  desktop/runtime-build/installer/YUKTEVA_<version>_x64-setup.exe
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
from pathlib import Path

DESKTOP_DIR = Path(__file__).resolve().parents[1]
TAURI_CONF = DESKTOP_DIR / "src-tauri" / "tauri.conf.json"
APP_EXE = DESKTOP_DIR / "src-tauri" / "target" / "release" / "yukteva.exe"
RUNTIME_DIR = DESKTOP_DIR / "src-tauri" / "resources" / "runtime"
RUNTIME_EXE = RUNTIME_DIR / "yukteva-runtime.exe"
ICON_FILE = DESKTOP_DIR / "src-tauri" / "icons" / "icon.ico"
NSIS_SCRIPT = DESKTOP_DIR / "packaging" / "installer.nsi"
OUTPUT_DIR = DESKTOP_DIR / "runtime-build" / "installer"


def _read_version() -> str:
    return json.loads(TAURI_CONF.read_text(encoding="utf-8"))["version"]


def _candidate_makensis() -> list[Path]:
    candidates: list[Path] = []
    env_path = os.environ.get("NSIS_PATH")
    if env_path:
        root = Path(env_path)
        candidates.extend([root / "makensis.exe", root / "Bin" / "makensis.exe", root])
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        cache = Path(local_app_data) / "tauri" / "NSIS"
        candidates.extend([cache / "makensis.exe", cache / "Bin" / "makensis.exe"])
    for program_files in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles")):
        if program_files:
            root = Path(program_files) / "NSIS"
            candidates.extend([root / "makensis.exe", root / "Bin" / "makensis.exe"])
    on_path = shutil.which("makensis")
    if on_path:
        candidates.append(Path(on_path))
    seen: set[Path] = set()
    unique: list[Path] = []
    for candidate in candidates:
        if candidate not in seen and candidate.is_file():
            seen.add(candidate)
            unique.append(candidate)
    return unique


def find_makensis() -> Path:
    for candidate in _candidate_makensis():
        # Tauri's cached root makensis.exe is a small launcher that delegates to
        # Bin/makensis.exe; either works. Prefer the real compiler when present.
        real = candidate.parent / "Bin" / "makensis.exe"
        if candidate.name == "makensis.exe" and real.is_file() and real != candidate:
            return real
        return candidate
    raise SystemExit(
        "NSIS (makensis) was not found. Install NSIS 3.x or set NSIS_PATH to the "
        "directory containing makensis.exe."
    )


def _format_mb(size: int) -> str:
    return f"{size / (1024 * 1024):.1f} MB"


def build_installer(skip_checks: bool = False) -> Path:
    version = _read_version()
    output = OUTPUT_DIR / f"YUKTEVA_{version}_x64-setup.exe"

    if not skip_checks:
        missing = [path for path in (APP_EXE, RUNTIME_EXE, ICON_FILE, NSIS_SCRIPT) if not path.is_file()]
        if missing:
            details = ", ".join(str(path) for path in missing)
            raise SystemExit(
                "Cannot build the installer; missing build outputs: "
                f"{details}. Run `npm run tauri:build` from desktop/."
            )

    makensis = find_makensis()
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    defines = [
        f"/DPRODUCT_VERSION={version}",
        f"/DOUTFILE={output}",
        f"/DAPP_EXE={APP_EXE}",
        f"/DRUNTIME_DIR={RUNTIME_DIR}",
        f"/DICON_FILE={ICON_FILE}",
    ]
    command = [str(makensis), "/V3", *defines, str(NSIS_SCRIPT)]
    print(f"Compiling NSIS installer with {makensis}")
    result = subprocess.run(command, cwd=str(DESKTOP_DIR))
    if result.returncode != 0:
        raise SystemExit(f"NSIS compilation failed with exit code {result.returncode}")
    if not output.is_file():
        raise SystemExit(f"NSIS reported success but produced no installer at {output}")
    print(f"Built {output} ({_format_mb(output.stat().st_size)})")
    return output


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--skip-checks",
        action="store_true",
        help="skip verifying the release executable/runtime exist (diagnostics only)",
    )
    args = parser.parse_args(argv)
    build_installer(skip_checks=args.skip_checks)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
