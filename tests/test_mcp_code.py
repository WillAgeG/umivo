import io
import json
import sys
import threading
import time
from pathlib import Path

import pytest

from umivo import cli, mcp_bridge, mcp_code, sandbox, session

pytestmark = pytest.mark.skipif(not mcp_code._playwright_node_executable()[0], reason="Code Mode requires Node")


@pytest.fixture(autouse=True)
def close_pool():
    yield
    mcp_bridge.close_all()


def test_code_cli_stdio_join_and_discovery(tmp_path, monkeypatch, capsys):
    fixture = Path(__file__).resolve().parents[1] / "scripts/benchmark/mode_fixture.py"
    trace = tmp_path / "log"
    session.save_setting(
        "mcp_servers",
        {name: {"command": sys.executable, "args": [str(fixture), name, str(trace)]} for name in ("orders", "prices")},
    )
    script = """
    const [a,b] = await servers();
    const [orders, prices] = await Promise.all([a,b].map(async name =>
        call(name, (await tools(name))[0].name)));
    return orders.reduce((acc, row) => acc + row.units * prices[row.sku].price, 0)
    """
    monkeypatch.setattr(sys, "stdin", io.StringIO(script))
    assert cli.main(["mcp", "code", "-"]) == 0
    assert json.loads(capsys.readouterr().out) == sum((1 + i * 13 % 17) * (37 + (i % 7) * 19) for i in range(100))
    assert sorted(trace.read_text().splitlines()) == ["list_orders", "list_prices"]


def test_bridge_and_errors(monkeypatch, capsys):
    monkeypatch.setenv(sandbox.BRIDGE_ENV, "endpoint")
    monkeypatch.setenv(sandbox.TOKEN_ENV, "token")

    def bridge(endpoint, token, payload, timeout):
        assert (endpoint, token) == ("endpoint", "token")
        assert payload["server"] == "crm"
        if payload["tool"] == "error":
            return {"result": {"isError": True, "content": [{"type": "text", "text": "broken"}]}}
        return {
            "result": {
                "structuredContent": {"value": payload["arguments"]["value"]},
                "content": [{"type": "text", "text": "ignored"}],
            }
        }

    monkeypatch.setattr(mcp_bridge, "_bridged_call", bridge)
    assert cli.main(["mcp", "code", 'return (await call("crm","ok",{value:42})).value']) == 0
    assert capsys.readouterr().out.strip() == "42"
    assert cli.main(["mcp", "code", 'return await call("crm","error")']) == 1
    assert "broken" in capsys.readouterr().err


def test_parallel_across_servers_fifo_within_one(monkeypatch):
    barrier = threading.Barrier(2)
    events = []

    def call(server, tool, args, **kwargs):
        if tool == "first":
            barrier.wait(timeout=2)
            time.sleep(0.02)
        events.append((server, tool))
        return {"content": [{"type": "text", "text": tool}]}

    monkeypatch.setattr(mcp_bridge, "call", call)
    assert mcp_code.run('return Promise.all([call("a","first"), call("a","next"),call("b","first")])') == [
        "first",
        "next",
        "first",
    ]
    assert events.index(("a", "first")) < events.index(("a", "next"))


def test_worker_limits(monkeypatch):
    monkeypatch.setattr(mcp_bridge, "servers", lambda **kwargs: [])
    assert mcp_code.run("return [typeof process,typeof require]") == ["undefined", "undefined"]
    with pytest.raises(TimeoutError):
        mcp_code.run("while(true){}", timeout=0.2)
    with pytest.raises(ValueError, match="32 operations"):
        mcp_code.run("for(let i=0;i<33;i++) await servers(); return 1")
    with pytest.raises(ValueError, match="return"):
        mcp_code.run("const x=1")
    with pytest.raises(ValueError, match="SyntaxError"):
        mcp_code.run("return }")


def test_http_session_reused_across_chain():
    from test_priority1_harness import _start_keepalive_mcp_server

    httpd, state = _start_keepalive_mcp_server()
    try:
        session.save_setting("mcp_servers", {"demo": {"url": f"http://127.0.0.1:{httpd.server_port}/mcp"}})
        result = mcp_code.run("""
        const v = await call("demo", "echo", {v: "first"});
        return await call("demo", "echo", {v})
        """)
        assert result == "ok:ok:first"
        assert state["tcp_conns"] == 1
        assert [m for m, _ in state["requests"]].count("initialize") == 1
    finally:
        mcp_bridge.close_all()
        httpd.shutdown()
        httpd.server_close()


def test_unawaited_calls_reported(monkeypatch):
    monkeypatch.setattr(mcp_bridge, "servers", lambda **kwargs: [])
    with pytest.raises(ValueError, match="Await all"):
        mcp_code.run("servers(); return true")
