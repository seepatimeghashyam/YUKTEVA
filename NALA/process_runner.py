"""Reliable subprocess runner used by NALA command execution.

The runner owns the complete lifecycle of one command process tree:

* stdout and stderr are drained concurrently by reader threads (never
  ``select()``, which cannot wait on Windows pipe handles);
* on Windows the child is created suspended, assigned to a Job Object with
  ``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`` and then resumed, so every descendant
  is contained and the NALA Python backend is never part of that job;
* on POSIX the child starts in its own session/process group;
* completion, timeout, user cancellation and explicit forced termination are
  reported separately, and none of them is returned until the process tree has
  been stopped (or a clear failure is reported when that cannot be confirmed);
* process handles, pipes, Job Object handles and reader threads are always
  released, including on exceptions and ``KeyboardInterrupt``.

The module uses only the standard library.  Job Object support degrades to an
explicit ``taskkill /T /F`` tree kill if creating or assigning the job fails.
"""

from __future__ import annotations

import contextlib
import contextvars
import ctypes
import os
import signal
import subprocess
import threading
import time
from dataclasses import dataclass


# ------------------------------------------------------------------ results
class CommandStatus:
    COMPLETED = "completed"   # process exited on its own
    TIMEOUT = "timeout"       # deadline expired; tree was terminated
    CANCELLED = "cancelled"   # caller set cancel_event; tree was terminated
    FORCED = "forced"         # caller requested immediate forced termination
    FAILED = "failed"         # runner could not confirm the tree was stopped


@dataclass
class CommandResult:
    status: str
    returncode: int | None
    stdout: str
    stderr: str
    pid: int | None = None
    forced: bool = False
    message: str = ""

    @property
    def ok(self):
        return self.status == CommandStatus.COMPLETED and self.returncode == 0

    def combined_output(self):
        out = self.stdout or ""
        if self.stderr:
            out = out + ("\n" if out else "") + self.stderr
        return out


class CommandTerminated(RuntimeError):
    """Raised by the compatibility adapter when a command was stopped."""

    def __init__(self, result: CommandResult):
        self.result = result
        super().__init__(result.message or f"command {result.status}")


# Operation-scoped cancellation/force controls.  ``reliability.run_operation``
# installs these around the real tool callable so a command started through
# ``call_tool("run_command", ...)`` receives the same controls as a direct
# ``run_command(...)`` / ``process_runner.run_process(...)`` call.
_COMMAND_CANCEL = contextvars.ContextVar("nala_command_cancel_event", default=None)
_COMMAND_FORCE = contextvars.ContextVar("nala_command_force_event", default=None)


@contextlib.contextmanager
def command_scope(*, cancel_event=None, force_event=None):
    tokens = []
    if cancel_event is not None:
        tokens.append((_COMMAND_CANCEL, _COMMAND_CANCEL.set(cancel_event)))
    if force_event is not None:
        tokens.append((_COMMAND_FORCE, _COMMAND_FORCE.set(force_event)))
    try:
        yield
    finally:
        for variable, token in reversed(tokens):
            variable.reset(token)


def active_cancel_event():
    return _COMMAND_CANCEL.get()


def active_force_event():
    return _COMMAND_FORCE.get()


# ------------------------------------------------------------- Windows Job
_JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION = 1
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_CREATE_SUSPENDED = 0x00000004  # Windows CreateProcess creation flag

if os.name == "nt":
    class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_longlong),
            ("PerJobUserTimeLimit", ctypes.c_longlong),
            ("LimitFlags", ctypes.c_uint32),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", ctypes.c_uint32),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", ctypes.c_uint32),
            ("SchedulingClass", ctypes.c_uint32),
        ]

    class _IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_ulonglong),
            ("WriteOperationCount", ctypes.c_ulonglong),
            ("OtherOperationCount", ctypes.c_ulonglong),
            ("ReadTransferCount", ctypes.c_ulonglong),
            ("WriteTransferCount", ctypes.c_ulonglong),
            ("OtherTransferCount", ctypes.c_ulonglong),
        ]

    class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", _IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    class _JOBOBJECT_BASIC_ACCOUNTING_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("TotalUserTime", ctypes.c_longlong),
            ("TotalKernelTime", ctypes.c_longlong),
            ("ThisPeriodTotalUserTime", ctypes.c_longlong),
            ("ThisPeriodTotalKernelTime", ctypes.c_longlong),
            ("TotalPageFaultCount", ctypes.c_uint32),
            ("TotalProcesses", ctypes.c_uint32),
            ("ActiveProcesses", ctypes.c_uint32),
            ("TotalTerminatedProcesses", ctypes.c_uint32),
        ]


