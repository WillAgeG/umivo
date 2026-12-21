"""A reply nested deeper than the JSON parser's recursion limit is an unreadable reply, not a dead reader."""
from __future__ import annotations

import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from umivo import mcp

DEPTH = 200_000


def test_stdio_reader_survives_a_deeply_nested_line():
    script = (
        "import json, sys\n"
        f"print('[' * {DEPTH} + ']' * {DEPTH}, flush=True)\n"
        "for line in sys.stdin:\n"
        "    request = json.loads(line)\n"
        "    if 'id' in request:\n"
        "        print(json.dumps({'jsonrpc':'2.0','id':request['id'],'result':{'ok':True}}), flush=True)\n"
    )
    with mcp.Client("deep", {"command": sys.executable, "args": ["-c", script]}, timeout=2) as client:
        assert client.request("tools/list") == {"ok": True}
        assert client.transport.alive()


def test_http_deeply_nested_reply_is_an_mcp_error_not_a_traceback():
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            body = ("[" * DEPTH + "]" * DEPTH).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        client = mcp.Client("deep", {"url": f"http://127.0.0.1:{server.server_port}/mcp"}, timeout=2)
        with pytest.raises(mcp.McpError):
            client.request("tools/list")
    finally:
        server.shutdown()
        server.server_close()
