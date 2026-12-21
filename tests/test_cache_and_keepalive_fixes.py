"""Regression tests for cache keep-alive, failover cache-key isolation, model/fork state hygiene,
and Anthropic compaction/Claude Umivo routing fixes."""
from __future__ import annotations

import ast
import http.client
import json
import threading
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path

from fakes import say, send_json, send_sse, stream_events
from test_runtime import serve


def test_deepseek_thinking_mode_idle_keepalive_disabled_after_turn_while_inflight_stays_active(tmp_path):
    """DeepSeek Thinking Mode strips prior reasoning_content when a synthetic user '.' message is appended,
    so Level 2 IdleKeepAlive must refuse eligibility after a real turn, while Level 1 InFlightKeepAlive
    (which appends function_call_output='[running]') and non-thinking DeepSeek ('none') stay enabled."""
    from umivo.runtime import agent as agent_mod, keepalive

    sdir = tmp_path / "ds_think"
    sdir.mkdir()
    (sdir / "config.json").write_text(json.dumps({
        **agent_mod.DEFAULT_CONFIG,
        "provider": "openai-responses",
        "api_base": "https://umivo.pro/v1",
        "api_key_env": "UMIVO_API_KEY",
        "auth": "none",
        "model": "deepseek-v4.1-flash-1214",
        "reasoning_effort": "medium",
        # Isolate the reasoning rule from the stricter default budget on >128k inputs.
        "cache_keepalive_budget_ratio": 1.0,
    }))
    ag = agent_mod.Agent(sdir)
    ag.load_config()
    ag.items = [
        ag.provider.user([{"type": "input_text", "text": "analyze codebase"}]),
        {"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "enc"},
        {"type": "function_call", "id": "fc_1", "call_id": "call_1", "name": "bash", "arguments": '{"command":"ls"}'},
        {"type": "function_call_output", "call_id": "call_1", "output": "ok"},
        {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "done"}]},
    ]
    ag.meta["last_context_tokens"] = 180_000
    ag.meta["last_cache_warm_at"] = time.time()
    ag.meta["reasoning_tokens"] = 40_000

    # Level 2 IdleKeepAlive must NOT arm after a DeepSeek Thinking Mode turn.
    idle = keepalive.IdleKeepAlive(ag)
    assert idle.eligible() is False
    st = idle.update(enabled=True, presence=True)
    assert st["active"] is False
    assert st["eligible"] is False
    assert st["stop_reason"] == "not_eligible"

    # Level 1 InFlightKeepAlive during an open bash call still works because it closes tool call with '[running]'.
    ag.items.append({
        "type": "function_call", "id": "fc_2", "call_id": "call_2", "name": "bash", "arguments": '{"command":"sleep 10"}',
    })
    req = keepalive.build_ping_request(ag)
    assert req is not None
    _url, _hdrs, body = req
    assert any(i.get("type") == "function_call_output" and i.get("output") == "[running]" for i in body["input"])
    assert body["input"][-1].get("role") != "user"

    # Non-thinking DeepSeek (reasoning_effort='none') keeps Level 2 IdleKeepAlive eligible.
    ag.items.pop()
    ag.cfg["reasoning_effort"] = "none"
    assert idle.eligible() is True

    # Non-DeepSeek models keep Level 2 IdleKeepAlive eligible even with reasoning items.
    ag.cfg["model"] = "minimax-m4"
    ag.cfg["reasoning_effort"] = "medium"
    assert idle.eligible() is True


def test_idle_keepalive_stops_on_zero_cache_hit_and_recovers_after_new_turn(tmp_path, monkeypatch):
    """A 0%-cached ping on a large prompt stops IdleKeepAlive with stop_reason='cache_miss';
    starting a new turn clears _stop_reason so IdleKeepAlive does not stay dead for the rest of the session."""
    from umivo import control, session

    monkeypatch.setenv("UMIVO_HOME", str(tmp_path / "home"))
    proj = (tmp_path / "proj").resolve()
    proj.mkdir()
    session.set_trust(proj, True)

    ka_calls = [0]

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            hdrs = {k.lower(): v for k, v in self.headers.items()}
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            if hdrs.get("x-umivo-purpose") == "cache-keepalive":
                ka_calls[0] += 1
                # Cold prefill miss (0 cached tokens out of 50k input).
                send_json(self, 200, {
                    "id": f"ka{ka_calls[0]}", "status": "completed", "model": "minimax-m4",
                    "output": [say(".")],
                    "usage": {"input_tokens": 50_000, "input_tokens_details": {"cached_tokens": 0}, "output_tokens": 4},
                })
                return
            resp = {
                "id": "r1", "status": "completed", "model": "minimax-m4",
                "output": [say("hello back")],
                "usage": {"input_tokens": 30_000, "input_tokens_details": {"cached_tokens": 0}, "output_tokens": 10},
            }
            send_sse(self, stream_events(resp))

    srv, url = serve(Handler)
    ctl = None
    try:
        sdir = session.create(proj, interactive=True, overrides={
            "provider": "openai-responses",
            "api_base": url,
            "auth": "none",
            "model": "minimax-m4",
            "cache_keepalive_idle_min_context": 16_000,
            "cache_keepalive_interval_s": 0.05,
        })
        ctl = control.Controller(sdir, proj)
        ctl.agent.items = [ctl.agent.provider.user([{"type": "input_text", "text": "seed"}])]
        ctl.agent.meta["last_context_tokens"] = 50_000
        ctl.agent.meta["last_cache_warm_at"] = time.time() - 0.1

        st0 = ctl.keepalive.update(enabled=True, presence=True)
        assert st0["active"] is True
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and ctl.keepalive.status()["active"]:
            time.sleep(0.02)
        st = ctl.keepalive.status()
        assert st["active"] is False
        assert st["stop_reason"] == "cache_miss"
        assert ka_calls[0] == 1

        # Simulate idle_away stop too, then run a real new turn via ctl.turn() — _stop_reason MUST reset to None.
        ctl.keepalive.stop("idle_away")
        assert ctl.keepalive.status()["stop_reason"] == "idle_away"
        assert ctl.turn("next message", []) is True
        st_after = ctl.keepalive.status()
        assert st_after["stop_reason"] is None
        assert st_after["eligible"] is True
        assert st_after["remaining_ttl_s"] > 0
    finally:
        if ctl is not None:
            ctl.close()
        srv.shutdown()
        srv.server_close()


