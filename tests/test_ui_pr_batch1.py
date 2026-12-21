"""Regression & real Chromium E2E tests for Web/Desktop UI PRs (#377, #625, #107, #249)."""
from __future__ import annotations

import json
import threading

import pytest

from fake_providers import FakeAnthropic, FakeChat, text
from fakes import FakeResponses, call, say
from repl_driver import wait_until
import test_connections as conn
import test_web_e2e as e2e
from test_server import Client
from umivo import connections, server, session, stats
from umivo.control import ControlError


def _journal(d):
    return [json.loads(line) for line in (d / "log" / "journal.jsonl").read_text(encoding="utf-8").splitlines()]


# --- #625: Configurable browser tab title prefix + remove_setting serialization ------------------------------
def test_web_title_prefix_validation_clearing_and_lock(tmp_path, isolated_home):
    client = Client(tmp_path / "proj")
    try:
        assert client.request("/api/state")[1]["title_prefix"] == ""
        assert client.request("/api/settings")[1]["values"]["web_title_prefix"] is None
        status, data = client.request("/api/settings", {"key": "web_title_prefix", "value": "  Work  "})
        assert status == 200 and data["values"]["web_title_prefix"] == "Work"
        assert client.request("/api/state")[1]["title_prefix"] == "Work"
        for bad in (True, 1, [], {}, "a" * 81, " " * 81, "a\nb", "a\x7fb", "\ud800"):
            assert client.request("/api/settings", {"key": "web_title_prefix", "value": bad})[0] == 400
        assert client.request("/api/state")[1]["title_prefix"] == "Work"
        assert client.request("/api/settings", {"key": "web_title_prefix", "value": "  "})[0] == 200
        assert "web_title_prefix" not in session.read_settings()
        assert client.request("/api/state")[1]["title_prefix"] == ""
        for bad in (42, "a" * 81, "a\nb", "   "):
            session.save_setting("web_title_prefix", bad)
            assert client.request("/api/state")[1]["title_prefix"] == ""
            assert client.request("/api/settings")[1]["values"]["web_title_prefix"] is None
        assert client.request("/api/settings", {"key": "web_title_prefix", "value": "Умиво 🚀"})[0] == 200
        assert client.request("/api/state")[1]["title_prefix"] == "Умиво 🚀"
    finally:
        client.close()


# --- #249: Switching a running session across saved connections + Cloud guard + stats attribution ------------
def test_session_connection_switch_responses_to_chat_anthropic_queue_and_cloud_guard(tmp_path, isolated_home, monkeypatch):
    monkeypatch.setenv("CHAT_TEST_KEY", "fake-chat-key")
    monkeypatch.setenv("ANT_TEST_KEY", "fake-ant-key")
    resp_srv = FakeResponses([
        [call("bash", 1, command="echo step-one")],
        [say("Responses turn done.")],
    ])
    chat_srv = FakeChat([{"content": "Continued on Chat Completions."}])
    ant_srv = FakeAnthropic([[text("Continued on Anthropic.")]])
    client = Client(tmp_path / "proj")
    try:
        a = conn.add(client, "OpenAI Primary", {
            "provider": "openai-responses",
            "api_base": resp_srv.url + "/v1",
            "auth": "none",
            "model": "gpt-6.1-sol",
            "service_tier": "priority",
        }, default=True)
        b = conn.add(client, "DeepSeek Backup", {
            "provider": "openai-chat",
            "api_base": chat_srv.url + "/v1",
            "api_key_env": "CHAT_TEST_KEY",
            "auth": "api_key",
            "model": "deepseek-v4-pro",
            "model_options": {
                "deepseek-v4-pro": {
                    "context_window": 64000,
                    "max_output_tokens": 900,
                    "request_extra": {"temperature": 0.1},
                    "reasoning_effort": "low",
                },
            },
        })
        c_id = conn.add(client, "Claude Backup", {
            "provider": "anthropic",
            "api_base": ant_srv.url,
            "api_key_env": "ANT_TEST_KEY",
            "auth": "api_key",
            "model": "claude-opus-5-5",
        })
        with session._settings_lock():
            data = connections.materialize(session.read_settings())
            data["connections"]["bad-proto"] = {
                "name": "Unsupported Proto",
                "config": {"provider": "future-proto", "model": "future-1"},
            }
            session.write_settings(data)

        session.set_trust(client.hub.cwd, True)
        sid = client.request("/api/sessions", {})[1]["id"]
        seen = []
        client.events(sid, seen)
        assert client.request(f"/api/sessions/{sid}/message", {"text": "run step one"})[0] == 200
        wait_until(lambda: any(e["type"] == "idle" for e in seen), what="turn 1 idle")

        ctrl = client.hub.controller(sid)
        assert ctrl.state()["connection"] == a
        assert ctrl.state()["connection_name"] == "OpenAI Primary"

        # Unconvertible provider fails cleanly without modifying session config
        status_bad, err_bad = client.request(f"/api/sessions/{sid}/config", {"key": "connection", "value": "bad-proto"})
        assert status_bad == 409 and "start a new one with /new" in err_bad["error"]
        assert ctrl.agent.cfg["connection_id"] == a

        # Cloud mode blocks connection switching on backend
        with monkeypatch.context() as mp:
            mp.setenv("UMIVO_WEB_CLOUD", "1")
            with pytest.raises(ControlError, match="cloud mode"):
                ctrl.configure("connection", b)

        # Switch Responses -> Chat Completions
        status, switched = client.request(f"/api/sessions/{sid}/config", {"key": "connection", "value": b})
        assert status == 200, switched
        assert switched["state"]["connection"] == b
        assert switched["state"]["connection_name"] == "DeepSeek Backup"
        assert switched["state"]["provider"] == "openai-chat"
        assert switched["state"]["model"] == "deepseek-v4-pro"
        assert switched["state"]["reasoning_effort"] == "low"
        # Default connection for new sessions is unchanged
        assert session.read_settings()["active_connection"] == a

        assert client.request(f"/api/sessions/{sid}/message", {"text": "continue on chat"})[0] == 200
        wait_until(lambda: sum(e["type"] == "idle" for e in seen) == 2, what="turn 2 idle")
        assert len(chat_srv.requests) == 1
        assert chat_srv.headers[0]["authorization"] == "Bearer fake-chat-key"
        assert "Responses turn done." in json.dumps(chat_srv.requests[0]["messages"])

        # Switch Chat Completions -> Anthropic
        status2, switched2 = client.request(f"/api/sessions/{sid}/config", {"key": "connection", "value": c_id})
        assert status2 == 200, switched2
        assert switched2["state"]["provider"] == "anthropic"
        assert client.request(f"/api/sessions/{sid}/message", {"text": "continue on claude"})[0] == 200
        wait_until(lambda: sum(e["type"] == "idle" for e in seen) == 3, what="turn 3 idle")
        assert len(ant_srv.requests) == 1
        assert ant_srv.headers[0]["x-api-key"] == "fake-ant-key"

        # stats.umivo attributes each call per model under Umivo|<model>
        by: dict[str, stats.Totals] = {}
        stats.umivo(0, by)
        assert by["Umivo|gpt-6.1-sol"].calls == 2
        assert by["Umivo|deepseek-v4-pro"].calls == 1
        assert by["Umivo|claude-opus-5-5"].calls == 1
    finally:
        resp_srv.close()
        chat_srv.close()
        ant_srv.close()
        client.close()


