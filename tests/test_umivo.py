"""Tests for native Umivo (umivo.pro) integration: Google PKCE OAuth, Telegram phone-bot SSE,
profile/model sync, 5h/7d quota limits, Hub server routes, and CLI login/logout.
"""
from __future__ import annotations

import base64
import hashlib
import http.server
import io
import json
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from umivo import cli, connections, limits, session, ui, umivo_cloud as umivo
from umivo.runtime import auth, providers
from umivo.server import Hub


class _FakeUmivoServer:
    """In-process HTTP server emulating umivo.pro auth, SSE, gateway status, and /v1/models."""

    def __init__(self) -> None:
        self.expected_key = "umv_test_token_12345"
        self.exchange_requests: list[dict[str, Any]] = []
        self.logout_tokens: list[str] = []
        self.phone_events: list[tuple[str, dict[str, Any]]] = [
            ("verified", {"status": "verified", "exchange_code": "ph_exch_ok"}),
        ]
        self.status_code = 200
        self.status_payload: dict[str, Any] = {
            "ok": True,
            "user": {
                "id": "usr_1",
                "display_name": "Alex",
                "email": "alex@umivo.pro",
                "phone_e164": "+79991234567",
                "phone_display": "+7 (999) 123-45-67",
                "role": "user",
            },
            "subscription": {
                "plan_code": "pro",
                "plan_title": "Pro",
                "status": "active",
            },
            "quota": {
                "window_5h_used": 250,
                "window_5h_limit": 1000,
                "window_5h_used_usd": 1.25,
                "window_5h_limit_usd": 5.0,
                "window_5h_reset_at": "2030-01-01T05:00:00Z",
                "weekly_used": 600,
                "weekly_limit": 2000,
                "weekly_used_usd": 12.0,
                "weekly_limit_usd": 40.0,
                "weekly_reset_at": "2030-01-07T00:00:00Z",
            },
            "models": ["gpt-image-2.6-pro", "gpt-6.2-sol", "gpt-6.2-astra", "whisper-1"],
        }
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def _read_json(self) -> dict[str, Any]:
                length = int(self.headers.get("Content-Length") or "0")
                raw = self.rfile.read(length) if length > 0 else b"{}"
                return json.loads(raw.decode("utf-8"))

            def _send_json(self, code: int, payload: dict[str, Any]) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                parsed = urllib.parse.urlsplit(self.path)
                if parsed.path == "/v1/gateway/status":
                    auth_hdr = self.headers.get("Authorization") or ""
                    if auth_hdr != f"Bearer {outer.expected_key}":
                        self._send_json(401, {"error": {"message": "Invalid API key"}})
                        return
                    if outer.status_code != 200:
                        self._send_json(outer.status_code, {"error": {"message": "Upstream error"}})
                        return
                    payload = dict(outer.status_payload)
                    payload.setdefault("gateway_url", f"{outer.origin}/v1")
                    self._send_json(200, payload)
                    return

                if parsed.path == "/v1/models":
                    self._send_json(200, {
                        "object": "list",
                        "data": [
                            {"id": "gpt-image-2.6-pro"},
                            {"id": "gpt-6.2-sol"},
                            {"id": "gpt-6.2-astra"},
                            {"id": "tts-1"},
                        ],
                    })
                    return

                if parsed.path == "/api/v1/auth/phone/stream":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-cache")
                    self.end_headers()
                    for ev, data in outer.phone_events:
                        chunk = f"event: {ev}\ndata: {json.dumps(data)}\n\n".encode("utf-8")
                        self.wfile.write(chunk)
                        self.wfile.flush()
                    return

                self._send_json(404, {"error": "not found"})

            def do_POST(self) -> None:
                parsed = urllib.parse.urlsplit(self.path)
                if parsed.path == "/api/v1/auth/desktop/exchange":
                    body = self._read_json()
                    outer.exchange_requests.append(body)
                    if body.get("code") == "good_code":
                        self._send_json(200, {
                            "api_key": outer.expected_key,
                            "openai_gateway_url": f"{outer.origin}/v1",
                        })
                    else:
                        self._send_json(400, {"error": {"message": "Bad exchange code"}})
                    return

                if parsed.path == "/api/v1/auth/phone/start":
                    body = self._read_json()
                    self._send_json(200, {
                        "challenge_id": "chg_42",
                        "phone_e164": body.get("phone") or "+79991234567",
                        "phone_display": "+7 (999) 123-45-67",
                        "expires_in": 300,
                        "bot_username": "umivoai",
                        "bot_deep_link": "https://t.me/umivoai?start=p_chg_42",
                        "dev_mode": False,
                    })
                    return

                if parsed.path == "/api/v1/auth/phone/complete":
                    body = self._read_json()
                    if body.get("exchange_code") == "ph_exch_ok":
                        self._send_json(200, {
                            "ok": True,
                            "canvas_api_key": outer.expected_key,
                            "gateway_url": f"{outer.origin}/v1",
                        })
                    else:
                        self._send_json(400, {"error": {"message": "Invalid phone exchange code"}})
                    return

                if parsed.path == "/api/v1/auth/desktop/logout":
                    outer.logout_tokens.append(self.headers.get("Authorization") or "")
                    self._send_json(200, {"ok": True})
                    return

                self._send_json(404, {"error": "not found"})

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.origin = f"http://127.0.0.1:{self._server.server_address[1]}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


