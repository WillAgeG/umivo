"""Tests for multi-tenant cloud `umivo.web_gateway` (auth, isolation, quotas, CSRF, logout)."""
from __future__ import annotations

import http.client
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from umivo import web_gateway


class _MockUmivoApi(BaseHTTPRequestHandler):
    users: dict[str, dict[str, Any]]
    minted_keys: dict[str, str]

    def log_message(self, *args: object) -> None:
        pass

    def _json(self, status: int, payload: Any) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _user_from_cookie(self) -> dict[str, Any] | None:
        cookie = self.headers.get("Cookie") or ""
        for tok, u in self.users.items():
            if f"umivo_session={tok}" in cookie:
                return u
        return None

    def do_GET(self) -> None:
        if self.path == "/api/v1/me":
            user = self._user_from_cookie()
            if not user:
                self._json(401, {"error": "unauthorized"})
                return
            self._json(200, {
                "user": {"id": user["id"], "email": user["email"], "display_name": user["name"], "api_frozen": False},
                "subscription": {"plan_code": "pro", "plan_title": "Umivo Pro"},
            })
            return
        if self.path == "/v1/gateway/status":
            auth = self.headers.get("Authorization") or ""
            tok = auth[7:].strip() if auth.startswith("Bearer ") else ""
            owner_id = next((uid for uid, key in self.minted_keys.items() if key == tok), None)
            if owner_id is None:
                self._json(401, {"ok": False, "error": "invalid key"})
                return
            owner = next((u for u in self.users.values() if u["id"] == owner_id), None) or {}
            self._json(200, {
                "ok": True,
                "gateway_url": "https://umivo.pro/v1",
                "user": {
                    "id": owner_id,
                    "email": owner.get("email", "test@umivo.pro"),
                    "display_name": owner.get("name", "Tester"),
                },
                "subscription": {"plan_code": "pro", "plan_title": "Umivo Pro"},
                "models": ["gemini-4-hydrogen", "gpt-6.2-sol", "gpt-image-2.6-sunburst"],
                "quota": {
                    "window_5h_used_usd": 1.0,
                    "window_5h_limit_usd": 10.0,
                    "window_5h_reset_at": "2027-01-01T05:00:00Z",
                    "weekly_used_usd": 5.0,
                    "weekly_limit_usd": 25.0,
                    "weekly_reset_at": "2027-01-07T00:00:00Z",
                    "monthly_used_usd": 12.0,
                    "monthly_limit_usd": 100.0,
                    "monthly_reset_at": "2027-02-01T00:00:00Z",
                },
            })
            return
        self._json(404, {"error": "not found"})

    def do_POST(self) -> None:
        n = int(self.headers.get("Content-Length") or "0")
        if n > 0:
            self.rfile.read(n)
        if self.path == "/api/v1/auth/canvas-token":
            user = self._user_from_cookie()
            if not user:
                self._json(200, {"ok": False, "authenticated": False})
                return
            key = f"umv_live_key_for_{user['id']}"
            self.minted_keys[user["id"]] = key
            self._json(200, {"ok": True, "authenticated": True, "api_key": key, "gateway_url": "https://umivo.pro/v1"})
            return
        self._json(404, {"error": "not found"})


