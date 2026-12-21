"""Local regressions for the four live workflows. No model or image API needed."""
from __future__ import annotations

import copy
import json
import threading
from pathlib import Path

import pytest

from fakes import FakeResponses, call, make_session, say, transcript
from umivo.runtime import agent as runtime, keepalive, providers

FLASH = "deepseek-v4.1-flash-1214"


@pytest.fixture
def flash(tmp_path, monkeypatch):
    monkeypatch.setenv("UMIVO_API_KEY", "local-test")
    h = make_session(tmp_path, "https://umivo.pro/v1", model=FLASH, auth="api_key", api_key_env="UMIVO_API_KEY",
                     reasoning_effort="low", browser=False)
    ag = runtime.Agent(h)
    ag.start()
    ag.items = [ag.provider.user([{"type": "input_text", "text": "Build an app"}])]
    ag.log_to_stderr = False
    yield ag
    ag.close()


def test_flash_recovers_into_same_model_without_replaying_or_mutating_history(flash, monkeypatch):
    flash.items.extend([call("bash", 1, command="pwd"), flash.provider.tool_result("call_bash_1", "here")])
    before = copy.deepcopy(flash.items)
    seen = []

    def post(ag, url, headers, body, read_stream):
        seen.append((url, body))
        if len(seen) == 1:
            ag._on_stream("response.reasoning_summary_text.delta", {"delta": "x" * runtime.FLASH_REASONING_CHARS})
            ag._on_stream("response.reasoning_summary_text.delta", {"delta": "x"})
            pytest.fail("unbounded reasoning")
        if len(seen) == 2:
            assert ag.agent is flash
            assert body["messages"][-1] == {"role": "tool", "content": "here", "tool_call_id": "call_bash_1"}
            return {"choices": [{"finish_reason": "tool_calls", "message": {"role": "assistant", "tool_calls": [
                {"id": "id2", "type": "function", "function": {"name": "bash", "arguments": '{"command":"ls"}'}}
            ]}}], "usage": {"prompt_tokens": 4000, "prompt_cache_hit_tokens": 3840, "completion_tokens": 50}}
        return {"status": "completed", "output": [say("ok")]}

    monkeypatch.setattr(providers, "_post", post)
    response = flash.call_model()
    assert len(seen) == 2
    assert [url.split("/v1/")[1] for url, _ in seen] == ["responses", "chat/completions"]
    assert {body["model"] for _, body in seen} == {FLASH}
    assert seen[0][1]["prompt_cache_key"] == seen[1][1]["prompt_cache_key"]
    assert seen[1][1]["thinking"] == {"type": "disabled"}
    assert seen[1][1]["max_tokens"] == seen[0][1]["max_output_tokens"] == 32768
    assert response["usage"]["input_tokens_details"]["cached_tokens"] == 3840
    assert flash.provider.digest(response)[1] == [{"call_id": "id2", "name": "bash", "arguments": '{"command":"ls"}'}]
    assert flash.items == before and not flash._summary
    assert flash.cfg["reasoning_effort"] == "low"
    flash.call_model()
    assert seen[2][0].endswith("/responses")
    assert seen[2][1]["input"] == seen[0][1]["input"]


