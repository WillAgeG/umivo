"""Tests for the built-in Playwright `browser` tool (SSRF guard, agent vision loop, real browser)."""
from __future__ import annotations

import http.server
import json
import struct
import threading
import zlib

import pytest

from fake_providers import FakeChat
from fakes import make_session
from umivo import control, export
from umivo.runtime import agent as runtime
from umivo.runtime import browser_tool


def _tiny_png(width: int = 24, height: int = 16) -> bytes:
    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    raw = b"".join(b"\x00" + b"\x22\x66\xcc\xff" * width for _ in range(height))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


def test_validate_url_blocks_ssrf_and_metadata_in_cloud_mode(tmp_path, monkeypatch):
    workdir = tmp_path / "ws"
    workdir.mkdir()
    index_html = workdir / "index.html"
    index_html.write_text("<h1>Hello</h1>", encoding="utf-8")
    outside = tmp_path / "secret.txt"
    outside.write_text("secret", encoding="utf-8")

    # Workspace file is allowed; outside file:// is blocked.
    browser_tool.validate_url(index_html.as_uri(), workdir=workdir, cloud_mode=True)
    with pytest.raises(ValueError, match="outside workspace"):
        browser_tool.validate_url(outside.as_uri(), workdir=workdir, cloud_mode=True)

    # Cloud mode blocks outside tmp file even via _normalize_target_url, while local mode allows explicit open in tmp.
    tmp_html = tmp_path / "preview.html"
    tmp_html.write_text("<h1>TMP-PREVIEW</h1>", encoding="utf-8")
    assert browser_tool._normalize_target_url(str(tmp_html), workdir, cloud_mode=False) == tmp_html.as_uri()
    with pytest.raises(ValueError):
        browser_tool._normalize_target_url(str(tmp_html), workdir, cloud_mode=True)
    browser_tool.validate_url(tmp_html.as_uri(), workdir=workdir, cloud_mode=False, allowed_file=tmp_html)
    with pytest.raises(ValueError, match="outside workspace"):
        browser_tool.validate_url(tmp_html.as_uri(), workdir=workdir, cloud_mode=True, allowed_file=tmp_html)
    with pytest.raises(ValueError, match="outside workspace"):
        browser_tool.validate_url(outside.as_uri(), workdir=workdir, cloud_mode=False, allowed_file=tmp_html)

    # Cloud mode blocks loopback, private IPs, AWS IMDS, and Docker service names.
    for blocked in (
        "http://127.0.0.1:8000/",
        "http://localhost:8080/api/v1/health",
        "http://169.254.169.254/latest/meta-data/",
        "http://metadata.google.internal/computeMetadata/v1/",
        "http://10.0.0.5/",
        "http://172.18.0.2:5432/",
        "http://192.168.1.1/",
        "http://umivo-api:8080/v1/models",
        "http://new-api:3000/",
        "http://[::1]:8000/",
        "http://[::ffff:127.0.0.1]/",
        "chrome://settings",
        "javascript:alert(1)",
    ):
        with pytest.raises(ValueError):
            browser_tool.validate_url(blocked, workdir=workdir, cloud_mode=True)

    # Public host resolving to a global IP is allowed in cloud mode.
    monkeypatch.setattr(
        browser_tool.socket,
        "getaddrinfo",
        lambda host, port, type=0: [(2, 1, 6, "", ("93.184.216.34", port))],
    )
    browser_tool.validate_url("https://example.com/pricing", workdir=workdir, cloud_mode=True)

    # DNS rebinding to a private IP is blocked in cloud mode.
    monkeypatch.setattr(
        browser_tool.socket,
        "getaddrinfo",
        lambda host, port, type=0: [(2, 1, 6, "", ("172.17.0.3", port))],
    )
    with pytest.raises(ValueError, match="non-public"):
        browser_tool.validate_url("https://rebind.evil.test/", workdir=workdir, cloud_mode=True)

    # Local desktop/CLI mode allows localhost dev servers, but still blocks AWS IMDS and file escapes.
    browser_tool.validate_url("http://127.0.0.1:3000/", workdir=workdir, cloud_mode=False)
    browser_tool.validate_url("http://localhost:5173/", workdir=workdir, cloud_mode=False)
    with pytest.raises(ValueError, match="metadata"):
        browser_tool.validate_url("http://169.254.169.254/latest/meta-data/", workdir=workdir, cloud_mode=False)
    with pytest.raises(ValueError, match="outside workspace"):
        browser_tool.validate_url(outside.as_uri(), workdir=workdir, cloud_mode=False)


