"""MCP servers, reached from the command line: `umivo mcp tools <server>`, `umivo mcp call <server> <tool>`.

Umivo gives the model one tool, bash, and that does not change here. A session whose person has set up MCP
servers is told their names and these two commands in its first message; the model lists a server's tools when it
wants them and calls one like any other command. No tool schema is in the context until the model asks for it.

Servers are named under "mcp_servers" in ~/.umivo/config.json:

    {"mcp_servers": {"files": {"command": "npx", "args": ["-y", "some-mcp-server"], "env": {"TOKEN": "${MY_TOKEN}"}},
                     "docs":  {"url": "https://example.com/mcp", "headers": {"Authorization": "Bearer ${DOCS_TOKEN}"}}}}

A server with "command" is started for each call and spoken to over its standard input and output; one with "url" is
spoken to over HTTP (the streamable HTTP transport: a POST per message, answered as JSON or as an event stream).
`${NAME}` in env and headers is taken from the environment, so no secret has to be in the file. A repository cannot
add servers: like every setting, they are the person's own.

Standard library only. This client asks for tools and nothing else: a server's own requests (sampling, roots,
elicitation) are answered "not supported".
"""
from __future__ import annotations

import contextlib
import hashlib
import http.client
import json
import os
import queue
import re
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from pathlib import Path
from typing import Any

from umivo import __version__, mcp_oauth
from umivo.runtime import auth, osutil

PROTOCOL = "2025-06-18"
TIMEOUT_S = 120.0
DAEMON_IDLE_S = 300.0
HTTP_SESSION_TTL_S = 1500.0     # 25m sliding TTL for cached HTTP Mcp-Session-Id
HTTP_TOOLS_TTL_S = 300.0        # 5m TTL for cached HTTP tools/list schemas
_SAFE_EXT = re.compile(r"^[a-z0-9]{1,10}$")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib would re-send the configured headers to whatever address a redirect names; a redirect is an error."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def _http_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(_NoRedirect, urllib.request.HTTPSHandler(context=auth.ssl_context()))


class McpError(Exception):
    """What went wrong with a server, in words for whoever ran the command."""

    def __init__(self, message: str, status: int | None = None, challenge: str = "") -> None:
        super().__init__(message)
        self.status = status                         # the HTTP status, when that is what went wrong
        self.challenge = challenge                   # a 401's WWW-Authenticate header


class McpErrorReply(McpError):
    """The server answered a request with an error (an unknown tool, bad arguments): it is still there to ask."""


class _ReceiveTimeout(McpError):
    def __init__(self, timeout: float, detail: str):
        super().__init__(f"no answer from the server in {timeout:g} seconds" + detail)
        self.detail = detail


def expand(value: Any) -> str:
    """`${NAME}` from the environment; a name that is not set becomes nothing."""
    return re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", lambda m: os.environ.get(m.group(1), ""), str(value))


def servers(settings: dict[str, Any]) -> dict[str, dict[str, Any]]:
    found = settings.get("mcp_servers")
    return {str(k): v for k, v in found.items() if isinstance(v, dict) and (v.get("command") or v.get("url"))} \
        if isinstance(found, dict) else {}


def describe(spec: dict[str, Any]) -> str:
    if spec.get("url"):
        return str(spec["url"])
    return " ".join([str(spec["command"]), *map(str, spec.get("args") or [])])


