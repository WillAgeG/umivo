"""Tests for keepalive bug fixes (trashed chat, long-context pricing parity, min_context=0)
and caching economics improvements (adaptive route TTL, turn-gap EV, pre-request prefix verifier,
canonical tool JSON ordering, separate useful vs keepalive telemetry, competing ping detection)."""
from __future__ import annotations

import json
import threading
import time
from types import SimpleNamespace

import pytest

from fakes import FakeResponses, make_session, say
from umivo import session
from umivo.runtime import agent as runtime, keepalive, providers


def test_trashed_session_never_pings_or_recreates_directory(tmp_path, isolated_home):
    """After session.trash(h), keepalive must refuse to ping, report 'deleted', and NEVER recreate h."""
    h = make_session(
        tmp_path / "to_trash", "http://127.0.0.1:9/v1", auth="none", model="minimax-m4",
        cache_keepalive_idle_min_context=1000,
    )
    ag = runtime.Agent(h)
    ag.start()
    ag.items = [ag.provider.user([{"type": "input_text", "text": "hello"}])]
    ag.meta.update(last_context_tokens=50_000, last_cache_warm_at=time.time())
    ag.save_transcript()
    ag.save_meta()

    # 1. Trashed BEFORE ping starts.
    trashed = session.trash(h)
    assert trashed.is_dir()
    assert not h.exists()

    ka = keepalive.IdleKeepAlive(ag)
    assert ka.eligible() is False
    sent: list[int] = []
    res = keepalive.send_keepalive_ping(
        ag, threading.Event(), mode="idle",
        transport=lambda *a: (sent.append(1), (200, b"{}"))[1],
    )
    assert res["ok"] is False and res["stop_reason"] == "deleted"
    assert sent == []
    assert not h.exists(), "deleted session directory must never be recreated by locks or leases"

    # 2. Trashed MID-FLIGHT while HTTP ping is in progress -> commit must abort cleanly without recreating h2.
    h2 = make_session(
        tmp_path / "midflight_trash", "http://127.0.0.1:9/v1", auth="none", model="minimax-m4",
        cache_keepalive_idle_min_context=1000,
    )
    ag2 = runtime.Agent(h2)
    ag2.start()
    ag2.items = [ag2.provider.user([{"type": "input_text", "text": "hello"}])]
    ag2.meta.update(last_context_tokens=50_000, last_cache_warm_at=time.time())
    ag2.save_transcript()
    ag2.save_meta()

    def trash_during_http(*_args):
        session.trash(h2)
        assert not h2.exists()
        return 200, json.dumps({
            "status": "completed",
            "usage": {"input_tokens": 50_000, "input_tokens_details": {"cached_tokens": 49_000}, "output_tokens": 2},
        }).encode()

    res2 = keepalive.send_keepalive_ping(ag2, threading.Event(), mode="idle", transport=trash_during_http)
    assert res2["ok"] is False and res2["stop_reason"] == "deleted"
    assert not h2.exists(), "mid-flight trash commit must never recreate the session directory"

    # 3. Trashed DURING build_ping_request() (after lease reservation, right before transport) -> 0 HTTP calls.
    h3 = make_session(
        tmp_path / "build_trash", "http://127.0.0.1:9/v1", auth="none", model="minimax-m4",
        cache_keepalive_idle_min_context=1000,
    )
    ag3 = runtime.Agent(h3)
    ag3.start()
    ag3.items = [ag3.provider.user([{"type": "input_text", "text": "hello"}])]
    ag3.meta.update(last_context_tokens=50_000, last_cache_warm_at=time.time())
    ag3.save_transcript()
    ag3.save_meta()
    real_build = keepalive.build_ping_request
    sent3: list[int] = []

    def build_then_trash(target):
        req = real_build(target)
        session.trash(h3)
        return req

    orig_build = keepalive.build_ping_request
    keepalive.build_ping_request = build_then_trash  # type: ignore[assignment]
    try:
        res3 = keepalive.send_keepalive_ping(
            ag3, threading.Event(), mode="idle",
            transport=lambda *a: (sent3.append(1), (200, b"{}"))[1],
        )
    finally:
        keepalive.build_ping_request = orig_build  # type: ignore[assignment]
    assert res3["ok"] is False and res3["stop_reason"] == "deleted"
    assert sent3 == [] and not h3.exists()

    # 4. Agent opened directly on a directory already inside trash/ (.trashed-at marker) -> 0 HTTP calls.
    ag4 = runtime.Agent(trashed)
    ag4.start()
    sent4: list[int] = []
    res4 = keepalive.send_keepalive_ping(
        ag4, threading.Event(), mode="idle",
        transport=lambda *a: (sent4.append(1), (200, b"{}"))[1],
    )
    assert res4["ok"] is False and res4["stop_reason"] == "deleted"
    assert sent4 == []


def test_long_context_pricing_parity_between_account_and_keepalive(tmp_path):
    """Unified rate resolver gives identical USD cost in Agent.account() and keepalive._estimate_costs()
    across standard and long-context pricing tiers (e.g. Gemini 2.5 Pro > 200k and GPT-6.3 > 272k)."""
    ag = runtime.Agent(tmp_path / "g25")
    ag.cfg.update(model="gemini-2.5-pro", provider="openai-responses")
    ag.journal = lambda *a, **kw: None

    # 240,000 tokens > long_above (200,000): cached=$0.25/M, output=$15/M -> 0.06000 + 0.00015 = $0.06015.
    ag.account({"usage": {
        "input_tokens": 240_000,
        "output_tokens": 10,
        "input_tokens_details": {"cached_tokens": 240_000},
    }})
    assert ag.meta["cost_usd"] == pytest.approx(0.06015, rel=1e-6)

    ping_cost, miss_cost = keepalive._estimate_costs(ag, 240_000, 240_000, 10)
    assert ping_cost == pytest.approx(0.06015, rel=1e-6)
    # Single miss delta at long tier: 240,000 * ($2.50 - $0.25) / 1e6 = $0.54.
    assert miss_cost == pytest.approx(0.54, rel=1e-6)

    # Below 200k uses standard tier: 100,000 cached @ $0.125/M + 10 out @ $10/M = $0.0126.
    ag_std = runtime.Agent(tmp_path / "g25_std")
    ag_std.cfg.update(model="gemini-2.5-pro", provider="openai-responses")
    ag_std.journal = lambda *a, **kw: None
    ag_std.account({"usage": {
        "input_tokens": 100_000,
        "output_tokens": 10,
        "input_tokens_details": {"cached_tokens": 100_000},
    }})
    std_ping, _ = keepalive._estimate_costs(ag_std, 100_000, 100_000, 10)
    assert ag_std.meta["cost_usd"] == pytest.approx(std_ping, rel=1e-6)
    assert std_ping == pytest.approx(0.0126, rel=1e-6)


def test_idle_keepalive_status_displays_zero_min_context(tmp_path):
    """Setting cache_keepalive_idle_min_context=0 must display min_context=0 (not fallback 25000)."""
    h = make_session(
        tmp_path / "zero_min", "http://127.0.0.1:9/v1", auth="none", model="minimax-m4",
        cache_keepalive_idle_min_context=0,
    )
    ag = runtime.Agent(h)
    ag.start()
    st = keepalive.IdleKeepAlive(ag).status()
    assert st["min_context"] == 0

    h_default = make_session(tmp_path / "def_min", "http://127.0.0.1:9/v1", auth="none", model="minimax-m4")
    ag2 = runtime.Agent(h_default)
    ag2.start()
    assert keepalive.IdleKeepAlive(ag2).status()["min_context"] == keepalive.DEFAULT_IDLE_MIN_CONTEXT


