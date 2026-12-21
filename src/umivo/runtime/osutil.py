"""Cross-platform OS primitives for the runtime: file locking, atomic writes, process trees and shell invocation.

Standard library only, Python 3.9+ (copied into benchmark containers alongside agent.py).
"""
from __future__ import annotations

import contextlib
import functools
import hashlib
import os
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Iterator

IS_WINDOWS = os.name == "nt"


def add_source_checkout(env: dict[str, str]) -> None:
    """Make python -m umivo work from another cwd when launched from the src checkout."""
    if getattr(sys, "frozen", False):
        return
    package = Path(__file__).resolve().parent.parent
    if package.name != "umivo" or package.parent.name != "src" or not (package / "__main__.py").is_file():
        return
    src = str(package.parent)
    current = env.get("PYTHONPATH", "")
    if src not in current.split(os.pathsep):
        env["PYTHONPATH"] = src + (os.pathsep + current if current else "")


try:
    import fcntl
except ImportError:
    fcntl = None  # type: ignore[assignment]

if IS_WINDOWS:
    import ctypes
    from ctypes import wintypes
    import msvcrt

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _LOCKFILE_FAIL_IMMEDIATELY = 0x00000001
    _LOCKFILE_EXCLUSIVE_LOCK = 0x00000002
    _ERROR_LOCK_VIOLATION = 33
    _ERROR_IO_PENDING = 997
    _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
    _JOB_OBJECT_LIMIT_BREAKAWAY_OK = 0x00000800
    _PROCESS_SET_QUOTA = 0x0100
    _PROCESS_TERMINATE = 0x0001

    class _OVERLAPPED(ctypes.Structure):
        _fields_ = [
            ("Internal", ctypes.c_size_t),
            ("InternalHigh", ctypes.c_size_t),
            ("Offset", wintypes.DWORD),
            ("OffsetHigh", wintypes.DWORD),
            ("hEvent", wintypes.HANDLE),
        ]

    class _IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_uint64),
            ("WriteOperationCount", ctypes.c_uint64),
            ("OtherOperationCount", ctypes.c_uint64),
            ("ReadTransferCount", ctypes.c_uint64),
            ("WriteTransferCount", ctypes.c_uint64),
            ("OtherTransferCount", ctypes.c_uint64),
        ]

    class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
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

    _kernel32.LockFileEx.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(_OVERLAPPED)
    ]
    _kernel32.LockFileEx.restype = wintypes.BOOL
    _kernel32.UnlockFileEx.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(_OVERLAPPED)
    ]
    _kernel32.UnlockFileEx.restype = wintypes.BOOL
    _kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    _kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    _kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
    _kernel32.SetInformationJobObject.restype = wintypes.BOOL
    _kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    _kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    _kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _kernel32.TerminateJobObject.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL
    _kernel32.GetStdHandle.argtypes = [wintypes.DWORD]
    _kernel32.GetStdHandle.restype = wintypes.HANDLE
    _kernel32.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    _kernel32.GetConsoleMode.restype = wintypes.BOOL
    _kernel32.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _kernel32.SetConsoleMode.restype = wintypes.BOOL
    _STD_OUTPUT_HANDLE = 0xFFFFFFF5
    _STD_ERROR_HANDLE = 0xFFFFFFF4
    _ENABLE_VIRTUAL_TERMINAL_PROCESSING = 0x0004


def enable_windows_console() -> None:
    """Enable UTF-8 stdio and ANSI/VT escape processing on Windows consoles (no-op on POSIX or redirected streams)."""
    if not IS_WINDOWS:
        return
    import sys
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass
    for std_id in (_STD_OUTPUT_HANDLE, _STD_ERROR_HANDLE):
        handle = _kernel32.GetStdHandle(std_id)
        if not handle or handle == wintypes.HANDLE(-1).value:
            continue
        mode = wintypes.DWORD()
        if _kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            _kernel32.SetConsoleMode(handle, mode.value | _ENABLE_VIRTUAL_TERMINAL_PROCESSING)


# ---- paths -------------------------------------------------------------------------------------------------------- #
def norm_path_key(path: Path | str) -> str:
    """Canonical path string for equality and dict keys (case-normalized on Windows)."""
    resolved = str(Path(path).resolve())
    return os.path.normcase(resolved) if IS_WINDOWS else resolved


