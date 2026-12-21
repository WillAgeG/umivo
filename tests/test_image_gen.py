"""Tests for the built-in `generate_image` tool (GPT Image 2.6 via Umivo Gateway)."""
from __future__ import annotations

import base64
import http.server
import json
import struct
import threading
import zlib
from pathlib import Path

import pytest

from fake_providers import FakeChat
from fakes import FakeResponses, call, load_runtime, make_session, say
from umivo import control, export
from umivo.runtime import agent as runtime
from umivo.runtime import image_gen


def _tiny_png(width: int = 16, height: int = 12) -> bytes:
    """Create a valid minimal RGBA PNG with exact IHDR dimensions."""
    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    raw = b"".join(b"\x00" + b"\x11\x55\xff\xff" * width for _ in range(height))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


class FakeImageGateway:
    def __init__(self, handler):
        self.requests: list[tuple[str, dict, dict]] = []
        self._handler = handler
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n).decode("utf-8")) if n else {}
                outer.requests.append((self.path, dict(self.headers), body))
                status, resp = outer._handler(self.path, dict(self.headers), body)
                raw = json.dumps(resp).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *args):
                pass

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}/v1"
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


def test_is_enabled_activates_for_umivo_and_respects_explicit_toggle():
    assert image_gen.is_enabled({"api_base": "https://umivo.pro/v1", "api_key_env": "UMIVO_API_KEY"}) is True
    assert image_gen.is_enabled({"api_base": "http://umivo-api:8080/v1"}) is True
    assert image_gen.is_enabled({"api_key_env": "UMIVO_API_KEY"}) is True
    assert image_gen.is_enabled({"api_base": "http://127.0.0.1:9999/v1", "api_key_env": "OPENAI_API_KEY"}) is False
    assert image_gen.is_enabled({"api_base": "https://umivo.pro/v1", "image_generation": False}) is False
    assert image_gen.is_enabled({"api_base": "http://127.0.0.1:9999/v1", "image_generation": True}) is True


def test_generate_image_calls_gateway_saves_png_and_returns_markdown_hint(tmp_path, monkeypatch):
    png = _tiny_png(32, 24)
    b64 = base64.b64encode(png).decode("ascii")

    def handler(path, headers, body):
        assert path == "/v1/images/generations"
        assert headers.get("Authorization") == "Bearer sk-umivo-test-key"
        return 200, {
            "created": 1700000000,
            "data": [{"b64_json": b64, "width": 32, "height": 24, "mime_type": "image/png"}],
            "usage": {"input_tokens": 18, "output_tokens": 2720},
        }

    gw = FakeImageGateway(handler)
    monkeypatch.setenv("UMIVO_API_KEY", "sk-umivo-test-key")
    try:
        cfg = {
            "workdir": str(tmp_path),
            "image_api_base": gw.url,
            "image_api_key_env": "UMIVO_API_KEY",
        }
        res = image_gen.generate(cfg, {
            "prompt": "Minimalist geometric diamond icon",
            "description": "Генерация иконки",
            "output_path": "assets/icon.png",
            "size": "1536x1024",
            "model": "gpt-image-2.6-sunburst-4k-upscale",
        })
        assert res["ok"] is True
        assert res["rel_path"] == "assets/icon.png"
        assert res["width"] == 32 and res["height"] == 24
        assert (tmp_path / "assets" / "icon.png").read_bytes() == png
        assert "![image](assets/icon.png)" in res["text"]
        assert gw.requests[0][2]["model"] == "gpt-image-2.6-sunburst-4k-upscale"
        assert gw.requests[0][2]["size"] == "1536x1024"
    finally:
        gw.close()


def test_generate_image_blocks_path_traversal_outside_workspace(tmp_path, monkeypatch):
    png = _tiny_png(8, 8)
    gw = FakeImageGateway(lambda *_: (200, {"data": [{"b64_json": base64.b64encode(png).decode()}]}))
    monkeypatch.setenv("UMIVO_API_KEY", "sk-umivo-test-key")
    try:
        cfg = {"workdir": str(tmp_path / "work"), "image_api_base": gw.url, "image_api_key_env": "UMIVO_API_KEY"}
        with pytest.raises(ValueError, match="inside workspace"):
            image_gen.generate(cfg, {"prompt": "test", "output_path": "../escape.png"})
    finally:
        gw.close()


