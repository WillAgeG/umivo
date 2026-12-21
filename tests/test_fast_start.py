"""Tests for 1-RTT new-chat startup, optimistic UI deduplication, and HTTP keep-alive reuse."""
from __future__ import annotations

import http.server
import pytest
import json
import threading
import time

from fake_providers import FakeChat
from test_server import Client
from umivo import session
from umivo.runtime import agent as runtime
from umivo.runtime import providers
from umivo.web_gateway import SESSION_CACHE_TTL_S


def test_post_sessions_with_inline_message_starts_in_one_rtt_and_replays_from_zero(tmp_path, monkeypatch):
    srv = FakeChat([{"content": "Привет! Чем помочь?"}])
    try:
        work = tmp_path / "work"
        work.mkdir()
        session.set_trust(work, True)
        session.save_setting("provider", "openai-chat")
        session.save_setting("api_base", srv.url)
        session.save_setting("api_key_env", "OPENAI_API_KEY")
        session.save_setting("model", "gpt-6.2-sol")
        monkeypatch.setenv("OPENAI_API_KEY", "sk-test")

        client = Client(work)
        try:
            status, made = client.request("/api/sessions", {
                "reasoning_effort": "low",
                "message": {"mode": "steer", "text": "привет"},
            })
            assert status == 200, made
            assert made["id"]
            assert made["result"] == "started"
            assert made["asset_ticket"]
            assert made["state"]["reasoning_effort"] == "low"

            # Wait for the turn to complete
            ctrl = client.hub.controller(made["id"])
            deadline = time.monotonic() + 10.0
            while ctrl.busy and time.monotonic() < deadline:
                time.sleep(0.02)
            assert not ctrl.busy

            # Replay from seq=0 must contain the initial user event and streamed assistant reply
            replayed = ctrl.replay_after(0)
            assert replayed is not None
            types = [ev["type"] for ev in replayed]
            assert "user" in types
            assert "turn_end" in types
            assert any(ev.get("type") == "text" and "Привет" in str(ev.get("delta") or "") for ev in replayed)
        finally:
            client.close()
    finally:
        srv.close()


def test_post_sessions_cleans_up_empty_session_when_inline_message_fails(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    session.set_trust(work, True)

    client = Client(work)
    try:
        before = len(session.all_sessions())
        status, err = client.request("/api/sessions", {
            "message": {"mode": "steer", "text": "   "},
        })
        assert status == 409, err
        assert len(session.all_sessions()) == before
    finally:
        client.close()


import test_web_e2e as _e2e  # noqa: E402
chrome_page = _e2e.chrome_page


def test_browser_new_chat_uses_1rtt_and_optimistic_ui_without_duplicate_bubble(tmp_path, chrome_page, monkeypatch):
    from umivo import server

    srv = FakeChat([{"content": "Привет! Чем помочь?"}])
    work = tmp_path / "work"
    work.mkdir()
    session.set_trust(work, True)
    session.save_setting("provider", "openai-chat")
    session.save_setting("api_base", srv.url)
    session.save_setting("api_key_env", "OPENAI_API_KEY")
    session.save_setting("model", "gpt-6.2-sol")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")

    httpd, hub = server.make_server(work, port=0)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        chrome_page.navigate(server.address(httpd, hub))
        chrome_page.wait_for("Boolean(view.overview)")
        # Intercept fetch calls to count exact HTTP roundtrips triggered on Enter!
        chrome_page.eval("""(() => {
          window.__calls = [];
          const orig = window.fetch.bind(window);
          window.fetch = (input, init) => {
            const url = typeof input === 'string' ? input : input.url;
            const method = (init && init.method) || 'GET';
            window.__calls.push(method + ' ' + url.split('?')[0]);
            return orig(input, init);
          };
        })()""")
        chrome_page.eval("""(() => {
          const box = document.getElementById('input');
          box.value = 'привет';
          box.dispatchEvent(new Event('input', { bubbles: true }));
          send('steer');
        })()""")
        # Optimistic bubble must exist immediately, and turn must finish with reply
        chrome_page.wait_for("document.querySelectorAll('#log .you').length >= 1")
        chrome_page.wait_for("view.session !== null && !view.state?.busy && document.querySelector('#log .say')?.textContent.includes('Привет')")
        user_bubbles = chrome_page.eval("document.querySelectorAll('#log .you').length")
        assert user_bubbles == 1, f"Duplicate user bubble detected: {user_bubbles}"
        sid = chrome_page.eval("view.session")
        calls = chrome_page.eval("window.__calls")
        assert "POST /api/sessions" in calls
        assert f"GET /api/sessions/{sid}" not in calls, f"Unexpected GET session RTT: {calls}"
        assert not any(c.endswith("/message") for c in calls), f"Unexpected separate /message RTT: {calls}"
        assert not any(c.endswith("/config") for c in calls), f"Unexpected separate /config RTT: {calls}"
    finally:
        httpd.shutdown()
        httpd.server_close()
        srv.close()


def test_providers_keepalive_reuses_tcp_connection_across_requests(tmp_path):
    client_ports: list[int] = []

    class KeepAliveHandler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self):  # noqa: N802
            n = int(self.headers.get("Content-Length") or 0)
            if n:
                self.rfile.read(n)
            client_ports.append(self.client_address[1])
            body = json.dumps({
                "id": "chatcmpl-ka",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 1},
            }).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), KeepAliveHandler)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        ag = runtime.Agent(tmp_path)
        url = f"http://127.0.0.1:{port}/v1/chat/completions"
        r1 = providers._post(ag, url, {"Content-Type": "application/json"}, {"stream": False}, lambda r: {})
        r2 = providers._post(ag, url, {"Content-Type": "application/json"}, {"stream": False}, lambda r: {})
        assert r1["id"] == "chatcmpl-ka" and r2["id"] == "chatcmpl-ka"
        assert len(client_ports) == 2
        assert client_ports[0] == client_ports[1], f"Expected reused TCP port, got {client_ports}"
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_gateway_session_cache_ttl_is_25s():
    assert SESSION_CACHE_TTL_S == 25.0


