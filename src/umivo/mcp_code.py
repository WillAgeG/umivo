"""JavaScript Code Mode for the bash-accessible MCP CLI. All calls use the existing bridge."""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import mcp, mcp_bridge
from .runtime.browser_tool import _playwright_node_executable

MAX_CALLS = 32
MAX_MESSAGE = 1024 * 1024

# The worker inherits the bash sandbox. The VM separates the JS API from the
# transport, not a security boundary. Only JSON strings cross the context.
_WORKER = r"""
const vm = require('node:vm');
const lines = require('node:readline').createInterface({input: process.stdin});
const send = line => process.stdout.write(line + '\n');
function setup(send) {
  let seq = 0;
  const pending = new Map();
  function request(op, server, tool, args) {
    return new Promise((resolve, reject) => {
      const id = ++seq;
      const line = JSON.stringify({id, op, server, tool, args});
      pending.set(id, {resolve, reject});
      send(line);
    });
  }
  globalThis.servers = () => request('servers');
  globalThis.tools = (server, tool) => request('tools', server, tool);
  globalThis.call = (server, tool, args = {}) => request('call', server, tool, args);
  function reply(line) {
    const {id, value, error} = JSON.parse(line);
    const p = pending.get(id);
    pending.delete(id);
    if (error !== undefined) p.reject(new Error(error));
    else p.resolve(value);
  }
  return {reply, outstanding: () => pending.size};
}
const context = vm.createContext(Object.create(null), {codeGeneration: {strings:false, wasm:false}});
const {reply, outstanding} = vm.runInContext('(' + setup.toString() + ')', context)(send);
let started = false;
function fail(e) {
  send(JSON.stringify({error: String(e).slice(0,2000)}));
  lines.close();
}
lines.on('line', async line => {
  try {
    if (started) return reply(line);
    started = true;
    const script = JSON.parse(line);
    const value = await vm.runInContext('(async () => {\n' + script + '\n})()', context);
    if (outstanding()) throw Error('Await all MCP operations before returning');
    if (value === undefined) throw Error('Use return to provide a result');
    send(JSON.stringify({result: value}));
    lines.close();
  } catch(e) { fail(e); }
});
process.on('unhandledRejection', fail);
"""


def _dispatch(msg, timeout):
    op, server, tool = msg.get("op"), msg.get("server"), msg.get("tool")
    if op == "servers":
        return mcp_bridge.servers(timeout=timeout)
    if not isinstance(server, str) or not server or (tool is not None and not isinstance(tool, str)):
        raise ValueError("expected server and tool names")
    if op == "tools":
        return mcp_bridge.tools(server, tool, timeout=timeout)
    if op != "call" or not tool or not isinstance(msg.get("args"), dict):
        raise ValueError("expected call(server, tool, argumentsObject)")
    result = mcp_bridge.call(server, tool, msg["args"], raw=True, timeout=timeout)
    if result.get("isError"):
        raise mcp.McpError(mcp.result_text(result) or "MCP tool failed")
    if result.get("structuredContent") is not None:
        return result["structuredContent"]
    text = mcp.result_text(result)
    try:
        return json.loads(text)
    except ValueError:
        return text


def run(script: str, timeout: float = 60):
    if not 0 < timeout <= 600 or not script.strip() or len(script) > 65536:
        raise ValueError("expected 1–65536 characters and timeout in (0, 600] seconds")
    node, electron = _playwright_node_executable()
    if not node:
        raise RuntimeError("Node.js is unavailable. Use Python umivo.mcp_bridge.")
    env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR") if k in os.environ}
    if electron:
        env["ELECTRON_RUN_AS_NODE"] = "1"
    deadline = time.monotonic() + timeout
    with subprocess.Popen(
        [node, "--max-old-space-size=96", "-e", _WORKER],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=env,
    ) as proc:
        lock = threading.Lock()
        stopped = threading.Event()
        queues = {}
        workers = []

        def stop():
            stopped.set()
            proc.kill()

        def dispatch(msg):
            if stopped.is_set():
                return
            try:
                reply = json.dumps(
                    dict(id=msg["id"], value=_dispatch(msg, max(0.01, deadline - time.monotonic()))), allow_nan=False
                ).encode()
                if len(reply) > MAX_MESSAGE * 8:
                    raise ValueError("MCP reply exceeds 8 MiB")
            except Exception as exc:
                reply = json.dumps(dict(id=msg["id"], error=str(exc)[:2000])).encode()
            with lock:
                if not stopped.is_set():
                    try:
                        proc.stdin.write(reply + b"\n")
                        proc.stdin.flush()
                    except OSError:
                        stop()

        timer = threading.Timer(timeout, stop)
        timer.daemon = True
        timer.start()
        try:
            proc.stdin.write(json.dumps(script).encode() + b"\n")
            proc.stdin.flush()
            for count in range(MAX_CALLS + 1):
                line = proc.stdout.readline(MAX_MESSAGE + 1)
                if stopped.is_set():
                    raise TimeoutError("MCP code timed out or worker stopped")
                if not line:
                    raise RuntimeError("JS worker exited without a result")
                if len(line) > MAX_MESSAGE:
                    raise ValueError("JS message exceeds 1 MiB")
                msg = json.loads(line)
                if "error" in msg:
                    raise ValueError(msg["error"])
                if "result" in msg:
                    return msg["result"]
                if count == MAX_CALLS:
                    raise ValueError("MCP code exceeded 32 operations")
                # One FIFO per connection. Independent servers can run in parallel.
                server = msg.get("server")
                if server is not None and not isinstance(server, str):
                    raise ValueError("expected a server name")
                if server not in queues:
                    if len(workers) < 4:
                        workers.append(ThreadPoolExecutor(max_workers=1))
                    queues[server] = workers[len(queues) % len(workers)]
                queues[server].submit(dispatch, msg)
        finally:
            timer.cancel()
            stop()
            for pool in workers:
                pool.shutdown(wait=True, cancel_futures=True)