def _req(port: int, method: str, path: str, headers: dict[str, str] | None = None, body: Any = None) -> tuple[int, dict[str, str], bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    try:
        hdrs = dict(headers or {})
        raw = None
        if body is not None:
            raw = json.dumps(body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        conn.request(method, path, body=raw, headers=hdrs)
        resp = conn.getresponse()
        data = resp.read()
        return resp.status, {k.lower(): v for k, v in resp.getheaders()}, data
    finally:
        conn.close()


@pytest.fixture()
def gateway_env(tmp_path: Path):
    users = {
        "tok_alice": {"id": "11111111-1111-1111-1111-111111111111", "email": "alice@umivo.pro", "name": "Alice"},
        "tok_bob": {"id": "22222222-2222-2222-2222-222222222222", "email": "bob@umivo.pro", "name": "Bob"},
    }
    minted: dict[str, str] = {}
    api_handler = type("MockApi", (_MockUmivoApi,), {"users": users, "minted_keys": minted})
    api_srv = ThreadingHTTPServer(("127.0.0.1", 0), api_handler)
    api_srv.daemon_threads = True
    threading.Thread(target=api_srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    api_port = int(api_srv.server_address[1])

    sup = web_gateway.GatewaySupervisor(data_dir=tmp_path / "cloud", api_url=f"http://127.0.0.1:{api_port}")
    gw_srv, _ = web_gateway.make_gateway_server("127.0.0.1", 0, supervisor=sup)
    threading.Thread(target=gw_srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    gw_port = int(gw_srv.server_address[1])
    try:
        yield gw_port, sup, minted
    finally:
        gw_srv.shutdown()
        sup.shutdown()
        gw_srv.server_close()
        api_srv.shutdown()
        api_srv.server_close()


def test_unauthenticated_login_and_fail_closed(gateway_env):
    gw_port, _, _ = gateway_env
    st, _, body = _req(gw_port, "GET", "/alive")
    assert st == 200
    assert json.loads(body)["status"] == "ok"

    st, hdrs, body = _req(gw_port, "GET", "/")
    assert st == 200
    html = body.decode("utf-8")
    assert "Continue with Google" in html
    assert "/_umivo_login.js" in html
    assert "script-src 'self'" in hdrs.get("content-security-policy", "")
    assert hdrs.get("content-language") == "en"
    assert "Accept-Language" in hdrs.get("vary", "")

    st, hdrs, body = _req(gw_port, "GET", "/", headers={"Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8"})
    assert st == 200
    assert "Войти через Google" in body.decode("utf-8")
    assert hdrs.get("content-language") == "ru"

    st, hdrs, body = _req(gw_port, "GET", "/?lang=ru", headers={"Accept-Language": "en-US,en;q=0.9"})
    assert st == 200
    assert "Войти через Google" in body.decode("utf-8")
    assert "umivo_lang=ru" in hdrs.get("set-cookie", "")

    st, hdrs, body = _req(
        gw_port, "GET", "/",
        headers={"Accept-Language": "en-US,en;q=0.9", "Cookie": "umivo_lang=ru"},
    )
    assert st == 200
    assert "Войти через Google" in body.decode("utf-8")

    st, hdrs, body = _req(
        gw_port, "GET", "/",
        headers={"Accept-Language": "ru-RU,ru;q=0.9", "Cookie": "umivo_lang=en"},
    )
    assert st == 200
    assert "Continue with Google" in body.decode("utf-8")

    st, _, body = _req(gw_port, "GET", "/api/state")
    assert st == 401
    assert json.loads(body)["code"] == "unauthenticated"


def test_multi_tenant_isolation_quotas_csrf_and_logout(gateway_env):
    gw_port, sup, minted = gateway_env
    alice_h = {"Cookie": "umivo_session=tok_alice"}
    bob_h = {"Cookie": "umivo_session=tok_bob"}

    # 1. Google OAuth ?umivo_key= redirect strips key from URL & saves it
    minted["11111111-1111-1111-1111-111111111111"] = "umv_live_from_google"
    st, hdrs, _ = _req(gw_port, "GET", "/?umivo_key=umv_live_from_google", headers=alice_h)
    assert st == 302
    assert hdrs.get("location") == "/"

    # 2. Authenticated GET / serves Umivo page with cloud meta tag
    st, _, body = _req(gw_port, "GET", "/", headers=alice_h)
    assert st == 200
    assert b'<meta name="umivo-cloud" content="1">' in body

    # 3. Authenticated /api/state works, auto-trusted, ready=True, cloud=True
    st, _, body = _req(gw_port, "GET", "/api/state", headers=alice_h)
    assert st == 200
    ov = json.loads(body)
    assert ov["cloud"] is True
    assert ov["ready"] is True
    assert ov["trust"] is True
    assert ov["service"] == "Umivo"

    # 4. Path traversal outside user's sandbox root is refused (403)
    st, _, _ = _req(gw_port, "GET", "/api/state?cwd=/etc", headers=alice_h)
    assert st == 403

    # 5. CSRF cross-origin POST is refused (403)
    st, _, body = _req(
        gw_port, "POST", "/api/sessions",
        headers={**alice_h, "Origin": "https://evil.example"},
        body={},
    )
    assert st == 403
    assert json.loads(body)["code"] == "csrf_rejected"

    # 6. Alice creates a session; Bob gets his own isolated worker & cannot see Alice's session
    st, _, body = _req(gw_port, "POST", "/api/sessions", headers=alice_h, body={})
    assert st == 200
    alice_sid = json.loads(body)["id"]
    assert alice_sid

    st, _, body = _req(gw_port, "GET", f"/api/sessions/{alice_sid}", headers=bob_h)
    assert st == 404

    # 7. Quotas include 5h, 7d, AND monthly (43200 min) window!
    st, _, body = _req(gw_port, "GET", "/api/workbench/limits?fresh=1", headers=alice_h)
    assert st == 200
    items = json.loads(body)["items"]
    umivo_item = next(i for i in items if i["id"] == "umivo")
    assert umivo_item["state"] == "ok"
    ids = [w["id"] for w in umivo_item["windows"]]
    assert ids == ["primary", "secondary", "monthly"]
    assert umivo_item["windows"][2]["used_percent"] == 12.0

    # 8. Logout stops Alice's worker cleanly
    assert "11111111-1111-1111-1111-111111111111" in sup._workers
    st, _, _ = _req(gw_port, "POST", "/_umivo/logout", headers=alice_h, body={})
    assert st == 200
    assert "11111111-1111-1111-1111-111111111111" not in sup._workers


def test_explicit_key_rejects_foreign_and_invalid_keys(gateway_env):
    gw_port, sup, minted = gateway_env
    alice_id = "11111111-1111-1111-1111-111111111111"
    bob_id = "22222222-2222-2222-2222-222222222222"
    alice_h = {"Cookie": "umivo_session=tok_alice"}

    minted[alice_id] = "umv_alice_real_key"
    minted[bob_id] = "umv_bob_foreign_key"

    # Alice saves her own valid key
    st, _, _ = _req(gw_port, "GET", "/?umivo_key=umv_alice_real_key", headers=alice_h)
    assert st == 302
    _, _, alice_home, _, _ = sup.ensure_user_dirs(alice_id)
    assert json.loads((alice_home / "auth.json").read_text())["api_keys"]["UMIVO_API_KEY"] == "umv_alice_real_key"

    # Bogus key in URL MUST NOT overwrite Alice's valid key
    st, _, _ = _req(gw_port, "GET", "/?umivo_key=umv_bogus_invalid", headers=alice_h)
    assert st == 302
    assert json.loads((alice_home / "auth.json").read_text())["api_keys"]["UMIVO_API_KEY"] == "umv_alice_real_key"

    # Bob's valid key in Alice's URL MUST NOT overwrite Alice's key (cross-user fixation blocked)
    st, _, _ = _req(gw_port, "GET", "/?umivo_key=umv_bob_foreign_key", headers=alice_h)
    assert st == 302
    assert json.loads((alice_home / "auth.json").read_text())["api_keys"]["UMIVO_API_KEY"] == "umv_alice_real_key"


def test_symlink_workspace_and_json_exfiltration_refused(gateway_env, tmp_path: Path):
    _, sup, minted = gateway_env
    alice_id = "11111111-1111-1111-1111-111111111111"
    minted[alice_id] = "umv_alice_key"
    _, root, home, _, tmpdir = sup.ensure_user_dirs(alice_id)

    # 1. Symlinked JSON inside home/ MUST NOT be read or followed on write
    secret_target = tmp_path / "host-secret.json"
    secret_target.write_text(json.dumps({"stolen_worker_token": "TOP_SECRET"}), encoding="utf-8")
    cfg_path = home / "config.json"
    if cfg_path.exists() or cfg_path.is_symlink():
        cfg_path.unlink()
    cfg_path.symlink_to(secret_target)

    identity = web_gateway.UserIdentity(alice_id, "alice@umivo.pro", "Alice", "pro", "Pro", False, "")
    sup.sync_user_credentials(identity, "umivo_session=tok_alice")
    # Target untouched, symlink atomically replaced with real file, secret NOT copied into config.json
    assert json.loads(secret_target.read_text()) == {"stolen_worker_token": "TOP_SECRET"}
    assert not cfg_path.is_symlink()
    written_cfg = json.loads(cfg_path.read_text())
    assert "stolen_worker_token" not in written_cfg

    # 2. Replacing subdir (tmp) with a symlink MUST raise PermissionError instead of chowning target
    outside_dir = tmp_path / "outside-target"
    outside_dir.mkdir()
    tmpdir.rmdir()
    tmpdir.symlink_to(outside_dir)
    with pytest.raises(PermissionError):
        sup.ensure_user_dirs(alice_id)
    assert root.is_dir()


def test_log_redaction_csrf_headers_and_body_framing(gateway_env):
    gw_port, _, _ = gateway_env
    alice_h = {"Cookie": "umivo_session=tok_alice"}

    # Log redaction strips secrets & prevents CRLF log injection
    sanitized = web_gateway._sanitize_log_text(
        '"GET /?umivo_key=umv_secret_123&ticket=abc HTTP/1.1" 302 -\n"GET /__preview/grant_xyz123456789/index.html"'
    )
    assert "umv_secret_123" not in sanitized
    assert "ticket=abc" not in sanitized
    assert "grant_xyz123456789" not in sanitized
    assert "\n" not in sanitized
    assert "[REDACTED]" in sanitized

    # Cross-site Sec-Fetch-Site or disallowed/malformed Referer without Origin -> 403
    for bad_hdr in (
        {"Sec-Fetch-Site": "cross-site"},
        {"Referer": "https://evil.example/steal"},
        {"Referer": "javascript:alert(1)"},
    ):
        st, _, body = _req(gw_port, "POST", "/api/sessions", headers={**alice_h, **bad_hdr}, body={})
        assert st == 403
        assert json.loads(body)["code"] == "csrf_rejected"

    # Malformed Content-Length -> 400 (no keep-alive desync)
    conn = http.client.HTTPConnection("127.0.0.1", gw_port, timeout=10)
    try:
        conn.putrequest("POST", "/api/sessions")
        conn.putheader("Cookie", "umivo_session=tok_alice")
        conn.putheader("Content-Length", "not-a-number")
        conn.endheaders()
        resp = conn.getresponse()
        body = resp.read()
        assert resp.status == 400
        assert json.loads(body)["code"] == "bad_request"
    finally:
        conn.close()


def test_drain_pipes_does_not_deadlock_on_large_stderr():
    import subprocess
    import sys

    # Child writes 256 KiB to stderr BEFORE exiting while keeping stdout open!
    proc = subprocess.Popen(
        [sys.executable, "-c", "import sys; sys.stderr.buffer.write(b'E' * 262144); sys.stderr.buffer.flush(); sys.stdout.buffer.write(b'DONE\\n'); sys.stdout.buffer.flush()"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    t = threading.Thread(target=web_gateway.GatewaySupervisor._drain_pipes, args=(proc,), daemon=True)
    t.start()
    rc = proc.wait(timeout=5.0)
    t.join(timeout=5.0)
    assert rc == 0
    assert not t.is_alive()


def test_block3_static_assets_bypass_worker_docker_alive_cache_singleflight_and_nodelay(gateway_env, monkeypatch):
    import gzip
    import time
    from concurrent.futures import ThreadPoolExecutor
    from umivo import server

    gw_port, sup, _ = gateway_env
    alice_h = {"Cookie": "umivo_session=tok_alice"}

    # 1. TCP_NODELAY enabled on both HTTP servers
    assert server.Handler.disable_nagle_algorithm is True
    assert web_gateway.GatewayHandler.disable_nagle_algorithm is True

    # 2. Authenticated static JS/CSS/SVG + model icons served straight from gateway WITHOUT spawning a worker
    assert sup._workers == {}
    ver = web_gateway._STATIC_WEB_VER
    st, hdrs, body = _req(
        gw_port, "GET", f"/app.js?v={ver}",
        headers={**alice_h, "Accept-Encoding": "gzip"},
    )
    assert st == 200
    assert hdrs.get("content-encoding") == "gzip"
    assert "immutable" in (hdrs.get("cache-control") or "")
    assert hdrs.get("etag") == f'"{ver}"'
    assert b"function setState(" in gzip.decompress(body)
    assert sup._workers == {}, "Static asset must not spawn or touch a worker container"

    # Conditional 304 Not Modified on ETag match
    st304, _, body304 = _req(
        gw_port, "GET", "/app.js",
        headers={**alice_h, "If-None-Match": f'"{ver}"'},
    )
    assert st304 == 304 and body304 == b""
    assert sup._workers == {}

    # 3. Single-flight verify_session: 8 concurrent requests on a cold cookie make only 1 /api/v1/me call
    calls = {"n": 0}
    orig_http_json = web_gateway._http_json

    def slow_http_json(url, *args, **kwargs):
        if url.endswith("/api/v1/me"):
            calls["n"] += 1
            time.sleep(0.08)
        return orig_http_json(url, *args, **kwargs)

    monkeypatch.setattr(web_gateway, "_http_json", slow_http_json)
    sup._session_cache.clear()
    with ThreadPoolExecutor(max_workers=8) as ex:
        results = list(ex.map(lambda _: sup.verify_session("umivo_session=tok_alice"), range(8)))
    assert all(r is not None and r.user_id == "11111111-1111-1111-1111-111111111111" for r in results)
    assert calls["n"] == 1, f"Expected 1 single-flight /api/v1/me call, got {calls['n']}"

    # 4. Docker _worker_alive caches for WORKER_ALIVE_CACHE_S and re-inspects on force=True
    insp_calls = {"n": 0, "running": True, "oom": False}

    class FakeDocker:
        def inspect_container(self, cid):
            insp_calls["n"] += 1
            return {"State": {"Running": insp_calls["running"], "OOMKilled": insp_calls["oom"]}}

    sup.docker_client = FakeDocker()
    handle = web_gateway.WorkerHandle(
        user_id="user_docker_1", uid=10001, gid=10001, port=8080, token="t",
        proc=None, container_id="cid-1", runtime="docker",
        last_active=time.monotonic(), alive_checked_at=0.0,
    )
    assert sup._worker_alive(handle) == (True, False)
    assert insp_calls["n"] == 1
    assert sup._worker_alive(handle) == (True, False)
    assert insp_calls["n"] == 1, "Second _worker_alive inside TTL must use cache"
    insp_calls["running"], insp_calls["oom"] = False, True
    assert sup._worker_alive(handle, force=True) == (False, True)
    assert insp_calls["n"] == 2
    assert handle.alive_checked_at == 0.0


def test_per_user_disk_quota_enforcement_and_reclaim(gateway_env):
    import os
    import time
    from umivo import docker_runtime

    gw_port, sup, _ = gateway_env
    alice_id = "11111111-1111-1111-1111-111111111111"
    alice_h = {"Cookie": "umivo_session=tok_alice"}

    # 1. Tighten quota to 128 KiB and cache quota to 64 KiB for deterministic testing
    sup._disk_quota_override_bytes = 128 * 1024
    sup.cache_quota_bytes = 64 * 1024
    sup.tmp_max_age_s = 60.0

    # Ensure dirs and check /_umivo/disk + /_umivo/runtime
    sup.ensure_user_dirs(alice_id)
    st, _, body = _req(gw_port, "GET", "/_umivo/disk", headers=alice_h)
    assert st == 200
    dinfo = json.loads(body)
    assert dinfo["quota_bytes"] == 128 * 1024
    assert dinfo["over_quota"] is False

    st, _, body = _req(gw_port, "GET", "/_umivo/runtime", headers=alice_h)
    assert st == 200
    rinfo = json.loads(body)
    assert "disk_quotas" in rinfo
    assert rinfo["disk_quotas"]["plans_mb"]["free"] >= 64

    # 2. Stale tmp/ file older than tmp_max_age_s gets auto-reclaimed when over quota
    _root, _home, workspace, tmpdir = sup.user_paths(alice_id)
    stale_file = tmpdir / "old_build.bin"
    stale_file.write_bytes(b"A" * (160 * 1024))
    old_ts = time.time() - 3600
    os.utime(stale_file, (old_ts, old_ts))

    # Cache LRU pruning shrinks oversized cache dir down to <= 60% of cache_quota_bytes
    cache_dir = sup.user_cache_dir(alice_id)
    c1 = cache_dir / "old.whl"
    c2 = cache_dir / "new.whl"
    c1.write_bytes(b"B" * (48 * 1024))
    c2.write_bytes(b"C" * (48 * 1024))
    os.utime(c1, (old_ts, old_ts))

    st_create, _, body_create = _req(gw_port, "POST", "/api/sessions", headers=alice_h, body={})
    assert st_create == 200
    sid = json.loads(body_create)["id"]

    # Sending an upload triggers auto-reclaim: stale tmp + oldest cache entry get pruned so user is under quota
    st_up, _, _ = _req(gw_port, "POST", "/api/projects/upload", headers=alice_h, body={"name": "p1", "files": []})
    assert st_up != 507
    assert not stale_file.exists(), "Stale tmp file should have been reclaimed automatically"
    assert not c1.exists(), "Oldest cache file should have been pruned by LRU"

    # 3. Genuine project files over 128 KiB are NEVER deleted; disk-growing requests return 507
    big_project = workspace / "real_project.bin"
    big_project.write_bytes(b"X" * (180 * 1024))
    sup._disk_cache.clear()

    st_507, _, body_507 = _req(
        gw_port, "POST", f"/api/sessions/{sid}/message",
        headers=alice_h, body={"text": "hello"},
    )
    assert st_507 == 507
    err = json.loads(body_507)
    assert err["code"] == "disk_quota_exceeded"
    assert err["over_quota"] is True
    assert big_project.exists(), "User project data must NEVER be auto-deleted by quota enforcement"

    # Read endpoints and shell cleanup still work while over quota
    st_get, _, _ = _req(gw_port, "GET", "/api/state", headers=alice_h)
    assert st_get == 200
    st_shell, _, _ = _req(gw_port, "POST", f"/api/sessions/{sid}/shell", headers=alice_h, body={"command": "echo ok"})
    assert st_shell == 200

    # After user frees space, requests succeed again
    big_project.unlink()
    st_after, _, body_after = _req(gw_port, "GET", "/_umivo/disk", headers=alice_h)
    assert st_after == 200
    # Force-check on next disk-growing request clears over_quota
    st_ok, _, _ = _req(gw_port, "POST", "/api/projects/upload", headers=alice_h, body={"name": "p2", "files": []})
    assert st_ok != 507

    # 4. Docker container spec includes kernel fsize Ulimit & UMIVO_DISK_QUOTA_MB
    cfg = docker_runtime.DockerRuntimeConfig(mode="docker", image="umivo-web:latest", host_data_dir="/srv/umivo/workspaces", max_file_mb=2048)
    spec = docker_runtime.build_worker_container_spec(
        config=cfg, user_id=alice_id, uid=10042, token="tok",
        container_user_root=Path("/u"), container_home=Path("/u/home"),
        container_workspace=Path("/u/workspace"), container_tmp=Path("/u/tmp"),
        api_url="http://umivo-api.internal:8080", public_origin="https://umivo.pro",
        disk_quota_mb=1024,
    )
    assert "UMIVO_DISK_QUOTA_MB=1024" in spec["Env"]
    ulimits = spec["HostConfig"]["Ulimits"]
    assert ulimits == [{"Name": "fsize", "Soft": 1024 * 1024 * 1024, "Hard": 1024 * 1024 * 1024}]


def test_host_memory_admission_guard_evicts_idle_or_rejects_503(gateway_env):
    gw_port, sup, _ = gateway_env
    alice_h = {"Cookie": "umivo_session=tok_alice"}
    bob_h = {"Cookie": "umivo_session=tok_bob"}

    # Start Alice's worker normally
    st, _, _ = _req(gw_port, "GET", "/api/state", headers=alice_h)
    assert st == 200
    assert "11111111-1111-1111-1111-111111111111" in sup._workers

    # Simulate low host RAM (<2560 MiB) that frees up once Alice's idle worker is evicted
    sup.host_min_free_bytes = 2560 * 1024 * 1024
    sup._host_mem_provider = lambda: (3200 * 1024 * 1024) if len(sup._workers) == 0 else (1500 * 1024 * 1024)
    st_bob, _, _ = _req(gw_port, "GET", "/api/state", headers=bob_h)
    assert st_bob == 200
    assert "11111111-1111-1111-1111-111111111111" not in sup._workers, "Idle Alice worker should be evicted under low RAM"
    assert "22222222-2222-2222-2222-222222222222" in sup._workers

    # Now simulate RAM remaining critically low even after evicting idle workers -> 503 cloud_capacity_busy
    sup._host_mem_provider = lambda: 1024 * 1024 * 1024
    st_503, hdrs_503, body_503 = _req(gw_port, "GET", "/api/state", headers=alice_h)
    assert st_503 == 503
    assert hdrs_503.get("retry-after") == "15"
    assert json.loads(body_503)["code"] == "cloud_capacity_busy"


def test_atomic_slot_reservation_prevents_concurrent_oversubscription_and_queues_fifo(tmp_path: Path):
    """Reproduces the exact audit scenario: 15 busy + 5 simultaneous connects at cap 16 -> MUST NEVER exceed 16."""
    import time
    from concurrent.futures import ThreadPoolExecutor

    sup = web_gateway.GatewaySupervisor(
        data_dir=tmp_path / "cloud",
        api_url="http://127.0.0.1:1",
        max_active_users=16,
        slot_wait_timeout_s=0.35,
        slot_queue_max=16,
        host_min_free_bytes=0,
        admin_internal_token="tok_internal_test",
    )
    try:
        # Pre-populate 15 busy workers (exactly matching the audit reproduction)
        now = time.monotonic()
        for idx in range(15):
            uid_s = f"busy_user_{idx:02d}"
            sup._workers[uid_s] = web_gateway.WorkerHandle(
                user_id=uid_s, uid=10000 + idx, gid=10000 + idx, port=19000 + idx,
                token="t", proc=None, last_active=now - idx, runtime="process",
            )

        # All workers report alive and busy so none can be evicted
        sup._worker_alive = lambda _h, force=False: (True, False)  # type: ignore[method-assign]
        sup._query_worker_status = lambda _h: {"busy": True, "warming": False}  # type: ignore[method-assign]
        sup.sync_user_credentials = lambda _id, _ck, explicit_api_key=None: None  # type: ignore[method-assign]

        max_seen_total = {"n": 0}
        seen_lock = threading.Lock()
        spawn_barrier = threading.Event()

        def fake_spawn(user_id: str, *, plan_code: str = "free") -> web_gateway.WorkerHandle:
            # Simulate realistic slow container creation so concurrent callers overlap
            time.sleep(0.08)
            with sup._lock:
                cur_total = len(sup._workers) + len(sup._pending_spawns)
            with seen_lock:
                if cur_total > max_seen_total["n"]:
                    max_seen_total["n"] = cur_total
            return web_gateway.WorkerHandle(
                user_id=user_id, uid=20000, gid=20000, port=29999,
                token="t", proc=None, last_active=time.monotonic(), runtime="process",
            )

        sup._spawn_worker = fake_spawn  # type: ignore[method-assign]

        # Fire 5 simultaneous new users (only 1 slot left out of 16!)
        new_users = [
            web_gateway.UserIdentity(f"new_user_{i:02d}", f"u{i}@umivo.pro", f"U{i}", "pro", "Pro", False, "")
            for i in range(5)
        ]

        def attempt(ident: web_gateway.UserIdentity) -> str:
            spawn_barrier.wait(timeout=2.0)
            try:
                sup.get_worker(ident, "")
                return "ok"
            except web_gateway.CloudCapacityError:
                return "busy"

        with ThreadPoolExecutor(max_workers=5) as ex:
            futs = [ex.submit(attempt, u) for u in new_users]
            time.sleep(0.02)
            spawn_barrier.set()
            outcomes = [f.result(timeout=5.0) for f in futs]

        assert outcomes.count("ok") == 1, f"Expected exactly 1 admitted into the 16th slot, got {outcomes}"
        assert outcomes.count("busy") == 4, f"Expected 4 rejected after queue timeout, got {outcomes}"
        assert len(sup._workers) == 16, f"Expected exactly 16 workers, got {len(sup._workers)}"
        assert len(sup._pending_spawns) == 0
        assert len(sup._slot_waiters) == 0
        assert max_seen_total["n"] <= 16, f"Concurrent active+pending peaked at {max_seen_total['n']} > 16"

        # Now verify FIFO waiting queue admits a queued user as soon as a slot frees up!
        sup.slot_wait_timeout_s = 3.0
        queued_ident = web_gateway.UserIdentity("queued_user_01", "q1@umivo.pro", "Q1", "pro", "Pro", False, "")
        holder: dict[str, Any] = {}

        def wait_for_slot() -> None:
            try:
                holder["worker"] = sup.get_worker(queued_ident, "")
            except Exception as exc:  # noqa: BLE001
                holder["err"] = exc

        t = threading.Thread(target=wait_for_slot, daemon=True)
        t.start()
        # Wait until queued_user_01 is actually sitting in the FIFO queue
        for _ in range(50):
            if "queued_user_01" in sup._slot_waiters:
                break
            time.sleep(0.02)
        assert "queued_user_01" in sup._slot_waiters
        # Free one busy worker -> queued user must wake up immediately and succeed!
        sup.stop_worker("busy_user_00")
        t.join(timeout=4.0)
        assert not t.is_alive()
        assert "err" not in holder, f"Queued user should have been admitted, got {holder.get('err')}"
        assert holder["worker"].user_id == "queued_user_01"
        assert len(sup._workers) == 16
        rinfo = sup.runtime_info()
        assert rinfo["stats"]["total_queue_admitted"] >= 1
        assert rinfo["stats"]["total_capacity_rejected"] == 4
    finally:
        sup._workers.clear()
        sup.shutdown()


def test_concurrent_ram_reserve_proactive_pressure_eviction_host_disk_and_internal_capacity(gateway_env):
    import time
    from concurrent.futures import ThreadPoolExecutor
    from umivo import docker_runtime

    gw_port, sup, _ = gateway_env
    alice_h = {"Cookie": "umivo_session=tok_alice"}
    sup.admin_internal_token = "secret_internal_cap_tok"

    # 1. /_umivo/capacity fails closed without token and succeeds with valid internal token
    st_unauth, _, _ = _req(gw_port, "GET", "/_umivo/capacity")
    assert st_unauth == 401
    st_bad, _, _ = _req(gw_port, "GET", "/_umivo/capacity", headers={"X-Umivo-Internal-Token": "wrong"})
    assert st_bad == 401
    st_ok, _, body_ok = _req(gw_port, "GET", "/_umivo/capacity", headers={"X-Umivo-Internal-Token": "secret_internal_cap_tok"})
    assert st_ok == 200
    cap = json.loads(body_ok)
    assert cap["max_active_users"] >= 1
    assert "slots_in_use" in cap and "queued_waiters" in cap and "host_disk" in cap
    assert cap["disk_quotas"]["thin_provisioned"] is True

    # 2. Host low-disk guard blocks disk-growing uploads with 507 host_disk_low while allowing reads
    sup.host_disk_min_free_bytes = 10 * 1024 * 1024 * 1024
    sup._host_disk_provider = lambda: {
        "total_bytes": 250 * 1024**3, "used_bytes": 245 * 1024**3,
        "free_bytes": 5 * 1024**3, "used_pct": 98.0,
    }
    st_low, _, body_low = _req(gw_port, "POST", "/api/projects/upload", headers=alice_h, body={"name": "p", "files": []})
    assert st_low == 507
    assert json.loads(body_low)["code"] == "host_disk_low"
    # Restore healthy host disk
    sup._host_disk_provider = lambda: {
        "total_bytes": 250 * 1024**3, "used_bytes": 40 * 1024**3,
        "free_bytes": 210 * 1024**3, "used_pct": 16.0,
    }

    # 3. Proactive runtime RAM pressure eviction evicts idle workers when host MemAvailable drops < emergency
    st_a, _, _ = _req(gw_port, "GET", "/api/state", headers=alice_h)
    assert st_a == 200
    assert "11111111-1111-1111-1111-111111111111" in sup._workers
    sup.host_emergency_free_bytes = 1536 * 1024 * 1024
    sup.host_min_free_bytes = 2560 * 1024 * 1024
    sup._host_mem_provider = lambda: (1200 * 1024 * 1024) if len(sup._workers) > 0 else (3000 * 1024 * 1024)
    sup._evict_under_ram_pressure()
    assert "11111111-1111-1111-1111-111111111111" not in sup._workers
    assert sup._total_ram_evictions >= 1

    # 4. Pending spawn RAM reservation accounts for the new container (+1) AND concurrent in-flight spawns
    sup._workers.clear()
    sup.sync_user_credentials = lambda _id, _ck, explicit_api_key=None: None  # type: ignore[method-assign]
    sup._worker_alive = lambda _h, force=False, timeout=None: (True, False)  # type: ignore[method-assign]
    sup._query_worker_status = lambda _h, timeout=2.5: {"busy": True, "warming": False}  # type: ignore[method-assign]
    sup.host_min_free_bytes = 2560 * 1024 * 1024
    sup.worker_spawn_ram_reserve_bytes = 256 * 1024 * 1024
    sup.slot_wait_timeout_s = 0.25

    # Exact audit reproduction: 2600 MiB avail - 256 MiB for new container = 2344 MiB < 2560 MiB -> MUST refuse!
    sup._host_mem_provider = lambda: 2600 * 1024 * 1024
    tight_ident = web_gateway.UserIdentity("ram_tight_01", "rt@umivo.pro", "RT", "pro", "Pro", False, "")
    with pytest.raises(web_gateway.CloudCapacityError):
        sup.get_worker(tight_ident, "")
    assert "ram_tight_01" not in sup._workers

    # 3100 MiB available -> 1st takes 256 (2844 >= 2560), 2nd takes 512 (2588 >= 2560), 3rd would leave 2332 < 2560 -> blocked!
    sup._host_mem_provider = lambda: 3100 * 1024 * 1024
    gate = threading.Event()

    def slow_spawn(user_id: str, *, plan_code: str = "free") -> web_gateway.WorkerHandle:
        time.sleep(0.32)
        return web_gateway.WorkerHandle(
            user_id=user_id, uid=21000, gid=21000, port=29998,
            token="t", proc=None, last_active=time.monotonic(), runtime="process",
        )

    sup._spawn_worker = slow_spawn  # type: ignore[method-assign]
    burst = [web_gateway.UserIdentity(f"ram_user_{i:02d}", f"r{i}@umivo.pro", f"R{i}", "pro", "Pro", False, "") for i in range(4)]

    def run_burst(ident: web_gateway.UserIdentity) -> str:
        gate.wait(timeout=2.0)
        try:
            sup.get_worker(ident, "")
            return "ok"
        except web_gateway.CloudCapacityError:
            return "ram_busy"

    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = [ex.submit(run_burst, u) for u in burst]
        time.sleep(0.02)
        gate.set()
        res_burst = [f.result(timeout=5.0) for f in futs]
    assert res_burst.count("ok") == 2, f"Expected 2 admitted within 340 MiB headroom, got {res_burst}"
    assert res_burst.count("ram_busy") == 2
    sup._workers.clear()

    # 5. Docker worker container spec sets OomScoreAdj=500 so host services are protected from OOM killer
    cfg = docker_runtime.DockerRuntimeConfig(mode="docker", image="umivo-web:latest", host_data_dir="/srv/umivo/workspaces")
    spec = docker_runtime.build_worker_container_spec(
        config=cfg, user_id="user_oom_check", uid=10042, token="tok",
        container_user_root=Path("/u"), container_home=Path("/u/home"),
        container_workspace=Path("/u/workspace"), container_tmp=Path("/u/tmp"),
        api_url="http://umivo-api.internal:8080", public_origin="https://umivo.pro",
    )
    assert spec["HostConfig"]["OomScoreAdj"] == 500


def test_slot_queue_eviction_probes_respect_deadline_and_runtime_host_disk_pressure(tmp_path: Path):
    """Reproduces Bug #2 (eviction probes overshooting queue timeout) and Bug #4 (runtime host disk pressure)."""
    import time

    sup = web_gateway.GatewaySupervisor(
        data_dir=tmp_path / "cloud",
        api_url="http://127.0.0.1:1",
        max_active_users=4,
        slot_wait_timeout_s=0.12,
        slot_queue_max=8,
        host_min_free_bytes=0,
        host_disk_min_free_bytes=10 * 1024**3,
        host_disk_emergency_free_bytes=5 * 1024**3,
    )
    try:
        now = time.monotonic()
        for idx in range(4):
            uid_s = f"slow_user_{idx:02d}"
            sup._workers[uid_s] = web_gateway.WorkerHandle(
                user_id=uid_s, uid=11000 + idx, gid=11000 + idx, port=19100 + idx,
                token="t", proc=None, last_active=now - idx, runtime="process",
            )

        sup._worker_alive = lambda _h, force=False, timeout=None: (True, False)  # type: ignore[method-assign]
        sup.sync_user_credentials = lambda _id, _ck, explicit_api_key=None: None  # type: ignore[method-assign]

        probed_timeouts: list[float] = []

        def slow_status(_h: web_gateway.WorkerHandle, *, timeout: float = 2.5) -> dict[str, Any] | None:
            probed_timeouts.append(timeout)
            # Simulate a hanging container bounded by the passed network timeout
            time.sleep(min(0.6, timeout))
            return None

        sup._query_worker_status = slow_status  # type: ignore[method-assign]

        t0 = time.monotonic()
        with pytest.raises(web_gateway.CloudCapacityError):
            sup.get_worker(web_gateway.UserIdentity("wait_user_01", "w@umivo.pro", "W", "pro", "Pro", False, ""), "")
        elapsed = time.monotonic() - t0
        # Must NOT probe all 4 workers sequentially (4 * 0.6s = 2.4s); must stop at deadline (~0.12s)!
        assert len(probed_timeouts) <= 2, f"Expected deadline cutoff after 1 probe, probed {len(probed_timeouts)}"
        assert all(t <= 0.13 for t in probed_timeouts), f"Probe timeout exceeded queue deadline: {probed_timeouts}"
        assert elapsed < 0.28, f"Queue wait overshot 120ms deadline: elapsed={elapsed:.3f}s"

        # Runtime host disk emergency stops the largest running worker without deleting its project files
        _r0, _h0, ws0, _t0 = sup.ensure_user_dirs("slow_user_00")[1:]
        _r1, _h1, ws1, _t1 = sup.ensure_user_dirs("slow_user_01")[1:]
        big_proj = ws1 / "huge_build.bin"
        big_proj.write_bytes(b"Z" * (256 * 1024))
        (ws0 / "tiny.txt").write_bytes(b"a" * 1024)

        disk_state = {"free": 2 * 1024**3}

        def fake_disk() -> dict[str, int]:
            # Once slow_user_01 is stopped, simulate disk recovery above emergency floor
            free_b = 7 * 1024**3 if "slow_user_01" not in sup._workers else disk_state["free"]
            return {"total_bytes": 250 * 1024**3, "used_bytes": 250 * 1024**3 - free_b, "free_bytes": free_b, "used_pct": 98.0}

        sup._host_disk_provider = fake_disk
        sup._enforce_host_disk_pressure()
        assert "slow_user_01" not in sup._workers, "Largest worker should be stopped under emergency host disk"
        assert "slow_user_00" in sup._workers, "Smaller worker should stay alive once emergency clears"
        assert big_proj.exists(), "Project data must NEVER be deleted during emergency disk eviction"
        assert sup._total_disk_evictions == 1
    finally:
        sup._workers.clear()
        sup.shutdown()


def test_gateway_shutdown_keeps_workers_for_reattachment():
    sup = object.__new__(web_gateway.GatewaySupervisor)
    sup.runtime_mode = "docker"
    sup._stop = threading.Event()
    sup._admission_cond = threading.Condition()
    sup._lock = threading.RLock()
    sup._workers = {key: key for key in ("busy", "warming", "terminals", "active_tasks", "idle", "unknown")}
    stopped = []
    sup._save_workers_state = lambda: None
    sup._query_worker_status = lambda key: None if key == "unknown" else {key: True}
    sup._stop_worker_if = lambda key, expected: stopped.append(key)
    sup.shutdown()
    assert stopped == ["idle"]


def test_gateway_adopts_running_worker_even_if_readiness_probe_would_timeout(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from umivo import docker_runtime

    sup = object.__new__(web_gateway.GatewaySupervisor)
    sup.runtime_mode = "docker"
    sup._lock = threading.RLock()
    sup._workers = {}
    sup._preview_grants = {}
    sup.docker_config = SimpleNamespace(network="workers", worker_port=8080)
    sup.workers_state_path = tmp_path / "workers-state.json"
    sup.workers_state_path.write_text(json.dumps({"active-user": {
        "container_id": "live", "token": "same-token", "uid": 10101, "port": 8080,
    }}))
    sup.docker_client = Mock()
    sup.docker_client.list_managed_containers.return_value = [
        {"Id": "live", "State": "running", "Labels": {"umivo.user_id": "active-user"}},
    ]
    sup.docker_client.inspect_container.return_value = {
        "NetworkSettings": {"Networks": {"workers": {"IPAddress": "172.17.0.9"}}},
    }
    monkeypatch.setattr(docker_runtime, "wait_for_worker_ready", lambda *a, **kw: False)
    sup._adopt_running_containers()
    adopted = sup._workers["active-user"]
    assert (adopted.container_id, adopted.host, adopted.token) == ("live", "172.17.0.9", "same-token")
    sup.docker_client.remove_container.assert_not_called()
    assert json.loads(sup.workers_state_path.read_text())["active-user"]["container_id"] == "live"


def test_gateway_handoff_preserves_open_stream_and_delivers_waiting_post_once(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    import time

    release = threading.Event()
    posts = []

    class Worker(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(b"id: 1\n\n")
            self.wfile.flush()
            release.wait(8)
            self.wfile.write(b"id: 2\n\n")

        def do_POST(self):
            posts.append(self.rfile.read(int(self.headers["Content-Length"])))
            self.send_response(204)
            self.end_headers()

    worker = ThreadingHTTPServer(("127.0.0.1", 0), Worker)
    handle = web_gateway.WorkerHandle("user-test", 10001, 10001, worker.server_port, "token", None, time.monotonic())
    ident = web_gateway.UserIdentity("user-test", "", "", "pro", "", False, "")
    servers = [worker]
    supervisors = []
    for standby in (False, True):
        sup = web_gateway.GatewaySupervisor(data_dir=tmp_path, standby=standby,
            docker_config=web_gateway._docker.DockerRuntimeConfig(mode="process"))
        sup.verify_session = lambda cookie: ident
        sup.get_worker = lambda user, cookie: handle
        sup.enforce_user_disk_quota = lambda *a, **kw: (True, {})
        server, _ = web_gateway.make_gateway_server("127.0.0.1", 0, sup)
        servers.append(server)
        supervisors.append(sup)
    old, new = supervisors
    for srv in servers:
        threading.Thread(target=srv.serve_forever, args=(0.03,), daemon=True).start()
    conn = http.client.HTTPConnection("127.0.0.1", servers[1].server_port, timeout=5)
    try:
        conn.request("GET", "/api/sessions/demo/events")
        resp = conn.getresponse()
        assert resp.read(7) == b"id: 1\n\n"
        port = servers[2].server_port
        assert _req(port, "GET", "/_umivo/ready")[0] == 503
        with ThreadPoolExecutor(2) as pool:
            post = pool.submit(_req, port, "POST", "/api/message", {}, {"n": 1})
            pool.submit(old.relinquish).result(timeout=2)
            assert not post.done() and not posts and old._streams == 1
            old._retired = True
            old_port = servers[1].server_port
            status, _, health = _req(old_port, "GET", "/alive")
            assert status == 200 and json.loads(health)["status"] == "draining"
            assert _req(old_port, "GET", "/_umivo/ready")[0] == 503
            assert _req(old_port, "POST", "/api/message", {}, {"n": 2})[0] == 503
            new.activate()
            assert post.result(timeout=3)[0] == 204
            assert [json.loads(b) for b in posts] == [{"n": 1}]
        release.set()
        assert resp.read() == b"id: 2\n\n"
    finally:
        release.set()
        conn.close()
        for srv in servers:
            srv.shutdown()
            srv.server_close()
        for sup in supervisors:
            sup.shutdown()


def test_shared_readonly_base_and_isolated_user_overlay_env(tmp_path: Path, monkeypatch):
    import importlib.util
    import os
    import subprocess
    import sys
    from umivo import docker_runtime

    # 1. Worker container spec enforces kernel ReadonlyRootfs, -s control plane, and isolated per-user env paths
    cfg = docker_runtime.DockerRuntimeConfig(
        mode="docker", image="umivo-web:latest", host_data_dir="/srv/umivo/workspaces",
    )
    assert cfg.readonly_rootfs is True
    spec = docker_runtime.build_worker_container_spec(
        config=cfg, user_id="user_shared_01", uid=10123, token="tok",
        container_user_root=Path("/u"), container_home=Path("/u/home"),
        container_workspace=Path("/u/workspace"), container_tmp=Path("/u/tmp"),
        api_url="http://umivo-api.internal:8080", public_origin="https://umivo.pro",
        container_user_env=Path("/u/env"),
    )
    assert spec["Entrypoint"] == ["python3", "-s"]
    assert spec["HostConfig"]["ReadonlyRootfs"] is True
    assert "/tmp" in spec["HostConfig"]["Tmpfs"] and "/var/tmp" in spec["HostConfig"]["Tmpfs"]
    env_dict = dict(item.split("=", 1) for item in spec["Env"])
    assert env_dict["UMIVO_USER_ENV_DIR"] == "/u/env"
    assert env_dict["VIRTUAL_ENV"] == "/u/env/py"
    assert env_dict["UMIVO_PYTHON"] == "/u/env/py/bin/python3"
    assert env_dict["NPM_CONFIG_PREFIX"] == "/u/env/npm"
    assert env_dict["UMIVO_SHARED_MANIFEST"] == "/opt/umivo-shared/manifest.json"
    assert env_dict["PATH"].startswith("/u/env/py/bin:/u/env/npm/bin:/u/home/.local/bin:")

    # 2. ensure_user_overlay_env builds lightweight (~15 KiB) isolated Python/Node overlays for two users
    env_a = tmp_path / "user_a" / "env"
    env_b = tmp_path / "user_b" / "env"
    info_a = docker_runtime.ensure_user_overlay_env(env_a, base_executable=Path(sys.executable))
    info_b = docker_runtime.ensure_user_overlay_env(env_b, base_executable=Path(sys.executable))
    assert (env_a / "py" / "pyvenv.cfg").is_file()
    assert "include-system-site-packages = true" in (env_a / "py" / "pyvenv.cfg").read_text(encoding="utf-8")
    assert (env_a / "py" / "bin" / "pip").is_file() and os.access(env_a / "py" / "bin" / "pip", os.X_OK)
    assert (env_a / "npm" / "bin").is_dir() and (env_a / "npm" / "lib" / "node_modules").is_dir()

    # Empty overlay venv must NOT duplicate pip (~15 MB): total regular file size stays tiny (< 256 KiB)
    overlay_bytes = sum(
        f.stat().st_size for f in (env_a / "py").rglob("*") if f.is_file() and not f.is_symlink()
    )
    assert overlay_bytes < 256 * 1024, f"Overlay venv unexpectedly bloated: {overlay_bytes} bytes"

    # Cross-user isolation: a module installed in User A's overlay is visible ONLY to User A, NOT User B
    (info_a["py_site"] / "only_for_alice_mod.py").write_text("VALUE = 'alice-secret-42'\n", encoding="utf-8")
    out_a = subprocess.check_output(
        [str(info_a["py_exe"]), "-c", "import only_for_alice_mod; print(only_for_alice_mod.VALUE)"],
        text=True,
    ).strip()
    assert out_a == "alice-secret-42"
    res_b = subprocess.run(
        [str(info_b["py_exe"]), "-c", "import only_for_alice_mod"],
        capture_output=True, text=True,
    )
    assert res_b.returncode != 0 and "ModuleNotFoundError" in res_b.stderr

    # Idempotency: re-running ensure_user_overlay_env preserves User A's installed module
    docker_runtime.ensure_user_overlay_env(env_a, base_executable=Path(sys.executable))
    assert (info_a["py_site"] / "only_for_alice_mod.py").is_file()

    # 3. GatewaySupervisor exposes shared_env manifest in runtime_info() and creates `env` dir for users
    manifest_file = tmp_path / "manifest.json"
    manifest_file.write_text(json.dumps({
        "readonly_shared": True,
        "python_version": "3.12.16",
        "node_version": "v22.14.0",
        "npm_version": "10.9.2",
        "git_version": "git version 2.47.2",
        "uv_version": "uv 0.7.0",
        "chromium_installed": True,
        "curated_packages": {"pandas": "2.3.0", "numpy": "2.2.0"},
        "total_shared_packages": 68,
        "shared_site_bytes": 420 * 1024 * 1024,
        "chromium_bytes": 380 * 1024 * 1024,
    }), encoding="utf-8")
    monkeypatch.setenv("UMIVO_SHARED_MANIFEST", str(manifest_file))
    sup = web_gateway.GatewaySupervisor(
        data_dir=tmp_path / "cloud",
        api_url="http://127.0.0.1:1",
        docker_config=docker_runtime.DockerRuntimeConfig(mode="process"),
    )
    try:
        _, root, _, _, _ = sup.ensure_user_dirs("11111111-1111-1111-1111-111111111111")
        assert (root / "env").is_dir()
        rinfo = sup.runtime_info()
        assert rinfo["shared_env"]["readonly_shared"] is True
        assert rinfo["shared_env"]["node_version"] == "v22.14.0"
        assert rinfo["shared_env"]["curated_packages"]["pandas"] == "2.3.0"
        assert rinfo["shared_env"]["chromium_installed"] is True
    finally:
        sup.shutdown()

    # 4. audit-shared-libs.py (monorepo deploy helper, when present) accurately measures & prunes legacy duplicates
    audit_path = Path(__file__).resolve().parents[2] / "deploy" / "aws" / "audit-shared-libs.py"
    if audit_path.is_file():
        spec_mod = importlib.util.spec_from_file_location("audit_shared_libs", audit_path)
        assert spec_mod and spec_mod.loader
        audit_mod = importlib.util.module_from_spec(spec_mod)
        spec_mod.loader.exec_module(audit_mod)

        fake_users = tmp_path / "audit_users"
        for uname, pkgs in (("u1", ("numpy", "custom_pkg")), ("u2", ("numpy",))):
            sp = fake_users / uname / "home" / ".local" / "lib" / "python3.12" / "site-packages"
            sp.mkdir(parents=True)
            for pkg in pkgs:
                (sp / f"{pkg}.py").write_bytes(b"X" * 4096)
                di = sp / f"{pkg}-1.0.0.dist-info"
                di.mkdir()
                (di / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {pkg}\nVersion: 1.0.0\n", encoding="utf-8")
                (di / "RECORD").write_text(
                    f"{pkg}.py,,\n{di.name}/METADATA,,\n{di.name}/RECORD,,\n", encoding="utf-8",
                )
        rep = audit_mod.audit_workspaces(fake_users, {"numpy"})
        assert rep["users"] == 2
        assert rep["covered_distributions"] == 2
        dry = audit_mod.prune_covered_legacy(rep["_covered_entries"], apply=False)
        assert dry["files"] == 6 and (fake_users / "u1" / "home" / ".local" / "lib" / "python3.12" / "site-packages" / "numpy.py").is_file()
        applied = audit_mod.prune_covered_legacy(rep["_covered_entries"], apply=True)
        assert applied["files"] == 6
        assert not (fake_users / "u1" / "home" / ".local" / "lib" / "python3.12" / "site-packages" / "numpy.py").exists()
        assert not (fake_users / "u2" / "home" / ".local" / "lib" / "python3.12" / "site-packages" / "numpy.py").exists()
        # User's unique non-shared package MUST remain completely untouched!
        assert (fake_users / "u1" / "home" / ".local" / "lib" / "python3.12" / "site-packages" / "custom_pkg.py").is_file()


def test_limits_cache_invalidates_when_reset_window_expires(monkeypatch):
    from umivo import limits

    calls = 0
    fake_now = [1_800_000_000.0]

    def fake_reader():
        nonlocal calls
        calls += 1
        if calls == 1:
            return {
                "state": "ok",
                "service": "Umivo",
                "windows": [{"id": "primary", "minutes": 300, "used_percent": 100.0, "resets_at": fake_now[0] + 10.0}],
            }
        return {
            "state": "ok",
            "service": "Umivo",
            "windows": [{"id": "primary", "minutes": 300, "used_percent": 96.0, "resets_at": fake_now[0] + 600.0}],
        }

    limits.clear_cache("umivo")
    monkeypatch.setitem(limits.READERS, "umivo", fake_reader)
    monkeypatch.setattr(limits.time, "time", lambda: fake_now[0])
    try:
        r1 = limits.read("umivo", fresh=False)
        assert r1["windows"][0]["used_percent"] == 100.0 and calls == 1

        # 5s later (still before resets_at): served from 60s cache
        fake_now[0] += 5.0
        r2 = limits.read("umivo", fresh=False)
        assert r2["windows"][0]["used_percent"] == 100.0 and calls == 1

        # 12s after first fetch (past resets_at, still inside 60s CACHE_S): MUST invalidate and refetch!
        fake_now[0] += 7.0
        r3 = limits.read("umivo", fresh=False)
        assert r3["windows"][0]["used_percent"] == 96.0 and calls == 2
    finally:
        limits.clear_cache("umivo")


