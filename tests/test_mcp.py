"""MCP servers reached from the command line, over both transports, against fake servers."""
from __future__ import annotations

import io
import json
import socket
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from umivo import cli, mcp, session

STDIO_SERVER = r'''
import json, os, sys

def send(message):
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()

print("starting up", file=sys.stderr)
for line in sys.stdin:
    m = json.loads(line)
    method, params = m.get("method"), m.get("params") or {}
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": m["id"], "result": {"protocolVersion": params["protocolVersion"],
              "capabilities": {"tools": {}}, "serverInfo": {"name": "fake", "version": "1"}}})
    elif method == "tools/list":
        if not params.get("cursor"):
            send({"jsonrpc": "2.0", "id": m["id"], "result": {"nextCursor": "page-2", "tools": [
                {"name": "echo", "description": "Say it back.\nSecond line.", "inputSchema": {
                    "type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}}]}})
        else:
            send({"jsonrpc": "2.0", "id": m["id"], "result": {"tools": [
                {"name": "fail", "description": "Always fails."}]}})
    elif method == "tools/call":
        send({"jsonrpc": "2.0", "method": "notifications/message", "params": {"level": "info", "data": "working"}})
        send({"jsonrpc": "2.0", "id": "srv-1", "method": "roots/list"})          # the server asks something itself
        answer = json.loads(sys.stdin.readline())
        args = params.get("arguments") or {}
        if params["name"] == "echo":
            text = f"{args.get('text')} | roots: {answer['error']['code']} | token: {os.environ.get('FAKE_TOKEN')}"
            send({"jsonrpc": "2.0", "id": m["id"], "result": {"content": [{"type": "text", "text": text}]}})
        elif params["name"] == "fail":
            send({"jsonrpc": "2.0", "id": m["id"], "result": {"isError": True, "content": [
                {"type": "text", "text": "it broke"}]}})
        else:
            send({"jsonrpc": "2.0", "id": m["id"], "error": {
                "code": -32602, "message": "Unknown tool: " + params["name"]}})
'''


@pytest.fixture()
def stdio_server(tmp_path, monkeypatch, capsys):
    script = tmp_path / "fake_mcp.py"
    script.write_text(STDIO_SERVER)
    monkeypatch.setenv("MY_SECRET", "secret-1")
    assert cli.main(["mcp", "add", "files", "--env", "FAKE_TOKEN=${MY_SECRET}", "--", sys.executable, str(script)]) == 0
    capsys.readouterr()
    return script


def test_persistent_after_separator_warns_but_preserves_server_flags(capsys):
    assert cli.main(["mcp", "add", "db", "--", "server", "--persistent"]) == 0
    assert "umivo mcp add db --persistent -- COMMAND" in capsys.readouterr().err
    assert session.load_settings()["mcp_servers"]["db"] == {"command": "server", "args": ["--persistent"]}
    assert cli.main(["mcp", "add", "db", "--persistent", "--", "server"]) == 0
    assert "Warning" not in capsys.readouterr().err
    assert session.load_settings()["mcp_servers"]["db"]["persistent"] is True


def test_a_server_is_added_listed_and_removed_in_config_json(stdio_server, capsys):
    spec = session.load_settings()["mcp_servers"]["files"]
    assert spec == {"command": sys.executable, "args": [str(stdio_server)], "env": {"FAKE_TOKEN": "${MY_SECRET}"}}
    assert cli.main(["mcp"]) == 0 and f"files  {sys.executable} {stdio_server}" in capsys.readouterr().out
    assert cli.main(["mcp", "add", "both", "--url", "http://x", "--", "cmd"]) == 2
    assert cli.main(["mcp", "add", "bad name", "--url", "http://x"]) == 2
    assert cli.main(["mcp", "remove", "files"]) == 0 and session.load_settings()["mcp_servers"] == {}
    assert cli.main(["mcp", "tools", "files"]) == 2 and "No MCP server is called 'files'" in capsys.readouterr().err


