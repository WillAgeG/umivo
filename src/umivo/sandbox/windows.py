"""Windows OS-native sandbox backend using Restricted Tokens (Low Integrity Level) + Job Objects.

Defense-in-depth enforcement by the Windows NT kernel:
  1. Restricted Token (`CreateRestrictedToken` with `DISABLE_MAX_PRIVILEGE | LUA_TOKEN`) +
     Low Mandatory Integrity Level (`S-1-16-4096`, `TokenIntegrityLevel`): Windows Mandatory
     Integrity Control (MIC) blocks writes to any Medium/High-IL directory (`%USERPROFILE%`,
     `.ssh`, `Desktop`, `Documents`, `C:\\Windows`, `HKCU\\...\\Run`, etc.) at the kernel boundary.
  2. Scoped Low-IL writable Mandatory Label applied ONLY to `policy.writable_paths` in `workspace`
     mode (restored to Medium-IL on `close()`); in `read-only` (Plan Mode), `workdir` stays Medium-IL
     read-only. Protected VCS paths (`.git/hooks`, `.git/config`, `.gitmodules`) stay Medium-IL.
  3. Windows Job Object (`KILL_ON_JOB_CLOSE`, `ACTIVE_PROCESS`, `JOB_MEMORY`, `UILIMIT_ALL`)
     prevents fork bombs, memory exhaustion, clipboard snooping, and orphan child processes.
  4. Network egress routed through host-side `EgressProxy` (or dead loopback `127.0.0.1:9` when
     `network="off"`), plus host credential env stripping.
"""
from __future__ import annotations

import functools
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from umivo.runtime import osutil
from umivo.sandbox.backend import (
    RunningCommand, SandboxBackend, SandboxError, apply_proxy_env, is_under, scrub_proxy_env,
)
from umivo.sandbox.policy import SandboxPolicy

# Win32 constants (kept module-level for pure-Python unit testing on any OS)
TOKEN_ALL_REQUIRED = 0x0001 | 0x0002 | 0x0008 | 0x0020 | 0x0040 | 0x0080
DISABLE_MAX_PRIVILEGE = 0x01
LUA_TOKEN = 0x04
TOKEN_INTEGRITY_LEVEL = 25
SE_GROUP_INTEGRITY = 0x00000020
LOW_INTEGRITY_SID = "S-1-16-4096"

CREATE_SUSPENDED = 0x00000004
CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_UNICODE_ENVIRONMENT = 0x00000400
STARTF_USESTDHANDLES = 0x00000100
DUPLICATE_SAME_ACCESS = 0x00000002

JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000200
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JOB_OBJECT_UILIMIT_ALL = 0x000000FF
JOB_OBJECT_INFO_BASIC_UI = 4
JOB_OBJECT_INFO_EXTENDED = 9

DEFAULT_MAX_PROCESSES = 64
DEFAULT_JOB_MEMORY_BYTES = 2 * 1024 * 1024 * 1024  # 2 GiB cap per sandboxed command tree
WAIT_OBJECT_0 = 0x00000000
WAIT_TIMEOUT = 0x00000102
INFINITE = 0xFFFFFFFF

_TMP_ENV_KEYS = frozenset({"TMP", "TEMP", "TMPDIR"})
_WIN_PROBE_CACHE: tuple[bool, str] | None = None


