"""Tests for Docker container isolation, busy-aware gateway supervision, setup.sh secret masking,
and background cloud task + PR/MR workflows."""
from __future__ import annotations

import http.server
import json
import os
import socketserver
import subprocess
import threading
import time
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from umivo import cloud_tasks, docker_runtime, server, web_gateway


# ---------------------------------------------------------------------------
# 1. Mock Docker Engine over real Unix Domain Socket
# ---------------------------------------------------------------------------

class _UnixHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    address_family = socketserver.socket.AF_UNIX
    daemon_threads = True


class _MockDockerState:
    def __init__(self) -> None:
        self.networks: set[str] = set()
        self.containers: dict[str, dict[str, Any]] = {}
        self.created_specs: list[dict[str, Any]] = []
        self.removed: list[str] = []


def _start_mock_docker_socket(sock_path: Path) -> tuple[_UnixHTTPServer, _MockDockerState]:
    state = _MockDockerState()

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args: object) -> None:
            pass

        def _send(self, status: int, body: Any) -> None:
            if body is None:
                raw = b""
                ctype = "text/plain"
            elif isinstance(body, str):
                raw = body.encode("utf-8")
                ctype = "text/plain"
            else:
                raw = json.dumps(body).encode("utf-8")
                ctype = "application/json"
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            if raw:
                self.wfile.write(raw)

        def _body_json(self) -> dict[str, Any]:
            n = int(self.headers.get("Content-Length") or "0")
            if n <= 0:
                return {}
            return json.loads(self.rfile.read(n).decode("utf-8"))

        def do_GET(self) -> None:
            if self.path == "/_ping":
                self._send(200, "OK")
                return
            if self.path.startswith("/networks/"):
                name = self.path.split("/networks/", 1)[1]
                if name in state.networks:
                    self._send(200, {"Name": name})
                else:
                    self._send(404, {"message": "not found"})
                return
            if self.path.startswith("/containers/json"):
                items = [
                    {
                        "Id": cid,
                        "State": "running" if info["running"] else "exited",
                        "Labels": info["spec"].get("Labels", {}),
                    }
                    for cid, info in state.containers.items()
                ]
                self._send(200, items)
                return
            if self.path.startswith("/containers/") and self.path.endswith("/json"):
                key = self.path[len("/containers/"):-len("/json")]
                found = state.containers.get(key)
                if found is None:
                    for info in state.containers.values():
                        if info["name"] == key:
                            found = info
                            break
                if found is None:
                    self._send(404, {"message": "no such container"})
                    return
                self._send(200, {
                    "Id": found["id"],
                    "State": {"Running": found["running"], "OOMKilled": found["oom"]},
                    "NetworkSettings": {
                        "Networks": {
                            found["spec"]["HostConfig"]["NetworkMode"]: {"IPAddress": found["ip"]},
                        }
                    },
                })
                return
            self._send(404, {"message": "unknown"})

        def do_POST(self) -> None:
            if self.path == "/networks/create":
                body = self._body_json()
                state.networks.add(str(body.get("Name") or ""))
                self._send(201, {"Id": "net_1"})
                return
            if self.path.startswith("/containers/create"):
                body = self._body_json()
                name = self.path.split("name=", 1)[1] if "name=" in self.path else f"c{len(state.containers)}"
                cid = f"cid_{len(state.containers) + 1:04d}"
                state.created_specs.append(body)
                state.containers[cid] = {
                    "id": cid,
                    "name": name,
                    "spec": body,
                    "running": False,
                    "oom": False,
                    "ip": "172.28.0.10",
                }
                self._send(201, {"Id": cid})
                return
            if self.path.startswith("/containers/") and self.path.endswith("/start"):
                cid = self.path[len("/containers/"):-len("/start")]
                if cid in state.containers:
                    state.containers[cid]["running"] = True
                    self._send(204, None)
                    return
                self._send(404, {"message": "not found"})
                return
            if self.path.startswith("/containers/") and "/stop" in self.path:
                cid = self.path[len("/containers/"):].split("/stop", 1)[0]
                if cid in state.containers:
                    state.containers[cid]["running"] = False
                    self._send(204, None)
                    return
                self._send(404, {"message": "not found"})
                return
            self._send(404, {"message": "unknown"})

        def do_DELETE(self) -> None:
            if self.path.startswith("/containers/"):
                cid = self.path[len("/containers/"):].split("?", 1)[0]
                state.removed.append(cid)
                state.containers.pop(cid, None)
                self._send(204, None)
                return
            self._send(404, {"message": "unknown"})

    srv = _UnixHTTPServer(str(sock_path), Handler)
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    return srv, state