def test_adaptive_route_ttl_shrinks_on_early_eviction_and_extends_on_long_retention(tmp_path, isolated_home):
    """Empirical (gap_s, hit) observations adapt route TTL only after ROUTE_STATS_MIN_OBS (default 8)
    while explicit config overrides (`cache_keepalive_ttl_s`, `cache_keepalive_ttl_min_obs`) always work."""
    assert keepalive.ROUTE_STATS_MIN_OBS == 8
    cfg_shrink = {"provider": "openai-responses", "api_base": "https://evict-fast.example/v1", "model": "minimax-m4"}
    assert keepalive.effective_ttl_s(cfg_shrink) == (300, "default")
    keepalive.record_cache_observation(cfg_shrink, gap_s=60.0, hit=True, context_tokens=20_000)
    keepalive.record_cache_observation(cfg_shrink, gap_s=140.0, hit=False, context_tokens=20_000)
    keepalive.record_cache_observation(cfg_shrink, gap_s=155.0, hit=False, context_tokens=20_000)
    # 3 observations must NOT prematurely mutate the route default (threshold is 8),
    # unless explicitly configured via `cache_keepalive_ttl_min_obs`.
    assert keepalive.learned_ttl_s(cfg_shrink) is None
    assert keepalive.effective_ttl_s(cfg_shrink) == (300, "default")
    assert keepalive.effective_ttl_s({**cfg_shrink, "cache_keepalive_ttl_min_obs": 3}) == (126, "learned")
    for g in (50.0, 55.0, 65.0, 70.0, 80.0):
        keepalive.record_cache_observation(cfg_shrink, gap_s=g, hit=True, context_tokens=20_000)
    assert keepalive.learned_ttl_s(cfg_shrink) == 126
    assert keepalive.effective_ttl_s(cfg_shrink) == (126, "learned")
    assert keepalive.effective_ttl_s({**cfg_shrink, "cache_keepalive_ttl_min_obs": 12}) == (300, "default")
    # Explicit config override always takes precedence over learned TTL.
    assert keepalive.effective_ttl_s({**cfg_shrink, "cache_keepalive_ttl_s": 600}) == (600, "config")

    cfg_extend = {"provider": "openai-responses", "api_base": "https://long-cache.example/v1", "model": "minimax-m4"}
    for g in (120.0, 180.0, 220.0, 260.0, 300.0, 380.0, 480.0, 520.0):
        keepalive.record_cache_observation(cfg_extend, gap_s=g, hit=True, context_tokens=20_000)
    ttl_ext, src_ext = keepalive.effective_ttl_s(cfg_extend)
    assert src_ext == "learned" and 380 <= ttl_ext <= 520

    # Prefix-break miss must NEVER pollute route TTL stats.
    cfg_dirty = {"provider": "openai-responses", "api_base": "https://dirty-route.example/v1", "model": "minimax-m4"}
    ag = runtime.Agent(tmp_path / "dirty")
    ag.cfg.update(cfg_dirty)
    ag.journal = lambda *a, **kw: None
    ag.meta["last_cache_warm_at"] = time.time() - 100.0
    ag.meta["last_context_tokens"] = 20_000
    ag._last_prefix_check = {"status": "history_mutated", "diverged_at": 1, "prev_items": 3, "cur_items": 4}
    for _ in range(10):
        ag.meta["last_cache_warm_at"] = time.time() - 100.0
        ag.account({"usage": {"input_tokens": 20_000, "output_tokens": 10,
                              "input_tokens_details": {"cached_tokens": 0}}})
    assert keepalive.learned_ttl_s(cfg_dirty) is None

    # Partial hit (2% of repeatable prefix) must NOT extend TTL; unreported ping counters must NOT shrink TTL;
    # generation latency must NOT be counted as idle gap; InFlight interval must honor learned TTL.
    cfg_partial = {"provider": "openai-responses", "api_base": "https://partial.example/v1", "model": "minimax-m4"}
    ag_p = runtime.Agent(tmp_path / "partial_hit")
    ag_p.cfg.update(cfg_partial)
    ag_p.journal = lambda *a, **kw: None
    ag_p._last_prefix_check = {"status": "stable"}
    for _ in range(10):
        ag_p.meta.update(last_context_tokens=50_000, last_cache_warm_at=time.time() - 450.0)
        ag_p.account({"usage": {"input_tokens": 50_000, "output_tokens": 10, "cached_tokens": 1024}})
    assert keepalive.effective_ttl_s(cfg_partial) == (300, "default")

    h_unrep = make_session(
        tmp_path / "unrep_ka", "https://unrep-ka.example/v1", auth="none", model="minimax-m4",
        cache_keepalive_idle_min_context=1000,
    )
    ag_u = runtime.Agent(h_unrep)
    ag_u.start()
    ag_u.items = [ag_u.provider.user([{"type": "input_text", "text": "hello"}])]
    for _ in range(10):
        ag_u.meta.update(last_context_tokens=50_000, last_cache_warm_at=time.time() - 100.0)
        ag_u.meta.pop("idle_warming", None)
        ag_u.save_meta()
        r_u = keepalive.send_keepalive_ping(
            ag_u, threading.Event(), mode="idle",
            transport=lambda *a: (200, json.dumps({"usage": {"input_tokens": 50_000, "output_tokens": 1}}).encode()),
        )
        assert r_u["ok"] is True
    assert keepalive.effective_ttl_s(ag_u.cfg) == (300, "default")
    assert ag_u.meta.get("keepalive_unreported") == 10
    assert ag_u.meta.get("keepalive_misses", 0) == 0

    # Both IdleKeepAlive and effective_interval_s (used by InFlightKeepAlive) share learned TTL < static 300s.
    assert keepalive.effective_interval_s(cfg_shrink) < 126