@functools.lru_cache(maxsize=1)
def _win32() -> SimpleNamespace:
    """Load and type Win32 kernel32/advapi32 handles and structs once per process (reusing osutil._kernel32)."""
    import ctypes
    from ctypes import wintypes

    H, P, D, B, U, W, CW = (
        wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD, wintypes.BOOL,
        wintypes.UINT, wintypes.LPWSTR, wintypes.LPCWSTR,
    )
    PH, PP, PD = ctypes.POINTER(H), ctypes.POINTER(P), ctypes.POINTER(D)

    def _bind(dll: Any, specs: dict[str, tuple[list[Any], Any]]) -> Any:
        for name, (argtypes, restype) in specs.items():
            fn = getattr(dll, name)
            fn.argtypes, fn.restype = argtypes, restype
        return dll

    k32 = _bind(osutil._kernel32, {
        "GetCurrentProcess": ([], H),
        "LocalFree": ([P], P),
        "DuplicateHandle": ([H, H, H, PH, D, B, D], B),
        "ResumeThread": ([H], D),
        "WaitForSingleObject": ([H, D], D),
        "GetExitCodeProcess": ([H, PD], B),
        "TerminateProcess": ([H, U], B),
    })
    adv = _bind(ctypes.WinDLL("advapi32", use_last_error=True), {
        "OpenProcessToken": ([H, D, PH], B),
        "CreateRestrictedToken": ([H, D, D, P, D, P, D, P, PH], B),
        "ConvertStringSidToSidW": ([CW, PP], B),
        "GetLengthSid": ([P], D),
        "SetTokenInformation": ([H, ctypes.c_int, P, D], B),
        "CreateProcessAsUserW": ([H, CW, W, P, P, B, D, P, CW, P, P], B),
    })

    class SID_AND_ATTRIBUTES(ctypes.Structure):
        _fields_ = [("Sid", wintypes.LPVOID), ("Attributes", wintypes.DWORD)]

    class TOKEN_MANDATORY_LABEL(ctypes.Structure):
        _fields_ = [("Label", SID_AND_ATTRIBUTES)]

    class JOBOBJECT_BASIC_UI_RESTRICTIONS(ctypes.Structure):
        _fields_ = [("UIRestrictionsClass", wintypes.DWORD)]

    class STARTUPINFOW(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR), ("lpDesktop", wintypes.LPWSTR),
            ("lpTitle", wintypes.LPWSTR), ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
            ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD),
            ("dwXCountChars", wintypes.DWORD), ("dwYCountChars", wintypes.DWORD),
            ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
            ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD),
            ("lpReserved2", ctypes.POINTER(ctypes.c_byte)),
            ("hStdInput", wintypes.HANDLE), ("hStdOutput", wintypes.HANDLE), ("hStdError", wintypes.HANDLE),
        ]

    class PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
            ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD),
        ]

    return SimpleNamespace(
        kernel32=k32, advapi32=adv,
        TOKEN_MANDATORY_LABEL=TOKEN_MANDATORY_LABEL,
        JOBOBJECT_EXTENDED_LIMIT_INFORMATION=osutil._JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
        JOBOBJECT_BASIC_UI_RESTRICTIONS=JOBOBJECT_BASIC_UI_RESTRICTIONS,
        STARTUPINFOW=STARTUPINFOW, PROCESS_INFORMATION=PROCESS_INFORMATION,
    )


def build_acl_plan(policy: SandboxPolicy) -> dict[str, list[Path]]:
    """Compute which paths receive Low-IL write labels vs remain Medium-IL read-only."""
    if policy.mode == "workspace":
        low = list(policy.writable_paths)
        medium = list(policy.readonly_paths)
    else:
        # read-only (Plan Mode): ONLY tmpdir & transcript dir are writable, never workdir.
        low = [policy.tmpdir]
        medium = [policy.workdir, *policy.readonly_paths]
    if policy.transcript_path is not None:
        low.append(policy.transcript_path.parent)
    # Keep any denied_read_paths nested inside writable roots at Medium-IL so Low-IL commands cannot overwrite them.
    for denied in policy.denied_read_paths:
        if any(denied != w and is_under(denied, w) for w in low):
            medium.append(denied)
    return {
        "grant_low_il": list(dict.fromkeys(low)),
        "keep_medium_il": list(dict.fromkeys(medium)),
    }


def _normalize_proxy_url(proxy_endpoint: str, proxy_token: str | None) -> str:
    if "://" in proxy_endpoint:
        return proxy_endpoint
    auth_part = f"fh:{proxy_token}@" if proxy_token else ""
    return f"http://{auth_part}{proxy_endpoint}"


def build_windows_env(
    env: dict[str, str],
    policy: SandboxPolicy,
    *,
    proxy_endpoint: str | None = None,
    proxy_token: str | None = None,
) -> dict[str, str]:
    """Build sanitized child environment for Windows sandboxed commands."""
    child = {k: v for k, v in env.items() if k.upper() not in _TMP_ENV_KEYS}
    child["TMP"] = child["TEMP"] = child["TMPDIR"] = str(policy.tmpdir)
    child["UMIVO_SANDBOX"] = "windows"
    child["UMIVO_SANDBOX_MODE"] = policy.mode
    if policy.network == "off":
        # Point standard proxy vars to an unreachable discard port + clear any inherited NO_PROXY.
        apply_proxy_env(child, "http://127.0.0.1:9", case_insensitive=True)
        child["NO_PROXY"] = ""
    elif proxy_endpoint:
        apply_proxy_env(child, _normalize_proxy_url(proxy_endpoint, proxy_token), case_insensitive=True)
        child["NO_PROXY"] = ""
    else:
        scrub_proxy_env(child)
    return child