@pytest.fixture()
def fake_umivo(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("UMIVO_HOME", str(tmp_path / "fh"))
    monkeypatch.delenv("UMIVO_API_KEY", raising=False)
    srv = _FakeUmivoServer()
    monkeypatch.setenv("UMIVO_API_ORIGIN", srv.origin)
    monkeypatch.setenv("UMIVO_PUBLIC_ORIGIN", srv.origin)
    limits.clear_cache()
    try:
        yield srv
    finally:
        limits.clear_cache()
        srv.close()


def test_filter_chat_models_and_config_detection(fake_umivo: _FakeUmivoServer):
    assert umivo.filter_chat_models([
        "gpt-image-2.6-pro", "gpt-6.2-astra", "dall-e-3", "gpt-6.2-sol",
        "whisper-1", "tts-1", "text-embedding-3-large", "gpt-6.2-astra",
    ]) == ["gpt-6.2-astra", "gpt-6.2-sol"]
    assert umivo.pick_default_model(["gpt-image-2.6-mini", "gpt-6.2-sol"]) == "gpt-6.2-sol"

    cfg = {"provider": providers.CHAT, "api_base": f"{fake_umivo.origin}/v1", "api_key_env": "UMIVO_API_KEY"}
    assert umivo.is_umivo_config(cfg)
    assert ui.service_text(cfg) == "Umivo"
    assert "Umivo" in ui.PLAN_SERVICES


def test_google_pkce_oauth_login_and_activation(fake_umivo: _FakeUmivoServer):
    seen_start: dict[str, Any] = {}

    def fake_browser(start_url: str) -> None:
        parsed = urllib.parse.urlsplit(start_url)
        qs = urllib.parse.parse_qs(parsed.query)
        seen_start["path"] = parsed.path
        seen_start["qs"] = qs
        callback = qs["next"][0]
        state = qs["desktop_state"][0]

        def hit_callback() -> None:
            url = f"{callback}?code=good_code&state={urllib.parse.quote(state)}"
            with urllib.request.urlopen(url, timeout=5) as resp:
                assert resp.status == 200
                assert "Вход в Umivo выполнен" in resp.read().decode("utf-8")

        threading.Thread(target=hit_callback, daemon=True).start()

    info = umivo.login_google(open_browser=fake_browser, timeout=15.0)
    assert seen_start["path"] == "/api/v1/auth/google/start"
    assert seen_start["qs"]["client"] == ["desktop"]
    assert seen_start["qs"]["code_challenge_method"] == ["S256"]

    # Verify S256 PKCE challenge matches the verifier sent to /desktop/exchange.
    assert len(fake_umivo.exchange_requests) == 1
    verifier = fake_umivo.exchange_requests[0]["code_verifier"]
    expected_challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode("ascii")).digest()
    ).rstrip(b"=").decode("ascii")
    assert seen_start["qs"]["code_challenge"] == [expected_challenge]

    # Key, profile, and active connection are configured with chat model (not gpt-image-*).
    assert auth.Store().api_keys()["UMIVO_API_KEY"] == fake_umivo.expected_key
    assert info["default_model"] == "gpt-6.2-sol"
    assert info["models"] == ["gpt-6.2-sol", "gpt-6.2-astra"]
    assert umivo.profile_label() == "alex@umivo.pro · Pro"

    settings = session.read_settings()
    cid = settings["active_connection"]
    conn = settings["connections"][cid]
    assert conn["name"] == "Umivo"
    assert conn["config"]["api_base"] == f"{fake_umivo.origin}/v1"
    assert conn["config"]["api_key_env"] == "UMIVO_API_KEY"
    assert conn["config"]["model"] == "gpt-6.2-sol"
    assert "models" not in conn  # live showcase models remain dynamic via /v1/models

    cred = connections.credential(conn["config"])
    assert cred["ready"] is True
    assert cred["source"] == "sign-in"
    assert cred["detail"] == "alex@umivo.pro · Pro"

    # Model discovery filters out image/audio models automatically.
    discovered = ui._fetch_models(conn["config"])
    assert discovered == ["gpt-6.2-sol", "gpt-6.2-astra"]


