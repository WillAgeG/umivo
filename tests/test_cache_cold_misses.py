"""Cold-cache regressions. No live model credentials or paid calls."""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler

import pytest

from fakes import make_session
from test_runtime import serve
from umivo.runtime import agent, keepalive as ka, providers

pytestmark = pytest.mark.usefixtures("isolated_home")


def session(tmp_path, ctx=50_000, url="http://127.0.0.1:1/v1"):
    h = make_session(tmp_path, url, model="gpt-6.3-astra", auth="none",
                     pricing_per_token={"input": 1e-5, "cached_input": 1e-6, "output": 1e-5})
    a = agent.Agent(h)
    a.start()
    a.add_user_context("seed")
    a.meta.update(last_context_tokens=ctx, last_cache_warm_at=time.time() - 10)
    a.save_transcript()
    a.save_meta()
    return a


def result(cached):
    usage = {"input_tokens": 50_000, "output_tokens": 1}
    if cached is not None:
        usage["input_tokens_details"] = {"cached_tokens": cached}
    return 200, json.dumps({"status": "completed", "usage": usage}).encode()


def test_short_misses_prevent_idle_and_inflight_without_shortening_ttl(tmp_path, monkeypatch):
    a = session(tmp_path)
    now = time.time()
    monkeypatch.setattr(ka.time, "time", lambda: now)
    for gap in (0.5, 1.5, 3.7):
        a._last_prefix_check = {"status": "stable"}
        a._last_request_sent_at = a.meta["last_cache_warm_at"] + gap
        a.account(json.loads(result(0)[1]))
    assert ka.effective_ttl_s(a.cfg, 50_000) == (1800, "default")
    assert not ka.IdleKeepAlive(a).eligible()
    for mode in ("idle", "inflight"):
        assert ka.send_keepalive_ping(a, threading.Event(), mode=mode,
                                      transport=lambda *_: pytest.fail("ping sent"))["stop_reason"] == "route_paused"
    # Cooldown survives a new controller and is scoped to this route and size.
    assert not ka._route_record(a.cfg, 32_000)
    assert not ka._route_record({**a.cfg, "model": "minimax-m4"}, 50_000)
    assert not ka._route_record({**a.cfg, "api_base": "http://127.0.0.1:2"}, 50_000)
    now += 1801
    assert ka._ping_budget(a, a.cfg)[1] is None


def test_ttl_separates_size_and_excludes_warmers(tmp_path, monkeypatch):
    a = session(tmp_path)
    now = time.time()
    monkeypatch.setattr(ka.time, "time", lambda: now)
    for size, miss_at in [(32_000, 100), (32_001, 220), (128_001, 500)]:
        for gap in [15, 20, 35, 45, 60, 70, miss_at, miss_at + 10]:
            ka.record_cache_observation(a.cfg, context_tokens=size, gap_s=gap, hit=gap < miss_at)
        ka.record_cache_observation(a.cfg, context_tokens=size, gap_s=1700, hit=True, ping=True)
    assert ka.effective_ttl_s(a.cfg, 32_000) == (90, "learned")
    assert ka.effective_ttl_s(a.cfg, 128_000) == (198, "learned")
    assert ka.IdleKeepAlive(a).status()["ttl_s"] == 198
    assert ka.effective_ttl_s(a.cfg, 233_061) == (450, "learned")
    assert ka.effective_interval_s(a.cfg, 233_061) == 315
    assert ka.effective_ttl_s(dict(a.cfg, cache_keepalive_ttl_s=900), 233_061) == (900, "config")
    now += 86401
    assert ka.effective_ttl_s(a.cfg, 233_061) == (1800, "default")


def test_large_prompt_budget_requires_evidence_at_similar_gap_and_cold_headroom(tmp_path):
    a = session(tmp_path, ctx=233_061)
    def check():
        return ka.send_keepalive_ping(a, threading.Event(), mode="idle",
                                      transport=lambda *_: pytest.fail("ping sent"))["stop_reason"]
    assert check() == "budget"
    for _ in range(10):
        ka.record_cache_observation(a.cfg, context_tokens=233_061, gap_s=20, hit=True)
    assert check() == "budget"
    for _ in range(8):
        ka.record_cache_observation(a.cfg, context_tokens=233_061, gap_s=910, hit=True)
    assert ka.IdleKeepAlive(a).eligible()
    a.cfg["max_cost_usd"] = 1.0
    assert check() == "cost_limit"  # hot $0.23 fits, cold $2.33 doesn't.


@pytest.mark.parametrize("cached", [0, None, 49_000])
def test_one_cold_ping_pauses_route_but_unknown_is_not_a_miss(tmp_path, cached):
    a = session(tmp_path)
    res = ka.send_keepalive_ping(a, threading.Event(), mode="idle", transport=lambda *_: result(cached))
    assert res["ok"]
    rec = ka._route_record(a.cfg, 50_000)
    assert bool(rec.get("pause_until")) == (cached == 0)
    assert not rec.get("obs")
    assert bool(rec.get("pings")) == (cached is not None)


