"""
OS-level process containment for run_command and run_python.

A 2026-08-03 external review made the strongest remaining criticism of this
project: "sandbox run_command. A blocklist is not containment." That was
correct. The blocklist refuses what someone thought to name; the allowlist
narrows what may start; neither constrains a process once it is running.

This module constrains the running process itself, using only the standard
library:

  Windows   A Job Object created via ctypes/kernel32. The child is assigned
            to the job before it can spawn anything, and the job carries a
            memory cap, an active-process cap, and KILL_ON_JOB_CLOSE — so
            closing the handle kills the entire process tree, including
            grandchildren that a plain `subprocess` timeout would orphan.
  POSIX     setrlimit in a preexec_fn: CPU seconds, address space, file
            size, and process count, plus a new session so the whole group
            can be signalled.
  Both      The command runs in a confined working directory and with a
            scrubbed environment (no API keys, tokens or credentials
            inherited from Arbiter's own process).

What this DOES contain
----------------------
  * runaway CPU and memory (hard caps, enforced by the kernel)
  * fork bombs (active-process / RLIMIT_NPROC caps)
  * runaway output size (RLIMIT_FSIZE on POSIX)
  * orphaned grandchildren surviving a timeout (job object / process group)
  * accidental credential leakage into a spawned process
  * relative-path damage (the process starts in a sandbox directory)

What this does NOT contain — stated plainly, because overstating it would
be worse than not having it
--------------------------------------------------------------------------
  * A command that names an absolute path can still touch files outside the
    working directory. Arbiter's OWN file tools are jailed by
    `core/policy.py`; a shell command is not.
  * Network access is not blocked.
  * It is not a security boundary against a deliberately malicious command.

For genuine isolation on Windows, run Arbiter itself inside Windows Sandbox
or a container, or as a dedicated low-privilege user account. That is a
deployment decision, not something a library can impose — and it is
documented in ROBUSTNESS_PLAN.md rather than pretended away here.
"""

import os
import platform
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from config.config_loader import cfg
from core.logger import get_logger

logger = get_logger("sandbox")

_IS_WINDOWS = platform.system() == "Windows"

# Environment variables never passed to a spawned process.
_SECRET_PATTERNS = ("KEY", "TOKEN", "SECRET", "PASSWORD", "PASSWD", "CREDENTIAL",
                    "AUTH", "APIKEY", "SESSION", "COOKIE", "PRIVATE")
# ...except these, which are harmless and often needed.
_SECRET_ALLOW = {"AUTHORITY", "SESSIONNAME"}


def scrub_environment(base=None) -> dict:
    """Return a copy of the environment with credential-shaped names removed."""
    source = dict(base if base is not None else os.environ)
    cleaned = {}
    for key, value in source.items():
        upper = key.upper()
        if upper in _SECRET_ALLOW:
            cleaned[key] = value
            continue
        if any(pattern in upper for pattern in _SECRET_PATTERNS):
            continue
        cleaned[key] = value
    return cleaned


def sandbox_root() -> Path:
    """Working directory for sandboxed commands (created on demand)."""
    configured = cfg.get("tools.sandbox_dir", "")
    root = Path(configured).expanduser() if configured else Path(tempfile.gettempdir()) / "arbiter_sandbox"
    try:
        root.mkdir(parents=True, exist_ok=True)
    except Exception as exc:
        logger.warning("Could not create sandbox dir %s: %s", root, exc)
        return Path(tempfile.gettempdir())
    return root


# --------------------------------------------------------------------- #
#  Windows: Job Objects via ctypes
# --------------------------------------------------------------------- #

