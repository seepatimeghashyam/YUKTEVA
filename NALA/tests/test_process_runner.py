"""Part B: NALA subprocess/process-tree reliability tests.

Real subprocesses are spawned for normal completion, streaming output,
timeouts, cancellation, forced termination, interruption and leftover-child
cleanup.  Windows-specific tests additionally exercise Job Object assignment
failure fallback; the rest run on any platform.
"""

import os
import subprocess
import sys
import threading
import time

import process_runner
import pytest
import reliability


# ----------------------------------------------------------------- helpers
def _write_tree_scripts(tmp_path):
    """Create parent -> child -> grandchild scripts that write their PIDs."""
    grand = tmp_path / "grandchild.py"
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
        "print('parent-ready', flush=True)\n"
        "time.sleep(120)\n",
        encoding="utf-8",
    )
    paths = [tmp_path / "parent.pid", tmp_path / "child.pid",
             tmp_path / "grand.pid"]
    cmd = [sys.executable, str(parent), str(paths[0]), str(child),
           str(paths[1]), str(grand), str(paths[2])]
    return cmd, paths


def _read_pid(path):
    try:
        text = path.read_text(encoding="utf-8").strip()
        return int(text) if text else None
    except (OSError, ValueError):
        return None


def _wait_for_pids(paths, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        pids = [_read_pid(path) for path in paths]
        if all(pid is not None for pid in pids):
            return pids
        time.sleep(0.01)
    raise AssertionError(f"children did not write PID files: {paths}")


def _pid_alive(pid):
    if not pid:
        return False
    if os.name == "nt":
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int,
                                         ctypes.c_uint32]
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.GetExitCodeProcess.argtypes = [ctypes.c_void_p,
                                                ctypes.POINTER(ctypes.c_uint32)]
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


def _nala_reader_threads():
    return [t for t in threading.enumerate()
            if t.name.startswith("nala-") and "reader" in t.name and t.is_alive()]


def _run_cancelled_when_ready(cmd, paths, timeout=20):
    cancel_event = threading.Event()

    def trigger():
        _wait_for_pids(paths)
        cancel_event.set()

    trigger_thread = threading.Thread(target=trigger)
    trigger_thread.start()
    try:
        result = process_runner.run_process(
            cmd, timeout=timeout, cancel_event=cancel_event)
    finally:
        trigger_thread.join(timeout=5)
    return result


# ------------------------------------------------------- cross-platform
def test_normal_completion_captures_both_streams_and_exit_code():
    code = (
        "import sys; print('hello-out'); print('hello-err', file=sys.stderr); "
        "sys.exit(3)"
    )
    result = process_runner.run_process(
        [sys.executable, "-c", code], timeout=10)

    assert result.status == process_runner.CommandStatus.COMPLETED
    assert result.returncode == 3
    assert "hello-out" in result.stdout
    assert "hello-err" in result.stderr
    assert result.forced is False
    assert not _nala_reader_threads()


def test_large_stdout_and_stderr_are_drained_without_deadlock():
    code = (
        "import sys\n"
        "[print('O' * 300) for _ in range(1500)]\n"
        "[print('E' * 300, file=sys.stderr) for _ in range(1500)]\n"
    )
    result = process_runner.run_process(
        [sys.executable, "-c", code], timeout=20)

    assert result.status == process_runner.CommandStatus.COMPLETED
    assert result.returncode == 0
    assert result.stdout.count("O" * 300) == 1500
    assert result.stderr.count("E" * 300) == 1500
    assert not _nala_reader_threads()


def test_timeout_terminates_whole_process_tree(tmp_path):
    cmd, paths = _write_tree_scripts(tmp_path)
    result = process_runner.run_process(cmd, timeout=4.0)

    assert result.status == process_runner.CommandStatus.TIMEOUT
    assert result.forced is True
    assert "parent-ready" in result.stdout
    pids = [_read_pid(path) for path in paths]
    assert all(pid is not None for pid in pids)
    for pid in pids:
        assert not _pid_alive(pid), f"descendant {pid} survived timeout"
    assert not _nala_reader_threads()


