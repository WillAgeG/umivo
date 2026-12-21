"""Tests for 3-level Zero-Waste Prompt Cache Keep-Alive (Level 1 in-flight, Level 2 presence-gated idle + UI,
Level 3 X-Umivo-Purpose header & 429 keepalive_quota_guard handling)."""
from __future__ import annotations

import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest

from fakes import FakeResponses, call, load_runtime, make_session, meta, say, send_json, send_sse, stream_events, transcript
from test_runtime import serve


def _sleep_cmd(sec: float) -> str:
    return f"{sys.executable} -c \"import time; time.sleep({sec})\""


def test_level1_inflight_keepalive_warms_long_bash_without_mutating_transcript(tmp_path):
    """During a long bash command with context >= min_context, Level 1 fires out-of-band keep-alive pings
    carrying X-Umivo-Purpose: cache-keepalive, closing open function_calls on the wire only, and leaving
    transcript.json and conversation model_calls untouched."""
    ka_requests: list[tuple[dict, dict]] = []
    normal_calls = [0]

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            hdrs = {k.lower(): v for k, v in self.headers.items()}
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
            if hdrs.get("x-umivo-purpose") == "cache-keepalive":
                ka_requests.append((hdrs, body))
                send_json(self, 200, {
                    "id": f"ka{len(ka_requests)}", "status": "completed", "model": "minimax-m4",
                    "output": [say(".")],
                    "usage": {"input_tokens": 20000, "input_tokens_details": {"cached_tokens": 19500},
                              "output_tokens": 4},
                })
                return
            normal_calls[0] += 1
            k = normal_calls[0]
            out = [call("bash", 1, command=_sleep_cmd(0.45))] if k == 1 else [say("done")]
            resp = {
                "id": f"r{k}", "status": "completed", "model": "minimax-m4",
                "output": [{"type": "reasoning", "id": f"rs{k}", "summary": [], "encrypted_content": f"enc{k}"}] + out,
                "usage": {"input_tokens": 20000, "input_tokens_details": {"cached_tokens": 19000 if k > 1 else 0},
                          "output_tokens": 40, "output_tokens_details": {"reasoning_tokens": 10}},
            }
            send_sse(self, stream_events(resp))

    srv, url = serve(Handler)
    try:
        h = make_session(
            tmp_path, url,
            model="minimax-m4",
            cache_keepalive_inflight=True,
            cache_keepalive_min_context=16000,
            cache_keepalive_interval_s=0.15,
            cache_keepalive_max_inflight_pings=2,
        )
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.shutdown()
        srv.server_close()

    assert normal_calls[0] == 2
    assert 1 <= len(ka_requests) <= 2
    for hdrs, body in ka_requests:
        assert hdrs["x-umivo-purpose"] == "cache-keepalive"
        assert body["stream"] is False
        assert body["max_output_tokens"] == 16
        # Open bash function_call is closed with synthetic [running] ONLY on the wire copy.
        assert any(i.get("type") == "function_call_output" and i.get("output") == "[running]" for i in body["input"])
    # Transcript must NEVER contain [running] or ping messages; conversation model_calls stays 2.
    saved = transcript(h)
    assert not any(i.get("output") == "[running]" for i in saved)
    m = meta(h)
    assert m["model_calls"] == 2
    assert m["keepalive_pings"] == len(ka_requests)
    assert m["last_cache_warm_at"] > 0


def test_level1_inflight_skips_below_context_threshold(tmp_path):
    """When context < cache_keepalive_min_context, zero keep-alive pings are sent."""
    ka_hits = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            hdrs = {k.lower(): v for k, v in self.headers.items()}
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            if hdrs.get("x-umivo-purpose") == "cache-keepalive":
                ka_hits.append(1)
                send_json(self, 200, {"id": "ka", "status": "completed", "output": [say(".")], "usage": {}})
                return
            out = [call("bash", 1, command=_sleep_cmd(0.25))] if not hasattr(self.server, "_n") else [say("ok")]
            self.server._n = 1
            resp = {"id": "r", "status": "completed", "model": "minimax-m4", "output": out,
                    "usage": {"input_tokens": 5000, "output_tokens": 20}}
            send_sse(self, stream_events(resp))

    srv, url = serve(Handler)
    try:
        h = make_session(
            tmp_path, url,
            model="minimax-m4",
            cache_keepalive_min_context=16000,
            cache_keepalive_interval_s=0.05,
        )
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.shutdown()
        srv.server_close()

    assert ka_hits == []