def test_generate_image_surfaces_tier_upgrade_error_without_retrying(tmp_path, monkeypatch):
    gw = FakeImageGateway(lambda *_: (403, {"error": {"message": "Модель gpt-image-2.6-sunburst доступна начиная с тарифа Pro."}}))
    monkeypatch.setenv("UMIVO_API_KEY", "sk-umivo-test-key")
    try:
        cfg = {"workdir": str(tmp_path), "image_api_base": gw.url, "image_api_key_env": "UMIVO_API_KEY"}
        with pytest.raises(RuntimeError, match="HTTP 403: Модель gpt-image-2.6-sunburst доступна начиная с тарифа Pro"):
            image_gen.generate(cfg, {"prompt": "test", "quality": "high"})
        assert len(gw.requests) == 1
    finally:
        gw.close()


def test_agent_executes_generate_image_tool_and_replays_history_cleanly(tmp_path, monkeypatch):
    png = _tiny_png(64, 48)
    gw = FakeImageGateway(lambda *_: (200, {
        "data": [{"b64_json": base64.b64encode(png).decode(), "width": 64, "height": 48}],
    }))
    monkeypatch.setenv("UMIVO_API_KEY", "sk-umivo-test-key")
    srv = FakeChat([
        {"tool_calls": [("generate_image", {
            "prompt": "Clean dark pitch slide cover with neon blue lines",
            "description": "Генерация обложки презентации",
            "output_path": "slides/cover.png",
        })]},
        {"content": "Готово!\n\n![Обложка](slides/cover.png)"},
    ])
    try:
        h = make_session(
            tmp_path,
            srv.url,
            provider="openai-chat",
            api_key_env="UMIVO_API_KEY",
            image_generation=True,
            image_api_base=gw.url,
        )
        ag = load_runtime(h).Agent(h)
        seen: list[tuple[str, dict]] = []
        ag.observer = lambda kind, data: seen.append((kind, data))
        assert ag.start() is False
        tool_names = [t["name"] for t in ag.tools]
        assert "bash" in tool_names and "generate_image" in tool_names
        assert "generate_image" in ag.prompt
        status, reply = ag.submit("Нарисуй обложку")
        assert status == "replied"
        assert "slides/cover.png" in reply
        assert (Path(ag.cfg["workdir"]) / "slides" / "cover.png").read_bytes() == png

        # Check live events + journal replay + HTML export
        tool_end = next(d for k, d in seen if k == "tool_end" and d["name"] == "generate_image")
        assert "Saved image: slides/cover.png" in tool_end["result"]

        hist = control.history(h)
        tool_ev = next(e for e in hist if e["type"] == "tool" and e["name"] == "generate_image")
        assert tool_ev["ok"] is True
        assert "64×48" in tool_ev["status"]
        assert "slides/cover.png" in tool_ev["output"]

        html_out = export.export_html(h)
        assert "slides/cover.png" in html_out
        assert "data:image/png;base64," in html_out
    finally:
        srv.close()
        gw.close()


def test_generate_validates_output_path_and_symlinks_before_calling_api(tmp_path, monkeypatch):
    png = _tiny_png(8, 8)
    gw = FakeImageGateway(lambda *_: (200, {"data": [{"b64_json": base64.b64encode(png).decode()}]}))
    monkeypatch.setenv("UMIVO_API_KEY", "sk-umivo-test-key")
    work = tmp_path / "work"
    work.mkdir()
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"original")
    (work / "sneaky.png").symlink_to(outside)
    try:
        cfg = {"workdir": str(work), "image_api_base": gw.url, "image_api_key_env": "UMIVO_API_KEY"}
        with pytest.raises(ValueError, match="inside workspace"):
            image_gen.generate(cfg, {"prompt": "test", "output_path": "../escape.png"})
        # Extensionless path whose `<name>.png` is a symlink escaping workspace must be blocked BEFORE API call
        with pytest.raises(ValueError, match="inside workspace"):
            image_gen.generate(cfg, {"prompt": "test", "output_path": "sneaky"})
        assert len(gw.requests) == 0
        assert outside.read_bytes() == b"original"
    finally:
        gw.close()


