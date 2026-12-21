"""Tests for the built-in `web_search` tool (endpoint resolution, parallel batching, export, history)."""
from __future__ import annotations

import http.server
import json
import threading
import time

from fake_providers import FakeChat
from fakes import make_session
from umivo import control, export
from umivo.runtime import agent as runtime
from umivo.runtime import web_search


def test_web_search_enablement_and_endpoint_resolution(monkeypatch):
    monkeypatch.delenv("UMIVO_API_KEY", raising=False)
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    monkeypatch.delenv("UMIVO_API_ORIGIN", raising=False)

    assert web_search.is_enabled({"api_base": "https://api.openai.com/v1", "api_key_env": "OPENAI_API_KEY"}) is False
    assert web_search.is_enabled({"api_base": "https://umivo.pro/v1", "api_key_env": "UMIVO_API_KEY"}) is True
    assert web_search.is_enabled({"api_base": "https://umivo.pro/v1", "web_search": False}) is False

    # Umivo gateway resolution
    monkeypatch.setenv("UMIVO_API_KEY", "umv_live_test123")
    url, key, mode = web_search.resolve_endpoint({"api_base": "https://umivo.pro/v1", "api_key_env": "UMIVO_API_KEY"})
    assert url == "https://umivo.pro/v1/web/search"
    assert key == "umv_live_test123"
    assert mode == "gateway"

    # Standalone local BYOK Tavily fallback (even when a saved UMIVO_API_KEY exists!)
    monkeypatch.setenv("UMIVO_API_KEY", "umv_stale_key")
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-local-xyz")
    assert web_search.is_enabled({"api_base": "https://api.openai.com/v1"}) is True
    url2, key2, mode2 = web_search.resolve_endpoint({"api_base": "https://api.openai.com/v1"})
    assert url2 == "https://api.tavily.com/search"
    assert key2 == "tvly-local-xyz"
    assert mode2 == "tavily"

    # Anthropic root api_base (without /v1) and Gemini /v1beta must normalize to /v1/web/search
    url3, key3, mode3 = web_search.resolve_endpoint({"api_base": "https://umivo.pro", "api_key_env": "UMIVO_API_KEY"})
    assert url3 == "https://umivo.pro/v1/web/search"
    assert key3 == "umv_stale_key"
    assert mode3 == "gateway"

    url4, _, mode4 = web_search.resolve_endpoint({"api_base": "https://umivo.pro/v1beta", "api_key_env": "UMIVO_API_KEY"})
    assert url4 == "https://umivo.pro/v1/web/search"
    assert mode4 == "gateway"

    # Cloud mode uses UMIVO_API_INTERNAL_URL when api_base is omitted
    monkeypatch.setenv("UMIVO_WEB_CLOUD", "1")
    monkeypatch.setenv("UMIVO_API_INTERNAL_URL", "http://umivo-api.internal:8080")
    url5, _, mode5 = web_search.resolve_endpoint({"api_key_env": "UMIVO_API_KEY"})
    assert url5 == "http://umivo-api.internal:8080/v1/web/search"
    assert mode5 == "gateway"
    monkeypatch.delenv("UMIVO_WEB_CLOUD", raising=False)
    monkeypatch.delenv("UMIVO_API_INTERNAL_URL", raising=False)

    # Host matching for explicit_base does not get fooled by 'tavily.com' in path
    url6, key6, mode6 = web_search.resolve_endpoint({
        "web_search_api_base": "https://proxy.example.com/tavily.com",
        "web_search_api_key_env": "UMIVO_API_KEY",
    })
    assert mode6 == "gateway"
    assert url6 == "https://proxy.example.com/tavily.com/v1/web/search"
    assert key6 == "umv_stale_key"

    # Domain cleaner strips http(s):// and trailing slashes and rejects whitespace/control chars
    assert web_search._clean_domains(["https://Docs.Python.org/", "http://habr.com/ru/", "bad\tdomain", ""]) == [
        "docs.python.org",
        "habr.com/ru",
    ]