def test_turn_gap_cadence_is_opt_in_and_uses_marginal_extension_window_ev():
    """Behavioral forecasting is disabled by default; when enabled, Ping #1 defers for fast responders
    and EV uses the conditional probability of returning within the ping's newly bought extension window."""
    cfg_default = {"provider": "openai-responses", "model": "minimax-m4"}
    cfg_optin = {**cfg_default, "cache_keepalive_adaptive_ev": True}
    assert keepalive.adaptive_idle_delay_s(cfg_default, 0, turn_gaps=[25.0, 35.0, 40.0, 45.0], ttl_s=300) == 210.0
    assert keepalive.adaptive_idle_delay_s(cfg_optin, 0, turn_gaps=[25.0, 35.0, 40.0, 45.0], ttl_s=300) == 255.0
    assert keepalive.adaptive_idle_delay_s(
        {**cfg_optin, "cache_keepalive_interval_s": 90.0}, 0, turn_gaps=[25.0, 35.0, 40.0], ttl_s=300,
    ) == 90.0

    # User always returns BEFORE existing cache expires (250 <= 300) -> ping at 210s saves nothing -> SKIP!
    assert keepalive.should_skip_low_ev_ping(
        0.10, 1.0, elapsed_idle_s=210.0, extension_s=300.0, turn_gaps=[250.0] * 6,
    ) is True
    # User returns inside the newly bought incremental window (300 < 400 <= 510) -> WARM!
    assert keepalive.should_skip_low_ev_ping(
        0.10, 1.0, elapsed_idle_s=210.0, extension_s=300.0, turn_gaps=[400.0] * 6,
    ) is False
    # User returns AFTER the extended cache expires (900 > 510) -> SKIP!
    assert keepalive.should_skip_low_ev_ping(
        0.10, 1.0, elapsed_idle_s=210.0, extension_s=300.0, turn_gaps=[900.0] * 6,
    ) is True

    # User always returns after 1 hour (3600s): a 300s extension at t=210s covers (300, 510] -> P_useful = 0 -> SKIP!
    hour_gaps = [3500.0, 3600.0, 3700.0, 3800.0, 3900.0]
    assert keepalive.should_skip_low_ev_ping(
        0.02, 1.0, elapsed_idle_s=210.0, extension_s=300.0, turn_gaps=hour_gaps,
    ) is True

    # User regularly returns inside (300, 510] -> P_useful = 3/5 = 0.60 -> E[saving] = 0.60*1.0 - 0.11 = +0.49 -> WARM!
    window_gaps = [260.0, 320.0, 410.0, 480.0, 900.0]
    assert keepalive.should_skip_low_ev_ping(
        0.11, 1.0, elapsed_idle_s=210.0, extension_s=300.0, turn_gaps=window_gaps,
    ) is False

    # User always returns within 60s, now away 600s -> Laplace tail 1/12 = 8.3%: skip 10:1 (0.11), keep 50:1 (0.02).
    fast_gaps = [20.0, 30.0, 45.0, 50.0, 60.0, 40.0, 35.0, 55.0, 45.0, 50.0]
    assert keepalive.should_skip_low_ev_ping(
        0.11, 1.0, elapsed_idle_s=600.0, extension_s=300.0, turn_gaps=fast_gaps,
    ) is True
    assert keepalive.should_skip_low_ev_ping(
        0.02, 1.0, elapsed_idle_s=600.0, extension_s=300.0, turn_gaps=fast_gaps,
    ) is False


def test_pre_request_prefix_stability_verifier_detects_exact_break_cause(tmp_path):
    """Agent.sending() verifies prefix stability before every call, logs exact break cause,
    and ignores intentional rewind resets and compaction forks."""
    srv = FakeResponses([[say("one")], [say("two")], [say("three")], [say("four")]])
    try:
        h = make_session(tmp_path, srv.url, auth="none", model="minimax-m4")
        ag = runtime.Agent(h)
        ag.start()
        assert ag.submit("first")[0] == "replied"
        assert ag._last_prefix_check["status"] == "first"
        assert not ag.meta.get("prefix_breaks")

        assert ag.submit("second")[0] == "replied"
        assert ag._last_prefix_check["status"] == "stable"
        assert not ag.meta.get("prefix_breaks")

        # Unexpected mutation of an earlier history entry must be flagged with exact diverged_at index.
        ag.items[0]["content"][0]["text"] = "mutated first"
        assert ag.submit("third")[0] == "replied"
        assert ag._last_prefix_check["status"] == "history_mutated"
        assert ag._last_prefix_check["diverged_at"] is not None
        assert ag.meta["prefix_breaks"]["history_mutated"] == 1

        # Intentional rewind resets the baseline so the next turn is "first", not a spurious break.
        ag.rewind_to(0)
        assert ag.submit("fresh")[0] == "replied"
        assert ag._last_prefix_check["status"] == "first"
        assert ag.meta["prefix_breaks"]["history_mutated"] == 1
    finally:
        srv.close()

    # Pure comparator checks tools / route / transport_route (api_base/provider) / settings breaks explicitly.
    b1 = {"model": "m", "instructions": "sys", "tools": [{"name": "bash"}], "prompt_cache_key": "k1", "input": [{"a": 1}]}
    f1 = runtime.prefix_fingerprint(b1, "input", route_context={"api_base": "https://a.example/v1", "provider": "openai-responses"})
    f2_base = runtime.prefix_fingerprint(b1, "input", route_context={"api_base": "https://b.example/v1", "provider": "openai-responses"})
    assert runtime.compare_prefix_fingerprints(f1, f2_base)["status"] == "route"
    assert runtime.compare_prefix_fingerprints(f1, runtime.prefix_fingerprint({**b1, "prompt_cache_key": "k2"}, "input"))["status"] == "route"
    assert runtime.compare_prefix_fingerprints(f1, runtime.prefix_fingerprint({**b1, "tools": [{"name": "other"}]}, "input"))["status"] == "tools"
    assert runtime.compare_prefix_fingerprints(f1, runtime.prefix_fingerprint({**b1, "reasoning": {"effort": "high"}}, "input"))["status"] == "settings"


def test_canonical_tool_schemas_are_byte_identical_across_key_order_permutations():
    """Shuffled dict keys in tool schemas must serialize to byte-identical JSON across Responses, Chat, and Anthropic."""
    t_a = [{
        "type": "function",
        "name": "demo",
        "description": "Demo tool",
        "parameters": {
            "type": "object",
            "required": ["z", "a"],
            "additionalProperties": False,
            "properties": {
                "z": {"type": "string", "enum": ["second", "first"]},
                "a": {"description": "first prop", "type": "integer"},
            },
        },
    }]
    t_b = [{
        "parameters": {
            "properties": {
                "a": {"type": "integer", "description": "first prop"},
                "z": {"enum": ["second", "first"], "type": "string"},
            },
            "additionalProperties": False,
            "required": ["z", "a"],
            "type": "object",
        },
        "description": "Demo tool",
        "name": "demo",
        "type": "function",
    }]
    ag_a = SimpleNamespace(
        cfg={"model": "gpt-6.3-astra", "api_base": "https://umivo.pro/v1"},
        meta={"session_id": "s1"}, prompt="You are a coding agent.", tools=t_a, items=[], request_ends=[],
    )
    ag_b = SimpleNamespace(
        cfg={"model": "gpt-6.3-astra", "api_base": "https://umivo.pro/v1"},
        meta={"session_id": "s1"}, prompt="You are a coding agent.", tools=t_b, items=[], request_ends=[],
    )
    assert json.dumps(providers.Responses().body(ag_a, plan=False)["tools"]) == json.dumps(
        providers.Responses().body(ag_b, plan=False)["tools"]
    )
    assert json.dumps(providers.Chat().tools(t_a)) == json.dumps(providers.Chat().tools(t_b))
    assert json.dumps(providers.Anthropic().tools(t_a)) == json.dumps(providers.Anthropic().tools(t_b))
    # Required & enum list orders must remain preserved.
    canon = runtime.canonicalize_schema(t_b[0])
    assert canon["parameters"]["required"] == ["z", "a"]
    assert canon["parameters"]["properties"]["z"]["enum"] == ["second", "first"]