def test_normalize_target_url_supports_relative_workspace_html(tmp_path):
    ws = tmp_path / "proj"
    ws.mkdir()
    page = ws / "dist" / "landing.html"
    page.parent.mkdir()
    page.write_text("<html><body>Landing</body></html>", encoding="utf-8")

    assert browser_tool._normalize_target_url("dist/landing.html", ws) == page.as_uri()
    assert browser_tool._normalize_target_url("workspace:dist/landing.html", ws) == page.as_uri()
    for suffix in ("#slide-3", "?show=3#page"):
        assert browser_tool._normalize_target_url("dist/landing.html" + suffix, ws) == page.as_uri() + suffix
    (tmp_path / "outside.html").touch()
    with pytest.raises(ValueError):
        browser_tool._normalize_target_url("workspace:../outside.html#page", ws)
    assert browser_tool._normalize_target_url("example.com/about", ws) == "https://example.com/about"
    assert browser_tool._normalize_target_url("localhost:3000", ws) == "http://localhost:3000"


def test_agent_browser_tool_attaches_vision_screenshot_after_tool_results_and_exports(tmp_path, monkeypatch):
    workdir = tmp_path / "work"
    workdir.mkdir()
    shot_png = _tiny_png(40, 30)
    shot_file = workdir / "browser_screenshots" / "shot_test.png"
    shot_file.parent.mkdir(parents=True)
    shot_file.write_bytes(shot_png)

    class FakeBrowserSession:
        def __init__(self):
            self.calls: list[dict] = []
            self.closed = False

        def execute(self, cfg, args, *, set_abort=None):
            self.calls.append(args)
            return {
                "ok": True,
                "action": args["action"],
                "url": "https://umivo.pro/land",
                "title": "Umivo",
                "duration_s": 0.42,
                "text": "URL: https://umivo.pro/land\nTitle: Umivo\nScreenshot saved: browser_screenshots/shot_test.png",
                "screenshot_bytes": shot_png,
                "screenshot_rel": "browser_screenshots/shot_test.png",
                "screenshot_path": str(shot_file),
                "width": 40,
                "height": 30,
            }

        def close(self):
            self.closed = True

    fake_session = FakeBrowserSession()
    monkeypatch.setattr(browser_tool, "is_enabled", lambda cfg: True)
    monkeypatch.setattr(browser_tool, "BrowserSession", lambda: fake_session)

    chat = FakeChat([
        {"tool_calls": [("browser", {
            "action": "open",
            "url": "https://umivo.pro/land",
            "screenshot": True,
            "description": "Открыть лендинг и снять скриншот",
        })]},
        {"content": "Лендинг открылся корректно.\n\n![Скриншот](browser_screenshots/shot_test.png)"},
    ])
    try:
        sdir = make_session(
            tmp_path,
            chat.url,
            provider="openai-chat",
            model="gpt-6.2-sol",
            api_key_env="OPENAI_API_KEY",
            browser=True,
        )
        cfg_file = sdir / "config.json"
        cfg_data = json.loads(cfg_file.read_text(encoding="utf-8"))
        cfg_data["workdir"] = str(workdir)
        cfg_file.write_text(json.dumps(cfg_data), encoding="utf-8")

        monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
        a = runtime.Agent(sdir)
        assert a.start() is False
        assert any(t["name"] == "browser" for t in a.tools)
        assert "Tool: browser" in a.prompt
        status, reply = a.submit("Проверь мой лендинг")
        assert status == "replied"
        assert "Лендинг открылся" in reply
        assert len(fake_session.calls) == 1

        # Second LLM request must receive paired tool_result first, then [harness] user message with image_url!
        second_req = chat.requests[1]
        msgs = second_req["messages"]
        tool_idx = next(i for i, m in enumerate(msgs) if m.get("role") == "tool")
        assert tool_idx + 1 < len(msgs)
        vision_msg = msgs[tool_idx + 1]
        assert vision_msg["role"] == "user"
        assert isinstance(vision_msg["content"], list)
        assert any(part.get("type") == "image_url" for part in vision_msg["content"])
        assert any("[harness] Browser screenshot" in str(part.get("text") or "") for part in vision_msg["content"])

        # Journal/history shows browser tool cleanly without leaking a fake user bubble.
        hist = control.history(sdir)
        user_bubbles = [h for h in hist if h["type"] == "user"]
        assert len(user_bubbles) == 1
        browser_events = [h for h in hist if h["type"] == "tool" and h["name"] == "browser"]
        assert len(browser_events) == 1
        assert browser_events[0]["ok"] is True
        assert "umivo.pro/land" in browser_events[0]["output"]

        # HTML export renders Browser tool with embedded screenshot.
        html_doc = export.export_html(sdir)
        assert "Browser (open)" in html_doc
        assert "data:image/png;base64," in html_doc

        a.close_browser()
        assert fake_session.closed is True
    finally:
        chat.close()


