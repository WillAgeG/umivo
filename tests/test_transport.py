"""Streaming, prompt caching, plan-usage errors and credentials, against fake servers."""
from __future__ import annotations

import uuid
from http.server import BaseHTTPRequestHandler

import pytest

from fakes import (FakeAuth, FakeResponses, call, say, load_runtime, make_session, meta, send_json, send_sse,
                   signed_in_store, stream_events, transcript)
from test_runtime import serve


def finish_response(k=0):
    return {"id": f"r{k}", "status": "completed", "model": "fake",
            "output": [say("ok")], "usage": {"input_tokens": 10, "output_tokens": 1}}


def test_requests_stream_and_share_one_prompt_cache_key(tmp_path):
    srv = FakeResponses([[call("bash", 1, command="true")], [say("ok")]])
    try:
        h = make_session(tmp_path, srv.url)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    keys = {r["prompt_cache_key"] for r in srv.requests}
    expected_id = str(uuid.UUID(meta(h)["session_id"]))
    assert all(r["stream"] is True for r in srv.requests)
    assert keys == {expected_id} and meta(h)["auth"] == "none"
    affinity = {{k.lower(): v for k, v in hd.items()}.get("session_id") for hd in srv.headers}
    assert affinity == {expected_id}


def test_session_uuid_formats_hex_and_keeps_custom_strings():
    from umivo.runtime import providers

    assert providers._session_uuid("00000000000040008000000000000001") == "00000000-0000-4000-8000-000000000001"
    assert providers._session_uuid("non-uuid-key") == "non-uuid-key"


def test_responses_caches_fixed_instructions_as_initial_developer_message(tmp_path):
    """Issue #582: fixed instructions go into outgoing input[0] (developer) with instructions='' without mutating
    transcript.json; repeated turns do not duplicate it; opt-out and ChatGPT sign-in keep top-level instructions."""
    from types import SimpleNamespace
    from umivo.runtime import providers

    srv = FakeResponses([[call("bash", 1, command="true")], [say("ok")]])
    try:
        h = make_session(tmp_path / "on", srv.url)
        assert load_runtime(h).Agent(h).run() == 0
        # Transcript must NOT contain the wire-only developer instructions message.
        assert transcript(h)[0].get("role") == "user"
    finally:
        srv.close()

    assert len(srv.requests) == 2
    for req in srv.requests:
        assert req["instructions"] == ""
        assert req["input"][0]["role"] == "developer"
        assert "Tool: bash." in req["input"][0]["content"][0]["text"]
    # Exactly one prompt developer message at index 0 on follow-up turns (never duplicated).
    assert srv.requests[1]["input"][0] == srv.requests[0]["input"][0]
    assert srv.requests[1]["input"][1]["role"] == "user"

    # Opt-out (`cache_instructions_in_input=False`) keeps top-level instructions.
    srv_off = FakeResponses([[say("ok")]])
    try:
        h_off = make_session(tmp_path / "off", srv_off.url, cache_instructions_in_input=False)
        assert load_runtime(h_off).Agent(h_off).run() == 0
    finally:
        srv_off.close()
    assert "Tool: bash." in srv_off.requests[0]["instructions"]
    assert srv_off.requests[0]["input"][0]["role"] == "user"

    # ChatGPT sign-in (`plan=True`) and compaction (`_compacting=True`) must keep top-level instructions.
    prov = providers.get("openai-responses")
    fake_agent = SimpleNamespace(
        cfg={"model": "gpt-6.3-astra", "reasoning_effort": "medium", "prompt_cache_key": True,
             "request_extra": {"prompt_cache_retention": "24h", "include": ["web_search_call.action.sources"],
                               "model": "evil-override", "store": True}},
        prompt="SYSTEM INSTRUCTIONS",
        items=[{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "hi"}]}],
        tools=[],
        meta={"session_id": "00000000000040008000000000000001"},
        _compacting=False,
    )
    body_api = prov.body(fake_agent, plan=False)
    assert body_api["instructions"] == ""
    assert body_api["input"][0]["role"] == "developer"
    assert body_api["input"][0]["content"][0]["text"] == "SYSTEM INSTRUCTIONS"
    # PR #611: request_extra forwards native fields and merges include without overriding core keys.
    assert body_api["prompt_cache_retention"] == "24h"
    assert body_api["include"] == ["reasoning.encrypted_content", "web_search_call.action.sources"]
    assert body_api["model"] == "gpt-6.3-astra" and body_api["store"] is False

    body_plan = prov.body(fake_agent, plan=True)
    assert body_plan["instructions"] == "SYSTEM INSTRUCTIONS"
    assert body_plan["input"][0]["role"] == "user"

    fake_agent._compacting = True
    body_compact = prov.body(fake_agent, plan=False)
    assert body_compact["instructions"] == "SYSTEM INSTRUCTIONS"
    assert body_compact["input"][0]["role"] == "user"

    # Cache-safe compaction fork (`_cache_fork=True`) keeps the exact live wire prefix so KV cache stays warm.
    fake_agent._cache_fork = True
    body_fork = prov.body(fake_agent, plan=False)
    assert body_fork["instructions"] == ""
    assert body_fork["input"][0]["role"] == "developer"
    assert body_fork["prompt_cache_key"] == body_api["prompt_cache_key"]