def test_download_url_blocks_ssrf_non_https_and_bad_redirects(tmp_path):
    import urllib.error
    import urllib.request

    for bad in (
        "http://example.com/a.png",
        "file:///etc/passwd",
        "https://169.254.169.254/latest/meta-data/",
        "https://0xa9fea9fe/latest/meta-data/",
        "https://127.0.0.1:8443/secret.png",
        "https://10.0.0.5/internal.png",
        "https://localhost/secret.png",
    ):
        with pytest.raises(RuntimeError, match="refused"):
            image_gen._download_image_url(bad, timeout_s=2.0, workdir=tmp_path, api_origin=("https", "umivo.pro", 443))

    handler = image_gen._ImageDownloadRedirectHandler(workdir=tmp_path, api_origin=("https", "umivo.pro", 443))
    req = urllib.request.Request("https://cdn.example.com/img.png")
    for target in ("http://cdn.example.com/img.png", "https://169.254.169.254/x", "https://127.0.0.1/x"):
        with pytest.raises(urllib.error.HTTPError):
            handler.redirect_request(req, None, 302, "Found", {}, target)

    # Exceeding MAX_REDIRECTS is refused
    h_many = image_gen._ImageDownloadRedirectHandler(workdir=tmp_path, api_origin=("https", "umivo.pro", 443))
    h_many._hops = image_gen.MAX_REDIRECTS
    with pytest.raises(urllib.error.HTTPError, match="too many"):
        h_many.redirect_request(req, None, 302, "Found", {}, "https://93.184.216.34/a.png")


def test_generate_abort_cancels_pre_header_request_and_survives_surrogates(tmp_path, monkeypatch):
    import time
    release = threading.Event()
    started = threading.Event()

    def slow_handler(path, headers, body):
        started.set()
        release.wait(timeout=10)
        return 200, {"data": [{"b64_json": base64.b64encode(_tiny_png(4, 4)).decode()}]}

    gw = FakeImageGateway(slow_handler)
    monkeypatch.setenv("UMIVO_API_KEY", "sk-umivo-test-key")
    abort_holder: list = [None]
    errors: list[Exception] = []

    def run():
        try:
            image_gen.generate(
                {"workdir": str(tmp_path), "image_api_base": gw.url, "image_api_key_env": "UMIVO_API_KEY"},
                {"prompt": "hello \ud800 world"},
                set_abort=lambda fn: abort_holder.__setitem__(0, fn),
            )
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    t0 = time.monotonic()
    th = threading.Thread(target=run, daemon=True)
    th.start()
    try:
        assert started.wait(timeout=3)
        assert abort_holder[0] is not None
        abort_holder[0]()
        th.join(timeout=3)
        assert not th.is_alive()
        assert time.monotonic() - t0 < 2.5
        assert errors and abort_holder[0] is None
    finally:
        release.set()
        gw.close()


