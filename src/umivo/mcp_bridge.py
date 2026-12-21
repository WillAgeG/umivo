"""Programmatic MCP bridge ("Code Mode") for Python scripts running inside Umivo bash turns.

Instead of spawning a fresh `umivo mcp call` subprocess per tool call (and fighting shell quoting on Windows),
scripts running under `$UMIVO_PYTHON` / `$env:UMIVO_PYTHON` can batch, filter, and chain multiple MCP calls in
one turn while reusing a single persistent HTTP keep-alive connection and cached `Mcp-Session-Id`:

    from umivo.mcp_bridge import call, call_many, connect, servers, tools

    # Quick calls (process-scoped connection pool, auto-closed on exit)
    meta = call("figma", "get_metadata", {"fileKey": "..."})

    # Context-managed proxy with attribute shortcut
    with connect("figma") as figma:
        meta = figma.get_metadata(fileKey="...")
        shot = figma.get_screenshot(fileKey="...", nodeId="1:2")

    # Concurrent calls on HTTP / sandbox-bridged MCP servers
    results = call_many("figma", [("get_metadata", {"fileKey": "a"}), ("get_metadata", {"fileKey": "b"})])

Works identically in normal mode, ACP sessions (`UMIVO_SESSION`), and sandboxed sessions (`UMIVO_MCP_BRIDGE`).
Standard library only.
"""
from __future__ import annotations

import atexit
import concurrent.futures
import contextlib
import json
import os
import threading
from pathlib import Path
from typing import Any, Sequence

from umivo import mcp, sandbox, session
from umivo.mcp import McpError

__all__ = ["McpError", "ServerProxy", "call", "call_many", "close", "close_all", "connect", "servers", "tools"]

_POOL_LOCK = threading.Lock()
_POOL: dict[str, Any] = {}


def _bridge_env() -> tuple[str, str] | None:
    endpoint = os.environ.get(sandbox.BRIDGE_ENV)
    if endpoint:
        return endpoint, os.environ.get(sandbox.TOKEN_ENV, "")
    return None


def _known_servers() -> dict[str, dict[str, Any]]:
    settings = session.read_settings()
    if os.environ.get("UMIVO_SESSION"):
        from umivo import acp_mcp
        return acp_mcp.servers(settings, Path(os.environ["UMIVO_SESSION"]))
    return mcp.servers(settings)


def _lookup_spec(server: str) -> dict[str, Any]:
    known = _known_servers()
    spec = known.get(server)
    if spec is None:
        hint = f"; there are: {', '.join(sorted(known))}." if known else "; none is set up (`umivo mcp add`)."
        raise McpError(f"No MCP server is called {server!r}{hint}")
    return spec


def _format_result(result: dict[str, Any], *, raw: bool, raise_on_error: bool, save_dir: Path | None) -> Any:
    if raw:
        return result
    text = mcp.result_text(result, save_dir=save_dir)
    if raise_on_error and result.get("isError"):
        raise McpError(text or "MCP tool returned isError=true")
    return text