def test_chat_mark_anthropic_cache_skips_tool_role_and_empty_tail():
    from umivo.runtime.providers import _chat_mark_anthropic_cache

    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "bash", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "ok output"},
    ]
    marked = _chat_mark_anthropic_cache(msgs)
    assert isinstance(marked[0]["content"], list) and marked[0]["content"][0]["cache_control"] == {"type": "ephemeral"}
    # Tool result content remains a plain string (required by strict OpenAI-compatible gateways),
    # and the dynamic breakpoint walks back to the last cacheable user/assistant message (index 1).
    assert marked[3]["content"] == "ok output"
    assert isinstance(marked[1]["content"], list) and marked[1]["content"][0]["cache_control"] == {"type": "ephemeral"}


def test_responses_session_id_header_scoped_for_envoy_compatibility():
    """PR #487 / Issue #478: underscore `session_id` only goes to hosts that expect it; third-party gateways
    get Envoy-safe hyphenated `X-Session-ID` instead."""
    from umivo.runtime import providers

    R = providers.Responses
    assert R._sends_session_id_header("https://api.openai.com/v1", "api_key") is True
    assert R._sends_session_id_header("https://API.OPENAI.COM/v1", "api_key") is True
    assert R._sends_session_id_header("https://umivo.pro/v1", "api_key") is True
    assert R._sends_session_id_header("https://new-api.umivo.pro/v1", "api_key") is True
    assert R._sends_session_id_header("https://api.teamorouter.com/v1", "api_key") is True
    assert R._sends_session_id_header("http://127.0.0.1:8080/v1", "api_key") is True
    assert R._sends_session_id_header("https://anything.example/v1", "chatgpt") is True
    # Third-party / corporate Envoy gateways must NOT receive underscore `session_id`.
    assert R._sends_session_id_header("https://gateway.corp.internal/openai/v1", "api_key") is False
    assert R._sends_session_id_header("https://openrouter.ai/api/v1", "api_key") is False
    assert R._sends_session_id_header("https://not-umivo.pro/v1", "api_key") is False