def test_idle_keepalive_ping_updates_controller_journal_size_no_false_external_redraw(tmp_path, monkeypatch):
    """IdleKeepAlive pings write to journal.jsonl through Controller._record_keepalive_journal, updating
    Controller.journal_size so Controller.watch() never emits a false 'external' event."""
    from umivo import control, session

    monkeypatch.setenv("UMIVO_HOME", str(tmp_path / "home"))
    proj = (tmp_path / "proj").resolve()
    proj.mkdir()
    session.set_trust(proj, True)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            send_json(self, 200, {
                "id": "ka1", "status": "completed", "model": "minimax-m4",
                "output": [say(".")],
                "usage": {"input_tokens": 30_000, "input_tokens_details": {"cached_tokens": 29_800}, "output_tokens": 4},
            })

    srv, url = serve(Handler)
    ctl = None
    try:
        sdir = session.create(proj, interactive=True, overrides={
            "provider": "openai-responses",
            "api_base": url,
            "auth": "none",
            "model": "minimax-m4",
            "cache_keepalive_idle_min_context": 16_000,
            "cache_keepalive_interval_s": 0.05,
            "cache_keepalive_max_idle_pings": 1,
        })
        ctl = control.Controller(sdir, proj)
        ctl.agent.items = [ctl.agent.provider.user([{"type": "input_text", "text": "seed"}])]
        ctl.agent.meta["last_context_tokens"] = 30_000
        ctl.agent.meta["last_cache_warm_at"] = time.time() - 0.1
        ctl.mine()

        events: list[dict] = []
        ctl.listeners.append(events.append)
        try:
            assert ctl.keepalive.update(enabled=True, presence=True)["active"] is True
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline and ctl.keepalive.status()["pings"] < 1:
                time.sleep(0.02)
            assert ctl.keepalive.status()["pings"] >= 1
            # Let the real background watch() loop tick (>= WATCH_EVERY_S) — must NOT emit a false 'external' event.
            time.sleep(control.WATCH_EVERY_S + 0.2)
        finally:
            ctl.listeners.remove(events.append)

        assert not any(ev.get("type") == "external" for ev in events), f"unexpected external event: {events}"
        assert ctl.journal_size == ctl._journal_size()
        # Ping must also persist updated keepalive counters to meta.json.
        disk_meta = json.loads((ctl.agent.state_dir / "meta.json").read_text(encoding="utf-8"))
        assert disk_meta["keepalive_pings"] >= 1
        assert disk_meta["last_cache_warm_at"] > 0
    finally:
        if ctl is not None:
            ctl.close()
        srv.shutdown()
        srv.server_close()