def _bridged_call(endpoint: str, token: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
    try:
        reply = sandbox.bridge_call(endpoint, token, payload, timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        raise McpError(str(exc) or exc.__class__.__name__) from None
    if reply.get("error"):
        raise McpError(str(reply["error"]))
    return reply


def _pooled_client(server: str, *, timeout: float = mcp.TIMEOUT_S, use_cache: bool = True) -> Any:
    with _POOL_LOCK:
        client = _POOL.get(server)
        if client is not None:
            if hasattr(client, "timeout"):
                client.timeout = timeout
            transport = getattr(client, "transport", None)
            if transport is not None and hasattr(transport, "timeout"):
                transport.timeout = timeout
            return client
    spec = _lookup_spec(server)
    opened = mcp.open_client(server, spec, timeout=timeout, use_cache=use_cache)
    opened.__enter__()
    with _POOL_LOCK:
        existing = _POOL.get(server)
        if existing is not None:
            with contextlib.suppress(Exception):
                opened.__exit__(None, None, None)
            return existing
        _POOL[server] = opened
        return opened


def close(server: str | None = None) -> None:
    """Close one pooled MCP client, or all pooled clients when *server* is None."""
    if server is None:
        close_all()
        return
    with _POOL_LOCK:
        client = _POOL.pop(server, None)
    if client is not None:
        with contextlib.suppress(Exception):
            client.__exit__(None, None, None)


def close_all() -> None:
    """Close every pooled MCP client opened in this Python process."""
    with _POOL_LOCK:
        clients = list(_POOL.values())
        _POOL.clear()
    for client in clients:
        with contextlib.suppress(Exception):
            client.__exit__(None, None, None)


atexit.register(close_all)


def servers(*, timeout: float = 30.0) -> list[str]:
    """Return sorted names of configured MCP servers reachable in this environment."""
    bridge = _bridge_env()
    if bridge is not None:
        reply = _bridged_call(bridge[0], bridge[1], {"op": "list"}, timeout=timeout)
        return sorted(str(n) for n in (reply.get("servers") or []))
    return sorted(_known_servers())


def tools(server: str, tool: str | None = None, *, timeout: float = mcp.TIMEOUT_S,
          use_cache: bool = True) -> Any:
    """List a server's tools, or return the schema dict for one specific *tool*."""
    bridge = _bridge_env()
    if bridge is not None:
        reply = _bridged_call(bridge[0], bridge[1], {"op": "tools", "server": server, "timeout": timeout},
                              timeout=timeout)
        found = list(reply.get("tools") or [])
    else:
        spec = _lookup_spec(server)
        cached = mcp.cached_http_tools(server, spec) if (tool and use_cache) else None
        if cached is not None:
            found = cached
        else:
            client = _pooled_client(server, timeout=timeout, use_cache=use_cache)
            found = client.tools()
    if tool is None:
        return found
    match = next((t for t in found if t.get("name") == tool), None)
    if match is None:
        avail = ", ".join(str(t.get("name") or "") for t in found)
        raise McpError(f"{server} has no tool {tool!r}; it has: {avail}." if avail else f"{server} offers no tools.")
    return match


def call(server: str, tool: str, arguments: dict[str, Any] | None = None, *, raw: bool = False,
         raise_on_error: bool = True, timeout: float = mcp.TIMEOUT_S, save_dir: Path | None = None,
         use_cache: bool = True) -> Any:
    """Invoke *tool* on *server* reusing a pooled keep-alive connection. Returns text by default, or dict with raw=True."""
    args = dict(arguments or {})
    if not isinstance(args, dict):
        raise TypeError("arguments must be a mapping or None")
    bridge = _bridge_env()
    if bridge is not None:
        reply = _bridged_call(
            bridge[0], bridge[1],
            {"op": "call", "server": server, "tool": tool, "arguments": args, "timeout": timeout},
            timeout=timeout,
        )
        result = dict(reply.get("result") or {})
        return _format_result(result, raw=raw, raise_on_error=raise_on_error, save_dir=save_dir)

    try:
        client = _pooled_client(server, timeout=timeout, use_cache=use_cache)
        result = client.call(tool, args)
    except McpError as exc:
        # Tool-level JSON-RPC errors (McpErrorReply) leave the transport healthy; drop only on broken links.
        if not isinstance(exc, mcp.McpErrorReply):
            close(server)
        raise
    return _format_result(result, raw=raw, raise_on_error=raise_on_error, save_dir=save_dir)


def call_many(server: str, calls: Sequence[tuple[str, dict[str, Any] | None]], *, max_workers: int = 4,
              raw: bool = False, raise_on_error: bool = True, timeout: float = mcp.TIMEOUT_S,
              save_dir: Path | None = None, use_cache: bool = True) -> list[Any]:
    """Run multiple `(tool, arguments)` calls against *server* in order; parallelizes HTTP & bridged servers."""
    items = [(str(name), dict(args or {})) for name, args in calls]
    if not items:
        return []
    workers = max(1, min(int(max_workers or 1), len(items), 8))
    bridge = _bridge_env()
    if bridge is not None:
        if workers == 1:
            return [call(server, t, a, raw=raw, raise_on_error=raise_on_error, timeout=timeout,
                         save_dir=save_dir, use_cache=use_cache) for t, a in items]
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            futs = [pool.submit(call, server, t, a, raw=raw, raise_on_error=raise_on_error, timeout=timeout,
                                save_dir=save_dir, use_cache=use_cache) for t, a in items]
            return [f.result() for f in futs]

    spec = _lookup_spec(server)
    # Non-persistent stdio servers cannot safely multiplex concurrent calls on one process; run sequentially on one client.
    if not spec.get("url") and not spec.get("persistent"):
        with connect(server, timeout=timeout, use_cache=use_cache) as proxy:
            return [proxy.call(t, a, raw=raw, raise_on_error=raise_on_error, save_dir=save_dir) for t, a in items]

    if workers == 1 or len(items) == 1:
        with connect(server, timeout=timeout, use_cache=use_cache) as proxy:
            return [proxy.call(t, a, raw=raw, raise_on_error=raise_on_error, save_dir=save_dir) for t, a in items]

    # Warm session once so parallel HTTP workers share the cached Mcp-Session-Id without racing initialize().
    if spec.get("url") and use_cache:
        with mcp.open_client(server, spec, timeout=timeout, use_cache=True):
            pass

    def _run_one(tool_name: str, args: dict[str, Any]) -> Any:
        with mcp.open_client(server, spec, timeout=timeout, use_cache=use_cache) as client:
            res = client.call(tool_name, args)
        return _format_result(res, raw=raw, raise_on_error=raise_on_error, save_dir=save_dir)

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futs = [pool.submit(_run_one, t, a) for t, a in items]
        return [f.result() for f in futs]


class ServerProxy:
    """Context-managed MCP server handle keeping one transport open across many calls."""

    def __init__(self, server: str, *, timeout: float = mcp.TIMEOUT_S, use_cache: bool = True) -> None:
        self.server = server
        self.timeout = timeout
        self.use_cache = use_cache
        self._bridge = _bridge_env()
        self._client: Any = None
        self._spec: dict[str, Any] | None = None

    def __enter__(self) -> "ServerProxy":
        if self._bridge is None:
            self._spec = _lookup_spec(self.server)
            self._client = mcp.open_client(self.server, self._spec, timeout=self.timeout, use_cache=self.use_cache)
            self._client.__enter__()
        return self

    def __exit__(self, *exc: Any) -> None:
        client, self._client = self._client, None
        if client is not None:
            with contextlib.suppress(Exception):
                client.__exit__(*exc)

    def tools(self, tool: str | None = None) -> Any:
        if self._bridge is not None:
            return tools(self.server, tool, timeout=self.timeout, use_cache=self.use_cache)
        if tool and self.use_cache and self._spec is not None:
            cached = mcp.cached_http_tools(self.server, self._spec)
            if cached is not None:
                found = cached
            else:
                found = self._client.tools()
        else:
            found = self._client.tools()
        if tool is None:
            return found
        match = next((t for t in found if t.get("name") == tool), None)
        if match is None:
            avail = ", ".join(str(t.get("name") or "") for t in found)
            raise McpError(f"{self.server} has no tool {tool!r}; it has: {avail}." if avail
                           else f"{self.server} offers no tools.")
        return match

    def call(self, tool: str, arguments: dict[str, Any] | None = None, *, raw: bool = False,
             raise_on_error: bool = True, save_dir: Path | None = None) -> Any:
        args = dict(arguments or {})
        if self._bridge is not None:
            return call(self.server, tool, args, raw=raw, raise_on_error=raise_on_error,
                        timeout=self.timeout, save_dir=save_dir, use_cache=self.use_cache)
        if self._client is None:
            raise McpError("ServerProxy is not open; use `with connect(server) as client:`")
        res = self._client.call(tool, args)
        return _format_result(res, raw=raw, raise_on_error=raise_on_error, save_dir=save_dir)

    def __getattr__(self, tool_name: str) -> Any:
        if tool_name.startswith("_"):
            raise AttributeError(tool_name)

        def _invoke(arguments: dict[str, Any] | None = None, /, *, _raw: bool = False,
                    _raise_on_error: bool = True, _save_dir: Path | None = None, **kwargs: Any) -> Any:
            merged = dict(arguments or {})
            merged.update(kwargs)
            return self.call(tool_name, merged, raw=_raw, raise_on_error=_raise_on_error, save_dir=_save_dir)

        _invoke.__name__ = tool_name
        return _invoke


def connect(server: str, *, timeout: float = mcp.TIMEOUT_S, use_cache: bool = True) -> ServerProxy:
    """Open a reusable MCP proxy (`with connect('figma') as figma: figma.call(...)`)."""
    return ServerProxy(server, timeout=timeout, use_cache=use_cache)


if __name__ == "__main__":
    print(json.dumps({"servers": servers()}, ensure_ascii=False))