class _WindowsJob:
    """
    A kernel Job Object holding the child process.

    Closing the handle terminates every process in the job, which is the
    only reliable way to stop a command that spawned children of its own.
    """

    def __init__(self, memory_mb: int, max_processes: int):
        import ctypes
        from ctypes import wintypes

        self._ctypes = ctypes
        self.handle = None

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._kernel32 = kernel32

        JobObjectExtendedLimitInformation = 9
        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
        JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x00000100
        JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008

        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [("ReadOperationCount", ctypes.c_ulonglong),
                        ("WriteOperationCount", ctypes.c_ulonglong),
                        ("OtherOperationCount", ctypes.c_ulonglong),
                        ("ReadTransferCount", ctypes.c_ulonglong),
                        ("WriteTransferCount", ctypes.c_ulonglong),
                        ("OtherTransferCount", ctypes.c_ulonglong)]

        class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64),
                        ("PerJobUserTimeLimit", ctypes.c_int64),
                        ("LimitFlags", wintypes.DWORD),
                        ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t),
                        ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.POINTER(ctypes.c_ulong)),
                        ("PriorityClass", wintypes.DWORD),
                        ("SchedulingClass", wintypes.DWORD)]

        class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
                        ("IoInfo", IO_COUNTERS),
                        ("ProcessMemoryLimit", ctypes.c_size_t),
                        ("JobMemoryLimit", ctypes.c_size_t),
                        ("PeakProcessMemoryUsed", ctypes.c_size_t),
                        ("PeakJobMemoryUsed", ctypes.c_size_t)]

        self.handle = kernel32.CreateJobObjectW(None, None)
        if not self.handle:
            raise OSError(ctypes.get_last_error(), "CreateJobObjectW failed")

        info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = (
            JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            | JOB_OBJECT_LIMIT_PROCESS_MEMORY
            | JOB_OBJECT_LIMIT_ACTIVE_PROCESS
        )
        info.ProcessMemoryLimit = memory_mb * 1024 * 1024
        info.BasicLimitInformation.ActiveProcessLimit = max_processes

        if not kernel32.SetInformationJobObject(
                self.handle, JobObjectExtendedLimitInformation,
                ctypes.byref(info), ctypes.sizeof(info)):
            err = ctypes.get_last_error()
            self.close()
            raise OSError(err, "SetInformationJobObject failed")

    def assign(self, pid: int):
        ctypes = self._ctypes
        PROCESS_SET_QUOTA, PROCESS_TERMINATE = 0x0100, 0x0001
        proc = self._kernel32.OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE,
                                          False, pid)
        if not proc:
            raise OSError(ctypes.get_last_error(), "OpenProcess failed")
        try:
            if not self._kernel32.AssignProcessToJobObject(self.handle, proc):
                raise OSError(ctypes.get_last_error(),
                              "AssignProcessToJobObject failed")
        finally:
            self._kernel32.CloseHandle(proc)

    def close(self):
        if self.handle:
            try:
                self._kernel32.CloseHandle(self.handle)   # kills the tree
            except Exception:
                pass
            self.handle = None


# --------------------------------------------------------------------- #
#  POSIX: rlimits
# --------------------------------------------------------------------- #

def _posix_limits(cpu_seconds: int, memory_mb: int, max_processes: int,
                  max_file_mb: int):
    def _apply():
        import resource
        os.setsid()                      # own process group, so we can kill it all
        limits = [
            (resource.RLIMIT_CPU, cpu_seconds),
            (resource.RLIMIT_AS, memory_mb * 1024 * 1024),
            (resource.RLIMIT_FSIZE, max_file_mb * 1024 * 1024),
            (resource.RLIMIT_NPROC, max_processes),
        ]
        for what, value in limits:
            try:
                resource.setrlimit(what, (value, value))
            except (ValueError, OSError):
                pass                     # not all limits exist everywhere
    return _apply


# --------------------------------------------------------------------- #
#  Public entry point
# --------------------------------------------------------------------- #