def test_keepalive_transport_respects_compress_requests_ssl_context_and_journals_http_errors(tmp_path, monkeypatch):
    """keepalive.py passes agent to _prepare_post_payload (respecting compress_requests=False), uses
    _auth.ssl_context() for HTTPS, and logs failed HTTP pings into journal.jsonl."""
    from umivo.runtime import agent as agent_mod, auth as auth_mod, keepalive

    seen_encodings: list[str | None] = []

    class ErrorHandler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            seen_encodings.append(self.headers.get("Content-Encoding"))
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            send_json(self, 422, {"error": {"message": "unprocessable ping"}})

    srv, url = serve(ErrorHandler)
    try:
        sdir = tmp_path / "ka_err"
        sdir.mkdir()
        (sdir / "config.json").write_text(json.dumps({
            **agent_mod.DEFAULT_CONFIG,
            "provider": "openai-responses",
            "api_base": url,
            "auth": "none",
            "model": "minimax-m4",
            "compress_requests": False,
        }))
        ag = agent_mod.Agent(sdir)
        ag.state_dir.mkdir(parents=True, exist_ok=True)
        ag.log_dir.mkdir(parents=True, exist_ok=True)
        ag.load_config()
        ag.items = [ag.provider.user([{"type": "input_text", "text": "hi"}])]
        ag.meta["last_context_tokens"] = 30_000

        res = keepalive.send_keepalive_ping(ag, threading.Event(), mode="idle")
        assert res["ok"] is False
        assert res["status"] == 422
        assert res["stop_reason"] == "http_error"
        assert seen_encodings == [None]

        # Failed ping must be recorded in journal.jsonl for observability.
        jlines = [json.loads(line) for line in (ag.log_dir / "journal.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
        ka_entries = [row for row in jlines if row.get("kind") == "keepalive_ping"]
        assert len(ka_entries) == 1
        assert ka_entries[0]["ok"] is False
        assert ka_entries[0]["status"] == 422
        assert ka_entries[0]["stop_reason"] == "http_error"
    finally:
        srv.shutdown()
        srv.server_close()

    # Verify HTTPS path uses _auth.ssl_context() rather than bare ssl.create_default_context().
    sentinel_ctx = object()
    captured: dict[str, object] = {}

    class FakeResp:
        status = 200

        def read(self, n=None):
            return b'{"ok":true}'

    class FakeHTTPSConn:
        sock = None

        def __init__(self, host, port, timeout=None, context=None):
            captured["host"] = host
            captured["port"] = port
            captured["context"] = context

        def request(self, method, path, body=None, headers=None):
            captured["headers"] = dict(headers or {})

        def getresponse(self):
            return FakeResp()

        def close(self):
            pass

    monkeypatch.setattr(auth_mod, "ssl_context", lambda: sentinel_ctx)
    monkeypatch.setattr(http.client, "HTTPSConnection", FakeHTTPSConn)
    monkeypatch.setattr(keepalive._providers, "_uses_proxy", lambda scheme, host: False)

    status, raw = keepalive._http_post_json(
        "https://umivo.pro/v1/responses",
        {"Content-Type": "application/json"},
        {"hello": "world"},
        threading.Event(),
        timeout_s=5.0,
        agent=None,
    )
    assert status == 200 and raw == b'{"ok":true}'
    assert captured["context"] is sentinel_ctx


def test_responses_body_pins_session_cache_key_from_turn1_and_isolates_parallel_chats(tmp_path, monkeypatch):
    """Responses.body() pins prompt_cache_key to each session's own UUID from Turn 1 onward (preventing the
    guaranteed Turn 1->Turn 2 cache miss on GPT-6.3 Astra while keeping parallel chats completely isolated)
    and still splits `<context>` from the user message on the wire."""
    from umivo.runtime import agent as agent_mod, providers

    monkeypatch.setenv("UMIVO_HOME", str(tmp_path / "home"))
    ws = (tmp_path / "workspace").resolve()
    ws.mkdir()

    def make_ag(name: str) -> agent_mod.Agent:
        sdir = tmp_path / name
        sdir.mkdir()
        (sdir / "config.json").write_text(json.dumps({
            **agent_mod.DEFAULT_CONFIG,
            "provider": "openai-responses",
            "api_base": "https://umivo.pro/v1",
            "auth": "none",
            "model": "gpt-6.3-astra",
            "workdir": str(ws),
        }))
        ag = agent_mod.Agent(sdir)
        ag.state_dir.mkdir(parents=True, exist_ok=True)
        ag.load_config()
        ag.load_prompt()
        return ag

    ag_a = make_ag("chat_a")
    ag_b = make_ag("chat_b")
    assert ag_a.meta["session_id"] != ag_b.meta["session_id"]

    ctx_msg = "<context>\n<environment>\nworkdir: /tmp\n</environment>\n</context>\n\nhello"
    ag_a.items = [ag_a.provider.user([{"type": "input_text", "text": ctx_msg}])]
    ag_b.items = [ag_b.provider.user([{"type": "input_text", "text": ctx_msg}])]

    body_a1 = ag_a.provider.body(ag_a, plan=False)
    body_b1 = ag_b.provider.body(ag_b, plan=False)
    # Turn 1: identical wire [developer, user(<context>)] prefix, distinct per-session prompt_cache_key.
    assert body_a1["input"][:2] == body_b1["input"][:2]
    assert body_a1["prompt_cache_key"] == providers._session_uuid(ag_a.meta["session_id"])
    assert body_b1["prompt_cache_key"] == providers._session_uuid(ag_b.meta["session_id"])
    assert body_a1["prompt_cache_key"] != body_b1["prompt_cache_key"]

    # Turn 2+: prompt_cache_key stays identical to Turn 1 (zero shard switch!).
    ag_a.items.extend([
        {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "reply A"}]},
        ag_a.provider.user([{"type": "input_text", "text": "follow-up A"}]),
    ])
    ag_b.items.extend([
        {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "reply B"}]},
        ag_b.provider.user([{"type": "input_text", "text": "follow-up B"}]),
    ])
    body_a2 = ag_a.provider.body(ag_a, plan=False)
    body_b2 = ag_b.provider.body(ag_b, plan=False)
    assert body_a2["prompt_cache_key"] == body_a1["prompt_cache_key"]
    assert body_b2["prompt_cache_key"] == body_b1["prompt_cache_key"]
    assert body_a2["prompt_cache_key"] != body_b2["prompt_cache_key"]