def test_user_cancellation_stops_tree_before_returning(tmp_path):
    cmd, paths = _write_tree_scripts(tmp_path)
    result = _run_cancelled_when_ready(cmd, paths)

    assert result.status == process_runner.CommandStatus.CANCELLED
    assert result.forced is True
    assert "parent-ready" in result.stdout
    pids = [_read_pid(path) for path in paths]
    assert all(pid is not None for pid in pids)
    for pid in pids:
        assert not _pid_alive(pid), f"descendant {pid} survived cancellation"
    assert not _nala_reader_threads()


def test_explicit_forced_termination_is_distinct_from_cancel(tmp_path):
    cmd, paths = _write_tree_scripts(tmp_path)
    force_event = threading.Event()

    def trigger():
        _wait_for_pids(paths)
        force_event.set()

    thread = threading.Thread(target=trigger)
    thread.start()
    try:
        result = process_runner.run_process(
            cmd, timeout=20, force_event=force_event)
    finally:
        thread.join(timeout=5)

    assert result.status == process_runner.CommandStatus.FORCED
    assert result.forced is True
    pids = [_read_pid(path) for path in paths]
    assert all(pid is not None for pid in pids)
    for pid in pids:
        assert not _pid_alive(pid), f"descendant {pid} survived forced stop"


def test_leftover_children_are_cleaned_up_after_normal_parent_exit(tmp_path):
    child = tmp_path / "sleeper.py"
    child.write_text(
        "import os, sys, time\n"
        "open(sys.argv[1], 'w').write(str(os.getpid()))\n"
        "time.sleep(120)\n",
        encoding="utf-8",
    )
    parent = tmp_path / "spawn_and_exit.py"
    parent.write_text(
        "import os, subprocess, sys, time\n"
        "subprocess.Popen([sys.executable, sys.argv[1], sys.argv[2]])\n"
        "for _ in range(500):\n"
        "    if os.path.exists(sys.argv[2]) and open(sys.argv[2]).read().strip():\n"
        "        break\n"
        "    time.sleep(0.01)\n",
        encoding="utf-8",
    )
    pid_file = tmp_path / "leftover.pid"
    result = process_runner.run_process(
        [sys.executable, str(parent), str(child), str(pid_file)], timeout=10)

    assert result.status == process_runner.CommandStatus.COMPLETED
    assert result.returncode == 0
    pid = _read_pid(pid_file)
    assert pid is not None
    assert not _pid_alive(pid), "background child survived normal completion"
    assert not _nala_reader_threads()


def _interrupt_during_wait(monkeypatch, tmp_path, exc_factory):
    cmd, paths = _write_tree_scripts(tmp_path)
    real_sleep = process_runner.time.sleep
    state = {"raised": False}

    def interrupting_sleep(seconds):
        if not state["raised"]:
            pids = [_read_pid(path) for path in paths]
            if all(pid is not None for pid in pids):
                state["raised"] = True
                raise exc_factory()
        real_sleep(seconds)

    monkeypatch.setattr(process_runner.time, "sleep", interrupting_sleep)
    return cmd, paths, state


def test_keyboard_interrupt_cleans_up_tree_and_re_raises(monkeypatch, tmp_path):
    cmd, paths, state = _interrupt_during_wait(
        monkeypatch, tmp_path, KeyboardInterrupt)

    with pytest.raises(KeyboardInterrupt):
        process_runner.run_process(cmd, timeout=20)

    assert state["raised"] is True
    pids = [_read_pid(path) for path in paths]
    assert all(pid is not None for pid in pids)
    for pid in pids:
        assert not _pid_alive(pid), f"descendant {pid} survived interruption"
    assert not _nala_reader_threads()


def test_unexpected_exception_cleans_up_tree_and_re_raises(
        monkeypatch, tmp_path):
    cmd, paths, state = _interrupt_during_wait(
        monkeypatch, tmp_path, lambda: RuntimeError("internal wait failure"))

    with pytest.raises(RuntimeError, match="internal wait failure"):
        process_runner.run_process(cmd, timeout=20)

    assert state["raised"] is True
    pids = [_read_pid(path) for path in paths]
    assert all(pid is not None for pid in pids)
    for pid in pids:
        assert not _pid_alive(pid), f"descendant {pid} survived exception"
    assert not _nala_reader_threads()