def is_root_dir(path: Path) -> bool:
    """True for filesystem roots: '/' on POSIX, 'C:\\' or UNC share roots on Windows."""
    resolved = path.resolve()
    return resolved.parent == resolved


def default_workdir() -> str:
    return os.getcwd() if IS_WINDOWS else "/app"


def session_lock_path(session_dir: Path, home_dir: Path | None = None) -> Path:
    """Where a session's advisory lock lives. On Windows it sits outside *session_dir* so trashing the folder can
    hold the lock across shutil.move without WinError 32."""
    if not IS_WINDOWS:
        return session_dir / ".state" / "session.lock"
    root = home_dir or Path(os.environ.get("UMIVO_HOME") or (Path.home() / ".umivo"))
    key = hashlib.sha256(norm_path_key(session_dir).encode("utf-8")).hexdigest()[:20]
    return root / "locks" / f"session-{key}.lock"


# ---- file locking ------------------------------------------------------------------------------------------------- #
def _lock_handle(fd: int, *, exclusive: bool, blocking: bool) -> None:
    if IS_WINDOWS:
        handle = msvcrt.get_osfhandle(fd)
        flags = (_LOCKFILE_EXCLUSIVE_LOCK if exclusive else 0) | (0 if blocking else _LOCKFILE_FAIL_IMMEDIATELY)
        ov = _OVERLAPPED()
        if not _kernel32.LockFileEx(handle, flags, 0, 1, 0, ctypes.byref(ov)):
            err = ctypes.get_last_error()
            if not blocking and err in (_ERROR_LOCK_VIOLATION, _ERROR_IO_PENDING):
                raise BlockingIOError(err, "lock is held by another process")
            raise ctypes.WinError(err)
        return
    if fcntl is not None:
        flags = (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | (0 if blocking else fcntl.LOCK_NB)
        fcntl.flock(fd, flags)


def _unlock_handle(fd: int) -> None:
    if IS_WINDOWS:
        handle = msvcrt.get_osfhandle(fd)
        ov = _OVERLAPPED()
        _kernel32.UnlockFileEx(handle, 0, 1, 0, ctypes.byref(ov))
        return
    if fcntl is not None:
        fcntl.flock(fd, fcntl.LOCK_UN)


@contextlib.contextmanager
def file_lock(path: Path, *, exclusive: bool = True, blocking: bool = True, dir_mode: int = 0o700) -> Iterator[None]:
    """Cross-process advisory file lock (flock on POSIX, LockFileEx on Windows). Raises BlockingIOError when
    *blocking* is False and the lock is held."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=dir_mode)
    with open(path, "a+") as f:
        _lock_handle(f.fileno(), exclusive=exclusive, blocking=blocking)
        try:
            yield
        finally:
            try:
                _unlock_handle(f.fileno())
            except OSError:
                pass


def is_file_locked(path: Path) -> bool:
    """True when another handle currently holds an exclusive lock on *path*."""
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return False
    try:
        try:
            _lock_handle(fd, exclusive=False, blocking=False)
        except BlockingIOError:
            return True
        except OSError:
            return False
        try:
            _unlock_handle(fd)
        except OSError:
            pass
        return False
    finally:
        os.close(fd)


# ---- atomic file replacement -------------------------------------------------------------------------------------- #
def replace_file(src: Path, dst: Path) -> None:
    """Atomically replace *dst* with *src*, retrying briefly on Windows sharing violations."""
    if not IS_WINDOWS:
        os.replace(src, dst)
        return
    for attempt in range(20):
        try:
            os.replace(src, dst)
            return
        except PermissionError as exc:
            if getattr(exc, "winerror", None) not in (5, 32) or attempt == 19:
                raise
            time.sleep(0.01 * (attempt + 1))


def atomic_write_bytes(
    path: Path, data: bytes, *, private: bool = False, fsync: bool = False, mode: int | None = None,
) -> bytes:
    """Write *data* to *path* through a unique sibling temporary file."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700 if private else 0o777)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    target_mode = 0o600 if private else (mode if mode is not None else 0o666)
    fd = os.open(tmp, flags, target_mode)
    try:
        with os.fdopen(fd, "wb") as f:
            if (private or mode is not None) and not IS_WINDOWS and hasattr(os, "fchmod"):
                os.fchmod(f.fileno(), 0o600 if private else int(mode))  # type: ignore[arg-type]
            f.write(data)
            f.flush()
            if fsync:
                os.fsync(f.fileno())
        replace_file(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    return data


def atomic_write_text(path: Path, text: str, *, private: bool = False, fsync: bool = False) -> bytes:
    return atomic_write_bytes(path, text.encode("utf-8"), private=private, fsync=fsync)


# ---- process groups & trees --------------------------------------------------------------------------------------- #
def no_console_kwargs() -> dict[str, int]:
    """Subprocess kwargs for captured commands that must not open a Windows console."""
    return {"creationflags": subprocess.CREATE_NO_WINDOW} if IS_WINDOWS else {}


def popen_group_kwargs(*, hide_window: bool = True) -> dict[str, Any]:
    """Popen kwargs placing a child in its own process group so Ctrl-C and tree termination are isolated."""
    if not IS_WINDOWS:
        return {"start_new_session": True}
    flags = subprocess.CREATE_NEW_PROCESS_GROUP
    if hide_window:
        flags |= subprocess.CREATE_NO_WINDOW
    return {"creationflags": flags}


def detached_popen_kwargs() -> dict[str, Any]:
    """Popen kwargs for a background daemon that outlives its parent without flashing a Windows console."""
    if not IS_WINDOWS:
        return {"start_new_session": True}
    flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS | subprocess.CREATE_NO_WINDOW
    return {"creationflags": flags}


def create_process_job() -> int | None:
    """Create a Win32 Job Object for grouping a command and its descendants without killing detached children on
    normal exit (TerminateJobObject is called explicitly only on timeout/cancel)."""
    if not IS_WINDOWS:
        return None
    job = _kernel32.CreateJobObjectW(None, None)
    if not job:
        return None
    info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_BREAKAWAY_OK
    if not _kernel32.SetInformationJobObject(
        job, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, ctypes.byref(info), ctypes.sizeof(info)
    ):
        _kernel32.CloseHandle(job)
        return None
    return int(job)


_assigned_jobs_lock = threading.Lock()
_assigned_jobs: set[int] = set()


def assign_process_job(job: int | None, proc: subprocess.Popen[Any]) -> bool:
    if not IS_WINDOWS or not job:
        return False
    handle = _kernel32.OpenProcess(_PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, proc.pid)
    if not handle:
        return False
    try:
        ok = bool(_kernel32.AssignProcessToJobObject(job, handle))
        if ok:
            with _assigned_jobs_lock:
                _assigned_jobs.add(int(job))
        return ok
    finally:
        _kernel32.CloseHandle(handle)


def close_process_job(job: int | None) -> None:
    if IS_WINDOWS and job:
        with _assigned_jobs_lock:
            _assigned_jobs.discard(int(job))
            _kernel32.CloseHandle(job)


def kill_process_tree(
    proc: subprocess.Popen[Any] | None,
    job: int | None = None,
    *,
    graceful: bool = False,
    pid: int | None = None,
) -> None:
    """Terminate *proc* and every descendant process (process group on POSIX, Job Object / taskkill on Windows)."""
    target_pid = proc.pid if proc is not None else pid
    if not IS_WINDOWS:
        if not target_pid:
            return
        sig = signal.SIGTERM if graceful else signal.SIGKILL
        try:
            os.killpg(target_pid, sig)
        except (ProcessLookupError, PermissionError, OSError):
            try:
                if proc is not None:
                    proc.terminate() if graceful else proc.kill()
                else:
                    os.kill(target_pid, sig)
            except OSError:
                pass
        return
    if job:
        with _assigned_jobs_lock:
            # Hold _assigned_jobs_lock across TerminateJobObject so close_process_job cannot close/recycle the HANDLE.
            if int(job) in _assigned_jobs:
                try:
                    if _kernel32.TerminateJobObject(job, 1):
                        return
                except OSError:
                    pass
    if not target_pid:
        return
    # Fallback when the process could not join a Job Object (or has no job handle): terminate its whole tree.
    try:
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(target_pid)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=5, creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError):
        pass
    if proc is not None:
        try:
            proc.kill()
        except OSError:
            pass


# ---- shells & executables ----------------------------------------------------------------------------------------- #
def resolve_executable(program: str) -> str:
    """Resolve *program* on PATH (needed on Windows where CreateProcess does not auto-append .cmd/.bat)."""
    if not IS_WINDOWS:
        return program
    return shutil.which(program) or program


@functools.lru_cache(maxsize=16)
def _find_shell_cached(
    is_windows: bool, path_env: str | None, pathext_env: str, sysroot: str, which_fn: Any,
) -> str:
    del path_env, pathext_env
    if not is_windows:
        return which_fn("bash") or which_fn("sh") or "bash"
    for candidate in ("pwsh", "powershell.exe", "powershell"):
        found = which_fn(candidate)
        if found:
            return found
    return str(Path(sysroot) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe")


def find_shell() -> str:
    """The shell Umivo runs commands in: bash/sh on POSIX, PowerShell (pwsh preferred) on Windows."""
    return _find_shell_cached(
        IS_WINDOWS,
        os.environ.get("PATH"),
        os.environ.get("PATHEXT", ""),
        os.environ.get("SystemRoot", r"C:\Windows"),
        shutil.which,
    )


def shell_name() -> str:
    if not IS_WINDOWS:
        return Path(os.environ.get("SHELL") or "sh").name
    return Path(find_shell()).stem


_PS_PREFIX = (
    "[Console]::InputEncoding = [Console]::OutputEncoding = $OutputEncoding = "
    "[System.Text.UTF8Encoding]::new($false)\n"
    "$global:LASTEXITCODE = 0\n"
)
_PS_SUFFIX = "\n$_fh_ok = $?\nif (-not $_fh_ok) { exit $(if ($LASTEXITCODE) { $LASTEXITCODE } else { 1 }) }\n"


_WIN_CMDLINE_UTF16_LIMIT = 30000  # Margin below Win32 CreateProcessW's 32,767 UTF-16 code-unit limit.


def prepare_shell_command(cmd: str) -> tuple[list[str], Path | None]:
    """Return (argv, optional_temp_script) for executing *cmd* in the platform's shell."""
    shell = find_shell()
    if not IS_WINDOWS:
        return [shell, "-lc", cmd], None
    # A trailing PowerShell line-continuation backtick (`) before \n would swallow the exit-code check; add an extra newline.
    sep = "\n\n" if cmd.rstrip(" \t\r").endswith("`") else "\n"
    script = _PS_PREFIX + cmd + sep + _PS_SUFFIX.lstrip("\n")
    argv = [shell, "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script]
    # Measure the escaped command line in UTF-16 code units (quotes expand and astral chars take two units).
    cmdline_utf16_units = len(subprocess.list2cmdline(argv).encode("utf-16-le", "replace")) // 2
    if cmdline_utf16_units > _WIN_CMDLINE_UTF16_LIMIT:
        fd, name = tempfile.mkstemp(prefix="umivo-cmd-", suffix=".ps1")
        path = Path(name)
        try:
            with os.fdopen(fd, "wb") as f:
                # Windows PowerShell 5.1 needs a UTF-8 BOM to decode .ps1 files as UTF-8 instead of legacy ANSI.
                f.write(script.encode("utf-8-sig", "replace"))
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        file_argv = [shell, "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", name]
        return file_argv, path
    return argv, None


def quote_shell_arg(value: str) -> str:
    if not IS_WINDOWS:
        return shlex.quote(value)
    return "'" + value.replace("'", "''") + "'"


def prepare_shell_env(env: dict[str, str]) -> dict[str, str]:
    """Clean frozen Linux bundle paths and ensure child processes emit UTF-8 on Windows."""
    try:
        from . import shellenv
    except ImportError:
        import shellenv  # type: ignore[no-redef]
    out = shellenv.clean_bundle_env(env)
    if not IS_WINDOWS:
        return out
    upper = {k.upper() for k in out}
    if "PYTHONUTF8" not in upper:
        out["PYTHONUTF8"] = "1"
    if "PYTHONIOENCODING" not in upper:
        out["PYTHONIOENCODING"] = "utf-8"
    return out


def normalize_output(text: str) -> str:
    return text.replace("\r\n", "\n") if IS_WINDOWS else text
