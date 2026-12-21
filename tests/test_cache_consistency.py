"""Cross-chat prefix, usage aliases and warm-up accounting. No network calls."""
import json
import threading
import time

import pytest

from umivo import memory, session
from umivo.runtime import agent as runtime, keepalive, providers


@pytest.mark.parametrize("aliases", [
    {"prompt_cache_hit_tokens": 4096},
    {"input_tokens_details": {"cached_tokens": 0}, "prompt_cache_hit_tokens": 4096},
    {"prompt_tokens_details": {"cached_tokens": 0}, "input_tokens_details": {"cached_tokens": 4096}},
    {"prompt_tokens_details": {"cached_tokens": 4096}, "input_tokens_details": {"cached_tokens": 4096},
     "prompt_cache_hit_tokens": 4096},
    {"input_tokens_details": {"cached_tokens": 128}, "prompt_cache_hit_tokens": 4096},
])
def test_one_count_for_responses_chat_keepalive_and_journal(tmp_path, aliases):
    ag = runtime.Agent(tmp_path)
    ag.cfg.update(model="deepseek-v4.1-flash-1214",
                  pricing_per_token=dict(input=3e-7, cached_input=6e-9, output=1.2e-6))
    events = []
    ag.journal = lambda kind, **event: events.append(event)
    response = {"usage": dict(input_tokens=4179, output_tokens=19, **aliases)}
    ag.account(response)
    assert ag.meta["cached_tokens"] == events[-1]["cached_tokens"] == 4096
    assert ag.meta["cost_usd"] == round(83 * 3e-7 + 4096 * 6e-9 + 19 * 1.2e-6, 6)
    assert keepalive._extract_usage(response) == (4179, 4096, 19)
    chat = providers.Chat.usage(dict(prompt_tokens=4179, completion_tokens=19, **aliases))
    assert chat["input_tokens_details"]["cached_tokens"] == 4096


@pytest.mark.parametrize("usage, reads, writes", [
    ({"prompt_tokens": 9000, "prompt_tokens_details": {"cached_tokens": 7000}}, 7000, None),
    ({"input_tokens": 9000, "cache_read_input_tokens": 7000, "cache_creation_input_tokens": 900}, 7000, 900),
    ({"input_tokens": 9000, "cache_read_tokens": 6500, "cache_write_tokens": 400}, 6500, 400),
    ({"input_tokens": 9000, "prompt_tokens_details": {"cache_creation_tokens": 512}}, None, 512),
    ({"input_tokens": 9000}, None, None),
    ({}, None, None),
    ({"prompt_cache_hit_tokens": -5, "cache_read_input_tokens": 300}, 300, None),
])
def test_gateway_cache_aliases_normalize_reads_and_writes(usage, reads, writes):
    from umivo.runtime import providers as p
    assert p.cache_read_tokens(usage) == reads
    assert p.cache_write_tokens(usage) == writes
    chat = providers.Chat.usage(usage)
    assert chat["input_tokens_details"]["cached_tokens"] == reads
    assert chat["input_tokens_details"]["cache_write_tokens"] == writes


def test_missing_cache_usage_stays_unknown_in_normalized_chat_response():
    normalized = providers.Chat.usage({"prompt_tokens": 9000, "completion_tokens": 12})
    assert normalized["input_tokens_details"] == {"cached_tokens": None, "cache_write_tokens": None}
    assert normalized["input_tokens"] == 9000 and normalized["output_tokens"] == 12


def test_missing_cache_usage_marks_session_statistics_incomplete(tmp_path):
    agent = runtime.Agent(tmp_path)
    agent.cfg.update(model="deepseek-v4.1-flash-1214",
                     pricing_per_token=dict(input=1e-6, cached_input=1e-8, output=1e-6))
    events = []
    agent.journal = lambda kind, **ev: events.append((kind, ev))
    agent.account({"usage": {"input_tokens": 1000, "output_tokens": 10}})
    assert agent.meta["usage_incomplete"] is True
    assert agent.meta["cache_reads_incomplete"] is True
    assert agent.meta["cached_tokens"] == 0
    assert agent.meta["cache_unreported"] == 1
    assert agent.meta["cache_misses"] == 0
    assert agent.meta["last_cache_status"] == "unreported"
    assert events[-1][1]["cache_status"] == "unreported"
    assert "cache unreported" in agent.status_line()
    assert agent.meta["cost_usd"] == round(1000e-6 + 10e-6, 6)


