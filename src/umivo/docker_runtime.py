"""Docker Engine API client and isolated per-user container runtime for Umivo Cloud.

Uses Python's standard library (`http.client` over `/var/run/docker.sock`) so `umivo-web`
spawns hardened sibling containers per user with cgroups v2 limits, dropped capabilities,
per-user volume/cache isolation, isolated worker networking, and restart adoption.
"""
from __future__ import annotations

import hashlib
import http.client
import json
import math
import os
import re
import shlex
import socket
import sys
import time
import urllib.parse
import venv
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_SAFE_USER_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,80}$")
_MAX_DOCKER_RESP_BYTES = 16 * 1024 * 1024
DEFAULT_SHARED_MANIFEST_PATH = "/opt/umivo-shared/manifest.json"
_PIP_SHIM_MARKER = "# umivo-pip-shim"


def safe_close(conn: Any) -> None:
    try:
        conn.close()
    except Exception:  # noqa: BLE001
        pass


def _env_int(name: str, default: int, lo: int, hi: int | None = None) -> int:
    raw = (os.environ.get(name) or "").strip()
    try:
        parsed = int(raw) if raw else default
    except ValueError:
        parsed = default
    val = max(lo, parsed)
    return min(hi, val) if hi is not None else val


def _quote(seg: str) -> str:
    return urllib.parse.quote(seg, safe="")


def _err_msg(data: Any) -> str:
    return str(data.get("message") if isinstance(data, dict) else data)