def test_tools_are_listed_and_called_over_standard_input_and_output(stdio_server, capsys, monkeypatch):
    assert cli.main(["mcp", "tools", "files"]) == 0
    assert capsys.readouterr().out == "echo  Say it back.\nfail  Always fails.\n"        # both pages
    assert cli.main(["mcp", "tools", "files", "echo"]) == 0
    out = capsys.readouterr().out
    assert "Second line." in out and '"required": [\n  "text"\n ]' in out
    assert cli.main(["mcp", "tools", "files", "nope"]) == 1 and "it has: echo, fail" in capsys.readouterr().err

    assert cli.main(["mcp", "call", "files", "echo", '{"text": "hi"}']) == 0
    # the server's notification is passed over, its own request is declined, its environment has the expanded value
    assert capsys.readouterr().out == "hi | roots: -32601 | token: secret-1\n"
    monkeypatch.setattr(sys, "stdin", io.StringIO('{"text": "from stdin"}'))
    assert cli.main(["mcp", "call", "files", "echo", "-"]) == 0 and "from stdin |" in capsys.readouterr().out
    assert cli.main(["mcp", "call", "files", "fail"]) == 1 and capsys.readouterr().out == "it broke\n"
    assert cli.main(["mcp", "call", "files", "nope"]) == 1 and "files: Unknown tool: nope" in capsys.readouterr().err
    assert cli.main(["mcp", "call", "files", "echo", "[1]"]) == 2
    assert cli.main(["mcp", "call", "files", "echo", "{not json"]) == 2


def test_a_server_that_does_not_start_or_dies_says_why(tmp_path, capsys):
    assert cli.main(["mcp", "add", "gone", "--", str(tmp_path / "no-such-command")]) == 0
    assert cli.main(["mcp", "tools", "gone"]) == 1 and "gone: could not start" in capsys.readouterr().err
    script = tmp_path / "dies.py"
    script.write_text("import sys\nprint('missing API key', file=sys.stderr)\nsys.exit(3)\n")
    assert cli.main(["mcp", "add", "dies", "--", sys.executable, str(script)]) == 0
    assert cli.main(["mcp", "tools", "dies"]) == 1
    err = capsys.readouterr().err
    assert "dies: the server stopped" in err and "missing API key" in err


def test_check_says_which_servers_answer_and_fails_if_one_does_not(stdio_server, tmp_path, capsys):
    assert cli.main(["mcp", "check"]) == 0
    assert capsys.readouterr().out.startswith("  ✓ files  2 tools  ")            # both pages are counted
    assert cli.main(["mcp", "add", "gone", "--", str(tmp_path / "no-such-command")]) == 0
    capsys.readouterr()
    assert cli.main(["mcp", "check"]) == 1
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith("  ✓ files  2 tools  ") and lines[0].endswith(" s")
    assert lines[1].startswith("  ✗ gone   could not start")
    assert cli.main(["mcp", "check", "files"]) == 0 and "gone" not in capsys.readouterr().out
    assert cli.main(["mcp", "check", "nope"]) == 2
    assert "No MCP server is called 'nope'; there are: files, gone." in capsys.readouterr().err


def test_check_reports_a_socket_timeout_on_its_line_instead_of_a_traceback(stdio_server, monkeypatch, capsys):
    def times_out(*args, **kwargs):
        raise TimeoutError("timed out")                 # what a persistent server's proxy socket raises
    monkeypatch.setattr(mcp, "open_client", times_out)
    assert cli.main(["mcp", "check", "--timeout", "1"]) == 1
    assert capsys.readouterr().out == "  ✗ files  timed out\n"


def test_check_without_servers_says_how_to_add_one(capsys):
    assert cli.main(["mcp", "check"]) == 0 and "No MCP servers. Add one" in capsys.readouterr().out


def test_doctor_counts_servers_without_reaching_them(stdio_server, monkeypatch, capsys):
    monkeypatch.setattr(mcp, "open_client", lambda *a, **k: pytest.fail("doctor reached an MCP server"))
    cli.main(["doctor"])
    assert "mcp              1 server configured (`umivo mcp check` reaches them)" in capsys.readouterr().out