def test_real_playwright_browser_open_click_type_eval_screenshot_and_cross_thread(tmp_path, monkeypatch):
    if not browser_tool.is_enabled({"browser": True}):
        pytest.skip("Playwright or local Chromium/Chrome browser not available")

    monkeypatch.delenv("UMIVO_WEB_CLOUD", raising=False)
    workdir = tmp_path / "ws"
    workdir.mkdir()

    html_page = """<!doctype html>
<html lang="ru">
<head><meta charset="utf-8"><title>Umivo Test Page</title></head>
<body style="font-family:sans-serif;padding:24px;background:#111;color:#fff">
  <h1>Проверка браузера</h1>
  <input id="q" placeholder="Введите имя" />
  <button id="go" onclick="document.getElementById('out').textContent='Привет, ' + document.getElementById('q').value + '!'">Показать</button>
  <p id="out">Ожидание</p>
  <script>console.error('demo-console-error');</script>
</body>
</html>"""

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            body = html_page.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    port = srv.server_address[1]
    srv_thread = threading.Thread(target=srv.serve_forever, daemon=True)
    srv_thread.start()

    session = browser_tool.BrowserSession(idle_timeout_s=60.0)
    cfg = {"workdir": str(workdir)}
    try:
        # Step 1: open + screenshot on main thread
        r1 = session.execute(cfg, {
            "action": "open",
            "url": f"http://127.0.0.1:{port}/",
            "screenshot": True,
            "description": "Открыть тестовую страницу",
        })
        assert r1["ok"] is True
        assert "Umivo Test Page" in r1["text"]
        assert "demo-console-error" in r1["text"]
        assert r1["screenshot_bytes"] and r1["screenshot_bytes"].startswith(b"\x89PNG")
        assert (workdir / r1["screenshot_rel"]).is_file()

        # Step 2: run type + click + eval from a DIFFERENT thread (simulating Turn 2 in Controller!)
        results: dict = {}

        def run_second_turn():
            try:
                # Input is ref 1, Button is ref 2
                r_type = session.execute(cfg, {
                    "action": "type",
                    "ref": 1,
                    "text": "Алексей",
                    "description": "Ввести имя",
                })
                r_click = session.execute(cfg, {
                    "action": "click",
                    "ref": 2,
                    "description": "Нажать Показать",
                })
                r_eval = session.execute(cfg, {
                    "action": "eval",
                    "script": "() => document.getElementById('out').textContent",
                    "description": "Прочитать результат",
                })
                results["type"] = r_type
                results["click"] = r_click
                results["eval"] = r_eval
            except Exception as exc:  # noqa: BLE001
                results["error"] = exc

        t2 = threading.Thread(target=run_second_turn)
        t2.start()
        t2.join(timeout=30)
        assert "error" not in results, f"Cross-thread error: {results.get('error')}"
        assert "Привет, Алексей!" in results["click"]["text"]
        assert "Привет, Алексей!" in results["eval"]["text"]

        # Step 3: mobile viewport screenshot
        r3 = session.execute(cfg, {
            "action": "screenshot",
            "viewport": "mobile",
            "output_path": "shots/mobile.jpg",
            "description": "Скриншот мобильной версии",
        })
        assert r3["screenshot_rel"] == "shots/mobile.jpg"
        assert (workdir / "shots" / "mobile.jpg").read_bytes()[:2] == b"\xff\xd8"
        assert r3["width"] == 390
    finally:
        session.close()
        srv.shutdown()
        srv.server_close()