def test_none_uses_native_disable_for_request_and_cache_ping(flash, monkeypatch):
    flash.cfg.update(reasoning_effort="none", max_output_tokens=14000, parallel_tool_calls=False)
    ping_url, _, ping = keepalive.build_ping_request(flash)
    assert ping_url.endswith("/chat/completions")
    assert ping["max_tokens"] == 1

    def post(ag, url, headers, body, read_stream):
        assert url == ping_url
        assert body["max_tokens"] == 14000
        assert body["parallel_tool_calls"] is False
        assert body["thinking"] == ping["thinking"] == {"type": "disabled"}
        assert body["messages"] == ping["messages"]
        return {"choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "ok"}}]}

    monkeypatch.setattr(providers, "_post", post)
    assert flash.provider.digest(flash.call_model())[2] == "ok"


def test_slow_stream_failure_does_not_repeat_the_same_request(flash, monkeypatch):
    seen = []

    def post(ag, url, headers, body, read_stream):
        seen.append(url.split("/v1/")[1])
        raise runtime.StreamFailure("service_unavailable", '{"error":{"code":"service_unavailable"}}')

    monkeypatch.setattr(runtime, "FLASH_SLOW_FAILURE_S", 0)
    monkeypatch.setattr(providers, "_post", post)
    monkeypatch.setattr(flash, "_sleep", lambda _: None)
    flash.cfg["stream_max_retries"] = 5
    with pytest.raises(runtime.ModelError):
        flash.call_model()
    assert seen == ["responses", "chat/completions"]


def test_summary_and_duplicate_raw_reasoning_only_count_once(flash, monkeypatch):
    def send(ag, token, kind):
        for event in ("response.reasoning_summary_text.delta", "response.reasoning_text.delta"):
            ag._on_stream(event, {"delta": "x" * runtime.FLASH_REASONING_CHARS})
        return {"status": "completed", "output": [say("ok")]}

    monkeypatch.setattr(flash.provider, "send", send)
    assert flash.provider.digest(flash.call_model())[2] == "ok"


@pytest.mark.parametrize("changes", [
    {"model": "gemini-4-neon"}, {"reasoning_effort": "medium"}, {"api_base": "https://example.org/v1"},
    {"request_extra": {"text": {"verbosity": "low"}}}, {"stream_max_retries": 0},
])
def test_flash_guard_respects_route_effort_and_custom_settings(flash, monkeypatch, changes):
    flash.cfg.update(changes)

    def send(ag, token, kind):
        ag._on_stream("response.reasoning_text.delta", {"delta": "a" * 100000})
        return {"status": "completed", "output": [say("ok")]}

    monkeypatch.setattr(flash.provider, "send", send)
    assert flash.provider.digest(flash.call_model())[2] == "ok"


@pytest.mark.parametrize("event", ["response.function_call_arguments.delta", "response.output_text.delta"])
def test_flash_guard_never_cuts_written_code_or_text(flash, monkeypatch, event):
    def send(ag, token, kind):
        ag._on_stream(event, {"delta": "x" * 120000})
        ag._on_stream("response.reasoning_text.delta", {"delta": "y" * 50000})
        return {"status": "completed", "output": [say("ok")]}

    monkeypatch.setattr(flash.provider, "send", send)
    assert flash.provider.digest(flash.call_model())[2] == "ok"


def test_mixed_image_search_overlap_keeps_order_and_stops_at_other_tools(tmp_path, monkeypatch):
    sync = threading.Barrier(2, timeout=3)
    srv = FakeResponses([[
        call("web_search", 1, query="one", description="search"),
        call("generate_image", 2, prompt="cover", description="cover"),
        call("bash", 3, command="echo ready", description="ready"),
        call("web_search", 4, query="two", description="next"),
    ], [say("done")]])
    try:
        h = make_session(tmp_path, srv.url, web_search=True, image_generation=True)
        ag = runtime.Agent(h)
        order = []

        def search(args, *, set_abort):
            if args["query"] == "one":
                sync.wait()
            order.append(args["query"])
            return args["query"], {"tool": "web_search", "ok": True}

        def cover(args, *, set_abort):
            sync.wait()
            order.append("cover")
            return "cover", {"tool": "generate_image", "ok": True}

        monkeypatch.setattr(ag, "_run_web_search_core", search)
        monkeypatch.setattr(ag, "_run_generate_image_core", cover)
        monkeypatch.setattr(ag, "tool_bash", lambda *_: order.append("bash") or "ready")
        assert ag.run() == 0
        assert order[2:] == ["bash", "two"]
        assert [i["output"] for i in transcript(h) if i["type"] == "function_call_output"] == [
            "one", "cover", "ready", "two"]
    finally:
        srv.close()


def test_batch_preserves_both_viewports_and_reports_partial_failure(flash):
    first, last = b"\x89PNG\r\n\x1a\n1", b"\x89PNG\r\n\x1a\n2"
    shots = [("desktop.png", first), ("mobile.png", last)]

    class Browser:
        def execute(self, *_a, **_kw):
            return dict(text="partial", action="batch", batch_error="Step 3 failed",
                        screenshots=shots, screenshot_bytes=last, screenshot_rel="mobile.png")

        def close(self):
            pass

    flash._browser = Browser()
    assert flash.tool_browser({"action": "batch"}, 1) == ("partial", shots)
    result = json.loads((flash.log_dir / "journal.jsonl").read_text().splitlines()[-1])
    assert result["ok"] is False and result["error"] == "Step 3 failed"


def test_profiler_counts_parallel_time_once_and_weights_cache(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[1] / "scripts" / "benchmark"))
    from profile_run import cache_pct, union_seconds

    assert union_seconds([(1, 21), (1, 40), (41, 42)]) == 40
    assert cache_pct([{"input": 100, "cached": 0}, {"input": 900, "cached": 800}]) == 80
    assert cache_pct([{"input": 1000, "cached": None}]) is None


def test_mcp_daemon_fails_fast_instead_of_waiting_for_socket(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from umivo import mcp
    monkeypatch.setattr(mcp, "_socket_path", lambda *_: tmp_path / "test.sock")
    monkeypatch.setattr(mcp.subprocess, "Popen", lambda *a, **kw: SimpleNamespace(poll=lambda: 1))
    monkeypatch.setattr(mcp.time, "sleep", lambda _: pytest.fail("waited for an exited process"))
    with pytest.raises(mcp.McpError, match="exit 1"):
        mcp.PersistentClient("test", {"command": "missing"})._ensure()


def test_source_path_keeps_existing_entries_and_is_not_duplicated():
    from umivo.runtime import osutil
    import os
    env = {"PYTHONPATH": "project-deps"}
    osutil.add_source_checkout(env)
    osutil.add_source_checkout(env)
    assert env["PYTHONPATH"].split(os.pathsep) == [str(Path(__file__).parents[1] / "src"), "project-deps"]