def test_tools_are_listed_and_called_over_http_with_json_and_event_stream_answers(capsys, monkeypatch):
    seen: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def answer(self, status, body=b"", kind="application/json", extra=None):
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            m = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append({"method": m.get("method"), "auth": self.headers.get("Authorization"),
                         "session": self.headers.get("Mcp-Session-Id"),
                         "version": self.headers.get("MCP-Protocol-Version")})
            if self.headers.get("Authorization") != "Bearer tok-9":
                self.answer(401, b'{"error": "no"}')
            elif m["method"] == "initialize":
                self.answer(200, json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": {
                    "protocolVersion": "2025-03-26", "capabilities": {}}}).encode(), extra={"Mcp-Session-Id": "s-1"})
            elif "id" not in m:
                self.answer(202)
            elif m["method"] == "tools/list":
                self.answer(200, json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": {"tools": [
                    {"name": "search", "description": "Search the docs."}]}}).encode())
            else:
                events = [{"jsonrpc": "2.0", "method": "notifications/progress", "params": {"progress": 1}},
                          {"jsonrpc": "2.0", "id": m["id"], "result": {"content": [
                              {"type": "text", "text": "found: " + m["params"]["arguments"]["q"]}]}}]
                body = "".join(f"event: message\ndata: {json.dumps(e)}\n\n" for e in events).encode()
                self.answer(200, body, "text/event-stream")

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{httpd.server_address[1]}/mcp"
        assert cli.main(["mcp", "add", "docs", "--url", url, "--header", "Authorization=Bearer ${DOCS_TOKEN}"]) == 0
        assert cli.main(["mcp", "tools", "docs"]) == 1
        assert "docs: the server answered HTTP 401" in capsys.readouterr().err
        monkeypatch.setenv("DOCS_TOKEN", "tok-9")                 # read at each call, never stored
        assert cli.main(["mcp", "tools", "docs"]) == 0 and capsys.readouterr().out == "search  Search the docs.\n"
        assert cli.main(["mcp", "call", "docs", "search", '{"q": "sandbox"}']) == 0
        assert capsys.readouterr().out == "found: sandbox\n"
    finally:
        httpd.shutdown()
        httpd.server_close()
    assert "tok-9" not in json.dumps(session.load_settings())
    last = seen[-1]
    assert last["method"] == "tools/call" and last["session"] == "s-1" and last["version"] == "2025-03-26"


def test_a_tool_s_image_is_saved_and_its_path_is_what_the_model_gets(tmp_path):
    png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
    text = mcp.result_text({"content": [{"type": "text", "text": "a chart"},
                                        {"type": "image", "data": png, "mimeType": "image/png"}]}, save_dir=tmp_path)
    assert text == f"a chart\n[image (image/png) saved to {tmp_path / 'image-2.png'}]"
    assert (tmp_path / "image-2.png").read_bytes().startswith(b"\x89PNG")
    assert mcp.result_text({"content": [], "structuredContent": {"n": 1}}) == '{\n "n": 1\n}'


def test_a_session_is_told_the_servers_names_and_how_bash_reaches_them(tmp_path):
    assert "<mcp_servers>" not in session.context_block(tmp_path)             # none set up: nothing is added
    session.save_setting("mcp_servers", {"files": {"command": "x"}, "docs": {"url": "http://y"}, "broken": {}})
    block = session.context_block(tmp_path)
    assert "<mcp_servers>" in block and "\n- files\n- docs\n</mcp_servers>" in block and "broken" not in block
    assert f"`{session.own_command()} mcp call <server> <tool> '<JSON arguments>'`" in block
    assert "<mcp_servers>" in session.context_block(tmp_path, project=False)  # the person's own, whatever the folder


def test_the_model_reaches_a_server_with_a_command(stdio_server, tmp_path):
    from fakes import FakeResponses, call, say
    from umivo import control
    work = tmp_path / "work"
    work.mkdir()
    command = session.own_command() + """ mcp call files echo '{"text": "from the model"}'"""
    srv = FakeResponses([[call("bash", 1, command=command)], [say("Called it.")]])
    try:
        session.save_setting("api_base", srv.url)
        session.set_trust(work, True)
        d = session.create(work, interactive=True)
        ctl = control.Controller(d, work)
        assert ctl.send("use the echo tool") == "started"
        ctl.worker.join(60)
    finally:
        srv.close()
    first_user = next(i for i in srv.requests[0]["input"] if i.get("role") == "user")
    first = first_user["content"][0]["text"]
    assert "<mcp_servers>" in first and "\n- files\n" in first
    assert [t["name"] for t in srv.requests[0]["tools"]] == ["bash"]          # no tool was added
    output = next(i["output"] for i in srv.requests[1]["input"] if i.get("type") == "function_call_output")
    assert output.startswith("from the model | roots: -32601 | token: secret-1\n[exit 0")