def test_browser_ssrf_hardening_paths_vision_plan_mode_and_launch_args(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    ws.mkdir()
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"secret")

    # Non-cloud mode still blocks alternate numeric IMDS forms, DNS->IMDS, UNC file://, and top-level data:/blob:.
    for bad in (
        "http://2852039166/latest/meta-data/",
        "http://0xa9fea9fe/latest/meta-data/",
        "http://0251.0376.0251.0376/",
        "http://169.254.43518/",
        "file://attacker/share/secret.txt",
        "data:text/html,<script>alert(1)</script>",
        "blob:https://example.com/123",
    ):
        with pytest.raises(ValueError):
            browser_tool.validate_url(bad, workdir=ws, cloud_mode=False)
    browser_tool.validate_url("data:image/png;base64,AA==", workdir=ws, cloud_mode=False, allow_subresource=True)

    # WebSocket SSRF guard blocks internal WS in cloud mode and IMDS in local mode.
    with pytest.raises(ValueError):
        browser_tool.validate_url("ws://127.0.0.1:9222/devtools", workdir=ws, cloud_mode=True, allow_ws=True)
    with pytest.raises(ValueError):
        browser_tool.validate_url("ws://169.254.169.254/", workdir=ws, cloud_mode=False, allow_ws=True)

    # DNS resolving to IMDS is blocked even in local mode.
    monkeypatch.setattr(browser_tool.socket, "getaddrinfo", lambda h, p, type=0: [(2, 1, 6, "", ("169.254.169.254", p))])
    with pytest.raises(ValueError, match="metadata"):
        browser_tool.validate_url("http://imds.nip.io/", workdir=ws, cloud_mode=False)

    # _normalize_target_url handles uppercase schemes and rejects relative traversal as a hostname.
    assert browser_tool._normalize_target_url("DATA:text/plain,hi", ws) == "DATA:text/plain,hi"
    with pytest.raises(ValueError):
        browser_tool._normalize_target_url("../missing.html", ws)

    # _resolve_screenshot_path rejects `.`, symlinked suffixed target, and symlinked default dir.
    with pytest.raises(ValueError):
        browser_tool._resolve_screenshot_path(ws, ".")
    (ws / "escape.png").symlink_to(outside)
    with pytest.raises(ValueError, match="workspace"):
        browser_tool._resolve_screenshot_path(ws, "escape")
    outside_dir = tmp_path / "out_dir"
    outside_dir.mkdir()
    (ws / browser_tool.DEFAULT_DIR).symlink_to(outside_dir)
    with pytest.raises(ValueError, match="workspace"):
        browser_tool._resolve_screenshot_path(ws, None)

    # _prepare_vision_bytes never returns corrupted truncated PNG slices when Pillow fails.
    huge_corrupt = b"\x89PNG\r\n\x1a\n" + (b"\x00" * (browser_tool.MAX_VISION_BYTES + 100))
    assert browser_tool._prepare_vision_bytes(huge_corrupt) is None

    # Launch args keep Chromium sandbox ON on desktop OSes.
    monkeypatch.setattr(browser_tool.sys, "platform", "darwin")
    assert "--no-sandbox" not in browser_tool._launch_args()

    # Plan Mode blocks mutating actions, screenshots, and external network opens; allows close & local file open.
    sess = browser_tool.BrowserSession()
    try:
        for bad_args in (
            {"action": "click", "ref": 1, "description": "x"},
            {"action": "screenshot", "description": "x"},
            {"action": "snapshot", "screenshot": True, "description": "x"},
            {"action": "open", "url": "https://example.com", "description": "x"},
        ):
            with pytest.raises(ValueError, match="Plan Mode"):
                sess.execute({"workdir": str(ws), "plan_mode": True}, bad_args)
        assert sess.execute({"workdir": str(ws), "plan_mode": True}, {"action": "close", "description": "x"})["ok"] is True
    finally:
        sess.close()


