"""Regression tests for Block 2 upstream provider and gateway reliability fixes
(#570, #549, #542, #455, #541, #562, #591, #490, #492, #523, #507)."""
from __future__ import annotations

import io
import json
import time
from types import SimpleNamespace

import pytest

import fake_ws
import fakes
from fake_providers import FakeAnthropic, _Server, _sse, text
from fakes import FakeResponses, call, load_runtime, make_session, meta, say, send_json, stream_events, transcript
from test_stream_stall import _event, anthropic as anthropic_stall_setup, quick
from umivo.runtime import providers


def _dummy_agent(model: str = "gpt-5", api_base: str = "https://api.openai.com/v1") -> SimpleNamespace:
    events: list[tuple[str, dict]] = []
    return SimpleNamespace(
        cfg={"model": model, "api_base": api_base},
        items=[],
        _events=events,
        _on_stream=lambda k, d: events.append((k, d)),
    )


def _sse_bytes(*chunks) -> io.BytesIO:
    return io.BytesIO(b"".join(
        b"data: [DONE]\n\n" if c == "[DONE]" else f"data: {json.dumps(c)}\n\n".encode()
        for c in chunks
    ))


# ---- #570: deduplicate replayed Responses output items by output_index -------------------------------------------- #
@pytest.mark.parametrize("websocket", [False, True])
def test_replayed_done_executes_the_tool_once(tmp_path, monkeypatch, websocket):
    def replay(response):
        for event in stream_events(response):
            yield event
            if event["type"] == "response.output_item.done" and event["item"]["type"] == "function_call":
                yield event

    monkeypatch.setattr(fake_ws if websocket else fakes, "stream_events", replay)
    server = fake_ws.FakeResponsesWS if websocket else FakeResponses
    srv = server([[call("bash", 1, command="echo ran >> runs")], [say("ok")]])
    try:
        h = make_session(tmp_path, srv.url, mid_turn_steering=websocket)
        agent = load_runtime(h).Agent(h)
        agent.start()
        agent.steerable = websocket
        assert agent.submit("go") == ("replied", "ok")
    finally:
        srv.close()
    requests = srv.creates if websocket else srv.requests
    results = [it for it in requests[1]["input"] if it.get("type") == "function_call_output"]
    assert len(results) == 1
    assert (tmp_path / "work" / "runs").read_text().splitlines() == ["ran"]


def test_stream_replaces_indexed_items_but_preserves_unindexed_items():
    def done(txt, **fields):
        return {"type": "response.output_item.done", "item": say(txt), **fields}

    events = [done("old", output_index=1), done("unindexed"), done("first", output_index=0),
              done("updated", output_index=1), done("last"), {"type": "response.incomplete"}]
    result = providers.read_stream(io.BytesIO("".join(f"data: {json.dumps(e)}\n\n" for e in events).encode()))
    assert result["output"] == [say(t) for t in ("first", "updated", "unindexed", "last")]


# ---- #549 & #542: Anthropic in-stream errors, silent streams, and zero-event EOF --------------------------------- #
def _fail_first_anthropic(srv, send_fault):
    srv.script.insert(0, [text("unused")])
    handler = srv.httpd.RequestHandlerClass
    scripted = handler.do_POST
    seen = [0]

    def do_POST(self):
        seen[0] += 1
        if seen[0] > 1:
            return scripted(self)
        srv.requests.append(json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0))))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        send_fault(self)

    handler.do_POST = do_POST


def test_anthropic_in_stream_overloaded_error_is_retried(tmp_path, monkeypatch):
    srv, h, head = anthropic_stall_setup(tmp_path, monkeypatch)
    err = _event("error", {"type": "error", "error": {"type": "overloaded_error", "message": "Fake overload."}})
    _fail_first_anthropic(srv, lambda handler: (handler.wfile.write(head + err), handler.wfile.flush()))
    try:
        assert quick(load_runtime(h)).Agent(h).run() == 0
    finally:
        srv.close()
    assert len(srv.requests) == 2
    assert meta(h)["status"] == "done"
    body = json.dumps(transcript(h))
    assert "done" in body and "Fake overload" not in body


