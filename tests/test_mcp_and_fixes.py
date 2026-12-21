"""Regression tests for MCP chat discovery, OAuth non-hang in agent/cloud/sandbox, mid-session MCP sandbox sync,
TLS context parity, and auto_title deletion safety."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from umivo import cli, control, mcp, mcp_oauth, server, session
from umivo.runtime import agent as rt_agent
from umivo.sandbox import mcp_bridge as sbx_bridge


def _start_401_oauth_server() -> tuple[ThreadingHTTPServer, str]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:
            pass

        def do_POST(self) -> None:
            _ = self.rfile.read(int(self.headers.get("Content-Length") or "0"))
            body = b'{"error": "unauthorized"}'
            self.send_response(401)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header(
                "WWW-Authenticate",
                'Bearer resource_metadata="https://mcp.figma.com/.well-known/oauth-protected-resource",scope="mcp:connect"',
            )
            self.end_headers()
            self.wfile.write(body)

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, f"http://127.0.0.1:{httpd.server_address[1]}/mcp"


def test_environment_advertises_mcp_cli_even_when_no_servers_configured(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("UMIVO_WEB_CLOUD", raising=False)
    env_text = session.environment(tmp_path)
    assert f"mcp cli: `{session.own_command()} mcp list|add NAME --url URL" in env_text
    assert "/mcp" in env_text
    assert "<mcp_servers>" not in session.context_block(tmp_path)

    monkeypatch.setenv("UMIVO_WEB_CLOUD", "1")
    cloud_env = session.environment(tmp_path)
    assert "OAuth loopback sign-in needs Desktop" in cloud_env


def test_mcp_cloud_mode_and_check_never_trigger_interactive_oauth_login(monkeypatch, capsys) -> None:
    httpd, url = _start_401_oauth_server()
    try:
        called_login: list[str] = []
        monkeypatch.setattr(mcp_oauth, "login", lambda *a, **k: called_login.append("login"))
        assert cli.main(["mcp", "add", "figma", "--url", url]) == 0
        capsys.readouterr()

        # `mcp check` must never hang on interactive OAuth login
        assert cli.main(["mcp", "check", "figma"]) == 1
        out = capsys.readouterr().out
        assert "✗ figma" in out and "HTTP 401" in out and not called_login

        # In cloud mode, `mcp tools` and `mcp login` fail fast without launching OAuth loopback
        monkeypatch.setenv("UMIVO_WEB_CLOUD", "1")
        assert cli.main(["mcp", "tools", "figma"]) == 1
        err = capsys.readouterr().err
        assert "cloud web sessions" in err and not called_login

        assert cli.main(["mcp", "login", "figma"]) == 2
        assert "cloud web sessions" in capsys.readouterr().err and not called_login
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_agent_tool_bash_sets_umivo_mcp_autologin_zero(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("UMIVO_MCP_AUTOLOGIN", raising=False)
    work = tmp_path / "work"
    work.mkdir()
    sdir = session.create(work, interactive=True)
    ag = rt_agent.Agent(sdir)
    ag.load_config()
    ag.log_to_stderr = False
    out = ag.tool_bash({"command": "echo AUTOLOGIN=$UMIVO_MCP_AUTOLOGIN"}, 1)
    assert "AUTOLOGIN=0" in out


def test_sandbox_mcp_bridge_opens_clients_with_autologin_false(monkeypatch) -> None:
    seen: list[dict[str, Any]] = []

    class DummyClient:
        def __enter__(self) -> "DummyClient":
            return self

        def __exit__(self, *args: Any) -> None:
            pass

        def tools(self) -> list[dict[str, Any]]:
            return []

    def fake_open(name: str, spec: dict[str, Any], timeout: float = 120.0, **kwargs: Any) -> DummyClient:
        seen.append({"name": name, "timeout": timeout, **kwargs})
        return DummyClient()

    monkeypatch.setattr(mcp, "open_client", fake_open)
    br = sbx_bridge.McpBridge(servers_loader=lambda: {"figma": {"url": "https://mcp.figma.com/mcp"}})
    try:
        reply = br._dispatch({"op": "tools", "server": "figma", "timeout": 15})
        assert reply == {"tools": []}
        assert seen and seen[0].get("autologin") is False
    finally:
        br.close()


def test_mcp_http_uses_auth_ssl_context(monkeypatch) -> None:
    sentinel = object()
    monkeypatch.setattr(mcp.auth, "ssl_context", lambda: sentinel)
    h = mcp.Http({"url": "https://example.com/mcp"}, "ex")
    # Inspect opener HTTPSHandler context
    opener = mcp._http_opener()
    https_handlers = [x for x in opener.handlers if hasattr(x, "_context")]
    assert https_handlers and https_handlers[0]._context is sentinel
    # Inspect _open_conn SSL context creation without opening a socket
    captured: dict[str, Any] = {}

    class FakeHTTPSConn:
        def __init__(self, host: str, port: int, *, timeout: float, context: Any) -> None:
            captured["context"] = context
            self.sock = None

        def close(self) -> None:
            pass

    monkeypatch.setattr(mcp.http.client, "HTTPSConnection", FakeHTTPSConn)
    h._open_conn("https", "example.com", 443)
    assert captured["context"] is sentinel


def test_mid_session_mcp_add_refreshes_open_controller_and_sandbox(tmp_path: Path) -> None:
    work = tmp_path / "work"
    work.mkdir()
    session.save_setting("mcp_servers", {})
    hub = server.Hub(work)
    sdir = session.create(work, interactive=True, overrides={
        "permission_mode": "default",
        "sandbox": {"mode": "workspace"},
    })
    ctl = hub.controller(sdir.name)
    try:
        ctl.fresh = False
        assert ctl.sandbox_session is not None
        assert ctl.sandbox_session.mcp_bridge is None

        # Add an MCP server mid-session and notify Hub
        session.save_setting("mcp_servers", {"demo": {"url": "http://127.0.0.1:9/mcp"}})
        hub.notify_mcp_changed()

        assert ctl.mcp_refresh is not None and "- demo" in ctl.mcp_refresh
        assert ctl.sandbox_session is not None and ctl.sandbox_session.mcp_bridge is not None
    finally:
        ctl.close()


def test_auto_title_ignores_vanished_session_dir(tmp_path: Path, monkeypatch) -> None:
    work = tmp_path / "work"
    work.mkdir()
    sdir = session.create(work, interactive=True)
    # Seed minimal journal so auto_title proceeds past early returns
    (sdir / "log").mkdir(parents=True, exist_ok=True)
    (sdir / "log" / "journal.jsonl").write_text(
        json.dumps({"kind": "user", "text": "hello world"}) + "\n"
        + json.dumps({"kind": "assistant", "text": "hi there"}) + "\n",
        encoding="utf-8",
    )

    class FakeProvider:
        def user(self, content: Any) -> dict[str, Any]:
            return {"role": "user", "content": content}

        def digest(self, resp: Any, stream: bool) -> tuple[list[Any], list[Any], str]:
            # Simulate session deletion while title call was in flight
            (sdir / "session.json").unlink(missing_ok=True)
            return [], [], "Generated Title"

        def close(self) -> None:
            pass

    monkeypatch.setattr(rt_agent.Agent, "start", lambda self: setattr(self, "provider", FakeProvider()))
    monkeypatch.setattr(rt_agent.Agent, "call_model", lambda self: {})
    assert session.auto_title(sdir) is None