def test_google_oauth_rejects_state_mismatch(fake_umivo: _FakeUmivoServer):
    def bad_browser(start_url: str) -> None:
        qs = urllib.parse.parse_qs(urllib.parse.urlsplit(start_url).query)
        callback = qs["next"][0]

        def hit_callback() -> None:
            url = f"{callback}?code=good_code&state=wrong_state"
            try:
                urllib.request.urlopen(url, timeout=5)
            except urllib.error.HTTPError as exc:
                assert exc.code == 400

        threading.Thread(target=hit_callback, daemon=True).start()

    with pytest.raises(umivo.UmivoError, match="state"):
        umivo.login_google(open_browser=bad_browser, timeout=10.0)
    assert "UMIVO_API_KEY" not in auth.Store().api_keys()


def test_telegram_phone_login_flow_and_expired_event(fake_umivo: _FakeUmivoServer):
    started = umivo.start_phone("+79991234567")
    assert started["challenge_id"] == "chg_42"
    assert started["bot_username"] == "umivoai"

    exchange_code = umivo.wait_phone_exchange(started["challenge_id"], timeout=10.0)
    assert exchange_code == "ph_exch_ok"

    info = umivo.complete_phone(exchange_code)
    assert info["api_key"] == fake_umivo.expected_key
    assert auth.Store().api_keys()["UMIVO_API_KEY"] == fake_umivo.expected_key
    assert session.read_settings()["api_key_env"] == "UMIVO_API_KEY"

    fake_umivo.phone_events = [("expired", {"status": "expired"})]
    with pytest.raises(umivo.UmivoError, match="истекло"):
        umivo.wait_phone_exchange("chg_expired", timeout=10.0)


def test_limits_reader_5h_and_7d_windows_and_logout(fake_umivo: _FakeUmivoServer):
    # Signed out before login
    signed_out = limits.read("umivo", fresh=True)
    assert signed_out is not None
    assert signed_out["state"] == "signed_out"

    # Signed in
    auth.Store().set_api_key("UMIVO_API_KEY", fake_umivo.expected_key)
    snap = limits.read("umivo", fresh=True)
    assert snap is not None
    assert snap["state"] == "ok"
    assert snap["plan"] == "Pro"
    assert snap["service"] == "Umivo"
    assert snap["source"] == "Umivo"
    assert snap["manage"] == f"{fake_umivo.origin}/account/"
    assert len(snap["windows"]) == 2
    w5h, w7d = snap["windows"]
    assert w5h["minutes"] == 300
    assert w5h["used_percent"] == 25.0
    assert isinstance(w5h["resets_at"], float) and w5h["resets_at"] > 0
    assert w7d["minutes"] == 10080
    assert w7d["used_percent"] == 30.0
    assert isinstance(w7d["resets_at"], float) and w7d["resets_at"] > 0

    # Logout revokes key on server and removes local state
    assert umivo.logout() is True
    assert fake_umivo.logout_tokens == [f"Bearer {fake_umivo.expected_key}"]
    assert "UMIVO_API_KEY" not in auth.Store().api_keys()
    assert not umivo.profile_path().exists()
    assert limits.read("umivo", fresh=True)["state"] == "signed_out"


