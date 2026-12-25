"""Packaging contract tests for the desktop runtime sidecar (Phase 3).

These checks are static/configuration assertions plus one subprocess check of
the frozen journal fallback. The heavy PyInstaller and Tauri builds are run by
the desktop build scripts, not by the Python unit test suite.
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DESKTOP = ROOT / "desktop"
SPEC = DESKTOP / "packaging" / "yukteva-runtime.spec"
ENTRY = DESKTOP / "packaging" / "runtime_entry.py"
BUILD_SCRIPT = DESKTOP / "scripts" / "build_runtime.py"
TAURI_CONF = DESKTOP / "src-tauri" / "tauri.conf.json"
RUST_MANAGER = DESKTOP / "src-tauri" / "src" / "runtime_process.rs"
PACKAGE_JSON = DESKTOP / "package.json"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_release_version_is_consistent_across_packages_and_runtime():
    # The desktop shell, installer, runtime sidecar and UI badge ship as one
    # versioned release; keep every metadata source in sync.
    package = json.loads(_read(PACKAGE_JSON))
    lock = json.loads(_read(DESKTOP / "package-lock.json"))
    tauri = json.loads(_read(TAURI_CONF))
    cargo = _read(DESKTOP / "src-tauri" / "Cargo.toml")
    cargo_lock = _read(DESKTOP / "src-tauri" / "Cargo.lock")
    nsis = _read(DESKTOP / "packaging" / "installer.nsi")
    protocol = _read(ROOT / "runtime" / "protocol.py")
    settings = _read(DESKTOP / "src" / "components" / "SettingsView.tsx")

    assert package["version"] == "2.0.0"
    assert lock["version"] == package["version"]
    assert lock["packages"][""]["version"] == package["version"]
    assert tauri["version"] == package["version"]
    assert 'version = "2.0.0"' in cargo.split("[dependencies]", 1)[0]
    assert 'name = "yukteva"\nversion = "2.0.0"' in cargo_lock
    assert '!define PRODUCT_VERSION "2.0.0"' in nsis
    assert 'RUNTIME_VERSION = "2.0.0"' in protocol
    assert "v2.0.0" in settings


def test_pyinstaller_spec_is_onedir_runtime_with_core_deps_only():
    spec = _read(SPEC)
    assert "runtime_entry.py" in spec
    assert 'collect_submodules("runtime")' in spec
    assert "shared.turn_journal" in spec
    assert 'collect_submodules("shared")' in spec
    # Phase 4: real agents and their import-time modules are bundled.
    for marker in ('"PARTH"', '"NALA"', '"docs"', '"process_runner"', '"reliability"',
                   '"guard"', '"windows_actions"'):
        assert marker in spec, f"spec must bundle {marker}"
    # Read-only agent resources must be packaged where frozen __file__ paths
    # expect them (PARTH loads reliability.py via importlib from its own dir).
    for resource in ("persona.md", "memory.md", "reliability.py", "config.json"):
        assert resource in spec, f"spec must stage {resource}"
    # Frozen agents load from staged source copies via a runtime hook so
    # ``__file__`` resolves to each agent's own folder and PARTH finds its
    # reliability adapter there.
    assert "PARTH.py" in spec and "NALA.py" in spec
    assert "runtime_hook_agents.py" in spec
    # NALA's own reliability adapter must be staged in NALA/ so it wins over
    # PARTH/reliability.py when sys.path puts NALA ahead of PARTH.
    assert '(REPO_ROOT / "NALA" / "reliability.py", "NALA")' in spec
    # PARTH loads NALA's process_runner.py by file path for tree cancellation.
    assert '(REPO_ROOT / "NALA" / "process_runner.py", "NALA")' in spec
    assert "exclude_binaries=True" in spec
    assert "COLLECT(" in spec
    assert 'name="yukteva-runtime"' in spec
    assert "console=True" in spec
    assert "upx=False" in spec
    # Optional core integrations are probed, never required at build time.
    for name in ("ollama", "psutil", "ddgs", "pypdf", "PIL"):
        assert f'find_spec("{name}")' in spec
    # Heavy voice/STT extras and unrelated server stacks stay out. Pillow is
    # kept: pypdf needs it to extract scanned page images for OCR.
    for excluded in (
        "pyttsx3",
        "sherpa_onnx",
        "faster_whisper",
        "av",
        "numpy",
        "grpc",
        "fastapi",
        "uvicorn",
        "pymupdf",
        "fitz",
    ):
        assert f'"{excluded}"' in spec, f"spec must exclude {excluded}"


def test_python_docx_and_pptx_are_declared_and_bundled_as_optional_deps():
    # N1: both document parsers are declared dependencies and the PyInstaller
    # spec bundles their modules, data templates and metadata whenever they
    # are installed. They stay optional probes, never required at build time.
    requirements = _read(ROOT / "requirements.txt")
    assert "python-docx" in requirements
    assert "python-pptx" in requirements
    spec = _read(SPEC)
    assert 'find_spec("docx")' in spec
    assert 'find_spec("pptx")' in spec
    assert 'hiddenimports += collect_submodules("docx")' in spec
    assert 'hiddenimports += collect_submodules("pptx")' in spec
    assert 'collect_data_files("docx")' in spec
    assert 'collect_data_files("pptx")' in spec
    assert 'copy_metadata("python-docx")' in spec
    assert 'copy_metadata("python-pptx")' in spec
    hooks_import = next(
        (line for line in spec.splitlines()
         if line.startswith("from PyInstaller.utils.hooks import")), "")
    for name in ("collect_submodules", "collect_data_files", "copy_metadata"):
        assert name in hooks_import, f"spec must import {name}"


def test_runtime_entry_delegates_to_server_main():
    entry = _read(ENTRY)
    assert "from runtime.server import main" in entry
    compile(entry, str(ENTRY), "exec")


def test_tauri_csp_blocks_remote_images():
    # S6: images may come from the app itself, the asset protocol, data: or
    # blob: URLs - never from a remote http(s) server.
    conf = json.loads(_read(TAURI_CONF))
    csp = conf["app"]["security"]["csp"]
    img_src = next(
        (part.strip() for part in csp.split(";") if part.strip().startswith("img-src")),
        "",
    )
    sources = img_src.split()[1:]

    assert sources, "the CSP must declare img-src"
    assert "*" not in sources
    assert not any(source.startswith(("http:", "https:", "ws")) for source in sources)
    for allowed in ("'self'", "data:", "blob:"):
        assert allowed in sources


def test_capabilities_allow_native_webview_zoom():
    # Keyboard zoom uses the real WebView zoom level (layout + background stay
    # full-window) instead of CSS root zoom; the Tauri command needs permission.
    capabilities = json.loads(
        _read(DESKTOP / "src-tauri" / "capabilities" / "default.json")
    )
    assert "core:webview:allow-set-webview-zoom" in capabilities["permissions"]


def test_tauri_conf_bundles_staged_runtime_and_builds_it_first():
    conf = json.loads(_read(TAURI_CONF))
    assert conf["bundle"]["targets"] == ["nsis"]
    assert conf["bundle"]["resources"] == {"resources/runtime/": "runtime/"}
    before = conf["build"]["beforeBuildCommand"]
    assert "npm run build:runtime" in before
    assert "npm run build" in before
    assert not conf["app"]["windows"][0]["visible"]


def test_package_scripts_and_build_paths_match_tauri_layout():
    scripts = json.loads(_read(PACKAGE_JSON))["scripts"]
    assert scripts["build:runtime"] == "python scripts/build_runtime.py"
    assert scripts["build:installer"] == "python scripts/build_installer.py"
    assert "tauri build --no-bundle" in scripts["tauri:build"]
    assert "python scripts/build_installer.py" in scripts["tauri:build"]

    script = _read(BUILD_SCRIPT)
    assert 'DESKTOP_DIR / "runtime-build"' in script
    assert 'DESKTOP_DIR / "src-tauri" / "resources" / "runtime"' in script
    assert 'DESKTOP_DIR / "packaging"' in script
    assert "yukteva-runtime.spec" in script
    assert "stage_runtime" in script

    gitignore = _read(ROOT / ".gitignore")
    assert "desktop/runtime-build/" in gitignore
    assert "desktop/src-tauri/resources/runtime/*" in gitignore
    assert "!desktop/src-tauri/resources/runtime/.gitkeep" in gitignore
    assert (DESKTOP / "src-tauri" / "resources" / "runtime" / ".gitkeep").is_file()
    assert "pyinstaller==" in _read(ROOT / "requirements-dev.txt").lower()


def test_nsis_installer_uses_stock_instructions_without_helper_plugin():
    nsi = DESKTOP / "packaging" / "installer.nsi"
    script = _read(nsi)
    installer_builder = _read(DESKTOP / "scripts" / "build_installer.py")
    assert "!include \"MUI2.nsh\"" in script
    assert "RequestExecutionLevel user" in script
    assert 'InstallDir "$LOCALAPPDATA\\${PRODUCT_NAME}"' in script
    assert "SetOutPath \"$INSTDIR\\runtime\"" in script
    assert "File /r /x .gitkeep" in script
    assert "WriteUninstaller" in script
    assert "WriteRegStr HKCU" in script
    assert "nsis_tauri_utils" not in script
    assert "NSIS_PATH" in installer_builder
    assert "makensis" in installer_builder
    assert "YUKTEVA_{version}_x64-setup.exe" in installer_builder
    assert "runtime-build" in installer_builder
    # Local data is outside the install directory and must be referenced there.
    assert "com.yukteva.desktop" in script


def test_rust_and_python_agree_on_handshake_contract():
    server = _read(ROOT / "runtime" / "server.py")
    rust = _read(RUST_MANAGER)
    for env_name in ("YUKTEVA_RUNTIME_TOKEN", "YUKTEVA_RUNTIME_JOURNAL"):
        assert env_name in server
        assert env_name in rust
    assert 'READY_PREFIX = "YUKTEVA_RUNTIME_READY "' in server
    assert 'READY_PREFIX: &str = "YUKTEVA_RUNTIME_READY "' in rust
    for key in ("event", "host", "port", "service", "version", "protocol_version"):
        assert f'"{key}"' in server
        assert re.search(rf"\b{key}:", rust)

    # Lifecycle wiring: hidden spawn, watchdog health, bounded auto-restart and
    # process-tree containment must stay present in the supervisor module.
    for marker in (
        "CREATE_NO_WINDOW",
        "KILL_ON_JOB_CLOSE",
        "AssignProcessToJobObject",
        "runtime-status",
        "runtime_status",
        "runtime_restart",
        "MAX_AUTO_RESTARTS",
        "HEALTH_FAILURE_LIMIT",
        "RunEvent::Exit",
    ):
        assert marker in rust or marker in _read(DESKTOP / "src-tauri" / "src" / "lib.rs")


def test_frozen_journal_fallback_avoids_install_directory(tmp_path):
    env = os.environ.copy()
    env["LOCALAPPDATA"] = str(tmp_path / "LocalAppData")
    env["XDG_DATA_HOME"] = str(tmp_path / "XDG")
    code = (
        "import json, sys; "
        "sys.frozen = True; "
        "import shared.turn_journal as j; "
        "print(json.dumps({'events': str(j._TURN_EVENTS_FILE)}))"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    payload = json.loads(proc.stdout.strip().splitlines()[-1])
    expected = tmp_path / "LocalAppData" / "YUKTEVA" / ".jarvis" / "turn_events.jsonl"
    assert Path(payload["events"]) == expected

    # Explicit env override still wins for the server itself.
    env["YUKTEVA_RUNTIME_JOURNAL"] = str(tmp_path / "custom" / "events.jsonl")
    code = (
        "import json, os; "
        "from runtime import server; "
        "token = os.environ.get(server.JOURNAL_ENV) or ''; "
        "print(json.dumps({'journal': token}))"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(proc.stdout.strip())["journal"] == str(tmp_path / "custom" / "events.jsonl")


def test_frozen_operation_journal_fallback_avoids_install_directory(tmp_path):
    env = os.environ.copy()
    env["LOCALAPPDATA"] = str(tmp_path / "LocalAppData")
    env["XDG_DATA_HOME"] = str(tmp_path / "XDG")
    code = (
        "import json, sys; "
        "sys.frozen = True; "
        "import shared.operation_journal as j; "
        "print(json.dumps({'ops': str(j._JOURNAL_FILE)}))"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    payload = json.loads(proc.stdout.strip().splitlines()[-1])
    expected = tmp_path / "LocalAppData" / "YUKTEVA" / ".jarvis" / "operation_journal.jsonl"
    assert Path(payload["ops"]) == expected


def test_runtime_main_configures_operation_journal_beside_turn_journal(tmp_path):
    journal = tmp_path / "appdata" / "journal" / "turn_events.jsonl"
    env = os.environ.copy()
    env["YUKTEVA_RUNTIME_JOURNAL"] = str(journal)
    # Use a stubbed create_server so no real backend/agent imports run.
    code = (
        "import json, os, sys\n"
        "from runtime import server\n"
        "import shared.operation_journal as oj\n"
        "def fake(**kwargs):\n"
        "    print(json.dumps({'op': str(oj._JOURNAL_FILE)}))\n"
        "    raise SystemExit(0)\n"
        "server.create_server = fake\n"
        "server.main([])\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout.strip().splitlines()[-1])
    assert Path(payload["op"]) == journal.parent / "operation_journal.jsonl"
