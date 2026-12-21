"""One Chrome trial with an isolated chat. Use --local for offline measurements.
The short profile disables prewarming and uses a 25-second socket pool. The on and
off profiles use current network settings with auto-titles enabled and disabled.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[3]
SOURCE = REPO / "umivo/src"
TESTS_DIR = REPO / "umivo/tests"
sys.path.insert(0, str(TESTS_DIR))
sys.path.insert(0, str(SOURCE))

import test_web_e2e as e2e  # noqa: E402
from umivo import umivo_cloud  # noqa: E402

CHROME = e2e._find_chrome()


SERVER_RUNNER = r"""
import json, os, sys, threading, time
from pathlib import Path

src_path = sys.argv[1]
workdir = Path(sys.argv[2])
api_base = sys.argv[3]
provider = sys.argv[4]
model = sys.argv[5]
api_key_env = sys.argv[6]
effort = sys.argv[7]
sys.path.insert(0, src_path)

from umivo import server, session
from umivo.runtime import providers

from umivo.runtime.agent import Agent
import socket
if os.environ.get("BENCH_LOCAL_TLS_PORT"):
    lookup = socket.getaddrinfo
    def resolve(host, port, *args, **kwargs):
        if host == "gw.umivo.pro" and int(port) == 443:
            return lookup("127.0.0.1", int(os.environ["BENCH_LOCAL_TLS_PORT"]), *args, **kwargs)
        return lookup(host, port, *args, **kwargs)
    socket.getaddrinfo = resolve
if os.environ.get("BENCH_PROFILE") == "short":
    providers._PROVIDER_POOL_MAX_AGE_S = 25
    providers.prewarm_connection = lambda *a, **kw: False

# Associate attempts with the model call, not with socket acquisition order.
calls = []
local = threading.local()
original_call = Agent.call_model
original_acquire = providers._pool_acquire
original_post = providers._post

def spy_call(agent):
    thread = threading.current_thread().name
    role = {"umivo-turn": "turn", "umivo-title": "title"}.get(thread, "background")
    record = dict(role=role, model=agent.cfg["model"], effort=agent.cfg.get("reasoning_effort"), start=time.perf_counter(), attempts=[], sockets=[])
    calls.append(record)
    previous = getattr(local, "record", None)
    local.record = record
    try:
        result = original_call(agent)
        u = result.get("usage") or {}
        record.update(inp=u.get("input_tokens"), cached=providers.cache_read_tokens(u),
                      out=u.get("output_tokens"))
        return result
    except Exception as exc:
        record["error"] = type(exc).__name__
        raise
    finally:
        record["end"] = time.perf_counter()
        record["wall_end"] = time.time()
        local.record = previous

def spy_post(agent, url, headers, body, read_stream):
    rec = getattr(local, "record", None)
    if rec is not None:
        rec["attempts"].append(time.perf_counter())
        rec["wire_model"] = body.get("model")
        if rec["wire_model"] != model:
            raise ValueError("Wrong benchmark model")
        if api_key_env == "NONE":
            # Tag the offline mock only. Live provider headers stay untouched.
            headers = {**headers, "X-Test-Call": str(rec["start"])}
    return original_post(agent, url, headers, body, read_stream)

def spy_acquire(*args, **kw):
    conn, reused = original_acquire(*args, **kw)
    rec = getattr(local, "record", None)
    if rec is not None:
        rec["sockets"].append(reused)
    return conn, reused

providers._post = spy_post
providers._pool_acquire = spy_acquire
Agent.call_model = spy_call

settings = {
    "session_titles": "off" if os.getenv("BENCH_PROFILE") == "off" else "auto",
    "model": model,
    "provider": provider,
    "api_base": api_base,
    "auth": "api_key" if api_key_env != "NONE" else "none",
    "api_key_env": api_key_env if api_key_env != "NONE" else None,
    "reasoning_effort": effort,
    "progress_updates": False,
    "next_question": False,
    "compaction": {"enabled": False},
    "file_edit": False,
    "browser": False,
    "web_search": False,
    "image_generation": False,
}
session.write_settings(settings)
session.set_trust(workdir, True)

httpd, hub = server.make_server(workdir, 0)
addr = server.address(httpd, hub)
t = threading.Thread(target=httpd.serve_forever, daemon=True)
t.start()
print(json.dumps({"url": addr}), flush=True)

for line in sys.stdin:
    cmd = line.strip()
    if cmd == "stats":
        # A short pause may move the naming call behind the second answer.
        deadline = time.monotonic() + 90
        while session.auto_titles() and time.monotonic() < deadline:
            if any(c["role"] == "title" and "end" in c for c in calls):
                break
            if not any(c.busy or getattr(c, "titling", False)
                       or getattr(getattr(c, "idle_title", None), "pending", False)
                       for c in list(hub.controllers.values())):
                break
            time.sleep(0.1)
        print(json.dumps({"calls": calls}), flush=True)
    elif cmd == "quit":
        break