def test_index_html_cache_busts_js_and_css_assets():
    from umivo import server

    html = server.themed(server.STATIC["/"][0]).decode("utf-8")
    assert f'/app.js?v={server.STATIC_VER}"' in html
    assert f'/app.css?v={server.STATIC_VER}"' in html


def test_overview_includes_cached_models_without_network_io(tmp_path, monkeypatch):
    from umivo import ui

    work = tmp_path / "work"
    work.mkdir()
    session.set_trust(work, True)
    session.save_setting("provider", "openai-chat")
    session.save_setting("api_base", "https://models-cache-test.example/v1")
    session.save_setting("api_key_env", "OPENAI_API_KEY")
    session.save_setting("model", "gpt-6.2-sol")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")

    fresh = session.new_config(work, interactive=True)
    ui.invalidate_models_cache(fresh)

    client = Client(work)
    try:
        status, before = client.request("/api/state")
        assert status == 200
        assert "cached_models" not in before

        # Populate process model cache directly without network I/O
        with ui._models_lock:
            ui._models_seen[ui.models_key(fresh)] = (time.time(), ["gpt-6.2-sol", "gemini-4-hydrogen"])

        status, after = client.request("/api/state")
        assert status == 200
        assert after["cached_models"] == ["gpt-6.2-sol", "gemini-4-hydrogen"]
        assert "gpt-6.2-sol" in after["cached_model_efforts"]
    finally:
        ui.invalidate_models_cache(fresh)
        client.close()