def test_separate_useful_vs_keepalive_telemetry_and_concurrent_ping_detection(tmp_path, isolated_home):
    """Concurrent pings on the same session state are blocked with 'concurrent_ping' even when max_pings > 1,
    and cache_economics_summary() cleanly separates useful calls from keep-alive pings."""
    h = make_session(
        tmp_path / "conc", "http://127.0.0.1:9/v1", auth="none", model="deepseek-v4.1-flash-1214",
        cache_keepalive_idle_min_context=1000, cache_keepalive_max_idle_pings=8,
        pricing_per_token={"input": 1e-6, "cached_input": 1e-7, "output": 5e-6},
    )
    a = runtime.Agent(h)
    a.start()
    a.items = [a.provider.user([{"type": "input_text", "text": "hello"}])]
    a.account({"usage": {
        "input_tokens": 40_000, "output_tokens": 500,
        "input_tokens_details": {"cached_tokens": 30_000},
    }})
    a.save_transcript()
    a.save_meta()

    b = runtime.Agent(h)
    b.start()

    entered = threading.Event()
    release = threading.Event()
    sent: list[int] = []

    def slow_ping(*_args):
        sent.append(1)
        entered.set()
        release.wait(timeout=5.0)
        return 200, json.dumps({
            "status": "completed",
            "usage": {"input_tokens": 40_000, "input_tokens_details": {"cached_tokens": 39_600}, "output_tokens": 4},
        }).encode()

    out_a: list[dict] = []
    t = threading.Thread(target=lambda: out_a.append(
        keepalive.send_keepalive_ping(a, threading.Event(), mode="idle", transport=slow_ping)
    ))
    t.start()
    assert entered.wait(timeout=5.0)

    # Even with max_idle_pings=8, Window B detects Window A's active lease and aborts with 'concurrent_ping'.
    res_b = keepalive.send_keepalive_ping(b, threading.Event(), mode="idle", transport=slow_ping)
    release.set()
    t.join(timeout=5.0)

    assert len(sent) == 1
    assert out_a and out_a[0]["ok"] is True
    assert res_b["ok"] is False and res_b["stop_reason"] == "concurrent_ping"

    # Second window sync() merges all keepalive token & hit counters without contaminating useful counters.
    b.sync()
    summary = runtime.cache_economics_summary(b.meta)
    assert summary["useful"]["calls"] == 1
    assert summary["useful"]["input_tokens"] == 40_000
    assert summary["useful"]["cached_tokens"] == 30_000
    assert summary["useful"]["hit_rate"] == pytest.approx(0.75)
    assert summary["keepalive"]["pings"] == 1
    assert summary["keepalive"]["input_tokens"] == 40_000
    assert summary["keepalive"]["cached_tokens"] == 39_600
    assert summary["keepalive"]["output_tokens"] == 4
    assert summary["keepalive"]["hits"] == 1
    assert summary["keepalive"]["misses"] == 0
    assert summary["keepalive"]["hit_rate"] == pytest.approx(0.99)
    assert summary["total_cost_usd"] == pytest.approx(
        summary["useful"]["cost_usd"] + summary["keepalive"]["cost_usd"], abs=1e-6,
    )
    assert 0.0 < summary["keepalive_cost_share"] < 1.0

    # UI integration: Controller.state() exposes cache_economics and ui.status_text() shows separate warm summary.
    from umivo import control, ui as ui_mod
    ctl = control.Controller(h, tmp_path)
    try:
        st = ctl.state()
        assert st["cache_economics"]["useful"]["calls"] == 1
        assert st["cache_economics"]["keepalive"]["pings"] == 1
        assert "warm 1p (99% cached," in ui_mod.status_text(ctl.agent)
    finally:
        ctl.close()

    # Mixed reported + unreported keepalive pings compute hit_rate over reported tokens only (not diluted),
    # and _stop_after_ping classifies unreported as 'cache_unreported' rather than 'cache_miss'.
    r_unrep = keepalive.send_keepalive_ping(
        a, threading.Event(), mode="idle",
        transport=lambda *args: (200, json.dumps({"usage": {"input_tokens": 40_000, "output_tokens": 2}}).encode()),
    )
    assert r_unrep["ok"] is True and r_unrep["cache_reported"] is False
    assert keepalive._stop_after_ping(r_unrep, r_unrep["ping_cost_usd"], 0.35) == "cache_unreported"
    mixed_ka = runtime.cache_economics_summary(a.meta)["keepalive"]
    assert mixed_ka["pings"] == 2 and mixed_ka["hits"] == 1 and mixed_ka["unreported"] == 1
    assert mixed_ka["hit_rate"] == pytest.approx(0.99)

    # Forking a session resets all keepalive token & hit/miss/unreported counters cleanly.
    forked_ag = runtime.Agent(session.fork(h))
    forked_ag.start()
    forked_ka = runtime.cache_economics_summary(forked_ag.meta)["keepalive"]
    assert forked_ka["pings"] == 0
    assert forked_ka["hits"] == forked_ka["misses"] == forked_ka["unreported"] == 0
    assert forked_ka["input_tokens"] == forked_ka["cached_tokens"] == 0