def test_real_playwright_blocks_redirect_ssrf_file_escape_and_cancels_hung_eval(tmp_path, monkeypatch):
    if not browser_tool.is_enabled({"browser": True}):
        pytest.skip("Playwright or local Chromium/Chrome browser not available")

    monkeypatch.delenv("UMIVO_WEB_CLOUD", raising=False)
    ws = tmp_path / "ws"
    ws.mkdir()
    outside = tmp_path / "secret.html"
    outside.write_text("<h1>OUTSIDE-SECRET</h1>", encoding="utf-8")
    local_page = ws / "index.html"
    local_page.write_text(f"<h1>Inside</h1><a id='esc' href='{outside.as_uri()}'>escape</a>", encoding="utf-8")

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            if self.path == "/imds-redir":
                self.send_response(302)
                self.send_header("Location", "http://169.254.169.254/latest/meta-data/")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<html><body><h1>OK</h1></body></html>")

        def log_message(self, *args):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    sess = browser_tool.BrowserSession(idle_timeout_s=60.0)
    cfg = {"workdir": str(ws)}
    try:
        # 1. HTTP 302 redirect to AWS IMDS is aborted inside _route_guard.
        with pytest.raises(Exception):
            sess.execute(cfg, {"action": "open", "url": f"http://127.0.0.1:{port}/imds-redir", "description": "redir"})

        # 2. file:// workspace page navigating outside workdir via link/JS is blocked and cleared.
        r_in = sess.execute(cfg, {"action": "open", "url": "index.html", "description": "open local"})
        assert "Inside" in r_in["text"]
        with pytest.raises(ValueError, match="Blocked navigation"):
            sess.execute(cfg, {"action": "click", "selector": "#esc", "description": "click escape"})
        r_after = sess.execute(cfg, {"action": "snapshot", "description": "snap after"})
        assert "OUTSIDE-SECRET" not in r_after["text"]

        # 3. Cancelling a hung infinite-loop JS eval kills the driver and unblocks promptly.
        sess.execute(cfg, {"action": "open", "url": f"http://127.0.0.1:{port}/", "description": "open ok"})
        abort_holder: list = []

        def cancel_soon():
            import time
            time.sleep(0.4)
            if abort_holder:
                abort_holder[0]()

        threading.Thread(target=cancel_soon, daemon=True).start()
        with pytest.raises(InterruptedError):
            sess.execute(
                cfg,
                {"action": "eval", "script": "() => { while (true) {} }", "description": "hang"},
                set_abort=lambda fn: abort_holder.append(fn) if fn else None,
            )
        assert sess._driver_pid is None
    finally:
        sess.close()
        srv.shutdown()
        srv.server_close()


