"""OS-native command sandboxing for Umivo.

Enforces filesystem and network boundaries via:
  - Linux: bubblewrap (namespaces) with pure-ctypes Landlock LSM fallback
  - macOS: Seatbelt (/usr/bin/sandbox-exec)
  - Windows: Restricted Token + Low-IL ACLs + Job Object
  - Network: blocked by default; `allowlist`/`full` route through an SSRF-hardened host proxy
  - MCP: host-side authenticated socket broker so `umivo mcp` works without exposing `~/.umivo/config.json`
"""
from __future__ import annotations

import atexit
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

from umivo.runtime import auth, shellenv
from umivo.sandbox.backend import PosixProcess, RunningCommand, SandboxBackend, SandboxError, scrub_proxy_env
from umivo.sandbox.linux import BubblewrapBackend, LandlockBackend
from umivo.sandbox.macos import SeatbeltBackend
from umivo.sandbox.mcp_bridge import BRIDGE_ENV, TOKEN_ENV, McpBridge, bridge_call
from umivo.sandbox.policy import (
    BACKENDS, MODES, NETWORK_MODES, SandboxConfig, SandboxPolicy,
    build_policy, merge_overrides, parse_config, validate,
)
from umivo.sandbox.proxy import EgressProxy
from umivo.sandbox.windows import WindowsProcess, WindowsSandboxBackend

__all__ = [
    "BACKENDS", "BRIDGE_ENV", "MODES", "NETWORK_MODES", "TOKEN_ENV",
    "BubblewrapBackend", "EgressProxy", "LandlockBackend", "McpBridge", "PosixProcess",
    "RunningCommand", "SandboxBackend", "SandboxConfig", "SandboxError", "SandboxPolicy",
    "SandboxSession", "SeatbeltBackend", "WindowsProcess", "WindowsSandboxBackend",
    "attach", "bridge_call", "build_policy", "detect_backends", "doctor_status",
    "merge_overrides", "parse_config", "select_backend", "validate",
]

_PLATFORM_BACKENDS: dict[str, tuple[str, ...]] = {
    "darwin": ("seatbelt",),
    "linux": ("bwrap", "landlock"),
    "win32": ("windows",),
}


def _all_backends() -> dict[str, SandboxBackend]:
    return {
        "seatbelt": SeatbeltBackend(),
        "bwrap": BubblewrapBackend(),
        "landlock": LandlockBackend(),
        "windows": WindowsSandboxBackend(),
    }


def detect_backends() -> list[tuple[str, bool, str]]:
    """Probe every OS-native backend on this host for diagnostics (`umivo doctor`)."""
    backends = _all_backends()
    return [(name, *backends[name].available()) for name in _PLATFORM_BACKENDS.get(sys.platform, ())]


def select_backend(preferred: str = "auto") -> SandboxBackend:
    """Select an available backend or raise SandboxError (fail closed; never silently run unsandboxed)."""
    backends = _all_backends()
    if preferred != "auto":
        backend = backends.get(preferred)
        if backend is None:
            raise SandboxError(f"unknown sandbox backend {preferred!r}")
        ok, detail = backend.available()
        if not ok:
            raise SandboxError(f"sandbox backend {preferred!r} is not available: {detail}")
        return backend
    order = _PLATFORM_BACKENDS.get(sys.platform)
    if not order:
        raise SandboxError(f"no native sandbox backend is available on {sys.platform} yet")
    reasons: list[str] = []
    for name in order:
        ok, detail = backends[name].available()
        if ok:
            return backends[name]
        reasons.append(f"{name}: {detail}")
    raise SandboxError("no working sandbox backend found (" + "; ".join(reasons) + ")")


def doctor_status(raw_config: Any = None) -> tuple[bool | None, str]:
    """Summarize host sandbox readiness and configured mode for `umivo doctor`."""
    try:
        cfg = parse_config(raw_config)
    except ValueError as exc:
        return False, f"invalid config ({exc})"
    probed = detect_backends()
    available = [f"{name} ({detail})" for name, ok, detail in probed if ok]
    unavailable = [f"{name}: {detail}" for name, ok, detail in probed if not ok]
    if available:
        mode_note = f"mode={cfg.mode}, network={cfg.network}" if cfg.enabled() else "mode=off (opt-in via --sandbox)"
        return True, f"{mode_note}; available: {', '.join(available)}"
    hint = "; ".join(unavailable) or f"unsupported platform {sys.platform}"
    return (False if cfg.enabled() else None), f"mode={cfg.mode}; no backend available ({hint})"