def test_model_switch_preserves_prompt_and_resets_cache_state(tmp_path, monkeypatch):
    """Model and effort changes invalidate cache state while preserving the system text."""
    from umivo import control, session

    monkeypatch.setenv("UMIVO_HOME", str(tmp_path / "home"))
    proj = (tmp_path / "proj").resolve()
    proj.mkdir()
    session.set_trust(proj, True)

    sdir = session.create(proj, interactive=True, overrides={
        "provider": "openai-responses",
        "api_base": "https://umivo.pro/v1",
        "api_key_env": "UMIVO_API_KEY",
        "auth": "none",
        "model": "deepseek-v4.1-flash-1214",
    })
    ctl = control.Controller(sdir, proj)
    try:
        baseline = ctl.agent.prompt
        assert baseline and "Strict prefix" not in baseline
        ctl.agent.request_ends = [2, 4]
        ctl.agent.meta["last_cache_warm_at"] = 1_700_000_000.0
        ctl.agent.save_meta()

        ctl.configure("model", "gpt-6.3-astra")
        assert ctl.agent.prompt == baseline
        assert ctl.agent.request_ends == []
        assert ctl.agent.meta["last_cache_warm_at"] == 0.0
        disk_meta = json.loads((ctl.agent.state_dir / "meta.json").read_text(encoding="utf-8"))
        assert disk_meta["last_cache_warm_at"] == 0.0

        # Switching effort also invalidates warm cache timestamps and breakpoints.
        ctl.agent.request_ends = [6]
        ctl.agent.meta["last_cache_warm_at"] = 1_700_000_123.0
        ctl.configure("reasoning_effort", "high")
        assert ctl.agent.prompt == baseline
        assert ctl.agent.request_ends == []
        assert ctl.agent.meta["last_cache_warm_at"] == 0.0

        ctl.configure("model", "deepseek-v4.1-flash-1214")
        assert ctl.agent.prompt == baseline
    finally:
        ctl.close()


def test_fork_and_branch_mint_fresh_session_id_and_reset_keepalive_meta(tmp_path, monkeypatch):
    """Both session.fork() and Controller.branch() generate a fresh session_id UUID and reset
    last_cache_warm_at / keepalive_pings / keepalive_cost_usd so original and branch never collide."""
    from umivo import control, session

    monkeypatch.setenv("UMIVO_HOME", str(tmp_path / "home"))
    proj = (tmp_path / "proj").resolve()
    proj.mkdir()
    session.set_trust(proj, True)

    sdir = session.create(proj, interactive=True, overrides={
        "provider": "openai-responses",
        "api_base": "https://umivo.pro/v1",
        "auth": "none",
        "model": "minimax-m4",
    })
    ctl = control.Controller(sdir, proj)
    try:
        orig_sid = ctl.agent.meta["session_id"]
        ctl.agent.items = [
            ctl.agent.provider.user([{"type": "input_text", "text": "turn 1"}]),
            {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "ans 1"}]},
            ctl.agent.provider.user([{"type": "input_text", "text": "turn 2"}]),
            {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "ans 2"}]},
        ]
        ctl.agent.meta["last_cache_warm_at"] = 1_700_000_999.0
        ctl.agent.meta["keepalive_pings"] = 5
        ctl.agent.meta["keepalive_cost_usd"] = 0.042
        ctl.agent.save_transcript()
        ctl.agent.save_meta()
        ctl.agent.journal("user", text="turn 1")
        ctl.agent.journal("assistant", text="ans 1")
        ctl.agent.journal("user", text="turn 2")
        ctl.agent.journal("assistant", text="ans 2")
        ctl.save_messages([
            {"items": 0, "commit": None, "text": "turn 1", "time": 1.0},
            {"items": 2, "commit": None, "text": "turn 2", "time": 2.0},
        ])

        # 1. session.fork()
        forked_dir = session.fork(sdir)
        forked_meta = json.loads((forked_dir / ".state" / "meta.json").read_text(encoding="utf-8"))
        assert forked_meta["session_id"] != orig_sid
        assert len(forked_meta["session_id"]) == 32
        assert forked_meta["last_cache_warm_at"] == 0.0
        assert forked_meta["keepalive_pings"] == 0
        assert forked_meta["keepalive_cost_usd"] == 0.0

        # 2. Controller.branch()
        branched_dir = ctl.branch(0)
        branched_meta = json.loads((branched_dir / ".state" / "meta.json").read_text(encoding="utf-8"))
        assert branched_meta["session_id"] != orig_sid
        assert branched_meta["session_id"] != forked_meta["session_id"]
        assert len(branched_meta["session_id"]) == 32
        assert branched_meta["last_cache_warm_at"] == 0.0
        assert branched_meta["keepalive_pings"] == 0
        assert branched_meta["keepalive_cost_usd"] == 0.0
    finally:
        ctl.close()