def test_browser_model_picker_opens_instantly_from_cache_across_sessions_and_reload(tmp_path, chrome_page, monkeypatch):
    from umivo import server, ui

    models = ["gpt-6.2-sol", "gemini-4-hydrogen", "claude-opus-5.5"]
    monkeypatch.setattr(ui, "models_now", lambda cfg: list(models))
    monkeypatch.setattr(ui, "list_models", lambda cfg: list(models))

    work = tmp_path / "work"
    work.mkdir()
    session.set_trust(work, True)
    session.save_setting("provider", "openai-chat")
    session.save_setting("api_base", "https://instant-picker.example/v1")
    session.save_setting("api_key_env", "OPENAI_API_KEY")
    session.save_setting("model", "gpt-6.2-sol")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")

    httpd, hub = server.make_server(work, port=0)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        url = server.address(httpd, hub)
        chrome_page.navigate(url)
        chrome_page.wait_for("Array.isArray(view.models) && view.models.length === 3")

        # Block all future /models network requests completely
        chrome_page.eval("""(() => {
          const orig = window.fetch.bind(window);
          window.fetch = (input, init) => {
            const u = typeof input === 'string' ? input : input.url;
            if (/\\/models(?:\\?|$)/.test(u)) return new Promise(() => {});
            return orig(input, init);
          };
        })()""")

        # Create & open a session, then switch back to New conversation: picker must open at 0 ms with all 3 models
        chrome_page.eval("ensureSession()")
        chrome_page.wait_for("Boolean(view.session)")
        chrome_page.eval("pickModelAndEffort()")
        shown_in_session = chrome_page.eval("[...document.querySelectorAll('.model-list button')].map(b => b.title)")
        assert set(shown_in_session) == set(models)
        assert not chrome_page.eval("Boolean(document.querySelector('.model-list .empty'))")

        chrome_page.eval("closeMenus(); clearSession(); pickModelAndEffort()")
        shown_in_new = chrome_page.eval("[...document.querySelectorAll('.model-list button')].map(b => b.title)")
        assert set(shown_in_new) == set(models)

        # Verify localStorage survives a full reload even when /models hangs and backend cache is empty
        ui.invalidate_models_cache()
        chrome_page.call("Page.addScriptToEvaluateOnNewDocument", {
            "source": """(() => {
              const orig = window.fetch.bind(window);
              window.fetch = (input, init) => {
                const u = typeof input === 'string' ? input : input.url;
                if (/\\/models(?:\\?|$)/.test(u)) return new Promise(() => {});
                return orig(input, init);
              };
            })();"""
        })
        chrome_page.navigate(url)
        chrome_page.wait_for("Boolean(view.overview)")
        chrome_page.eval("pickModelAndEffort()")
        shown_after_reload = chrome_page.eval("[...document.querySelectorAll('.model-list button')].map(b => b.title)")
        assert set(shown_after_reload) == set(models)
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_browser_optimistic_model_and_effort_switch_syncs_before_send(tmp_path, chrome_page, monkeypatch):
    from umivo import server, ui

    srv = FakeChat([{"content": "Ок, работаю на новой модели!"}])
    models = ["gpt-6.2-sol", "gemini-4-hydrogen"]
    monkeypatch.setattr(ui, "models_now", lambda cfg: list(models))
    monkeypatch.setattr(ui, "list_models", lambda cfg: list(models))

    work = tmp_path / "work"
    work.mkdir()
    session.set_trust(work, True)
    session.save_setting("provider", "openai-chat")
    session.save_setting("api_base", srv.url)
    session.save_setting("api_key_env", "OPENAI_API_KEY")
    session.save_setting("model", "gpt-6.2-sol")
    session.save_setting("reasoning_effort", "high")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")

    httpd, hub = server.make_server(work, port=0)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        chrome_page.navigate(server.address(httpd, hub))
        chrome_page.wait_for("Array.isArray(view.models) && view.models.length === 2")
        chrome_page.eval("ensureSession()")
        chrome_page.wait_for("Boolean(view.session && view.state)")
        sid = chrome_page.eval("view.session")

        # Gate POST /config so it stays in-flight until we explicitly release it
        chrome_page.eval("""(() => {
          window.__configReleases = [];
          window.__messagePosted = false;
          const orig = window.fetch.bind(window);
          window.fetch = (input, init) => {
            const u = typeof input === 'string' ? input : input.url;
            if (u.includes('/config')) {
              return new Promise((resolve) => {
                window.__configReleases.push(() => resolve(orig(input, init)));
              });
            }
            if (u.includes('/message')) window.__messagePosted = true;
            return orig(input, init);
          };
        })()""")

        # Pick new model and effort while /config is blocked
        chrome_page.eval("chooseModel('gemini-4-hydrogen'); setEffort('low');")
        # UI must update at 0 ms before /config resolves!
        assert chrome_page.eval("modelNow()") == "gemini-4-hydrogen"
        assert chrome_page.eval("effortNow()") == "low"
        assert "Gemini 4 Hydrogen" in chrome_page.eval("document.getElementById('model').textContent")

        # Even if a stale SSE state event arrives mid-flight, optimistic overlay prevents flicker
        chrome_page.eval("setState({ ...view.state, model: 'gpt-6.2-sol', reasoning_effort: 'high' })")
        assert chrome_page.eval("modelNow()") == "gemini-4-hydrogen"
        assert chrome_page.eval("effortNow()") == "low"

        # Send a message while /config is still in-flight: optimistic bubble renders at 0 ms,
        # but POST /message waits for queued config sync so backend runs the newly chosen model!
        chrome_page.eval("""(() => {
          const box = document.getElementById('input');
          box.value = 'проверка модели';
          box.dispatchEvent(new Event('input', { bubbles: true }));
          send('steer');
        })()""")
        chrome_page.wait_for("document.querySelectorAll('#log .you').length === 1")
        assert chrome_page.eval("window.__messagePosted") is False

        # Release both queued /config requests in order
        chrome_page.wait_for("window.__configReleases.length >= 1")
        chrome_page.eval("window.__configReleases.shift()()")
        chrome_page.wait_for("window.__configReleases.length >= 1")
        chrome_page.eval("window.__configReleases.shift()()")

        chrome_page.wait_for("!view.state?.busy && document.querySelector('#log .say')?.textContent.includes('новой модели')")
        ctrl = hub.controller(sid)
        assert ctrl.agent.cfg["model"] == "gemini-4-hydrogen"
        assert ctrl.agent.cfg["reasoning_effort"] == "low"
        assert srv.requests[-1]["model"] == "gemini-4-hydrogen"
    finally:
        httpd.shutdown()
        httpd.server_close()
        srv.close()