def test_three_state_cache_classification_hit_confirmed_miss_and_unreported(tmp_path):
    # 1. Hit (OpenAI/DeepSeek without cache_write_tokens must NOT flag usage_incomplete).
    ag_hit = runtime.Agent(tmp_path / "hit")
    ag_hit.cfg.update(model="deepseek-v4.1-flash-1214")
    hit_events = []
    ag_hit.journal = lambda kind, **ev: hit_events.append(ev)
    ag_hit.account({"usage": {"input_tokens": 1000, "output_tokens": 20,
                              "input_tokens_details": {"cached_tokens": 800}}})
    assert ag_hit.meta.get("usage_incomplete") is not True
    assert ag_hit.meta["cache_hits"] == 1 and ag_hit.meta["cache_misses"] == 0 and ag_hit.meta["cache_unreported"] == 0
    assert ag_hit.meta["last_cache_status"] == hit_events[-1]["cache_status"] == "hit"
    assert "cached 800 (80%)" in ag_hit.status_line()

    # Mixed hit + unreported computes cache % over reported calls only (not diluted to 40%).
    ag_hit.account({"usage": {"input_tokens": 1000, "output_tokens": 10}})
    assert ag_hit.meta["cache_unreported"] == 1
    assert ag_hit.meta["cache_reported_input_tokens"] == 1000
    assert "cached 800 (80% on reported; 1 unreported)" in ag_hit.status_line()

    # 2. Confirmed miss (cached_tokens=0 explicitly reported).
    ag_miss = runtime.Agent(tmp_path / "miss")
    ag_miss.cfg.update(model="deepseek-v4.1-flash-1214")
    ag_miss.journal = lambda *a, **kw: None
    ag_miss.account({"usage": {"input_tokens": 1000, "output_tokens": 10,
                               "input_tokens_details": {"cached_tokens": 0}}})
    assert ag_miss.meta.get("usage_incomplete") is not True
    assert ag_miss.meta["cache_misses"] == 1 and ag_miss.meta["cache_unreported"] == 0
    assert ag_miss.meta["last_cache_status"] == "miss"
    assert "cached 0 (miss)" in ag_miss.status_line()
    assert ag_miss._prefix_cache_active() is True
    # One warm miss after cold start does not poison caching (could be a one-off rebalance/eviction).
    ag_miss.account({"usage": {"input_tokens": 1000, "output_tokens": 10,
                               "input_tokens_details": {"cached_tokens": 0}}})
    assert ag_miss.meta["warm_cache_misses"] == 1
    assert ag_miss._prefix_cache_active() is True
    # Two consecutive warm-prefix misses prove the endpoint is genuinely uncached.
    ag_miss.account({"usage": {"input_tokens": 1000, "output_tokens": 10,
                               "input_tokens_details": {"cached_tokens": 0}}})
    assert ag_miss.meta["warm_cache_misses"] == 2
    assert ag_miss._prefix_cache_active() is False

    # 3. Unreported calls NEVER falsely mark prefix caching inactive.
    ag_unrep = runtime.Agent(tmp_path / "unrep")
    ag_unrep.cfg.update(model="deepseek-v4.1-flash-1214")
    ag_unrep.journal = lambda *a, **kw: None
    for _ in range(3):
        ag_unrep.account({"usage": {"input_tokens": 1000, "output_tokens": 10}})
    assert ag_unrep.meta["cache_unreported"] == 3 and ag_unrep.meta["cache_misses"] == 0
    assert ag_unrep._prefix_cache_active() is True
    assert "cache unreported" in ag_unrep.status_line()
    assert runtime.format_cache_summary(ag_unrep.meta, for_status_line=False) == "cache unreported"


