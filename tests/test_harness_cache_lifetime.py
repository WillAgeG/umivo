"""Concurrent reads, short-lived sessions, and provider failures. No live network."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import gc
from pathlib import Path
import threading
import time
from types import SimpleNamespace
import weakref

import pytest

from umivo import control, server, session, ui
from umivo.runtime import keepalive


def test_session_churn_releases_locks_and_closed_controllers(tmp_path, monkeypatch):
    # Closing must wake the watcher without waiting for the next poll.
    monkeypatch.setattr(control, "WATCH_EVERY_S", 60)
    session.set_trust(tmp_path, True)
    hub = server.Hub(tmp_path)
    hub.max_cached_controllers = 2
    try:
        for i in range(250):
            with pytest.raises(server.ApiError):
                hub.controller(f"no-session-{i}")
        ids = [session.create(tmp_path, interactive=True, web=True).name for _ in range(8)]
        first = hub.controller(ids[0])
        ref = weakref.ref(first)
        del first
        for sid in ids[1:]:
            hub.controller(sid)
        deadline = time.monotonic() + 2
        while ref() is not None and time.monotonic() < deadline:
            gc.collect()
            time.sleep(.02)
        assert ref() is None
        assert len(hub.controllers) == len(hub._controller_access) == 2
        assert not hub._ctrl_locks
        with ThreadPoolExecutor(max_workers=8) as pool:
            opened = list(pool.map(hub.controller, [ids[0]] * 16))
        assert all(c is opened[0] and not c.closed for c in opened)
    finally:
        for controller in hub.controllers.values():
            controller.close()


def test_remote_autocomplete_deduplicates_and_bounds_cached_paths(tmp_path, monkeypatch):
    hub = server.Hub(tmp_path)
    calls = []

    def fetch(host, path):
        calls.append(path)
        if path == "/work":
            time.sleep(.05)
        return ["one.py", "two.py"]

    monkeypatch.setattr(server.remote, "parse", lambda raw: SimpleNamespace(host="local-fixture", path=raw))
    monkeypatch.setattr(server.remotehost, "list_files", fetch)
    with ThreadPoolExecutor(max_workers=8) as pool:
        assert list(pool.map(lambda _: hub._remote_files(Path("/work"), "one"), range(8))) == [["one.py"]] * 8
    assert len(calls) == 1
    for n in range(60):
        hub._remote_files(Path(f"/test-{n}"), "two")
    assert len(hub._files_cache) <= server.FILE_CACHE_LIMIT
    hub._remote_files(Path("/work"), "one")
    assert len(calls) == 62


def test_model_list_coalesces_fetches_but_allows_independent_connections(monkeypatch):
    cfg = {"provider": "openai-chat", "api_base": "https://a.example/v1", "auth": "none"}
    other = {**cfg, "api_base": "https://b.example/v1"}
    calls = []
    started, release = threading.Event(), threading.Event()

    def fetch(config):
        calls.append(config["api_base"])
        if config["api_base"] == cfg["api_base"]:
            started.set()
            assert release.wait(5)
        return [config["api_base"]]

    monkeypatch.setattr(ui, "_fetch_models", fetch)
    with ThreadPoolExecutor(max_workers=10) as pool:
        try:
            pending = [pool.submit(ui.models_now, cfg) for _ in range(8)]
            assert started.wait(2)
            assert pool.submit(ui.models_now, other).result(2) == [other["api_base"]]
        finally:
            release.set()
        results = [f.result(2) for f in pending]
    assert calls.count(cfg["api_base"]) == 1
    results[0].clear()
    assert results[1] == ui.models_now(cfg) == [cfg["api_base"]]
    assert ui.offered_models(cfg, refresh=True) == [cfg["api_base"]]
    assert calls.count(cfg["api_base"]) == 2


def test_invalidated_fetch_cannot_repopulate_catalog_or_badges(monkeypatch):
    cfg = {"provider": "openai-chat", "api_base": "https://catalog.example/v1", "auth": "none"}
    started, release = threading.Event(), threading.Event()

    def fetch(*args):
        if not started.is_set():
            started.set()
            assert release.wait(5)
            return [{"slug": "old", "default": True, "badge": "old"}]
        return [{"slug": "new", "default": True, "badge": "new"}]

    monkeypatch.setattr(ui.auth, "list_models", fetch)
    with ThreadPoolExecutor(max_workers=2) as pool:
        old = pool.submit(ui.models_now, cfg)
        try:
            assert started.wait(2)
            ui.invalidate_models_cache(cfg)
            assert pool.submit(ui.models_now, cfg).result(2) == ["new"]
        finally:
            release.set()
        with pytest.raises(LookupError, match="connection changed"):
            old.result(2)
    assert ui.models_now(cfg) == ["new"]
    assert ui.model_badges(cfg) == {"new": "new"}
    assert ui.default_model_for(cfg) == "new"


@pytest.mark.parametrize("data", [b"", b"bad json", b'{"error":{"message":"failed"}}', b'{"usage":{}}',
                                  b'{"usage":{"input_tokens":"bad"}}',
                                  b'{"usage":{"input_tokens":10,"prompt_cache_hit_tokens":11}}'])
def test_unconfirmed_ping_does_not_prolong_cache_lifetime(data, monkeypatch):
    monkeypatch.setattr(keepalive, "build_ping_request", lambda ag: ("fixture", {}, {}))
    records = []
    agent = SimpleNamespace(meta={"last_cache_warm_at": 123}, cfg={}, save_meta=lambda: None,
                            journal=lambda kind, **fields: records.append((kind, fields)))
    res = keepalive.send_keepalive_ping(agent, threading.Event(), transport=lambda *a: (200, data))
    assert not res["ok"]
    assert agent.meta == {"last_cache_warm_at": 123}
    assert records[-1][1]["ok"] is False


def test_new_session_does_not_block_existing_sessions(tmp_path, monkeypatch):
    session.set_trust(tmp_path, True)
    hub = server.Hub(tmp_path)
    existing = hub.create(tmp_path)
    started, release = threading.Event(), threading.Event()
    real = server.Controller

    def slow(*args, **kwargs):
        started.set()
        assert release.wait(5)
        return real(*args, **kwargs)

    monkeypatch.setattr(server, "Controller", slow)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            try:
                new = pool.submit(hub.create, tmp_path)
                assert started.wait(2)
                assert pool.submit(hub.controller, existing.dir.name).result(2) is existing
            finally:
                release.set()
            assert new.result(2) is not existing
    finally:
        for ctrl in hub.controllers.values():
            ctrl.close()


def test_folder_index_expires_and_releases_locks(monkeypatch):
    monkeypatch.setattr(server, "_index_cache", {})
    monkeypatch.setattr(server, "_ssh_home", lambda host: "/home")
    calls = []
    monkeypatch.setattr(server, "_index_ssh", lambda host, home: calls.append(host) or [host])
    assert server._index_for("first", warm=True) == []
    assert server._index_for("first") == ["first"]
    assert calls == ["first"]
    server._index_cache[server._index_key("first")] = (time.time() - server.INDEX_TTL - 1, ["stale"])
    assert server._index_for("first") == ["first"]
    assert calls == ["first", "first"]
    for i in range(50):
        server._index_for(str(i))
    assert len(server._index_cache) <= server.FILE_CACHE_LIMIT
    assert not server._index_locks


@pytest.mark.parametrize("limit, expected", [(0, 0), (3, 1)])
def test_inflight_respects_zero_limit_and_stops_on_cold_prefix(limit, expected, monkeypatch):
    agent = SimpleNamespace(cfg={"cache_keepalive_max_inflight_pings": limit}, meta={})
    worker = keepalive.InFlightKeepAlive(agent)
    monkeypatch.setattr(worker, "_should_start", lambda: True)
    monkeypatch.setattr(worker, "_wait_or_cancel", lambda seconds: False)
    monkeypatch.setattr(keepalive, "send_keepalive_ping",
                        lambda *a, **kw: {"ok": True, "input_tokens": 20000, "cached_tokens": 0})
    with worker:
        if worker._thread:
            worker._thread.join(2)
    assert worker.pings_sent == expected
    assert worker.stop_reason == ("cache_miss" if expected else None)


def test_failed_ping_setup_does_not_kill_worker(monkeypatch):
    def fail(agent):
        raise ValueError("unavailable provider")

    monkeypatch.setattr(keepalive, "build_ping_request", fail)
    records = []
    agent = SimpleNamespace(meta={}, journal=lambda kind, **fields: records.append(fields))
    result = keepalive.send_keepalive_ping(agent, threading.Event())
    assert result["ok"] is False
    assert result["stop_reason"] == records[-1]["stop_reason"] == "request_error"
    assert not agent.meta


def test_failed_warmup_wakes_reader_and_allows_retry(monkeypatch):
    cfg = {"provider": "openai-chat", "api_base": "https://warm.example/v1", "auth": "none"}
    started, release, joined = threading.Event(), threading.Event(), threading.Event()
    calls = []

    def fetch(config):
        calls.append(config)
        if len(calls) == 1:
            started.set()
            assert release.wait(5)
            raise LookupError("temporary error")
        return ["available"]

    monkeypatch.setattr(ui, "_fetch_models", fetch)
    monkeypatch.setattr(ui, "WARM", True)
    ui.warm_models(cfg)
    try:
        assert started.wait(2)
        pending = ui._models_inflight[ui.models_key(cfg)]
        wait = pending.result

        def result():
            joined.set()
            return wait(timeout=3)

        monkeypatch.setattr(pending, "result", result)
        with ThreadPoolExecutor(max_workers=1) as pool:
            try:
                reader = pool.submit(ui.models_now, cfg)
                assert joined.wait(2)
            finally:
                release.set()
            with pytest.raises(LookupError, match="temporary error"):
                reader.result(2)
    finally:
        release.set()
    assert ui.models_now(cfg) == ["available"]
    assert len(calls) == 2


def test_catalog_limit_evicts_matching_metadata(monkeypatch):
    monkeypatch.setattr(ui, "_MODEL_CACHE_LIMIT", 3)
    monkeypatch.setattr(ui.auth, "list_models", lambda *args: [{"slug": "one", "badge": "new", "default": True}])
    for n in range(10):
        cfg = {"provider": "openai-chat", "api_base": f"https://host{n}.example/v1", "auth": "none"}
        assert ui.models_now(cfg) == ["one"]
    assert len(ui._models_seen) == 3
    assert ui._models_seen.keys() == ui._model_badges_seen.keys() == ui._model_default_seen.keys()
    assert not ui._models_inflight