def test_web_search_abort_during_slow_request_and_activity_label(monkeypatch):
    monkeypatch.setenv("UMIVO_API_KEY", "umv_abort_test")
    started = threading.Event()
    release = threading.Event()

    class SlowHandler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            started.set()
            release.wait(10.0)
            try:
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"ok":true,"results":[]}')
            except OSError:
                pass

        def log_message(self, *args):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), SlowHandler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    abort_holder: dict[str, object] = {"fn": None}

    def set_abort(fn):
        abort_holder["fn"] = fn

    def trigger_abort():
        assert started.wait(5.0)
        time.sleep(0.05)
        fn = abort_holder["fn"]
        assert callable(fn)
        fn()

    try:
        t = threading.Thread(target=trigger_abort, daemon=True)
        t.start()
        t0 = time.monotonic()
        try:
            web_search.search(
                {"web_search_api_base": f"http://127.0.0.1:{port}/v1", "web_search_api_key_env": "UMIVO_API_KEY"},
                {"query": "slow test", "max_results": True},
                set_abort=set_abort,
            )
            assert False, "expected slow request to be aborted"
        except RuntimeError:
            pass
        assert time.monotonic() - t0 < 2.5
        t.join(timeout=2.0)

        # Activity label uses description or human fallback instead of raw 'web_search'
        act1 = control.doing(
            {"type": "tool_start", "name": "web_search", "args": {"query": "x", "description": "Поиск курса ЦБ"}},
            None,
        )
        assert act1 == {"kind": "tool", "text": "Поиск курса ЦБ", "label": "Поиск курса ЦБ"}
        act2 = control.doing(
            {"type": "tool_start", "name": "web_search", "args": {"query": "x"}},
            None,
        )
        assert act2 == {"kind": "tool", "text": "Searching web"}
    finally:
        release.set()
        srv.shutdown()
        srv.server_close()


def test_agent_parallel_web_search_batch_history_and_export(tmp_path, monkeypatch):
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    monkeypatch.setenv("UMIVO_API_KEY", "umv_live_batch_test")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")

    active_reqs = {"cur": 0, "max": 0, "queries": []}
    lock = threading.Lock()

    class FakeSearchServer(http.server.BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            assert self.path == "/v1/web/search"
            assert self.headers.get("Authorization") == "Bearer umv_live_batch_test"
            length = int(self.headers.get("Content-Length") or "0")
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            with lock:
                active_reqs["cur"] += 1
                active_reqs["max"] = max(active_reqs["max"], active_reqs["cur"])
                active_reqs["queries"].append(body["query"])
            time.sleep(0.18)
            with lock:
                active_reqs["cur"] -= 1
            resp = json.dumps({
                "ok": True,
                "query": body["query"],
                "cached": body["query"] == "q2",
                "answer": f"Summary for {body['query']}",
                "results": [
                    {
                        "title": f"Result for {body['query']}",
                        "url": f"https://example.com/{body['query']}",
                        "content": f"Verified snippet about {body['query']}.",
                        "published_date": "2026-12-14",
                    }
                ],
                "latency_ms": 180,
            }).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(resp)))
            self.end_headers()
            self.wfile.write(resp)

        def log_message(self, *args):
            pass

    search_srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeSearchServer)
    search_port = search_srv.server_address[1]
    threading.Thread(target=search_srv.serve_forever, daemon=True).start()

    chat = FakeChat([
        {"tool_calls": [
            ("web_search", {"query": "q1", "description": "Поиск факта 1"}),
            ("web_search", {"query": "q2", "description": "Поиск факта 2", "topic": "news"}),
            ("web_search", {"query": "q3", "description": "Поиск факта 3", "max_results": 3}),
        ]},
        {"content": "Собрал все 3 факта."},
    ])
    try:
        sdir = make_session(
            tmp_path,
            chat.url,
            provider="openai-chat",
            model="gpt-6.2-sol",
            api_key_env="OPENAI_API_KEY",
            web_search=True,
            web_search_api_base=f"http://127.0.0.1:{search_port}/v1",
            web_search_api_key_env="UMIVO_API_KEY",
            browser=False,
            image_generation=False,
        )
        agent = runtime.Agent(sdir)
        assert agent.start() is False
        assert any(t["name"] == "web_search" for t in agent.tools)
        assert "Tool: web_search" in agent.prompt

        t0 = time.monotonic()
        status, reply = agent.submit("Найди три факта")
        elapsed = time.monotonic() - t0
        assert status == "replied"
        assert "Собрал все 3 факта" in reply
        # All 3 ran concurrently (~0.18s instead of ~0.54s sequentially)
        assert active_reqs["max"] >= 2
        assert sorted(active_reqs["queries"]) == ["q1", "q2", "q3"]
        assert elapsed < 2.0

        # Tool results arrive in deterministic original call order
        tool_msgs = [m for m in chat.requests[1]["messages"] if m.get("role") == "tool"]
        assert len(tool_msgs) == 3
        assert "Summary for q1" in tool_msgs[0]["content"]
        assert "cached" in tool_msgs[1]["content"]
        assert "Summary for q3" in tool_msgs[2]["content"]

        # History & HTML export render web_search cleanly
        hist = control.history(sdir)
        ws_events = [h for h in hist if h["type"] == "tool" and h["name"] == "web_search"]
        assert len(ws_events) == 3
        assert all(ev["ok"] is True for ev in ws_events)
        assert "cached" in ws_events[1]["status"]

        html_doc = export.export_html(sdir)
        assert "Web Search" in html_doc
        assert "q1" in html_doc
    finally:
        chat.close()
        search_srv.shutdown()
        search_srv.server_close()
