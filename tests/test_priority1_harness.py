"""Tests for Priority 1 harness upgrades:
1. Programmatic MCP bridge (`umivo.mcp_bridge`) + HTTP keep-alive connection reuse in `mcp.Http`.
2. Compaction archive pointer + deterministic modified-files tracking + rolling metadata stripping.
3. Soft non-blocking doom-loop detector (`_DoomLoopTracker` + `run_turn` journal).
4. Cache-safe batch observation masking (`compaction.mask_observations` + `Agent.mask_old_observations`).
"""
from __future__ import annotations

import json
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from fakes import FakeResponses, call, load_runtime, make_session, say
from umivo import cli, mcp_bridge, sandbox
from umivo.runtime import compaction as c, providers


@pytest.fixture
def isolated_mcp_home(tmp_path, monkeypatch):
    monkeypatch.setenv("UMIVO_HOME", str(tmp_path))
    monkeypatch.delenv("UMIVO_SESSION", raising=False)
    monkeypatch.delenv(sandbox.BRIDGE_ENV, raising=False)
    monkeypatch.delenv(sandbox.TOKEN_ENV, raising=False)
    yield tmp_path
    mcp_bridge.close_all()


def _start_keepalive_mcp_server():
    """HTTP/1.1 keep-alive MCP server counting TCP connections and JSON-RPC requests."""
    state = {"tcp_conns": 0, "requests": [], "sid": "ka-session-1"}

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def setup(self):
            state["tcp_conns"] += 1
            super().setup()

        def reply(self, status, body=b"", extra=None):
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if body:
                self.wfile.write(body)

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            msg = json.loads(self.rfile.read(length))
            state["requests"].append((msg.get("method"), self.headers.get("Mcp-Session-Id")))
            if msg.get("method") == "initialize":
                self.reply(200, json.dumps({
                    "jsonrpc": "2.0", "id": msg["id"],
                    "result": {"protocolVersion": "2025-06-18", "capabilities": {}},
                }).encode(), extra={"Mcp-Session-Id": state["sid"]})
                return
            if "id" not in msg:
                self.reply(202)
                return
            if msg["method"] == "tools/list":
                self.reply(200, json.dumps({
                    "jsonrpc": "2.0", "id": msg["id"],
                    "result": {"tools": [
                        {"name": "echo", "description": "Echo input", "inputSchema": {"type": "object"}},
                        {"name": "fail", "description": "Always isError", "inputSchema": {"type": "object"}},
                    ]},
                }).encode())
                return
            params = msg.get("params") or {}
            tool = params.get("name")
            args = params.get("arguments") or {}
            if tool == "fail":
                self.reply(200, json.dumps({
                    "jsonrpc": "2.0", "id": msg["id"],
                    "result": {"isError": True, "content": [{"type": "text", "text": "bad input"}]},
                }).encode())
                return
            self.reply(200, json.dumps({
                "jsonrpc": "2.0", "id": msg["id"],
                "result": {"content": [{"type": "text", "text": f"ok:{args.get('v', '')}"}]},
            }).encode())

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, state


# ----------------------------------------------------------------------------------------------------------------- #
# 1. Programmatic MCP Bridge + HTTP Keep-Alive
# ----------------------------------------------------------------------------------------------------------------- #
def test_mcp_bridge_reuses_single_keepalive_connection_and_supports_proxy_and_batch(isolated_mcp_home):
    httpd, state = _start_keepalive_mcp_server()
    try:
        url = f"http://127.0.0.1:{httpd.server_address[1]}/mcp"
        assert cli.main(["mcp", "add", "demo", "--url", url]) == 0
        assert mcp_bridge.servers() == ["demo"]

        # 5 calls through pooled `mcp_bridge.call` reuse 1 TCP connection & 1 initialize handshake.
        outputs = [mcp_bridge.call("demo", "echo", {"v": i}) for i in range(5)]
        assert outputs == [f"ok:{i}" for i in range(5)]
        assert state["tcp_conns"] == 1
        assert [m for m, _ in state["requests"]] == [
            "initialize", "notifications/initialized",
            "tools/call", "tools/call", "tools/call", "tools/call", "tools/call",
        ]

        # `isError=True` raises McpError by default, returns raw dict when raw=True.
        with pytest.raises(mcp_bridge.McpError, match="bad input"):
            mcp_bridge.call("demo", "fail", {})
        raw = mcp_bridge.call("demo", "fail", {}, raw=True)
        assert raw["isError"] is True

        # Context manager proxy + attribute shortcut (`proxy.echo(v=...)`) + schema lookup.
        with mcp_bridge.connect("demo") as demo:
            listed = demo.tools()
            assert [t["name"] for t in listed] == ["echo", "fail"]
            schema = demo.tools("echo")
            assert schema["name"] == "echo"
            assert demo.echo(v="attr") == "ok:attr"

        # Parallel `call_many` preserves order and reuses cached Mcp-Session-Id (no new initialize).
        init_before = sum(1 for m, _ in state["requests"] if m == "initialize")
        batch_out = mcp_bridge.call_many("demo", [("echo", {"v": f"b{i}"}) for i in range(6)], max_workers=3)
        assert batch_out == [f"ok:b{i}" for i in range(6)]
        init_after = sum(1 for m, _ in state["requests"] if m == "initialize")
        assert init_after == init_before
    finally:
        mcp_bridge.close_all()
        httpd.shutdown()
        httpd.server_close()


