"""Regression tests for natural streaming, scoped git_root deduplication, and TLS connection prewarming."""
from __future__ import annotations

import subprocess
import time
from pathlib import Path

from fakes import FakeResponses, say
from umivo import session
from umivo.runtime import providers
from umivo.server import Hub


def _init_repo(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=path, check=True)


def test_context_block_and_hub_deduplicate_git_root_without_permanent_cache(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    sub = repo / "pkg"
    _init_repo(repo)
    sub.mkdir()
    (repo / "AGENTS.md").write_text("Follow rules.\n", encoding="utf-8")
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("UMIVO_HOME", str(tmp_path / "home"))
    session.set_trust(repo, True)

    calls: list[list[str]] = []
    real_run = subprocess.run

    def spy_run(cmd, *args, **kwargs):
        if isinstance(cmd, (list, tuple)) and "rev-parse" in cmd and "--show-toplevel" in cmd:
            calls.append(list(cmd))
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(session.subprocess, "run", spy_run)

    # context_block normally invoked git_root in environment(), project_files(), skills(), and memory_project().
    calls.clear()
    ctx = session.context_block(sub, project=True)
    assert f"git repository: {repo.resolve()}" in ctx
    assert len(calls) == 1, f"expected 1 git rev-parse in context_block, got {len(calls)}"

    # Hub.overview() checks trust(), project_key(), and git_root() — must also run git once.
    hub = Hub(sub)
    calls.clear()
    ov = hub.overview(sub)
    assert ov["git"] is True
    assert ov["trust"] is True
    assert len(calls) == 1, f"expected 1 git rev-parse in overview, got {len(calls)}"

    # Creation and submission are separate operations. Each resolves the root once.
    calls.clear()
    ctrl = hub.create(sub)
    assert len(calls) == 1, f"expected 1 git rev-parse in Hub.create, got {len(calls)}"
    ctx2 = session.context_block(sub, project=True, chat_dir=ctrl.dir)
    assert f"git repository: {repo.resolve()}" in ctx2
    assert len(calls) == 2

    # No permanent cache: a folder that becomes a git repo later is discovered immediately.
    fresh_dir = tmp_path / "later"
    fresh_dir.mkdir()
    assert session.git_root(fresh_dir) is None
    _init_repo(fresh_dir)
    assert session.git_root(fresh_dir) == fresh_dir.resolve()


def test_prewarm_connection_populates_pool_and_reuses_socket(tmp_path):
    srv = FakeResponses([[say("ok")]])
    try:
        with providers._PROVIDER_POOL_LOCK:
            providers._PROVIDER_POOL.clear()
            providers._PREWARM_LAST.clear()
            providers._PREWARM_INFLIGHT.clear()

        # Loopback is skipped by default so tests never trigger background connections unexpectedly.
        assert providers.prewarm_connection(srv.url) is False
        # Explicitly allowing loopback prewarms one idle TCP socket with 0 HTTP requests.
        assert providers.prewarm_connection(srv.url, allow_loopback=True) is True
        deadline = time.monotonic() + 3.0
        pooled = False
        while time.monotonic() < deadline:
            with providers._PROVIDER_POOL_LOCK:
                if any(bucket for bucket in providers._PROVIDER_POOL.values()):
                    pooled = True
                    break
            time.sleep(0.02)
        assert pooled, "prewarm_connection did not add a warm socket to _PROVIDER_POOL"
        assert len(srv.requests) == 0, "prewarm_connection must send 0 HTTP requests"
        # Second call sees the already-warm socket and is a fast no-op.
        assert providers.prewarm_connection(srv.url, allow_loopback=True) is False
    finally:
        with providers._PROVIDER_POOL_LOCK:
            for bucket in providers._PROVIDER_POOL.values():
                for _, conn in bucket:
                    providers._close_quietly(conn)
            providers._PROVIDER_POOL.clear()
        srv.close()


def test_is_pooled_socket_stale_handles_tls13_post_handshake_ticket(monkeypatch):
    import ssl

    class _FakeSSLSocket:
        def __init__(self, behavior):
            self._behavior = behavior
            self._timeout = 10.0

        def fileno(self):
            return 42

        def pending(self):
            return 0

        def gettimeout(self):
            return self._timeout

        def settimeout(self, t):
            self._timeout = t

        def recv(self, n):
            if isinstance(self._behavior, BaseException):
                raise self._behavior
            return self._behavior

    monkeypatch.setattr(providers.ssl, "SSLSocket", _FakeSSLSocket)
    monkeypatch.setattr(providers.select, "select", lambda r, w, e, t: (r, [], []))

    # TLS 1.3 post-handshake NewSessionTicket -> OpenSSL consumes it and raises SSLWantReadError -> alive!
    alive = _FakeSSLSocket(ssl.SSLWantReadError("want read"))
    assert providers._is_pooled_socket_stale(alive) is False
    assert alive.gettimeout() == 10.0

    # Peer closed (EOF) -> stale!
    eof = _FakeSSLSocket(b"")
    assert providers._is_pooled_socket_stale(eof) is True
    assert eof.gettimeout() == 10.0

    # Unexpected stray application data on idle keep-alive socket -> stale!
    stray = _FakeSSLSocket(b"X")
    assert providers._is_pooled_socket_stale(stray) is True



def test_git_root_refreshed_between_creation_and_first_send(tmp_path, monkeypatch):
    parent = tmp_path / "parent"
    sub = parent / "sub"
    _init_repo(parent)
    sub.mkdir()
    (parent / "AGENTS.md").write_text("Parent-only rules", encoding="utf-8")
    session.save_setting("api_base", "http://127.0.0.1:9")
    session.set_trust(parent, True)
    ctrl = Hub(sub).create(sub)
    _init_repo(sub)
    (sub / "AGENTS.md").write_text("Nested rules", encoding="utf-8")
    texts = []

    def submit(text, *args, **kwargs):
        texts.append(text)
        return "replied", "ok"

    monkeypatch.setattr(ctrl.agent, "submit", submit)
    assert ctrl.turn("Which project?", [])
    assert f"git repository: {sub.resolve()}" in texts[0]
    assert "Nested rules" in texts[0]
    assert "Parent-only rules" not in texts[0]


def test_invalid_api_port_does_not_break_overview(tmp_path):
    for url in ("https://example.invalid:bad/v1", "https://example.invalid:70000/v1", "https://[broken"):
        assert providers.prewarm_connection(url) is False
    session.save_setting("api_base", "https://example.invalid:bad/v1")
    hub = Hub(tmp_path)
    assert hub.overview(tmp_path)["version"]
    session.set_trust(tmp_path, True)
    ctrl = hub.create(tmp_path)
    assert hub.controller(ctrl.dir.name) is ctrl


def test_unavailable_prewarm_thread_leaves_no_inflight_entry(monkeypatch):
    def unavailable(self):
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(providers.threading.Thread, "start", unavailable)
    key = ("http", "127.0.0.1", 41237)
    assert not providers.prewarm_connection("http://127.0.0.1:41237", allow_loopback=True)
    assert key not in providers._PREWARM_INFLIGHT
    assert key not in providers._PREWARM_LAST
