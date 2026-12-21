"""Declarative, OS-agnostic sandbox configuration and resolved policy.

Policies describe *what* a sandboxed command may touch (paths, network rules, environment filtering), never OS flags.
Each platform backend (Linux bwrap/Landlock, macOS Seatbelt, Windows Restricted Token) compiles a SandboxPolicy into
its own enforcement primitives.
"""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

MODES = ("off", "read-only", "workspace")
NETWORK_MODES = ("off", "allowlist", "full")
BACKENDS = ("auto", "bwrap", "landlock", "seatbelt", "windows")
_ALLOWED_KEYS = frozenset({
    "mode", "backend", "network", "allowed_domains", "writable_paths",
    "denied_read_paths", "protect_git", "allow_env_secrets",
})

# Session siblings inside $UMIVO_SESSION that must remain read-only even when transcript.json is editable.
SESSION_READONLY_NAMES = ("config.json", "session.json", "prompt.md", ".state", "log")
_GIT_PROTECTED_RELS = ("hooks", "config", "config.worktree")
_DEFAULT_DENIED_REL = (
    ".ssh", ".aws", ".gnupg", ".kube", ".docker/config.json", ".netrc", ".git-credentials",
    ".npmrc", ".pypirc", ".config/gh", ".config/gcloud", ".config/helm", ".azure", ".terraform.d",
)


@dataclass(frozen=True)
class SandboxConfig:
    mode: str = "workspace"
    backend: str = "auto"
    network: str = "full"
    allowed_domains: tuple[str, ...] = ()
    writable_paths: tuple[str, ...] = ()
    denied_read_paths: tuple[str, ...] = ()
    protect_git: bool = True
    allow_env_secrets: bool = False

    def enabled(self) -> bool:
        return self.mode != "off"

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode, "backend": self.backend, "network": self.network,
            "allowed_domains": list(self.allowed_domains), "writable_paths": list(self.writable_paths),
            "denied_read_paths": list(self.denied_read_paths), "protect_git": self.protect_git,
            "allow_env_secrets": self.allow_env_secrets,
        }


@dataclass(frozen=True)
class SandboxPolicy:
    mode: str
    backend: str
    workdir: Path
    tmpdir: Path
    umivo_home: Path
    session_dir: Path | None
    transcript_path: Path | None
    outputs_dir: Path | None
    writable_paths: tuple[Path, ...]
    readonly_paths: tuple[Path, ...]
    denied_read_paths: tuple[Path, ...]
    network: str
    allowed_domains: tuple[str, ...]
    allow_env_secrets: bool


def _check_str_list(value: Any, field: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(x, str) and x.strip() for x in value):
        raise ValueError(f"sandbox.{field} must be a list of non-empty strings")
    return tuple(x.strip() for x in value)


def _check_enum(raw: dict[str, Any], field: str, default: str, allowed: tuple[str, ...]) -> str:
    val = str(raw.get(field, default)).strip().lower()
    if val not in allowed:
        raise ValueError(f"sandbox.{field} must be one of {', '.join(allowed)}, got {val!r}")
    return val


def _check_bool(raw: dict[str, Any], field: str, default: bool) -> bool:
    val = raw.get(field, default)
    if type(val) is not bool:
        raise ValueError(f"sandbox.{field} must be true or false")
    return val


def validate(raw: Any) -> None:
    """Raise ValueError when *raw* is not a valid sandbox configuration (fail closed on typos)."""
    parse_config(raw)


def parse_config(raw: Any) -> SandboxConfig:
    """Normalize user config (None, bool, mode string, or dict) into a validated SandboxConfig.

    Out-of-the-box default (`raw is None`): `mode="workspace"` with SSRF-protected host proxy
    (`network="full"`), paired with the granular command Approval Gate. Explicit `"off"` / `False`
    disables sandboxing; explicit `"workspace"` / `"read-only"` strings default `network="off"`
    for strict air-gapped CLI runs.
    """
    if raw is None:
        return SandboxConfig(mode="workspace", network="full")
    if raw is False:
        return SandboxConfig(mode="off", network="off")
    if raw is True:
        return SandboxConfig(mode="workspace", network="off")
    if isinstance(raw, str):
        mode = raw.strip().lower()
        if mode not in MODES:
            raise ValueError(f"sandbox must be one of {', '.join(MODES)}, got {raw!r}")
        return SandboxConfig(mode=mode, network="off")
    if not isinstance(raw, dict):
        raise ValueError("sandbox must be a mode string, boolean, or JSON object")
    unknown = sorted(k for k in raw if k not in _ALLOWED_KEYS)
    if unknown:
        raise ValueError(f"sandbox has unknown key(s): {', '.join(unknown)}")
    return SandboxConfig(
        mode=_check_enum(raw, "mode", "workspace", MODES),
        backend=_check_enum(raw, "backend", "auto", BACKENDS),
        network=_check_enum(raw, "network", "off", NETWORK_MODES),
        allowed_domains=_check_str_list(raw.get("allowed_domains"), "allowed_domains"),
        writable_paths=_check_str_list(raw.get("writable_paths"), "writable_paths"),
        denied_read_paths=_check_str_list(raw.get("denied_read_paths"), "denied_read_paths"),
        protect_git=_check_bool(raw, "protect_git", True),
        allow_env_secrets=_check_bool(raw, "allow_env_secrets", False),
    )


