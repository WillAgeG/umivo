"""Fragmented JSON messages preserve UTF-8 boundaries and interleaved control frames."""
from __future__ import annotations

import json
import struct

import pytest

from umivo.runtime import wsclient


@pytest.mark.parametrize("size", [1, 7, 128, 1024])
def test_fragmented_json_with_interleaved_pings_and_split_unicode(size):
    expected = {"text": "你好🌏" * 1000}
    data = json.dumps(expected, ensure_ascii=False).encode()
    chunks = [data[n:n + size] for n in range(0, len(data), size)]
    wire = bytearray()
    for n, chunk in enumerate(chunks):
        opcode = 1 if n == 0 else 0
        head = opcode | (0x80 if n == len(chunks) - 1 else 0)
        wire += (bytes([head, len(chunk)]) if len(chunk) < 126
                 else struct.pack("!BBH", head, 126, len(chunk))) + chunk
        if n == 0:
            wire += b"\x89\x04ping"
    client = wsclient.WebSocket.__new__(wsclient.WebSocket)
    client._buf = bytes(wire)
    sent = []
    client._send = lambda opcode, data: sent.append((opcode, data))
    assert client.recv_json() == expected
    assert sent == [(0xA, b"ping")]


def test_ws_rejects_crlf_and_invalid_frames_and_strips_userinfo_in_host():
    import base64
    import hashlib
    import socket
    import threading

    with pytest.raises(ValueError):
        wsclient.WebSocket("ws://127.0.0.1:1/ws", {"X-Bad\r\nInjected": "1"})
    with pytest.raises(ValueError):
        wsclient.WebSocket("ws://127.0.0.1:1/ws", {"X-Ok": "val\r\nX-Evil: 1"})
    with pytest.raises(ValueError):
        wsclient.WebSocket("ws://127.0.0.1:1/ws\r\nEvil", {})

    # Verify user:pass@ is not leaked in Host header and chunked 429 error body is decoded
    seen_req: list[bytes] = []
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(2)
    port = srv.getsockname()[1]

    def serve() -> None:
        for mode in ("chunked", "badcl"):
            conn, _ = srv.accept()
            with conn:
                data = conn.recv(4096)
                seen_req.append(data)
                if mode == "chunked":
                    body = b'{"error":"rate_limited"}'
                    chunk = f"{len(body):x}\r\n".encode() + body + b"\r\n0\r\n\r\n"
                    conn.sendall(b"HTTP/1.1 429 Too Many Requests\r\nTransfer-Encoding: chunked\r\n\r\n" + chunk)
                else:
                    conn.sendall(b"HTTP/1.1 401 Unauthorized\r\nContent-Length: nope\r\n\r\nunauth")

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    try:
        with pytest.raises(wsclient.HandshakeError) as err1:
            wsclient.WebSocket(f"ws://secret_user:secret_pass@127.0.0.1:{port}/v1/responses", {})
        assert err1.value.status == 429 and err1.value.body == '{"error":"rate_limited"}'
        assert b"secret_user" not in seen_req[0] and f"Host: 127.0.0.1:{port}".encode() in seen_req[0]

        with pytest.raises(wsclient.HandshakeError) as err2:
            wsclient.WebSocket(f"ws://127.0.0.1:{port}/v1/responses", {})
        assert err2.value.status == 401 and err2.value.body == "unauth"
    finally:
        t.join(timeout=2)
        srv.close()

    # Invalid UTF-8 text frame and fragmented control frame raise Closed instead of crashing
    c1 = wsclient.WebSocket.__new__(wsclient.WebSocket)
    c1._buf = b"\x81\x02\xff\xfe"
    with pytest.raises(wsclient.Closed, match="invalid JSON"):
        c1.recv_json()

    c2 = wsclient.WebSocket.__new__(wsclient.WebSocket)
    c2._buf = b"\x09\x04ping"  # FIN=0 on ping control frame (RFC 6455 violation)
    with pytest.raises(wsclient.Closed, match="control frame"):
        c2.recv_json()

    # Case-insensitive proxy bypass for LOCALHOST
    assert wsclient._proxy_for("WSS", "LOCALHOST") is None
    # Handshake accept validation works cleanly with bytearray buffer
    srv2 = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv2.bind(("127.0.0.1", 0))
    srv2.listen(1)
    p2 = srv2.getsockname()[1]

    def serve_ok() -> None:
        conn, _ = srv2.accept()
        with conn:
            req = conn.recv(4096).decode("latin-1")
            key = next(line.split(":", 1)[1].strip() for line in req.splitlines() if line.lower().startswith("sec-websocket-key:"))
            acc = base64.b64encode(hashlib.sha1((key + wsclient.GUID).encode()).digest()).decode()
            msg = b'{"ok":1}'
            conn.sendall(f"HTTP/1.1 101 Switching Protocols\r\nSec-WebSocket-Accept: {acc}\r\n\r\n".encode()
                         + bytes([0x81, len(msg)]) + msg)

    t2 = threading.Thread(target=serve_ok, daemon=True)
    t2.start()
    try:
        ws = wsclient.WebSocket(f"ws://127.0.0.1:{p2}/ws", {"X-Test": "1"})
        try:
            assert ws.recv_json() == {"ok": 1}
        finally:
            ws.close()
    finally:
        t2.join(timeout=2)
        srv2.close()