def test_level2_idle_keepalive_guardrails_presence_quota_and_revocation(tmp_path, monkeypatch):
    """Level 2 IdleKeepAlive enforces >=25K eligibility, max 2 pings, presence timeout, server 429
    keepalive_quota_guard stop, and immediate revocation on model reconfigure or close."""
    from umivo import control, session
    from umivo.runtime import keepalive

    monkeypatch.setenv("UMIVO_HOME", str(tmp_path / "home"))
    proj = tmp_path / "proj"
    proj.mkdir()
    session.set_trust(proj, True)

    ka_calls = []
    return_quota_guard = [False]

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            hdrs = {k.lower(): v for k, v in self.headers.items()}
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
            if hdrs.get("x-umivo-purpose") == "cache-keepalive":
                ka_calls.append(body)
                if return_quota_guard[0]:
                    send_json(self, 429, {"error": {"code": "keepalive_quota_guard", "message": "low quota"}})
                else:
                    send_json(self, 200, {
                        "id": f"ka{len(ka_calls)}", "status": "completed", "model": "minimax-m4",
                        "output": [say(".")],
                        "usage": {"input_tokens": 30000, "input_tokens_details": {"cached_tokens": 29500},
                                  "output_tokens": 4},
                    })
                return
            resp = {"id": "r1", "status": "completed", "model": "minimax-m4", "output": [say("hello")],
                    "usage": {"input_tokens": 30000, "input_tokens_details": {"cached_tokens": 0}, "output_tokens": 20}}
            send_sse(self, stream_events(resp))

    srv, url = serve(Handler)
    try:
        ov = {
            "provider": "openai-responses", "api_base": url, "model": "minimax-m4",
            "reasoning_effort": "medium", "auth": "none",
            "cache_keepalive_idle_min_context": 25000,
            "cache_keepalive_interval_s": 0.12,
            "cache_keepalive_max_idle_pings": 2,
            "cache_keepalive_presence_timeout_s": 5.0,
        }
        d = session.create(proj, interactive=True, overrides=ov)
        ctl = control.Controller(d, proj)
        try:
            # Before any turn (context=0), not eligible.
            assert ctl.keepalive.status()["eligible"] is False
            st_no = ctl.set_keepalive(enabled=True, presence=True)
            assert st_no["active"] is False and st_no["stop_reason"] == "not_eligible"

            # After a 30K-context turn, an EXPIRED (yesterday's) cache is NEVER eligible (prevents cold prefill waste!).
            assert ctl.turn("start task", []) is True
            ctl.agent.meta["last_cache_warm_at"] = time.time() - 3600.0
            assert ctl.keepalive.status()["eligible"] is False
            st_exp = ctl.set_keepalive(enabled=True, presence=True)
            assert st_exp["active"] is False and st_exp["stop_reason"] == "not_eligible"

            # When cache is still warm (< TTL), eligible and fires max 2 pings then stops.
            ctl.agent.meta["last_cache_warm_at"] = time.time() - 10.0
            assert ctl.keepalive.status()["eligible"] is True
            st_on = ctl.set_keepalive(enabled=True, presence=True)
            assert st_on["active"] is True

            deadline = time.time() + 6.0
            while time.time() < deadline and ctl.keepalive.status()["active"]:
                ctl.set_keepalive(presence=True)
                time.sleep(0.1)
            st_done = ctl.keepalive.status()
            assert st_done["active"] is False
            assert st_done["pings"] == 2
            assert st_done["stop_reason"] == "max_pings"
            assert len(ka_calls) == 2
            # MiniMax keep-alive ping drops reasoning effort to "low" to avoid burning xhigh reasoning tokens.
            assert ka_calls[0]["reasoning"] == {"effort": "low"}

            # Opening the same tab cannot repeatedly spend a fresh idle budget.
            assert ctl.set_keepalive(enabled=True, presence=True)["active"] is False
            assert len(ka_calls) == 2
            assert ctl.turn("new input", []) is True
            assert ctl.keepalive.status()["eligible"] is True

            # Server 429 keepalive_quota_guard immediately halts warming.
            return_quota_guard[0] = True
            ctl.agent.meta["last_cache_warm_at"] = time.time() - 10.0
            ctl.set_keepalive(enabled=True, presence=True)
            deadline = time.time() + 5.0
            while time.time() < deadline and ctl.keepalive.status()["active"]:
                time.sleep(0.05)
            assert ctl.keepalive.status()["stop_reason"] == "quota_guard"

            # Client-side quota_low=True immediately refuses/stops without sending a ping.
            prev_n = len(ka_calls)
            st_q = ctl.set_keepalive(enabled=True, presence=True, quota_low=True)
            assert st_q["active"] is False and st_q["stop_reason"] == "quota_guard"
            assert len(ka_calls) == prev_n

            # Reconfiguring model immediately revokes active idle warming.
            return_quota_guard[0] = False
            ctl.agent.cfg["cache_keepalive_interval_s"] = 60.0
            ctl.set_keepalive(enabled=True, presence=True, quota_low=False)
            assert ctl.keepalive.status()["active"] is True
            ctl.configure("reasoning_effort", "high")
            assert ctl.keepalive.status()["active"] is False
            assert ctl.keepalive.status()["stop_reason"] == "reconfigured"
        finally:
            ctl.close()
    finally:
        srv.shutdown()
        srv.server_close()

    # Check TTL heuristic: GPT-6.2/6.3 -> 1800s (interval 900s), MiniMax -> 300s (interval 210s).
    assert keepalive.estimated_ttl_s({"provider": "openai-responses", "model": "gpt-6.3-astra"}) == 1800
    assert keepalive.effective_interval_s({"provider": "openai-responses", "model": "gpt-6.3-astra"}) == 900.0
    assert keepalive.estimated_ttl_s({"provider": "openai-responses", "model": "minimax-m4"}) == 300
    assert keepalive.effective_interval_s({"provider": "openai-responses", "model": "minimax-m4"}) == 210.0

    # DeepSeek 30-minute policy: 8 idle pings (~28-33m warm window), 30m presence timeout, background tab allowed,
    # while GPT-6.3 & MiniMax keep strict 2-ping / 3m visible-tab guardrails; explicit overrides still win.
    ds_cfg = {"provider": "openai-responses", "model": "deepseek-v4.1-flash-1214"}
    gpt_cfg = {"provider": "openai-responses", "model": "gpt-6.3-astra"}
    assert keepalive.effective_max_idle_pings(ds_cfg) == 8
    assert keepalive.effective_presence_timeout_s(ds_cfg) == 1800.0
    assert keepalive.allows_hidden_tab(ds_cfg) is True
    assert keepalive.effective_max_idle_pings({**ds_cfg, "cache_keepalive_max_idle_pings": 3}) == 3
    assert keepalive.allows_hidden_tab({**ds_cfg, "cache_keepalive_presence_timeout_s": 120.0}) is False
    assert keepalive.effective_max_idle_pings(gpt_cfg) == 2
    assert keepalive.effective_presence_timeout_s(gpt_cfg) == 1020.0
    assert keepalive.effective_presence_timeout_s(gpt_cfg) > keepalive.effective_interval_s(gpt_cfg)
    assert keepalive.allows_hidden_tab(gpt_cfg) is False