def _build_windows_env_block(env: dict[str, str]) -> str:
    """Format a case-insensitively deduplicated, sorted Win32 Unicode environment block."""
    deduped: dict[str, tuple[str, str]] = {}
    for k, v in env.items():
        if k and "=" not in k and "\0" not in k and "\0" not in v:
            deduped[k.upper()] = (k, v)
    if not deduped:
        return "\0\0"
    return "\0".join(f"{k}={v}" for _, (k, v) in sorted(deduped.items())) + "\0\0"


def _icacls_argv(icacls: str, path: Path, level: str) -> list[str]:
    """Build a valid Windows `icacls /setintegritylevel` command for *path* (no invalid `(NW)` flag)."""
    if path.is_dir():
        return [icacls, str(path), "/setintegritylevel", f"(OI)(CI){level}", "/T", "/C", "/Q"]
    return [icacls, str(path), "/setintegritylevel", level, "/C", "/Q"]


def _apply_icacls_integrity(path: Path, level: str) -> None:
    """Apply Low ('L') or Medium ('M') mandatory integrity level label via Windows `icacls`."""
    icacls = shutil.which("icacls")
    if not icacls or not path.exists():
        return
    try:
        subprocess.run(
            _icacls_argv(icacls, path, level),
            stdin=subprocess.DEVNULL, capture_output=True, timeout=30, check=False,
            **osutil.no_console_kwargs(),
        )
    except (OSError, subprocess.SubprocessError):
        pass


def _create_low_integrity_token() -> int:
    """Create a restricted Win32 primary token at Low Mandatory Integrity Level."""
    import ctypes
    from ctypes import wintypes

    w = _win32()
    cur_token = wintypes.HANDLE()
    if not w.advapi32.OpenProcessToken(w.kernel32.GetCurrentProcess(), TOKEN_ALL_REQUIRED, ctypes.byref(cur_token)):
        raise SandboxError(f"OpenProcessToken failed (err={ctypes.get_last_error()})")

    restricted = wintypes.HANDLE()
    try:
        ok = (
            w.advapi32.CreateRestrictedToken(
                cur_token, DISABLE_MAX_PRIVILEGE | LUA_TOKEN, 0, None, 0, None, 0, None, ctypes.byref(restricted)
            )
            or w.advapi32.CreateRestrictedToken(
                cur_token, DISABLE_MAX_PRIVILEGE, 0, None, 0, None, 0, None, ctypes.byref(restricted)
            )
        )
        if not ok:
            raise SandboxError(f"CreateRestrictedToken failed (err={ctypes.get_last_error()})")

        try:
            sid_ptr = wintypes.LPVOID()
            if not w.advapi32.ConvertStringSidToSidW(LOW_INTEGRITY_SID, ctypes.byref(sid_ptr)):
                raise SandboxError(f"ConvertStringSidToSidW failed (err={ctypes.get_last_error()})")
            try:
                sid_len = w.advapi32.GetLengthSid(sid_ptr)
                if not sid_len:
                    raise SandboxError(f"GetLengthSid failed (err={ctypes.get_last_error()})")
                # Pack TOKEN_MANDATORY_LABEL and SID bytes into one contiguous buffer for kernel ProbeForRead.
                hdr_size = ctypes.sizeof(w.TOKEN_MANDATORY_LABEL)
                buf = ctypes.create_string_buffer(hdr_size + sid_len)
                sid_dest = ctypes.addressof(buf) + hdr_size
                ctypes.memmove(sid_dest, sid_ptr.value, sid_len)
                tml = w.TOKEN_MANDATORY_LABEL.from_buffer(buf)
                tml.Label.Sid = sid_dest
                tml.Label.Attributes = SE_GROUP_INTEGRITY
                if not w.advapi32.SetTokenInformation(restricted, TOKEN_INTEGRITY_LEVEL, buf, len(buf)):
                    raise SandboxError(f"SetTokenInformation(Low IL) failed (err={ctypes.get_last_error()})")
            finally:
                w.kernel32.LocalFree(sid_ptr)
            return int(restricted.value)
        except Exception:
            w.kernel32.CloseHandle(restricted)
            raise
    finally:
        w.kernel32.CloseHandle(cur_token)