def test_docker_container_spec_enforces_cgroups_security_and_caches(tmp_path: Path):
    cfg = docker_runtime.DockerRuntimeConfig(
        mode="docker",
        image="umivo-web:latest",
        network="umivo-workers-net",
        host_data_dir="/srv/umivo/workspaces",
        worker_port=8080,
        memory_mb=2048,
        memory_swap_mb=3072,
        cpus=1.5,
        pids_limit=512,
        tmpfs_mb=512,
        shm_mb=256,
    )
    root = Path("/srv/umivo/workspaces/users/user-abc")
    spec = docker_runtime.build_worker_container_spec(
        config=cfg,
        user_id="user-abc",
        uid=12345,
        token="secret-worker-token",
        container_user_root=root,
        container_home=root / "home",
        container_workspace=root / "workspace",
        container_tmp=root / "tmp",
        api_url="http://umivo-api.internal:8080",
        public_origin="https://umivo.pro",
    )

    assert spec["Image"] == "umivo-web:latest"
    assert spec["User"] == "12345:12345"
    assert spec["Entrypoint"] == ["python3"]
    assert spec["Cmd"][:2] == ["-m", "umivo.web_worker"]
    hc = spec["HostConfig"]
    assert hc["Memory"] == 2048 * 1024 * 1024
    assert hc["MemorySwap"] == 3072 * 1024 * 1024
    assert hc["NanoCpus"] == 1_500_000_000
    assert hc["PidsLimit"] == 512
    assert hc["CapDrop"] == ["ALL"]
    assert "no-new-privileges:true" in hc["SecurityOpt"]
    assert hc["NetworkMode"] == "umivo-workers-net"
    assert "/tmp" in hc["Tmpfs"] and "size=512m" in hc["Tmpfs"]["/tmp"]
    assert hc["Binds"] == [
        "/srv/umivo/workspaces/users/user-abc:/srv/umivo/workspaces/users/user-abc:rw",
        "/srv/umivo/workspaces/caches/user-abc:/cache:rw",
    ]
    env_dict = dict(item.split("=", 1) for item in spec["Env"])
    assert env_dict["PIP_CACHE_DIR"] == "/cache/pip"
    assert env_dict["NPM_CONFIG_CACHE"] == "/cache/npm"
    assert env_dict["CARGO_HOME"] == "/cache/cargo"
    assert env_dict["UV_CACHE_DIR"] == "/cache/uv"
    assert spec["Labels"]["umivo.managed"] == "1"
    assert spec["Labels"]["umivo.user_id"] == "user-abc"


def test_docker_engine_client_lifecycle_and_oom_detection(tmp_path: Path):
    import shutil
    import tempfile

    sock_dir = Path(tempfile.mkdtemp(dir="/tmp", prefix="umv-dk-"))
    sock_path = sock_dir / "d.sock"
    srv, state = _start_mock_docker_socket(sock_path)
    try:
        client = docker_runtime.DockerEngineClient(str(sock_path))
        assert client.ping() is True
        client.ensure_network("umivo-workers-net")
        assert "umivo-workers-net" in state.networks

        cfg = docker_runtime.DockerRuntimeConfig(
            mode="docker",
            socket_path=str(sock_path),
            image="umivo-web:latest",
            network="umivo-workers-net",
            host_data_dir=str(tmp_path),
        )
        sup = web_gateway.GatewaySupervisor(
            data_dir=tmp_path / "cloud",
            api_url="http://127.0.0.1:9999",
            docker_config=cfg,
            docker_client=client,
        )
        try:
            assert sup.runtime_mode == "docker"
            info = sup.runtime_info()
            assert info["runtime"] == "docker"
            assert info["limits"]["memory_mb"] == 2048

            with patch.object(docker_runtime, "wait_for_worker_ready", return_value=True):
                handle = sup._spawn_worker("user-docker-1")
                assert handle.runtime == "docker"
                assert handle.host == "172.28.0.10"
                assert handle.container_id is not None
                with sup._lock:
                    sup._workers[handle.user_id] = handle
                sup._save_workers_state()

                alive, oom = sup._worker_alive(handle)
                assert alive is True and oom is False

                # Simulate OOMKill inside container
                state.containers[handle.container_id]["running"] = False
                state.containers[handle.container_id]["oom"] = True
                # A failed request must bypass the liveness cache and observe OOM immediately.
                assert sup._worker_alive(handle) == (True, False)
                alive2, oom2 = sup._worker_alive(handle, force=True)
                assert alive2 is False and oom2 is True

                sup.stop_worker("user-docker-1")
                assert handle.container_id in state.removed
        finally:
            sup.shutdown()
    finally:
        srv.shutdown()
        srv.server_close()
        shutil.rmtree(sock_dir, ignore_errors=True)