def test_process_creation_failure_leaves_no_reader_threads_or_resources():
    missing = os.path.join(os.getcwd(), "definitely-not-a-real-command-xyz")
    with pytest.raises(OSError):
        process_runner.run_process([missing], timeout=5)
    assert not _nala_reader_threads()


def test_nala_run_command_cancellation_returns_clear_result_and_keeps_backend(
        nala, monkeypatch, tmp_path):
    cmd, paths = _write_tree_scripts(tmp_path)
    monkeypatch.setattr(nala, "shell_argv", lambda _command: cmd)
    cancel_event = threading.Event()

    def trigger():
        _wait_for_pids(paths)
        cancel_event.set()

    thread = threading.Thread(target=trigger)
    thread.start()
    try:
        out = nala.run_command(
            "tree", force=True, timeout=20, cancel_event=cancel_event)
    finally:
        thread.join(timeout=5)

    assert out.startswith("Cancelled")
    assert nala.is_error(out) is True
    for path in paths:
        pid = _read_pid(path)
        assert pid is not None
        assert not _pid_alive(pid)
    # The NALA/Python backend itself is still alive after command cancellation.
    assert os.getpid() > 0
    assert nala.state["root"] == tmp_path


def test_run_process_compatibility_adapter_normal_and_timeout(nala, tmp_path):
    code = "import sys; print('compat-out'); print('compat-err', file=sys.stderr)"
    rc, out, err = nala._run_process([sys.executable, "-c", code], 10)
    assert rc == 0 and "compat-out" in out and "compat-err" in err

    cmd, paths = _write_tree_scripts(tmp_path)
    with pytest.raises(subprocess.TimeoutExpired) as exc:
        nala._run_process(cmd, 3.0)
    assert "parent-ready" in (exc.value.output or "")
    for path in paths:
        pid = _read_pid(path)
        assert pid is not None
        assert not _pid_alive(pid)
    assert not _nala_reader_threads()


def test_call_tool_run_command_normal_path_uses_process_runner(
        nala, journal, monkeypatch):
    calls = []
    real_run = process_runner.run_process

    def spy(*args, **kwargs):
        calls.append((args, kwargs))
        return real_run(*args, **kwargs)

    monkeypatch.setattr(process_runner, "run_process", spy)
    code = (
        "import sys; print('tool-out'); print('tool-err', file=sys.stderr)"
    )
    monkeypatch.setattr(
        nala, "shell_argv",
        lambda _command: [sys.executable, "-c", code])
    with reliability.turn_scope():
        out = nala.call_tool(
            "run_command", {"command": "ignored", "timeout": 10})

    assert "tool-out" in out and "tool-err" in out
    assert out.strip().endswith("[exit 0]")
    assert len(calls) == 1
    assert calls[0][1]["cwd"] == str(nala.state["root"])
    assert journal.outcomes() == ["begin", "complete"]


def test_call_tool_run_command_cancellation_stops_tree_and_keeps_backend(
        nala, journal, monkeypatch, tmp_path):
    cmd, paths = _write_tree_scripts(tmp_path)
    monkeypatch.setattr(nala, "shell_argv", lambda _command: cmd)
    cancel_event = threading.Event()

    def trigger():
        _wait_for_pids(paths)
        cancel_event.set()

    thread = threading.Thread(target=trigger)
    thread.start()
    try:
        with reliability.turn_scope(conversation_id="conv-tool-cancel"):
            out = nala.call_tool(
                "run_command", {"command": "tree", "timeout": 20},
                cancel_event=cancel_event)
    finally:
        thread.join(timeout=5)

    assert out.startswith("Cancelled")
    assert nala.is_error(out) is True
    for path in paths:
        pid = _read_pid(path)
        assert pid is not None
        assert not _pid_alive(pid)
    assert os.getpid() > 0
    assert nala.state["root"] == tmp_path
    assert journal.outcomes() == ["begin", "fail"]
    assert not _nala_reader_threads()