def test_mcp_bridge_routes_through_sandbox_bridge_when_env_set(isolated_mcp_home, monkeypatch):
    httpd, _ = _start_keepalive_mcp_server()
    try:
        url = f"http://127.0.0.1:{httpd.server_address[1]}/mcp"
        bridge = sandbox.McpBridge(servers_loader=lambda: {"demo": {"url": url}})
        bridge.start()
        try:
            monkeypatch.setenv(sandbox.BRIDGE_ENV, bridge.endpoint)
            monkeypatch.setenv(sandbox.TOKEN_ENV, bridge.token)
            assert mcp_bridge.servers() == ["demo"]
            assert [t["name"] for t in mcp_bridge.tools("demo")] == ["echo", "fail"]
            assert mcp_bridge.call("demo", "echo", {"v": "sandboxed"}) == "ok:sandboxed"
            with mcp_bridge.connect("demo") as demo:
                assert demo.echo(v="via-proxy") == "ok:via-proxy"
            assert mcp_bridge.call_many("demo", [("echo", {"v": 1}), ("echo", {"v": 2})]) == ["ok:1", "ok:2"]
        finally:
            bridge.close()
    finally:
        httpd.shutdown()
        httpd.server_close()


# ----------------------------------------------------------------------------------------------------------------- #
# 2. Compaction Archive Pointer + Deterministic Modified Files + Rolling Metadata Stripping
# ----------------------------------------------------------------------------------------------------------------- #
def test_compaction_injects_archive_and_verified_git_files_and_strips_metadata_on_rolling(tmp_path):
    work = tmp_path / "repo"
    work.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=work, check=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=work, check=True)
    subprocess.run(["git", "config", "user.name", "T"], cwd=work, check=True)
    (work / "app.py").write_text("print(1)\n", encoding="utf-8")
    subprocess.run(["git", "add", "app.py"], cwd=work, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=work, check=True)
    (work / "app.py").write_text("print(2)\n", encoding="utf-8")
    (work / "new_file.txt").write_text("hello\n", encoding="utf-8")

    srv = FakeResponses([[say("summary-1")], [say("summary-2")]])
    try:
        h = make_session(tmp_path / "sess", srv.url, workdir=str(work),
                         compaction={"enabled": True, "threshold_tokens": 1000, "keep_recent_tokens": 200})
        mod = load_runtime(h)
        a = mod.Agent(h)
        a.load_config()
        a.provider = mod._providers.get(providers.RESPONSES)
        a.credentials = lambda force_refresh=False: ("test-key", "api_key")
        a.load_prompt()
        a.items = [
            {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "old " + "x" * 10000}]},
            say("old progress " + "y" * 4000),
            {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "recent " + "z" * 1200}]},
        ]
        a.save_transcript()

        assert a.compact_context() is True
        # Summarizer prompt received deterministic workspace files.
        first_prompt = json.dumps(srv.requests[0]["input"])
        assert "<workspace-files>" in first_prompt
        assert "M app.py" in first_prompt and "A new_file.txt" in first_prompt
        # Compacted summary carries archive path and verified files inside PREFIX..SUFFIX.
        archives = sorted(a.out_dir.glob("compaction-*.json"))
        assert len(archives) == 1
        s1 = c.text(a.items[0]["content"])
        assert s1.startswith(c.PREFIX + "summary-1")
        assert "## Compaction Metadata" in s1
        assert str(archives[0]) in s1
        assert "M app.py" in s1 and "A new_file.txt" in s1
        assert s1.endswith(c.SUFFIX)

        # Rolling compaction keeps items[0] verbatim on the wire for Cache-Safe Fork KV-cache hits,
        # while FORMAT instructs the summarizer not to repeat the old metadata footer and strip_metadata
        # removes any echoed footer before appending the new single Compaction Metadata block.
        a.items.extend([
            say("more work " + "w" * 10000),
            {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "newest"}]},
        ])
        a.save_transcript()
        assert a.compact_context() is True
        second_prompt = json.dumps(srv.requests[1]["input"])
        assert "summary-1" in second_prompt
        s2 = c.text(a.items[0]["content"])
        archives_after = sorted(a.out_dir.glob("compaction-*.json"))
        assert len(archives_after) == 2
        new_archive = next(p for p in archives_after if p != archives[0])
        assert s2.count("## Compaction Metadata") == 1
        assert str(archives[0]) not in s2
        assert str(new_archive) in s2
    finally:
        srv.close()