class SandboxSession:
    """Owns one session's sandbox runtime: temp dir, host egress proxy, MCP bridge, and backend lifecycle."""

    def __init__(self, config: SandboxConfig, *, workdir: Path, session_dir: Path | None = None,
                 umivo_home: Path | None = None, backend: SandboxBackend | None = None,
                 has_mcp_servers: bool = False, strip_env_secrets: bool = True) -> None:
        self.config = config
        self.workdir = Path(workdir).resolve()
        self.session_dir = Path(session_dir).resolve() if session_dir is not None else None
        self.umivo_home = Path(umivo_home).resolve() if umivo_home is not None else auth.home().resolve()
        self.backend = backend or select_backend(config.backend)
        self._has_mcp = has_mcp_servers
        self._strip_env_secrets = strip_env_secrets and not config.allow_env_secrets
        self._tmpdir: Path | None = None
        self._bridge_dir: Path | None = None
        self.proxy: EgressProxy | None = None
        self.mcp_bridge: McpBridge | None = None
        self._backend_started = False
        self._closed = False
        try:
            bridge_base = "/tmp" if sys.platform == "darwin" and Path("/tmp").is_dir() else None
            # Resolve symlinks (/tmp -> /private/tmp on macOS) so Seatbelt literal rules match kernel paths.
            self._tmpdir = Path(tempfile.mkdtemp(prefix="fh-sbx-")).resolve()
            self._bridge_dir = Path(tempfile.mkdtemp(prefix="fh-brg-", dir=bridge_base)).resolve()
            self.policy = build_policy(
                config, workdir=self.workdir, session_dir=self.session_dir,
                umivo_home=self.umivo_home, tmpdir=self._tmpdir,
            )
            self.backend.start(self.policy)
            self._backend_started = True
            if self.policy.network != "off":
                use_unix = self.backend.name == "bwrap" and hasattr(os, "uname")
                unix_path = (self._bridge_dir / "proxy.sock") if use_unix else None
                self.proxy = EgressProxy(
                    network_mode=self.policy.network, allowed_domains=self.policy.allowed_domains,
                    unix_path=unix_path, require_auth=True,
                )
                self.proxy.start()
            if self._has_mcp:
                self.mcp_bridge = McpBridge(unix_path=self._bridge_dir / "mcp.sock")
                self.mcp_bridge.start()
        except BaseException:
            self.close()
            raise
        atexit.register(self.close)

    def run_command(self, command: str, cwd: str, env: dict[str, str], stdout_file: Any) -> RunningCommand:
        """Agent.bash_runner callback: scrub secrets, wire bridge env, and spawn inside the backend."""
        if self._closed:
            raise SandboxError("sandbox session is already closed")
        child_env = dict(env)
        if self._strip_env_secrets:
            child_env = shellenv.filter_env(child_env, {"ignore_default_excludes": False})
        if self.session_dir is not None:
            child_env["UMIVO_SESSION"] = str(self.session_dir)
        scrub_proxy_env(child_env)
        if self.mcp_bridge is not None:
            child_env[BRIDGE_ENV] = self.mcp_bridge.endpoint
            child_env[TOKEN_ENV] = self.mcp_bridge.token
        return self.backend.spawn(
            command, Path(cwd), child_env, stdout_file, self.policy,
            proxy_endpoint=self.proxy.endpoint if self.proxy is not None else None,
            proxy_token=self.proxy.token if self.proxy is not None else None,
            mcp_socket=self.mcp_bridge.socket_path if self.mcp_bridge is not None else None,
        )

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        atexit.unregister(self.close)
        for resource in (self.proxy, self.mcp_bridge, self.backend if self._backend_started else None):
            if resource is not None:
                try:
                    resource.close()
                except Exception:  # noqa: BLE001
                    pass
        for folder in (self._bridge_dir, self._tmpdir):
            if folder is not None:
                shutil.rmtree(folder, ignore_errors=True)


def attach(
    agent: Any,
    session_dir: Path,
    cwd: Path,
    raw_config: Any = None,
    *,
    permission_mode: str | None = None,
    plan_mode: bool | None = None,
) -> SandboxSession | None:
    """Attach a SandboxSession to *agent* (ON by default, read-only in Plan Mode, off in turbo unless explicit)."""
    from umivo import mcp, session as sess
    settings = sess.load_settings()
    if raw_config is None:
        raw_config = agent.cfg.get("sandbox")
    if raw_config is None:
        raw_config = settings.get("sandbox")
    explicit = raw_config is not None

    eff_perm = str(
        permission_mode or agent.cfg.get("permission_mode") or settings.get("permission_mode") or "turbo"
    ).strip().lower()
    eff_plan = bool(plan_mode if plan_mode is not None else agent.cfg.get("plan_mode", False))

    if not explicit and eff_perm == "turbo" and not eff_plan:
        agent.bash_runner = None
        agent.sandbox_policy = None
        return None

    config = parse_config(raw_config)
    if eff_plan and config.enabled():
        config = merge_overrides(config, mode="read-only")
    if not config.enabled() or (not explicit and os.environ.get("UMIVO_WEB_CLOUD") == "1"):
        agent.bash_runner = None
        agent.sandbox_policy = None
        return None

    try:
        sbx = SandboxSession(
            config,
            workdir=Path(agent.cfg.get("workdir") or cwd),
            session_dir=session_dir,
            has_mcp_servers=bool(mcp.servers(settings)),
            strip_env_secrets=not bool(agent.cfg.get("shell_environment_policy")),
        )
    except SandboxError:
        if explicit:
            raise
        agent.bash_runner = None
        agent.sandbox_policy = None
        return None
    agent.bash_runner = sbx.run_command
    agent.sandbox_policy = sbx.policy
    return sbx