def test_anthropic_summary_request_hits_earlier_request_ends_breakpoint():
    """During compaction, original[:cut] is shorter than the last 3 turn lengths. Retaining up to 32
    request_ends and preferring in-range boundaries ensures SummaryRequest hits real prior cached breakpoints."""
    from umivo.runtime import providers

    # 12 prior turns produced request ends 2..24; compaction slices prefix to 14 messages + summary prompt = 15.
    request_ends = [2, 4, 6, 8, 10, 12, 14, 16, 18, 20, 22, 24]
    messages = [
        {"role": "user" if i % 2 == 0 else "assistant", "content": [{"type": "text", "text": f"m{i}"}]}
        for i in range(15)
    ]

    # Official Anthropic (include_last=False, budget=3): picks real prior boundaries inside messages (13, 11, 9).
    pts_official = providers.Anthropic.cache_points(request_ends, messages, budget=3, include_last=False)
    assert pts_official == [9, 11, 13]

    # Gateway Anthropic (include_last=True, budget=2): pins real prior boundary 13 (from end=14) + final 14.
    pts_gw = providers.Anthropic.cache_points(request_ends, messages, budget=2, include_last=True)
    assert pts_gw == [13, 14]

    # Chat provider Anthropic cache marking also honors in-range request_ends inside sliced prefix.
    chat_msgs = [
        {"role": "system", "content": "sys"},
        *[{"role": "user" if i % 2 == 0 else "assistant", "content": f"c{i}"} for i in range(15)],
    ]
    marked = providers._chat_mark_anthropic_cache(chat_msgs, request_ends=[3, 5, 7, 9, 11, 13, 15, 19, 21, 23])
    marked_indices = [
        idx for idx, m in enumerate(marked)
        if isinstance(m.get("content"), list)
        and any(isinstance(p, dict) and "cache_control" in p for p in m["content"])
    ]
    # System (0) + real prior boundary inside sliced prefix (14 from end=15) + final message (15).
    assert 0 in marked_indices
    assert 14 in marked_indices
    assert 15 in marked_indices


def test_umivo_routes_claude_natively_to_anthropic_messages_with_cache_control_and_shares_models_key(tmp_path, monkeypatch):
    """Claude models on Umivo Gateway route natively to provider='anthropic' (/v1/messages) with explicit
    cache_control breakpoints, keep UMIVO_API_KEY, share ui.models_key() with openai-responses, and switch back
    to openai-responses (/v1/responses) for non-Claude models."""
    from umivo import control, session, ui, umivo_cloud
    from umivo.runtime import providers

    monkeypatch.setenv("UMIVO_HOME", str(tmp_path / "home"))
    proj = (tmp_path / "proj").resolve()
    proj.mkdir()
    session.set_trust(proj, True)

    # 1. new_config() routes Claude on Umivo directly to anthropic /v1/messages.
    base_overrides = {
        "api_base": "https://umivo.pro/v1",
        "api_key_env": "UMIVO_API_KEY",
        "auth": "api_key",
        "model": "claude-sonnet-4-6",
    }
    cfg_claude = session.new_config(proj, interactive=True, overrides=base_overrides)
    assert cfg_claude["provider"] == providers.ANTHROPIC
    assert cfg_claude["api_base"] == "https://umivo.pro"
    assert cfg_claude["api_key_env"] == "UMIVO_API_KEY"
    assert umivo_cloud.is_umivo_config(cfg_claude) is True

    cfg_ds = session.new_config(proj, interactive=True, overrides={**base_overrides, "model": "deepseek-v4.1-flash-1214"})
    assert cfg_ds["provider"] == providers.RESPONSES
    assert cfg_ds["api_base"] == "https://umivo.pro/v1"
    assert ui.models_key(cfg_claude) == ui.models_key(cfg_ds)

    # 2. Controller.configure('model', ...) switches back and forth cleanly and injects cache_control on Claude.
    sdir = session.create(proj, interactive=True, overrides={**base_overrides, "model": "deepseek-v4.1-flash-1214"})
    ctl = control.Controller(sdir, proj)
    try:
        assert ctl.agent.provider.name == providers.RESPONSES
        ctl.configure("model", "claude-sonnet-4-6")
        assert ctl.agent.provider.name == providers.ANTHROPIC
        assert ctl.agent.cfg["api_base"] == "https://umivo.pro"
        assert ctl.agent.cfg["api_key_env"] == "UMIVO_API_KEY"

        ctl.agent.items = [ctl.agent.provider.user([{"type": "input_text", "text": "hello claude"}])]
        params = ctl.agent.provider.params(ctl.agent)
        # Non-official gateway (umivo.pro) explicitly marks system[0] and tools[-1] with cache_control.
        assert isinstance(params["system"], list)
        assert params["system"][0]["cache_control"] == {"type": "ephemeral"}
        assert params["tools"][-1]["cache_control"] == {"type": "ephemeral"}

        # Switch back to non-Claude restores openai-responses + /v1.
        ctl.configure("model", "deepseek-v4.1-flash-1214")
        assert ctl.agent.provider.name == providers.RESPONSES
        assert ctl.agent.cfg["api_base"] == "https://umivo.pro/v1"
    finally:
        ctl.close()