class _WindowsJob:
    """Small ctypes wrapper around a Windows Job Object."""

    def __init__(self, handle, kernel32):
        self._handle = handle
        self._kernel32 = kernel32

    @classmethod
    def create(cls):
        if os.name != "nt":
            return None
        handle = None
        try:
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            create = k32.CreateJobObjectW
            create.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
            create.restype = ctypes.c_void_p
            close = k32.CloseHandle
            close.argtypes = [ctypes.c_void_p]
            close.restype = ctypes.c_int
            k32.SetInformationJobObject.argtypes = [
                ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
            k32.SetInformationJobObject.restype = ctypes.c_int

            handle = create(None, None)
            if not handle:
                return None
            info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
            info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            ok = k32.SetInformationJobObject(
                handle,
                _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                ctypes.byref(info),
                ctypes.sizeof(info),
            )
            if not ok:
                close(handle)
                return None
            job = cls(handle, k32)

            k32.AssignProcessToJobObject.argtypes = [
                ctypes.c_void_p, ctypes.c_void_p]
            k32.AssignProcessToJobObject.restype = ctypes.c_int
            k32.TerminateJobObject.argtypes = [
                ctypes.c_void_p, ctypes.c_uint32]
            k32.TerminateJobObject.restype = ctypes.c_int
            k32.QueryInformationJobObject.argtypes = [
                ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p,
                ctypes.c_uint32, ctypes.c_void_p]
            k32.QueryInformationJobObject.restype = ctypes.c_int
            return job
        except Exception:
            if handle:
                try:
                    ctypes.WinDLL("kernel32").CloseHandle(handle)
                except Exception:
                    pass
            return None

    @property
    def closed(self):
        return not self._handle

    def assign(self, process_handle):
        if not self._handle:
            return False
        try:
            return bool(self._kernel32.AssignProcessToJobObject(
                self._handle, ctypes.c_void_p(int(process_handle))))
        except Exception:
            return False

    def terminate(self, exit_code=1):
        if not self._handle:
            return False
        try:
            return bool(self._kernel32.TerminateJobObject(
                self._handle, int(exit_code) & 0xFFFFFFFF))
        except Exception:
            return False

    def active_processes(self):
        if not self._handle:
            return 0
        try:
            info = _JOBOBJECT_BASIC_ACCOUNTING_INFORMATION()
            ok = self._kernel32.QueryInformationJobObject(
                self._handle,
                _JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION,
                ctypes.byref(info),
                ctypes.sizeof(info),
                None,
            )
            if not ok:
                return None
            return int(info.ActiveProcesses)
        except Exception:
            return None

    def wait_empty(self, timeout=5.0):
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            active = self.active_processes()
            if active == 0:
                return True
            if active is None:
                return False
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.02)

    def close(self):
        handle = self._handle
        self._handle = None
        if not handle:
            return
        try:
            self._kernel32.CloseHandle(handle)
        except Exception:
            pass


_NTDLL_RESUME = None
_NTDLL_LOADED = False


def _resume_suspended_process(process_handle):
    """Resume a CREATE_SUSPENDED process (no primary thread handle needed)."""
    global _NTDLL_RESUME, _NTDLL_LOADED
    if os.name != "nt":
        return True
    try:
        if not _NTDLL_LOADED:
            _NTDLL_LOADED = True
            ntdll = ctypes.WinDLL("ntdll")
            resume = ntdll.NtResumeProcess
            resume.argtypes = [ctypes.c_void_p]
            resume.restype = ctypes.c_long
            _NTDLL_RESUME = resume
        if _NTDLL_RESUME is None:
            return False
        return _NTDLL_RESUME(ctypes.c_void_p(int(process_handle))) == 0
    except Exception:
        return False


# ----------------------------------------------------------- tree utilities
def _taskkill_tree(pid):
    """Fallback tree termination used only when Job Object containment failed."""
    if os.name != "nt" or not pid:
        return False
    try:
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            timeout=5,
            check=False,
        )
        return True
    except Exception:
        return False