def test_browser_limits_open_instantly_from_cache_without_waiting_for_settings_or_limits(tmp_path, chrome_page, monkeypatch):
    from umivo import limits, server, ui

    calls = {"n": 0}
    monkeypatch.setattr(ui, "models_now", lambda cfg: ["gpt-6.2-sol"])
    monkeypatch.setattr(ui, "list_models", lambda cfg: ["gpt-6.2-sol"])

    def fake_umivo_limits():
        calls["n"] += 1
        used_5h = 25.0 if calls["n"] == 1 else 30.0
        return {
            "state": "ok",
            "service": "Umivo",
            "plan": "Pro",
            "source": "Umivo",
            "windows": [
                {"id": "primary", "minutes": 300, "used_percent": used_5h, "resets_at": time.time() + 7200},
                {"id": "secondary", "minutes": 10080, "used_percent": 10.0, "resets_at": time.time() + 86400},
            ],
        }

    limits.clear_cache()
    monkeypatch.setitem(limits.READERS, "umivo", fake_umivo_limits)
    monkeypatch.setenv("UMIVO_API_KEY", "umv_test_key")

    work = tmp_path / "work"
    work.mkdir()
    session.set_trust(work, True)
    session.save_setting("provider", "openai-chat")
    session.save_setting("api_base", "https://umivo.pro/v1")
    session.save_setting("api_key_env", "UMIVO_API_KEY")
    session.save_setting("model", "gpt-6.2-sol")

    httpd, hub = server.make_server(work, port=0)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        url = server.address(httpd, hub)
        chrome_page.navigate(url)
        chrome_page.wait_for("Boolean(window.umivoLimitsCache?.read()?.items?.length)")
        assert "75%" in chrome_page.eval("document.getElementById('service-card').textContent")

        # Expire backend cache so next live fetch returns 30% used (70% left),
        # and block BOTH /api/settings and /api/workbench/limits in browser!
        limits.clear_cache()
        chrome_page.eval("""(() => {
          window.__releaseLimits = [];
          const orig = window.fetch.bind(window);
          window.fetch = (input, init) => {
            const u = typeof input === 'string' ? input : input.url;
            if (u.includes('/api/settings')) return new Promise(() => {});
            if (u.includes('/api/workbench/limits')) {
              return new Promise((resolve) => {
                window.__releaseLimits.push(() => resolve(orig(input, init)));
              });
            }
            return orig(input, init);
          };
        })()""")

        chrome_page.eval("void openSettings('usage')")
        # Must render cached 75% / 90% immediately (0 ms) without waiting for /api/settings or /api/workbench/limits!
        chrome_page.wait_for("document.querySelector('.usage-limits')?.textContent.includes('75%')")
        text_cached = chrome_page.eval("document.querySelector('.usage-limits').textContent")
        assert "75%" in text_cached and "90%" in text_cached
        assert "Загрузка" not in text_cached and "Loading" not in text_cached

        # Release background SWR revalidation: updates smoothly to 70% in both views.
        chrome_page.wait_for("window.__releaseLimits.length >= 1")
        chrome_page.eval("window.__releaseLimits.shift()()")
        chrome_page.wait_for("document.querySelector('.usage-limits')?.textContent.includes('70%')")
        chrome_page.wait_for("document.getElementById('service-card').textContent.includes('70%')")
        assert "70%" in chrome_page.eval("document.getElementById('service-card').textContent")

        # Reload page with /api/workbench/limits blocked: sidebar ring + card hydrate immediately from localStorage!
        chrome_page.call("Page.addScriptToEvaluateOnNewDocument", {
            "source": """(() => {
              const orig = window.fetch.bind(window);
              window.fetch = (input, init) => {
                const u = typeof input === 'string' ? input : input.url;
                if (u.includes('/api/workbench/limits')) return new Promise(() => {});
                return orig(input, init);
              };
            })();"""
        })
        chrome_page.navigate(url)
        chrome_page.wait_for("Boolean(view.overview) && document.getElementById('service-card').textContent.includes('70%')")
        assert chrome_page.eval("Boolean(document.querySelector('#service .quota-ring'))") is True
    finally:
        limits.clear_cache()
        httpd.shutdown()
        httpd.server_close()