def _create_sandbox_job() -> int:
    """Create a Windows Job Object with process-tree kill, process count, memory, and UI limits."""
    import ctypes

    w = _win32()
    job = w.kernel32.CreateJobObjectW(None, None)
    if not job:
        raise SandboxError(f"CreateJobObjectW failed (err={ctypes.get_last_error()})")

    ext = w.JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    ext.BasicLimitInformation.LimitFlags = (
        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_ACTIVE_PROCESS | JOB_OBJECT_LIMIT_JOB_MEMORY
    )
    ext.BasicLimitInformation.ActiveProcessLimit = DEFAULT_MAX_PROCESSES
    ext.JobMemoryLimit = DEFAULT_JOB_MEMORY_BYTES
    if not w.kernel32.SetInformationJobObject(job, JOB_OBJECT_INFO_EXTENDED, ctypes.byref(ext), ctypes.sizeof(ext)):
        err = ctypes.get_last_error()
        w.kernel32.CloseHandle(job)
        raise SandboxError(f"SetInformationJobObject(Extended) failed (err={err})")

    ui_lim = w.JOBOBJECT_BASIC_UI_RESTRICTIONS(UIRestrictionsClass=JOB_OBJECT_UILIMIT_ALL)
    w.kernel32.SetInformationJobObject(job, JOB_OBJECT_INFO_BASIC_UI, ctypes.byref(ui_lim), ctypes.sizeof(ui_lim))
    return int(job)


def _dup_inheritable(file_obj: Any, label: str) -> int:
    import ctypes
    import msvcrt
    from ctypes import wintypes

    w = _win32()
    cur = w.kernel32.GetCurrentProcess()
    dup = wintypes.HANDLE()
    raw = msvcrt.get_osfhandle(file_obj.fileno())
    if not w.kernel32.DuplicateHandle(cur, wintypes.HANDLE(raw), cur, ctypes.byref(dup), 0, True, DUPLICATE_SAME_ACCESS):
        raise SandboxError(f"DuplicateHandle({label}) failed (err={ctypes.get_last_error()})")
    return int(dup.value)


class WindowsProcess(RunningCommand):
    """RunningCommand handle backed by a Win32 Restricted-Token process inside a Job Object."""

    def __init__(
        self, proc_handle: int, thread_handle: int, job_handle: int, token_handle: int,
        pid: int, on_close: Any = None,
    ) -> None:
        self._proc = proc_handle
        self._thread = thread_handle
        self._job = job_handle
        self._token = token_handle
        self.pid = pid
        self._on_close = on_close
        self._closed = False

    def wait(self, timeout: float | None = None) -> int:
        import ctypes
        from ctypes import wintypes

        w = _win32()
        ms = INFINITE if timeout is None else max(0, int(timeout * 1000))
        res = w.kernel32.WaitForSingleObject(self._proc, ms)
        if res == WAIT_TIMEOUT:
            raise subprocess.TimeoutExpired(cmd="sandboxed-windows-command", timeout=timeout or 0.0)
        if res != WAIT_OBJECT_0:
            raise SandboxError(f"WaitForSingleObject failed (res={res}, err={ctypes.get_last_error()})")
        code = wintypes.DWORD(0)
        if not w.kernel32.GetExitCodeProcess(self._proc, ctypes.byref(code)):
            raise SandboxError(f"GetExitCodeProcess failed (err={ctypes.get_last_error()})")
        return int(code.value)

    def kill_group(self) -> None:
        if self._closed:
            return
        w = _win32()
        if self._job:
            w.kernel32.TerminateJobObject(self._job, 1)
        elif self._proc:
            w.kernel32.TerminateProcess(self._proc, 1)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        w = _win32()
        for attr in ("_thread", "_proc", "_job", "_token"):
            h = getattr(self, attr, 0)
            if h:
                try:
                    w.kernel32.CloseHandle(h)
                except Exception:  # noqa: BLE001
                    pass
                setattr(self, attr, 0)
        if self._on_close is not None:
            try:
                self._on_close()
            except Exception:  # noqa: BLE001
                pass