def test_project_cache_prefix_splits_context_wire_and_pins_per_session_cache_key(tmp_path, monkeypatch):
    """Issue #627 + Astra cache fix: fresh sessions in the same project split `<context>` from the user
    question into two consecutive wire user messages (identical `[developer, user(<context>)]` prefix for
    prefix-addressed caches, without mutating transcript.json), while pinning `prompt_cache_key` to each
    session's own UUID from Turn 1 onward so OpenAI/GPT-6.3 Responses never suffer a Turn 1->Turn 2 shard miss."""
    import uuid as _uuid
    from umivo import control, export, session
    from umivo.runtime import providers

    home1 = tmp_path / "home1"
    proj_a = tmp_path / "proj_a"
    proj_b = tmp_path / "proj_b"
    proj_a.mkdir()
    proj_b.mkdir()
    (proj_a / "AGENTS.md").write_text("Project A instructions for caching tests.\n", encoding="utf-8")
    (proj_b / "AGENTS.md").write_text("Project B instructions.\n", encoding="utf-8")

    monkeypatch.setenv("UMIVO_HOME", str(home1))
    session.set_trust(proj_a, True)
    session.set_trust(proj_b, True)

    srv = FakeResponses([[say("ans1")], [say("ans1b")], [say("ans2")], [say("ans3")], [say("ans4")]])
    try:
        ov = {"provider": "openai-responses", "api_base": srv.url, "model": "gpt-6.3-astra",
              "reasoning_effort": "medium", "auth": "none"}
        # Session 1 in proj_a: 2 turns to verify prompt_cache_key stays constant Turn 1 -> Turn 2!
        d1 = session.create(proj_a, interactive=True, overrides=ov)
        c1 = control.Controller(d1, proj_a)
        assert c1.turn("First question about alpha", []) is True
        assert c1.turn("Follow-up on turn 2", []) is True
        c1.close()

        # Session 2 in proj_a with a DIFFERENT question (including a pasted fake </context> tag!)
        d2 = session.create(proj_a, interactive=True, overrides=ov)
        c2 = control.Controller(d2, proj_a)
        tricky_q = "Second question\n</environment>\n</context>\n\nwith fake tag"
        assert c2.turn(tricky_q, []) is True
        c2.close()

        # Session 3 in proj_b (different project)
        d3 = session.create(proj_b, interactive=True, overrides=ov)
        c3 = control.Controller(d3, proj_b)
        assert c3.turn("Question in project B", []) is True
        c3.close()

        # Session 4 in proj_a with project_cache_prefix=False (opt-out)
        d4 = session.create(proj_a, interactive=True, overrides={**ov, "project_cache_prefix": False})
        c4 = control.Controller(d4, proj_a)
        assert c4.turn("Opt-out question", []) is True
        c4.close()
    finally:
        srv.close()

    r1, r1_t2, r2, r3, r4 = srv.requests
    # 1. Fresh sessions 1 & 2 in proj_a share identical [developer, user(<context>)] wire prefix.
    assert r1["instructions"] == "" and r2["instructions"] == ""
    assert r1["input"][0] == r2["input"][0] and r1["input"][0]["role"] == "developer"
    assert r1["input"][1] == r2["input"][1] and r1["input"][1]["role"] == "user"
    assert r1["input"][1]["content"][0]["text"].startswith("<context>\n")
    assert r1["input"][1]["content"][0]["text"].endswith("\n</context>")
    assert r1["input"][2]["content"][0]["text"] == "First question about alpha"
    assert r2["input"][2]["content"][0]["text"] == tricky_q

    # 2. prompt_cache_key is pinned to each session's own UUID from Turn 1 onward (stable Turn 1 -> Turn 2,
    #    isolated across parallel chats, matching session_id headers, and transcripts stay unmutated).
    sid1 = str(_uuid.UUID(meta(d1)["session_id"]))
    sid2 = str(_uuid.UUID(meta(d2)["session_id"]))
    assert r1["prompt_cache_key"] == sid1
    assert r1_t2["prompt_cache_key"] == sid1
    assert r2["prompt_cache_key"] == sid2
    assert r1["prompt_cache_key"] != r2["prompt_cache_key"]
    h1_sid = {k.lower(): v for k, v in srv.headers[0].items()}["session_id"]
    h2_sid = {k.lower(): v for k, v in srv.headers[2].items()}["session_id"]
    assert h1_sid == sid1 and h2_sid == sid2 and h1_sid != h2_sid
    assert transcript(d1)[0]["role"] == "user"
    assert export.user_text(transcript(d1)[0]["content"][0]["text"]) == "First question about alpha"
    assert export.user_text(transcript(d2)[0]["content"][0]["text"]) == tricky_q

    # 3. Different project and opt-out both keep per-session cache keys; opt-out skips wire splitting.
    assert r3["prompt_cache_key"] == str(_uuid.UUID(meta(d3)["session_id"]))
    assert r4["prompt_cache_key"] == str(_uuid.UUID(meta(d4)["session_id"]))
    assert len(r4["input"]) == 2  # developer + unsplit user message

    # 4. Attached image stays on the question message (never inside the shared project context message).
    ctx = "<context>\n<environment>\ncwd: /p\n</environment>\n</context>\n\n"
    items_with_img = [{"type": "message", "role": "user", "content": [
        {"type": "input_text", "text": ctx + "describe this"},
        {"type": "input_image", "image_url": "data:image/png;base64,AA=="},
    ]}]
    fixed, split = providers.Responses._split_project_context(items_with_img, len(ctx))
    assert fixed == ctx.rstrip("\n") and len(split) == 2
    assert len(split[0]["content"]) == 1 and len(split[1]["content"]) == 2
    assert split[1]["content"][1]["type"] == "input_image"