def test_deepseek_30m_keepalive_pricing_headers_and_effort_preservation(tmp_path):
    """DeepSeek keep-alive uses real 50:1 built-in pricing (8 pings stay well under 35% miss budget),
    preserves session reasoning.effort (never drops to 'none' which breaks thinking prefix), and sends
    X-Session-ID + Session-Id + session_id on umivo.pro."""
    from umivo.runtime import agent as agent_mod, keepalive

    sdir = tmp_path / "ds_sess"
    sdir.mkdir()
    (sdir / "config.json").write_text(json.dumps({
        **agent_mod.DEFAULT_CONFIG,
        "provider": "openai-responses",
        "api_base": "https://umivo.pro/v1",
        "api_key_env": "UMIVO_API_KEY",
        "auth": "none",
        "model": "deepseek-v4.1-flash-1214",
        "reasoning_effort": "medium",
    }))
    ag = agent_mod.Agent(sdir)
    ag.load_config()
    ag.items = [ag.provider.user([{"type": "input_text", "text": "hello"}])]
    ag.meta["last_context_tokens"] = 100_000

    req = keepalive.build_ping_request(ag)
    assert req is not None
    url, hdrs, body = req
    assert url == "https://umivo.pro/v1/responses"
    assert hdrs["X-Umivo-Purpose"] == "cache-keepalive"
    assert hdrs["X-Session-ID"] and hdrs["Session-Id"] == hdrs["X-Session-ID"]
    assert hdrs["session_id"] == hdrs["X-Session-ID"]
    assert body["reasoning"] == {"effort": "medium"}
    assert body["max_output_tokens"] == keepalive.PING_MAX_OUTPUT_TOKENS

    ping_cost, miss_cost = keepalive._estimate_costs(ag, 100_000, 99_800, 16)
    # 8 pings on 100K DeepSeek context must cost < 25% of one cache miss (budget cap is 35%).
    assert (8 * ping_cost) / miss_cost < 0.25