def test_runtime_modules_parse_under_python_3_9():
    """All files under umivo/src/umivo/runtime/ must remain Python 3.9 syntax-compatible."""
    rt_dir = Path(__file__).resolve().parents[1] / "src" / "umivo" / "runtime"
    py_files = sorted(rt_dir.glob("*.py"))
    assert py_files
    for p in py_files:
        ast.parse(p.read_text(encoding="utf-8"), filename=str(p), feature_version=(3, 9))


def test_file_edit_enforces_sandbox_readonly_protect_git_and_denied_reads(tmp_path):
    """file_edit must never bypass sandbox.mode=='read-only', sandbox.protect_git (.git/hooks, .git/config,
    .git/config.worktree, .gitmodules, worktree gitdir), or sandbox denied_read_paths."""
    import pytest
    from umivo.runtime import hashline as hl
    from umivo.sandbox import policy as sbx_policy

    ws = (tmp_path / "repo").resolve()
    ws.mkdir()
    (ws / ".git" / "hooks").mkdir(parents=True)
    (ws / ".git" / "config").write_text("[core]\n\trepositoryformatversion = 0\n", encoding="utf-8")
    (ws / ".git" / "config.worktree").write_text("[core]\n", encoding="utf-8")
    (ws / ".git" / "hooks" / "pre-commit").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (ws / ".gitmodules").write_text("", encoding="utf-8")
    (ws / "app.py").write_text("x = 1\n", encoding="utf-8")
    secret_dir = (tmp_path / "secrets").resolve()
    secret_dir.mkdir()
    (secret_dir / "id_rsa").write_text("PRIVATE\n", encoding="utf-8")

    # 1. sandbox="read-only" blocks write/edit even when sandbox_policy is not attached, while allowing read.
    ro_cfg = {"workdir": str(ws), "sandbox": "read-only"}
    assert hl.execute(ro_cfg, {"action": "read", "path": "app.py"})["total_lines"] == 1
    with pytest.raises(hl.HashlineError, match="read-only"):
        hl.execute(ro_cfg, {"action": "write", "path": "app.py", "content": "x = 2\n"})
    h1 = f"1:{hl.line_hash('x = 1')}"
    with pytest.raises(hl.HashlineError, match="read-only"):
        hl.execute(ro_cfg, {"action": "edit", "path": "app.py", "edits": [{"start": h1, "content": "x = 2"}]})

    # 2. Default config (including turbo mode without explicit sandbox) enforces protect_git.
    default_cfg = {"workdir": str(ws)}
    for protected in (".git/hooks/pre-commit", ".git/hooks/post-checkout", ".git/config", ".git/config.worktree", ".gitmodules"):
        with pytest.raises(hl.HashlineError, match="protect_git"):
            hl.execute(default_cfg, {"action": "write", "path": protected, "content": "pwned\n"})
    # Normal workspace files remain writable.
    hl.execute(default_cfg, {"action": "write", "path": "app.py", "content": "x = 2\n"})
    assert (ws / "app.py").read_text(encoding="utf-8") == "x = 2\n"

    # Explicit protect_git=False allows writing .git/config when user opts out.
    unprotected_cfg = {"workdir": str(ws), "sandbox": {"mode": "workspace", "protect_git": False}}
    hl.execute(unprotected_cfg, {"action": "write", "path": ".git/config", "content": "[core]\n\tbare = false\n"})

    # 3. Attached SandboxPolicy enforces denied_read_paths + read-only mode.
    pol = sbx_policy.build_policy(
        sbx_policy.parse_config({"mode": "read-only", "denied_read_paths": [str(secret_dir)]}),
        workdir=ws,
        session_dir=None,
        umivo_home=tmp_path / "umivo_home",
        tmpdir=tmp_path / "tmp",
    )
    with pytest.raises(hl.HashlineError, match="denied_read_paths"):
        hl.execute({"workdir": str(ws)}, {"action": "read", "path": str(secret_dir / "id_rsa")}, sandbox_policy=pol)
    with pytest.raises(hl.HashlineError, match="read-only"):
        hl.execute({"workdir": str(ws)}, {"action": "write", "path": "app.py", "content": "x = 3\n"}, sandbox_policy=pol)