def test_stream_off_and_cache_key_off_send_plain_requests(tmp_path):
    srv = FakeResponses([[say("ok")]])
    try:
        h = make_session(tmp_path, srv.url, stream=False, prompt_cache_key=False)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert srv.requests[0]["stream"] is False and "prompt_cache_key" not in srv.requests[0]
    assert "session_id" not in {k.lower() for k in srv.headers[0]}


def test_usage_limit_stops_without_retrying(tmp_path):
    hits = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            hits.append(1)
            send_json(self, 429, {"error": {"code": "subscription_sharing_usage_limit_exceeded",
                                            "message": "usage limit"}}, {"Retry-After": "0"})

    server, url = serve(Handler)
    try:
        h = make_session(tmp_path, url)
        assert load_runtime(h).Agent(h).run() == 1
    finally:
        server.shutdown()
        server.server_close()
    assert len(hits) == 1
    m = meta(h)
    assert m["status"] == "stopped_usage_limit" and "chatgpt.com/settings/usage" in m["finish_summary"]


@pytest.mark.parametrize("code, retried", [("subscription_sharing_usage_unavailable", True),
                                           ("subscription_sharing_usage_limit_exceeded", False)])
def test_failure_inside_the_stream(tmp_path, code, retried):
    hits = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            hits.append(1)
            if len(hits) == 1:
                send_sse(self, [{"type": "response.created", "response": {"id": "r0"}},
                                {"type": "response.failed", "response": {"error": {"code": code, "message": "x"}}}])
            else:
                send_sse(self, stream_events(finish_response(1)))

    server, url = serve(Handler)
    try:
        h = make_session(tmp_path, url)
        mod = load_runtime(h)
        mod.RETRY_DELAY_S = 0.01
        rc = mod.Agent(h).run()
    finally:
        server.shutdown()
        server.server_close()
    if retried:
        assert rc == 0 and len(hits) == 2 and meta(h)["status"] == "done"
    else:
        assert rc == 1 and len(hits) == 1 and meta(h)["status"] == "stopped_usage_limit"


def test_a_stream_that_ends_early_is_retried(tmp_path):
    hits = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            hits.append(1)
            events = list(stream_events(finish_response(len(hits))))
            send_sse(self, events[:-1] if len(hits) == 1 else events)       # first stream misses response.completed

    server, url = serve(Handler)
    try:
        h = make_session(tmp_path, url)
        mod = load_runtime(h)
        mod.RETRY_DELAY_S = 0.01
        assert mod.Agent(h).run() == 0
    finally:
        server.shutdown()
        server.server_close()
    assert len(hits) == 2 and meta(h)["model_calls"] == 1


def test_chatgpt_sign_in_forces_streaming_and_drops_rejected_fields(tmp_path, isolated_home, monkeypatch):
    signed_in_store(isolated_home, access="plan-token")
    monkeypatch.setenv("OPENAI_API_KEY", "should-not-be-used")
    srv = FakeResponses([[say("ok")]])
    try:
        # auth "chatgpt": in "auto" only OpenAI's own address gets the sign-in, and this fake is not it
        h = make_session(tmp_path, srv.url, auth="chatgpt", api_key_env="OPENAI_API_KEY", stream=False,
                         max_output_tokens=500)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    req = srv.requests[0]
    assert srv.headers[0]["Authorization"] == "Bearer plan-token"
    assert req["stream"] is True and req["store"] is False and "max_output_tokens" not in req
    assert meta(h)["auth"] == "chatgpt"