def _safe_posix_pgid(pgid):
    if os.name == "nt" or not pgid or pgid <= 0:
        return False
    try:
        if hasattr(os, "getpgrp") and pgid == os.getpgrp():
            return False
    except OSError:
        pass
    return True


def _signal_posix_group(pgid, sig):
    if not _safe_posix_pgid(pgid):
        return False
    try:
        os.killpg(pgid, sig)
        return True
    except ProcessLookupError:
        return False
    except OSError:
        return False


def _posix_group_alive(pgid):
    if not _safe_posix_pgid(pgid):
        return False
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _wait_posix_group_gone(pgid, timeout=5.0):
    deadline = time.monotonic() + max(0.0, timeout)
    while _posix_group_alive(pgid):
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.02)
    return True


# ----------------------------------------------------------- stream readers
class _PipeDrain:
    def __init__(self, stream, name):
        self.stream = stream
        self._chunks = []
        self.thread = threading.Thread(target=self._run, name=name, daemon=False)

    def start(self):
        self.thread.start()

    def _run(self):
        try:
            while True:
                chunk = self.stream.read(4096)
                if not chunk:
                    break
                self._chunks.append(chunk)
        except (ValueError, OSError):
            # The stream was closed as part of cleanup.
            pass

    def join(self, timeout):
        self.thread.join(timeout)
        return not self.thread.is_alive()

    def text(self):
        return "".join(self._chunks)


def _join_drains(p, drains, timeout=5.0):
    for drain in drains:
        if not drain.join(timeout):
            # Closing the read end unblocks a reader whose pipe was inherited
            # by a process that escaped containment.
            for stream in (p.stdout, p.stderr):
                try:
                    if stream is not None:
                        stream.close()
                except Exception:
                    pass
            drain.join(1.0)


def _close_streams(p):
    if p is None:
        return
    for stream in (p.stdout, p.stderr):
        try:
            if stream is not None:
                stream.close()
        except Exception:
            pass


