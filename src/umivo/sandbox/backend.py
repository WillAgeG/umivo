"""OS-agnostic sandbox backend and running-command protocols.

Keeping process lifecycle behind RunningCommand and SandboxBackend allows POSIX backends (bwrap, Landlock, Seatbelt),
Windows backends (Restricted Token + Job Objects), and session-scoped microVMs to share one contract.
"""
from __future__ import annotations

import os
import signal
import subprocess
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Callable

from umivo.sandbox.policy import SandboxPolicy

_PROXY_ENV_KEYS = frozenset({"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"})


def is_under(path: Path, parent: Path) -> bool:
    """Return True when *path* equals *parent* or is a descendant of *parent*."""
    return path == parent or parent in path.parents


def scrub_proxy_env(env: dict[str, str]) -> None:
    """Remove all inherited HTTP/HTTPS/ALL/NO proxy variables regardless of letter case."""
    for key in [k for k in env if k.upper() in _PROXY_ENV_KEYS]:
        env.pop(key, None)


def apply_proxy_env(env: dict[str, str], proxy_endpoint: str | None, *, case_insensitive: bool = False) -> None:
    """Clear inherited proxy vars and wire *proxy_endpoint* (HTTP + SOCKS5h) into *env*."""
    scrub_proxy_env(env)
    if not proxy_endpoint:
        return
    socks = proxy_endpoint.replace("http://", "socks5h://", 1) if proxy_endpoint.startswith("http://") else proxy_endpoint
    env["HTTP_PROXY"] = proxy_endpoint
    env["HTTPS_PROXY"] = proxy_endpoint
    env["ALL_PROXY"] = socks
    if not case_insensitive:
        env["http_proxy"] = proxy_endpoint
        env["https_proxy"] = proxy_endpoint
        env["all_proxy"] = socks


class SandboxError(RuntimeError):
    """Raised when a configured sandbox cannot be initialized or enforced (fail closed)."""


class RunningCommand(ABC):
    """Handle for one in-flight sandboxed command."""

    @abstractmethod
    def wait(self, timeout: float | None = None) -> int:
        """Wait for completion and return the exit status, raising subprocess.TimeoutExpired on timeout."""

    @abstractmethod
    def kill_group(self) -> None:
        """Force-terminate the command and every descendant process it spawned."""

    def close(self) -> None:
        """Release any per-command temporary resources (profiles, pipes, temp files)."""


class PosixProcess(RunningCommand):
    """RunningCommand backed by a subprocess.Popen started in its own session/process group."""

    def __init__(self, proc: subprocess.Popen[Any], on_close: Callable[[], None] | None = None,
                 on_exit: Callable[[int], None] | None = None) -> None:
        self.proc = proc
        self.pid = proc.pid
        self._on_close = on_close
        self._on_exit = on_exit
        self._closed = False
        self._exited = False
        self._reaped = False

    def wait(self, timeout: float | None = None) -> int:
        rc = int(self.proc.wait(timeout=timeout))
        self._reaped = True
        if not self._exited:
            self._exited = True
            if self._on_exit is not None:
                try:
                    self._on_exit(rc)
                except Exception:  # noqa: BLE001
                    pass
        return rc

    def kill_group(self) -> None:
        # Never signal a PID/PGID after wait() has reaped it (guards against OS PID reuse).
        if self._reaped or self.proc.returncode is not None:
            self._reaped = True
            return
        if hasattr(os, "killpg"):
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
                return
            except (ProcessLookupError, PermissionError):
                pass
        try:
            self.proc.kill()
        except OSError:
            pass

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._on_close is not None:
            try:
                self._on_close()
            except Exception:  # noqa: BLE001
                pass


class SandboxBackend(ABC):
    """Platform-specific enforcement backend compiling a SandboxPolicy into isolated execution."""

    name: str = "base"

    @abstractmethod
    def available(self) -> tuple[bool, str]:
        """Return (is_available, detail) for diagnostics and auto-selection."""

    def start(self, policy: SandboxPolicy) -> None:
        """Optional session-level setup (e.g. starting a persistent VM or helper)."""

    @abstractmethod
    def spawn(self, command: str, cwd: Path, env: dict[str, str], stdout_file: Any,
              policy: SandboxPolicy, *, proxy_endpoint: str | None = None,
              proxy_token: str | None = None, mcp_socket: Path | None = None) -> RunningCommand:
        """Start *command* inside the sandbox and return its RunningCommand handle."""

    def close(self) -> None:
        """Optional session-level teardown."""
