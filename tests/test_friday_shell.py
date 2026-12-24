"""Cross-platform shell command construction and system info."""

import os
import shlex
import subprocess
import sys
import threading
import time

import PARTH as P


def _no_pwsh(_name):
    return None


def _has_pwsh(name):
    return "/usr/bin/pwsh" if name == "pwsh" else None


def test_shell_argv_windows_prefers_pwsh(monkeypatch):
    monkeypatch.setattr(P, "IS_WINDOWS", True)
    monkeypatch.setattr(P.shutil, "which", _has_pwsh)

    argv = P.shell_argv("dir")

    assert argv[0] == "/usr/bin/pwsh"
    assert "-Command" in argv
    assert argv[-1].endswith("dir")


def test_shell_argv_windows_falls_back_to_powershell(monkeypatch):
    monkeypatch.setattr(P, "IS_WINDOWS", True)
    monkeypatch.setattr(P.shutil, "which", _no_pwsh)

    argv = P.shell_argv("dir")

    assert argv[0] == "powershell.exe"
    assert "-Command" in argv


def test_shell_argv_routes_and_without_pwsh_through_cmd(monkeypatch):
    monkeypatch.setattr(P, "IS_WINDOWS", True)
    monkeypatch.setattr(P.shutil, "which", _no_pwsh)

    argv = P.shell_argv("cd sub && python app.py")

    assert argv == ["cmd.exe", "/d", "/s", "/c", "cd sub && python app.py"]


def test_shell_argv_keeps_and_in_powershell_when_pwsh_exists(monkeypatch):
    monkeypatch.setattr(P, "IS_WINDOWS", True)
    monkeypatch.setattr(P.shutil, "which", _has_pwsh)

    argv = P.shell_argv("cd sub && python app.py")

    assert argv[0] == "/usr/bin/pwsh"
    assert "-Command" in argv


def test_shell_argv_uses_bash_off_windows(monkeypatch):
    monkeypatch.setattr(P, "IS_WINDOWS", False)

    argv = P.shell_argv("ls -la")

    assert argv == ["bash", "-lc", "ls -la"]


def test_run_command_uses_shell_argv(parth, monkeypatch):
    seen = {}

    def fake_run(argv, **kwargs):
        seen["argv"] = argv
        seen["kwargs"] = kwargs
        return P.process_runner.CommandResult(
            status=P.process_runner.CommandStatus.COMPLETED,
            returncode=0,
            stdout="ok",
            stderr="",
        )

    monkeypatch.setattr(P, "IS_WINDOWS", True)
    monkeypatch.setattr(P.shutil, "which", _no_pwsh)
    monkeypatch.setattr(P.process_runner, "run_process", fake_run)

    out = P.run_command("dir", force=True)

    assert seen["argv"][0] == "powershell.exe"
    assert "-Command" in seen["argv"]
    assert seen["kwargs"]["timeout"] == P.CMD_TIMEOUT
    assert "ok" in out


def _pid_alive(pid):
    if not pid:
        return False
    if os.name == "nt":
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.GetExitCodeProcess.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)
        ]
        kernel32.GetExitCodeProcess.restype = ctypes.c_int
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        handle = kernel32.OpenProcess(0x1000, False, int(pid))
        if not handle:
            return False
        try:
            code = ctypes.c_uint32()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def test_run_command_cancel_terminates_whole_process_tree(parth, monkeypatch, tmp_path):
    grand = tmp_path / "grand.py"
    grand.write_text(
        "import os, sys, time\n"
        "open(sys.argv[1], 'w').write(str(os.getpid()))\n"
        "time.sleep(120)\n",
        encoding="utf-8",
    )
    child = tmp_path / "child.py"
    child.write_text(
        "import os, subprocess, sys, time\n"
        "open(sys.argv[1], 'w').write(str(os.getpid()))\n"
        "subprocess.Popen([sys.executable, sys.argv[2], sys.argv[3]])\n"
        "time.sleep(120)\n",
        encoding="utf-8",
    )
    parent = tmp_path / "parent.py"
    parent.write_text(
        "import os, subprocess, sys, time\n"
        "open(sys.argv[1], 'w').write(str(os.getpid()))\n"
        "subprocess.Popen([sys.executable, sys.argv[2], sys.argv[3], "
        "sys.argv[4], sys.argv[5]])\n"
        "time.sleep(120)\n",
        encoding="utf-8",
    )
    paths = [tmp_path / "parent.pid", tmp_path / "child.pid", tmp_path / "grand.pid"]
    argv = [
        sys.executable,
        str(parent),
        str(paths[0]),
        str(child),
        str(paths[1]),
        str(grand),
        str(paths[2]),
    ]
    command = subprocess.list2cmdline(argv) if os.name == "nt" else shlex.join(argv)

    cancel_event = threading.Event()
    monkeypatch.setitem(P.state, "cancel_event", cancel_event)
    monkeypatch.setattr(P, "CMD_TIMEOUT", 30)
    result = {}

    def run():
        result["out"] = P.run_command(command, force=True)

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    deadline = time.monotonic() + 15
    pids = []
    while time.monotonic() < deadline:
        pids = []
        for path in paths:
            try:
                pids.append(int(path.read_text(encoding="utf-8").strip()))
            except (OSError, ValueError):
                pass
        if len(pids) == len(paths):
            break
        time.sleep(0.02)
    assert len(pids) == len(paths), "process tree did not start"
    cancel_event.set()
    worker.join(timeout=20)
    assert not worker.is_alive()
    assert result.get("out", "").startswith("Cancelled")
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and any(_pid_alive(pid) for pid in pids):
        time.sleep(0.05)
    for pid in pids:
        assert not _pid_alive(pid), f"descendant {pid} survived cancellation"


def test_cpu_name_is_probed_once(monkeypatch):
    calls = []

    class Proc:
        stdout = "Test CPU\n"

    def fake_run(argv, **_kwargs):
        calls.append(argv)
        return Proc()

    monkeypatch.setattr(P, "_CPU_NAME", None)
    monkeypatch.setattr(P, "IS_WINDOWS", True)
    monkeypatch.setattr(P.subprocess, "run", fake_run)

    assert P._cpu_name() == "Test CPU"
    assert P._cpu_name() == "Test CPU"
    assert len(calls) == 1


def test_system_info_does_not_shell_out_off_windows(parth, monkeypatch):
    monkeypatch.setattr(P, "IS_WINDOWS", False)

    class Proc:
        stdout = ""
        returncode = 1

    def fake_run(argv, **_kwargs):
        if argv and str(argv[0]).lower().startswith("powershell"):
            raise AssertionError("no powershell on non-Windows")
        return Proc()

    monkeypatch.setattr(P.subprocess, "run", fake_run)

    out = P.system_info()

    assert "OS:" in out