def test_busy_worker_is_protected_from_idle_reap_and_lru_eviction(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(web_gateway, "MAX_ACTIVE_USERS", 1)
    monkeypatch.setattr(web_gateway, "WORKER_IDLE_S", 1)
    sup = web_gateway.GatewaySupervisor(
        data_dir=tmp_path / "cloud",
        api_url="http://127.0.0.1:9999",
        docker_config=docker_runtime.DockerRuntimeConfig(mode="process"),
    )
    try:
        class FakeProc:
            pid = 999999
            def poll(self):
                return None

        busy_handle = web_gateway.WorkerHandle(
            user_id="user-busy-1",
            uid=10001,
            gid=10001,
            port=59999,
            token="tok",
            proc=FakeProc(),  # type: ignore[arg-type]
            last_active=time.monotonic() - 3600.0,  # idle HTTP for 1 hour (laptop closed!)
            started_at=time.monotonic() - 600.0,
        )
        with sup._lock:
            sup._workers["user-busy-1"] = busy_handle

        stopped: list[str] = []
        def stop(uid):
            stopped.append(uid)
            sup._workers.pop(uid)

        monkeypatch.setattr(sup, "stop_worker", stop)
        monkeypatch.setattr(sup, "slot_wait_timeout_s", 0)
        monkeypatch.setattr(sup, "_effective_ram_ok_locked", lambda: (True, None))
        monkeypatch.setattr(sup, "_query_worker_status", lambda h, **kw: {"ok": True, "busy": True, "active_tasks": 1})
        with pytest.raises(web_gateway.CloudCapacityError):
            sup._reserve_slot("user-other-2")
        assert not stopped and not sup._pending_spawns

        monkeypatch.setattr(sup, "_query_worker_status", lambda h, **kw: {"ok": True, "busy": False, "active_tasks": 0})
        sup._reserve_slot("user-other-2")
        assert stopped == ["user-busy-1"]
        assert sup._pending_spawns == {"user-other-2"}
        sup._release_slot_reservation("user-other-2")
    finally:
        sup.shutdown()


def test_setup_script_injects_cache_and_masks_secrets(tmp_path: Path):
    ok, out = cloud_tasks.run_setup_script(
        'echo "VAR=$APP_MODE SECRET=$DB_PASS CACHE=$PIP_CACHE_DIR"',
        tmp_path,
        env_vars={"APP_MODE": "staging"},
        secret_vars={"DB_PASS": "super-secret-pg-password-99"},
        cache_enabled=True,
    )
    assert ok is True
    assert "VAR=staging" in out
    assert "SECRET=***" in out
    assert "super-secret-pg-password-99" not in out
    assert "CACHE=" in out and "/pip" in out


def test_connect_environment_and_push_pr_workflow(tmp_path: Path, monkeypatch):
    home = tmp_path / "home"
    ws = tmp_path / "workspace"
    remote_bare = tmp_path / "remote.git"
    seed_repo = tmp_path / "seed"
    home.mkdir()
    ws.mkdir()

    # Initialize a real bare git repository with an initial commit
    subprocess.run(["git", "init", "--bare", str(remote_bare)], check=True, capture_output=True)
    subprocess.run(["git", "init", str(seed_repo)], check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=seed_repo, check=True)
    subprocess.run(["git", "config", "user.email", "test@umivo.pro"], cwd=seed_repo, check=True)
    (seed_repo / "README.md").write_text("# Demo\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=seed_repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=seed_repo, check=True, capture_output=True)
    subprocess.run(["git", "branch", "-M", "main"], cwd=seed_repo, check=True)
    subprocess.run(["git", "remote", "add", "origin", str(remote_bare)], cwd=seed_repo, check=True)
    subprocess.run(["git", "push", "-u", "origin", "main"], cwd=seed_repo, check=True, capture_output=True)

    monkeypatch.setenv("UMIVO_HOME", str(home))
    monkeypatch.setenv("UMIVO_WEB_CLOUD", "1")
    monkeypatch.setenv("UMIVO_WEB_SANDBOX_ROOT", str(ws))

    # Clone directly into workspace via fake API client + real git push to bare remote
    cloned_dir = ws / "demo-repo"
    subprocess.run(["git", "clone", str(remote_bare), str(cloned_dir)], check=True, capture_output=True)
    subprocess.run(["git", "checkout", "-b", "umivo/fix-123"], cwd=cloned_dir, check=True, capture_output=True)
    (cloned_dir / "feature.txt").write_text("hello cloud\n", encoding="utf-8")

    # Verify save/lookup project env link works without dirtying the repo
    cloud_tasks.save_project_env_link(
        cloned_dir,
        {
            "environment_id": "env-1",
            "connection_id": "conn-1",
            "provider": "gitlab",
            "host": "gitlab.umivo.pro",
            "repo_full_name": "umivo/demo",
            "repo_url": "https://gitlab.umivo.pro/umivo/demo.git",
            "default_branch": "main",
        },
    )
    link = cloud_tasks.lookup_project_env_link(cloned_dir)
    assert link is not None and link["environment_id"] == "env-1"
    assert not (cloned_dir / ".umivo-env.json").exists()

    mgr = cloud_tasks.CloudTaskManager(api_client=cloud_tasks.CloudApiClient("http://127.0.0.1:1", "umv_test"))
    captured_pr: dict[str, Any] = {}

    def fake_create_pr(**kwargs: Any) -> str:
        captured_pr.update(kwargs)
        return "https://gitlab.umivo.pro/umivo/demo/-/merge_requests/7"

    with patch.object(cloud_tasks, "create_remote_pr_or_mr", side_effect=fake_create_pr):
        pr_url = mgr._maybe_commit_push_and_pr(
            work_dir=cloned_dir,
            env_data={
                "provider": "gitlab",
                "host": "gitlab.umivo.pro",
                "repo_full_name": "umivo/demo",
                "default_branch": "main",
                "git_token": "glpat-secret-token-xyz",
                "git_username": "oauth2",
                "git_auth_kind": "pat",
            },
            branch="umivo/fix-123",
            prompt="Add feature file",
            summary="Added feature.txt",
        )

    assert pr_url == "https://gitlab.umivo.pro/umivo/demo/-/merge_requests/7"
    assert captured_pr["provider"] == "gitlab"
    assert captured_pr["host"] == "gitlab.umivo.pro"
    assert captured_pr["head_branch"] == "umivo/fix-123"
    assert captured_pr["base_branch"] == "main"

    # Verify branch actually landed in the bare remote!
    branches = subprocess.run(["git", "branch", "-a"], cwd=remote_bare, capture_output=True, text=True, check=True).stdout
    assert "umivo/fix-123" in branches


def test_docker_runtime_validation_and_ready_retry(tmp_path: Path, monkeypatch):
    import http.client

    monkeypatch.setenv("UMIVO_WORKER_MEMORY_MB", "not-an-int")
    monkeypatch.setenv("UMIVO_WORKER_CPUS", "nan")
    cfg = docker_runtime.DockerRuntimeConfig.from_env(tmp_path)
    assert cfg.memory_mb == 2048
    assert cfg.cpus == 1.5

    root = tmp_path / "users" / "bad"
    with pytest.raises(ValueError):
        docker_runtime.build_worker_container_spec(
            config=cfg,
            user_id="../escape",
            uid=12345,
            token="tok",
            container_user_root=root,
            container_home=root / "home",
            container_workspace=root / "workspace",
            container_tmp=root / "tmp",
            api_url="http://umivo-api.internal:8080",
            public_origin="https://umivo.pro",
        )

    attempts = {"n": 0}

    class _FlakyConn:
        def __init__(self, host: str, port: int, timeout: float = 2.0) -> None:
            pass

        def request(self, *a: Any, **kw: Any) -> None:
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise http.client.RemoteDisconnected("worker still booting")

        def getresponse(self) -> Any:
            return type("Resp", (), {"status": 200, "read": lambda self: b"{}"})()

        def close(self) -> None:
            pass

    with patch.object(http.client, "HTTPConnection", _FlakyConn):
        assert docker_runtime.wait_for_worker_ready("127.0.0.1", 8080, "tok", timeout_s=2.0) is True
    assert attempts["n"] == 2