def merge_overrides(base: SandboxConfig, *, mode: str | None = None, network: str | None = None,
                    backend: str | None = None) -> SandboxConfig:
    """Apply explicit CLI/session overrides on top of *base*, validating the result."""
    data = base.to_dict()
    for key, val in (("mode", mode), ("network", network), ("backend", backend)):
        if val is not None:
            data[key] = val
    return parse_config(data)


def _resolve(path: Path | str, base: Path | None = None) -> Path:
    p = Path(os.path.expanduser(str(path)))
    if base is not None and not p.is_absolute():
        p = base / p
    return p.resolve()


def _in_any(path: Path, roots: tuple[Path, ...]) -> bool:
    return any(path == r or r in path.parents for r in roots)


def default_denied_read_paths(umivo_home: Path, home_dir: Path | None = None,
                              platform_name: str = sys.platform) -> list[Path]:
    """Host credential and configuration paths hidden from sandboxed commands by default."""
    home = _resolve(home_dir if home_dir is not None else Path.home())
    paths: list[Path] = [_resolve(umivo_home), *(home / rel for rel in _DEFAULT_DENIED_REL)]
    if platform_name == "darwin":
        paths.append(home / "Library" / "Keychains")
    elif platform_name == "win32":
        for var in ("APPDATA", "LOCALAPPDATA"):
            if val := os.environ.get(var):
                paths.append(_resolve(Path(val) / "Microsoft" / "Credentials"))
    return paths


def _git_protected_paths(workdir: Path, writable_roots: tuple[Path, ...] = ()) -> list[Path]:
    """VCS hooks and config inside writable roots that a prompt-injected command must not tamper with."""
    out: list[Path] = []
    roots = (workdir, *writable_roots)
    in_git_repo = False
    for base in (workdir, *workdir.parents):
        dotgit = base / ".git"
        if dotgit.is_dir():
            in_git_repo = True
            for rel in _GIT_PROTECTED_RELS:
                target = (dotgit / rel).resolve()
                if _in_any(target, roots):
                    out.append(target)
            break
        if dotgit.is_file():
            in_git_repo = True
            resolved = dotgit.resolve()
            if _in_any(resolved, roots):
                out.append(resolved)
            try:
                first = dotgit.read_text(encoding="utf-8", errors="replace").splitlines()[0]
            except (OSError, IndexError):
                first = ""
            if first.startswith("gitdir:"):
                raw_dir = Path(first.split(":", 1)[1].strip())
                gdir = (raw_dir if raw_dir.is_absolute() else base / raw_dir).resolve()
                for rel in _GIT_PROTECTED_RELS:
                    target = gdir / rel
                    if _in_any(target, roots):
                        out.append(target)
            break
    gitmodules = workdir / ".gitmodules"
    if in_git_repo or gitmodules.exists():
        out.append(gitmodules.resolve())
    return out


def build_policy(config: SandboxConfig, *, workdir: Path, session_dir: Path | None,
                 umivo_home: Path, tmpdir: Path, home_dir: Path | None = None,
                 platform_name: str = sys.platform) -> SandboxPolicy:
    """Resolve *config* into concrete canonical paths for a session."""
    resolved_work = _resolve(workdir)
    resolved_tmp = _resolve(tmpdir)
    resolved_fh = _resolve(umivo_home)
    resolved_session = _resolve(session_dir) if session_dir is not None else None
    transcript = resolved_session / "transcript.json" if resolved_session is not None else None
    outputs = resolved_session / "log" / "outputs" if resolved_session is not None else None

    extra_writable = tuple(_resolve(extra, resolved_work) for extra in config.writable_paths)
    writable: list[Path] = [resolved_tmp, *([resolved_work] if config.mode == "workspace" else []), *extra_writable]

    readonly: list[Path] = []
    if config.mode == "workspace" and config.protect_git:
        readonly.extend(_git_protected_paths(resolved_work, extra_writable))
    if resolved_session is not None:
        readonly.extend(resolved_session / name for name in SESSION_READONLY_NAMES)

    denied = default_denied_read_paths(resolved_fh, home_dir=home_dir, platform_name=platform_name)
    denied.extend(_resolve(extra, resolved_work) for extra in config.denied_read_paths)

    return SandboxPolicy(
        mode=config.mode, backend=config.backend, workdir=resolved_work, tmpdir=resolved_tmp,
        umivo_home=resolved_fh, session_dir=resolved_session, transcript_path=transcript, outputs_dir=outputs,
        writable_paths=tuple(dict.fromkeys(writable)), readonly_paths=tuple(dict.fromkeys(readonly)),
        denied_read_paths=tuple(dict.fromkeys(denied)), network=config.network,
        allowed_domains=config.allowed_domains, allow_env_secrets=config.allow_env_secrets,
    )
