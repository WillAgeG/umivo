"""Golden real-format provider conformance fixtures: SSE edge cases, vendor quirks & future model generations."""
from __future__ import annotations

import io
import json
from types import SimpleNamespace

import pytest

from umivo.runtime import providers


def _dummy_agent(model: str, api_base: str = "https://api.openai.com/v1", items: list | None = None,
                 effort: str = "high") -> SimpleNamespace:
    events: list[tuple[str, dict]] = []
    return SimpleNamespace(
        cfg={"model": model, "api_base": api_base, "reasoning_effort": effort, "stream": True,
             "parallel_tool_calls": True, "send_reasoning": "auto"},
        prompt="You are a test agent.",
        items=items or [],
        tools=[{"type": "function", "name": "bash", "description": "run",
                "parameters": {"type": "object", "properties": {"command": {"type": "string"}},
                               "required": ["command"]}}],
        meta={"session_id": "00000000000040008000000000000001"},
        steerable=True,
        _ws_off=False,
        _on_stream=lambda k, d: events.append((k, d)),
        _events=events,
    )


def test_chat_stream_handles_split_tool_args_gemini_thought_sig_and_openrouter_cost():
    chunks = [
        b": keepalive comment\n",
        b"data: " + json.dumps({"choices": [{"delta": {"reasoning_content": "step 1 "}}]}).encode() + b"\n\n",
        b"data: " + json.dumps({"choices": [{"delta": {"reasoning_details": [{"index": 0, "type": "reasoning.text",
                                                                              "text": "partA"}]}}]}).encode() + b"\n\n",
        b"data: " + json.dumps({"choices": [{"delta": {"reasoning_details": [{"index": 0, "type": "reasoning.text",
                                                                              "text": "partB"}]}}]}).encode() + b"\n\n",
        b"data: " + json.dumps({"choices": [{"delta": {"tool_calls": [{
            "index": 0, "id": "call_gem_1", "type": "function",
            "function": {"name": "ba", "arguments": '{"com'},
            "extra_content": {"google": {"thought_signature": "sig-xyz"}},
        }]}}]}).encode() + b"\n\n",
        b"data: " + json.dumps({"choices": [{"delta": {"tool_calls": [{
            "index": 0, "function": {"name": "sh", "arguments": 'mand": "ls"}'},
        }]}, "finish_reason": "tool_calls"}]}).encode() + b"\n\n",
        b"data: " + json.dumps({"choices": [], "usage": {
            "prompt_tokens": 1200, "completion_tokens": 45, "cost": 0.0042,
            "prompt_tokens_details": {"cached_tokens": 900},
        }}).encode() + b"\n\n",
        b"data: [DONE]\n\n",
    ]
    agent = _dummy_agent("google/gemini-4-neon", "https://openrouter.ai/api/v1")
    out = providers.Chat().read_stream(io.BytesIO(b"".join(chunks)), agent)
    msg = out["output"]
    assert msg["reasoning_content"] == "step 1 "
    assert msg["reasoning_details"][0]["text"] == "partApartB"
    tc = msg["tool_calls"][0]
    assert tc["function"]["name"] == "bash" and tc["function"]["arguments"] == '{"command": "ls"}'
    assert tc["extra_content"]["google"]["thought_signature"] == "sig-xyz"
    assert out["usage"]["input_tokens_details"]["cached_tokens"] == 900
    assert out["usage"]["cost_usd"] == pytest.approx(0.0042)


def test_mistral_chat_stream_accepts_content_parts():
    agent = _dummy_agent("mistral-large-4", "https://api.mistral.ai/v1")
    chunks = [
        {"choices": [{"delta": {"content": "Hello"}}]},
        {"choices": [{"delta": {"content": [{"type": "text", "text": " world"},
                                             {"type": "text", "text": "!"}]}}]},
        {"choices": [{"delta": {}, "finish_reason": "stop"}]},
    ]
    stream = io.BytesIO(b"".join(b"data: " + json.dumps(c).encode() + b"\n\n" for c in chunks))
    out = providers.Chat().read_stream(stream, agent)
    assert out["output"]["content"] == "Hello world!"
    assert [d["delta"] for k, d in agent._events if k == "response.output_text.delta"] == ["Hello", " world!"]


