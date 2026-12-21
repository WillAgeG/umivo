"""Stdlib-only Windows ConPTY (CreatePseudoConsole) backend for integrated terminals and PTY tests."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Mapping

from umivo.runtime import osutil

if os.name == "nt":
    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _EXTENDED_STARTUPINFO_PRESENT = 0x00080000
    _CREATE_UNICODE_ENVIRONMENT = 0x00000400
    _STARTF_USESTDHANDLES = 0x00000100
    _PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE = 0x00020016
    _STILL_ACTIVE = 259
    _WAIT_OBJECT_0 = 0
    _INFINITE = 0xFFFFFFFF

    class _COORD(ctypes.Structure):
        _fields_ = [("X", ctypes.c_short), ("Y", ctypes.c_short)]

    class _STARTUPINFOW(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("lpReserved", wintypes.LPWSTR),
            ("lpDesktop", wintypes.LPWSTR),
            ("lpTitle", wintypes.LPWSTR),
            ("dwX", wintypes.DWORD),
            ("dwY", wintypes.DWORD),
            ("dwXSize", wintypes.DWORD),
            ("dwYSize", wintypes.DWORD),
            ("dwXCountChars", wintypes.DWORD),
            ("dwYCountChars", wintypes.DWORD),
            ("dwFillAttribute", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("wShowWindow", wintypes.WORD),
            ("cbReserved2", wintypes.WORD),
            ("lpReserved2", ctypes.POINTER(ctypes.c_byte)),
            ("hStdInput", wintypes.HANDLE),
            ("hStdOutput", wintypes.HANDLE),
            ("hStdError", wintypes.HANDLE),
        ]

    class _STARTUPINFOEXW(ctypes.Structure):
        _fields_ = [
            ("StartupInfo", _STARTUPINFOW),
            ("lpAttributeList", ctypes.c_void_p),
        ]

    class _PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("hProcess", wintypes.HANDLE),
            ("hThread", wintypes.HANDLE),
            ("dwProcessId", wintypes.DWORD),
            ("dwThreadId", wintypes.DWORD),
        ]

    _k32.CreatePipe.argtypes = [
        ctypes.POINTER(wintypes.HANDLE), ctypes.POINTER(wintypes.HANDLE), ctypes.c_void_p, wintypes.DWORD
    ]
    _k32.CreatePipe.restype = wintypes.BOOL
    _k32.CreatePseudoConsole.argtypes = [
        _COORD, wintypes.HANDLE, wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)
    ]
    _k32.CreatePseudoConsole.restype = ctypes.c_long
    _k32.ResizePseudoConsole.argtypes = [wintypes.HANDLE, _COORD]
    _k32.ResizePseudoConsole.restype = ctypes.c_long
    _k32.ClosePseudoConsole.argtypes = [wintypes.HANDLE]
    _k32.ClosePseudoConsole.restype = None
    _k32.InitializeProcThreadAttributeList.argtypes = [
        ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.c_size_t)
    ]
    _k32.InitializeProcThreadAttributeList.restype = wintypes.BOOL
    _k32.UpdateProcThreadAttribute.argtypes = [
        ctypes.c_void_p, wintypes.DWORD, ctypes.c_size_t, ctypes.c_void_p,
        ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p
    ]
    _k32.UpdateProcThreadAttribute.restype = wintypes.BOOL
    _k32.DeleteProcThreadAttributeList.argtypes = [ctypes.c_void_p]
    _k32.DeleteProcThreadAttributeList.restype = None
    _k32.CreateProcessW.argtypes = [
        wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p, ctypes.c_void_p, wintypes.BOOL,
        wintypes.DWORD, ctypes.c_void_p, wintypes.LPCWSTR,
        ctypes.POINTER(_STARTUPINFOEXW), ctypes.POINTER(_PROCESS_INFORMATION)
    ]
    _k32.CreateProcessW.restype = wintypes.BOOL
    _k32.ReadFile.argtypes = [
        wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p
    ]
    _k32.ReadFile.restype = wintypes.BOOL
    _k32.WriteFile.argtypes = [
        wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p
    ]
    _k32.WriteFile.restype = wintypes.BOOL
    _k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _k32.WaitForSingleObject.restype = wintypes.DWORD
    _k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    _k32.GetExitCodeProcess.restype = wintypes.BOOL
    _k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _k32.TerminateProcess.restype = wintypes.BOOL
    _k32.CancelIoEx.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    _k32.CancelIoEx.restype = wintypes.BOOL
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.CloseHandle.restype = wintypes.BOOL


def _env_block(env: Mapping[str, str]) -> ctypes.Array[ctypes.c_char]:
    # Windows CreateProcessW requires a sorted, NUL-separated UTF-16LE block terminated by an extra NUL.
    items = sorted(
        ((str(k), str(v)) for k, v in env.items() if k and "\x00" not in str(k) and "\x00" not in str(v)),
        key=lambda kv: kv[0].upper(),
    )
    raw = ("".join(f"{k}={v}\0" for k, v in items) or "\0") + "\0"
    encoded = raw.encode("utf-16-le")
    return ctypes.create_string_buffer(encoded, len(encoded))


class ConPtyProcess:
    """A child process attached to a Windows Pseudo Console (ConPTY)."""

    def __init__(self, argv: list[str], cwd: Path | str, env: Mapping[str, str],
                 rows: int = 30, cols: int = 100) -> None:
        if os.name != "nt":
            raise RuntimeError("ConPtyProcess is only supported on Windows.")
        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self._closed = False
        self._in_users = 0
        self._out_users = 0
        self._proc_users = 0
        self._hpc: wintypes.HANDLE | None = None
        self._in_write: wintypes.HANDLE | None = None
        self._out_read: wintypes.HANDLE | None = None
        self._hproc: wintypes.HANDLE | None = None
        self._job: int | None = None
        self.pid: int = 0
        self.returncode: int | None = None

        in_read, in_write = wintypes.HANDLE(), wintypes.HANDLE()
        out_read, out_write = wintypes.HANDLE(), wintypes.HANDLE()
        if not _k32.CreatePipe(ctypes.byref(in_read), ctypes.byref(in_write), None, 0):
            raise ctypes.WinError(ctypes.get_last_error())
        if not _k32.CreatePipe(ctypes.byref(out_read), ctypes.byref(out_write), None, 0):
            _k32.CloseHandle(in_read)
            _k32.CloseHandle(in_write)
            raise ctypes.WinError(ctypes.get_last_error())

        hpc = wintypes.HANDLE()
        hr = _k32.CreatePseudoConsole(
            _COORD(max(10, min(cols, 500)), max(2, min(rows, 200))),
            in_read, out_write, 0, ctypes.byref(hpc),
        )
        # ConPTY duplicates the pipe ends it owns; closing our copies allows clean EOF when it shuts down.
        _k32.CloseHandle(in_read)
        _k32.CloseHandle(out_write)
        if hr != 0:
            _k32.CloseHandle(in_write)
            _k32.CloseHandle(out_read)
            raise OSError(f"CreatePseudoConsole failed with HRESULT 0x{hr & 0xFFFFFFFF:08x}")

        self._hpc = hpc
        self._in_write = in_write
        self._out_read = out_read

        attr_list = None
        try:
            size = ctypes.c_size_t(0)
            _k32.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(size))
            attr_buf = ctypes.create_string_buffer(size.value)
            if not _k32.InitializeProcThreadAttributeList(attr_buf, 1, 0, ctypes.byref(size)):
                raise ctypes.WinError(ctypes.get_last_error())
            attr_list = attr_buf
            if not _k32.UpdateProcThreadAttribute(
                attr_buf, 0, _PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE,
                ctypes.c_void_p(hpc.value), ctypes.sizeof(wintypes.HANDLE), None, None
            ):
                raise ctypes.WinError(ctypes.get_last_error())

            si = _STARTUPINFOEXW()
            si.StartupInfo.cb = ctypes.sizeof(_STARTUPINFOEXW)
            # Clear inherited pipe handles from a non-console parent (daemon, Electron, pytest) so ConPTY owns stdio.
            si.StartupInfo.dwFlags = _STARTF_USESTDHANDLES
            si.lpAttributeList = ctypes.addressof(attr_buf)
            pi = _PROCESS_INFORMATION()

            cmdline = subprocess.list2cmdline(argv)
            cmd_buf = ctypes.create_unicode_buffer(cmdline)
            env_buf = _env_block(env)
            flags = _EXTENDED_STARTUPINFO_PRESENT | _CREATE_UNICODE_ENVIRONMENT
            if not _k32.CreateProcessW(
                None, cmd_buf, None, None, False, flags, ctypes.addressof(env_buf),
                str(cwd), ctypes.byref(si), ctypes.byref(pi)
            ):
                raise ctypes.WinError(ctypes.get_last_error())

            _k32.CloseHandle(pi.hThread)
            self._hproc = pi.hProcess
            self.pid = int(pi.dwProcessId)
            self._job = osutil.create_process_job()
            if self._job:
                osutil.assign_process_job(self._job, self)  # type: ignore[arg-type]
        except BaseException:
            self.close()
            raise
        finally:
            if attr_list is not None:
                _k32.DeleteProcThreadAttributeList(attr_list)

    def _wait_users(self, attr: str, timeout_s: float = 1.0) -> None:
        deadline = time.monotonic() + timeout_s
        with self._cond:
            while getattr(self, attr) > 0:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    break
                self._cond.wait(timeout=min(0.2, rem))

    def read(self, size: int = 16384) -> bytes:
        with self._cond:
            handle = None if self._closed else self._out_read
            if not handle:
                return b""
            self._out_users += 1
        try:
            buf = ctypes.create_string_buffer(size)
            got = wintypes.DWORD(0)
            ok = _k32.ReadFile(handle, buf, size, ctypes.byref(got), None)
            if not ok or got.value == 0:
                return b""
            return buf.raw[:got.value]
        finally:
            with self._cond:
                self._out_users -= 1
                if self._out_users == 0 and self._closed:
                    self._cond.notify_all()

    def write(self, data: bytes) -> int:
        with self._cond:
            handle = None if self._closed else self._in_write
            if not handle:
                raise OSError("terminal input handle is closed")
            self._in_users += 1
        try:
            written = wintypes.DWORD(0)
            if not _k32.WriteFile(handle, data, len(data), ctypes.byref(written), None):
                raise ctypes.WinError(ctypes.get_last_error())
            return int(written.value)
        finally:
            with self._cond:
                self._in_users -= 1
                if self._in_users == 0 and self._closed:
                    self._cond.notify_all()

    def resize(self, rows: int, cols: int) -> None:
        with self._lock:
            if not self._closed and self._hpc and self.poll() is None:
                _k32.ResizePseudoConsole(self._hpc, _COORD(max(10, min(cols, 500)), max(2, min(rows, 200))))

    def poll(self) -> int | None:
        with self._lock:
            if self.returncode is not None:
                return self.returncode
            handle = None if self._closed else self._hproc
            if not handle:
                return 0
            code = wintypes.DWORD(0)
            if not _k32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return None
            if code.value == _STILL_ACTIVE:
                return None
            self.returncode = int(code.value)
            return self.returncode

    def wait(self, timeout: float | None = None) -> int:
        with self._cond:
            if self.returncode is not None:
                return self.returncode
            handle = None if self._closed else self._hproc
            if not handle:
                self.returncode = 0
                return 0
            self._proc_users += 1
        try:
            ms = _INFINITE if timeout is None else max(0, int(timeout * 1000))
            res = _k32.WaitForSingleObject(handle, ms)
            if res != _WAIT_OBJECT_0:
                raise subprocess.TimeoutExpired(cmd="conpty", timeout=timeout or 0)
            rc = self.poll()
            return 0 if rc is None else rc
        finally:
            with self._cond:
                self._proc_users -= 1
                if self._proc_users == 0 and self._closed:
                    self._cond.notify_all()

    def kill(self) -> None:
        with self._lock:
            if self._closed:
                return
            osutil.kill_process_tree(None, self._job, pid=self.pid)
            if self._hproc and self.poll() is None:
                _k32.TerminateProcess(self._hproc, 1)

    def close(self) -> None:
        with self._cond:
            if self._closed:
                return
            self._closed = True
            hpc, self._hpc = self._hpc, None
            in_write, self._in_write = self._in_write, None
            out_read, self._out_read = self._out_read, None
            hproc, self._hproc = self._hproc, None
            job, self._job = self._job, None
        if in_write:
            _k32.CancelIoEx(in_write, None)
            self._wait_users("_in_users", timeout_s=1.0)
            _k32.CloseHandle(in_write)
        drain: threading.Thread | None = None
        if hpc and out_read:
            # Pre-24H2 ConPTY can block inside ClosePseudoConsole until pending output on out_read is drained.
            def _drain(handle: wintypes.HANDLE) -> None:
                buf = ctypes.create_string_buffer(4096)
                got = wintypes.DWORD(0)
                while _k32.ReadFile(handle, buf, 4096, ctypes.byref(got), None) and got.value:
                    pass

            drain = threading.Thread(target=_drain, args=(out_read,), daemon=True)
            drain.start()
        if hpc:
            # ClosePseudoConsole notifies the attached console process to exit and unblocks ReadFile on out_read.
            _k32.ClosePseudoConsole(hpc)
        if hproc:
            if self.returncode is None:
                res = _k32.WaitForSingleObject(hproc, 2000)
                if res != _WAIT_OBJECT_0:
                    osutil.kill_process_tree(None, job, pid=self.pid)
                    _k32.TerminateProcess(hproc, 1)
                    _k32.WaitForSingleObject(hproc, 2000)
                code = wintypes.DWORD(0)
                if _k32.GetExitCodeProcess(hproc, ctypes.byref(code)) and code.value != _STILL_ACTIVE:
                    with self._lock:
                        self.returncode = int(code.value)
            self._wait_users("_proc_users", timeout_s=1.0)
            _k32.CloseHandle(hproc)
        if drain is not None:
            drain.join(timeout=2.0)
            if drain.is_alive() and out_read:
                _k32.CancelIoEx(out_read, None)
                drain.join(timeout=1.0)
        if out_read:
            with self._cond:
                need_cancel = self._out_users > 0
            if need_cancel:
                _k32.CancelIoEx(out_read, None)
                self._wait_users("_out_users", timeout_s=1.0)
            _k32.CloseHandle(out_read)
        if job:
            osutil.close_process_job(job)