def test_memory_change_keeps_project_instructions_and_tools_in_prefix(tmp_path):
    (tmp_path / "AGENTS.md").write_text("Shared project instructions")
    blocks = []
    for color in ("blue", "orange"):
        memory.command("clear global", None)
        memory.command("add Diagram color " + color, None)
        ctx = session.context_block(tmp_path, mcp_names=["crm"], chat_dir=tmp_path)
        blocks.append(ctx.split('<user_instructions source="memory">'))
    assert blocks[0][0] == blocks[1][0]
    assert "Shared project instructions" in blocks[0][0] and "crm" in blocks[0][0]
    assert "blue" in blocks[0][1] and "blue" not in blocks[1][1] and "orange" in blocks[1][1]


@pytest.fixture
def warm(tmp_path):
    ag = runtime.Agent(tmp_path)
    ag.cfg.update(model="deepseek-v4.1-flash-1214", reasoning_effort="none",
                  api_base="http://localhost", auth="none")
    ag.items = [ag.provider.user([{"type": "input_text", "text": "test"}])]
    ag.meta.update(last_context_tokens=30000, last_cache_warm_at=time.time())
    ag.save_meta = lambda: None
    ag.journal = lambda *args, **kw: None
    return ag


def test_cold_ping_cannot_rearm_on_reconnect(warm):
    idle = keepalive.IdleKeepAlive(warm)
    assert idle.eligible()
    payload = json.dumps({"usage": {"input_tokens": 30000, "prompt_cache_hit_tokens": 0, "output_tokens": 1}})
    result = keepalive.send_keepalive_ping(warm, threading.Event(), transport=lambda *args: (200, payload.encode()))
    assert result["ok"] and warm.meta["keepalive_pings"] == 1 and warm.meta["keepalive_cost_usd"] > 0
    assert not idle.eligible() and not result["warm_at"]
    assert keepalive._stop_after_ping(result, result["ping_cost_usd"], 0.35) == "cache_miss"


def test_skip_unprofitable_warmups_and_predict_budget(warm):
    warm.cfg["pricing_per_token"] = dict(input=1e-6, cached_input=9e-7, output=1e-6)
    assert not keepalive.IdleKeepAlive(warm).eligible()
    assert not keepalive.InFlightKeepAlive(warm)._should_start()
    result = dict(cached_tokens=20000, ping_cost_usd=0.1, miss_cost_usd=1.0)
    assert keepalive._stop_after_ping(result, 0.2, 0.35) is None
    assert keepalive._stop_after_ping(result, 0.3, 0.35) == "budget"


def test_skip_expired_inflight_after_sleep(warm, monkeypatch):
    worker = keepalive.InFlightKeepAlive(warm)
    warm.meta["last_cache_warm_at"] -= 3600
    monkeypatch.setattr(worker, "_wait_or_cancel", lambda seconds: False)
    monkeypatch.setattr(keepalive, "send_keepalive_ping", lambda *a, **k: pytest.fail("stale ping"))
    with worker:
        worker._thread.join(2)
    assert worker.stop_reason == "expired"


def test_dynamic_date_is_after_project_before_memory(tmp_path, monkeypatch):
    from umivo.runtime import compaction
    (tmp_path / "AGENTS.md").write_text("project data")
    memory.command("add remember blue", None)
    ctxs = []
    real = time.strftime
    for day in ("2026-12-18", "2026-12-19"):
        monkeypatch.setattr(time, "strftime", lambda fmt, *a: day if fmt == "%Y-%m-%d" else real(fmt, *a))
        ctx = session.context_block(tmp_path, mcp_names=["crm"], chat_dir=tmp_path)
        assert ctx.count(day) == 1
        assert ctx.index("project data") < ctx.index("crm") < ctx.index(day) < ctx.index("remember blue")
        assert compaction.split_context_prefix(ctx + "hi") == (ctx, "hi")
        ctxs.append(ctx.split("<current_date>")[0])
    assert ctxs[0] == ctxs[1]
    ctx = session.context_block(tmp_path, mcp_names=[])
    assert compaction.split_context_prefix(ctx + "hi") == (ctx, "hi")
    items = [{"role": "user", "type": "message", "content": [{"type": "input_text", "text": ctx + "hi"}]}]
    assert providers.Responses._split_project_context(items)[0] == ctx.rstrip()