# ---- transports --------------------------------------------------------------------------------------------------- #
class Stdio:
    """A server started as a process: one JSON message per line, in and out."""

    def __init__(self, spec: dict[str, Any]) -> None:
        value = str if spec.get("_literal") else expand
        extra = {str(k): value(v) for k, v in (spec.get("env") or {}).items()}
        env = osutil.prepare_shell_env({**os.environ, **extra})
        argv = [osutil.resolve_executable(str(spec["command"])), *map(str, spec.get("args") or [])]
        self.job = osutil.create_process_job()
        try:
            self.proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                         env=env, cwd=spec.get("cwd") or None, **osutil.popen_group_kwargs())
        except OSError as exc:
            osutil.close_process_job(self.job)
            self.job = None
            raise McpError(f"could not start `{' '.join(argv)}` ({exc.strerror or exc})") from None
        osutil.assign_process_job(self.job, self.proc)
        self.inbox: queue.Queue[Any] = queue.Queue()
        self.errors: deque[str] = deque(maxlen=40)
        self._broken = False
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=self._drain, daemon=True).start()

    def _read(self) -> None:
        assert self.proc.stdout is not None
        try:
            for raw in self.proc.stdout:
                line = raw.decode("utf-8", "replace").strip()
                if not line:
                    continue
                try:
                    message = json.loads(line)
                    if isinstance(message, dict):
                        self.inbox.put(message)
                    else:
                        self.errors.append(line)
                # Something else on stdout is not a message; neither is JSON nested past the parser's recursion limit.
                except (ValueError, RecursionError):
                    self.errors.append(line)
        except OSError:
            pass
        finally:
            self._broken = True
            self.inbox.put(None)

    def _drain(self) -> None:
        assert self.proc.stderr is not None
        for raw in self.proc.stderr:
            self.errors.append(raw.decode("utf-8", "replace").rstrip())

    def said(self) -> str:
        tail = "\n".join(self.errors).strip()
        return f"; it said:\n{tail[-2000:]}" if tail else ""

    def alive(self) -> bool:
        return self.proc.poll() is None and not self._broken

    def send(self, message: dict[str, Any]) -> None:
        assert self.proc.stdin is not None
        try:
            self.proc.stdin.write((json.dumps(message) + "\n").encode("utf-8"))
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError):
            self._broken = True
            raise McpError("the server stopped" + self.said()) from None

    def receive(self, timeout: float) -> dict[str, Any]:
        try:
            message = self.inbox.get(timeout=timeout)
        except queue.Empty:
            raise _ReceiveTimeout(timeout, self.said()) from None
        if message is None:
            self.inbox.put(None)
            try:
                self.proc.wait(min(timeout, 0.1))
            except subprocess.TimeoutExpired:
                raise McpError("the server closed its output before replying" + self.said()) from None
            raise McpError(f"the server stopped (exit status {self.proc.returncode})" + self.said())
        return message

    def close(self) -> None:
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
            self.proc.wait(3)
        except (OSError, subprocess.TimeoutExpired):
            osutil.kill_process_tree(self.proc, self.job)
            try:
                self.proc.wait(2)
            except (OSError, subprocess.TimeoutExpired):
                pass
        finally:
            osutil.close_process_job(self.job)
            self.job = None