def test_mcp_command_targets_this_install_without_relying_on_path(tmp_path, monkeypatch):
    from umivo.runtime import osutil

    binary = str(tmp_path / "Folder with spaces" / "launcher")
    monkeypatch.setattr(sys, "executable", binary)
    for windows in (False, True):
        monkeypatch.setattr(osutil, "IS_WINDOWS", windows)
        expected = ("& " if windows else "") + osutil.quote_shell_arg(binary)
        monkeypatch.setattr(sys, "frozen", False, raising=False)
        assert session.own_command() == expected + " -m umivo"
        monkeypatch.setattr(sys, "frozen", True)
        assert session.own_command() == expected


def test_a_second_persistent_daemon_does_not_replace_an_owned_socket(tmp_path, monkeypatch):
    from umivo.runtime import osutil

    if not hasattr(socket, "AF_UNIX"):
        pytest.skip("Unix sockets required")
    path = tmp_path / "owned.sock"
    path.touch()
    monkeypatch.setattr(mcp, "_socket_path", lambda *_: path)
    with osutil.file_lock(path.with_suffix(".lock")):
        assert mcp.serve_daemon("test", {"command": "does-not-exist"}) == 0
        assert path.exists()


def test_persistent_daemon_releases_its_endpoint_before_closing_after_idle_eof(tmp_path, monkeypatch):
    if not hasattr(socket, "AF_UNIX"):
        pytest.skip("Unix sockets required")
    from umivo.runtime import osutil

    path = tmp_path / "idle.sock"
    # pytest's absolute tmp_path can exceed the Unix socket limit on macOS.
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(mcp, "_socket_path", lambda *_: Path(path.name))
    seen = []

    class ClosedClient:
        def __init__(self, *args):
            self.transport = self

        def __enter__(self):
            assert path.exists()
            return self

        def alive(self):
            return False  # stdout has already closed; the process itself has not exited yet

        def __exit__(self, *exc):
            with osutil.file_lock(path.with_suffix(".lock"), blocking=False):
                seen.append(not path.exists())

    monkeypatch.setattr(mcp, "Client", ClosedClient)
    assert mcp.serve_daemon("idle", {"command": "unused"}) == 0
    assert seen == [True]