# ----------------------------------------------------------------------------------------------------------------- #
# 3. Soft Non-Blocking Doom-Loop Nudge
# ----------------------------------------------------------------------------------------------------------------- #
def test_doom_loop_tracker_logs_only_on_3rd_repeat_and_resets_after_success(tmp_path):
    srv = FakeResponses([
        [call("bash", 1, command="python3 -c 'import sys; sys.stderr.write(\"missing pkg foo_xyz\\n\"); sys.exit(1)'")],
        [call("bash", 2, command="python3 -c 'import sys; sys.stderr.write(\"missing pkg foo_xyz\\n\"); sys.exit(1)'")],
        [call("bash", 3, command="python3 -c 'import sys; sys.stderr.write(\"missing pkg foo_xyz\\n\"); sys.exit(1)'")],
        [say("switched approach")],
    ])
    try:
        h = make_session(tmp_path / "doom", srv.url, compaction={"enabled": False})
        mod = load_runtime(h)
        a = mod.Agent(h)
        a.load_config()
        a.provider = mod._providers.get(providers.RESPONSES)
        a.credentials = lambda force_refresh=False: ("test-key", "api_key")
        a.load_prompt()
        a.items = [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "test loop"}]}]
        a.save_transcript()

        status, reply = a.run_turn(interactive=True)
        assert (status, reply) == ("replied", "switched approach")
        # Repetitions remain visible to the operator without steering the model.
        assert len(srv.requests) == 4
        assert "Repeated tool failure detected" not in json.dumps(srv.requests)
        records = [json.loads(line) for line in (a.log_dir / "journal.jsonl").read_text().splitlines()]
        events = [r for r in records if r.get("kind") == "tool_repetition"]
        assert len(events) == 1 and events[0]["repeats"] == 3 and events[0]["tool"] == "bash"

        # Direct unit check: 2 successes reset the tracker.
        tracker = mod._DoomLoopTracker(3)
        for _ in range(2):
            assert tracker.observe("bash", {"command": "false"}, "err detail here 1234567890\n[exit 1, 0.1s]") is None
        assert tracker.observe("bash", {"command": "echo ok"}, "ok\n[exit 0, 0.1s]") is None
        assert tracker.observe("bash", {"command": "echo ok2"}, "ok\n[exit 0, 0.1s]") is None
        assert tracker.observe("bash", {"command": "false"}, "err detail here 1234567890\n[exit 1, 0.1s]") is None
    finally:
        srv.close()


# ----------------------------------------------------------------------------------------------------------------- #
# 4. Cache-Safe Observation Masking
# ----------------------------------------------------------------------------------------------------------------- #
@pytest.mark.parametrize("provider", [providers.RESPONSES, providers.CHAT, providers.ANTHROPIC])
def test_mask_observations_handles_all_providers_and_preserves_recent_tail(provider):
    items = [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "do work"}]}]
    for i in range(1, 10):
        items.append(call("bash", i, command=f"cmd {i}"))
        items.append({
            "type": "function_call_output",
            "call_id": f"call_bash_{i}",
            "output": f"HEADER_{i}\n" + ("X" * 9000) + f"\nTAIL_{i}\n[exit 0, 0.2s]",
        })
    native = providers.convert(items, providers.RESPONSES, provider)
    saved_paths: list[str] = []

    def resolver(call_id, idx, raw_text):
        p = f"/tmp/out-{call_id or idx}.txt"
        saved_paths.append(p)
        return p

    masked, count, saved = c.mask_observations(
        native, keep_recent_results=6, keep_recent_tokens=100, min_chars=4000, min_reclaim_chars=16000,
        resolve_path=resolver,
    )
    assert count == 3
    assert saved > 20000
    assert len(saved_paths) == 3
    # Original list was not mutated in place.
    assert c.OBS_MASK_MARKER not in json.dumps(native)
    dumped = json.dumps(masked)
    assert c.OBS_MASK_MARKER in dumped
    # First 3 old results masked with head/tail/path preserved; last 6 results untouched!
    for i in range(1, 4):
        assert f"HEADER_{i}" in dumped and f"TAIL_{i}" in dumped and f"/tmp/out-call_bash_{i}.txt" in dumped
    assert ("X" * 9000) in dumped  # recent 6 untouched
    # Idempotent on second run.
    masked2, count2, saved2 = c.mask_observations(
        masked, keep_recent_results=6, keep_recent_tokens=100, min_chars=4000, min_reclaim_chars=16000,
    )
    assert count2 == 0 and saved2 == 0 and masked2 == masked