def test_cancelled_late_response_merges_only_billed_usage(tmp_path):
    a = session(tmp_path)
    stop = threading.Event()
    def late(*args):
        stop.set()
        a.meta["turn"] += 1
        a.meta["last_cache_warm_at"] = 123.0
        a.save_meta()
        return result(49_000)
    res = ka.send_keepalive_ping(a, stop, mode="idle", transport=late)
    assert res["stop_reason"] == "cancelled" and res["ping_cost_usd"] > 0
    assert a.meta["last_cache_warm_at"] == 123.0 and not a.meta.get("keepalive_pings")
    a.save_meta()
    b = agent.Agent(a.h)
    b.start()
    assert b.meta["keepalive_pings"] == 1
    assert b.meta["keepalive_cost_usd"] == pytest.approx(res["ping_cost_usd"])
    assert b.meta["last_cache_warm_at"] == 123.0 and not b.meta.get("idle_warming")
    assert b.meta["turn"] == a.meta["turn"]


def test_socket_really_closes_on_user_return(tmp_path):
    arrived, closed = threading.Event(), threading.Event()
    class Ping(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            arrived.set()
            self.connection.settimeout(3)
            if self.rfile.read(1) == b"":
                closed.set()
    server, url = serve(Ping)
    stop = threading.Event()
    received = []
    try:
        a = session(tmp_path, url=url)
        thread = threading.Thread(target=lambda: received.append(ka.send_keepalive_ping(a, stop, mode="idle")))
        thread.start()
        assert arrived.wait(2)
        stop.set()
        assert closed.wait(2)
        thread.join(2)
        assert received == [{"ok": False, "stop_reason": "cancelled", "usage_pending": True}]
        assert not a.meta.get("keepalive_pings") and not a.meta.get("keepalive_cost_usd")
        assert ka._ping_budget(a, a.cfg)[1] == "pending_charge"
        assert "usage_pending" in (a.log_dir / "journal.jsonl").read_text()
    finally:
        stop.set()
        server.shutdown()
        server.server_close()


def test_edit_origin_is_persistent_and_only_sent_to_umivo(tmp_path, monkeypatch):
    a = session(tmp_path)
    (a.h / "transcript.json").write_text(json.dumps({"items": [a.provider.user([{"type":"input_text","text":"edit"}])]}))
    a.load_transcript_if_edited(when="mid-turn")
    a.save_transcript()
    a.save_meta()
    b = agent.Agent(a.h)
    b.start()
    assert b.meta["cache_change_pending"] == "model_edit"
    monkeypatch.setattr(providers, "_uses_proxy", lambda *_: False)
    monkeypatch.setattr(providers, "_post_keepalive", lambda ag, url, headers, *_: headers)
    def header(host="umivo.pro", **headers):
        return providers._post(b, "https://" + host + "/v1/responses", headers, {}, None).get("X-Umivo-Cache-Change")
    assert header() == "model_edit"
    assert header("other.example") is None
    assert header(**{"X-Umivo-Purpose": "cache-keepalive"}) is None
    b.meta["cache_change_pending"] = "auto_compaction"
    assert header() == "auto_compaction"
    b._compacting = True
    assert header() is None
    summary = providers._post(b, "https://umivo.pro/v1/responses", {}, {}, None)
    assert summary["X-Umivo-Purpose"] == "context-summary"
    b._compacting = False
    b.meta["cache_change_pending"] = "untrusted content"
    assert header() is None


def test_retry_and_expired_misses_do_not_pause_a_healthy_route(tmp_path):
    a = session(tmp_path)
    body = {"model": "gpt-6.3-astra", "input": [{"role": "user", "content": "hello"}]}
    a.sending(body, "input")
    a._outcome(True)
    changed = {**body, "reasoning": {"effort": "high"}}
    a.sending(changed, "input")
    a._outcome(False)
    a.sending(changed, "input")
    assert a._last_prefix_check["status"] == "settings"
    a._outcome(True)
    a.account(json.loads(result(0)[1]))
    assert not ka._route_record(a.cfg, 50_000)
    for gap in (1900, 2800):
        ka.record_cache_observation(a.cfg, context_tokens=50_000, gap_s=gap, hit=False)
    assert not ka._route_record(a.cfg, 50_000).get("pause_until")


def test_hard_limit_includes_new_tail_and_unknown_price(tmp_path, monkeypatch):
    a = session(tmp_path)
    a.cfg["max_cost_usd"] = 0.52
    assert ka._ping_budget(a, a.cfg)[1] is None
    a.meta["last_output_tokens"] = 3_000
    assert ka._ping_budget(a, a.cfg)[1] == "cost_limit"
    a.meta["last_output_tokens"] = 0
    monkeypatch.setattr(ka, "_resolve_rates", lambda *_: None)
    assert ka._ping_budget(a, a.cfg)[1] == "cost_limit"