httpd.shutdown()
httpd.server_close()
"""

HOOK_JS = r"""(() => {
  if (window.__benchInstalled) return true;
  window.__benchInstalled = true;
  window.__bench = {};
  const origShow = window.show;
  window.show = function(ev) {
    const b = window.__bench;
    if (b && b.active && ev && typeof ev === 'object') {
      const t = performance.now();
      if (ev.type === 'text' && ev.delta) {
        if (b.firstSseText == null) b.firstSseText = t;
        b.lastSseText = t;
        b.sseChars = (b.sseChars || 0) + ev.delta.length;
      } else if (ev.type === 'block_end') {
        b.blockEndSse = t;
      } else if (ev.type === 'turn_end') {
        b.turnEndSse = t;
      }
    }
    return origShow.apply(this, arguments);
  };
  const logEl = document.querySelector('#log');
  const obs = new MutationObserver(() => {
    const b = window.__bench;
    if (!b || !b.active) return;
    const t = performance.now();
    const yous = logEl.querySelectorAll(':scope > .you');
    if (b.youVisible == null && yous.length > b.baseYous) {
      b.youVisible = t;
    }
    const says = logEl.querySelectorAll(':scope > .say');
    if (says.length > b.baseSays) {
      const node = says[says.length - 1];
      if (b.firstDomChar == null) {
        const txt = (node.textContent || '').replace(/Copy reply/g, '').trim();
        if (txt.length > 0) b.firstDomChar = t;
      }
      if (b.fullDom == null && node.querySelector(':scope > .copy-all')) {
        b.fullDom = t;
        b.domChars = (node.dataset.raw || node.textContent || '').length;
      }
    }
  });
  obs.observe(logEl, { childList: true, subtree: true, characterData: true });
  return true;
})()"""


class StreamingMockServer:
    """Deterministic local OpenAI Responses SSE mock emitting ~1000 chars over ~1.0s."""

    def __init__(self) -> None:
        self.arrivals: dict[str, float] = {}
        self.text = (
            "## Краткий разбор потоковой передачи\n\n"
            "1. **Keep-Alive соединение** переиспользует уже открытый TCP и TLS сокет между запросами, "
            "полностью убирая повторный сетевой хендшейк.\n"
            "2. **TLS 1.3 handshake** на холодном старте требует сетевых обменов до отправки первого байта POST, "
            "поэтому предварительный прогрев сокета напрямую сокращает время до первого токена.\n"
            "3. **Потоковый рендер по кадрам** выводит пришедшие чанки на ближайшем `requestAnimationFrame`, "
            "сохраняя плавность 60 fps без искусственной задержки печати.\n"
            "4. **Локальная подготовка контекста** больше не запускает `git rev-parse` семь раз подряд при создании "
            "нового чата, переиспользуя результат в рамках одной операции.\n"
            "5. **Прямой стриминг без буферизации** гарантирует, что прокси и шлюз отправляют каждый SSE-кадр "
            "клиенту сразу после генерации моделью.\n"
            "6. **Итог**: пользователь видит первый символ и полный ответ сразу по мере их реального поступления "
            "от модели, без лишних сотен миллисекунд ожидания в конце генерации."
        )
        assert 900 <= len(self.text) <= 1150, len(self.text)
        parent = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            disable_nagle_algorithm = True

            def log_message(self, *args: Any) -> None:
                pass

            def do_POST(self) -> None:
                received_at = time.perf_counter()
                call = self.headers.get("X-Test-Call")
                if call:
                    parent.arrivals.setdefault(call, received_at)
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "keep-alive")
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()

                def send_ev(ev: dict[str, Any]) -> None:
                    raw = f"data: {json.dumps(ev, ensure_ascii=False)}\n\n".encode(
                        "utf-8"
                    )
                    self.wfile.write(
                        f"{len(raw):x}\r\n".encode("ascii") + raw + b"\r\n"
                    )
                    self.wfile.flush()

                send_ev(
                    {
                        "type": "response.created",
                        "response": {"id": "resp_mock", "status": "in_progress"},
                    }
                )
                chunks = [
                    parent.text[i : i + 25] for i in range(0, len(parent.text), 25)
                ]
                interval = 1.0 / max(len(chunks) - 1, 1)
                for idx, ch in enumerate(chunks):
                    if idx:
                        time.sleep(interval)
                    send_ev({"type": "response.output_text.delta", "delta": ch})
                item = {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": parent.text}],
                }
                send_ev({"type": "response.output_item.done", "item": item})
                send_ev(
                    {
                        "type": "response.completed",
                        "response": {
                            "id": "resp_mock",
                            "status": "completed",
                            "output": [item],
                            "usage": {
                                "input_tokens": 120,
                                "output_tokens": 240,
                                "total_tokens": 360,
                            },
                        },
                    }
                )
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}/v1"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()


def make_git_workdir(base: Path) -> Path:
    wd = base / "repo"
    wd.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=wd, check=True)
    (wd / "AGENTS.md").write_text(
        "# Project\nKeep responses concise.\n", encoding="utf-8"
    )
    (wd / "README.md").write_text("demo\n", encoding="utf-8")
    return wd


def start_umivo_server(
    src_path: Path,
    home: Path,
    workdir: Path,
    api_base: str,
    provider: str,
    model: str,
    api_key_env: str,
    effort: str,
    extra_env: dict[str, str],
) -> tuple[subprocess.Popen[str], str]:
    env = dict(os.environ)
    env["UMIVO_HOME"] = str(home)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env.update(extra_env)
    proc = subprocess.Popen(
        [
            sys.executable,
            "-c",
            SERVER_RUNNER,
            str(src_path),
            str(workdir),
            api_base,
            provider,
            model,
            api_key_env,
            effort,
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        env=env,
    )
    assert proc.stdout is not None
    line = proc.stdout.readline()
    if not line:
        proc.wait(timeout=5)
        raise RuntimeError("Isolated benchmark server failed to start")
    info = json.loads(line)
    return proc, info["url"]


def stop_umivo_server(proc: subprocess.Popen[str]) -> dict[str, Any]:
    stats: dict[str, Any] = {}
    try:
        assert proc.stdin is not None and proc.stdout is not None
        proc.stdin.write("stats\n")
        proc.stdin.flush()
        line = proc.stdout.readline()
        if line:
            stats = json.loads(line)
        proc.stdin.write("quit\n")
        proc.stdin.flush()
        proc.wait(timeout=8)
    except Exception:
        proc.kill()
        proc.wait()
    return stats


def send_and_measure(
    page: e2e.CDPPage, prompt: str, timeout: float = 90.0
) -> dict[str, Any]:
    page.eval(HOOK_JS)
    page.eval(
        f"""(() => {{
          const inp = document.querySelector('#input');
          const logEl = document.querySelector('#log');
          window.__bench = {{
            active: true,
            baseYous: logEl.querySelectorAll(':scope > .you').length,
            baseSays: logEl.querySelectorAll(':scope > .say').length,
            sseChars: 0,
          }};
          inp.focus();
          inp.value = {json.dumps(prompt)};
          inp.dispatchEvent(new Event('input', {{ bubbles: true }}));
          return true;
        }})()"""
    )
    t_py_enter = time.perf_counter()
    page.eval("window.__bench.enter = performance.now()")
    page.call(
        "Input.dispatchKeyEvent",
        {
            "type": "keyDown",
            "key": "Enter",
            "code": "Enter",
            "windowsVirtualKeyCode": 13,
            "nativeVirtualKeyCode": 13,
        },
    )
    page.call(
        "Input.dispatchKeyEvent",
        {
            "type": "keyUp",
            "key": "Enter",
            "code": "Enter",
            "windowsVirtualKeyCode": 13,
            "nativeVirtualKeyCode": 13,
        },
    )
    page.wait_for(
        "window.__bench.fullDom != null && window.__bench.turnEndSse != null && !view.busy",
        timeout=timeout,
    )
    b = page.eval("window.__bench")
    enter = float(b["enter"])
    return {
        "t_py_enter": t_py_enter,
        "you_ms": round(float(b["youVisible"]) - enter, 2)
        if b.get("youVisible") is not None
        else None,
        "enter_to_first_sse_ms": round(float(b["firstSseText"]) - enter, 2)
        if b.get("firstSseText") is not None
        else None,
        "enter_to_first_dom_ms": round(float(b["firstDomChar"]) - enter, 2)
        if b.get("firstDomChar") is not None
        else None,
        "first_sse_to_dom_ms": round(
            float(b["firstDomChar"]) - float(b["firstSseText"]), 2
        )
        if b.get("firstDomChar") is not None and b.get("firstSseText") is not None
        else None,
        "enter_to_last_sse_ms": round(float(b["lastSseText"]) - enter, 2)
        if b.get("lastSseText") is not None
        else None,
        "enter_to_full_dom_ms": round(float(b["fullDom"]) - enter, 2)
        if b.get("fullDom") is not None
        else None,
        "tail_after_last_sse_ms": round(
            float(b["fullDom"]) - float(b["lastSseText"]), 2
        )
        if b.get("fullDom") is not None and b.get("lastSseText") is not None
        else None,
        "chars": int(b.get("domChars") or 0),
    }


PROMPTS = (
    "Без вызова инструментов. Напиши ровно 7 коротких нумерованных пунктов (~900 символов суммарно) "
    "о том, как работает HTTP keep-alive и TLS handshake.",
    "Без вызова инструментов. Теперь напиши ровно 7 коротких нумерованных пунктов (~900 символов суммарно) "
    "о том, как работает потоковая передача SSE в браузере.",
)
MODELS = {
    "ds": ("deepseek-v4.1-flash-1214", "openai-chat"),
    "gpt": ("gpt-6.3-astra", "openai-responses"),
    "mm": ("minimax-m4", "openai-responses"),
}


def trial(name, pause, profile, base, local_server=None):
    if not CHROME:
        raise RuntimeError("Chrome binary not found")
    model, provider = MODELS[name]
    home = base / "home"
    home.mkdir()
    env = {"BENCH_PROFILE": profile}
    if local_server:
        url_api, provider, key_name = local_server.url, "openai-responses", "NONE"
    else:
        url_api, key_name = "https://gw.umivo.pro/v1", "UMIVO_BENCH_KEY"
        env[key_name] = umivo_cloud.api_key()
        if not env[key_name]:
            raise RuntimeError("Missing Umivo credentials")
    proc, url = start_umivo_server(
        Path(os.environ.get("BENCH_SOURCE", SOURCE)),
        home,
        make_git_workdir(base),
        url_api,
        provider,
        model,
        key_name,
        "low",
        env,
    )
    page = None
    data = dict(name=name, profile=profile, pause=pause, started=time.time(), turns=[])
    try:
        page = e2e.CDPPage(CHROME)
        page.navigate(url)
        page.wait_for(
            "Boolean(view.overview) && document.querySelector('#log .welcome') !== null",
            timeout=20,
        )
        if not local_server:
            time.sleep(3)
        page.eval(
            'chooseNext("model", %s); chooseNext("reasoning_effort", "low"); true'
            % json.dumps(model)
        )
        previous_end = None
        for idx, prompt in enumerate(PROMPTS):
            turn = send_and_measure(page, prompt, timeout=150)
            if previous_end is not None:
                data["actual_pause"] = round(turn["t_py_enter"] - previous_end, 3)
            data["turns"].append(turn)
            previous_end = time.perf_counter()
            if not idx:
                time.sleep(pause)
        data["browser_errors"] = len(page.exceptions)
    except Exception as exc:
        data["error"] = type(exc).__name__
    finally:
        stats = stop_umivo_server(proc)
        if page:
            page.close()
    data["calls"] = stats.get("calls", [])
    tag_turns(data, local_server.arrivals if local_server else None)
    if any(
        c.get("wire_model") != model or "end" not in c or c.get("error")
        for c in data["calls"]
    ):
        data.setdefault("error", "incomplete or mismatched provider call")
    if sum(c["role"] == "title" for c in data["calls"]) != int(profile != "off"):
        data.setdefault("error", "unexpected number of title calls")
    return data


def tag_turns(data, arrivals=None):
    """Only foreground requests inside this Enter interval can describe the turn."""
    turns = data["turns"]
    for i, turn in enumerate(turns):
        start = turn["t_py_enter"]
        stop = turns[i + 1]["t_py_enter"] if i + 1 < len(turns) else float("inf")
        requests = [
            c
            for c in data["calls"]
            if c["role"] == "turn" and start <= c["start"] < stop
        ]
        if len(requests) != 1 or not requests[0]["attempts"]:
            data["error"] = "ambiguous model calls"
            continue
        rec = requests[0]
        rec["turn"] = i + 1
        if arrivals is not None:
            arrival = arrivals[str(rec["start"])]
            if not start <= arrival < stop:
                raise ValueError("Mock API request outside measured turn")
            turn["enter_to_api_ms"] = round(1000 * (arrival - start), 2)
        turn["enter_to_post_ms"] = round(1000 * (rec["attempts"][0] - start), 2)
        turn["reused"] = rec["sockets"][0] if rec["sockets"] else None
        if len(rec["attempts"]) > 1 or len(rec["sockets"]) > 1:
            turn["retried"] = True


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name", choices=MODELS)
    parser.add_argument("pause", type=float)
    parser.add_argument("profile", choices=("short", "on", "off"))
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--local", action="store_true", help="Offline streaming fixture")
    mode.add_argument(
        "--live", action="store_true", help="Send billable requests to Umivo"
    )
    args = parser.parse_args()
    name, pause, profile = args.name, args.pause, args.profile
    if not 0 <= pause <= 3600:
        parser.error("Pause must be between 0 and 3600 seconds")
    mock = StreamingMockServer() if args.local else None
    try:
        with tempfile.TemporaryDirectory() as d:
            result = trial(name, pause, profile, Path(d), mock)
            print(json.dumps(result), flush=True)
            if result.get("error"):
                sys.exit(1)
    finally:
        if mock:
            mock.close()