def test_agent_observation_masking_only_fires_on_expired_cache_or_pressure(tmp_path):
    h = make_session(tmp_path / "obs", "http://127.0.0.1:1", observation_masking=True, model="deepseek-v4.1-flash-1214",
                     context_window=200_000, compaction={"enabled": True, "threshold_tokens": 100_000})
    mod = load_runtime(h)
    a = mod.Agent(h)
    a.load_config()
    a.provider = mod._providers.get(providers.RESPONSES)
    a.load_prompt()
    a.items = [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "analyze logs"}]}]
    for i in range(1, 10):
        a.items.append(call("bash", i, command=f"cat log{i}.txt"))
        a.items.append({
            "type": "function_call_output",
            "call_id": f"call_bash_{i}",
            "output": f"LOG_{i}_START\n" + ("L" * 10000) + f"\nLOG_{i}_END\n[exit 0, 0.1s]",
        })
    a.save_transcript()

    # Warm cache + low context (~23% of 100k limit): MUST NOT touch prefix!
    a.meta["last_cache_warm_at"] = time.time() - 30.0
    assert a.mask_old_observations() is False
    assert c.OBS_MASK_MARKER not in json.dumps(a.items)

    # Cache TTL expired (>300s on DeepSeek): fires batch observation masking and writes spillover files!
    a.meta["last_cache_warm_at"] = time.time() - 600.0
    assert a.mask_old_observations() is True
    dumped = json.dumps(a.items)
    assert c.OBS_MASK_MARKER in dumped
    spilled = sorted(a.out_dir.glob("obs-*.txt"))
    assert len(spilled) == 3
    assert "LOG_1_START" in spilled[0].read_text(encoding="utf-8")
    records = [json.loads(line) for line in (a.log_dir / "journal.jsonl").read_text().splitlines()]
    ev = next(r for r in records if r.get("kind") == "observation_mask")
    assert ev["reason"] == "cache_expired" and ev["masked"] == 3 and ev["chars_saved"] > 20000


def test_agent_observation_masking_skips_cold_ttl_on_strict_prefix_with_encrypted_reasoning(tmp_path):
    h = make_session(tmp_path / "strict", "http://127.0.0.1:1", observation_masking=True, model="gpt-6.3-astra",
                     context_window=272_000, compaction={"enabled": True, "threshold_tokens": 200_000})
    mod = load_runtime(h)
    a = mod.Agent(h)
    a.load_config()
    a.provider = mod._providers.get(providers.RESPONSES)
    a.load_prompt()
    a.items = [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "strict test"}]}]
    for i in range(1, 10):
        a.items.append(call("bash", i, command=f"cat f{i}"))
        a.items.append({"type": "function_call_output", "call_id": f"call_bash_{i}", "output": "D" * 10000})
    a.items.append({"type": "reasoning", "summary": [], "encrypted_content": "opaque-encrypted-blob"})
    a.save_transcript()

    # Even after >30m idle or under pressure on GPT-6.3, NEVER mutate prefix while encrypted reasoning exists.
    a.meta["last_cache_warm_at"] = time.time() - 3600.0
    assert a.mask_old_observations() is False

    a.cfg["compaction"]["threshold_tokens"] = 25_000
    assert a.mask_old_observations() is False
    assert c.OBS_MASK_MARKER not in json.dumps(a.items)

    # Once encrypted reasoning is absent (e.g. after strip_reasoning or plain session), expired-TTL masking works.
    a.items = [it for it in a.items if it.get("type") != "reasoning"]
    assert a.mask_old_observations() is True
    assert c.OBS_MASK_MARKER in json.dumps(a.items)
