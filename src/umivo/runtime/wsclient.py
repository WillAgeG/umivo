"""A WebSocket client for the Responses API's WebSocket mode, standard library only (the runtime runs on Python 3.9
with no packages). Text frames of JSON in both directions; enough of RFC 6455 for that: the handshake, masked client
frames, fragmented server messages, ping and close."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import socket
import struct
import threading
import urllib.parse
import urllib.request
from typing import Any, Callable

try:
    from . import auth as _auth
except ImportError:
    import auth as _auth  # type: ignore[no-redef]

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_HANDSHAKE_BYTES = 65536
MAX_ERROR_BODY_BYTES = 262144
MAX_FRAME_BYTES = 64 * 1024 * 1024
_HEADER_UNSAFE = ("\r", "\n", "\x00")


def _check_clean(value: str, what: str, *, forbid_space: bool = False) -> str:
    if not isinstance(value, str) or any(ch in value for ch in _HEADER_UNSAFE):
        raise ValueError(f"invalid {what}")
    if forbid_space and any(ch.isspace() for ch in value):
        raise ValueError(f"invalid {what}")
    return value


def _decode_chunked(data: bytes) -> tuple[bytes, bool]:
    """Decode an HTTP/1.1 chunked error body; returns (decoded_bytes, is_complete)."""
    out = bytearray()
    pos, total = 0, len(data)
    while pos < total:
        end = data.find(b"\r\n", pos)
        if end < 0:
            return bytes(out) if out else data, False
        size_hex = data[pos:end].split(b";", 1)[0].strip()
        try:
            size = int(size_hex, 16)
        except ValueError:
            return data, True
        pos = end + 2
        if size == 0:
            trailer_end = data.find(b"\r\n\r\n", end)
            if data[pos:pos + 2] == b"\r\n" or trailer_end >= 0:
                return bytes(out), True
            return bytes(out), False
        if pos + size + 2 > total:
            return bytes(out) if out else data, False
        out.extend(data[pos:pos + size])
        pos += size + 2
    return bytes(out) if out else data, False


class HandshakeError(Exception):
    """The server did not switch protocols: *status* and *body* are its HTTP answer."""

    def __init__(self, status: int, body: str, headers: dict[str, str]) -> None:
        super().__init__(f"HTTP {status}")
        self.status, self.body, self.headers = status, body, headers


class Closed(Exception):
    """The connection ended (a close frame, or the socket went away)."""


def _proxy_for(scheme: str, host: str) -> str | None:
    """Return an HTTP(S) proxy URL for *host* when configured and not bypassed by NO_PROXY."""
    host_l = host.lower()
    if not host_l or host_l in ("127.0.0.1", "localhost", "::1") or urllib.request.proxy_bypass(host):
        return None
    proxies = urllib.request.getproxies()
    http_scheme = "https" if scheme.lower() in ("wss", "https") else "http"
    proxy = proxies.get(http_scheme) or proxies.get("http")
    return proxy if proxy and proxy.lower().startswith(("http://", "https://")) else None


def _connect(host: str, port: int, scheme: str, timeout: float,
             on_socket: Callable[[socket.socket], Any] | None = None) -> socket.socket:
    _check_clean(host, "WebSocket host", forbid_space=True)
    if not host or any(c in host for c in "/@[]"):
        raise ValueError("invalid WebSocket host")
    proxy_url = _proxy_for(scheme, host)
    if not proxy_url:
        raw = socket.create_connection((host, port), timeout=timeout)
        try:
            if on_socket is not None:
                on_socket(raw)
        except BaseException:
            raw.close()
            raise
        return raw
    _check_clean(proxy_url, "proxy URL", forbid_space=True)
    p = urllib.parse.urlparse(proxy_url)
    phost, pport = p.hostname or "", p.port or (443 if p.scheme == "https" else 8080)
    _check_clean(phost, "proxy host", forbid_space=True)
    if not phost:
        raise ValueError("invalid proxy host")
    raw = socket.create_connection((phost, pport), timeout=timeout)
    try:
        if on_socket is not None:
            on_socket(raw)
        if p.scheme == "https":
            raw = _auth.ssl_context().wrap_socket(raw, server_hostname=phost)
            if on_socket is not None:
                on_socket(raw)
        authority = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
        req = [f"CONNECT {authority} HTTP/1.1", f"Host: {authority}"]
        if p.username is not None:
            creds = f"{urllib.parse.unquote(p.username)}:{urllib.parse.unquote(p.password or '')}".encode("utf-8")
            req.append("Proxy-Authorization: Basic " + base64.b64encode(creds).decode("ascii"))
        raw.sendall(("\r\n".join(req) + "\r\n\r\n").encode("utf-8"))
        buf = bytearray()
        while not buf.endswith(b"\r\n\r\n"):
            # Read 1 byte at a time so we never consume tunnel payload bytes past the CONNECT header boundary.
            chunk = raw.recv(1)
            if not chunk:
                raise Closed("the proxy closed during CONNECT")
            buf.extend(chunk)
            if len(buf) > MAX_HANDSHAKE_BYTES:
                raise Closed("proxy CONNECT response too large")
        first = bytes(buf).split(b"\r\n", 1)[0].decode("latin-1")
        parts = first.split()
        code = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
        if code != 200:
            raise HandshakeError(code or 502, first, {})
        return raw
    except BaseException:
        try:
            raw.close()
        except OSError:
            pass
        raise


class WebSocket:
    def __init__(self, url: str, headers: dict[str, str], timeout: float = 1800.0,
                 handshake_timeout: float = 15.0,
                 on_socket: Callable[[socket.socket], Any] | None = None) -> None:
        _check_clean(url, "WebSocket URL", forbid_space=True)
        u = urllib.parse.urlparse(url)
        scheme = u.scheme.lower()
        if scheme not in ("ws", "wss", "http", "https"):
            raise ValueError(f"unsupported WebSocket scheme: {u.scheme or '<empty>'}")
        secure = scheme in ("wss", "https")
        host, port = u.hostname or "", u.port or (443 if secure else 80)
        _check_clean(host, "WebSocket host", forbid_space=True)
        if not host or "/" in host or "@" in host:
            raise ValueError("invalid WebSocket host")
        path = (u.path or "/") + (f"?{u.query}" if u.query else "")
        _check_clean(path, "WebSocket path", forbid_space=True)
        clean_headers: list[str] = []
        for k, v in headers.items():
            _check_clean(k, "header name", forbid_space=True)
            if not k or ":" in k:
                raise ValueError("invalid header name")
            _check_clean(v, "header value")
            clean_headers.append(f"{k}: {v}")
        host_hdr = f"[{host}]" if ":" in host else host
        if u.port and u.port != (443 if secure else 80):
            host_hdr = f"{host_hdr}:{u.port}"
        ht = min(timeout, handshake_timeout)
        self.sock: Any = None
        self._send_lock = threading.Lock()
        self._buf = bytearray()
        self._pos = 0
        self.closed = False
        try:
            raw = _connect(host, port, scheme, ht, on_socket=on_socket)
            self.sock = raw
            if secure:
                self.sock = _auth.ssl_context().wrap_socket(raw, server_hostname=host)
                if on_socket is not None:
                    on_socket(self.sock)
            self.sock.settimeout(ht)
            key = base64.b64encode(os.urandom(16)).decode()
            lines = [f"GET {path} HTTP/1.1", f"Host: {host_hdr}", "Upgrade: websocket", "Connection: Upgrade",
                     f"Sec-WebSocket-Key: {key}", "Sec-WebSocket-Version: 13"] + clean_headers
            self.sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("utf-8"))
            sep = self._buf.find(b"\r\n\r\n")
            while sep < 0:
                chunk = self.sock.recv(65536)
                if not chunk:
                    raise Closed("the connection closed during the handshake")
                self._buf.extend(chunk)
                sep = self._buf.find(b"\r\n\r\n")
                if sep < 0 and len(self._buf) > MAX_HANDSHAKE_BYTES:
                    raise Closed("handshake response header too large")
            head = bytes(self._buf[:sep])
            del self._buf[:sep + 4]
            first, *rest = head.decode("latin-1").split("\r\n")
            got = {k.strip().lower(): v.strip() for k, _, v in (h.partition(":") for h in rest)}
            status = int(first.split()[1]) if len(first.split()) > 1 and first.split()[1].isdigit() else 0
            if status != 101:
                body = bytearray(self._buf[:MAX_ERROR_BODY_BYTES])
                chunked = "chunked" in got.get("transfer-encoding", "").lower()
                if chunked:
                    raw_body, complete = _decode_chunked(bytes(body))
                    while not complete and len(body) < MAX_ERROR_BODY_BYTES:
                        chunk = self.sock.recv(min(65536, MAX_ERROR_BODY_BYTES - len(body)))
                        if not chunk:
                            break
                        body.extend(chunk)
                        raw_body, complete = _decode_chunked(bytes(body))
                else:
                    cl_raw = got.get("content-length")
                    try:
                        want = max(0, min(int(cl_raw or 0), MAX_ERROR_BODY_BYTES))
                    except ValueError:
                        want = 0
                    if want > 0:
                        while len(body) < want:
                            chunk = self.sock.recv(min(65536, want - len(body)))
                            if not chunk:
                                break
                            body.extend(chunk)
                        raw_body = bytes(body[:want])
                    elif cl_raw is None and "close" in got.get("connection", "").lower():
                        while len(body) < MAX_ERROR_BODY_BYTES:
                            chunk = self.sock.recv(min(65536, MAX_ERROR_BODY_BYTES - len(body)))
                            if not chunk:
                                break
                            body.extend(chunk)
                        raw_body = bytes(body)
                    else:
                        raw_body = bytes(body)
                self.close()
                raise HandshakeError(status, raw_body.decode("utf-8", "replace"), got)
            accept = base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()
            if got.get("sec-websocket-accept") != accept:
                self.close()
                raise Closed("the server's handshake did not match")
            self.sock.settimeout(timeout)
        except BaseException:
            self.close()
            raise

    def send_json(self, obj: Any) -> None:
        self._send(0x1, json.dumps(obj, ensure_ascii=False).encode("utf-8", "backslashreplace"))

    def _send(self, opcode: int, data: bytes) -> None:
        n, mask = len(data), os.urandom(4)
        if n < 126:
            head = struct.pack("!BB", 0x80 | opcode, 0x80 | n)
        elif n < 65536:
            head = struct.pack("!BBH", 0x80 | opcode, 0x80 | 126, n)
        else:
            head = struct.pack("!BBQ", 0x80 | opcode, 0x80 | 127, n)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(data)) if n < 4096 else _mask(data, mask)
        with self._send_lock:                     # a steer is sent from another thread than the one reading
            if self.closed:
                raise Closed("the connection is closed")
            self.sock.sendall(head + mask + masked)

    def _read(self, n: int) -> bytes:
        if n == 0:
            return b""
        buf = self._buf
        if not isinstance(buf, bytearray):
            buf = bytearray(buf)
            self._buf = buf
        pos = getattr(self, "_pos", 0)
        while len(buf) - pos < n:
            sock = self.sock
            if sock is None:
                raise Closed("the connection is closed")
            chunk = sock.recv(65536)
            if not chunk:
                raise Closed("the connection closed")
            buf.extend(chunk)
        end = pos + n
        out = bytes(buf[pos:end])
        if end == len(buf):
            buf.clear()
            self._pos = 0
        elif end >= 65536:
            del buf[:end]
            self._pos = 0
        else:
            self._pos = end
        return out

    def recv_json(self) -> Any:
        message, opcode = bytearray(), 0
        while True:
            b1, b2 = self._read(2)
            op = b1 & 0x0F
            n = b2 & 0x7F
            if n == 126:
                n = struct.unpack("!H", self._read(2))[0]
            elif n == 127:
                n = struct.unpack("!Q", self._read(8))[0]
            if op >= 0x8 and (n > 125 or not (b1 & 0x80)):
                raise Closed("invalid WebSocket control frame")
            if n > MAX_FRAME_BYTES or (op < 0x8 and len(message) + n > MAX_FRAME_BYTES):
                raise Closed("WebSocket message exceeded size limit")
            mask = self._read(4) if b2 & 0x80 else b""
            payload = self._read(n)
            if mask:
                payload = _mask(payload, mask)
            if op == 0x9:                         # ping: answer, keep reading
                self._send(0xA, payload)
                continue
            if op == 0xA:
                continue
            if op == 0x8:
                code = struct.unpack("!H", payload[:2])[0] if len(payload) >= 2 else 0
                raise Closed(f"closed by the server ({code}) {payload[2:].decode('utf-8', 'replace')}".strip())
            if op in (0x1, 0x2):
                opcode = op
            message.extend(payload)
            if b1 & 0x80:
                if opcode != 0x1:
                    return None
                try:
                    return json.loads(message.decode("utf-8"))
                except (UnicodeDecodeError, ValueError) as exc:
                    raise Closed(f"invalid JSON frame ({exc})") from None

    def close(self) -> None:
        with self._send_lock:
            if self.closed:
                return
            self.closed = True
            sock, self.sock = self.sock, None
        if sock is None:
            return
        try:
            sock.shutdown(socket.SHUT_RDWR)      # unblocks a read waiting in another thread
        except OSError:
            pass
        try:
            sock.close()
        except OSError:
            pass


def _mask(data: bytes, mask: bytes) -> bytes:
    """XOR with the 4-byte mask, a word at a time (a request carries the whole transcript)."""
    n = len(data)
    key = int.from_bytes((mask * (n // 4 + 1))[:n], "big") if n else 0
    return (int.from_bytes(data, "big") ^ key).to_bytes(n, "big") if n else b""
