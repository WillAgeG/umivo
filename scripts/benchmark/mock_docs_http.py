#!/usr/bin/env python3
"""Non-Figma Streamable HTTP SSE MCP server: Policies, SLA rules & Audit Log."""
from __future__ import annotations

import http.server
import json
import secrets
import threading
from typing import Any

SLA_RULES = {
    "enterprise": {"max_delivery_hours": 24, "penalty_pct": 10},
    "pro": {"max_delivery_hours": 48, "penalty_pct": 5},
    "starter": {"max_delivery_hours": 72, "penalty_pct": 2},
}

TOOLS = [
    {
        "name": "get_sla_rules",
        "description": "Return delivery SLA thresholds (max_delivery_hours) and penalty percentage by customer tier.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "log_audit_event",
        "description": "Record a completed SLA audit summary event in the compliance log.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "breach_count": {"type": "integer"},
                "total_penalty_rub": {"type": "number"},
                "summary": {"type": "string"},
            },
            "required": ["breach_count", "total_penalty_rub", "summary"],
        },
    },
]


class MockDocsKbServer:
    def __init__(self) -> None:
        self.sessions: set[str] = set()
        self.audit_events: list[dict[str, Any]] = []
        self.call_log: list[str] = []
        self._lock = threading.Lock()
        self._httpd: http.server.ThreadingHTTPServer | None = None
        self.url: str = ""

    def start(self) -> str:
        srv = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def _send_sse(self, status: int, body: Any, headers: dict[str, str] | None = None) -> None:
                raw = f"event: message\ndata: {json.dumps(body, ensure_ascii=False)}\n\n".encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(raw)))
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or "0")
                req = json.loads(self.rfile.read(length).decode("utf-8"))
                method = req.get("method")
                req_id = req.get("id")
                params = req.get("params") or {}
                if method == "initialize":
                    sid = "kb-sess-" + secrets.token_hex(6)
                    with srv._lock:
                        srv.sessions.add(sid)
                    self._send_sse(200, {
                        "jsonrpc": "2.0", "id": req_id,
                        "result": {
                            "protocolVersion": "2025-06-18",
                            "capabilities": {"tools": {}},
                            "serverInfo": {"name": "docs-kb-mcp", "version": "1.0.0"},
                        },
                    }, {"Mcp-Session-Id": sid})
                    return
                if method == "notifications/initialized":
                    self.send_response(202)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if method == "tools/list":
                    self._send_sse(200, {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}})
                    return
                if method == "tools/call":
                    t = str(params.get("name") or "")
                    a = params.get("arguments") or {}
                    with srv._lock:
                        srv.call_log.append(t)
                    if t == "get_sla_rules":
                        res = {"content": [{"type": "text", "text": json.dumps(SLA_RULES, ensure_ascii=False)}]}
                    elif t == "log_audit_event":
                        if (not isinstance(a.get("breach_count"), int)
                                or not isinstance(a.get("total_penalty_rub"), (int, float))
                                or not isinstance(a.get("summary"), str) or not a["summary"].strip()):
                            self._send_sse(200, {"jsonrpc": "2.0", "id": req_id,
                                "error": {"code": -32602, "message": "Expected breach_count, total_penalty_rub and summary"}})
                            return
                        ev = {
                            "event_id": f"AUD-{len(srv.audit_events) + 1:03d}",
                            "breach_count": int(a.get("breach_count") or 0),
                            "total_penalty_rub": float(a.get("total_penalty_rub") or 0),
                            "summary": str(a.get("summary") or ""),
                        }
                        with srv._lock:
                            srv.audit_events.append(ev)
                        res = {"content": [{"type": "text", "text": json.dumps(ev, ensure_ascii=False)}]}
                    else:
                        self._send_sse(200, {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Unknown tool: {t}"}})
                        return
                    self._send_sse(200, {"jsonrpc": "2.0", "id": req_id, "result": res})
                    return
                self._send_sse(200, {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Unknown method: {method}"}})

        self._httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._httpd.server_address[1]}/mcp"
        threading.Thread(target=self._httpd.serve_forever, daemon=True).start()
        return self.url

    def stop(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