def test_legacy_cache_counter_migration_and_save_meta_preservation(tmp_path, isolated_home):
    """Upgrading sessions created before `*_reported_input_tokens` existed must never yield >100% cache hit rates,
    preserve exact historical denominators across reported and unreported follow-ups, and survive multi-window save_meta."""
    def _ping_resp(cached: int | None):
        usage: dict = {"input_tokens": 50_000, "output_tokens": 1}
        if cached is not None:
            usage["input_tokens_details"] = {"cached_tokens": cached}
        return lambda *_a: (200, json.dumps({"status": "completed", "usage": usage}).encode())

    # 1. Legacy keepalive hit (50k/50k, no keepalive_reported_input_tokens) + new 50k/50k ping -> 100% (never 200%).
    h1 = make_session(tmp_path / "leg_hit", "http://127.0.0.1:9/v1", auth="none", model="minimax-m4",
                      cache_keepalive_idle_min_context=1000)
    a1 = runtime.Agent(h1)
    a1.start()
    a1.items = [a1.provider.user([{"type": "input_text", "text": "hello"}])]
    a1.meta.update(last_context_tokens=50_000, last_cache_warm_at=time.time(),
                   keepalive_pings=1, keepalive_hits=1, keepalive_input_tokens=50_000,
                   keepalive_cached_tokens=50_000, keepalive_output_tokens=1)
    a1.meta.pop("keepalive_reported_input_tokens", None)
    a1.save_transcript()
    a1.save_meta()
    a1 = runtime.Agent(h1)
    a1.start()
    assert keepalive.send_keepalive_ping(a1, threading.Event(), mode="idle", transport=_ping_resp(50_000))["ok"]
    ka1 = runtime.cache_economics_summary(a1.meta)["keepalive"]
    assert ka1["hit_rate"] == 1.0
    assert ka1["input_tokens"] == 100_000 and ka1["cached_tokens"] == 100_000

    # 2. Legacy keepalive partial hit (30k/50k = 60%) + new unreported ping (50k/None) -> preserves 60%.
    h2 = make_session(tmp_path / "leg_unrep", "http://127.0.0.1:9/v1", auth="none", model="minimax-m4",
                      cache_keepalive_idle_min_context=1000)
    a2 = runtime.Agent(h2)
    a2.start()
    a2.items = [a2.provider.user([{"type": "input_text", "text": "hello"}])]
    a2.meta.update(last_context_tokens=50_000, last_cache_warm_at=time.time(),
                   keepalive_pings=1, keepalive_hits=1, keepalive_input_tokens=50_000,
                   keepalive_cached_tokens=30_000, keepalive_output_tokens=1)
    a2.meta.pop("keepalive_reported_input_tokens", None)
    a2.save_transcript()
    a2.save_meta()
    a2 = runtime.Agent(h2)
    a2.start()
    assert keepalive.send_keepalive_ping(a2, threading.Event(), mode="idle", transport=_ping_resp(None))["ok"]
    ka2 = runtime.cache_economics_summary(a2.meta)["keepalive"]
    assert ka2["hit_rate"] == pytest.approx(0.6)
    assert ka2["unreported"] == 1

    # 3. Legacy keepalive miss (0/50k) + new hit (50k/50k) -> 50%.
    h3 = make_session(tmp_path / "leg_miss", "http://127.0.0.1:9/v1", auth="none", model="minimax-m4",
                      cache_keepalive_idle_min_context=1000)
    a3 = runtime.Agent(h3)
    a3.start()
    a3.items = [a3.provider.user([{"type": "input_text", "text": "hello"}])]
    a3.meta.update(last_context_tokens=50_000, last_cache_warm_at=time.time(),
                   keepalive_pings=1, keepalive_misses=1, keepalive_input_tokens=50_000,
                   keepalive_cached_tokens=0, keepalive_output_tokens=1)
    a3.meta.pop("keepalive_reported_input_tokens", None)
    a3.save_transcript()
    a3.save_meta()
    a3 = runtime.Agent(h3)
    a3.start()
    assert keepalive.send_keepalive_ping(a3, threading.Event(), mode="idle", transport=_ping_resp(50_000))["ok"]
    assert runtime.cache_economics_summary(a3.meta)["keepalive"]["hit_rate"] == pytest.approx(0.5)

    # 4. Legacy useful chat (25k/50k = 50%, no cache_reported_input_tokens) + unreported call -> stays 50% (not 100%),
    #    followed by reported 50k/50k hit -> 75k/100k = 75%.
    ag_u = runtime.Agent(tmp_path / "leg_useful")
    ag_u.journal = lambda *a, **kw: None
    ag_u.meta.update(model_calls=1, input_tokens=50_000, cached_tokens=25_000, cache_hits=1,
                     cache_reported_input_tokens=0, cache_reads_incomplete=False, cache_unreported=0)
    ag_u.account({"usage": {"input_tokens": 50_000, "output_tokens": 10}})
    assert runtime.cache_economics_summary(ag_u.meta)["useful"]["hit_rate"] == pytest.approx(0.5)
    assert "50% cached (1 unreported)" == runtime.format_cache_summary(ag_u.meta, for_status_line=False)
    ag_u.account({"usage": {"input_tokens": 50_000, "output_tokens": 10,
                            "input_tokens_details": {"cached_tokens": 50_000}}})
    assert runtime.cache_economics_summary(ag_u.meta)["useful"]["hit_rate"] == pytest.approx(0.75)

    # 5. Legacy useful 50k/50k + new 50k/50k -> 100% (never 200%).
    ag_u2 = runtime.Agent(tmp_path / "leg_useful_100")
    ag_u2.journal = lambda *a, **kw: None
    ag_u2.meta.update(model_calls=1, input_tokens=50_000, cached_tokens=50_000, cache_hits=1,
                      cache_reported_input_tokens=0)
    ag_u2.account({"usage": {"input_tokens": 50_000, "output_tokens": 10,
                             "input_tokens_details": {"cached_tokens": 50_000}}})
    assert runtime.cache_economics_summary(ag_u2.meta)["useful"]["hit_rate"] == 1.0
    assert runtime.format_cache_summary(ag_u2.meta, for_status_line=False) == "100% cached"

    # 6. Multi-window save_meta() must preserve ALL keepalive token/hit counters written by another window,
    #    and Controller.context() must return fresh cache_economics directly.
    h_mw = make_session(tmp_path / "mw_save", "http://127.0.0.1:9/v1", auth="none", model="minimax-m4",
                        cache_keepalive_idle_min_context=1000,
                        pricing_per_token={"input": 1e-5, "cached_input": 1e-7, "output": 1e-5})
    w1 = runtime.Agent(h_mw)
    w1.start()
    w1.items = [w1.provider.user([{"type": "input_text", "text": "hello"}])]
    w1.meta.update(last_context_tokens=50_000, last_cache_warm_at=time.time())
    w1.save_transcript()
    w1.save_meta()
    w2 = runtime.Agent(h_mw)
    w2.start()
    assert keepalive.send_keepalive_ping(w1, threading.Event(), mode="idle", transport=_ping_resp(49_000))["ok"]
    # Window 2 saves meta without having synced first: must NOT wipe Window 1's keepalive token/hit counters!
    w2.save_meta()
    reloaded = runtime.Agent(h_mw)
    reloaded.start()
    ka_mw = runtime.cache_economics_summary(reloaded.meta)["keepalive"]
    assert ka_mw["pings"] == 1 and ka_mw["hits"] == 1
    assert ka_mw["input_tokens"] == 50_000 and ka_mw["cached_tokens"] == 49_000
    assert ka_mw["hit_rate"] == pytest.approx(0.98)
    from umivo import control
    ctl = control.Controller(h_mw, tmp_path)
    try:
        ctx = ctl.context()
        assert ctx["cache_economics"]["keepalive"]["hit_rate"] == pytest.approx(0.98)
    finally:
        ctl.close()

    # 7. Legacy MIXED history without journal (2 pings x 50k: 1 hit 25k + 1 unreported, no rep_in) ->
    #    must report hit_rate=None & hit_rate_unknown=True ("insufficient data"), NEVER false 100%,
    #    both before and after a new 50k/50k ping, and forking clears the unknown flag cleanly.
    h_mix = make_session(tmp_path / "leg_mixed_no_j", "http://127.0.0.1:9/v1", auth="none", model="minimax-m4",
                         cache_keepalive_idle_min_context=1000)
    a_mix = runtime.Agent(h_mix)
    a_mix.start()
    a_mix.items = [a_mix.provider.user([{"type": "input_text", "text": "hello"}])]
    a_mix.meta.update(last_context_tokens=50_000, last_cache_warm_at=time.time())
    a_mix.save_transcript()
    a_mix.save_meta()
    raw_mix = json.loads((a_mix.state_dir / "meta.json").read_text())
    raw_mix.update(keepalive_pings=2, keepalive_hits=1, keepalive_misses=0, keepalive_unreported=1,
                   keepalive_input_tokens=100_000, keepalive_cached_tokens=25_000)
    raw_mix.pop("keepalive_reported_input_tokens", None)
    (a_mix.state_dir / "meta.json").write_text(json.dumps(raw_mix))
    from umivo import ui as ui_mod
    b_mix = runtime.Agent(h_mix)
    b_mix.start()
    eco_m0 = runtime.cache_economics_summary(b_mix.meta)["keepalive"]
    assert eco_m0["hit_rate"] is None and eco_m0["hit_rate_unknown"] is True
    assert "insufficient data" in ui_mod.status_text(b_mix)
    assert keepalive.send_keepalive_ping(b_mix, threading.Event(), mode="idle", transport=_ping_resp(50_000))["ok"]
    b_mix2 = runtime.Agent(h_mix)
    b_mix2.start()
    eco_m1 = runtime.cache_economics_summary(b_mix2.meta)["keepalive"]
    assert eco_m1["hit_rate"] is None and eco_m1["hit_rate_unknown"] is True
    # Forking resets keepalive_reported_input_unknown so fresh pings compute exact rate.
    f_mix = runtime.Agent(session.fork(h_mix))
    f_mix.start()
    assert f_mix.meta.get("keepalive_reported_input_unknown") is None
    assert runtime.cache_economics_summary(f_mix.meta)["keepalive"]["hit_rate_unknown"] is False

    # 8. Legacy MIXED history WITH unambiguous journal.jsonl -> exact recovery (50% -> 75%) for both keepalive and useful!
    h_jrec = make_session(tmp_path / "leg_mixed_with_j", "http://127.0.0.1:9/v1", auth="none", model="minimax-m4",
                          cache_keepalive_idle_min_context=1000)
    a_j = runtime.Agent(h_jrec)
    a_j.start()
    a_j.items = [a_j.provider.user([{"type": "input_text", "text": "hello"}])]
    a_j.meta.update(last_context_tokens=50_000, last_cache_warm_at=time.time())
    a_j.save_transcript()
    a_j.save_meta()
    (a_j.log_dir / "journal.jsonl").write_text("\n".join([
        json.dumps({"kind": "keepalive_ping", "ok": True, "input_tokens": 50_000, "cached_tokens": 25_000}),
        json.dumps({"kind": "keepalive_ping", "ok": True, "input_tokens": 50_000, "cached_tokens": 0}),
        json.dumps({"kind": "model_call", "input_tokens": 50_000, "cached_tokens": 25_000, "cache_reads_reported": True}),
        json.dumps({"kind": "model_call", "input_tokens": 50_000, "cached_tokens": 0, "cache_reads_reported": False}),
    ]) + "\n")
    raw_j = json.loads((a_j.state_dir / "meta.json").read_text())
    raw_j.update(
        keepalive_pings=2, keepalive_hits=1, keepalive_misses=0, keepalive_unreported=1,
        keepalive_input_tokens=100_000, keepalive_cached_tokens=25_000,
        model_calls=2, input_tokens=100_000, cached_tokens=25_000,
        cache_hits=1, cache_misses=0, cache_unreported=1, cache_reads_incomplete=True,
    )
    raw_j.pop("keepalive_reported_input_tokens", None)
    raw_j.pop("cache_reported_input_tokens", None)
    (a_j.state_dir / "meta.json").write_text(json.dumps(raw_j))
    b_j = runtime.Agent(h_jrec)
    b_j.start()
    eco_j0 = runtime.cache_economics_summary(b_j.meta)
    assert eco_j0["keepalive"]["hit_rate"] == pytest.approx(0.5) and eco_j0["keepalive"]["hit_rate_unknown"] is False
    assert eco_j0["useful"]["hit_rate"] == pytest.approx(0.5) and eco_j0["useful"]["hit_rate_unknown"] is False
    assert keepalive.send_keepalive_ping(b_j, threading.Event(), mode="idle", transport=_ping_resp(50_000))["ok"]
    b_j.account({"usage": {"input_tokens": 50_000, "output_tokens": 5, "input_tokens_details": {"cached_tokens": 50_000}}})
    b_j.save_meta()
    b_j2 = runtime.Agent(h_jrec)
    b_j2.start()
    eco_j1 = runtime.cache_economics_summary(b_j2.meta)
    assert eco_j1["keepalive"]["hit_rate"] == pytest.approx(0.75)
    assert eco_j1["useful"]["hit_rate"] == pytest.approx(0.75)

    # 9. Ambiguous legacy journal (both misses>0 and unreported>0 without cache_reported flags) -> refuses to guess (None).
    h_amb = make_session(tmp_path / "leg_mixed_ambig", "http://127.0.0.1:9/v1", auth="none", model="minimax-m4",
                         cache_keepalive_idle_min_context=1000)
    a_amb = runtime.Agent(h_amb)
    a_amb.start()
    a_amb.save_meta()
    (a_amb.log_dir / "journal.jsonl").write_text("\n".join([
        json.dumps({"kind": "keepalive_ping", "ok": True, "input_tokens": 50_000, "cached_tokens": 25_000}),
        json.dumps({"kind": "keepalive_ping", "ok": True, "input_tokens": 50_000, "cached_tokens": 0}),
        json.dumps({"kind": "keepalive_ping", "ok": True, "input_tokens": 30_000, "cached_tokens": 0}),
    ]) + "\n")
    raw_amb = json.loads((a_amb.state_dir / "meta.json").read_text())
    raw_amb.update(keepalive_pings=3, keepalive_hits=1, keepalive_misses=1, keepalive_unreported=1,
                   keepalive_input_tokens=130_000, keepalive_cached_tokens=25_000)
    raw_amb.pop("keepalive_reported_input_tokens", None)
    (a_amb.state_dir / "meta.json").write_text(json.dumps(raw_amb))
    b_amb = runtime.Agent(h_amb)
    b_amb.start()
    assert runtime.cache_economics_summary(b_amb.meta)["keepalive"]["hit_rate"] is None
    assert runtime.cache_economics_summary(b_amb.meta)["keepalive"]["hit_rate_unknown"] is True

    # 10. Partially migrated complete sessions (`partial_counter`: unrep==0, rep_in=50k < inp=100k) ->
    #     repaired to exact 25% -> 50% on both keepalive and useful.
    h_pc = make_session(tmp_path / "leg_partial_cnt", "http://127.0.0.1:9/v1", auth="none", model="minimax-m4",
                        cache_keepalive_idle_min_context=1000)
    a_pc = runtime.Agent(h_pc)
    a_pc.start()
    a_pc.items = [a_pc.provider.user([{"type": "input_text", "text": "hello"}])]
    a_pc.meta.update(last_context_tokens=50_000, last_cache_warm_at=time.time())
    a_pc.save_transcript()
    a_pc.save_meta()
    raw_pc = json.loads((a_pc.state_dir / "meta.json").read_text())
    raw_pc.update(
        keepalive_pings=2, keepalive_hits=1, keepalive_misses=1, keepalive_unreported=0,
        keepalive_input_tokens=100_000, keepalive_cached_tokens=25_000, keepalive_reported_input_tokens=50_000,
        model_calls=2, input_tokens=100_000, cached_tokens=25_000,
        cache_hits=1, cache_misses=1, cache_unreported=0, cache_reads_incomplete=False,
        cache_reported_input_tokens=50_000,
    )
    (a_pc.state_dir / "meta.json").write_text(json.dumps(raw_pc))
    b_pc = runtime.Agent(h_pc)
    b_pc.start()
    assert runtime.cache_economics_summary(b_pc.meta)["keepalive"]["hit_rate"] == pytest.approx(0.25)
    assert runtime.cache_economics_summary(b_pc.meta)["useful"]["hit_rate"] == pytest.approx(0.25)
    assert keepalive.send_keepalive_ping(b_pc, threading.Event(), mode="idle", transport=_ping_resp(50_000))["ok"]
    b_pc.account({"usage": {"input_tokens": 50_000, "output_tokens": 5, "input_tokens_details": {"cached_tokens": 50_000}}})
    b_pc.save_meta()
    b_pc2 = runtime.Agent(h_pc)
    b_pc2.start()
    assert runtime.cache_economics_summary(b_pc2.meta)["keepalive"]["hit_rate"] == pytest.approx(0.5)
    assert runtime.cache_economics_summary(b_pc2.meta)["useful"]["hit_rate"] == pytest.approx(0.5)

    # 11. Legacy useful mixed session without journal renders "insufficient data" instead of false 100%.
    ag_umix = runtime.Agent(tmp_path / "leg_useful_mix")
    ag_umix.journal = lambda *a, **kw: None
    ag_umix.meta.update(model_calls=2, input_tokens=100_000, cached_tokens=25_000,
                        cache_hits=1, cache_unreported=1, cache_reads_incomplete=True,
                        cache_reported_input_tokens=0)
    assert runtime.cache_economics_summary(ag_umix.meta)["useful"]["hit_rate"] is None
    assert "insufficient data" in runtime.format_cache_summary(ag_umix.meta, for_status_line=False)
    ag_umix.account({"usage": {"input_tokens": 50_000, "output_tokens": 5, "input_tokens_details": {"cached_tokens": 50_000}}})
    assert runtime.cache_economics_summary(ag_umix.meta)["useful"]["hit_rate"] is None
    assert "insufficient data" in runtime.format_cache_summary(ag_umix.meta, for_status_line=True)

    # 12. Pre-v2 sessions (`cache_stats_version < 2`) with superficially plausible but wrong denominators
    #     (25k, 40k, 80k) must be re-verified once against `journal.jsonl` for both useful and keepalive.
    for saved in (None, 25_000, 40_000, 50_000, 80_000):
        h_v2 = make_session(tmp_path / f"leg_v2_{saved}", "http://127.0.0.1:9/v1", auth="none", model="minimax-m4",
                            cache_keepalive_idle_min_context=1000)
        a_v2 = runtime.Agent(h_v2)
        a_v2.start()
        a_v2.items = [a_v2.provider.user([{"type": "input_text", "text": "hello"}])]
        a_v2.meta.update(last_context_tokens=50_000, last_cache_warm_at=time.time())
        a_v2.save_transcript()
        a_v2.save_meta()
        rows = [
            {"kind": kind, "ok": True, "input_tokens": 50_000, "cached_tokens": c,
             "cache_reported": bool(c), "cache_reads_reported": bool(c)}
            for kind in ("model_call", "keepalive_ping")
            for c in (25_000, 0)
        ]
        (a_v2.log_dir / "journal.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
        raw_v2 = json.loads((a_v2.state_dir / "meta.json").read_text())
        raw_v2.update(
            keepalive_pings=2, keepalive_hits=1, keepalive_input_tokens=100_000, keepalive_cached_tokens=25_000,
            keepalive_unreported=1, model_calls=2, input_tokens=100_000, cached_tokens=25_000,
            cache_hits=1, cache_unreported=1, cache_reads_incomplete=True,
        )
        for field in ("cache_reported_input_tokens", "keepalive_reported_input_tokens"):
            if saved is None:
                raw_v2.pop(field, None)
            else:
                raw_v2[field] = saved
        (a_v2.state_dir / "meta.json").write_text(json.dumps(raw_v2))
        b_v2 = runtime.Agent(h_v2)
        assert b_v2.start()
        assert b_v2.meta.get("cache_stats_version") == runtime.CACHE_STATS_VERSION
        eco0 = runtime.cache_economics_summary(b_v2.meta)
        assert eco0["useful"]["hit_rate"] == pytest.approx(0.5)
        assert eco0["keepalive"]["hit_rate"] == pytest.approx(0.5)
        assert keepalive.send_keepalive_ping(b_v2, threading.Event(), mode="idle", transport=_ping_resp(50_000))["ok"]
        b_v2.account({"usage": {"input_tokens": 50_000, "cached_tokens": 50_000, "output_tokens": 1}})
        b_v2.save_meta()
        b_v2_re = runtime.Agent(h_v2)
        assert b_v2_re.start()
        eco1 = runtime.cache_economics_summary(b_v2_re.meta)
        assert eco1["useful"]["hit_rate"] == pytest.approx(0.75)
        assert eco1["keepalive"]["hit_rate"] == pytest.approx(0.75)

    # 13. Corrupted journal counters ("unknown", negative, bool, list) must never crash Agent.start().
    for bad_val in ("unknown", -5, True, [50_000]):
        h_bad = make_session(tmp_path / f"leg_corrupt_{type(bad_val).__name__}", "http://127.0.0.1:9/v1",
                             auth="none", model="minimax-m4", cache_keepalive_idle_min_context=1000)
        a_bad = runtime.Agent(h_bad)
        a_bad.start()
        a_bad.save_meta()
        raw_bad = json.loads((a_bad.state_dir / "meta.json").read_text())
        raw_bad.update(keepalive_pings=2, keepalive_hits=1, keepalive_input_tokens=100_000,
                       keepalive_cached_tokens=25_000, keepalive_unreported=1,
                       keepalive_reported_input_tokens=25_000)
        (a_bad.state_dir / "meta.json").write_text(json.dumps(raw_bad))
        (a_bad.log_dir / "journal.jsonl").write_text(
            json.dumps({"kind": "keepalive_ping", "ok": True, "input_tokens": bad_val}) + "\n"
        )
        b_bad = runtime.Agent(h_bad)
        assert b_bad.start()
        eco_bad = runtime.cache_economics_summary(b_bad.meta)["keepalive"]
        assert eco_bad["hit_rate"] is None and eco_bad["hit_rate_unknown"] is True

    # 14. Migration must persist cache_stats_version=2 on first open (strictly one journal read across restarts).
    h_once = make_session(tmp_path / "leg_once", "http://127.0.0.1:9/v1", auth="none", model="minimax-m4")
    a_once = runtime.Agent(h_once)
    a_once.start()
    a_once.add_user_context("existing-note")
    a_once.save_meta()
    a_once.close()
    p_once = a_once.state_dir / "meta.json"
    raw_once = json.loads(p_once.read_text())
    raw_once.pop("cache_stats_version", None)
    raw_once.update(model_calls=2, input_tokens=100_000, cached_tokens=25_000,
                    cache_hits=1, cache_unreported=1, cache_reads_incomplete=True,
                    cache_reported_input_tokens=25_000)
    p_once.write_text(json.dumps(raw_once))
    (a_once.log_dir / "journal.jsonl").write_text("\n".join([
        json.dumps({"kind": "model_call", "input_tokens": 50_000, "cached_tokens": 25_000, "cache_reads_reported": True}),
        json.dumps({"kind": "model_call", "input_tokens": 50_000, "cached_tokens": 0, "cache_reads_reported": False}),
    ]) + "\n")
    orig_recover = runtime._recover_reported_input_from_journal
    read_calls: list[int] = []

    def spy_recover(*args, **kwargs):
        read_calls.append(1)
        return orig_recover(*args, **kwargs)

    runtime._recover_reported_input_from_journal = spy_recover  # type: ignore[assignment]
    try:
        for _ in range(2):
            b_o = runtime.Agent(h_once)
            assert b_o.start()
            assert runtime.cache_economics_summary(b_o.meta)["useful"]["hit_rate"] == pytest.approx(0.5)
            b_o.close()
            assert json.loads(p_once.read_text()).get("cache_stats_version") == runtime.CACHE_STATS_VERSION
    finally:
        runtime._recover_reported_input_from_journal = orig_recover  # type: ignore[assignment]
    assert len(read_calls) == 1

    # 15. Per-record physical invariant (cached_tokens > input_tokens in one journal row) -> rejected (None).
    h_imp = make_session(tmp_path / "leg_impossible", "http://127.0.0.1:9/v1", auth="none", model="minimax-m4")
    a_imp = runtime.Agent(h_imp)
    a_imp.start()
    a_imp.save_meta()
    a_imp.close()
    raw_imp = json.loads((a_imp.state_dir / "meta.json").read_text())
    raw_imp.pop("cache_stats_version", None)
    raw_imp.update(model_calls=3, input_tokens=100_000, cached_tokens=55_000,
                   cache_hits=1, cache_misses=1, cache_unreported=1, cache_reads_incomplete=True,
                   cache_reported_input_tokens=25_000)
    (a_imp.state_dir / "meta.json").write_text(json.dumps(raw_imp))
    (a_imp.log_dir / "journal.jsonl").write_text("\n".join([
        json.dumps({"kind": "model_call", "input_tokens": 50_000, "cached_tokens": 55_000, "cache_reads_reported": True}),
        json.dumps({"kind": "model_call", "input_tokens": 10_000, "cached_tokens": 0, "cache_reads_reported": False}),
        json.dumps({"kind": "model_call", "input_tokens": 40_000, "cached_tokens": 0, "cache_reads_reported": True}),
    ]) + "\n")
    b_imp = runtime.Agent(h_imp)
    assert b_imp.start()
    eco_imp = runtime.cache_economics_summary(b_imp.meta)["useful"]
    assert eco_imp["hit_rate"] is None and eco_imp["hit_rate_unknown"] is True
    b_imp.close()

    # 16. Corrupted numeric counters in meta.json must never crash submit()/account() or drop the model's reply.
    for bad_key in ("cached_tokens", "input_tokens", "cache_hits", "model_calls", "cost_usd", "turn", "t0"):
        srv_bad = FakeResponses([[say("reply-marker")]])
        try:
            h_cm = make_session(tmp_path / f"corrupt_meta_{bad_key}", srv_bad.url, auth="none", model="minimax-m4")
            a_cm = runtime.Agent(h_cm)
            a_cm.start()
            a_cm.add_user_context("existing-note")
            a_cm.save_meta()
            a_cm.close()
            p_cm = a_cm.state_dir / "meta.json"
            raw_cm = json.loads(p_cm.read_text())
            raw_cm.pop("cache_stats_version", None)
            raw_cm.update(model_calls=2, input_tokens=100_000, cached_tokens=25_000,
                          cache_hits=1, cache_unreported=1, cache_reads_incomplete=True)
            raw_cm[bad_key] = "unknown"
            raw_cm["idle_warming"] = {"pings": "unknown", "spent": "unknown"}
            p_cm.write_text(json.dumps(raw_cm))
            b_cm = runtime.Agent(h_cm)
            assert b_cm.start()
            assert b_cm.submit("next")[0] == "replied"
            b_cm.close()
            c_cm = runtime.Agent(h_cm)
            assert c_cm.start()
            assert "existing-note" in str(c_cm.items) and "reply-marker" in str(c_cm.items)
            assert json.loads(p_cm.read_text()).get("cache_stats_version") == runtime.CACHE_STATS_VERSION
            c_cm.close()
        finally:
            srv_bad.close()

    # 17. Corrupted non-dict `idle_warming` (None, str, list) must never crash idle keepalive commit.
    for bad_idle in (None, "unknown", [], {"pings": "unknown"}):
        h_bi = make_session(tmp_path / f"bad_idle_{type(bad_idle).__name__}", "http://127.0.0.1:9/v1",
                            auth="none", model="minimax-m4", cache_keepalive_idle_min_context=1000)
        a_bi = runtime.Agent(h_bi)
        a_bi.start()
        a_bi.items = [a_bi.provider.user([{"type": "input_text", "text": "hello"}])]
        a_bi.meta.update(last_context_tokens=50_000, last_cache_warm_at=time.time())
        a_bi.save_transcript()
        a_bi.save_meta()
        a_bi.close()
        p_bi = a_bi.state_dir / "meta.json"
        raw_bi = json.loads(p_bi.read_text())
        raw_bi["idle_warming"] = bad_idle
        raw_bi["prefix_breaks"] = {"history_mutated": "unknown"}
        raw_bi["turn_gaps_s"] = [10.0, "unknown", None]
        p_bi.write_text(json.dumps(raw_bi))
        b_bi = runtime.Agent(h_bi)
        assert b_bi.start()
        assert b_bi.meta.get("prefix_breaks") == {"history_mutated": 0}
        assert b_bi.meta.get("turn_gaps_s") == [10.0]
        r_bi = keepalive.send_keepalive_ping(b_bi, threading.Event(), mode="idle", transport=_ping_resp(50_000))
        assert r_bi["ok"] is True and b_bi.meta.get("keepalive_pings") == 1
        b_bi.close()

    # 18. Migrating BOTH useful and keepalive mixed legacy history reads journal.jsonl strictly once total.
    from pathlib import Path as _Path
    h_both = make_session(tmp_path / "leg_both_once", "http://127.0.0.1:9/v1", auth="none", model="minimax-m4")
    a_both = runtime.Agent(h_both)
    a_both.start()
    a_both.save_meta()
    a_both.close()
    p_both = a_both.state_dir / "meta.json"
    j_both = a_both.log_dir / "journal.jsonl"
    raw_both = json.loads(p_both.read_text())
    raw_both.pop("cache_stats_version", None)
    raw_both.update(
        model_calls=2, input_tokens=100_000, cached_tokens=25_000, cache_hits=1, cache_unreported=1,
        cache_reads_incomplete=True, cache_reported_input_tokens=25_000,
        keepalive_pings=2, keepalive_hits=1, keepalive_input_tokens=100_000, keepalive_cached_tokens=25_000,
        keepalive_unreported=1, keepalive_reported_input_tokens=25_000,
    )
    p_both.write_text(json.dumps(raw_both))
    j_both.write_text("\n".join(
        json.dumps({"kind": kind, "ok": True, "input_tokens": 50_000, "cached_tokens": c,
                    "cache_reported": bool(c), "cache_reads_reported": bool(c)})
        for kind in ("model_call", "keepalive_ping")
        for c in (25_000, 0)
    ) + "\n")
    orig_read_text = _Path.read_text
    j_reads: list[int] = []

    def spy_read_text(self, *args, **kwargs):
        if self == j_both:
            j_reads.append(1)
        return orig_read_text(self, *args, **kwargs)

    _Path.read_text = spy_read_text  # type: ignore[method-assign]
    try:
        for _ in range(2):
            b_both = runtime.Agent(h_both)
            assert b_both.start()
            eco_both = runtime.cache_economics_summary(b_both.meta)
            assert eco_both["useful"]["hit_rate"] == pytest.approx(0.5)
            assert eco_both["keepalive"]["hit_rate"] == pytest.approx(0.5)
            b_both.close()
    finally:
        _Path.read_text = orig_read_text  # type: ignore[method-assign]
    assert len(j_reads) == 1