def test_anthropic_in_stream_invalid_request_error_is_not_retried(tmp_path, monkeypatch):
    srv, h, head = anthropic_stall_setup(tmp_path, monkeypatch)
    err = _event("error", {"type": "error", "error": {"type": "invalid_request_error", "message": "Bad param."}})
    _fail_first_anthropic(srv, lambda handler: (handler.wfile.write(head + err), handler.wfile.flush()))
    try:
        assert quick(load_runtime(h)).Agent(h).run() != 0
    finally:
        srv.close()
    assert len(srv.requests) == 1


def test_anthropic_silent_stream_times_out_and_is_retried(tmp_path, monkeypatch):
    srv, h, head = anthropic_stall_setup(tmp_path, monkeypatch)

    def silent(handler):
        handler.wfile.write(head)
        handler.wfile.flush()
        time.sleep(0.6)

    _fail_first_anthropic(srv, silent)
    try:
        assert quick(load_runtime(h)).Agent(h).run() == 0
    finally:
        srv.close()
    assert len(srv.requests) == 2 and meta(h)["status"] == "done"


def test_a_claude_stream_with_zero_events_is_retried_not_kept(tmp_path, monkeypatch):
    def respond(handler, k, body):
        if k == 0:
            _sse(handler, [])
            return
        _sse(handler, [
            ("message_start", {"type": "message_start", "message": {
                "id": "msg_1", "type": "message", "role": "assistant", "model": body.get("model"), "content": [],
                "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 100, "output_tokens": 1}}}),
            ("content_block_start", {"type": "content_block_start", "index": 0,
                                     "content_block": {"type": "text", "text": ""}}),
            ("content_block_delta", {"type": "content_block_delta", "index": 0,
                                     "delta": {"type": "text_delta", "text": "ok"}}),
            ("content_block_stop", {"type": "content_block_stop", "index": 0}),
            ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                               "usage": {"output_tokens": 5}}),
            ("message_stop", {"type": "message_stop"}),
        ])

    srv = _Server(respond)
    try:
        monkeypatch.setenv("UM_ANTHROPIC_KEY", "sk-ant-test")
        h = make_session(tmp_path, srv.url, provider="anthropic", api_key_env="UM_ANTHROPIC_KEY",
                         model="claude-opus-5-5", pricing_per_token=None)
        mod = load_runtime(h)
        mod.RETRY_DELAY_S = 0.01
        assert mod.Agent(h).run() == 0
    finally:
        srv.close()
    assert len(srv.requests) == 2 and meta(h)["status"] == "done"


# ---- #455: Anthropic gateway breakpoint budget reduction ---------------------------------------------------------- #
def _total_anthropic_breakpoints(body: dict) -> int:
    top = int("cache_control" in body)
    sys_bp = int(isinstance(body.get("system"), list)
                 and any(isinstance(b, dict) and "cache_control" in b for b in body["system"]))
    tool_bp = int(any(isinstance(t, dict) and "cache_control" in t for t in body.get("tools") or []))
    msg_bp = sum(1 for m in body["messages"] if isinstance(m.get("content"), list)
                 for b in m["content"] if isinstance(b, dict) and "cache_control" in b)
    return top + sys_bp + tool_bp + msg_bp


def _refusing_gateway(above: int):
    def respond(body):
        if _total_anthropic_breakpoints(body) > above:
            return ("error", 400, {"type": "error", "error": {"type": "invalid_request_error",
                                                              "message": "Invalid request."}})
        return [text("still going")]
    return respond


def test_a_gateway_that_adds_a_cache_breakpoint_does_not_wedge_the_session(tmp_path, monkeypatch):
    # On non-official gateways Umivo places 2 static breakpoints (system + tools) + up to 2 message breakpoints.
    # Turn 1 sends 3 total (fits); turn 2 sends 4 total -> rejected by gateway adding its own breakpoint ->
    # retries with 3 total (budget reduced 2 -> 1) and keeps that reduced budget on turn 3.
    srv = FakeAnthropic([[text("one")], _refusing_gateway(3), _refusing_gateway(3)])
    try:
        monkeypatch.setenv("UM_ANTHROPIC_KEY", "sk-ant-test")
        h = make_session(tmp_path, srv.url, provider="anthropic", api_key_env="UM_ANTHROPIC_KEY",
                         model="claude-opus-5-5", pricing_per_token=None)
        agent = load_runtime(h).Agent(h)
        agent.start()
        for said in ("say one", "say two", "say three"):
            assert agent.submit(said)[0] == "replied"
    finally:
        srv.close()
    assert [_total_anthropic_breakpoints(r) for r in srv.requests] == [3, 4, 3, 3]
    events = [json.loads(line) for line in (h / "log" / "journal.jsonl").read_text().splitlines()]
    assert [e["breakpoints"] for e in events if e["kind"] == "cache_points_reduced"] == [1]


def test_a_refused_request_below_the_breakpoint_budget_is_not_retried(tmp_path, monkeypatch):
    srv = FakeAnthropic([_refusing_gateway(0)])
    try:
        monkeypatch.setenv("UM_ANTHROPIC_KEY", "sk-ant-test")
        h = make_session(tmp_path, srv.url, provider="anthropic", api_key_env="UM_ANTHROPIC_KEY",
                         model="claude-opus-5-5", pricing_per_token=None)
        agent = load_runtime(h).Agent(h)
        agent.start()
        status, reply = agent.submit("say one")
    finally:
        srv.close()
    assert status == "error" and "400" in reply
    assert len(srv.requests) == 1


# ---- #541: object-valued tool call arguments normalized to JSON string -------------------------------------------- #
def test_object_valued_tool_arguments_are_normalized_across_providers(tmp_path):
    chat = providers.Chat()
    agent = _dummy_agent("qwen3-coder", "http://localhost:11434/v1")
    out = chat.read_stream(_sse_bytes(
        {"choices": [{"delta": {"tool_calls": [{
            "index": 0, "id": "call_obj_1", "type": "function",
            "function": {"name": "bash", "arguments": {"command": "ls"}},
        }]}, "finish_reason": "tool_calls"}]},
        "[DONE]",
    ), agent)
    args = out["output"]["tool_calls"][0]["function"]["arguments"]
    assert isinstance(args, str) and json.loads(args) == {"command": "ls"}

    items, calls, _ = chat.digest({"output": {
        "role": "assistant", "content": "",
        "tool_calls": [{"id": "call_1", "type": "function",
                        "function": {"name": "bash", "arguments": {"command": "echo hi"}}}],
    }})
    assert isinstance(calls[0]["arguments"], str) and json.loads(calls[0]["arguments"]) == {"command": "echo hi"}
    assert isinstance(items[0]["tool_calls"][0]["function"]["arguments"], str)

    r_items, r_calls, _ = providers.Responses().digest({"output": [
        {"type": "function_call", "id": "fc_1", "call_id": "call_1", "name": "bash",
         "arguments": {"command": "ls"}},
    ]})
    assert isinstance(r_calls[0]["arguments"], str) and json.loads(r_calls[0]["arguments"]) == {"command": "ls"}
    assert isinstance(r_items[0]["arguments"], str)

    replies = [
        {"model": "some/model", "usage": {"prompt_tokens": 100, "completion_tokens": 20}, "choices": [{
            "index": 0, "finish_reason": "tool_calls", "message": {
                "role": "assistant", "content": "",
                "tool_calls": [{"id": "call_obj_1", "type": "function",
                                "function": {"name": "bash", "arguments": {"command": "echo obj-ok"}}}],
            }}]},
        {"model": "some/model", "usage": {"prompt_tokens": 120, "completion_tokens": 10}, "choices": [{
            "index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "done"}}]},
    ]
    srv = _Server(lambda handler, k, _body: send_json(handler, 200, replies[k]))
    try:
        h = make_session(tmp_path, srv.url, provider="openai-chat", model="some/model", auth="none",
                         pricing_per_token=None)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert meta(h)["status"] == "done" and meta(h)["tool_calls"] == 1


# ---- #562: streamed Chat tool calls without unique index + collision-free fallback IDs ---------------------------- #
def test_chat_stream_assembles_tool_calls_without_null_or_reused_index():
    chat = providers.Chat()
    agent = _dummy_agent("qwen3-coder", "http://127.0.0.1:11434/v1")

    # Omitted/null index
    out = chat.read_stream(_sse_bytes(
        {"choices": [{"delta": {"tool_calls": [
            {"index": None, "id": "call_1", "type": "function",
             "function": {"name": "bash", "arguments": '{"command":'}},
        ]}}]},
        {"choices": [{"delta": {"tool_calls": [{"function": {"arguments": ' "ls"}'}}]}}]},
        {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
        "[DONE]",
    ), agent)
    assert out["output"]["tool_calls"] == [{
        "id": "call_1", "type": "function", "function": {"name": "bash", "arguments": '{"command": "ls"}'},
    }]

    # Reused index=0 with distinct ids (Ollama legacy path)
    out2 = chat.read_stream(_sse_bytes(
        {"choices": [{"delta": {"tool_calls": [
            {"index": 0, "id": "call_abc", "type": "function",
             "function": {"name": "bash", "arguments": '{"command":"a"}'}},
        ]}}]},
        {"choices": [{"delta": {"tool_calls": [
            {"index": 0, "id": "call_def", "type": "function",
             "function": {"name": "bash", "arguments": '{"command":'}},
        ]}}]},
        {"choices": [{"delta": {"tool_calls": [
            {"index": 0, "function": {"arguments": '"b"}'}},
        ]}, "finish_reason": "tool_calls"}]},
        "[DONE]",
    ), agent)
    assert [(c["id"], c["function"]["arguments"]) for c in out2["output"]["tool_calls"]] == [
        ("call_abc", '{"command":"a"}'),
        ("call_def", '{"command":"b"}'),
    ]

    # Synthetic fallback IDs avoid colliding with prior turns in agent.items
    agent.items = [{"role": "assistant", "content": "", "tool_calls": [{"id": "call_0", "type": "function",
                                                                        "function": {"name": "bash", "arguments": "{}"}}]}]
    out3 = chat.read_stream(_sse_bytes(
        {"choices": [{"delta": {"tool_calls": [
            {"function": {"name": "bash", "arguments": '{"command":"x"}'}},
        ]}, "finish_reason": "tool_calls"}]},
        "[DONE]",
    ), agent)
    assert out3["output"]["tool_calls"][0]["id"] == "call_1"


# ---- #591: terminal Chat choice errors raise StreamFailure -------------------------------------------------------- #
@pytest.mark.parametrize("chunks,code,details,wait", [
    (({"choices": [{"delta": {}, "finish_reason": "error"}]}, "[DONE]"),
     "error", ("finish_reason: error",), None),
    (({"choices": [{"delta": {"role": "assistant", "content": "partial"}}]},
      {"choices": [{"delta": {}, "finish_reason": "error", "native_finish_reason": "backend_cut",
                    "error": {"code": "flex_cut", "message": "generation aborted", "retry_after_ms": 125}}]},
      "[DONE]"),
     "flex_cut", ("generation aborted", "backend_cut"), 0.125),
    (({"choices": [{"delta": {}, "error": {"code": "provider_cut", "message": "connection lost upstream"}}]},
      "[DONE]"),
     "provider_cut", ("connection lost upstream",), None),
])
def test_chat_terminal_choice_errors_raise_stream_failure(chunks, code, details, wait):
    agent = _dummy_agent()
    with pytest.raises(providers.StreamFailure) as caught:
        providers.Chat().read_stream(_sse_bytes(*chunks), agent)
    error = json.loads(caught.value.body)["error"]
    assert caught.value.code == code and caught.value.retry_after == wait
    assert all(detail in error["message"] for detail in details)


def test_chat_from_json_rejects_a_failed_nonempty_message():
    data = {"choices": [{"finish_reason": "error", "native_finish_reason": "length",
                         "message": {"role": "assistant", "content": "partial but not acceptable"}}]}
    with pytest.raises(providers.StreamFailure) as caught:
        providers.Chat().from_json(data)
    error = json.loads(caught.value.body)["error"]
    assert caught.value.code == "error"
    assert "finish_reason: error" in error["message"] and "length" in error["message"]


# ---- #523 & #507: typed delta.content parts + ignore secondary choice indices ------------------------------------- #
@pytest.mark.parametrize("content,expected", [
    ("plain", "plain"),
    ([{"type": "thinking", "thinking": "hmm"}, {"type": "text", "text": "Answer"}], "Answer"),
    ([{"type": "text", "text": "A"}, {"type": "text", "text": "B"}, 3], "AB"),
    ({"type": "text", "text": "not a list"}, ""),
    (None, ""),
])
def test_chat_delta_text_reads_only_text_parts(content, expected):
    assert providers.Chat.delta_text({"content": content}) == expected


def test_chat_stream_ignores_secondary_choice_indices():
    chat = providers.Chat()
    agent = _dummy_agent()
    interleaved = chat.read_stream(_sse_bytes(
        {"choices": [{"index": 1, "delta": {
            "content": "wrong", "reasoning_content": "other",
            "tool_calls": [{"index": 0, "id": "call_b", "type": "function",
                            "function": {"name": "other", "arguments": '{"command":"rm"}'}}],
            "refusal": "nope",
        }, "finish_reason": "content_filter"}]},
        {"choices": [{"index": 0, "delta": {
            "content": [{"type": "thinking", "thinking": "skip"}, {"type": "text", "text": "right"}],
            "tool_calls": [{"index": 0, "id": "call_a", "type": "function",
                            "function": {"name": "bash", "arguments": '{"command":"ls"}'}}],
        }, "finish_reason": "tool_calls"}]},
        {"choices": [{"index": 1, "delta": {"content": " tail"}, "finish_reason": "length"}]},
        "[DONE]",
    ), agent)
    msg = interleaved["output"]
    assert msg["content"] == "right"
    assert [c["id"] for c in msg["tool_calls"]] == ["call_a"]
    assert interleaved["status"] == "completed" and interleaved["refusal"] is None

    with pytest.raises(providers.StreamInterrupted):
        chat.read_stream(_sse_bytes(
            {"choices": [{"index": 0, "delta": {"content": "half"}}]},
            {"choices": [{"index": 1, "delta": {"content": "done"}, "finish_reason": "stop"}]},
        ), _dummy_agent())


# ---- #490: keep parallel Anthropic tool_result outputs contiguous when extracting images ------------------------- #
def test_to_responses_keeps_parallel_tool_results_contiguous_before_extracted_images():
    img_block = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "QUJD"}}
    items = [
        {"role": "assistant", "content": [
            {"type": "tool_use", "id": "t1", "name": "bash", "input": {"command": "a"}},
            {"type": "tool_use", "id": "t2", "name": "bash", "input": {"command": "b"}},
        ]},
        {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "t1", "content": [{"type": "text", "text": "ok1"}, img_block]},
            {"type": "tool_result", "tool_use_id": "t2", "content": [{"type": "text", "text": "ok2"}]},
        ]},
    ]
    converted = providers.to_responses(items)
    types = [it.get("type") for it in converted]
    assert types == ["function_call", "function_call", "function_call_output", "function_call_output", "message"]
    assert [converted[2]["call_id"], converted[3]["call_id"]] == ["t1", "t2"]
    assert converted[4]["role"] == "user"
    assert converted[4]["content"] == [{"type": "input_image", "image_url": "data:image/png;base64,QUJD"}]


# ---- #492: stop retrying cyber_policy stream errors -------------------------------------------------------------- #
def test_cyber_policy_stream_error_is_not_retried_and_explained(tmp_path):
    body = json.dumps({"error": {"code": "cyber_policy", "message": "Blocked by safety filter"}})

    def respond(handler, _k, _body):
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.end_headers()
        handler.wfile.write(f'event: response.failed\ndata: {json.dumps({"type": "response.failed", "response": {"error": {"code": "cyber_policy", "message": "Blocked by safety filter"}}})}\n\n'.encode())

    srv = _Server(respond)
    try:
        h = make_session(tmp_path, srv.url, pricing_per_token=None)
        mod = load_runtime(h)
        mod.RETRY_DELAY_S = 0.01
        agent = mod.Agent(h)
        agent.start()
        status, reply = agent.submit("check")
    finally:
        srv.close()
    assert status == "error"
    assert len(srv.requests) == 1
    assert "safety policy" in reply and "Blocked by safety filter" in reply
    assert body  # silence unused