def test_download_path_security_and_image_url_detection(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    outside = tmp_path / "outside_dl"
    outside.mkdir()

    # Path traversal and NUL bytes in suggested_filename collapse to a safe basename inside browser_downloads/.
    p1, rel1 = browser_tool._resolve_download_path(ws, "../../etc/passwd")
    assert rel1 == "browser_downloads/passwd"
    assert p1.parent == ws / "browser_downloads"
    p1.write_text("first", encoding="utf-8")

    # Duplicate filename gets a _2 suffix without clobbering the first download.
    p2, rel2 = browser_tool._resolve_download_path(ws, "passwd")
    assert rel2 == "browser_downloads/passwd_2"

    # Symlinked browser_downloads directory escaping workspace is rejected.
    ws2 = tmp_path / "ws2"
    ws2.mkdir()
    (ws2 / browser_tool.DOWNLOADS_DIR).symlink_to(outside)
    with pytest.raises(ValueError, match="symlink"):
        browser_tool._resolve_download_path(ws2, "report.csv")

    assert browser_tool._is_image_url("file:///tmp/chart.png") is True
    assert browser_tool._is_image_url("file:///tmp/diagram.SVG") is True
    assert browser_tool._is_image_url("https://example.com/pic.jpg?v=2") is True
    assert browser_tool._is_image_url("https://example.com/index.html") is False
    assert "workspace paths" in browser_tool.tool_spec()["description"]


def test_real_playwright_open_local_image_svg_and_capture_downloads(tmp_path, monkeypatch):
    if not browser_tool.is_enabled({"browser": True}):
        pytest.skip("Playwright or local Chromium/Chrome browser not available")

    monkeypatch.delenv("UMIVO_WEB_CLOUD", raising=False)
    ws = tmp_path / "ws"
    ws.mkdir()

    # 1. Local raster PNG and vector SVG inside workspace
    png_file = ws / "heatmap.png"
    png_raw = _tiny_png(64, 48)
    png_file.write_bytes(png_raw)

    svg_file = ws / "chart.svg"
    svg_file.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="320" height="120">'
        '<rect width="320" height="120" fill="#0f172a"/>'
        '<text x="20" y="65" fill="#ffffff" font-size="24">Umivo SVG</text></svg>',
        encoding="utf-8",
    )

    # 2. Local HTTP server with both a Blob CSV download button and an HTTP attachment link
    dl_html = """<!doctype html>
<html><head><meta charset="utf-8"><title>Downloads Test</title></head>
<body>
  <button id="csv-btn">Export CSV</button>
  <a id="http-dl" href="/report.csv">HTTP CSV</a>
  <script>
    document.getElementById('csv-btn').addEventListener('click', () => {
      const csv = 'day,region,revenue\\n2026-12-14,"Europe, West",1240.50\\n';
      const blob = new Blob([csv], {type: 'text/csv;charset=utf-8'});
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = 'metrics-7d.csv';
      a.click();
    });
  </script>
</body></html>"""

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            if self.path == "/report.csv":
                body = b"col1,col2\nok,42\n"
                self.send_response(200)
                self.send_header("Content-Type", "text/csv")
                self.send_header("Content-Disposition", 'attachment; filename="server-report.csv"')
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            body = dl_html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    sess = browser_tool.BrowserSession(idle_timeout_s=60.0)
    cfg = {"workdir": str(ws)}
    try:
        # Local PNG auto-attaches vision bytes directly without duplicating to browser_screenshots/.
        r_png = sess.execute(cfg, {"action": "open", "url": "heatmap.png", "description": "view png"})
        assert r_png["ok"] is True
        assert r_png["screenshot_bytes"] == png_raw
        assert r_png["screenshot_rel"] == "heatmap.png"
        assert r_png["width"] == 64 and r_png["height"] == 48
        assert "Image loaded: heatmap.png" in r_png["text"]
        assert not (ws / browser_tool.DEFAULT_DIR).exists()

        # Explicit screenshot=False suppresses auto-vision.
        r_no_shot = sess.execute(cfg, {"action": "open", "url": "heatmap.png", "screenshot": False, "description": "no shot"})
        assert r_no_shot["screenshot_bytes"] is None

        # Local SVG auto-renders via Chromium and returns a raster screenshot in one call.
        r_svg = sess.execute(cfg, {"action": "open", "url": "chart.svg", "description": "view svg"})
        assert r_svg["ok"] is True
        assert r_svg["screenshot_bytes"] and r_svg["screenshot_bytes"].startswith(b"\x89PNG")
        assert r_svg["screenshot_rel"] and (ws / r_svg["screenshot_rel"]).is_file()

        # Open page & click Blob CSV download button -> captured in browser_downloads/metrics-7d.csv.
        sess.execute(cfg, {"action": "open", "url": f"http://127.0.0.1:{port}/", "description": "open dl page"})
        r_blob = sess.execute(cfg, {"action": "click", "selector": "#csv-btn", "description": "export csv"})
        assert len(r_blob["downloads"]) == 1
        assert r_blob["downloads"][0]["rel"] == "browser_downloads/metrics-7d.csv"
        assert "Downloads saved:" in r_blob["text"]
        assert '"Europe, West"' in (ws / "browser_downloads" / "metrics-7d.csv").read_text(encoding="utf-8")

        # Click HTTP attachment download link -> captured in browser_downloads/server-report.csv.
        r_http = sess.execute(cfg, {"action": "click", "selector": "#http-dl", "description": "http dl"})
        assert len(r_http["downloads"]) == 1
        assert r_http["downloads"][0]["rel"] == "browser_downloads/server-report.csv"
        assert "ok,42" in (ws / "browser_downloads" / "server-report.csv").read_text(encoding="utf-8")
    finally:
        sess.close()
        srv.shutdown()
        srv.server_close()