def test_persistent_server_timeout_and_closed_stdout_report_mcp_error(tmp_path, capsys):
    if not hasattr(socket, "AF_UNIX"):
        pytest.skip("Unix sockets required")

    slow = tmp_path / "slow_mcp.py"
    slow.write_text(
        "import json, sys, time\n"
        "for line in sys.stdin:\n"
        "    m = json.loads(line)\n"
        "    if m.get('method') == 'initialize':\n"
        "        print(json.dumps({'jsonrpc': '2.0', 'id': m['id'],"
        " 'result': {'protocolVersion': '2025-06-18'}}), flush=True)\n"
        "    elif m.get('method') == 'tools/list':\n"
        "        print(json.dumps({'jsonrpc': '2.0', 'id': m['id'],"
        " 'result': {'tools': [{'name': 'wait'}]}}), flush=True)\n"
        "    elif m.get('method') == 'tools/call':\n"
        "        time.sleep(5)\n"
        "        print(json.dumps({'jsonrpc': '2.0', 'id': m['id'],"
        " 'result': {'content': [{'type': 'text', 'text': 'done'}]}}), flush=True)\n"
    )
    closes = tmp_path / "closes_mcp.py"
    closes.write_text(
        "import json, os, sys, time\n"
        "n = 0\n"
        "for line in sys.stdin:\n"
        "    m = json.loads(line)\n"
        "    if m.get('method') == 'initialize':\n"
        "        print(json.dumps({'jsonrpc': '2.0', 'id': m['id'],"
        " 'result': {'protocolVersion': '2025-06-18'}}), flush=True)\n"
        "    elif m.get('method') == 'tools/list':\n"
        "        n += 1\n"
        "        if n == 1:\n"
        "            print(json.dumps({'jsonrpc': '2.0', 'id': m['id'],"
        " 'result': {'tools': [{'name': 'echo'}]}}), flush=True)\n"
        "        else:\n"
        "            os.close(1)\n"
        "            time.sleep(15)\n"
    )
    assert cli.main(["mcp", "add", "slow", "--persistent", "--", sys.executable, str(slow)]) == 0
    assert cli.main(["mcp", "add", "closes", "--persistent", "--", sys.executable, str(closes)]) == 0
    capsys.readouterr()
    known = session.load_settings()["mcp_servers"]
    socks = [mcp._socket_path("slow", known["slow"]), mcp._socket_path("closes", known["closes"])]
    try:
        assert cli.main(["mcp", "tools", "slow", "--timeout", "5"]) == 0
        assert "wait" in capsys.readouterr().out
        assert cli.main(["mcp", "call", "slow", "wait", "--timeout", "0.5"]) == 1
        assert "slow: no answer from the server in 0.5 seconds" in capsys.readouterr().err
        assert mcp._sock_call(socks[0], {"op": "ping"}, timeout=1.0) == {"ok": True}
        assert mcp._sock_call(socks[0], {"op": "ping", "timeout": True}, timeout=1.0) == {"ok": True}

        assert cli.main(["mcp", "tools", "closes", "--timeout", "5"]) == 0
        assert "echo" in capsys.readouterr().out
        assert cli.main(["mcp", "tools", "closes", "--timeout", "2"]) == 1
        assert "closes: the server closed its output before replying" in capsys.readouterr().err
        # The next request starts a fresh server; a broken session is not kept alive by ping.
        assert cli.main(["mcp", "tools", "closes", "--timeout", "5"]) == 0
        assert "echo" in capsys.readouterr().out
    finally:
        for sock in socks:
            if sock.exists():
                try:
                    mcp._sock_call(sock, {"op": "stop"}, timeout=2.0)
                except (OSError, mcp.McpError):
                    pass


def test_sock_call_wraps_socket_and_decode_errors_as_mcp_error():
    if not hasattr(socket, "AF_UNIX"):
        pytest.skip("Unix sockets required")

    short_tmp = "/tmp" if Path("/tmp").is_dir() else None
    with tempfile.TemporaryDirectory(prefix="fh", dir=short_tmp) as raw_dir:
        sock_dir = Path(raw_dir)
        missing = sock_dir / "missing.sock"
        with pytest.raises(mcp.McpError):
            mcp._sock_call(missing, {"op": "ping"}, timeout=0.5)
        for bad_timeout in (0, -1.0, float("nan"), float("inf"), True, False):
            with pytest.raises(mcp.McpError, match="positive finite"):
                mcp._sock_call(missing, {"op": "ping"}, timeout=bad_timeout)

        for idx, reply_bytes, pattern in (
            (0, b"", "closed without answering"),
            (1, b"not-json\n", "invalid reply"),
            (2, b"[]\n", "invalid reply"),
        ):
            bad_sock = sock_dir / f"bad-{idx}.sock"
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as srv:
                srv.bind(str(bad_sock))
                srv.listen(1)

                def reply_once(server=srv, payload=reply_bytes):
                    conn, _ = server.accept()
                    with conn:
                        while conn.recv(1024):
                            pass
                        if payload:
                            conn.sendall(payload)

                t = threading.Thread(target=reply_once, daemon=True)
                t.start()
                try:
                    with pytest.raises(mcp.McpError, match=pattern):
                        mcp._sock_call(bad_sock, {"op": "ping"}, timeout=1.0)
                finally:
                    t.join(2)