def test_keepalive_deepseek_preserves_effort_and_zombie_thread_cannot_mutate_meta(tmp_path):
    """DeepSeek keep-alive pings MUST preserve the session's exact reasoning.effort (switching max->low
    breaks upstream KV-cache partitioning and drops cache hit to 0%, whereas DeepSeek honors max_output_tokens=16);
    MiniMax still drops to 'low'. A ping thread completing after stop_event is set cannot mutate agent.meta."""
    from umivo.runtime import agent as agent_mod, keepalive

    sdir = tmp_path / "ds_eff"
    sdir.mkdir()
    (sdir / "config.json").write_text(json.dumps({
        **agent_mod.DEFAULT_CONFIG,
        "provider": "openai-responses",
        "api_base": "https://umivo.pro/v1",
        "auth": "none",
        "model": "deepseek-v4.1-flash-1214",
        "reasoning_effort": "max",
    }))
    ag = agent_mod.Agent(sdir)
    ag.state_dir.mkdir(parents=True, exist_ok=True)
    ag.log_dir.mkdir(parents=True, exist_ok=True)
    ag.load_config()
    ag.items = [ag.provider.user([{"type": "input_text", "text": "hi"}])]

    for eff in ("max", "xhigh", "high", "medium", "low", "none"):
        ag.cfg["reasoning_effort"] = eff
        built = keepalive.build_ping_request(ag)
        assert built is not None
        assert built[2]["reasoning"]["effort"] == eff

    ag.cfg["model"] = "minimax-m4"
    ag.cfg["reasoning_effort"] = "xhigh"
    built_mm = keepalive.build_ping_request(ag)
    assert built_mm is not None
    assert built_mm[2]["reasoning"] == {"effort": "low"}

    # GPT-6.3 Astra / GPT-6.2 Sol lower medium/high/xhigh/max pings to "low" (98.8-99.9% cache hit, ~90% cheaper)
    # while leaving "none" and "low" untouched.
    ag.cfg["model"] = "gpt-6.3-astra"
    ag.cfg["reasoning_summary"] = "auto"
    for eff, expected in (("max", {"effort": "low"}), ("xhigh", {"effort": "low"}), ("high", {"effort": "low"}),
                          ("medium", {"effort": "low"}), ("low", {"effort": "low", "summary": "auto"}),
                          ("none", {"effort": "none"})):
        ag.cfg["reasoning_effort"] = eff
        built_gpt = keepalive.build_ping_request(ag)
        assert built_gpt is not None
        assert built_gpt[2]["reasoning"] == expected

    ag.cfg["model"] = "deepseek-v4.1-flash-1214"
    ag.cfg["reasoning_effort"] = "max"
    ag.cfg["reasoning_summary"] = None

    # Simulate stop() firing AFTER transport returned 200 OK but BEFORE commit runs under lock.
    stop_ev = threading.Event()
    ag.meta["keepalive_pings"] = 0
    ag.meta["last_cache_warm_at"] = 0.0

    def fake_transport(url, hdrs, body, ev):
        return 200, json.dumps({
            "id": "ka_late", "status": "completed", "output": [say(".")],
            "usage": {"input_tokens": 30_000, "input_tokens_details": {"cached_tokens": 29_900}, "output_tokens": 4},
        }).encode("utf-8")

    def racing_wrapper(fn):
        # Controller.work() sets stop_ev right before the zombie thread acquires the lock.
        stop_ev.set()
        fn()

    res = keepalive.send_keepalive_ping(
        ag, stop_ev, mode="idle", transport=fake_transport, journal_wrapper=racing_wrapper,
    )
    assert res["ok"] is False and res["stop_reason"] == "cancelled"
    assert ag.meta["keepalive_pings"] == 0
    assert ag.meta["last_cache_warm_at"] == 0.0


def test_same_provider_model_switch_strips_stale_reasoning_immediately(tmp_path, monkeypatch):
    """Switching models within the same provider (deepseek -> gpt-6.3-astra on openai-responses) strips prior
    opaque reasoning/encrypted_content immediately from items and transcript.json."""
    from umivo import control, session

    monkeypatch.setenv("UMIVO_HOME", str(tmp_path / "home"))
    proj = (tmp_path / "proj").resolve()
    proj.mkdir()
    session.set_trust(proj, True)

    sdir = session.create(proj, interactive=True, overrides={
        "provider": "openai-responses",
        "api_base": "https://umivo.pro/v1",
        "api_key_env": "UMIVO_API_KEY",
        "auth": "none",
        "model": "deepseek-v4.1-flash-1214",
    })
    ctl = control.Controller(sdir, proj)
    try:
        ctl.agent.items = [
            ctl.agent.provider.user([{"type": "input_text", "text": "hello"}]),
            {"type": "reasoning", "id": "rs_ds_1", "summary": [], "encrypted_content": "enc_from_deepseek"},
            {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "hi"}]},
        ]
        ctl.agent.save_transcript()

        ctl.configure("model", "gpt-6.3-astra")
        assert not any(it.get("type") == "reasoning" for it in ctl.agent.items)
        saved = json.loads((sdir / "transcript.json").read_text(encoding="utf-8"))["items"]
        assert not any(it.get("type") == "reasoning" for it in saved)
        assert len(saved) == 2
    finally:
        ctl.close()