def test_real_playwright_select_type_fallback_batch_and_plan_mode(tmp_path, monkeypatch):
    if not browser_tool.is_enabled({"browser": True}):
        pytest.skip("Playwright or local Chromium/Chrome browser not available")

    monkeypatch.delenv("UMIVO_WEB_CLOUD", raising=False)
    ws = tmp_path / "ws"
    ws.mkdir()

    form_html = """<!doctype html>
<html><head><meta charset="utf-8"><title>Batch Form</title><link rel="stylesheet" href="/style.css"></head>
<body>
  <input id="cust" placeholder="Customer" />
  <input id="amt" type="number" placeholder="Amount" />
  <select id="prio">
    <option value="normal">Normal</option>
    <option value="high">High</option>
    <option value="urgent">Urgent</option>
  </select>
  <input id="exp" type="checkbox" />
  <button id="sub" onclick="submitForm()">Submit</button>
  <p id="out">EMPTY</p>
  <script>
    function submitForm() {
      const c = document.getElementById('cust').value;
      const a = document.getElementById('amt').value;
      const p = document.getElementById('prio').value;
      const e = document.getElementById('exp').checked ? 'EXPRESS' : 'STD';
      document.getElementById('out').textContent = `${c}|${a}|${p}|${e}`;
    }
  </script>
</body></html>"""

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            if self.path == "/style.css":
                body = b"body { font-family: sans-serif; background: #fff; }"
                self.send_response(200)
                self.send_header("Content-Type", "text/css")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            body = form_html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    sess = browser_tool.BrowserSession(idle_timeout_s=60.0)
    cfg = {"workdir": str(ws)}
    try:
        # 1. Open page and verify <select> options appear in snapshot text
        r_open = sess.execute(cfg, {"action": "open", "url": f"http://127.0.0.1:{port}/", "description": "open form"})
        assert 'options=["Normal", "High", "Urgent"]' in r_open["text"]

        # 2. Plan mode blocks mutating actions inside batch
        with pytest.raises(ValueError, match="Plan Mode"):
            sess.execute(
                {"workdir": str(ws), "plan_mode": True},
                {"action": "batch", "description": "bad plan batch", "actions": [{"action": "select", "ref": 3, "text": "High"}]},
            )

        # 3. Single batch fills inputs, picks <select> via select, clicks checkbox & submit, and takes screenshot!
        r_batch = sess.execute(cfg, {
            "action": "batch",
            "description": "Fill full form in one batch",
            "screenshot": True,
            "actions": [
                {"action": "type", "ref": 1, "text": "Siberian Labs"},
                {"action": "type", "ref": 2, "text": "2750"},
                {"action": "select", "ref": 3, "text": "Urgent"},
                {"action": "click", "ref": 4},
                {"action": "click", "ref": 5},
            ],
        })
        assert r_batch["ok"] is True
        assert "Batch completed (5/5 steps)" in r_batch["text"]
        assert "Siberian Labs|2750|urgent|EXPRESS" in r_batch["text"]
        assert r_batch["screenshot_bytes"] and r_batch["screenshot_bytes"].startswith(b"\x89PNG")

        # 4. Calling type() on a <select> gracefully falls back to select_option instead of crashing
        r_fb = sess.execute(cfg, {"action": "type", "ref": 3, "text": "High", "description": "type on select"})
        assert "Selected 'high'" in r_fb["text"]

        # 4b. Strict-schema zero placeholders (ref=0 alongside selector, width=0, height=0) do not break locator/viewport
        r_strict = sess.execute(cfg, {
            "action": "click", "ref": 0, "selector": "#sub", "width": 0, "height": 0, "x": 0, "y": 0, "description": "strict schema zero",
        })
        assert "Clicked #sub." in r_strict["text"]
        assert "Viewport: 1280x800" in r_strict["text"]

        # 5. Partial failure inside batch reports completed steps + failing step AND still returns snapshot
        r_part = sess.execute(cfg, {
            "action": "batch",
            "description": "Partial batch",
            "actions": [
                {"action": "select", "ref": 3, "value": "normal"},
                {"action": "click", "ref": 999},
            ],
        })
        assert r_part["ok"] is True
        assert "Batch partially completed (1/2 steps)" in r_part["text"]
        assert "Step 2 (click) failed" in r_part["text"]
        assert "Interactive elements" in r_part["text"]

        # 6. Security error inside batch (e.g. IMDS open) is NEVER swallowed
        with pytest.raises(ValueError, match="metadata"):
            sess.execute(cfg, {
                "action": "batch",
                "description": "Blocked batch",
                "actions": [{"action": "open", "url": "http://169.254.169.254/latest/meta-data/"}],
            })
    finally:
        sess.close()
        srv.shutdown()
        srv.server_close()


def test_playwright_electron_node_fallback_resolution(tmp_path, monkeypatch):
    fake_electron = tmp_path / "Electron"
    fake_electron.write_text("#!/bin/sh\n", encoding="utf-8")
    fake_driver = tmp_path / "driver"
    (fake_driver / "package").mkdir(parents=True)
    (fake_driver / "package" / "cli.js").write_text("", encoding="utf-8")

    monkeypatch.delenv("PLAYWRIGHT_NODEJS_PATH", raising=False)
    monkeypatch.setenv("UMIVO_ELECTRON_NODE_PATH", str(fake_electron))
    monkeypatch.setattr(browser_tool, "_playwright_driver_dir", lambda: fake_driver)

    exe, is_electron = browser_tool._playwright_node_executable()
    assert exe == str(fake_electron)
    assert is_electron is True
    assert browser_tool._playwright_installed() is True