def test_hub_umivo_phone_and_google_signin(fake_umivo: _FakeUmivoServer, tmp_path: Path):
    hub = Hub(tmp_path)

    # Phone sign-in via Hub
    st = hub.sign_in_umivo_phone("+79991234567")
    assert st["mode"] == "phone"
    assert st["bot"] == "umivoai"
    assert st["url"] == "https://t.me/umivoai?start=p_chg_42"

    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        cur = hub.settings(tmp_path)["signin"]
        if cur and (cur.get("done") or cur.get("error")):
            break
        time.sleep(0.05)
    cur = hub.settings(tmp_path)["signin"]
    assert cur is not None and cur.get("done") is True, cur
    assert cur.get("error") is None

    umivo_cred = next(c for c in hub.credentials() if c["id"] == "umivo")
    assert umivo_cred["present"] is True
    assert umivo_cred["source"] == "sign-in"
    assert umivo_cred["detail"] == "alex@umivo.pro · Pro"

    # Sign out via Hub
    hub.sign_out("umivo")
    umivo_cred = next(c for c in hub.credentials() if c["id"] == "umivo")
    assert umivo_cred["present"] is False


def test_cli_login_and_logout_umivo(fake_umivo: _FakeUmivoServer, monkeypatch: pytest.MonkeyPatch, capsys):
    # API key mode via stdin
    monkeypatch.setattr("sys.stdin", io.StringIO(fake_umivo.expected_key + "\n"))
    assert cli.main(["login", "umivo", "--api-key"]) == 0
    out = capsys.readouterr().out
    assert "Выполнен вход в Umivo" in out
    assert "alex@umivo.pro" in out
    assert auth.Store().api_keys()["UMIVO_API_KEY"] == fake_umivo.expected_key

    # Logout via CLI
    assert cli.main(["logout", "umivo"]) == 0
    out = capsys.readouterr().out
    assert "Вышли из Umivo" in out
    assert "UMIVO_API_KEY" not in auth.Store().api_keys()

    # Phone mode via CLI
    monkeypatch.setattr("webbrowser.open", lambda url: True)
    assert cli.main(["login", "umivo", "--phone", "+79991234567"]) == 0
    out = capsys.readouterr().out
    assert "t.me/umivoai" in out
    assert "Выполнен вход в Umivo" in out
    assert auth.Store().api_keys()["UMIVO_API_KEY"] == fake_umivo.expected_key


import test_web_e2e as e2e
from test_server import Client

chrome_page = e2e.chrome_page


@pytest.mark.parametrize("browser_language", [None], indirect=True)
def test_web_ui_umivo_signin_and_5h_7d_limits(fake_umivo: _FakeUmivoServer, chrome_page, tmp_path: Path):
    from umivo import server

    web_client = Client(tmp_path / "project")
    try:
        chrome_page.navigate(server.address(web_client.httpd, web_client.hub))
        chrome_page.wait_for("Boolean(document.querySelector('.umivo-welcome-card .umivo-google-btn'))")
        assert chrome_page.eval("document.documentElement.lang") == "ru-RU"
        assert "Войти в Umivo" in chrome_page.eval("document.querySelector('.welcome-title').textContent")
        assert "Войти через Google" in chrome_page.eval("document.querySelector('.umivo-google-btn').textContent")

        # Sign in directly from the Welcome screen by phone through @umivoai SSE flow
        chrome_page.eval(
            "window.open = () => null; "
            "document.querySelector('.umivo-welcome-phone input[type=tel]').value = '+79991234567'; "
            "document.querySelector('.umivo-welcome-phone button').click()"
        )
        chrome_page.wait_for(
            "Boolean(document.querySelector('.welcome-title')) && "
            "!document.querySelector('.umivo-welcome-card')",
            timeout=15,
        )

        # Open Settings -> Usage and verify Umivo 5h and 7d quota rings render (Russian default out of the box)
        chrome_page.eval("void openSettings('usage')")
        chrome_page.wait_for("document.querySelectorAll('#dialog .usage-limit').length === 2", timeout=15)
        ru_rows = chrome_page.eval(
            "[...document.querySelectorAll('#dialog .usage-limit')]"
            ".map(r => [r.querySelector('.what b').textContent, r.querySelector('.left').textContent])"
        )
        assert ru_rows == [["Лимит 5 ч", "Осталось 75%"], ["Недельный лимит", "Осталось 70%"]]
        assert "Pro" in chrome_page.eval("document.querySelector('#dialog .usage-limit-head').textContent")

        # Switch to English and verify English labels as well
        chrome_page.eval("umivoLanguage('en'); void openSettings('usage')")
        chrome_page.wait_for("document.querySelectorAll('#dialog .usage-limit').length === 2", timeout=15)
        rows = chrome_page.eval(
            "[...document.querySelectorAll('#dialog .usage-limit')]"
            ".map(r => [r.querySelector('.what b').textContent, r.querySelector('.left').textContent])"
        )
        assert rows == [["5h limit", "75% left"], ["Weekly limit", "70% left"]]
    finally:
        web_client.close()