def test_generate_remote_writes_safely_for_home_abs_and_spaced_paths(tmp_path, monkeypatch):
    import os
    import subprocess
    from umivo.runtime import remote as rt_remote

    png = _tiny_png(10, 10)
    gw = FakeImageGateway(lambda *_: (200, {"data": [{"b64_json": base64.b64encode(png).decode()}]}))
    monkeypatch.setenv("UMIVO_API_KEY", "sk-umivo-test-key")
    written_home: list[tuple[str, str, bytes]] = []
    ran_scripts: list[str] = []

    def fake_write_file(host, rel, data, started=None):
        assert rt_remote._rel_ok(rel), f"rel must pass _rel_ok: {rel!r}"
        written_home.append((host, rel, data))
        return "123:456"

    def fake_run_fixed(host, command, *, stdin_data=b"", timeout=30, started=None):
        # Verify script passes remote.fixed() validation and executes cleanly under real /bin/sh!
        rt_remote.fixed(command)
        ran_scripts.append(command)
        env = {**os.environ, "HOME": str(tmp_path / "rhome")}
        done = subprocess.run(["/bin/sh", "-c", command], input=stdin_data, capture_output=True, env=env, timeout=10)
        return subprocess.CompletedProcess([command], done.returncode, stdout=done.stdout, stderr=done.stderr)

    monkeypatch.setattr(rt_remote, "write_file", fake_write_file)
    monkeypatch.setattr(rt_remote, "run_fixed", fake_run_fixed)
    try:
        # 1. Remote workspace under $HOME with Cyrillic prompt -> ASCII slug passes remote._rel_ok & write_file
        cfg1 = {"workdir": "/home/u/proj", "image_api_base": gw.url, "image_api_key_env": "UMIVO_API_KEY"}
        res1 = image_gen.generate(
            cfg1, {"prompt": "Кот в космосе"},
            remote={"host": "devbox", "path": "/home/u/proj", "home": "/home/u"},
        )
        assert res1["ok"] and len(written_home) == 1
        assert written_home[0][0] == "devbox" and written_home[0][1].startswith("proj/generated_images/image-")
        assert written_home[0][2] == png

        # 2. Remote workspace outside $HOME (clean absolute path) -> direct atomic fixed script
        abs_dir = tmp_path / "srv_app"
        res2 = image_gen.generate(
            {"workdir": str(abs_dir), "image_api_base": gw.url, "image_api_key_env": "UMIVO_API_KEY"},
            {"prompt": "logo", "output_path": "assets/hero.png"},
            remote={"host": "devbox", "path": str(abs_dir), "home": str(tmp_path / "rhome")},
        )
        assert res2["ok"] and (abs_dir / "assets" / "hero.png").read_bytes() == png

        # 3. Remote workspace with spaces and tilde -> base64-decoded path inside $HOME
        res3 = image_gen.generate(
            {"workdir": "devbox:~/my proj", "image_api_base": gw.url, "image_api_key_env": "UMIVO_API_KEY"},
            {"prompt": "art", "output_path": "картинки/фон.png"},
            remote={},
        )
        assert res3["ok"] and (tmp_path / "rhome" / "my proj" / "картинки" / "фон.png").read_bytes() == png
        assert len(ran_scripts) == 2
    finally:
        gw.close()


def test_generate_validates_payload_trusts_real_dimensions_and_matches_suffix(tmp_path, monkeypatch):
    from PIL import Image

    good = _tiny_png(16, 12)
    existing = tmp_path / "demo.png"
    existing.write_bytes(good)
    monkeypatch.setenv("UMIVO_API_KEY", "test")
    cfg = {"workdir": str(tmp_path), "image_api_base": "http://127.0.0.1:1/v1", "image_api_key_env": "UMIVO_API_KEY"}

    # 1. Truncated 24-byte PNG must fail validation and leave existing file intact.
    monkeypatch.setattr(
        image_gen, "_post_json",
        lambda *a, **kw: {"data": [{"b64_json": base64.b64encode(good[:24]).decode(), "width": 16, "height": 12}]},
    )
    with pytest.raises(RuntimeError):
        image_gen.generate(cfg, {"prompt": "icon", "output_path": existing.name})
    assert existing.read_bytes() == good

    # Stdlib validator fallback also rejects truncated PNG without Pillow.
    with pytest.raises(RuntimeError):
        image_gen._validate_image_stdlib(good[:24], "image/png")

    # 2. Lying provider dimensions (123x456) are ignored in favor of true 16x12 pixels,
    #    and requesting `.jpg` writes a real JPEG matching the extension.
    monkeypatch.setattr(
        image_gen, "_post_json",
        lambda *a, **kw: {"data": [{"b64_json": base64.b64encode(good).decode(), "width": 123, "height": 456}]},
    )
    res = image_gen.generate(cfg, {"prompt": "icon", "output_path": "demo.jpg"})
    assert (res["width"], res["height"]) == (16, 12)
    assert res["mime"] == "image/jpeg"
    with Image.open(res["path"]) as im:
        assert im.size == (16, 12)
        assert im.format == Image.registered_extensions()["." + res["path"].split(".")[-1]]