class WindowsSandboxBackend(SandboxBackend):
    """Windows OS-native sandbox using Restricted Token (Low IL) + Job Objects + MIC ACLs."""

    name = "windows"

    def __init__(self) -> None:
        self._labeled_paths: list[Path] = []

    def available(self) -> tuple[bool, str]:
        global _WIN_PROBE_CACHE
        if sys.platform != "win32":
            return False, "Windows-only backend"
        if _WIN_PROBE_CACHE is not None:
            return _WIN_PROBE_CACHE
        try:
            tok = _create_low_integrity_token()
            _win32().kernel32.CloseHandle(tok)
            _WIN_PROBE_CACHE = (True, "Restricted Token (Low IL) + Job Object")
        except Exception as exc:  # noqa: BLE001
            _WIN_PROBE_CACHE = (False, f"restricted token unavailable ({exc})")
        return _WIN_PROBE_CACHE

    def start(self, policy: SandboxPolicy) -> None:
        if sys.platform != "win32":
            return
        plan = build_acl_plan(policy)
        for path in plan["grant_low_il"]:
            if path.exists():
                _apply_icacls_integrity(path, "L")
                if path != policy.tmpdir:
                    self._labeled_paths.append(path)
        for ro_path in plan["keep_medium_il"]:
            if ro_path.exists():
                _apply_icacls_integrity(ro_path, "M")

    def spawn(
        self, command: str, cwd: Path, env: dict[str, str], stdout_file: Any, policy: SandboxPolicy,
        *, proxy_endpoint: str | None = None, proxy_token: str | None = None, mcp_socket: Path | None = None,
    ) -> RunningCommand:
        if sys.platform != "win32":
            raise SandboxError("WindowsSandboxBackend requires Windows")

        import ctypes

        argv, tmp_script = osutil.prepare_shell_command(command)
        child_env = osutil.prepare_shell_env(
            build_windows_env(env, policy, proxy_endpoint=proxy_endpoint, proxy_token=proxy_token)
        )
        env_buf = ctypes.create_unicode_buffer(_build_windows_env_block(child_env))
        cmd_buf = ctypes.create_unicode_buffer(subprocess.list2cmdline(argv))

        w = _win32()
        token = job = dup_out = dup_in = 0
        pi = w.PROCESS_INFORMATION()
        try:
            token = _create_low_integrity_token()
            job = _create_sandbox_job()
            dup_out = _dup_inheritable(stdout_file, "stdout")
            with open(os.devnull, "rb") as nul:
                dup_in = _dup_inheritable(nul, "stdin")

            si = w.STARTUPINFOW()
            si.cb = ctypes.sizeof(si)
            si.dwFlags = STARTF_USESTDHANDLES
            si.hStdInput = dup_in
            si.hStdOutput = dup_out
            si.hStdError = dup_out

            flags = CREATE_SUSPENDED | CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP | CREATE_UNICODE_ENVIRONMENT
            if not w.advapi32.CreateProcessAsUserW(
                token, None, cmd_buf, None, None, True, flags, env_buf, str(cwd), ctypes.byref(si), ctypes.byref(pi)
            ):
                raise SandboxError(f"CreateProcessAsUserW (Windows Low-IL sandbox) failed (err={ctypes.get_last_error()})")

            if not w.kernel32.AssignProcessToJobObject(job, pi.hProcess):
                raise SandboxError(f"AssignProcessToJobObject failed (err={ctypes.get_last_error()})")

            if w.kernel32.ResumeThread(pi.hThread) == 0xFFFFFFFF:
                raise SandboxError(f"ResumeThread failed (err={ctypes.get_last_error()})")
        except Exception:
            if pi.hProcess:
                w.kernel32.TerminateProcess(pi.hProcess, 1)
                w.kernel32.CloseHandle(pi.hProcess)
            if pi.hThread:
                w.kernel32.CloseHandle(pi.hThread)
            for h in (job, token):
                if h:
                    w.kernel32.CloseHandle(h)
            if tmp_script is not None:
                tmp_script.unlink(missing_ok=True)
            raise
        finally:
            for h in (dup_in, dup_out):
                if h:
                    w.kernel32.CloseHandle(h)

        w.kernel32.CloseHandle(pi.hThread)

        def _cleanup() -> None:
            if tmp_script is not None:
                try:
                    tmp_script.unlink(missing_ok=True)
                except OSError:
                    pass

        return WindowsProcess(int(pi.hProcess), 0, job, token, int(pi.dwProcessId), on_close=_cleanup)

    def close(self) -> None:
        for path in self._labeled_paths:
            if path.exists():
                _apply_icacls_integrity(path, "M")
        self._labeled_paths.clear()
