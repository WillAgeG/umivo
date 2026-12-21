"""Linux sandbox backends: Bubblewrap (namespaces) + Landlock LSM (pure ctypes fallback)."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from umivo.runtime import osutil
from umivo.sandbox._linux_exec import landlock_abi_version
from umivo.sandbox.backend import (
    PosixProcess, RunningCommand, SandboxBackend, SandboxError, apply_proxy_env, is_under,
)
from umivo.sandbox.policy import SESSION_READONLY_NAMES, SandboxPolicy

_BWRAP_PROBE_CACHE: dict[tuple[str, str], tuple[bool, str]] = {}


def _helper_cmd(spec_arg: str) -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, "__sandbox_exec__", spec_arg]
    return [sys.executable, str(Path(__file__).resolve().with_name("_linux_exec.py")), spec_arg]


def _write_pipe(fd: int, data: bytes) -> None:
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
    except OSError:
        pass


def _popen(argv: list[str], cwd: Path, env: dict[str, str], stdout_file: Any,
           pass_fds: tuple[int, ...] = (), on_close: Callable[[], None] | None = None,
           on_exit: Callable[[int], None] | None = None) -> PosixProcess:
    proc = subprocess.Popen(
        argv, cwd=str(cwd), stdout=stdout_file, stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL, start_new_session=True, env=env, pass_fds=pass_fds,
    )
    return PosixProcess(proc, on_close=on_close, on_exit=on_exit)


def _spawn_with_spec(
    build_argv: Callable[[str], list[str]], spec: dict[str, Any],
    cwd: Path, env: dict[str, str], stdout_file: Any,
    *, on_close: Callable[[], None] | None = None,
    on_exit: Callable[[int], None] | None = None,
) -> PosixProcess:
    """Spawn the Linux sandbox helper passing *spec* over an inherited pipe FD (no argv token leak / E2BIG)."""
    payload = json.dumps(spec).encode("utf-8")
    r_fd, w_fd = os.pipe()
    try:
        if len(payload) <= 16384:
            fd_out, w_fd = w_fd, -1
            _write_pipe(fd_out, payload)
        proc = _popen(build_argv(f"--spec-fd={r_fd}"), cwd, env, stdout_file,
                      pass_fds=(r_fd,), on_close=on_close, on_exit=on_exit)
    except Exception:
        if w_fd >= 0:
            os.close(w_fd)
        raise
    finally:
        os.close(r_fd)
    if w_fd >= 0:
        threading.Thread(target=_write_pipe, args=(w_fd, payload), daemon=True).start()
    return proc


_MAX_TRANSCRIPT_SYNC_BYTES = 64 * 1024 * 1024


def _prepare_landlock_session(policy: SandboxPolicy) -> tuple[Path, bytes] | None:
    """Stage a writable $UMIVO_SESSION view inside policy.tmpdir so atomic tmp+os.replace edits to
    transcript.json work under pure Landlock without granting write rights to real session siblings."""
    if (policy.session_dir is None or policy.transcript_path is None
            or not policy.transcript_path.is_file() or not policy.tmpdir.is_dir()):
        return None
    staged_dir = Path(tempfile.mkdtemp(prefix="umivo-session-", dir=policy.tmpdir))
    try:
        os.chmod(staged_dir, 0o700)
        initial = policy.transcript_path.read_bytes()
        staged_transcript = staged_dir / "transcript.json"
        osutil.atomic_write_bytes(staged_transcript, initial, private=True)
        for name in SESSION_READONLY_NAMES:
            real_sibling = policy.session_dir / name
            if real_sibling.exists():
                os.symlink(real_sibling, staged_dir / name)
        return staged_dir, hashlib.sha256(initial).digest()
    except OSError:
        shutil.rmtree(staged_dir, ignore_errors=True)
        return None


def _sync_landlock_session(staged_dir: Path, before_digest: bytes, transcript_path: Path) -> bool:
    """Copy an edited staged transcript.json back to *transcript_path* safely (rejecting symlinks/oversized files)."""
    staged_transcript = staged_dir / "transcript.json"
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(staged_transcript, flags)
    except OSError:
        return False
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > _MAX_TRANSCRIPT_SYNC_BYTES:
            return False
        chunks: list[bytes] = []
        total = 0
        while True:
            buf = os.read(fd, 65536)
            if not buf:
                break
            total += len(buf)
            if total > _MAX_TRANSCRIPT_SYNC_BYTES:
                return False
            chunks.append(buf)
        data = b"".join(chunks)
    except OSError:
        return False
    finally:
        os.close(fd)
    if hashlib.sha256(data).digest() == before_digest:
        return False
    osutil.atomic_write_bytes(transcript_path, data)
    return True


def _prepare_bridges(proxy_endpoint: str | None, mcp_socket: Path | None) -> tuple[str | None, list[Path]]:
    bridge_dirs: list[Path] = []
    proxy_unix: str | None = None
    if proxy_endpoint and proxy_endpoint.startswith("unix://"):
        proxy_unix = proxy_endpoint[len("unix://"):]
        bridge_dirs.append(Path(proxy_unix).parent)
    if mcp_socket is not None and mcp_socket.parent not in bridge_dirs:
        bridge_dirs.append(mcp_socket.parent)
    return proxy_unix, bridge_dirs


def _exclude_denied(root: Path, denied: set[Path], *, _depth: int = 0, _seen: set[Path] | None = None) -> list[Path]:
    """Return *root* when disjoint from *denied*, or recursively descend only into strict ancestors of *denied*."""
    try:
        resolved = root.resolve()
    except (OSError, RuntimeError):
        return []
    if not resolved.exists() or any(is_under(resolved, d) for d in denied):
        return []
    if not any(is_under(d, resolved) for d in denied):
        return [resolved]
    seen = set() if _seen is None else _seen
    if not resolved.is_dir() or _depth >= 8 or resolved in seen:
        return []
    seen.add(resolved)
    try:
        entries = sorted(resolved.iterdir())
    except OSError:
        return []
    return [p for entry in entries for p in _exclude_denied(entry, denied, _depth=_depth + 1, _seen=seen)]


def _landlock_ro_paths(policy: SandboxPolicy) -> list[str]:
    """System and toolchain paths allowed read-only under Landlock while keeping denied_read_paths excluded."""
    denied = set(policy.denied_read_paths)
    candidates: list[Path] = [
        Path("/usr"), Path("/lib"), Path("/lib64"), Path("/lib32"),
        Path("/bin"), Path("/sbin"), Path("/etc"), Path("/proc"),
        Path("/dev"), Path("/sys"), Path("/opt"), Path("/run"),
        Path(sys.prefix), Path(sys.base_prefix), Path.home(),
    ]
    if policy.mode == "read-only":
        candidates.append(policy.workdir)
    raw: list[Path] = []
    for p in candidates:
        raw.extend(_exclude_denied(p, denied))
    for ro in policy.readonly_paths:
        if ro.exists() and not any(is_under(ro, d) for d in denied):
            raw.append(ro)
    # Active session outputs and read-only metadata live under umivo_home (which is in denied), so re-allow explicitly.
    if policy.outputs_dir is not None and policy.outputs_dir.exists():
        raw.append(policy.outputs_dir)
    if policy.session_dir is not None:
        raw.extend(p for name in SESSION_READONLY_NAMES if (p := policy.session_dir / name).exists())
    return list(dict.fromkeys(str(p) for p in raw))


def _landlock_rw_paths(policy: SandboxPolicy, bridge_dirs: list[Path]) -> list[str]:
    # Exclude denied_read_paths (e.g. ~/.umivo, ~/.ssh, .env); Landlock directory rules are additive, so
    # descending around .git/hooks inside workdir would strip file-creation rights from workdir itself.
    blocked = set(policy.denied_read_paths)
    raw: list[Path] = []
    for p in policy.writable_paths:
        raw.extend(_exclude_denied(p, blocked))
    if policy.transcript_path is not None and policy.transcript_path.exists():
        # Never fall back to policy.session_dir: Landlock rules are additive and would grant RW to config.json/.state.
        raw.append(policy.transcript_path)
    raw.extend(p for p in bridge_dirs if p.exists())
    return list(dict.fromkeys(str(p) for p in raw))


def build_bwrap_argv(policy: SandboxPolicy, *, inner_argv: list[str], cwd: Path,
                     bwrap_bin: str = "bwrap", bridge_dirs: list[Path] | None = None) -> list[str]:
    """Compile *policy* into a bubblewrap command line (mount/PID/IPC/UTS/net namespaces)."""
    argv: list[str] = [
        bwrap_bin,
        "--die-with-parent", "--unshare-pid", "--unshare-ipc",
        "--unshare-uts", "--unshare-cgroup-try", "--unshare-net",
        "--ro-bind", "/", "/",
        "--dev", "/dev",
        "--proc", "/proc",
        "--tmpfs", "/tmp",
    ]
    tmp_root = Path("/tmp")
    tmp_exposed: list[Path] = []

    # Expose /tmp-hosted Python prefixes (e.g. test venvs) and read-only /tmp workdirs inside --tmpfs /tmp.
    for prefix in dict.fromkeys((Path(sys.prefix).resolve(), Path(sys.base_prefix).resolve())):
        if is_under(prefix, tmp_root) and prefix.exists():
            argv.extend(["--ro-bind", str(prefix), str(prefix)])
            tmp_exposed.append(prefix)
    if policy.workdir not in policy.writable_paths and is_under(policy.workdir, tmp_root) and policy.workdir.exists():
        argv.extend(["--ro-bind", str(policy.workdir), str(policy.workdir)])
        tmp_exposed.append(policy.workdir)

    # Bind private session tmpdir and writable workspace paths BEFORE masking denied_read_paths so binds cannot overmount masks.
    for path in policy.writable_paths:
        if path.exists():
            argv.extend(["--bind", str(path), str(path)])
            if is_under(path, tmp_root):
                tmp_exposed.append(path)

    # Mask sensitive host paths (resolve symlinks for Stow/WSL dotfiles; shallowest first so parent tmpfs subsumes children).
    targets: set[Path] = set()
    for denied in policy.denied_read_paths:
        if denied.exists():
            try:
                targets.add(denied.resolve())
            except (OSError, RuntimeError):
                pass
    masked_dirs: list[Path] = []
    masked_files: set[Path] = set()
    for target in sorted(targets, key=lambda p: (len(p.parts), str(p))):
        if is_under(target, tmp_root) and not any(is_under(target, p) for p in tmp_exposed):
            continue  # Already masked by --tmpfs /tmp and not re-exposed by a bind mount.
        if any(is_under(target, m) for m in masked_dirs):
            continue
        if target.is_dir():
            argv.extend(["--tmpfs", str(target)])
            masked_dirs.append(target)
        else:
            argv.extend(["--ro-bind", "/dev/null", str(target)])
            masked_files.add(target)

    # Re-protect sensitive VCS/config paths inside writable paths (skipping anything already masked above).
    for ro_path in policy.readonly_paths:
        if policy.session_dir is not None and is_under(ro_path, policy.session_dir):
            continue  # Handled explicitly when exposing the active session directory below.
        if not ro_path.exists() or not any(is_under(ro_path, w) for w in policy.writable_paths):
            continue
        if any(is_under(ro_path, m) for m in masked_dirs) or ro_path in masked_files:
            continue
        argv.extend(["--ro-bind", str(ro_path), str(ro_path)])

    # Re-expose only the active session directory so transcript.json is editable while siblings stay read-only.
    if policy.session_dir is not None and policy.session_dir.exists():
        argv.extend(["--bind", str(policy.session_dir), str(policy.session_dir)])
        for name in SESSION_READONLY_NAMES:
            sibling = policy.session_dir / name
            if sibling.exists():
                argv.extend(["--ro-bind", str(sibling), str(sibling)])

    for bdir in bridge_dirs or []:
        if bdir.exists():
            argv.extend(["--bind", str(bdir), str(bdir)])

    argv.extend(["--chdir", str(cwd), "--", *inner_argv])
    return argv


class BubblewrapBackend(SandboxBackend):
    """Linux namespace isolation via bubblewrap."""

    name = "bwrap"

    def __init__(self, bwrap_bin: str | None = None) -> None:
        self._bwrap_bin = bwrap_bin

    def _bin(self) -> str | None:
        return self._bwrap_bin or shutil.which("bwrap")

    def available(self) -> tuple[bool, str]:
        if sys.platform != "linux":
            return False, "requires Linux"
        binary = self._bin()
        if not binary:
            return False, "bwrap not found on PATH"
        key = (sys.platform, binary)
        if key in _BWRAP_PROBE_CACHE:
            return _BWRAP_PROBE_CACHE[key]
        true_bin = shutil.which("true")
        probe_cmd = [true_bin] if true_bin else [osutil.find_shell(), "-c", ":"]
        try:
            res = subprocess.run(
                [binary, "--ro-bind", "/", "/", "--unshare-net", "--unshare-pid", "--", *probe_cmd],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=5,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            result = (False, f"bwrap probe failed: {exc}")
        else:
            if res.returncode != 0:
                err = res.stderr.decode("utf-8", "replace").strip().splitlines()
                result = (False, f"bwrap unavailable ({err[-1] if err else f'exit {res.returncode}'})")
            else:
                result = (True, binary)
        _BWRAP_PROBE_CACHE[key] = result
        return result

    def spawn(self, command: str, cwd: Path, env: dict[str, str], stdout_file: Any,
              policy: SandboxPolicy, *, proxy_endpoint: str | None = None,
              proxy_token: str | None = None, mcp_socket: Path | None = None) -> RunningCommand:
        binary = self._bin()
        if not binary:
            raise SandboxError("bubblewrap (bwrap) is not installed")
        proxy_unix, bridge_dirs = _prepare_bridges(proxy_endpoint, mcp_socket)
        shell = osutil.find_shell()
        child_env = {**env, "TMPDIR": str(policy.tmpdir)}
        if proxy_unix:
            spec = {
                "shell": shell, "command": command, "cwd": str(cwd),
                "proxy_unix": proxy_unix, "proxy_token": proxy_token or "", "landlock": None,
            }
            return _spawn_with_spec(
                lambda arg: build_bwrap_argv(policy, inner_argv=_helper_cmd(arg), cwd=cwd,
                                             bwrap_bin=binary, bridge_dirs=bridge_dirs),
                spec, cwd, child_env, stdout_file,
            )

        argv = build_bwrap_argv(policy, inner_argv=[shell, "-lc", command], cwd=cwd,
                                bwrap_bin=binary, bridge_dirs=bridge_dirs)
        return _popen(argv, cwd, child_env, stdout_file)


class LandlockBackend(SandboxBackend):
    """Pure-kernel Linux Landlock LSM backend (zero external binaries; works when user namespaces are restricted)."""

    name = "landlock"

    def available(self) -> tuple[bool, str]:
        if sys.platform != "linux":
            return False, "requires Linux"
        abi = landlock_abi_version()
        if abi is None:
            return False, "kernel Landlock LSM not enabled"
        net = " (with TCP port restriction)" if abi >= 4 else " (filesystem only; TCP requires ABI v4+)"
        return True, f"Landlock ABI v{abi}{net}"

    def spawn(self, command: str, cwd: Path, env: dict[str, str], stdout_file: Any,
              policy: SandboxPolicy, *, proxy_endpoint: str | None = None,
              proxy_token: str | None = None, mcp_socket: Path | None = None) -> RunningCommand:
        if landlock_abi_version() is None:
            raise SandboxError("Linux Landlock LSM is not available on this kernel")
        proxy_unix, bridge_dirs = _prepare_bridges(proxy_endpoint, mcp_socket)
        allowed_ports: list[int] = []
        child_env = {**env, "TMPDIR": str(policy.tmpdir)}
        if proxy_endpoint and not proxy_unix:
            parsed = urlsplit(proxy_endpoint)
            if parsed.port:
                allowed_ports.append(int(parsed.port))
                apply_proxy_env(child_env, proxy_endpoint)

        spec = {
            "shell": osutil.find_shell(), "command": command, "cwd": str(cwd),
            "proxy_unix": proxy_unix, "proxy_token": proxy_token or "",
            "landlock": {
                "ro_paths": _landlock_ro_paths(policy),
                "rw_paths": _landlock_rw_paths(policy, bridge_dirs),
                "restrict_net": True,
                "allowed_tcp_ports": allowed_ports,
            },
        }
        staged = _prepare_landlock_session(policy)
        on_exit: Callable[[int], None] | None = None
        on_close: Callable[[], None] | None = None
        if staged is not None and policy.transcript_path is not None:
            staged_dir, before_digest = staged
            target_transcript = policy.transcript_path
            child_env["UMIVO_SESSION"] = str(staged_dir)
            on_exit = lambda _rc, sd=staged_dir, bd=before_digest, tp=target_transcript: _sync_landlock_session(sd, bd, tp)
            on_close = lambda sd=staged_dir: shutil.rmtree(sd, ignore_errors=True)
        try:
            return _spawn_with_spec(_helper_cmd, spec, cwd, child_env, stdout_file,
                                    on_close=on_close, on_exit=on_exit)
        except BaseException:
            if on_close is not None:
                on_close()
            raise