def test_chat_stream_raises_on_mid_stream_vendor_error_or_truncated_eof():
    agent = _dummy_agent("deepseek-v4-pro", "https://api.deepseek.com/v1")
    with pytest.raises(providers.StreamFailure):
        providers.Chat().read_stream(io.BytesIO(b'data: {"error": {"code": "overloaded", "message": "busy"}}\n\n'),
                                     agent)
    with pytest.raises(providers.StreamInterrupted):
        providers.Chat().read_stream(io.BytesIO(b'data: {"choices": [{"delta": {"content": "half"}}]}\n\n'), agent)


@pytest.mark.parametrize("model", ["MiniMax-M4", "MiniMax-M3.1-Flash"])
@pytest.mark.parametrize("host", ["api.minimax.io", "api.minimax.cn", "api.minimaxi.com"])
@pytest.mark.parametrize("effort", ["low", "medium", "high", "xhigh", "max", "off", "none", None])
def test_minimax_direct_chat_effort(model, host, effort):
    # MiniMax-M4 and MiniMax-M3.1-Flash always think and take low to max (default max); none is rejected.
    agent = _dummy_agent(model, "https://" + host + "/v1", effort=effort)
    body = providers.Chat().body(agent)
    if effort in ("off", "none", None):
        assert "reasoning_effort" not in body
    else:
        assert body["reasoning_effort"] == effort
    assert "thinking" not in body


def test_minimax_m4_keeps_gateway_routing_and_request_overrides():
    chat = providers.Chat()
    router = _dummy_agent("minimax/minimax-m4", "https://openrouter.ai/api/v1", effort="xhigh")
    assert chat.body(router)["reasoning"] == {"effort": "xhigh"}
    assert "reasoning_effort" not in chat.body(router)
    proxy = _dummy_agent("MiniMax-M4", "https://proxy.example/v1", effort="xhigh")
    assert "reasoning_effort" not in chat.body(proxy)
    direct = _dummy_agent("MiniMax-M4", "https://api.minimax.io/v1", effort="xhigh")
    direct.cfg["request_extra"] = {"reasoning_effort": "low"}
    assert chat.body(direct)["reasoning_effort"] == "low"
    umivo_pub = _dummy_agent("minimax-m4", "https://umivo.pro/v1", effort="high")
    assert chat.body(umivo_pub)["reasoning_effort"] == "high"
    umivo_int = _dummy_agent("minimax-m4", "http://umivo-api.internal:8080/v1", effort="low")
    assert chat.body(umivo_int)["reasoning_effort"] == "low"
    umivo_off = _dummy_agent("minimax-m4", "https://umivo.pro/v1", effort="none")
    assert "reasoning_effort" not in chat.body(umivo_off)


def test_future_model_generations_preserve_capabilities_without_hardcoded_bumps():
    # OpenAI GPT-7+ stays steerable
    assert providers.Responses().steerable(_dummy_agent("gpt-7-astra", "https://api.openai.com/v1")) is True
    assert providers.Responses().steerable(_dummy_agent("gpt-4o", "https://api.openai.com/v1")) is False
    # Claude 6+ takes mid-conversation system messages
    assert providers.takes_system("claude-opus-6") is True
    assert providers.takes_system("my-gw-claude-sonnet-6-5") is True
    assert providers.takes_system("claude-3-5-sonnet") is False
    # DeepSeek V5, Kimi K4, GLM-6, Qwen5, MiniMax M4 automatically get interleaved reasoning
    for slug in ("deepseek-v5-pro", "kimi-k4", "glm-6", "qwen5-max", "minimax-m4"):
        send_r, _ = providers._chat_sends_reasoning("auto", "proxy.local", slug, [])
        assert send_r is True, f"expected interleaved reasoning for {slug}"


def test_mistral_normalizes_tool_ids_and_bridges_tool_to_user_turn():
    items = [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "call_very_long_responses_id|with|pipes_123456", "type": "function",
             "function": {"name": "bash", "arguments": '{"command":"ls"}'}}]},
        {"role": "tool", "tool_call_id": "call_very_long_responses_id|with|pipes_123456", "content": "ok"},
        {"role": "user", "content": "[harness] turn 1"},
    ]
    agent = _dummy_agent("mistral-large-4", "https://api.mistral.ai/v1", items=items)
    body = providers.Chat().body(agent)
    msgs = body["messages"]
    tc_id = msgs[2]["tool_calls"][0]["id"]
    assert len(tc_id) == 9 and tc_id.isalnum()
    assert msgs[3]["tool_call_id"] == tc_id
    # Mistral requires an assistant turn between tool and user
    assert msgs[4] == {"role": "assistant", "content": "Done."} and msgs[5]["role"] == "user"