def test_an_http_answer_cut_short_is_reported_as_an_mcp_error():
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            body = b'{"jsonrpc": "2.0", "id": 1, "result": {}}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body) + 10))      # the answer is cut short
            self.end_headers()
            self.wfile.write(body)
            self.close_connection = True

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        client = mcp.Client("short", {"url": f"http://127.0.0.1:{httpd.server_address[1]}/mcp"}, timeout=5)
        with pytest.raises(mcp.McpError, match="could not read the answer"):
            client.request("initialize")
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_http_session_and_tools_cache_skips_handshake_and_recovers_on_expiry(capsys):
    state = {"active_sid": "s-1", "next_id": 1}
    seen: list[tuple[str | None, str | None]] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def reply(self, status, body=b"", extra=None):
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            m = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            sid = self.headers.get("Mcp-Session-Id")
            seen.append((m.get("method"), sid))
            if m.get("method") == "initialize":
                new_sid = f"s-{state['next_id']}"
                state["active_sid"] = new_sid
                state["next_id"] += 1
                self.reply(200, json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": {
                    "protocolVersion": "2025-06-18", "capabilities": {}}}).encode(), extra={"Mcp-Session-Id": new_sid})
                return
            if sid != state["active_sid"]:
                self.reply(404, b'{"error":"session expired"}')
                return
            if "id" not in m:
                self.reply(202)
            elif m["method"] == "tools/list":
                self.reply(200, json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": {"tools": [
                    {"name": "search", "description": "Search docs.", "inputSchema": {"type": "object"}}]}}).encode())
            else:
                q = (m.get("params") or {}).get("arguments", {}).get("q", "")
                self.reply(200, json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": {
                    "content": [{"type": "text", "text": f"found:{q}:{sid}"}]}}).encode())

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{httpd.server_address[1]}/mcp"
        assert cli.main(["mcp", "add", "figma", "--url", url]) == 0
        capsys.readouterr()

        # 1. Cold tools list: initialize + notifications/initialized + tools/list (3 requests)
        assert cli.main(["mcp", "tools", "figma"]) == 0
        assert "search  Search docs." in capsys.readouterr().out
        assert [m for m, _ in seen] == ["initialize", "notifications/initialized", "tools/list"]

        # 2. Schema lookup for a specific tool: served from 5m tools cache (0 network requests!)
        before = len(seen)
        assert cli.main(["mcp", "tools", "figma", "search"]) == 0
        assert "Input schema:" in capsys.readouterr().out
        assert len(seen) == before

        # 3. Tool call: resumes cached Mcp-Session-Id s-1 (1 request, skips handshake!)
        assert cli.main(["mcp", "call", "figma", "search", '{"q":"fast"}']) == 0
        assert capsys.readouterr().out == "found:fast:s-1\n"
        assert seen[before:] == [("tools/call", "s-1")]

        # 4. Server expires s-1 -> 404 -> transparent re-handshake (s-2) and retry succeeds!
        state["active_sid"] = "expired"
        before_exp = len(seen)
        assert cli.main(["mcp", "call", "figma", "search", '{"q":"recovered"}']) == 0
        assert capsys.readouterr().out == "found:recovered:s-2\n"
        assert seen[before_exp:] == [
            ("tools/call", "s-1"),
            ("initialize", None),
            ("notifications/initialized", "s-2"),
            ("tools/call", "s-2"),
        ]

        # 5. `mcp check` always bypasses cache and hits live server
        before_chk = len(seen)
        assert cli.main(["mcp", "check", "figma"]) == 0
        assert "✓ figma" in capsys.readouterr().out
        assert len(seen) > before_chk

        # 6. `mcp remove` cleans up cached HTTP state
        cache_path = mcp._http_cache_path("figma", {"url": url})
        assert cache_path.is_file()
        assert cli.main(["mcp", "remove", "figma"]) == 0
        assert not cache_path.exists()
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_windows_mcp_note_and_invalid_json_stdin_hint(stdio_server, tmp_path, monkeypatch, capsys):
    from umivo.runtime import osutil

    monkeypatch.setattr(osutil, "IS_WINDOWS", True)
    monkeypatch.setattr(osutil, "enable_windows_console", lambda: None)
    monkeypatch.setattr(session, "git_root", lambda _cwd: None)
    block = mcp.note(["figma"], "& 'C:\\Umivo\\python.exe' -m umivo mcp")
    assert "| & 'C:\\Umivo\\python.exe' -m umivo mcp call <server> <tool> -" in block
    assert "PowerShell" in block

    assert cli.main(["mcp", "call", "files", "echo", "{text:unquoted}"]) == 2
    err = capsys.readouterr().err
    assert "On Windows PowerShell, pipe JSON on stdin instead" in err

    env_text = session.environment(tmp_path)
    assert "$env:UMIVO_PYTHON" in env_text and sys.executable in env_text