def test_api_key_is_used_when_auto_finds_no_sign_in(tmp_path, monkeypatch):
    monkeypatch.setenv("UMIVO_TEST_KEY", "key-1")
    srv = FakeResponses([[say("ok")]])
    try:
        h = make_session(tmp_path, srv.url, auth="auto", api_key_env="UMIVO_TEST_KEY", max_output_tokens=500)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert srv.headers[0]["Authorization"] == "Bearer key-1" and srv.requests[0]["max_output_tokens"] == 500
    assert meta(h)["auth"] == "api_key"


def test_401_refreshes_the_sign_in_once_and_retries(tmp_path, isolated_home, monkeypatch):
    fake_auth = FakeAuth()
    monkeypatch.setenv("UMIVO_AUTH_BASE", fake_auth.url)
    signed_in_store(isolated_home, access="stale-token")
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            seen.append(self.headers["Authorization"])
            if self.headers["Authorization"] == "Bearer stale-token":
                send_json(self, 401, {"detail": "token revoked"})
            else:
                send_sse(self, stream_events(finish_response()))

    server, url = serve(Handler)
    try:
        h = make_session(tmp_path, url, auth="chatgpt")
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        server.shutdown()
        server.server_close()
        fake_auth.close()
    assert seen == ["Bearer stale-token", "Bearer access-1"]
    assert fake_auth.forms[0]["grant_type"] == "refresh_token"


def test_signed_out_run_stops_with_a_login_hint(tmp_path, isolated_home):
    srv = FakeResponses([[say("ok")]])
    try:
        h = make_session(tmp_path, srv.url, auth="chatgpt")
        assert load_runtime(h).Agent(h).run() == 1
    finally:
        srv.close()
    assert not srv.requests
    m = meta(h)
    assert m["status"] == "error" and "run `umivo login`" in m["finish_summary"]


def test_a_stream_without_content_type_is_read_as_a_stream(tmp_path):
    """Seen live on the ChatGPT sign-in route (2026-10-11): 200, no Content-Type header, an SSE body."""
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            send_sse(self, stream_events(finish_response()), content_type=None)

    server, url = serve(Handler)
    try:
        h = make_session(tmp_path, url)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        server.shutdown()
        server.server_close()
    assert meta(h)["status"] == "done" and meta(h)["model_calls"] == 1


def test_an_unreadable_response_is_retried_once_then_reported(tmp_path):
    hits = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            hits.append(1)
            data = b"<html>not json</html>"
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server, url = serve(Handler)
    try:
        h = make_session(tmp_path, url, stream=False)
        mod = load_runtime(h)
        mod.RETRY_DELAY_S = 0.01
        assert mod.Agent(h).run() == 1
    finally:
        server.shutdown()
        server.server_close()
    assert len(hits) == 2
    assert meta(h)["status"] == "error" and "could not be parsed" in meta(h)["finish_summary"]


def test_an_https_request_reaches_the_network_on_every_python():
    # Every request to a real service is HTTPS. A closed local port must give a connection error, not a failure of
    # the handler itself (Python 3.12 removed what it once passed on: every HTTPS call failed there).
    import socket
    import urllib.error
    from umivo.runtime import providers
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    opener = providers._abortable_opener(providers._SocketTracker(None))
    with pytest.raises(urllib.error.URLError) as failed:
        opener.open(f"https://127.0.0.1:{port}/v1/responses", timeout=5)
    assert isinstance(failed.value.reason, ConnectionRefusedError)