class Http:
    """A server at a URL: each message is a POST; its answer is one JSON message, or an event stream of them."""

    def __init__(self, spec: dict[str, Any], name: str | None = None, *, autologin: bool = True) -> None:
        self.url = str(spec["url"])
        self.autologin = autologin
        self.name, self.spec = name, spec
        value = str if spec.get("_literal") else expand
        self.headers = {str(k): value(v) for k, v in (spec.get("headers") or {}).items()}
        # A header of the person's own wins; otherwise the token from `umivo mcp login` is used and renewed.
        self.oauth = bool(name) and not any(k.lower() == "authorization" for k in self.headers)
        self.sent: str | None = None                 # the OAuth token the last message went with
        self.session: str | None = None
        self.version: str | None = None
        self.inbox: deque[dict[str, Any]] = deque()
        self.timeout = TIMEOUT_S
        self._conn: http.client.HTTPConnection | None = None
        self._conn_key: tuple[str, str, int] | None = None
        self._ssl_ctx: ssl.SSLContext | None = None

    def send(self, message: dict[str, Any]) -> None:
        try:
            return self._post(message)
        except McpError as exc:
            if exc.status != 401 or not self.oauth:
                raise
            # No sign-in yet, or the token is refused: use another call's new token, renew it, or sign in (the
            # browser opens, and the link is printed for a terminal without one). Then the message goes once more.
            is_cloud = os.environ.get("UMIVO_WEB_CLOUD") == "1"
            ask = (self.autologin and not is_cloud and exc.challenge.lstrip().lower().startswith("bearer")
                   and os.environ.get("UMIVO_MCP_AUTOLOGIN") != "0")
            try:
                token = mcp_oauth.renew(str(self.name), self.url, self.spec, self.sent, exc.challenge,
                                        lambda text: print(text, file=sys.stderr, flush=True), signin=ask)
            except mcp_oauth.OAuthError as oauth_exc:
                raise McpError(f"{exc}\nSigning in failed: {oauth_exc}", 401) from None
            if token:
                return self._post(message)
            if is_cloud:
                raise McpError(
                    f"{exc}\nThe server asks for OAuth sign-in; browser loopback OAuth is not available in cloud "
                    f"web sessions (configure an Authorization header in Settings → MCP, or use Umivo Desktop / "
                    f"run `umivo mcp login {self.name}` locally).",
                    401,
                ) from None
            raise McpError(
                f"{exc}\nThe server asks for a sign-in; open Settings → MCP (/mcp) to sign in or "
                f"run `umivo mcp login {self.name}`.",
                401,
            ) from None

    def _needs_proxy(self, scheme: str, host: str) -> bool:
        proxies = urllib.request.getproxies()
        if not proxies:
            return False
        if not (proxies.get(scheme) or proxies.get("all")):
            return False
        return not urllib.request.proxy_bypass(host)

    def _close_conn(self) -> None:
        conn, self._conn, self._conn_key = self._conn, None, None
        if conn is not None:
            with contextlib.suppress(OSError, http.client.HTTPException):
                conn.close()

    def _open_conn(self, scheme: str, host: str, port: int) -> tuple[http.client.HTTPConnection, bool]:
        key = (scheme, host, port)
        if self._conn is not None and self._conn_key == key and self._conn.sock is not None:
            self._conn.timeout = self.timeout
            return self._conn, True
        self._close_conn()
        if scheme == "https":
            if self._ssl_ctx is None:
                self._ssl_ctx = auth.ssl_context()
            conn: http.client.HTTPConnection = http.client.HTTPSConnection(
                host, port, timeout=self.timeout, context=self._ssl_ctx,
            )
        else:
            conn = http.client.HTTPConnection(host, port, timeout=self.timeout)
        self._conn = conn
        self._conn_key = key
        return conn, False

    def _consume_response(self, resp: Any, message: dict[str, Any]) -> bool:
        """Consume JSON or SSE body from *resp*. Returns True if the underlying connection was cleanly drained."""
        self.session = resp.headers.get("Mcp-Session-Id") or self.session
        kind = (resp.headers.get("Content-Type") or "").split(";")[0].strip()
        if kind == "text/event-stream":
            data: list[str] = []
            wanted = message.get("id") if "method" in message else None
            broke_early = False
            while True:
                raw = resp.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", "replace").rstrip("\r\n")
                if line.startswith("data:"):
                    data.append(line[5:].lstrip())
                elif not line and data:
                    self._take("\n".join(data))
                    data = []
                    if wanted is not None and any(m.get("id") == wanted and "method" not in m
                                                  and ("result" in m or "error" in m) for m in self.inbox):
                        broke_early = True
                        break
            if data:
                self._take("\n".join(data))
            return not broke_early
        body = resp.read()
        if body.strip():
            self._take(body.decode("utf-8", "replace"))
        return True

    def _post_keepalive(self, parsed: urllib.parse.SplitResult, payload: bytes, headers: dict[str, str],
                        message: dict[str, Any]) -> None:
        scheme = parsed.scheme.lower()
        host = parsed.hostname or ""
        port = parsed.port or (443 if scheme == "https" else 80)
        target = parsed.path or "/"
        if parsed.query:
            target = f"{target}?{parsed.query}"
        req_headers = {"Connection": "keep-alive", **headers}

        for attempt in range(2):
            conn, reused = self._open_conn(scheme, host, port)
            try:
                conn.request("POST", target, body=payload, headers=req_headers)
                if conn.sock is not None:
                    with contextlib.suppress(OSError):
                        conn.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                resp = conn.getresponse()
            except (http.client.RemoteDisconnected, http.client.CannotSendRequest, http.client.BadStatusLine,
                    BrokenPipeError, ConnectionResetError, ssl.SSLZeroReturnError) as exc:
                self._close_conn()
                if reused and attempt == 0:
                    continue
                if isinstance(exc, http.client.HTTPException):
                    raise McpError(f"could not read the answer from {self.url} ({exc or exc.__class__.__name__})") from None
                raise McpError(f"could not reach {self.url} ({exc})") from None
            except (TimeoutError, OSError) as exc:
                self._close_conn()
                raise McpError(f"could not reach {self.url} ({exc})") from None
            except http.client.HTTPException as exc:
                self._close_conn()
                raise McpError(f"could not read the answer from {self.url} ({exc or exc.__class__.__name__})") from None

            try:
                status = resp.status
                if status in (301, 302, 303, 307, 308):
                    where = resp.headers.get("Location") or "another address"
                    self._close_conn()
                    raise McpError(f"the server redirected (HTTP {status}) to {where}; redirects are not followed, "
                                   "because the configured headers are for this address only. Set the server's "
                                   "url to that address", status) from None
                if status >= 400:
                    detail = resp.read().decode("utf-8", "replace")[:500].strip()
                    challenge = resp.headers.get("WWW-Authenticate") or ""
                    if resp.will_close:
                        self._close_conn()
                    raise McpError(f"the server answered HTTP {status}" + (f": {detail}" if detail else ""),
                                   status, challenge) from None
                drained = self._consume_response(resp, message)
                if not drained or resp.will_close:
                    self._close_conn()
                return
            except McpError:
                raise
            except (http.client.HTTPException, ValueError) as exc:
                self._close_conn()
                raise McpError(f"could not read the answer from {self.url} ({exc or exc.__class__.__name__})") from None
            except (TimeoutError, OSError) as exc:
                self._close_conn()
                raise McpError(f"could not reach {self.url} ({exc})") from None

    def _post(self, message: dict[str, Any]) -> None:
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                   "User-Agent": f"umivo/{__version__}", **self.headers}
        self.sent = None
        if self.oauth:
            self.sent = mcp_oauth.access_token(str(self.name), self.url, self.spec)
            if self.sent:
                headers["Authorization"] = f"Bearer {self.sent}"
        if self.session:
            headers["Mcp-Session-Id"] = self.session
        if self.version:
            headers["Mcp-Protocol-Version"] = self.version
        payload = json.dumps(message).encode("utf-8")
        parsed = urllib.parse.urlsplit(self.url)
        if parsed.scheme.lower() in ("http", "https") and parsed.hostname and not self._needs_proxy(parsed.scheme.lower(), parsed.hostname):
            self._post_keepalive(parsed, payload, headers, message)
            return
        req = urllib.request.Request(self.url, data=payload, headers=headers, method="POST")
        try:
            with _http_opener().open(req, timeout=self.timeout) as resp:
                self._consume_response(resp, message)
        except urllib.error.HTTPError as exc:
            if exc.code in (301, 302, 303, 307, 308):
                where = exc.headers.get("Location") or "another address"
                raise McpError(f"the server redirected (HTTP {exc.code}) to {where}; redirects are not followed, "
                               "because the configured headers are for this address only. Set the server's "
                               "url to that address", exc.code) from None
            detail = exc.read().decode("utf-8", "replace")[:500].strip()
            raise McpError(f"the server answered HTTP {exc.code}" + (f": {detail}" if detail else ""),
                           exc.code, exc.headers.get("WWW-Authenticate") or "") from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise McpError(f"could not reach {self.url} ({getattr(exc, 'reason', exc)})") from None
        except http.client.HTTPException as exc:
            raise McpError(f"could not read the answer from {self.url} ({exc or exc.__class__.__name__})") from None

    def _take(self, text: str) -> None:
        try:
            parsed = json.loads(text)
        except (ValueError, RecursionError):         # unreadable, or nested past the parser's recursion limit
            return
        self.inbox.extend(m for m in (parsed if isinstance(parsed, list) else [parsed]) if isinstance(m, dict))

    def receive(self, timeout: float) -> dict[str, Any]:
        if not self.inbox:
            raise McpError("the server's answer did not hold the reply that was asked for")
        return self.inbox.popleft()

    def close(self) -> None:
        self._close_conn()