def test_flash_defaults_only_affect_new_connections(tmp_path, monkeypatch):
    monkeypatch.setenv("UMIVO_HOME", str(tmp_path / "home"))
    assert umivo.default_effort("minimax-m4") == "low"
    umivo.activate_connection(gateway_url="https://umivo.pro/v1")
    assert session.read_settings()["reasoning_effort"] == "none"
    assert session.new_config(tmp_path, interactive=True)["reasoning_effort"] == "none"
    session.save_setting("reasoning_effort", "low")
    umivo.activate_connection(gateway_url="https://umivo.pro/v1")
    assert session.read_settings()["reasoning_effort"] == "low"


def test_deepseek_responses_migration_and_admin_badges_in_picker(tmp_path: Path, monkeypatch, chrome_page):
    """Preserve the existing migration and render provider badges in the model picker."""
    from umivo import server
    from umivo.runtime import agent as agent_mod, providers

    assert umivo.DEFAULT_MODEL == "deepseek-v4.1-flash-1214"
    assert umivo.DEFAULT_EFFORT == "low"
    assert umivo.pick_default_model(["gpt-6.3-astra", "deepseek-v4.1-flash-1214"]) == "deepseek-v4.1-flash-1214"

    # Legacy saved Umivo connection (openai-chat + auto-forced xhigh) migrates once to openai-responses + low,
    # while subsequent manual user changes to xhigh are preserved.
    session.write_settings({
        "active_connection": "umivo",
        "provider": "openai-chat",
        "api_base": "https://umivo.pro/v1",
        "api_key_env": "UMIVO_API_KEY",
        "model": "minimax-m4",
        "reasoning_effort": "xhigh",
        "connections": {
            "umivo": {
                "name": "Umivo",
                "config": {
                    "provider": "openai-chat",
                    "api_base": "https://umivo.pro/v1",
                    "api_key_env": "UMIVO_API_KEY",
                    "auth": "api_key",
                    "model": "minimax-m4",
                    "reasoning_effort": "xhigh",
                },
            },
        },
    })
    assert umivo.migrate_saved_connection() is True
    migrated = session.read_settings()
    assert migrated["provider"] == providers.RESPONSES
    assert migrated["reasoning_effort"] == "low"
    assert migrated["connections"]["umivo"]["config"]["provider"] == providers.RESPONSES
    assert migrated["connections"]["umivo"]["config"]["reasoning_effort"] == "low"
    # Second run is a no-op even if the user later manually selects xhigh
    migrated["reasoning_effort"] = "xhigh"
    migrated["connections"]["umivo"]["config"]["reasoning_effort"] = "xhigh"
    session.write_settings(migrated)
    assert umivo.migrate_saved_connection() is False
    assert session.read_settings()["reasoning_effort"] == "xhigh"

    # Upgrading from umivo_perf_v1 (deepseek-v4.1-flash-1214 + medium) migrates once to low under umivo_perf_v2.
    session.write_settings({
        "umivo_perf_v1": True,
        "active_connection": "umivo",
        "provider": providers.RESPONSES,
        "api_base": "https://umivo.pro/v1",
        "api_key_env": "UMIVO_API_KEY",
        "model": "deepseek-v4.1-flash-1214",
        "reasoning_effort": "medium",
        "connections": {
            "umivo": {
                "name": "Umivo",
                "config": {
                    "provider": providers.RESPONSES,
                    "api_base": "https://umivo.pro/v1",
                    "api_key_env": "UMIVO_API_KEY",
                    "auth": "api_key",
                    "model": "deepseek-v4.1-flash-1214",
                    "reasoning_effort": "medium",
                },
            },
        },
    })
    assert umivo.migrate_saved_connection() is True
    assert session.read_settings()["reasoning_effort"] == "low"
    assert session.read_settings()[umivo.PERF_MIGRATION_FLAG] is True

    # Browser screenshot pruner removes old harness screenshot images while leaving user uploads untouched
    items = [
        {"type": "message", "role": "user", "content": [
            {"type": "input_text", "text": "User uploaded photo"},
            {"type": "input_image", "image_url": "data:image/png;base64,USERDATA"},
        ]},
        {"type": "message", "role": "user", "content": [
            {"type": "input_text", "text": "[harness] Browser screenshot(s) (shot1.png):"},
            {"type": "input_image", "image_url": "data:image/png;base64,HUGESHOT1"},
        ]},
    ]
    assert agent_mod._prune_old_browser_screenshots(items) == 1
    assert len(items[0]["content"]) == 2  # user photo untouched
    assert len(items[1]["content"]) == 1 and "omitted" in items[1]["content"][0]["text"]

    # Reset settings for the badge + picker test below
    session.write_settings({})

    class BadgeHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:
            pass

        def do_GET(self) -> None:
            if self.path == "/v1/models":
                body = json.dumps({
                    "object": "list",
                    "data": [
                        {"id": "deepseek-v4.1-flash-1214", "umivo_badge": "Рекомендуем"},
                        {"id": "gpt-6.3-astra", "umivo_badge": "Умнейшая"},
                    ],
                }).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), BadgeHandler)
    origin = f"http://127.0.0.1:{srv.server_address[1]}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("UMIVO_API_ORIGIN", origin)
    monkeypatch.setenv("UMIVO_PUBLIC_ORIGIN", origin)
    monkeypatch.setenv("UMIVO_API_KEY", "umv_test_badges")
    ui.invalidate_models_cache()
    try:
        umivo.activate_connection(gateway_url=f"{origin}/v1")
        cfg = session.new_config(tmp_path, interactive=True)
        assert cfg["provider"] == providers.RESPONSES
        assert cfg["model"] == "deepseek-v4.1-flash-1214"
        assert cfg["reasoning_effort"] == "low"

        reply = ui.models_reply(cfg, refresh=True)
        assert reply["models"] == ["deepseek-v4.1-flash-1214", "gpt-6.3-astra"]
        assert reply["badges"] == {"deepseek-v4.1-flash-1214": "Рекомендуем", "gpt-6.3-astra": "Умнейшая"}
        cached = ui.cached_models_reply(cfg)
        assert cached is not None and cached["badges"] == reply["badges"]

        web_client = Client(tmp_path / "project")
        try:
            chrome_page.navigate(server.address(web_client.httpd, web_client.hub))
            chrome_page.wait_for("Boolean(document.getElementById('model') && !document.getElementById('model').hidden)")
            chrome_page.eval("document.getElementById('model').click()")
            chrome_page.wait_for("document.querySelectorAll('.pop.models .model-badge').length === 2", timeout=10)
            badges = chrome_page.eval(
                "[...document.querySelectorAll('.pop.models .model-list button')].map(b => ["
                "b.title, b.querySelector('.model-badge')?.textContent || ''])"
            )
            assert badges == [
                ["deepseek-v4.1-flash-1214", "Рекомендуем"],
                ["gpt-6.3-astra", "Умнейшая"],
            ]
        finally:
            web_client.close()
    finally:
        srv.shutdown()
        srv.server_close()