def test_level2_web_api_and_chromium_keepalive_auto_without_button(tmp_path, monkeypatch):
    """Real Chromium E2E: zero extra buttons in `#hint`, idle keep-alive auto-arms silently when context >= 25K
    and tab is visible/active, and immediately stops when the tab becomes hidden."""
    import test_web_e2e as e2e
    from umivo import server, session

    chrome = e2e._find_chrome()
    if not chrome:
        pytest.skip("Chrome not available")

    monkeypatch.setenv("UMIVO_HOME", str(tmp_path / "home"))
    proj = (tmp_path / "proj").resolve()
    proj.mkdir()
    session.set_trust(proj, True)
    httpd, hub = server.make_server(proj, 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    page = e2e.CDPPage(chrome)
    try:
        c = hub.create(proj)
        # Seed a realistic 30K context session so keepalive is eligible cleanly.
        c.agent.cfg["api_base"] = "http://127.0.0.1:9"
        c.agent.cfg["cache_keepalive_interval_s"] = 300.0
        c.agent.items = [c.agent.provider.user([{"type": "input_text", "text": "hello"}])]
        c.agent.meta["last_context_tokens"] = 30000
        c.agent.meta["last_cache_warm_at"] = time.time()

        page.navigate(server.address(httpd, hub) + "#" + c.dir.name)
        page.wait_for(f"view.session === {c.dir.name!r} && Boolean(view.state)")

        # No extra button in #hint; automatic presence-gated idle warming activates silently.
        assert page.eval("document.querySelector('#hint #cache-warm')") is None
        page.wait_for("Boolean(view.state?.keepalive?.active)")
        assert hub.any_warming() is True

        # Simulating tab becoming hidden automatically disables idle keep-alive for non-DeepSeek models (AFK guard!).
        page.eval("""(() => {
          Object.defineProperty(document, 'hidden', { configurable: true, get: () => true });
          document.dispatchEvent(new Event('visibilitychange'));
          delete document.hidden;
        })()""")
        page.wait_for("view.state?.keepalive?.active === false")
        assert hub.any_warming() is False

        # For DeepSeek (30m mode: allow_hidden=true), hiding the tab keeps idle warming active.
        c2 = hub.create(proj)
        c2.agent.cfg["api_base"] = "http://127.0.0.1:9"
        c2.agent.cfg["model"] = "deepseek-v4.1-flash-1214"
        c2.agent.cfg["cache_keepalive_interval_s"] = 300.0
        c2.agent.items = [c2.agent.provider.user([{"type": "input_text", "text": "hello"}])]
        c2.agent.meta["last_context_tokens"] = 30000
        c2.agent.meta["last_cache_warm_at"] = time.time()

        page.navigate(server.address(httpd, hub) + "#" + c2.dir.name)
        page.wait_for(f"view.session === {c2.dir.name!r} && Boolean(view.state?.keepalive?.active)")
        assert page.eval("view.state.keepalive.allow_hidden") is True
        assert page.eval("view.state.keepalive.max_pings") == 8
        assert page.eval("view.state.keepalive.presence_timeout_s") == 1800
        page.eval("""(() => {
          Object.defineProperty(document, 'hidden', { configurable: true, get: () => true });
          document.dispatchEvent(new Event('visibilitychange'));
          delete document.hidden;
        })()""")
        time.sleep(0.3)
        assert page.eval("view.state?.keepalive?.active") is True
        assert hub.any_warming() is True
    finally:
        page.close()
        httpd.shutdown()
        httpd.server_close()


def test_keepalive_resolves_default_key_deepseek_cache_hit_and_chat_max_completion_tokens(tmp_path, monkeypatch):
    """Regression: keepalive resolves implicit key_env via providers.key_env, reads DeepSeek prompt_cache_hit_tokens,
    and avoids sending both max_tokens and max_completion_tokens on Chat o/gpt-5/gpt-6 models."""
    from umivo.runtime import keepalive, providers

    monkeypatch.setenv("OPENAI_API_KEY", "sk-implicit-test-key")
    # 1a. Implicit api_key_env=None on Responses official api_base resolves Authorization via providers.key_env.
    hr = make_session(tmp_path / "resp", "https://api.openai.com/v1", provider=providers.RESPONSES,
                      model="gpt-6.2-sol", api_key_env=None)
    mod_r = load_runtime(hr)
    ar = mod_r.Agent(hr)
    ar.load_config()
    ar.provider = providers.get(providers.RESPONSES)
    ar.load_prompt()
    ar.items = [ar.provider.user([{"type": "input_text", "text": "hi"}])]
    built_r = keepalive.build_ping_request(ar)
    assert built_r is not None
    assert built_r[1].get("Authorization") == "Bearer sk-implicit-test-key"

    # 1b. Chat provider for gpt-6 uses max_completion_tokens (no conflicting max_tokens) + Session-Id header.
    h = make_session(tmp_path / "chat", "https://api.openai.com/v1", provider=providers.CHAT,
                     model="gpt-6.2-sol", api_key_env="OPENAI_API_KEY", max_output_tokens=4096)
    mod = load_runtime(h)
    a = mod.Agent(h)
    a.load_config()
    a.provider = providers.get(providers.CHAT)
    a.load_prompt()
    a.items = [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}]
    built = keepalive.build_ping_request(a)
    assert built is not None
    _url, hdrs, body = built
    assert hdrs.get("Authorization") == "Bearer sk-implicit-test-key"
    assert hdrs.get("X-Session-ID") and hdrs.get("Session-Id") == hdrs["X-Session-ID"]
    assert body.get("max_completion_tokens") == keepalive.PING_MAX_OUTPUT_TOKENS
    assert "max_tokens" not in body

    # 2. DeepSeek top-level `prompt_cache_hit_tokens` is extracted so budget guard sees real cache hits.
    in_tok, cached_tok, out_tok = keepalive._extract_usage({
        "usage": {"prompt_tokens": 50000, "completion_tokens": 4, "prompt_cache_hit_tokens": 49500},
    })
    assert (in_tok, cached_tok, out_tok) == (50000, 49500, 4)
    ping_cost, miss_cost = keepalive._estimate_costs(a, in_tok, cached_tok, out_tok)
    assert ping_cost < miss_cost * 0.25