def test_anthropic_sendable_drops_unsigned_thinking_and_fixes_system_placement():
    items = [
        {"role": "user", "content": [{"type": "text", "text": "hello"}]},
        {"role": "assistant", "content": [
            {"type": "thinking", "thinking": "cut off mid-thought"},   # missing signature!
            {"type": "text", "text": ""},                              # empty text!
        ]},
        {"role": "system", "content": "[harness] status"},             # followed by user -> must become user on wire
        {"role": "user", "content": [{"type": "text", "text": "next"}]},
    ]
    agent = _dummy_agent("claude-opus-5-5", "https://api.anthropic.com", items=items)
    params = providers.Anthropic().params(agent)
    roles = [m["role"] for m in params["messages"]]
    assert roles == ["user", "user", "user"]


@pytest.mark.parametrize("effort", ["low", "medium", "high", "xhigh", "max"])
@pytest.mark.parametrize("model", ["gpt-5.6-sol", "gpt-6-astra", "gw-gpt-6-astra"])
def test_responses_preserves_the_selected_effort(effort, model):
    body = providers.Responses().body(_dummy_agent(model, effort=effort), False)
    assert body["reasoning"]["effort"] == effort


@pytest.mark.parametrize("effort", ["low", "medium", "high", "xhigh", "max"])
@pytest.mark.parametrize("model", ["claude-opus-5-5", "claude-sonnet-5-5", "claude-fable-5-2",
                                   "gw-claude-opus-5-5"])
def test_anthropic_preserves_the_selected_effort(effort, model):
    params = providers.Anthropic().params(_dummy_agent(model, effort=effort))
    assert params["output_config"]["effort"] == effort


@pytest.mark.parametrize("effort", ["low", "medium", "high", "xhigh", "max"])
@pytest.mark.parametrize("host, model", [
    ("https://openrouter.ai/api/v1", "anthropic/claude-opus-5-5"),
    ("https://api.deepseek.com/v1", "deepseek-v4-pro"),
    ("https://api.moonshot.ai/v1", "kimi-k3.1-pro"),
    ("https://api.z.ai/api/paas/v4", "glm-5.3"),
    ("https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen3.8-max"),
    ("https://api.mistral.ai/v1", "mistral-large-4"),
    ("https://api.mistral.ai/v1", "mistral-medium-3"),
    ("https://api.groq.com/openai/v1", "gpt-oss-120b"),
    ("https://generativelanguage.googleapis.com/v1beta/openai", "gemini-4-carbon"),
    ("https://generativelanguage.googleapis.com/v1beta/openai", "gemini-4-neon"),
    ("https://gateway.invalid/v1", "gpt-6-astra"),
    ("https://gateway.invalid/v1", "gemini-3-pro"),
])
def test_chat_preserves_the_selected_effort(effort, host, model):
    body = providers.Chat().body(_dummy_agent(model, host, effort=effort))
    sent = body["reasoning"]["effort"] if "openrouter.ai" in host else body["reasoning_effort"]
    assert sent == effort


def test_chat_request_extra_remains_an_explicit_override():
    agent = _dummy_agent("qwen3.8-max", "https://dashscope.aliyuncs.com/compatible-mode/v1", effort="high")
    agent.cfg["request_extra"] = {"reasoning_effort": "low"}
    assert providers.Chat().body(agent)["reasoning_effort"] == "low"


@pytest.mark.parametrize("effort", ["none", "off", "low", "high", "max"])
def test_mistral_hosted_deepseek_uses_the_host_protocol(effort):
    agent = _dummy_agent("deepseek-v4-1-flash-1017", "https://api.mistral.ai/v1", effort=effort)
    body = providers.Chat().body(agent)
    assert "thinking" not in body
    assert body["reasoning_effort"] == ("none" if effort == "off" else effort)
    agent.cfg["request_extra"] = {"reasoning_effort": "high"}
    assert providers.Chat().body(agent)["reasoning_effort"] == "high"


