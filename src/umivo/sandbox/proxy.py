"""Host-side HTTP/HTTPS CONNECT and SOCKS5 egress proxy for sandboxed commands.

Sandboxed processes run without direct external networking. When network mode is `allowlist` or `full`, traffic flows
through this stdlib-only proxy on the host, which enforces domain rules and blocks loopback, RFC1918 private networks,
CGNAT, link-local / cloud metadata addresses (169.254.169.254), and DNS-rebinding TOCTOU by connecting directly to the
verified IP address.
"""
from __future__ import annotations

import base64
import hmac
import ipaddress
import os
import re
import secrets
import selectors
import shutil
import socket
import struct
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

DEFAULT_PORTS = frozenset({80, 443})
_MAX_HEADER_BYTES = 32 * 1024
_IO_TIMEOUT_S = 30.0
_CONNECT_TIMEOUT_S = 15.0
_TUNNEL_IDLE_TIMEOUT_S = 300.0
_RELAY_BUF_LIMIT = 256 * 1024

_HTTP_TOKEN_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
_HEX_RE = re.compile(rb"^[0-9A-Fa-f]+$")
_HOP_BY_HOP_BASE = frozenset({
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "proxy-connection", "te", "upgrade",
})

# Explicit CIDR tables keep SSRF blocking identical across Python patch releases.
_BLOCKED_V4 = tuple(ipaddress.IPv4Network(cidr) for cidr in (
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16",
    "172.16.0.0/12", "192.0.0.0/24", "192.0.2.0/24", "192.168.0.0/16", "198.18.0.0/15",
    "198.51.100.0/24", "203.0.113.0/24", "224.0.0.0/4", "240.0.0.0/4",
))
_V6_MAPPED = ipaddress.IPv6Network("::ffff:0:0/96")
_V6_COMPAT = ipaddress.IPv6Network("::/96")
_V6_NAT64_WKP = ipaddress.IPv6Network("64:ff9b::/96")
_V6_6TO4 = ipaddress.IPv6Network("2002::/16")
_BLOCKED_V6 = tuple(ipaddress.IPv6Network(cidr) for cidr in (
    "::ffff:0:0:0/96", "0001::/16", "64:ff9b:1::/48", "100::/64", "100:0:0:1::/64",
    "2001::/32", "2001:2::/48", "2001:10::/28", "2001:20::/28", "2001:db8::/32",
    "3fff::/20", "5f00::/16", "fc00::/7", "fe00::/8", "ff00::/8",
))


def _close_quiet(*socks: socket.socket) -> None:
    for s in socks:
        try:
            s.close()
        except OSError:
            pass