@pytest.mark.parametrize("browser_language", [None], indirect=True)
def test_zero_english_fouc_gzip_cloud_bootstrap_and_language_switching(
    monkeypatch: pytest.MonkeyPatch,
    chrome_page,
    tmp_path: Path,
):
    import gzip as gzip_mod
    import urllib.request
    from umivo import server

    monkeypatch.setenv("UMIVO_HOME", str(tmp_path / "fh"))
    project = tmp_path / "project"
    project.mkdir()

    # 1) Raw themed HTML renders Russian shell at byte 0 with data-theme="dark" and parallel deferred scripts
    raw_html = server.themed(server.STATIC["/"][0]).decode("utf-8")
    assert 'data-theme="dark"' in raw_html
    assert ">Новый диалог<" in raw_html
    assert ">Активность<" in raw_html
    assert ">Диалоги<" in raw_html
    assert ">Проекты<" in raw_html
    assert ">Настройки<" in raw_html
    assert '<script defer src="/i18n.js?v=' in raw_html
    assert raw_html.index("/i18n.js") < raw_html.index("/app.js")
    assert "/splash.js" not in raw_html and "/welcome-motion.js" not in raw_html

    # 2) Cloud mode pre-injects deferred bootstrap ticket (no blocking sync XHR)
    monkeypatch.setenv("UMIVO_WEB_CLOUD", "1")
    hub = server.Hub(project)
    cloud_html = server.themed(server.STATIC["/"][0], hub=hub).decode("utf-8")
    assert 'name="umivo-bootstrap-ready"' in cloud_html
    assert '<script defer src="/api/workbench/bootstrap.js?ticket=' in cloud_html
    monkeypatch.delenv("UMIVO_WEB_CLOUD", raising=False)

    # 3) Static assets serve pre-compressed gzip when client sends Accept-Encoding: gzip
    web_client = Client(project)
    try:
        base = web_client.base
        req = urllib.request.Request(
            f"{base}/app.js?v={server.STATIC_VER}",
            headers={"Accept-Encoding": "gzip"},
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            assert resp.headers.get("Content-Encoding") == "gzip"
            assert "immutable" in (resp.headers.get("Cache-Control") or "")
            compressed = resp.read()
            decompressed = gzip_mod.decompress(compressed)
            assert decompressed == server.STATIC["/app.js"][0]
            assert len(compressed) < len(decompressed) / 3

        # 4) Dynamic switching ru -> en -> zh -> ru translates static Russian shell cleanly in Chrome
        chrome_page.navigate(server.address(web_client.httpd, web_client.hub))
        chrome_page.wait_for("Boolean(window.umivoLanguage) && Boolean(document.querySelector('#new span'))")
        assert chrome_page.eval("document.querySelector('#new span').textContent") == "Новый диалог"
        assert chrome_page.eval("document.querySelector('#inbox span').textContent") == "Активность"
        assert chrome_page.eval("document.querySelector('#settings span').textContent") == "Настройки"

        chrome_page.eval("umivoLanguage('en')")
        assert chrome_page.eval("document.querySelector('#new span').textContent") == "New conversation"
        assert chrome_page.eval("document.querySelector('#inbox span').textContent") == "Activity"
        assert chrome_page.eval("document.querySelector('#settings span').textContent") == "Settings"

        chrome_page.eval("umivoLanguage('zh')")
        assert chrome_page.eval("document.querySelector('#new span').textContent") == "新建会话"
        assert chrome_page.eval("document.querySelector('#inbox span').textContent") == "活动"
        assert chrome_page.eval("document.querySelector('#settings span').textContent") == "设置"

        chrome_page.eval("umivoLanguage('ru')")
        assert chrome_page.eval("document.querySelector('#new span').textContent") == "Новый диалог"
        assert chrome_page.eval("document.querySelector('#inbox span').textContent") == "Активность"
        assert chrome_page.eval("document.querySelector('#settings span').textContent") == "Настройки"
    finally:
        web_client.close()
