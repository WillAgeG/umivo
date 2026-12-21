"""Host-side MCP broker for sandboxed bash commands.

Sandboxed commands cannot read ~/.umivo/config.json or host secrets, nor reach external networks directly. When MCP
servers are configured, the host starts an authenticated McpBridge on a private Unix socket (or loopback fallback) and
passes UMIVO_MCP_BRIDGE + UMIVO_MCP_TOKEN into the sandbox. `umivo mcp tools/call` routes through this bridge
so MCP keeps working without leaking host credentials into the sandbox.
"""
from __future__ import annotations

import json
import math
import secrets
import socket
import time
from pathlib import Path
from typing import Any, Callable

from umivo.sandbox.proxy import _LocalSocketServer, _ct_eq

BRIDGE_ENV = "UMIVO_MCP_BRIDGE"
TOKEN_ENV = "UMIVO_MCP_TOKEN"
_MAX_MSG_BYTES = 16 * 1024 * 1024


def _read_line(conn: socket.socket, timeout: float = 30.0) -> bytes:
    buf = bytearray()
    deadline = time.monotonic() + timeout
    while True:
        nl = buf.find(b"\n")
        if nl != -1:
            return bytes(buf[:nl])
        rem = deadline - time.monotonic()
        if rem <= 0:
            raise TimeoutError("MCP bridge read timed out")
        conn.settimeout(rem)
        chunk = conn.recv(65536)
        if not chunk:
            return bytes(buf)
        buf.extend(chunk)
        if len(buf) > _MAX_MSG_BYTES:
            raise ValueError("MCP bridge message exceeded maximum size")


def bridge_call(endpoint: str, token: str, payload: dict[str, Any], timeout: float = 120.0) -> dict[str, Any]:
    """Send one authenticated request to *endpoint* (unix://path or tcp://host:port) and return the JSON reply."""
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout must be a positive finite number")
    if endpoint.startswith("unix://"):
        family = socket.AF_UNIX
        target: Any = endpoint[len("unix://"):]
    elif endpoint.startswith("tcp://"):
        host, sep, port_str = endpoint[len("tcp://"):].rpartition(":")
        if not sep or not port_str.isascii() or not port_str.isdigit():
            raise ValueError(f"invalid TCP MCP bridge endpoint: {endpoint}")
        family = socket.AF_INET
        target = (host, int(port_str))
    else:
        raise ValueError(f"unsupported MCP bridge endpoint: {endpoint}")

    with socket.socket(family, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        sock.connect(target)
        body = json.dumps({**payload, "token": token}, ensure_ascii=False) + "\n"
        sock.sendall(body.encode("utf-8"))
        try:
            sock.shutdown(socket.SHUT_WR)
        except OSError:
            pass
        raw = _read_line(sock, timeout=timeout).decode("utf-8", "replace").strip()
    if not raw:
        raise RuntimeError("MCP sandbox bridge closed without answering")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise RuntimeError("MCP sandbox bridge returned an invalid response")
    return data


class McpBridge(_LocalSocketServer):
    """Host-side authenticated socket server executing configured MCP calls outside the sandbox."""

    def __init__(self, *, unix_path: Path | None = None,
                 servers_loader: Callable[[], dict[str, dict[str, Any]]] | None = None,
                 client_opener: Callable[[str, dict[str, Any], float], Any] | None = None) -> None:
        self.token = secrets.token_hex(16)
        self._servers_loader = servers_loader
        self._client_opener = client_opener
        super().__init__(
            unix_path=unix_path, short_prefix="fh-mcp-", thread_name="umivo-mcp-bridge",
            backlog=16, max_workers=16, tcp_scheme="tcp",
        )

    def _load_servers(self) -> dict[str, dict[str, Any]]:
        if self._servers_loader is not None:
            return self._servers_loader()
        from umivo import mcp, session
        return mcp.servers(session.load_settings())

    def _open_client(self, name: str, spec: dict[str, Any], timeout: float) -> Any:
        if self._client_opener is not None:
            return self._client_opener(name, spec, timeout)
        from umivo import mcp
        return mcp.open_client(name, spec, timeout=timeout, autologin=False)

    def _handle_conn(self, conn: socket.socket) -> None:
        with conn:
            try:
                raw = _read_line(conn, timeout=30.0).decode("utf-8", "replace").strip()
                req = json.loads(raw or "{}")
                if not isinstance(req, dict):
                    reply: dict[str, Any] = {"error": "invalid request"}
                elif not _ct_eq(str(req.get("token") or ""), self.token):
                    reply = {"error": "unauthorized"}
                else:
                    reply = self._dispatch(req)
            except Exception as exc:  # noqa: BLE001
                reply = {"error": str(exc) or exc.__class__.__name__}
            try:
                conn.sendall((json.dumps(reply, ensure_ascii=False) + "\n").encode("utf-8"))
            except OSError:
                pass

    def _dispatch(self, req: dict[str, Any]) -> dict[str, Any]:
        op = str(req.get("op") or "")
        if op not in ("list", "tools", "call"):
            return {"error": f"unknown op {op!r}"}
        known = self._load_servers()
        if op == "list":
            return {"servers": sorted(known)}
        server = str(req.get("server") or "")
        spec = known.get(server)
        if spec is None:
            hint = f"; there are: {', '.join(known)}." if known else "; none is set up."
            return {"error": f"No MCP server is called {server!r}{hint}", "code": "not_found"}
        if op == "call" and not isinstance(req.get("arguments"), dict):
            return {"error": "arguments must be a JSON object"}
        raw_timeout = float(req.get("timeout") or 120.0)
        timeout = 120.0 if not math.isfinite(raw_timeout) else max(1.0, min(raw_timeout, 600.0))
        with self._open_client(server, spec, timeout) as client:
            if op == "tools":
                return {"tools": client.tools()}
            return {"result": client.call(str(req.get("tool") or ""), req["arguments"])}