def _ct_eq(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def _is_blocked_v4(addr: ipaddress.IPv4Address) -> bool:
    return any(addr in net for net in _BLOCKED_V4)


def is_blocked_ip(raw: str) -> bool:
    """Return True if *raw* is a non-public, special-purpose, or embedded-private IP address."""
    try:
        addr = ipaddress.ip_address(raw.strip().strip("[]"))
    except ValueError:
        return True
    if isinstance(addr, ipaddress.IPv4Address):
        return _is_blocked_v4(addr)
    if addr in _V6_MAPPED or addr in _V6_COMPAT or addr in _V6_NAT64_WKP:
        return _is_blocked_v4(ipaddress.IPv4Address(addr.packed[12:16]))
    if addr in _V6_6TO4:
        return _is_blocked_v4(ipaddress.IPv4Address(addr.packed[2:6]))
    return any(addr in net for net in _BLOCKED_V6)


def _normalize_host(host: str) -> str:
    """Canonicalize and validate a hostname or IP literal; rejects NUL/control/malformed inputs."""
    raw = host.strip()
    if not raw or any(ord(c) <= 0x20 or ord(c) == 0x7F for c in raw):
        return ""
    if raw.startswith("[") and raw.endswith("]"):
        raw = raw[1:-1]
    norm = raw.rstrip(".").lower()
    if not norm or any(c in norm for c in ("/", "\\", "@", "?", "#", "[", "]")):
        return ""
    try:
        ipaddress.ip_address(norm)
        return norm
    except ValueError:
        pass
    if ":" in norm:
        return ""
    try:
        ascii_host = norm.encode("idna").decode("ascii")
    except UnicodeError:
        return ""
    if not ascii_host or len(ascii_host) > 253 or any(not lbl or len(lbl) > 63 for lbl in ascii_host.split(".")):
        return ""
    return ascii_host


def _split_pattern_host_port(entry: str) -> tuple[str, int | None] | None:
    s = entry.strip().lower()
    if not s:
        return None
    if s.startswith("["):
        host_part, sep, rest = s[1:].partition("]")
        if not sep:
            return None
        if not rest:
            return host_part, None
        port_str = rest[1:] if rest.startswith(":") else ""
    elif s.count(":") == 1:
        host_part, _, port_str = s.partition(":")
    else:
        return s, None
    if not port_str.isascii() or not port_str.isdigit():
        return None
    port = int(port_str)
    return (host_part, port) if 1 <= port <= 65535 else None


def domain_allowed(host: str, port: int, network_mode: str, allowed_domains: tuple[str, ...]) -> bool:
    """Check whether (*host*, *port*) is permitted under *network_mode* and *allowed_domains*."""
    norm = _normalize_host(host)
    if not norm or not (1 <= port <= 65535) or network_mode not in ("allowlist", "full"):
        return False
    if network_mode == "full":
        return True
    for entry in allowed_domains:
        split = _split_pattern_host_port(entry)
        if split is None:
            continue
        raw_pat, req_port = split
        if (req_port is not None and port != req_port) or (req_port is None and port not in DEFAULT_PORTS):
            continue
        if raw_pat.startswith("*."):
            suffix = _normalize_host(raw_pat[2:])
            if suffix and (norm == suffix or norm.endswith("." + suffix)):
                return True
        elif (pat := _normalize_host(raw_pat)) and norm == pat:
            return True
    return False


def connect_verified(host: str, port: int, *, timeout: float = _CONNECT_TIMEOUT_S,
                     allow_private: bool = False) -> socket.socket:
    """Resolve *host*, verify every returned IP is public (unless *allow_private*), and connect to the verified IP."""
    norm = _normalize_host(host)
    if not norm or not (1 <= port <= 65535):
        raise PermissionError("invalid target host or port")
    try:
        infos = socket.getaddrinfo(norm, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as exc:
        raise PermissionError(f"DNS lookup failed for {norm}: {exc}") from None
    if not infos:
        raise PermissionError(f"no addresses resolved for {norm}")
    if not allow_private and any(is_blocked_ip(str(sa[0])) for _, _, _, _, sa in infos):
        raise PermissionError(f"blocked target address for {norm}")
    deadline = time.monotonic() + max(1.0, timeout)
    last_exc: OSError | None = None
    for family, socktype, proto, _, sockaddr in infos:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        sock = socket.socket(family, socktype, proto)
        sock.settimeout(min(remaining, timeout))
        try:
            sock.connect(sockaddr)
            return sock
        except OSError as exc:
            last_exc = exc
            sock.close()
    raise OSError(f"could not connect to {norm}:{port}: {last_exc}")


def _relay(a: socket.socket, b: socket.socket, *, stop_event: threading.Event | None = None,
           idle_timeout: float = _TUNNEL_IDLE_TIMEOUT_S) -> None:
    """Non-blocking selector relay between *a* and *b* (immune to FD>=1024 and full-duplex deadlock)."""
    peer = {a: b, b: a}
    bufs = {a: bytearray(), b: bytearray()}
    eof = {a: False, b: False}
    shut = {a: False, b: False}
    sel = selectors.DefaultSelector()

    def maybe_shut(dst: socket.socket) -> bool:
        if bufs[dst] or not eof[peer[dst]] or shut[dst]:
            return True
        shut[dst] = True
        try:
            dst.shutdown(socket.SHUT_WR)
            return True
        except OSError:
            return False

    try:
        a.setblocking(False)
        b.setblocking(False)
        idle_since = time.monotonic()
        while stop_event is None or not stop_event.is_set():
            for s in (a, b):
                want = (selectors.EVENT_READ if not eof[s] and len(bufs[peer[s]]) < _RELAY_BUF_LIMIT else 0) | (
                    selectors.EVENT_WRITE if bufs[s] else 0
                )
                if s in sel.get_map():
                    sel.modify(s, want) if want else sel.unregister(s)
                elif want:
                    sel.register(s, want)
            if not sel.get_map():
                return
            events = sel.select(timeout=1.0)
            if not events:
                if time.monotonic() - idle_since >= idle_timeout:
                    return
                continue
            idle_since = time.monotonic()
            for key, mask in events:
                s: socket.socket = key.fileobj  # type: ignore[assignment]
                other = peer[s]
                if mask & selectors.EVENT_READ:
                    try:
                        data = s.recv(65536)
                    except BlockingIOError:
                        data = None
                    except OSError:
                        data = b""
                    if data == b"":
                        eof[s] = True
                        if not maybe_shut(other):
                            return
                    elif data:
                        bufs[other].extend(data)
                if (mask & selectors.EVENT_WRITE) and bufs[s]:
                    try:
                        sent = s.send(bufs[s])
                    except BlockingIOError:
                        sent = 0
                    except OSError:
                        return
                    if sent:
                        del bufs[s][:sent]
                    if not maybe_shut(s):
                        return
    finally:
        sel.close()
        _close_quiet(a, b)


def _parse_http_framing(headers: list[tuple[str, str]], version: str) -> tuple[bool, int | None]:
    """Validate HTTP/1.x body framing headers and return (is_chunked, content_length_or_none)."""
    saw_te, te_vals, cl_vals = False, [], []
    for k, v in headers:
        kl = k.lower()
        if kl == "transfer-encoding":
            saw_te = True
            parts = [p.strip(" \t").lower() for p in v.split(",") if p.strip(" \t")]
            if not parts:
                raise ValueError("empty Transfer-Encoding")
            te_vals.extend(parts)
        elif kl == "content-length":
            parts = [p.strip(" \t") for p in v.split(",")]
            if not parts or any(not p.isascii() or not p.isdigit() for p in parts):
                raise ValueError("invalid Content-Length")
            cl_vals.extend(int(p) for p in parts)
    if saw_te and cl_vals:
        raise ValueError("conflicting Transfer-Encoding and Content-Length")
    if saw_te:
        if version != "HTTP/1.1" or te_vals != ["chunked"]:
            raise ValueError("unsupported Transfer-Encoding")
        return True, None
    if cl_vals:
        if len(set(cl_vals)) != 1:
            raise ValueError("conflicting Content-Length values")
        return False, cl_vals[0]
    return False, None


def _drain_upstream(conn: socket.socket, upstream: socket.socket) -> None:
    while data := upstream.recv(65536):
        conn.sendall(data)


def _pump_http_read(sel: selectors.BaseSelector, conn: socket.socket, upstream: socket.socket,
                    max_bytes: int) -> bytes | None:
    """Wait for client body bytes while forwarding any early upstream response bytes. Returns None on EOF/timeout."""
    idle_since = time.monotonic()
    while True:
        events = sel.select(timeout=1.0)
        if not events:
            if time.monotonic() - idle_since >= _IO_TIMEOUT_S:
                return None
            continue
        idle_since = time.monotonic()
        ready = {key.fileobj for key, _ in events}
        if upstream in ready:
            data = upstream.recv(65536)
            if not data:
                return None
            conn.sendall(data)
        if conn in ready:
            chunk = conn.recv(max_bytes)
            return chunk or None


def _relay_http_fixed(conn: socket.socket, upstream: socket.socket, remainder: bytes, content_length: int) -> None:
    """Forward at most *content_length* request body bytes, then relay only the single upstream response."""
    conn.settimeout(_IO_TIMEOUT_S)
    upstream.settimeout(_IO_TIMEOUT_S)
    sel = selectors.DefaultSelector()
    try:
        remaining = content_length
        if remaining > 0 and remainder:
            take = remainder[:remaining]
            upstream.sendall(take)
            remaining -= len(take)
        if remaining > 0:
            sel.register(conn, selectors.EVENT_READ)
            sel.register(upstream, selectors.EVENT_READ)
            while remaining > 0:
                chunk = _pump_http_read(sel, conn, upstream, min(65536, remaining))
                if chunk is None:
                    return
                upstream.sendall(chunk)
                remaining -= len(chunk)
        _drain_upstream(conn, upstream)
    except OSError:
        pass
    finally:
        sel.close()
        _close_quiet(conn, upstream)


def _relay_http_chunked(conn: socket.socket, upstream: socket.socket, remainder: bytes) -> None:
    """Forward one strictly validated RFC 9112 chunked body, then relay only the single upstream response."""
    conn.settimeout(_IO_TIMEOUT_S)
    upstream.settimeout(_IO_TIMEOUT_S)
    sel = selectors.DefaultSelector()
    buf = bytearray(remainder)
    try:
        sel.register(conn, selectors.EVENT_READ)
        sel.register(upstream, selectors.EVENT_READ)

        def fill() -> bool:
            chunk = _pump_http_read(sel, conn, upstream, 65536)
            if chunk is None:
                return False
            buf.extend(chunk)
            return True

        def read_crlf_line(limit: int) -> bytes | None:
            while (idx := buf.find(b"\r\n")) == -1:
                if len(buf) > limit or not fill():
                    return None
            line = bytes(buf[:idx])
            del buf[:idx + 2]
            return None if (b"\r" in line or b"\n" in line or b"\x00" in line) else line

        while True:
            line = read_crlf_line(4096)
            if line is None:
                return
            size_tok = line.split(b";", 1)[0].strip(b" \t")
            if not _HEX_RE.fullmatch(size_tok):
                return
            need = int(size_tok, 16)
            upstream.sendall(f"{need:x}\r\n".encode("ascii"))
            if need == 0:
                break
            while need > 0:
                if not buf and not fill():
                    return
                take = bytes(buf[:need])
                del buf[:len(take)]
                upstream.sendall(take)
                need -= len(take)
            while len(buf) < 2:
                if not fill():
                    return
            if buf[:2] != b"\r\n":
                return
            del buf[:2]
            upstream.sendall(b"\r\n")

        trailer_bytes = 0
        while True:
            line = read_crlf_line(_MAX_HEADER_BYTES - trailer_bytes)
            if line is None:
                return
            trailer_bytes += len(line) + 2
            if trailer_bytes > _MAX_HEADER_BYTES:
                return
            upstream.sendall(line + b"\r\n")
            if not line:
                break
        _drain_upstream(conn, upstream)
    except OSError:
        pass
    finally:
        sel.close()
        _close_quiet(conn, upstream)


class _LocalSocketServer:
    """Shared Unix-socket / loopback TCP server with concurrency cap and clean active-socket teardown."""

    def __init__(self, *, unix_path: Path | None, short_prefix: str, thread_name: str,
                 backlog: int, max_workers: int, tcp_scheme: str) -> None:
        self.unix_path = unix_path
        self._short_prefix, self._thread_name = short_prefix, thread_name
        self._backlog, self._tcp_scheme = backlog, tcp_scheme
        self._sem = threading.BoundedSemaphore(max_workers)
        self._active_lock = threading.Lock()
        self._active_conns: set[socket.socket] = set()
        self._sock: socket.socket | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._short_dir: Path | None = None
        self.socket_path: Path | None = None
        self.port: int | None = None
        self.endpoint: str = ""

    def _format_tcp_endpoint(self, port: int) -> str:
        return f"{self._tcp_scheme}://127.0.0.1:{port}"

    def _handle_conn(self, conn: socket.socket) -> None:
        raise NotImplementedError

    def start(self) -> str:
        srv: socket.socket | None = None
        try:
            if self.unix_path is not None and hasattr(socket, "AF_UNIX"):
                sock_path = self.unix_path
                if len(os.fsencode(sock_path)) > 96 and Path("/tmp").is_dir():
                    self._short_dir = Path(tempfile.mkdtemp(prefix=self._short_prefix, dir="/tmp")).resolve()
                    sock_path = self._short_dir / "s.sock"
                sock_path.parent.mkdir(parents=True, exist_ok=True)
                sock_path.unlink(missing_ok=True)
                srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                srv.bind(str(sock_path))
                if hasattr(os, "chmod"):
                    os.chmod(sock_path, 0o600)
                self.socket_path, self.endpoint = sock_path, f"unix://{sock_path}"
            else:
                srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                srv.bind(("127.0.0.1", 0))
                self.port = int(srv.getsockname()[1])
                self.endpoint = self._format_tcp_endpoint(self.port)
            srv.listen(self._backlog)
            srv.settimeout(0.5)
        except BaseException:
            if srv is not None:
                _close_quiet(srv)
            self.close()
            raise
        self._sock = srv
        self._thread = threading.Thread(target=self._accept_loop, name=self._thread_name, daemon=True)
        self._thread.start()
        return self.endpoint

    def close(self) -> None:
        self._stop.set()
        if self._sock is not None:
            _close_quiet(self._sock)
            self._sock = None
        with self._active_lock:
            active = list(self._active_conns)
        for conn in active:
            try:
                conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            _close_quiet(conn)
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
        if self.socket_path is not None:
            try:
                self.socket_path.unlink(missing_ok=True)
            except OSError:
                pass
            self.socket_path = None
        if self._short_dir is not None:
            shutil.rmtree(self._short_dir, ignore_errors=True)
            self._short_dir = None

    def _accept_loop(self) -> None:
        assert self._sock is not None
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            if not self._sem.acquire(blocking=False):
                _close_quiet(conn)
                continue
            threading.Thread(target=self._run_worker, args=(conn,), daemon=True).start()

    def _run_worker(self, conn: socket.socket) -> None:
        with self._active_lock:
            self._active_conns.add(conn)
        try:
            self._handle_conn(conn)
        except Exception:  # noqa: BLE001
            _close_quiet(conn)
        finally:
            with self._active_lock:
                self._active_conns.discard(conn)
            self._sem.release()


class EgressProxy(_LocalSocketServer):
    """Host-side HTTP/HTTPS CONNECT + SOCKS5 proxy listening on a Unix socket or loopback port."""

    def __init__(self, *, network_mode: str, allowed_domains: tuple[str, ...] = (),
                 unix_path: Path | None = None, require_auth: bool = True,
                 allow_private_for_tests: bool = False) -> None:
        self.network_mode = network_mode
        self.allowed_domains = allowed_domains
        self.require_auth = require_auth
        self.token = secrets.token_hex(16)
        self._allow_private = allow_private_for_tests
        super().__init__(
            unix_path=unix_path, short_prefix="fh-prx-", thread_name="umivo-sandbox-proxy",
            backlog=64, max_workers=64, tcp_scheme="http",
        )

    def _format_tcp_endpoint(self, port: int) -> str:
        return f"http://fh:{self.token}@127.0.0.1:{port}"

    def _check_token(self, user: str, password: str) -> bool:
        return _ct_eq(user, "fh") and _ct_eq(password, self.token)

    def _handle_conn(self, conn: socket.socket) -> None:
        conn.settimeout(_IO_TIMEOUT_S)
        first = conn.recv(1, socket.MSG_PEEK)
        if not first:
            return _close_quiet(conn)
        self._handle_socks5(conn) if first == b"\x05" else self._handle_http(conn)

    def _recv_exact(self, conn: socket.socket, n: int, deadline: float) -> bytes:
        buf = bytearray()
        while len(buf) < n:
            rem = deadline - time.monotonic()
            if rem <= 0:
                raise TimeoutError("proxy handshake timeout")
            conn.settimeout(rem)
            chunk = conn.recv(n - len(buf))
            if not chunk:
                raise EOFError("unexpected EOF")
            buf.extend(chunk)
        return bytes(buf)

    def _reply_and_close(self, conn: socket.socket, data: bytes) -> None:
        try:
            conn.sendall(data)
        finally:
            _close_quiet(conn)

    def _socks5_fail(self, conn: socket.socket, code: int) -> None:
        self._reply_and_close(conn, bytes([5, code, 0, 1, 0, 0, 0, 0, 0, 0]))

    def _handle_socks5(self, conn: socket.socket) -> None:
        deadline = time.monotonic() + _IO_TIMEOUT_S
        ver, nmethods = struct.unpack("!BB", self._recv_exact(conn, 2, deadline))
        if ver != 5:
            return _close_quiet(conn)
        methods = self._recv_exact(conn, nmethods, deadline)
        want_method = 0x02 if self.require_auth else 0x00
        if want_method not in methods:
            return self._reply_and_close(conn, b"\x05\xff")
        conn.sendall(bytes([5, want_method]))
        if self.require_auth:
            aver, ulen = struct.unpack("!BB", self._recv_exact(conn, 2, deadline))
            if aver != 1:
                return self._reply_and_close(conn, b"\x01\x01")
            user = self._recv_exact(conn, ulen, deadline).decode("utf-8", "replace")
            plen = self._recv_exact(conn, 1, deadline)[0]
            passwd = self._recv_exact(conn, plen, deadline).decode("utf-8", "replace")
            if not self._check_token(user, passwd):
                return self._reply_and_close(conn, b"\x01\x01")
            conn.sendall(b"\x01\x00")

        ver, cmd, _, atyp = struct.unpack("!BBBB", self._recv_exact(conn, 4, deadline))
        if ver != 5 or cmd != 1:
            return self._socks5_fail(conn, 0x07)
        if atyp == 1:
            host = socket.inet_ntop(socket.AF_INET, self._recv_exact(conn, 4, deadline))
        elif atyp == 3:
            dlen = self._recv_exact(conn, 1, deadline)[0]
            host = self._recv_exact(conn, dlen, deadline).decode("utf-8", "replace")
        elif atyp == 4:
            host = socket.inet_ntop(socket.AF_INET6, self._recv_exact(conn, 16, deadline))
        else:
            return self._socks5_fail(conn, 0x08)
        port = struct.unpack("!H", self._recv_exact(conn, 2, deadline))[0]

        if not domain_allowed(host, port, self.network_mode, self.allowed_domains):
            return self._socks5_fail(conn, 0x02)
        try:
            upstream = connect_verified(host, port, allow_private=self._allow_private)
        except PermissionError:
            return self._socks5_fail(conn, 0x02)
        except OSError:
            return self._socks5_fail(conn, 0x05)
        try:
            conn.sendall(b"\x05\x00\x00\x01\x00\x00\x00\x00\x00\x00")
        except OSError:
            return _close_quiet(conn, upstream)
        _relay(conn, upstream, stop_event=self._stop)

    def _http_auth_ok(self, headers: list[tuple[str, str]]) -> bool:
        if not self.require_auth:
            return True
        for k, v in headers:
            if k.lower() == "proxy-authorization":
                scheme, _, payload = v.partition(" ")
                if scheme.lower() != "basic":
                    return False
                try:
                    decoded = base64.b64decode(payload.strip(" \t")).decode("utf-8")
                except Exception:  # noqa: BLE001
                    return False
                user, sep, passwd = decoded.partition(":")
                return bool(sep) and self._check_token(user, passwd)
        return False

    def _send_http_error(self, conn: socket.socket, status: str, body: str = "", extra_headers: str = "") -> None:
        self._reply_and_close(conn, f"HTTP/1.1 {status}\r\n{extra_headers}\r\n{body}".encode("utf-8"))

    def _connect_http_target(self, conn: socket.socket, host: str, port: int) -> socket.socket | None:
        if not domain_allowed(host, port, self.network_mode, self.allowed_domains):
            self._send_http_error(conn, "403 Forbidden", "Blocked by Umivo sandbox network policy\n")
            return None
        try:
            return connect_verified(host, port, allow_private=self._allow_private)
        except PermissionError:
            self._send_http_error(conn, "403 Forbidden", "Blocked by Umivo sandbox network policy\n")
        except OSError:
            self._send_http_error(conn, "502 Bad Gateway", "Upstream connection failed\n")
        return None

    def _handle_http(self, conn: socket.socket) -> None:
        buf, deadline = bytearray(), time.monotonic() + _IO_TIMEOUT_S
        while True:
            sep_idx = buf.find(b"\r\n\r\n")
            if sep_idx != -1:
                if sep_idx > _MAX_HEADER_BYTES:
                    return self._send_http_error(conn, "431 Request Header Fields Too Large")
                break
            if len(buf) > _MAX_HEADER_BYTES:
                return self._send_http_error(conn, "431 Request Header Fields Too Large")
            if (rem := deadline - time.monotonic()) <= 0:
                return _close_quiet(conn)
            conn.settimeout(rem)
            if not (chunk := conn.recv(4096)):
                return _close_quiet(conn)
            buf.extend(chunk)

        head_bytes, _, remainder = bytes(buf).partition(b"\r\n\r\n")
        lines = head_bytes.decode("iso-8859-1").split("\r\n")
        if not lines or any("\r" in ln or "\n" in ln for ln in lines):
            return self._send_http_error(conn, "400 Bad Request")
        parts = lines[0].split(" ", 2)
        if len(parts) != 3 or not _HTTP_TOKEN_RE.fullmatch(parts[0]) or parts[2] not in ("HTTP/1.0", "HTTP/1.1"):
            return self._send_http_error(conn, "400 Bad Request")
        method, target, version = parts

        headers: list[tuple[str, str]] = []
        for line in lines[1:]:
            if ":" not in line:
                return self._send_http_error(conn, "400 Bad Request")
            k, v = line.split(":", 1)
            if not _HTTP_TOKEN_RE.fullmatch(k) or any((ord(c) < 0x20 and c != "\t") or ord(c) == 0x7F for c in v):
                return self._send_http_error(conn, "400 Bad Request")
            headers.append((k, v.strip(" \t")))

        if not self._http_auth_ok(headers):
            return self._send_http_error(
                conn, "407 Proxy Authentication Required", extra_headers="Proxy-Authenticate: Basic realm=umivo\r\n",
            )

        if method.upper() == "CONNECT":
            host, sep, port_str = target.rpartition(":")
            if not sep or not port_str.isascii() or not port_str.isdigit():
                return self._send_http_error(conn, "400 Bad Request")
            upstream = self._connect_http_target(conn, host, int(port_str))
            if upstream is None:
                return
            try:
                conn.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                if remainder:
                    upstream.sendall(remainder)
            except OSError:
                return _close_quiet(conn, upstream)
            return _relay(conn, upstream, stop_event=self._stop)

        try:
            parsed = urlsplit(target)
            raw_port = parsed.port
        except ValueError:
            return self._send_http_error(conn, "400 Bad Request")
        host, port = parsed.hostname or "", (80 if raw_port is None else raw_port)
        # Non-CONNECT requests forward in cleartext TCP, so only `http` is permitted (HTTPS must use CONNECT).
        if not host or parsed.scheme.lower() != "http" or not (1 <= port <= 65535):
            return self._send_http_error(conn, "400 Bad Request")

        hop_by_hop = set(_HOP_BY_HOP_BASE)
        for k, v in headers:
            if k.lower() in ("connection", "proxy-connection"):
                hop_by_hop.update(tok for part in v.split(",") if (tok := part.strip(" \t").lower()))
        if "content-length" in hop_by_hop or "transfer-encoding" in hop_by_hop:
            return self._send_http_error(conn, "400 Bad Request")
        try:
            is_chunked, content_length = _parse_http_framing(headers, version)
        except ValueError:
            return self._send_http_error(conn, "400 Bad Request")

        upstream = self._connect_http_target(conn, host, port)
        if upstream is None:
            return
        host_literal = f"[{host}]" if ":" in host else host
        host_header = host_literal if port == 80 else f"{host_literal}:{port}"
        origin_path = (parsed.path or "/") + (f"?{parsed.query}" if parsed.query else "")
        forwarded = [f"{method} {origin_path} {version}", f"Host: {host_header}"]
        for k, v in headers:
            kl = k.lower()
            if kl not in ("host", "content-length", "transfer-encoding") and kl not in hop_by_hop:
                forwarded.append(f"{k}: {v}")
        if is_chunked:
            forwarded.append("Transfer-Encoding: chunked")
        elif content_length is not None:
            forwarded.append(f"Content-Length: {content_length}")
        forwarded.append("Connection: close")
        try:
            upstream.sendall(("\r\n".join(forwarded) + "\r\n\r\n").encode("iso-8859-1"))
        except OSError:
            return _close_quiet(conn, upstream)
        if is_chunked:
            _relay_http_chunked(conn, upstream, remainder)
        else:
            _relay_http_fixed(conn, upstream, remainder, content_length or 0)


def run_local_forwarder(unix_path: str) -> tuple[int, threading.Event]:
    """Inside an unshared network namespace, forward local 127.0.0.1:<port> connections to the host Unix proxy."""
    stop = threading.Event()
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    port = int(srv.getsockname()[1])
    srv.listen(64)
    srv.settimeout(0.5)

    def pipe(c: socket.socket) -> None:
        u = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            u.settimeout(_CONNECT_TIMEOUT_S)
            u.connect(unix_path)
        except OSError:
            return _close_quiet(c, u)
        _relay(c, u, stop_event=stop)

    def serve() -> None:
        try:
            while not stop.is_set():
                try:
                    client, _ = srv.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                threading.Thread(target=pipe, args=(client,), daemon=True).start()
        finally:
            _close_quiet(srv)

    threading.Thread(target=serve, name="umivo-proxy-fwd", daemon=True).start()
    return port, stop