# ------------------------------------------------------------- main runner
def run_process(cmd, *, cwd=None, timeout=None, cancel_event=None,
                force_event=None, grace_seconds=1.0):
    """Run ``cmd`` and manage its whole process tree.

    Parameters are intentionally small and compatible with NALA's existing
    command tool.  ``cancel_event`` and ``force_event`` are optional
    ``threading.Event``-like objects.  Cancellation stops the command tree;
    it has no effect on the NALA Python process.

    Returns a :class:`CommandResult`.  Process creation errors propagate as
    ``OSError``/``subprocess.SubprocessError`` after any allocated resources
    have been released.  ``KeyboardInterrupt`` and unexpected exceptions also
    propagate, after the command tree has been stopped and cleaned up.
    """
    del grace_seconds  # reserved; termination is immediate and deterministic
    if cancel_event is None:
        cancel_event = active_cancel_event()
    if force_event is None:
        force_event = active_force_event()
    is_windows = os.name == "nt"
    job = None
    p = None
    drains = []
    posix_pgid = None

    popen_kwargs = {
        "cwd": cwd,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
    }
    if is_windows:
        job = _WindowsJob.create()
        if job is not None:
            popen_kwargs["creationflags"] = _CREATE_SUSPENDED
    else:
        popen_kwargs["start_new_session"] = True

    def force_stop(exit_code):
        """Stop the whole tree; return (root_stopped, tree_stopped)."""
        tree_ok = True
        if p is None:
            return True, True
        if is_windows:
            if job is not None:
                job.terminate(exit_code)
                tree_ok = job.wait_empty(5.0)
                if not tree_ok:
                    _taskkill_tree(p.pid)
                    tree_ok = job.wait_empty(1.0)
            else:
                _taskkill_tree(p.pid)
            if p.poll() is None:
                try:
                    p.kill()
                except Exception:
                    pass
        else:
            if posix_pgid is not None:
                _signal_posix_group(posix_pgid, signal.SIGKILL)
                tree_ok = _wait_posix_group_gone(posix_pgid, 5.0)
            if p.poll() is None:
                try:
                    p.kill()
                except Exception:
                    pass
        root_ok = _wait_root(p, 5.0)
        if is_windows and job is not None and tree_ok:
            # Confirm after reaping the root as well.
            tree_ok = job.wait_empty(1.0)
        if not is_windows and posix_pgid is not None and tree_ok:
            tree_ok = _wait_posix_group_gone(posix_pgid, 1.0)
        return root_ok, tree_ok

    def cleanup_residual_tree():
        """Stop descendants left behind after a nominally normal exit."""
        if p is None:
            return True
        if is_windows:
            if job is None:
                return True
            active = job.active_processes()
            if active == 0:
                return True
            if active is None or active > 0:
                job.terminate(1)
            tree_ok = job.wait_empty(5.0)
            if not tree_ok:
                _taskkill_tree(p.pid)
                tree_ok = job.wait_empty(1.0)
            return tree_ok
        if posix_pgid is not None and _posix_group_alive(posix_pgid):
            _signal_posix_group(posix_pgid, signal.SIGKILL)
            return _wait_posix_group_gone(posix_pgid, 5.0)
        return True

    try:
        p = subprocess.Popen(cmd, **popen_kwargs)
        if is_windows:
            if job is not None:
                if not job.assign(p._handle):
                    # Containment failed: close the job and fall back to
                    # taskkill /T on stop.  The child is still suspended.
                    job.close()
                    job = None
            if not _resume_suspended_process(p._handle):
                # Never leave a suspended command behind.
                force_stop(1)
                raise OSError("failed to resume the suspended command process")
        else:
            posix_pgid = p.pid

        drains = [
            _PipeDrain(p.stdout, "nala-stdout-reader"),
            _PipeDrain(p.stderr, "nala-stderr-reader"),
        ]
        for drain in drains:
            drain.start()

        deadline = None if timeout is None else time.monotonic() + max(0.0, timeout)
        stop_status = None
        while True:
            if force_event is not None and force_event.is_set():
                stop_status = CommandStatus.FORCED
                break
            if cancel_event is not None and cancel_event.is_set():
                stop_status = CommandStatus.CANCELLED
                break
            if p.poll() is not None:
                break
            if deadline is not None and time.monotonic() >= deadline:
                stop_status = CommandStatus.TIMEOUT
                break
            wait_slice = 0.02
            if deadline is not None:
                wait_slice = max(0.0, min(wait_slice, deadline - time.monotonic()))
            if cancel_event is not None and hasattr(cancel_event, "wait"):
                # Wake immediately on cancellation instead of polling the full
                # slice; force_event is checked on the next iteration.
                if cancel_event.wait(wait_slice):
                    continue
            else:
                time.sleep(wait_slice)

        if stop_status is None:
            stopped = True
            tree_ok = cleanup_residual_tree()
            status = CommandStatus.COMPLETED
            message = ""
        else:
            exit_code = {
                CommandStatus.TIMEOUT: 124,
                CommandStatus.CANCELLED: 130,
                CommandStatus.FORCED: 137,
            }.get(stop_status, 1)
            root_ok, tree_ok = force_stop(exit_code)
            stopped = root_ok and tree_ok
            status = stop_status if stopped else CommandStatus.FAILED
            message = {
                CommandStatus.TIMEOUT: "command timed out; process tree terminated",
                CommandStatus.CANCELLED: "command cancelled; process tree terminated",
                CommandStatus.FORCED: "command force-terminated; process tree terminated",
            }.get(stop_status, "")
            if not stopped:
                message = (
                    f"failed to confirm the process tree stopped after "
                    f"{stop_status} (pid {p.pid if p else 'unknown'})"
                )

        _join_drains(p, drains, 5.0)
        _close_streams(p)
        return CommandResult(
            status=status,
            returncode=p.returncode,
            stdout=drains[0].text() if len(drains) > 0 else "",
            stderr=drains[1].text() if len(drains) > 1 else "",
            pid=p.pid,
            forced=stop_status is not None or not tree_ok,
            message=message,
        )
    except BaseException:
        # Exceptions, KeyboardInterrupt, or an unexpected internal failure:
        # always stop the tree and release resources before re-raising.
        try:
            force_stop(1)
        except Exception:
            pass
        try:
            if p is not None:
                _join_drains(p, drains, 2.0)
                _close_streams(p)
        except Exception:
            pass
        raise
    finally:
        if job is not None:
            job.close()


def _wait_root(p, timeout):
    try:
        p.wait(timeout=max(0.0, timeout))
        return True
    except subprocess.TimeoutExpired:
        return False
    except Exception:
        return p.poll() is not None