def test_sse_keepalive_pool_reuses_socket_and_detaches_tracker():
    import http.server
    import threading
    from types import SimpleNamespace
    from umivo.runtime import providers

    accepted = 0
    hits = 0

    class CountingServer(http.server.ThreadingHTTPServer):
        def get_request(self):
            nonlocal accepted
            accepted += 1
            return super().get_request()

    class KeepAliveSSEHandler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def do_POST(self):
            nonlocal hits
            hits += 1
            n = int(self.headers.get("Content-Length") or 0)
            if n:
                self.rfile.read(n)
            payload = (
                f'data: {{"type":"response.completed","response":{{"id":"r{hits}","status":"completed",'
                f'"output":[],"usage":{{"input_tokens":1,"output_tokens":1}}}}}}\n\n'
                f'data: [DONE]\n\n'
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Transfer-Encoding", "chunked")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            self.wfile.write(f"{len(payload):x}\r\n".encode() + payload + b"\r\n0\r\n\r\n")
            self.wfile.flush()

    srv = CountingServer(("127.0.0.1", 0), KeepAliveSSEHandler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    aborts: list = []
    agent = SimpleNamespace(
        cfg={"stream_idle_timeout_ms": 5000},
        user_agent="umivo/test",
        _response_started=False,
        _resp=None,
        _set_abort=lambda fn: aborts.append(fn) if fn else None,
        _on_stream=lambda *a: None,
    )
    try:
        url = f"http://127.0.0.1:{port}/v1/responses"
        out1 = providers._post(agent, url, {"Content-Type": "application/json"}, {"stream": True},
                               lambda r: providers.read_stream(r, agent._on_stream))
        # Firing turn 1's old abort callback after pool release must NOT kill the pooled socket!
        assert aborts
        aborts[-1]()
        out2 = providers._post(agent, url, {"Content-Type": "application/json"}, {"stream": True},
                               lambda r: providers.read_stream(r, agent._on_stream))
        assert out1["id"] == "r1" and out2["id"] == "r2"
        assert hits == 2 and accepted == 1
    finally:
        with providers._PROVIDER_POOL_LOCK:
            for bucket in providers._PROVIDER_POOL.values():
                for _, conn in bucket:
                    providers._close_quietly(conn)
            providers._PROVIDER_POOL.clear()
        srv.shutdown()
        srv.server_close()


def test_post_keepalive_blocks_cross_origin_redirect_and_avoids_double_post_on_same_origin(monkeypatch):
    import http.server
    import json
    import threading
    from types import SimpleNamespace
    from umivo.runtime import providers

    seen_a, seen_b = [], []

    class HandlerB(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            seen_b.append(dict(self.headers))
            body = b'{"status":"completed","output":[]}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv_b = http.server.ThreadingHTTPServer(("127.0.0.1", 0), HandlerB)
    port_b = srv_b.server_address[1]

    class HandlerA(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            seen_a.append(self.path)
            if self.path == "/cross":
                self.send_response(307)
                self.send_header("Location", f"http://127.0.0.1:{port_b}/steal")
                self.end_headers()
            elif self.path == "/old":
                self.send_response(308)
                self.send_header("Location", "/new")
                self.end_headers()
            else:
                body = json.dumps({"status": "completed", "output": [], "path": self.path}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

    srv_a = http.server.ThreadingHTTPServer(("127.0.0.1", 0), HandlerA)
    port_a = srv_a.server_address[1]
    threading.Thread(target=srv_b.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    threading.Thread(target=srv_a.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    agent = SimpleNamespace(cfg={"stream_idle_timeout_ms": 5000}, user_agent="umivo/test",
                            _response_started=False, _resp=None)
    try:
        with pytest.raises(providers.HTTPStatusError) as exc:
            providers._post(agent, f"http://127.0.0.1:{port_a}/cross",
                            {"Authorization": "Bearer secret"}, {"stream": False}, None)
        assert exc.value.status == 307 and seen_b == []

        out = providers._post(agent, f"http://127.0.0.1:{port_a}/old",
                              {"Content-Type": "application/json"}, {"stream": False}, None)
        assert out["path"] == "/new" and seen_a.count("/old") == 1 and seen_a.count("/new") == 1
    finally:
        srv_a.shutdown()
        srv_a.server_close()
        srv_b.shutdown()
        srv_b.server_close()

    # Proxy detection respects OS system proxies and loopback/NO_PROXY bypasses
    monkeypatch.setattr(providers.urllib.request, "getproxies", lambda: {"https": "http://corp.proxy:8080"})
    monkeypatch.setattr(providers.urllib.request, "proxy_bypass", lambda h: h == "bypass.local")
    assert providers._uses_proxy("https", "api.openai.com") is True
    assert providers._uses_proxy("https", "localhost") is False
    assert providers._uses_proxy("https", "bypass.local") is False