def test_compaction_retries_incomplete_with_lowered_effort_and_bridges_tool_to_user(tmp_path):
    """Compaction retries without tools and with lowered reasoning_effort when a high-effort cache-safe fork
    returns status='incomplete'; Chat and Anthropic bridge/merge mid-turn tool->user sequences cleanly."""
    from umivo.runtime import agent as agent_mod, providers

    seen_bodies: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
            seen_bodies.append(body)
            if len(seen_bodies) == 1:
                # Exhausted max_output_tokens thinking: partial text + status='incomplete'.
                send_json(self, 200, {
                    "id": "c1", "status": "incomplete",
                    "output": [say("## Goal\nPartial...")],
                    "usage": {"input_tokens": 2000, "output_tokens": 1000},
                })
                return
            send_json(self, 200, {
                "id": "c2", "status": "completed",
                "output": [say("## Goal\nClean summary.\n## Progress\n### Done\n- Checked.\n## Next Steps\n- Ship.")],
                "usage": {"input_tokens": 2000, "output_tokens": 120},
            })

    srv, url = serve(Handler)
    try:
        sdir = tmp_path / "cmp_inc"
        sdir.mkdir()
        (sdir / "config.json").write_text(json.dumps({
            **agent_mod.DEFAULT_CONFIG,
            "provider": "openai-responses",
            "api_base": url,
            "auth": "none",
            "stream": False,
            "model": "gpt-6.3-astra",
            "reasoning_effort": "max",
            "context_window": 100_000,
            "compaction": {"enabled": True, "threshold_tokens": 1000, "keep_recent_tokens": 50},
        }))
        ag = agent_mod.Agent(sdir)
        ag.start()
        ag.items = [
            ag.provider.user([{"type": "input_text", "text": "first " + ("x" * 600)}]),
            {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "reply 1 " + ("y" * 600)}]},
            ag.provider.user([{"type": "input_text", "text": "second " + ("z" * 600)}]),
            {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "reply 2"}]},
        ]
        ag.meta["last_context_tokens"] = 5000
        assert ag.compact_context(force=True) is True
        assert len(seen_bodies) == 2
        assert seen_bodies[0]["reasoning"]["effort"] == "max"
        assert len(seen_bodies[0]["tools"]) > 0
        assert seen_bodies[1]["tools"] == []
        assert seen_bodies[1]["reasoning"]["effort"] == "low"
    finally:
        srv.shutdown()
        srv.server_close()

    # Chat.body() inserts assistant bridge between tool and user during compaction & on Gemini/Vertex/Bedrock.
    from types import SimpleNamespace
    chat_items = [
        {"role": "user", "content": "run"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "bash", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "ok"},
        {"role": "user", "content": "compact now"},
    ]
    dummy_chat = SimpleNamespace(
        cfg={"model": "gemini-4-neon", "api_base": "https://generativelanguage.googleapis.com/v1beta/openai",
             "stream": False, "prompt_cache_key": False},
        prompt="sys", tools=[], items=chat_items, meta={"session_id": "a" * 32}, _compacting=True,
    )
    c_msgs = providers.Chat().body(dummy_chat)["messages"]
    assert [m["role"] for m in c_msgs] == ["system", "user", "assistant", "tool", "assistant", "user"]

    # Anthropic.params() merges trailing user(tool_result) + user(fork_msg) on mid-turn compaction.
    anth_items = [
        {"role": "user", "content": [{"type": "text", "text": "run"}]},
        {"role": "assistant", "content": [{"type": "tool_use", "id": "tu1", "name": "bash", "input": {}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "tu1", "content": "ok"}]},
        {"role": "user", "content": [{"type": "text", "text": "compact now"}]},
    ]
    dummy_anth = SimpleNamespace(
        cfg={"model": "claude-sonnet-4-6", "api_base": "https://bedrock-runtime.us-east-1.amazonaws.com/anthropic"},
        prompt="sys", tools=[], items=anth_items, meta={"session_id": "b" * 32}, _compacting=True,
    )
    a_msgs = providers.Anthropic().params(dummy_anth)["messages"]
    assert [m["role"] for m in a_msgs] == ["user", "assistant", "user"]
    assert [b["type"] for b in a_msgs[-1]["content"]] == ["tool_result", "text"]


def test_auto_title_disables_file_edit_and_responses_effort_none_omits_summary_and_include(tmp_path, monkeypatch):
    """auto_title() sends zero tools (no file_edit schema!) and picks 'none' on models offering 'none';
    Responses.body() with effort='none' omits reasoning.summary and include=['reasoning.encrypted_content']."""
    from umivo import session
    from umivo.runtime import agent as agent_mod

    monkeypatch.setenv("UMIVO_HOME", str(tmp_path / "home"))
    proj = (tmp_path / "proj").resolve()
    proj.mkdir()
    session.set_trust(proj, True)

    captured: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
            captured.append(body)
            send_sse(self, stream_events({
                "id": "t1", "status": "completed", "output": [say("Clean session title")],
                "usage": {"input_tokens": 50, "output_tokens": 5},
            }))

    srv, url = serve(Handler)
    try:
        sdir = session.create(proj, interactive=True, overrides={
            "provider": "openai-responses",
            "api_base": url,
            "auth": "none",
            "model": "deepseek-v4.1-flash-1214",
            "file_edit": True,
        })
        ag = agent_mod.Agent(sdir)
        ag.start()
        ag.journal("user", text="How do I profile CPU usage in Rust?")
        ag.journal("assistant", text="Use cargo flamegraph or perf.")

        # Offer "none" + "high" to verify auto_title chooses "none" instead of hardcoding invalid "low".
        monkeypatch.setattr(session, "model_efforts", lambda _cfg, _m=None: ["none", "high"])
        title = session.auto_title(sdir)
        assert title == "Clean session title"
        assert len(captured) == 1
        req = captured[0]
        assert "file_edit" not in [t.get("name") for t in (req.get("tools") or [])]
        assert req["reasoning"] == {"effort": "none"}
        assert "summary" not in req["reasoning"]
        assert "include" not in req
    finally:
        srv.shutdown()
        srv.server_close()