# --- Real Chromium E2E: #377 context bar + #625 tab prefix + #249 connection picker & Cloud guard ------------
def test_browser_context_bar_title_prefix_and_connection_picker(tmp_path, isolated_home, chrome_binary):
    proj = (tmp_path / "proj").resolve()
    proj.mkdir()
    session.set_trust(proj, True)
    resp_srv = FakeResponses([[say("ok")]])
    chat_srv = FakeChat([{"content": "ok"}])
    httpd, hub = server.make_server(proj, 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    page = e2e.CDPPage(chrome_binary)
    try:
        with session._settings_lock():
            data = connections.materialize(session.read_settings())
            data["connections"] = {
                "conn-a": {
                    "name": "Alpha OpenAI",
                    "config": {"provider": "openai-responses", "api_base": resp_srv.url + "/v1",
                               "auth": "none", "model": "gpt-6.1-sol"},
                },
                "conn-b": {
                    "name": "Beta DeepSeek",
                    "config": {"provider": "openai-chat", "api_base": chat_srv.url + "/v1",
                               "auth": "none", "model": "deepseek-v4-pro"},
                },
            }
            connections.activate(data, "conn-a")
            session.write_settings(data)

        page.navigate(server.address(httpd, hub))
        page.wait_for("typeof view !== 'undefined' && Boolean(view.overview)")
        page.set_viewport(1280, 900)

        # 1. #377 Context bar: hidden without data, visible with share+window, respects reduced-motion, opens drawer
        page.eval("setState({busy: false, project: null, context_share: null, context_tokens: 0, context_window: 100000})")
        assert page.eval("document.querySelector('#hint #context').hidden") is True
        page.eval("setState({busy: false, project: null, context_share: 0.42, context_tokens: 42000, context_window: 100000})")
        assert page.eval("document.querySelector('#hint #context').hidden") is False
        assert page.eval("document.querySelector('#hint #context .fill').style.width") == "42%"
        assert page.eval("document.querySelector('#hint #context .pct').textContent") == "42%"
        assert page.eval("getComputedStyle(document.querySelector('#hint #context .fill')).animationName") == "context-flow"
        page.call("Emulation.setEmulatedMedia", {"features": [{"name": "prefers-reduced-motion", "value": "reduce"}]})
        assert page.eval("getComputedStyle(document.querySelector('#hint #context .fill')).animationName") == "none"
        page.call("Emulation.setEmulatedMedia", {"features": [{"name": "prefers-reduced-motion", "value": "no-preference"}]})

        # 2. #625 Tab title prefix in Settings -> General persists and updates document.title
        assert page.eval("document.title") == "Umivo"
        page.eval("void openSettings('defaults')")
        prefix_sel = "document.querySelector('#dialog input[maxlength=\"80\"]')"
        page.wait_for(f"Boolean({prefix_sel})")
        page.eval(f"{prefix_sel}.focus()")
        page.call("Input.insertText", {"text": "Work"})
        page.eval(f"{prefix_sel}.nextElementSibling.click()")
        page.wait_for("document.title === 'Work - Umivo'")
        assert session.read_settings()["web_title_prefix"] == "Work"
        page.eval("document.querySelector('#dialog .settings-close')?.click()")
        page.wait_for("!dialog.open")

        # 3. #249 Session header connection button + picker + model picker footer + Cloud mode hiding
        c = hub.create(proj)
        session.set_title(c.dir, "Feature test")
        page.navigate(server.address(httpd, hub) + "#" + c.dir.name)
        page.wait_for(f"view.session === {c.dir.name!r} && Boolean(view.state)")
        assert page.eval("document.title") == "Work - Feature test · Umivo"
        assert page.eval("document.getElementById('head-connection').hidden") is False
        assert page.eval("document.getElementById('head-connection').textContent") == "Alpha OpenAI"

        # Click #head-connection -> switch to Beta DeepSeek
        page.eval("document.getElementById('head-connection').click()")
        page.wait_for("document.querySelectorAll('.pop.connections button').length === 2")
        page.eval("document.querySelector('.pop.connections button[data-connection=\"conn-b\"]').click()")
        page.wait_for("document.getElementById('head-connection').textContent === 'Beta DeepSeek'")
        assert page.eval("view.state.connection") == "conn-b"
        assert page.eval("modelNow()") == "deepseek-v4-pro"

        # Context bar opens the Context drawer inside a real session and localizes tooltip in RU
        page.eval("setState({...view.state, context_share: 0.5, context_tokens: 50000, context_window: 100000})")
        page.wait_for("document.querySelector('#hint #context').title.includes('токенов в контексте')")
        page.eval("document.querySelector('#hint #context').click()")
        page.wait_for("view.drawer === 'context' && !$('drawer').hidden")
        page.eval("$('drawer-close').click()")

        # Cloud mode hides #head-connection and .model-connection footer
        page.eval("window.umivoCloud = true; setState(view.state)")
        assert page.eval("document.getElementById('head-connection').hidden") is True
        page.eval("pickModelAndEffort()")
        page.wait_for("Boolean(document.querySelector('.pop.models'))")
        assert page.eval("document.querySelector('.pop.models .model-connection')") is None
        page.eval("closeMenus(); window.umivoCloud = false;")

        assert not page.exceptions, page.exceptions
    finally:
        page.close()
        httpd.shutdown()
        httpd.server_close()
        resp_srv.close()
        chat_srv.close()


def test_tui_connection_command_banner_and_status(tmp_path, isolated_home, monkeypatch):
    import io
    from prompt_toolkit.output import DummyOutput
    from rich.console import Console
    from umivo import ui
    monkeypatch.setenv("TERM", "xterm-256color")
    proj = (tmp_path / "proj").resolve()
    proj.mkdir()
    with session._settings_lock():
        data = connections.materialize(session.read_settings())
        data["connections"] = {
            "conn-a": {
                "name": "Alpha TUI",
                "config": {"provider": "openai-responses", "api_base": "http://127.0.0.1:9/v1",
                           "auth": "none", "model": "gpt-6.1-sol"},
            },
            "conn-b": {
                "name": "Beta TUI",
                "config": {"provider": "openai-chat", "api_base": "http://127.0.0.1:9/v1",
                           "auth": "none", "model": "deepseek-v4-pro"},
            },
        }
        connections.activate(data, "conn-a")
        session.write_settings(data)

    d = session.create(proj, interactive=True)
    buf = io.StringIO()
    app = ui.Interactive(d, proj, console=Console(file=buf, force_terminal=False, width=100),
                         pt_output=DummyOutput())
    assert ui.connection_name(app.agent.cfg) == "Alpha TUI"
    refreshed = []
    monkeypatch.setattr(app, "refresh_banner", lambda: refreshed.append(ui.connection_name(app.agent.cfg)))
    monkeypatch.setattr(app, "select", lambda *args, **kwargs: 1)
    assert app.command("/connection") is None
    assert app.agent.cfg["connection_id"] == "conn-b"
    assert app.agent.cfg["provider"] == "openai-chat"
    assert app.agent.cfg["model"] == "deepseek-v4-pro"
    assert refreshed == ["Beta TUI"]
    # banner_content and /status both reflect the switched connection name
    app.c.print(app.banner_content(app.c))
    app.status()
    out = buf.getvalue()
    assert "Beta TUI" in out
    assert "Connection" in out
    # default connection for new sessions was not modified
    assert session.read_settings()["active_connection"] == "conn-a"