# ---- HTTP session & tools cache ----------------------------------------------------------------------------------- #
def _http_cache_enabled() -> bool:
    return os.environ.get("UMIVO_MCP_NO_CACHE") != "1"


def _http_cache_short(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", name)[:20] or "server"


def _http_cache_path(name: str, spec: dict[str, Any]) -> Path:
    value = str if spec.get("_literal") else expand
    headers_expanded = sorted((str(k).lower(), value(v)) for k, v in (spec.get("headers") or {}).items())
    sig = hashlib.sha256(json.dumps({
        "name": name,
        "url": str(spec.get("url") or ""),
        "headers": headers_expanded,
    }, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]
    root = auth.home() / "mcp"
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    return root / f"http-{_http_cache_short(name)}-{sig}.json"


def _load_http_cache(path: Path) -> dict[str, Any]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_http_cache(path: Path, data: dict[str, Any]) -> None:
    try:
        osutil.atomic_write_text(path, json.dumps(data, ensure_ascii=False), private=True)
    except OSError:
        pass


def forget_http_cache(name: str) -> None:
    """Remove cached HTTP MCP session/tools files for *name* (on logout, login, or server removal)."""
    root = auth.home() / "mcp"
    if not root.is_dir():
        return
    prefix = f"http-{_http_cache_short(name)}-"
    for path in root.glob(f"{prefix}*.json"):
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


def cached_http_tools(name: str, spec: dict[str, Any]) -> list[dict[str, Any]] | None:
    """Return fresh cached tools/list for an HTTP MCP server (within HTTP_TOOLS_TTL_S), else None."""
    if not spec.get("url") or "_acp_socket" in spec or not _http_cache_enabled():
        return None
    url = str(spec.get("url") or "")
    # Never bypass an imminent/expired OAuth token refresh via the tools cache.
    if not any(str(k).lower() == "authorization" for k in (spec.get("headers") or {})):
        oauth_entry = mcp_oauth.entry(name, url)
        if oauth_entry is not None:
            exp = oauth_entry.get("expires_at")
            if isinstance(exp, (int, float)) and float(exp) <= time.time() + 60.0:
                return None
    entry = _load_http_cache(_http_cache_path(name, spec))
    tools = entry.get("tools")
    updated = entry.get("tools_updated_at")
    if (
        isinstance(tools, list)
        and isinstance(updated, (int, float))
        and entry.get("url") == url
        and (time.time() - float(updated)) < HTTP_TOOLS_TTL_S
    ):
        return list(tools)
    return None


def _is_session_expired_error(exc: McpError) -> bool:
    if exc.status in (400, 404, 410):
        return True
    if isinstance(exc, McpErrorReply):
        msg = str(exc).lower()
        return any(tok in msg for tok in (
            "session", "not initialized", "uninitialized", "must initialize", "invalid mcp-session-id",
        ))
    return False


# ---- client ------------------------------------------------------------------------------------------------------- #
class Client:
    _use_cache: bool = False
    _cache_path: Path | None = None
    _resumed_session: bool = False

    def __init__(self, name: str, spec: dict[str, Any], timeout: float = TIMEOUT_S, *,
                 autologin: bool = True, use_cache: bool = True) -> None:
        self.name, self.spec, self.timeout, self.n = name, spec, timeout, 0
        self.transport: Any = Http(spec, name, autologin=autologin) if spec.get("url") else Stdio(spec)
        if isinstance(self.transport, Http):
            self.transport.timeout = timeout
        self._use_cache = bool(use_cache and spec.get("url") and _http_cache_enabled())
        self._cache_path: Path | None = _http_cache_path(name, spec) if self._use_cache else None
        self._resumed_session = False

    def _persist_session(self) -> None:
        if self._cache_path is None or not isinstance(self.transport, Http) or not self.transport.session:
            return
        entry = _load_http_cache(self._cache_path)
        entry["url"] = self.transport.url
        entry["session_id"] = self.transport.session
        entry["protocol_version"] = self.transport.version or PROTOCOL
        entry["updated_at"] = time.time()
        _save_http_cache(self._cache_path, entry)

    def _invalidate_session_cache(self) -> None:
        if self._cache_path is None:
            return
        entry = _load_http_cache(self._cache_path)
        for k in ("session_id", "protocol_version", "updated_at"):
            entry.pop(k, None)
        if entry:
            _save_http_cache(self._cache_path, entry)
        else:
            try:
                self._cache_path.unlink(missing_ok=True)
            except OSError:
                pass

    def _handshake(self) -> None:
        hello = self._request_once("initialize", {"protocolVersion": PROTOCOL, "capabilities": {},
                                                  "clientInfo": {"name": "umivo", "version": __version__}})
        if isinstance(self.transport, Http):
            self.transport.version = str(hello.get("protocolVersion") or PROTOCOL)
        self.transport.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self._persist_session()

    def __enter__(self) -> "Client":
        if self._cache_path is not None and isinstance(self.transport, Http):
            entry = _load_http_cache(self._cache_path)
            sid = entry.get("session_id")
            updated = entry.get("updated_at")
            if (
                isinstance(sid, str) and sid
                and isinstance(updated, (int, float))
                and entry.get("url") == self.transport.url
                and (time.time() - float(updated)) < HTTP_SESSION_TTL_S
            ):
                self.transport.session = sid
                self.transport.version = str(entry.get("protocol_version") or PROTOCOL)
                self._resumed_session = True
                return self
        try:
            self._handshake()
        except BaseException:
            self.transport.close()
            raise
        return self

    def __exit__(self, *exc: Any) -> None:
        self.transport.close()

    def _request_once(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        self.n += 1
        wanted = self.n
        deadline = time.monotonic() + self.timeout
        self.transport.send({"jsonrpc": "2.0", "id": wanted, "method": method,
                             **({"params": params} if params else {})})
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise McpError(f"no answer from the server in {self.timeout:g} seconds")
            try:
                message = self.transport.receive(remaining)
            except _ReceiveTimeout as exc:
                # Show the full RPC budget even if earlier notifications consumed some of it.
                raise _ReceiveTimeout(self.timeout, exc.detail) from None
            if "method" in message:                  # the server's own request or notification, not our answer
                if "id" in message:
                    reply = ({"result": {}} if message["method"] == "ping" else
                             {"error": {"code": -32601, "message": "not supported by this client"}})
                    self.transport.send({"jsonrpc": "2.0", "id": message["id"], **reply})
                continue
            if message.get("id") != wanted:
                continue
            if message.get("error"):
                err = message["error"]
                raise McpErrorReply(str(err.get("message") if isinstance(err, dict) else err))
            result = message.get("result")
            return result if isinstance(result, dict) else {}

    def request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            result = self._request_once(method, params)
        except McpError as exc:
            if self._resumed_session and method != "initialize" and _is_session_expired_error(exc):
                self._resumed_session = False
                if isinstance(self.transport, Http):
                    self.transport.session = None
                    self.transport.version = None
                    self.transport.inbox.clear()
                self._invalidate_session_cache()
                self._handshake()
                result = self._request_once(method, params)
            else:
                raise
        self._persist_session()
        return result

    def tools(self) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        cursor = None
        cursors: set[str] = set()
        for _ in range(50):                          # pages; no real server has this many
            page = self.request("tools/list", {"cursor": cursor} if cursor else None)
            found += [t for t in page.get("tools") or [] if isinstance(t, dict) and t.get("name")]
            cursor = page.get("nextCursor")
            if not cursor:
                break
            if not isinstance(cursor, str) or cursor in cursors:
                raise McpError("the server returned an invalid or repeated tools/list cursor")
            cursors.add(cursor)
        else:
            raise McpError("the server's tool list exceeded 50 pages; the list is incomplete")
        if self._cache_path is not None and isinstance(self.transport, Http):
            entry = _load_http_cache(self._cache_path)
            entry["url"] = self.transport.url
            entry["tools"] = found
            entry["tools_updated_at"] = time.time()
            _save_http_cache(self._cache_path, entry)
        return found

    def call(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        return self.request("tools/call", {"name": tool, "arguments": arguments})


def _socket_path(name: str, spec: dict[str, Any]) -> Path:
    """Stable Unix socket path for a persistent stdio server (changes when its command, args or env change)."""
    sig = hashlib.sha256(json.dumps({
        "command": spec.get("command"), "args": spec.get("args") or [],
        "cwd": spec.get("cwd"), "env": {str(k): expand(v) for k, v in sorted((spec.get("env") or {}).items())},
    }, sort_keys=True).encode("utf-8")).hexdigest()[:12]
    root = auth.home() / "mcp"
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    # Unix socket paths are limited (~104 bytes on macOS), so keep the basename short.
    short = re.sub(r"[^A-Za-z0-9_.-]", "_", name)[:20]
    path = root / f"{short}-{sig}.sock"
    if len(os.fsencode(path)) > 96:
        path = Path(tempfile.gettempdir()) / f"fh-mcp-{os.getuid() if hasattr(os, 'getuid') else 0}-{sig}.sock"
    return path


def _sock_call(sock_path: Path, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
    if isinstance(timeout, bool) or not (0 < timeout < float("inf")):
        raise McpError("timeout must be a positive finite number")
    body = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
    buf = bytearray()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        try:
            s.connect(str(sock_path))
            s.sendall(body)
            s.shutdown(socket.SHUT_WR)
            while chunk := s.recv(65536):
                buf.extend(chunk)
        except TimeoutError:
            raise McpError(f"no answer from the server in {timeout:g} seconds") from None
        except OSError as exc:
            raise McpError(f"the persistent MCP proxy could not be reached ({exc.strerror or exc})") from None
    raw = buf.decode("utf-8", "replace").strip()
    if not raw:
        raise McpError("the persistent MCP proxy closed without answering")
    try:
        data = json.loads(raw)
    except ValueError:
        raise McpError("the persistent MCP proxy returned an invalid reply") from None
    if not isinstance(data, dict):
        raise McpError("the persistent MCP proxy returned an invalid reply")
    if data.get("error"):
        raise McpError(str(data["error"]))
    return data


def serve_daemon(name: str, spec: dict[str, Any], idle_s: float = DAEMON_IDLE_S) -> int:
    """Keep one stdio MCP server alive behind a 0600 Unix domain socket until it exits or goes idle."""
    if not hasattr(socket, "AF_UNIX") or spec.get("url"):
        return 1
    sock_path = _socket_path(name, spec)
    # Release the endpoint before waiting for the child to shut down, including after idle EOF.
    with contextlib.ExitStack() as child, contextlib.ExitStack() as endpoint:
        # A slow tool can hold up a ping. Only the daemon which owns the endpoint may unlink it.
        try:
            endpoint.enter_context(osutil.file_lock(sock_path.with_suffix(".lock"), blocking=False))
        except BlockingIOError:
            return 0
        sock_path.unlink(missing_ok=True)             # a stale socket left behind by a stopped daemon
        srv = endpoint.enter_context(socket.socket(socket.AF_UNIX, socket.SOCK_STREAM))
        old_umask = os.umask(0o177)
        try:
            srv.bind(str(sock_path))
            endpoint.callback(sock_path.unlink, missing_ok=True)
            os.chmod(sock_path, 0o600)
        finally:
            os.umask(old_umask)
        srv.listen(16)
        srv.settimeout(1.0)
        last_active = time.monotonic()
        client = child.enter_context(Client(name, spec))
        while time.monotonic() - last_active < idle_s and client.transport.alive():
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                continue
            with conn:
                conn.settimeout(TIMEOUT_S)
                stop = False
                try:
                    buf = bytearray()
                    while not buf.endswith(b"\n"):
                        chunk = conn.recv(65536)
                        if not chunk:
                            break
                        buf.extend(chunk)
                    req = json.loads(buf or b"{}")
                    op = req.get("op")
                    req_timeout = req.get("timeout")
                    client.timeout = (float(req_timeout)
                                      if isinstance(req_timeout, (int, float))
                                      and not isinstance(req_timeout, bool)
                                      and 0 < req_timeout < float("inf")
                                      else TIMEOUT_S)
                    if op == "stop":
                        stop, reply = True, {"ok": True}
                    elif op == "ping":
                        reply = {"ok": True} if client.transport.alive() else {"error": "the server stopped"}
                    elif op == "tools":
                        reply = {"tools": client.tools()}
                    elif op == "call":
                        reply = {"result": client.call(str(req.get("tool") or ""),
                                                       dict(req.get("arguments") or {}))}
                    else:
                        reply = {"error": f"unknown op {op!r}"}
                except Exception as exc:  # noqa: BLE001
                    reply = {"error": str(exc) or exc.__class__.__name__}
                done = stop or not client.transport.alive()
                if done:
                    # Release the socket and its lock before answering. The next call can start a new daemon
                    # while this one is still closing the child's pipes. Never replay the failed call itself.
                    endpoint.close()
                try:
                    conn.sendall((json.dumps(reply, ensure_ascii=False) + "\n").encode("utf-8"))
                except OSError:
                    pass
                if done:
                    break
            last_active = time.monotonic()
    return 0


class PersistentClient:
    """Talks to a persistent stdio MCP daemon (starting it on demand); same interface as Client."""

    def __init__(self, name: str, spec: dict[str, Any], timeout: float = TIMEOUT_S) -> None:
        self.name, self.spec, self.timeout = name, spec, timeout
        self.sock = _socket_path(name, spec)

    def _ensure(self) -> None:
        if self.sock.exists():
            try:
                _sock_call(self.sock, {"op": "ping"}, timeout=min(2.0, self.timeout))
                return
            except (OSError, McpError, ValueError):
                pass  # a new daemon may take over only if the current one releases its lock
        # The desktop app's bundled CLI is a frozen binary that takes Umivo's arguments, not Python's -m.
        prefix = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, "-m", "umivo"]
        env = os.environ.copy()
        osutil.add_source_checkout(env)
        daemon = subprocess.Popen([*prefix, "mcp", "_daemon", self.name], env=env,
                                  stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                  **osutil.detached_popen_kwargs())
        deadline = time.monotonic() + min(15.0, self.timeout)
        while (remaining := deadline - time.monotonic()) > 0:
            if self.sock.exists():
                try:
                    _sock_call(self.sock, {"op": "ping"}, timeout=min(2.0, remaining))
                    return
                except (OSError, McpError, ValueError):
                    pass
            # Exit 0 can mean a concurrent starter owns the lock and is still binding.
            code = daemon.poll()
            if code:
                raise McpError(f"the persistent MCP server exited during startup (exit {code})")
            time.sleep(0.05)
        raise McpError("the persistent server did not start in time")

    def __enter__(self) -> "PersistentClient":
        self._ensure()
        return self

    def __exit__(self, *exc: Any) -> None:
        pass

    def tools(self) -> list[dict[str, Any]]:
        return list(_sock_call(self.sock, {"op": "tools", "timeout": self.timeout}, self.timeout).get("tools") or [])

    def call(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        payload = {"op": "call", "tool": tool, "arguments": arguments, "timeout": self.timeout}
        return dict(_sock_call(self.sock, payload, self.timeout).get("result") or {})


def open_client(name: str, spec: dict[str, Any], timeout: float = TIMEOUT_S, *,
                autologin: bool = True, use_cache: bool = True) -> Any:
    """Use PersistentClient when *spec* opts into persistent stdio mode on a POSIX host, else a fresh Client."""
    if "_acp_socket" in spec:
        from umivo.acp_mcp import Remote
        return Remote(name, spec, timeout)
    if spec.get("persistent") and not spec.get("url") and hasattr(socket, "AF_UNIX"):
        return PersistentClient(name, spec, timeout=timeout)
    return Client(name, spec, timeout=timeout, autologin=autologin, use_cache=use_cache)


def result_text(result: dict[str, Any], save_dir: Path | None = None) -> str:
    """A tool's result as text: its text parts, and for anything else (an image, a resource) where it was saved or
    what it is."""
    import base64
    out: list[str] = []
    for part in result.get("content") or []:
        if not isinstance(part, dict):
            continue
        kind = part.get("type")
        if kind == "text":
            out.append(str(part.get("text", "")))
        elif kind in ("image", "audio") and part.get("data"):
            mime = str(part.get("mimeType") or "application/octet-stream")
            subtype = mime.split("/", 1)[1] if "/" in mime else mime
            raw_ext = subtype.split("+", 1)[0].split(";", 1)[0].strip().lower()
            ext = raw_ext if _SAFE_EXT.fullmatch(raw_ext) else "bin"
            folder = save_dir or Path(tempfile.mkdtemp(prefix="umivo-mcp-"))
            path = folder / f"{kind}-{len(out) + 1}.{ext}"
            try:
                path.write_bytes(base64.b64decode(part["data"]))
                out.append(f"[{kind} ({mime}) saved to {path}]")
            except (OSError, ValueError) as exc:
                out.append(f"[{kind} ({mime}) could not be saved: {exc}]")
        elif kind == "resource" and isinstance(part.get("resource"), dict):
            res = part["resource"]
            out.append(str(res.get("text")) if res.get("text") is not None else f"[resource {res.get('uri')}]")
        elif kind == "resource_link":
            out.append(f"[resource {part.get('uri')}]")
        else:
            out.append(json.dumps(part, ensure_ascii=False))
    if not out and result.get("structuredContent") is not None:
        # Only the fallback serialization of structured data in harness commands.
        # Text returned by the server, including JSON-looking text, stays verbatim.
        value = result["structuredContent"]
        enabled = os.environ.get("UMIVO_COMPACT_TOOL_JSON") == "1"
        compact = json.dumps(value, ensure_ascii=False, separators=(",", ":")) if enabled else ""
        out.append(compact if len(compact) >= 1024 else json.dumps(value, ensure_ascii=False, indent=1))
    return "\n".join(out)


def note(names: list[str], command: str) -> str:
    """What a session's first message says about the servers: their names, and how bash reaches them."""
    if osutil.IS_WINDOWS:
        call_hint = (
            f"`'<JSON arguments>' | {command} call <server> <tool> -` calls it "
            "(pass `-` and pipe JSON via stdin so PowerShell does not strip quotes)"
        )
    else:
        call_hint = f"`{command} call <server> <tool> '<JSON arguments>'` calls it"
    code_hint = (
        f"JavaScript Code Mode in one bash command: `{command} code 'const rows=await call(\"server\",\"tool\",{{}}); return rows.length'`. "
        "Pass an async body or - for stdin. call returns parsed JSON or text. "
        "await tools(server) lists available tools. The returned value of the script is its output."
    )
    return ("<mcp_servers>\nMCP servers the person has set up, reached from bash: "
            f"`{command} tools <server>` lists a server's tools, `{command} tools <server> <tool>` shows one with its "
            f"input schema, and {call_hint}. {code_hint}\n"
            + "\n".join(f"- {n}" for n in names) + "\n</mcp_servers>")