@pytest.mark.parametrize("effort", ["none", "low", "high"])
def test_deepseek_native_and_gateway_effort_protocols_are_unchanged(effort):
    model = "deepseek-v4-1-flash-1017"
    for base in ("https://api.deepseek.com/v1", "https://gateway.example/v1"):
        body = providers.Chat().body(_dummy_agent(model, base, effort=effort))
        assert body["thinking"] == {"type": "disabled" if effort == "none" else "enabled"}
        assert body.get("reasoning_effort") == (None if effort == "none" else effort)
    body = providers.Chat().body(_dummy_agent(model, "https://openrouter.ai/api/v1", effort=effort))
    assert body["reasoning"] == {"effort": effort}
    assert "thinking" not in body and "reasoning_effort" not in body


def test_malformed_sse_null_indices_custom_session_id_utc_retry_after_and_key_strip(monkeypatch):
    from fake_providers import FakeChat
    # 1. Responses read_stream handles non-dict JSON and null output_index
    resp_lines = [
        b"data: null\n\n",
        b"data: [1, 2, 3]\n\n",
        b'data: {"type":"response.output_item.done","output_index":null,"item":{"type":"message","role":"assistant","content":[{"type":"output_text","text":null},{"type":"output_text","text":"ok"}]}}\n\n',
        b'data: {"type":"response.completed","response":{"id":"r1","status":"completed"}}\n\n',
    ]
    out = providers.read_stream(io.BytesIO(b"".join(resp_lines)))
    assert out["status"] == "completed" and providers._text(out["output"][0]["content"]) == "ok"

    # 2. Chat read_stream handles non-dict chunks, null text, null tool index, and O(N) reasoning_details
    agent = _dummy_agent("deepseek-v4-pro", "https://openrouter.ai/api/v1")
    chat_lines = [
        b"data: null\n\n",
        b'data: {"choices":[{"delta":{"content":[{"type":"text","text":null},{"type":"text","text":"hi"}],"reasoning_details":[{"index":0,"type":"reasoning.text","text":"a"},{"index":0,"type":"reasoning.text","text":"b"}],"tool_calls":[{"index":null,"id":"c1","function":{"name":"bash","arguments":"{\\"command\\":"}},{"index":0,"function":{"arguments":"\\"pwd\\"}"}}]}}]}\n\n',
        b'data: {"choices":[{"delta":{},"finish_reason":"tool_calls"}]}\n\n',
        b"data: [DONE]\n\n",
    ]
    chat_out = providers.Chat().read_stream(io.BytesIO(b"".join(chat_lines)), agent)
    assert chat_out["output"]["content"] == "hi"
    assert chat_out["output"]["reasoning_details"] == [{"index": 0, "type": "reasoning.text", "text": "ab"}]
    assert chat_out["output"]["tool_calls"][0]["function"] == {"name": "bash", "arguments": '{"command":"pwd"}'}

    # 3. Chat.send accepts non-UUID custom session_id without ValueError
    srv = FakeChat([{"content": "ok"}])
    try:
        a = _dummy_agent("gpt-5", srv.url + "/v1")
        a.meta = {"session_id": "custom-session-42"}
        a.user_agent = "umivo/test"
        a.sending = lambda *args: None
        a._response_started = False
        a._resp = None
        reply = providers.Chat().send(a, "sk-test", "api_key")
        assert reply["output"]["content"] == "ok"
        assert srv.headers[0]["x-session-id"] == "custom-session-42"
    finally:
        srv.close()

    # 4. Naive HTTP-date in Retry-After is interpreted in UTC, and api_key strips whitespace
    import datetime as dt
    future = dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=120)
    naive_http_date = future.strftime("%a, %d %b %Y %H:%M:%S")
    secs = providers._retry_after({"Retry-After": naive_http_date})
    assert secs is not None and 90.0 <= secs <= 130.0
    monkeypatch.setenv("UMIVO_TRIM_TEST_KEY", "  sk-trimmed \n")
    assert providers.api_key("UMIVO_TRIM_TEST_KEY") == "sk-trimmed"