def run_contained(argv, timeout: int, cwd: str = None, text: bool = True,
                  input_data=None) -> subprocess.CompletedProcess:
    """
    Run `argv` under OS-level limits and return a CompletedProcess.

    Falls back to a plain `subprocess.run` (still with timeout, scrubbed
    environment and confined cwd) if containment cannot be established, and
    says so in the log rather than silently pretending to be sandboxed.
    """
    enabled = bool(cfg.get("tools.sandbox_enabled", True))
    memory_mb = int(cfg.get("tools.sandbox_memory_mb", 2048))
    max_procs = int(cfg.get("tools.sandbox_max_processes", 64))
    max_file_mb = int(cfg.get("tools.sandbox_max_file_mb", 512))

    workdir = cwd or str(sandbox_root())
    env = scrub_environment()

    common = dict(stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                  stdin=subprocess.DEVNULL if input_data is None else subprocess.PIPE,
                  cwd=workdir, env=env, text=text,
                  encoding="utf-8" if text else None,
                  errors="replace" if text else None)

    if not enabled:
        return subprocess.run(argv, timeout=timeout, **common)

    if _IS_WINDOWS:
        job = None
        try:
            job = _WindowsJob(memory_mb, max_procs)
        except Exception as exc:
            logger.warning("Job Object unavailable (%s) — running without "
                           "OS-level containment", exc)
        if job is None:
            return subprocess.run(argv, timeout=timeout, **common)

        CREATE_SUSPENDED = 0x00000004
        CREATE_NEW_PROCESS_GROUP = 0x00000200
        proc = None
        try:
            # Start suspended so the child cannot spawn anything before it is
            # inside the job.
            proc = subprocess.Popen(
                argv, creationflags=CREATE_SUSPENDED | CREATE_NEW_PROCESS_GROUP,
                **common)
            job.assign(proc.pid)
            import ctypes
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            THREAD_SUSPEND_RESUME = 0x0002
            # Resume via the process's main thread.
            th32 = kernel32.OpenThread(THREAD_SUSPEND_RESUME, False,
                                       _main_thread_id(proc.pid))
            if th32:
                kernel32.ResumeThread(th32)
                kernel32.CloseHandle(th32)
            else:
                # Could not resume cleanly; fall back to an uncontained run.
                proc.kill()
                proc.wait(timeout=5)
                job.close()
                logger.warning("Could not resume sandboxed child — running "
                               "without OS-level containment")
                return subprocess.run(argv, timeout=timeout, **common)

            out, err = proc.communicate(input=input_data, timeout=timeout)
            return subprocess.CompletedProcess(argv, proc.returncode, out, err)
        except subprocess.TimeoutExpired:
            raise
        finally:
            if proc and proc.poll() is None:
                try:
                    proc.kill()
                except Exception:
                    pass
            if job:
                job.close()            # kills any surviving descendants

    # ---- POSIX ------------------------------------------------------- #
    try:
        proc = subprocess.Popen(
            argv,
            preexec_fn=_posix_limits(timeout, memory_mb, max_procs, max_file_mb),
            **common)
    except Exception as exc:
        logger.warning("rlimit containment unavailable (%s) — running without "
                       "OS-level containment", exc)
        return subprocess.run(argv, timeout=timeout, **common)

    try:
        out, err = proc.communicate(input=input_data, timeout=timeout)
        return subprocess.CompletedProcess(argv, proc.returncode, out, err)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(os.getpgid(proc.pid), 9)   # whole group, not just the child
        except Exception:
            proc.kill()
        proc.wait(timeout=5)
        raise
    finally:
        if proc.poll() is None:
            try:
                proc.kill()
            except Exception:
                pass


def _main_thread_id(pid: int) -> int:
    """Find the primary thread of `pid` via a toolhelp snapshot."""
    import ctypes
    from ctypes import wintypes

    TH32CS_SNAPTHREAD = 0x00000004

    class THREADENTRY32(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD),
                    ("cntUsage", wintypes.DWORD),
                    ("th32ThreadID", wintypes.DWORD),
                    ("th32OwnerProcessID", wintypes.DWORD),
                    ("tpBasePri", ctypes.c_long),
                    ("tpDeltaPri", ctypes.c_long),
                    ("dwFlags", wintypes.DWORD)]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD, 0)
    if snap == -1:
        return 0
    try:
        entry = THREADENTRY32()
        entry.dwSize = ctypes.sizeof(THREADENTRY32)
        if not kernel32.Thread32First(snap, ctypes.byref(entry)):
            return 0
        while True:
            if entry.th32OwnerProcessID == pid:
                return entry.th32ThreadID
            if not kernel32.Thread32Next(snap, ctypes.byref(entry)):
                return 0
    finally:
        kernel32.CloseHandle(snap)


def describe() -> dict:
    """What containment is actually in force — surfaced by /api/policy."""
    return {
        "enabled": bool(cfg.get("tools.sandbox_enabled", True)),
        "mechanism": "windows_job_object" if _IS_WINDOWS else "posix_rlimits",
        "memory_mb": int(cfg.get("tools.sandbox_memory_mb", 2048)),
        "max_processes": int(cfg.get("tools.sandbox_max_processes", 64)),
        "max_file_mb": int(cfg.get("tools.sandbox_max_file_mb", 512)),
        "working_directory": str(sandbox_root()),
        "environment_scrubbed": True,
        "contains": ["cpu", "memory", "process count", "output size",
                     "orphaned descendants", "credential inheritance"],
        "does_not_contain": ["absolute-path file access", "network access"],
    }