def test_call_tool_run_command_forced_termination_is_clear_and_cleans_tree(
        nala, journal, monkeypatch, tmp_path):
    cmd, paths = _write_tree_scripts(tmp_path)
    monkeypatch.setattr(nala, "shell_argv", lambda _command: cmd)
    force_event = threading.Event()

    def trigger():
        _wait_for_pids(paths)
        force_event.set()

    thread = threading.Thread(target=trigger)
    thread.start()
    try:
        with reliability.turn_scope(conversation_id="conv-tool-force"):
            out = nala.call_tool(
                "run_command", {"command": "tree", "timeout": 20},
                force_event=force_event)
    finally:
        thread.join(timeout=5)

    assert out.startswith("ERROR: command was force-terminated")
    for path in paths:
        pid = _read_pid(path)
        assert pid is not None
        assert not _pid_alive(pid)
    assert journal.outcomes() == ["begin", "fail"]
    assert not _nala_reader_threads()


def test_call_tool_run_command_timeout_cleans_tree_on_real_path(
        nala, journal, monkeypatch, tmp_path):
    cmd, paths = _write_tree_scripts(tmp_path)
    monkeypatch.setattr(nala, "shell_argv", lambda _command: cmd)
    with reliability.turn_scope(conversation_id="conv-tool-timeout"):
        out = nala.call_tool(
            "run_command", {"command": "tree", "timeout": 3})

    assert out.startswith("ERROR: command timed out")
    for path in paths:
        pid = _read_pid(path)
        assert pid is not None
        assert not _pid_alive(pid)
    assert journal.outcomes() == ["begin", "fail"]
    assert not _nala_reader_threads()


def test_run_operation_scope_forwards_controls_to_process_runner(
        nala, journal, tmp_path):
    cmd, paths = _write_tree_scripts(tmp_path)
    cancel_event = threading.Event()

    def trigger():
        _wait_for_pids(paths)
        cancel_event.set()

    thread = threading.Thread(target=trigger)
    thread.start()
    try:
        with reliability.turn_scope(conversation_id="conv-run-op-scope"):
            result = reliability.run_operation(
                "run_command", {"command": "tree"},
                lambda: process_runner.run_process(cmd, timeout=20),
                result_is_error=lambda r: r.status != "completed",
                cancel_event=cancel_event)
    finally:
        thread.join(timeout=5)

    assert result.status == process_runner.CommandStatus.CANCELLED
    for path in paths:
        pid = _read_pid(path)
        assert pid is not None
        assert not _pid_alive(pid)
    assert journal.outcomes() == ["begin", "fail"]
    assert not _nala_reader_threads()


# ------------------------------------------------------ Windows Job Objects
@pytest.mark.skipif(os.name != "nt", reason="Windows Job Object integration")
@pytest.mark.parametrize("failure_mode", ["create", "assign"])
def test_job_object_failure_falls_back_to_tree_kill(
        monkeypatch, tmp_path, failure_mode):
    if failure_mode == "create":
        monkeypatch.setattr(
            process_runner._WindowsJob, "create",
            classmethod(lambda cls: None))
    else:
        monkeypatch.setattr(
            process_runner._WindowsJob, "assign",
            lambda self, _handle: False)
    cmd, paths = _write_tree_scripts(tmp_path)
    result = _run_cancelled_when_ready(cmd, paths)

    assert result.status == process_runner.CommandStatus.CANCELLED
    assert result.forced is True
    pids = [_read_pid(path) for path in paths]
    assert all(pid is not None for pid in pids)
    for pid in pids:
        assert not _pid_alive(pid), (
            f"descendant {pid} survived Job Object {failure_mode} failure")


@pytest.mark.skipif(os.name != "nt", reason="Windows Job Object integration")
def test_windows_job_object_contains_and_stops_tree(tmp_path):
    cmd, paths = _write_tree_scripts(tmp_path)
    result = _run_cancelled_when_ready(cmd, paths)

    assert result.status == process_runner.CommandStatus.CANCELLED
    assert result.returncode == 130
    for path in paths:
        pid = _read_pid(path)
        assert pid is not None
        assert not _pid_alive(pid)