def test_deepseek_v41_flash_metadata_pricing_efforts_and_reasoning_text_stream(tmp_path: Path):
    """DeepSeek V4.1 Flash 1214 has 1M context, image+text modalities, pricing, none/low/medium/max efforts,
    and streams `response.reasoning_text.delta` through Agent, SessionController, Interactive, and JsonEvents."""
    import io
    from umivo import control
    from umivo.runtime import agent as agent_mod

    # 1. Context window, metadata, pricing, and date-snapshot fallback
    assert session.context_window("deepseek-v4.1-flash-1214") == 1_048_576
    assert session.context_window("deepseek-v4.1-flash-0315") == 1_048_576
    meta = session.model_metadata("deepseek-v4.1-flash-1214")
    assert meta["context_window"] == 1_048_576
    assert meta["input_modalities"] == ["image", "text"]
    assert meta["reasoning"] is True
    assert agent_mod.lookup_pricing("deepseek-v4.1-flash-1214") is not None
    assert agent_mod.lookup_pricing("deepseek-v4.1-flash-0315") is not None

    # 2. Efforts on Umivo include `none` (Off) alongside low/medium/max, and fit_effort never auto-picks `none`
    cfg = {"api_base": "https://umivo.pro/v1", "model": "deepseek-v4.1-flash-1214", "provider": "openai-responses"}
    assert session.model_efforts(cfg, "deepseek-v4.1-flash-1214") == ["none", "low", "medium", "max"]
    assert session.fit_effort("high", session.model_efforts(cfg, "deepseek-v4.1-flash-1214")) == "medium"
    assert session.fit_effort("xhigh", session.model_efforts(cfg, "deepseek-v4.1-flash-1214")) == "max"
    assert session.SERVICES["umivo"]["model"] == "deepseek-v4.1-flash-1214"

    # 3. Local cost accounting works for deepseek-v4.1-flash-1214
    sdir = tmp_path / "sess"
    sdir.mkdir()
    (sdir / "config.json").write_text(json.dumps({**agent_mod.DEFAULT_CONFIG, "model": "deepseek-v4.1-flash-1214"}))
    ag = agent_mod.Agent(sdir)
    ag.load_config()
    ag.account({
        "usage": {
            "input_tokens": 10_000,
            "input_tokens_details": {"cached_tokens": 8_000},
            "output_tokens": 2_000,
        }
    })
    assert ag.meta.get("cost_known", True) is True
    assert ag.meta["cost_usd"] > 0

    # 4. Agent._on_stream captures response.reasoning_text.delta / done and deduplicates if summary already arrived
    observed: list[tuple[str, dict[str, Any]]] = []
    ag.observer = lambda kind, data: observed.append((kind, data))
    ag._req = 1
    ag._on_stream("response.reasoning_text.delta", {"delta": "Step 1: check"})
    ag._on_stream("response.reasoning_text.delta", {"delta": " inputs."})
    ag._on_stream("response.reasoning_text.done", {"text": "Step 1: check inputs."})
    assert ag._pending_summaries == ["Step 1: check inputs."]
    assert any(k == "stream" and d.get("event") == "response.reasoning_text.delta" for k, d in observed)

    # Dedup: once summary delta is seen in a call, raw reasoning_text deltas are ignored
    ag._pending_summaries.clear()
    observed.clear()
    ag._saw_reasoning_summary = False
    ag._on_stream("response.reasoning_summary_text.delta", {"delta": "**Summary**\nBody"})
    ag._on_stream("response.reasoning_text.delta", {"delta": "Duplicate raw thought"})
    ag._on_stream("response.reasoning_text.done", {})
    ag._on_stream("response.reasoning_summary_part.done", {})
    assert ag._pending_summaries == ["**Summary**\nBody"]
    assert not any(d.get("event") == "response.reasoning_text.delta" for _, d in observed)

    # 5. JsonEvents streams response.reasoning_text.delta as {"type": "reasoning"}
    buf = io.StringIO()
    je = ui.JsonEvents(buf)
    je("stream", {"event": "response.reasoning_text.delta", "data": {"delta": "thinking..."}})
    assert json.loads(buf.getvalue().strip()) == {"type": "reasoning", "delta": "thinking..."}

    # 6. Controller.observe forwards response.reasoning_text.delta & done to web/ACP subscribers
    emitted: list[dict[str, Any]] = []
    ctrl = object.__new__(control.Controller)
    ctrl.retry = None
    ctrl.emit = emitted.append
    ctrl.observe("stream", {"event": "response.reasoning_text.delta", "data": {"delta": "plan"}})
    ctrl.observe("stream", {"event": "response.reasoning_text.done", "data": {}})
    assert emitted == [{"type": "reasoning", "delta": "plan"}, {"type": "block_end"}]