class DockerError(RuntimeError):
    def __init__(self, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.status = status


class UnixHTTPConnection(http.client.HTTPConnection):
    """HTTP/1.1 connection over a local Unix domain socket (Docker Engine API)."""

    def __init__(self, socket_path: str, timeout: float = 15.0) -> None:
        super().__init__("localhost", timeout=timeout)
        self._socket_path = socket_path

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.settimeout(self.timeout)
            sock.connect(self._socket_path)
        except Exception:
            sock.close()
            raise
        self.sock = sock


@dataclass(frozen=True)
class DockerRuntimeConfig:
    mode: str = "auto"  # "auto" | "docker" | "process"
    socket_path: str = "/var/run/docker.sock"
    image: str = ""
    network: str = "umivo-workers-net"
    host_data_dir: str = ""
    worker_port: int = 8080
    memory_mb: int = 2048
    memory_swap_mb: int = 3072
    cpus: float = 1.5
    pids_limit: int = 512
    tmpfs_mb: int = 512
    shm_mb: int = 256
    max_file_mb: int = 2048
    oom_score_adj: int = 500
    readonly_rootfs: bool = True

    @classmethod
    def from_env(cls, default_data_dir: Path) -> "DockerRuntimeConfig":
        mode = (os.environ.get("UMIVO_WORKER_RUNTIME") or "auto").strip().lower()
        if mode not in ("auto", "docker", "process"):
            mode = "auto"
        mem = _env_int("UMIVO_WORKER_MEMORY_MB", 2048, 256)
        try:
            raw_cpus = float(os.environ.get("UMIVO_WORKER_CPUS") or "1.5")
            cpus = max(0.25, raw_cpus) if math.isfinite(raw_cpus) else 1.5
        except ValueError:
            cpus = 1.5
        raw_ro = (os.environ.get("UMIVO_WORKER_READONLY_ROOTFS") or "1").strip().lower()
        readonly_rootfs = raw_ro not in ("0", "false", "no", "off")
        return cls(
            mode=mode,
            socket_path=(os.environ.get("UMIVO_DOCKER_SOCKET") or "/var/run/docker.sock").strip(),
            image=(os.environ.get("UMIVO_WORKER_IMAGE") or "").strip(),
            network=(os.environ.get("UMIVO_WORKER_NETWORK") or "umivo-workers-net").strip(),
            host_data_dir=(os.environ.get("UMIVO_HOST_DATA_DIR") or str(default_data_dir)).strip().rstrip("/"),
            worker_port=_env_int("UMIVO_WORKER_PORT", 8080, 1024, 65535),
            memory_mb=mem,
            memory_swap_mb=_env_int("UMIVO_WORKER_MEMORY_SWAP_MB", max(mem, int(mem * 1.5)), mem),
            cpus=cpus,
            pids_limit=_env_int("UMIVO_WORKER_PIDS_LIMIT", 512, 64),
            tmpfs_mb=_env_int("UMIVO_WORKER_TMPFS_MB", 512, 64),
            shm_mb=_env_int("UMIVO_WORKER_SHM_MB", 256, 64),
            max_file_mb=_env_int("UMIVO_WORKER_MAX_FILE_MB", 2048, 64),
            oom_score_adj=_env_int("UMIVO_WORKER_OOM_SCORE_ADJ", 500, 0, 1000),
            readonly_rootfs=readonly_rootfs,
        )


class DockerEngineClient:
    """Minimal stdlib-only Docker Engine HTTP API client over Unix socket."""

    def __init__(self, socket_path: str = "/var/run/docker.sock", timeout: float = 20.0) -> None:
        self.socket_path = socket_path
        self.timeout = timeout

    def request(
        self, method: str, path: str, *, body: dict[str, Any] | None = None, timeout: float | None = None,
    ) -> tuple[int, Any]:
        conn = UnixHTTPConnection(self.socket_path, timeout=timeout or self.timeout)
        headers: dict[str, str] = {"Host": "docker"}
        raw: bytes | None = None
        if body is not None:
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers.update({"Content-Type": "application/json", "Content-Length": str(len(raw))})
        try:
            conn.request(method, path, body=raw, headers=headers)
            resp = conn.getresponse()
            data, status = resp.read(_MAX_DOCKER_RESP_BYTES + 1), int(resp.status)
            if len(data) > _MAX_DOCKER_RESP_BYTES:
                raise DockerError(f"Docker response too large ({self.socket_path})", status)
        except (OSError, http.client.HTTPException) as exc:
            raise DockerError(f"Docker socket error ({self.socket_path}): {exc}") from exc
        finally:
            safe_close(conn)

        if not data:
            return status, None
        text = data.decode("utf-8", "replace")
        try:
            return status, json.loads(text)
        except ValueError:
            return status, text

    def ping(self) -> bool:
        try:
            st, body = self.request("GET", "/_ping", timeout=3.0)
            return st == 200 and str(body).strip() == "OK"
        except DockerError:
            return False

    def ensure_network(self, name: str) -> None:
        if self.request("GET", f"/networks/{_quote(name)}")[0] == 200:
            return
        st, data = self.request("POST", "/networks/create", body={
            "Name": name, "Driver": "bridge", "CheckDuplicate": True, "Labels": {"umivo.managed": "1"},
        })
        if st not in (200, 201, 409):
            raise DockerError(f"Failed to ensure Docker network {name!r}: {data}", st)

    def create_container(self, name: str, spec: dict[str, Any]) -> str:
        qs = urllib.parse.urlencode({"name": name})
        st, data = self.request("POST", f"/containers/create?{qs}", body=spec, timeout=30.0)
        if st not in (200, 201) or not isinstance(data, dict) or not data.get("Id"):
            raise DockerError(f"Docker create container {name!r} failed: {_err_msg(data)}", st)
        return str(data["Id"])

    def start_container(self, cid: str) -> None:
        st, data = self.request("POST", f"/containers/{_quote(cid)}/start", timeout=30.0)
        if st not in (204, 304):
            raise DockerError(f"Docker start container {cid[:12]} failed: {_err_msg(data)}", st)

    def inspect_container(self, cid: str, *, timeout: float | None = None) -> dict[str, Any] | None:
        st, data = self.request("GET", f"/containers/{_quote(cid)}/json", timeout=timeout if timeout is not None else 10.0)
        if st == 404:
            return None
        if st != 200 or not isinstance(data, dict):
            raise DockerError(f"Docker inspect {cid[:12]} failed: {data}", st)
        return data

    def stop_container(self, cid: str, timeout_s: int = 5) -> None:
        t = max(1, int(timeout_s))
        st, _ = self.request("POST", f"/containers/{_quote(cid)}/stop?t={t}", timeout=float(t) + 10.0)
        if st not in (204, 304, 404):
            raise DockerError(f"Docker stop {cid[:12]} failed (status {st})", st)

    def remove_container(self, cid: str, *, force: bool = True) -> None:
        st, _ = self.request("DELETE", f"/containers/{_quote(cid)}?force={'1' if force else '0'}&v=1", timeout=20.0)
        if st not in (204, 404):
            raise DockerError(f"Docker remove {cid[:12]} failed (status {st})", st)

    def list_managed_containers(self, *, only_running: bool = False) -> list[dict[str, Any]]:
        params = {
            "all": "0" if only_running else "1",
            "filters": json.dumps({"label": ["umivo.managed=1", "umivo.role=worker"]}),
        }
        st, data = self.request("GET", "/containers/json?" + urllib.parse.urlencode(params), timeout=10.0)
        if st != 200 or not isinstance(data, list) or any(not isinstance(item, dict) for item in data):
            raise DockerError("Docker could not list managed workers", st)
        return data


def worker_container_name(user_id: str) -> str:
    return f"umivo-worker-{hashlib.sha256(user_id.encode('utf-8')).hexdigest()[:16]}"


def cache_env_vars(cache_dir: str) -> dict[str, str]:
    base = cache_dir.rstrip("/")
    return {
        "UMIVO_CACHE_DIR": base, "PIP_CACHE_DIR": f"{base}/pip", "UV_CACHE_DIR": f"{base}/uv",
        "NPM_CONFIG_CACHE": f"{base}/npm", "YARN_CACHE_FOLDER": f"{base}/yarn", "PNPM_STORE_DIR": f"{base}/pnpm",
        "CARGO_HOME": f"{base}/cargo", "GOPATH": f"{base}/go", "GOMODCACHE": f"{base}/go/pkg/mod",
        "XDG_CACHE_HOME": f"{base}/xdg",
    }


def read_shared_env_manifest(path: str | Path = DEFAULT_SHARED_MANIFEST_PATH) -> dict[str, Any] | None:
    """Read the build-time manifest describing read-only shared runtimes & libraries in the base image."""
    p = Path(path)
    try:
        if not p.is_file():
            return None
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _pyvenv_cfg_matches(cfg_path: Path, expected_home: Path, expected_ver_prefix: str) -> bool:
    try:
        text = cfg_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    kv: dict[str, str] = {}
    for line in text.splitlines():
        if "=" in line:
            k, _, v = line.partition("=")
            kv[k.strip().lower()] = v.strip()
    if kv.get("include-system-site-packages", "").lower() != "true":
        return False
    if kv.get("home") != str(expected_home):
        return False
    ver = kv.get("version", "")
    return ver == expected_ver_prefix or ver.startswith(expected_ver_prefix + ".")


def ensure_user_overlay_env(
    env_dir: Path,
    *,
    allow_python_venv: bool = True,
    base_executable: Path | None = None,
) -> dict[str, Path]:
    """Initialize a lightweight per-user writable overlay environment (`py` venv + `npm` prefix).

    The Python overlay uses `--system-site-packages --without-pip` (~15 KiB on disk) plus tiny
    `pip`/`pip3` shims so all shared libraries from the read-only base image are inherited with
    zero per-user duplication, while user-installed delta packages stay isolated inside `env_dir/py`.
    """
    env_dir = Path(env_dir)
    npm_dir = env_dir / "npm"
    for d in (env_dir, npm_dir, npm_dir / "bin", npm_dir / "lib" / "node_modules"):
        d.mkdir(parents=True, exist_ok=True)
    result: dict[str, Path] = {"env_dir": env_dir, "npm_dir": npm_dir, "npm_bin": npm_dir / "bin"}

    # Only create the PEP 405 overlay venv when running directly on the base system Python
    # (never nest on top of a dev/pytest virtualenv where sys.base_prefix lacks umivo).
    is_base_py = base_executable is not None or (sys.prefix == sys.base_prefix)
    if not allow_python_venv or not is_base_py:
        return result

    exe = Path(base_executable or sys.executable)
    py_ver = f"{sys.version_info[0]}.{sys.version_info[1]}"
    py_dir = env_dir / "py"
    py_bin = py_dir / "bin"
    py_exe = py_bin / "python3"
    py_site = py_dir / "lib" / f"python{py_ver}" / "site-packages"
    cfg_path = py_dir / "pyvenv.cfg"

    needs_create = (
        not cfg_path.is_file()
        or not py_exe.exists()
        or not py_site.is_dir()
        or not _pyvenv_cfg_matches(cfg_path, exe.parent, py_ver)
    )
    if needs_create:
        if base_executable is None:
            venv.create(py_dir, system_site_packages=True, clear=False, symlinks=True, with_pip=False)
        else:
            # Explicit base_executable override (used in isolated tests)
            builder = venv.EnvBuilder(system_site_packages=True, clear=False, symlinks=True, with_pip=False)
            builder.create(py_dir)

    quoted_py = shlex.quote(str(py_exe))
    shim_body = f"#!/bin/sh\n{_PIP_SHIM_MARKER}\nexec {quoted_py} -m pip \"$@\"\n"
    for shim_name in ("pip", "pip3"):
        shim_path = py_bin / shim_name
        write_shim = not shim_path.exists()
        if not write_shim:
            try:
                write_shim = _PIP_SHIM_MARKER in shim_path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                write_shim = False
        if write_shim:
            shim_path.write_text(shim_body, encoding="utf-8")
            os.chmod(shim_path, 0o755)

    result.update({"py_dir": py_dir, "py_bin": py_bin, "py_exe": py_exe, "py_site": py_site})
    return result


def worker_env(
    *, uid: int, root: Path, home: Path, tmpdir: Path, cache_dir: str,
    api_url: str, public_origin: str, isolation: str, path_env: str = "/usr/local/bin:/usr/bin:/bin",
    token: str | None = None, playwright_dir: str = "", disk_quota_mb: int | None = None,
    user_env_dir: Path | None = None, shared_manifest_path: str = DEFAULT_SHARED_MANIFEST_PATH,
) -> dict[str, str]:
    env_base = user_env_dir or (root / "env")
    npm_prefix = env_base / "npm"
    path_parts: list[str] = []
    if isolation == "docker":
        py_venv = env_base / "py"
        path_parts.append(str(py_venv / "bin"))
    path_parts.append(str(npm_prefix / "bin"))
    path_parts.append(str(home / ".local" / "bin"))
    for segment in path_env.split(":"):
        if segment and segment not in path_parts:
            path_parts.append(segment)

    env = {
        "PATH": ":".join(path_parts), "HOME": str(home), "USER": f"u{uid}", "LOGNAME": f"u{uid}",
        "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "TMPDIR": str(tmpdir), "UMIVO_HOME": str(home),
        "UMIVO_API_ORIGIN": api_url, "UMIVO_PUBLIC_ORIGIN": public_origin,
        "UMIVO_USE_INTERNAL_GATEWAY": "1", "UMIVO_WEB_CLOUD": "1",
        "UMIVO_WEB_SANDBOX_ROOT": str(root), "UMIVO_WORKER_ISOLATION": isolation,
        "UMIVO_USER_ENV_DIR": str(env_base), "NPM_CONFIG_PREFIX": str(npm_prefix),
        "PYTHONUNBUFFERED": "1", **cache_env_vars(cache_dir),
    }
    if isolation == "docker":
        py_venv = env_base / "py"
        env["VIRTUAL_ENV"] = str(py_venv)
        env["UMIVO_PYTHON"] = str(py_venv / "bin" / "python3")
    if shared_manifest_path:
        env["UMIVO_SHARED_MANIFEST"] = shared_manifest_path
    if token:
        env["UMIVO_WORKER_TOKEN"] = token
    if playwright_dir:
        env["PLAYWRIGHT_BROWSERS_PATH"] = playwright_dir
    if disk_quota_mb and disk_quota_mb > 0:
        env["UMIVO_DISK_QUOTA_MB"] = str(int(disk_quota_mb))
    return env


def extract_container_ip(inspect_data: dict[str, Any], preferred_network: str) -> str:
    net_settings = inspect_data.get("NetworkSettings") or {}
    networks = net_settings.get("Networks") or {}
    if isinstance(networks, dict):
        ordered = [networks.get(preferred_network), *networks.values()]
        for net_info in ordered:
            if isinstance(net_info, dict):
                ip = str(net_info.get("IPAddress") or "").strip()
                if ip:
                    return ip
    return str(net_settings.get("IPAddress") or "").strip()


def build_worker_container_spec(
    *, config: DockerRuntimeConfig, user_id: str, uid: int, token: str,
    container_user_root: Path, container_home: Path, container_workspace: Path, container_tmp: Path,
    api_url: str, public_origin: str, playwright_dir: str = "/opt/ms-playwright",
    disk_quota_mb: int | None = None, container_user_env: Path | None = None,
) -> dict[str, Any]:
    """Build hardened Docker Engine container creation payload with cgroups v2 limits and read-only shared base."""
    if not _SAFE_USER_ID_RE.fullmatch(user_id):
        raise ValueError(f"Unsafe user_id for container spec: {user_id!r}")
    env_map = worker_env(
        uid=uid, root=container_user_root, home=container_home, tmpdir=container_tmp, cache_dir="/cache",
        api_url=api_url, public_origin=public_origin, isolation="docker", token=token,
        playwright_dir=playwright_dir, disk_quota_mb=disk_quota_mb,
        user_env_dir=container_user_env or (container_user_root / "env"),
    )
    mb = 1024 * 1024
    fsize_limit = max(64, int(config.max_file_mb)) * mb
    if disk_quota_mb and disk_quota_mb > 0:
        fsize_limit = min(fsize_limit, max(64, int(disk_quota_mb)) * mb)
    return {
        "Image": config.image,
        "User": f"{uid}:{uid}",
        "WorkingDir": str(container_workspace),
        # Run the worker supervisor with `-s` on immutable base Python so user-installed packages
        # inside `env/py` or `~/.local` can never break the worker control plane.
        "Entrypoint": ["python3", "-s"],
        "Cmd": ["-m", "umivo.web_worker", "--host", "0.0.0.0", "--port", str(config.worker_port), "--cwd", str(container_workspace)],
        "Env": [f"{k}={v}" for k, v in env_map.items()],
        "ExposedPorts": {f"{config.worker_port}/tcp": {}},
        "Labels": {"umivo.managed": "1", "umivo.role": "worker", "umivo.user_id": user_id, "umivo.uid": str(uid)},
        "HostConfig": {
            "Memory": config.memory_mb * mb,
            "MemorySwap": config.memory_swap_mb * mb,
            "OomScoreAdj": int(config.oom_score_adj),
            "NanoCpus": int(config.cpus * 1_000_000_000),
            "PidsLimit": config.pids_limit,
            "ShmSize": config.shm_mb * mb,
            "Ulimits": [{"Name": "fsize", "Soft": fsize_limit, "Hard": fsize_limit}],
            "CapDrop": ["ALL"],
            "SecurityOpt": ["no-new-privileges:true"],
            "ReadonlyRootfs": bool(config.readonly_rootfs),
            "Tmpfs": {
                "/tmp": f"rw,nosuid,nodev,size={config.tmpfs_mb}m",
                "/var/tmp": "rw,nosuid,nodev,size=64m",
            },
            "Binds": [
                f"{config.host_data_dir}/users/{user_id}:{container_user_root}:rw",
                f"{config.host_data_dir}/caches/{user_id}:/cache:rw",
            ],
            "NetworkMode": config.network,
            "RestartPolicy": {"Name": "no"},
        },
    }


def wait_for_worker_ready(host: str, port: int, token: str, timeout_s: float = 20.0) -> bool:
    """Poll worker HTTP `/api/worker/status` until it replies 200 OK."""
    headers = {"Host": f"127.0.0.1:{port}", "Origin": f"http://127.0.0.1:{port}", "Authorization": f"Bearer {token}"}
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        conn = http.client.HTTPConnection(host, port, timeout=2.0)
        try:
            conn.request("GET", "/api/worker/status", headers=headers)
            resp = conn.getresponse()
            resp.read()
            if resp.status == 200:
                return True
        except (OSError, http.client.HTTPException):
            pass
        finally:
            safe_close(conn)
        time.sleep(0.15)
    return False