def test_overflow_fallback_preserves_project_and_clips_only_question():
    from umivo.runtime import compaction
    ctx = "<context>\n<environment>\ncwd: /test\n</environment>\n" + "x" * 8000 + "\n</context>\n\n"
    for content in [ctx + "a" * 800, [{"type": "input_text", "text": ctx + "a" * 800}]]:
        item = {"role": "user", "content": content}
        shrunk = compaction.shrink_items([item], prefix_len=len(ctx), max_text=40)
        text = compaction.text(shrunk[0]["content"])
        assert text.startswith(ctx + "a" * 40) and "truncated" in text
        assert compaction.text(item["content"]) == ctx + "a" * 800


def test_reopening_tab_preserves_ping_cost_and_count(warm):
    warm.cfg["cache_keepalive_max_idle_pings"] = 2
    data = json.dumps({"usage": {"input_tokens": 30000, "prompt_cache_hit_tokens": 29950, "output_tokens": 4}})
    for n in range(2):
        assert keepalive.IdleKeepAlive(warm).eligible()
        res = keepalive.send_keepalive_ping(warm, threading.Event(), mode="idle",
                                             transport=lambda *args: (200, data.encode()))
        assert res["ok"] and warm.meta["idle_warming"]["pings"] == n + 1
    assert not keepalive.IdleKeepAlive(warm).eligible()
    assert warm.meta["idle_warming"]["spent"] == pytest.approx(res["ping_cost_usd"] * 2)
    assert keepalive._idle_delay(warm.cfg, 1) == 255
    assert keepalive._idle_delay({**warm.cfg, "cache_keepalive_interval_s": 33}, 1) == 33


def test_structured_mcp_and_browser_json_round_trip(monkeypatch):
    from umivo import mcp
    from umivo.runtime import browser_tool
    items = [{"id": n, "name": ' x:\n"é"  ', "enabled": False} for n in range(180)]
    result = {"structuredContent": items}
    monkeypatch.delenv("UMIVO_COMPACT_TOOL_JSON", raising=False)
    human = mcp.result_text(result)
    assert not runtime._compact_tool_json({"model": "minimax-m4"})
    assert runtime._compact_tool_json({"model": "gpt-6.3-astra"})
    assert runtime._compact_tool_json({"model": "deepseek-v4.1-flash-1214"})
    monkeypatch.setenv("UMIVO_COMPACT_TOOL_JSON", "1")
    compact = mcp.result_text(result)
    assert len(compact) < len(human) and json.loads(compact) == items
    assert mcp.result_text({"content": [{"type": "text", "text": human}]}) == human
    options = ['"a   b"'] * 80
    snap = browser_tool._format_snapshot({"elements": [{"tag": "select", "ref": 1, "options": options}]}, [], compact_options=True)
    assert json.loads(snap.split("options=")[1]) == options



@pytest.mark.parametrize("model", ["deepseek-v4.1-flash-1214", "minimax-m4", "gpt-6.3-astra"])
def test_mixed_usage_survives_multiple_restarts(tmp_path, model):
    """Variable-size requests, including explicit misses and absent cache reports."""
    from fakes import make_session

    home = make_session(tmp_path, "http://127.0.0.1:9/v1", auth="none", model=model)
    total = reported = hits = unknown = 0
    for epoch in range(5):
        agent = runtime.Agent(home)
        agent.start()
        for index in range(30 * epoch, 30 * (epoch + 1)):
            size = 1024 + (index * 7919) % 100000
            cached = (None, 0, size // 2, size - 1, size)[index % 5]
            usage = {"input_tokens": size, "output_tokens": 5}
            total += size
            if cached is None:
                unknown += 1
            else:
                usage["input_tokens_details"] = {"cached_tokens": cached}
                reported += size
                hits += cached
            agent.account({"usage": usage})
        agent.save_meta()
        restored = runtime.Agent(home)
        restored.start()
        assert restored.meta["input_tokens"] == total
        assert restored.meta["cached_tokens"] == hits
        assert restored.meta["cache_reported_input_tokens"] == reported
        assert restored.meta["cache_unreported"] == unknown
        assert runtime.cache_economics_summary(restored.meta)["useful"]["hit_rate"] == round(hits / reported, 4)
