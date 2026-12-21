"""macOS Seatbelt sandbox backend using /usr/bin/sandbox-exec and dynamically generated SBPL profiles."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from umivo.runtime.osutil import find_shell
from umivo.sandbox.backend import PosixProcess, RunningCommand, SandboxBackend, SandboxError, apply_proxy_env, is_under
from umivo.sandbox.policy import SESSION_READONLY_NAMES, SandboxPolicy

SANDBOX_EXEC = "/usr/bin/sandbox-exec"
_ERE_SPECIAL = frozenset(r"\.^$|?*+()[]{}")


def _sbpl_quote(value: str) -> str:
    """Safely quote a string literal for Seatbelt Profile Language (SBPL)."""
    if any(ord(c) < 32 for c in value):
        raise SandboxError(f"invalid control character in sandbox path: {value!r}")
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _sbpl_regex(pattern: str) -> str:
    if any(ord(c) < 32 for c in pattern):
        raise SandboxError(f"invalid control character in sandbox regex: {pattern!r}")
    escaped = pattern.replace("\\", "\\\\").replace('"', '\\"')
    return f'#"{escaped}"'


def _ere_escape(text: str) -> str:
    """Escape POSIX ERE metacharacters without escaping spaces (unlike re.escape)."""
    return "".join(f"\\{ch}" if ch in _ERE_SPECIAL else ch for ch in text)


def _path_variants(path: Path) -> list[str]:
    """Include both logical and resolved macOS paths (e.g. /tmp vs /private/tmp) when they differ."""
    raw = str(path)
    try:
        resolved = str(path.resolve())
    except OSError:
        resolved = raw
    return [raw] if raw == resolved else [raw, resolved]


def _append_block(lines: list[str], header: str, rules: list[str]) -> None:
    if rules:
        lines.append(header)
        lines.extend(rules)
        lines[-1] += ")"


def _subpath_rules(paths: list[Path] | tuple[Path, ...]) -> list[str]:
    seen: list[str] = []
    for path in paths:
        for variant in _path_variants(path):
            rule = f"  (subpath {_sbpl_quote(variant)})"
            if rule not in seen:
                seen.append(rule)
    return seen


def build_seatbelt_profile(policy: SandboxPolicy, *, proxy_port: int | None = None,
                           mcp_socket: Path | None = None) -> str:
    """Compile *policy* into a macOS Seatbelt (.sb) profile. In SBPL, the last matching rule wins."""
    lines: list[str] = [
        "(version 1)",
        "(allow default)",
        "",
        ";; Deny all filesystem writes by default; allow only explicitly scoped targets.",
        "(deny file-write*)",
        "(allow file-write*",
        '  (literal "/dev/null")',
        '  (literal "/dev/zero")',
        '  (literal "/dev/tty")',
        '  (literal "/dev/dtracehelper")',
        '  (regex #"^/dev/fd/"))',
    ]

    # Writable paths (tmpdir, workdir in workspace mode, and user-configured extras).
    _append_block(lines, "(allow file-write*", _subpath_rules(policy.writable_paths))

    # Re-deny protected subpaths inside writable paths (.git/hooks, .git/config, ...) and block renaming parents (.git).
    non_session_ro = [
        p for p in policy.readonly_paths
        if policy.session_dir is None or not is_under(p, policy.session_dir)
    ]
    _append_block(lines, "(deny file-write*", _subpath_rules(non_session_ro))
    unlink_parents: list[Path] = []
    for path in non_session_ro:
        cur = path.parent
        while any(cur != w and w in cur.parents for w in policy.writable_paths):
            if cur not in unlink_parents:
                unlink_parents.append(cur)
            cur = cur.parent
    unlink_rules = [f"  (literal {_sbpl_quote(v)})" for p in unlink_parents for v in _path_variants(p)]
    _append_block(lines, "(deny file-write-unlink", unlink_rules)

    # Deny BOTH reading and writing sensitive host paths (~/.umivo, ~/.ssh, ~/.aws, Keychains, workdir/.env, ...).
    _append_block(lines, "(deny file-read* file-write*", _subpath_rules(policy.denied_read_paths))

    # Re-expose active session's transcript.json (RW + atomic temp rename) and log/outputs (RO).
    if policy.session_dir is not None:
        meta_literals = [
            f"  (literal {_sbpl_quote(v)})"
            for p in (policy.umivo_home, policy.umivo_home / "sessions", policy.session_dir)
            for v in _path_variants(p)
        ]
        _append_block(lines, "(allow file-read-metadata", list(dict.fromkeys(meta_literals)))

        tmp_suffix = r"/transcript\.json\.[^/]+$"
        tmp_regexes = [
            "  (regex " + _sbpl_regex("^" + _ere_escape(v) + tmp_suffix) + ")"
            for v in _path_variants(policy.session_dir)
        ]
        read_allow: list[str] = []
        if policy.transcript_path is not None:
            read_allow.extend(f"  (literal {_sbpl_quote(v)})" for v in _path_variants(policy.transcript_path))
        read_allow.extend(tmp_regexes)
        if policy.outputs_dir is not None:
            read_allow.extend(f"  (subpath {_sbpl_quote(v)})" for v in _path_variants(policy.outputs_dir))
        _append_block(lines, "(allow file-read*", read_allow)

        write_allow: list[str] = []
        if policy.transcript_path is not None:
            write_allow.extend(f"  (literal {_sbpl_quote(v)})" for v in _path_variants(policy.transcript_path))
        write_allow.extend(tmp_regexes)
        _append_block(lines, "(allow file-write*", write_allow)

        # Explicitly guard session siblings so no atomic rename or write can touch them.
        sibling_paths = [policy.session_dir / name for name in SESSION_READONLY_NAMES]
        _append_block(lines, "(deny file-write*", _subpath_rules(sibling_paths))

    # Allow connecting to the MCP bridge socket if configured (with /tmp + /private/tmp variants).
    if mcp_socket is not None:
        mcp_lits = [f"  (literal {_sbpl_quote(v)})" for v in _path_variants(mcp_socket)]
        _append_block(lines, "(allow file-read* file-write*", mcp_lits)

    # Network isolation: deny all direct egress; scope Unix sockets to sandbox dirs + MCP bridge (never Docker/SSH agent).
    lines.extend([
        "",
        ";; Network isolation: deny direct egress; allow only scoped Unix sockets and optional host proxy port.",
        "(deny network*)",
    ])
    unix_subpaths = _subpath_rules((policy.tmpdir, policy.workdir))
    _append_block(lines, "(allow network-bind", [f"  (local unix-socket {r.strip()})" for r in unix_subpaths])
    _append_block(lines, "(allow network-inbound", [f"  (local unix-socket {r.strip()})" for r in unix_subpaths])
    unix_out = [f"  (remote unix-socket {r.strip()})" for r in unix_subpaths]
    if mcp_socket is not None:
        unix_out.extend(f"  (remote unix-socket (literal {_sbpl_quote(v)}))" for v in _path_variants(mcp_socket))
    _append_block(lines, "(allow network-outbound", unix_out)
    if proxy_port is not None:
        lines.append(f'(allow network-outbound (remote tcp "localhost:{int(proxy_port)}"))')
    return "\n".join(lines) + "\n"


class SeatbeltBackend(SandboxBackend):
    """macOS Seatbelt isolation via /usr/bin/sandbox-exec (inline profile via -p, zero temp-file TOCTOU)."""

    name = "seatbelt"

    def available(self) -> tuple[bool, str]:
        if sys.platform != "darwin":
            return False, "requires macOS"
        if os.path.isfile(SANDBOX_EXEC) and os.access(SANDBOX_EXEC, os.X_OK):
            return True, SANDBOX_EXEC
        return False, f"{SANDBOX_EXEC} not found"

    def spawn(self, command: str, cwd: Path, env: dict[str, str], stdout_file: Any,
              policy: SandboxPolicy, *, proxy_endpoint: str | None = None,
              proxy_token: str | None = None, mcp_socket: Path | None = None) -> RunningCommand:
        ok, detail = self.available()
        if not ok:
            raise SandboxError(f"macOS Seatbelt sandbox unavailable: {detail}")
        proxy_port: int | None = None
        child_env = {**env, "TMPDIR": str(policy.tmpdir)}
        if proxy_endpoint and not proxy_endpoint.startswith("unix://"):
            parsed = urlsplit(proxy_endpoint)
            if parsed.port:
                proxy_port = int(parsed.port)
                apply_proxy_env(child_env, proxy_endpoint)

        profile = build_seatbelt_profile(policy, proxy_port=proxy_port, mcp_socket=mcp_socket)
        argv = [SANDBOX_EXEC, "-p", profile, find_shell(), "-lc", command]
        proc = subprocess.Popen(
            argv, cwd=str(cwd), stdout=stdout_file, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL, start_new_session=True, env=child_env,
        )
        return PosixProcess(proc)
