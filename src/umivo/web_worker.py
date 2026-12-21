"""Headless per-user Umivo web worker launched by `umivo.web_gateway`.

Runs inside an isolated Docker worker container (or Linux UID/GID subprocess in dev mode)
with its own `UMIVO_HOME`, `HOME`, `TMPDIR`, `UMIVO_CACHE_DIR`, and `UMIVO_WEB_SANDBOX_ROOT`.
Binds `--host:--port` and prints a single JSON readiness line to stdout.
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import sys
import threading
from pathlib import Path

from umivo import docker_runtime as _docker, server


def _init_user_overlay_env() -> None:
    """Prepare the user's isolated writable Python/Node overlay environment inside `UMIVO_USER_ENV_DIR`."""
    raw_env_dir = (os.environ.get("UMIVO_USER_ENV_DIR") or "").strip()
    if not raw_env_dir:
        return
    env_dir = Path(raw_env_dir)
    isolation = (os.environ.get("UMIVO_WORKER_ISOLATION") or "").strip().lower()
    try:
        info = _docker.ensure_user_overlay_env(env_dir, allow_python_venv=(isolation == "docker"))
    except OSError as exc:
        sys.stderr.write(f"[umivo-worker] overlay env init skipped ({env_dir}): {exc}\n")
        sys.stderr.flush()
        return

    path_parts = [p for p in (os.environ.get("PATH") or "").split(":") if p]
    prepend: list[str] = []
    if "py_bin" in info:
        os.environ["VIRTUAL_ENV"] = str(info["py_dir"])
        os.environ["UMIVO_PYTHON"] = str(info["py_exe"])
        prepend.append(str(info["py_bin"]))
    if "npm_bin" in info:
        os.environ["NPM_CONFIG_PREFIX"] = str(info["npm_dir"])
        prepend.append(str(info["npm_bin"]))
    merged = prepend + [p for p in path_parts if p not in prepend]
    if merged:
        os.environ["PATH"] = ":".join(merged)


def main(argv: list[str] | None = None) -> int:
    # Pop any pre-shared worker token immediately so child bash commands never inherit it.
    preset_token = (os.environ.pop("UMIVO_WORKER_TOKEN", "") or "").strip() or None

    parser = argparse.ArgumentParser(description="Umivo isolated web worker")
    parser.add_argument("--cwd", required=True, help="Default workspace directory for this user")
    parser.add_argument("--host", default="127.0.0.1", help="Bind address (127.0.0.1 or 0.0.0.0 inside worker container)")
    parser.add_argument("--port", type=int, default=0, help="Listen port (0 = ephemeral)")
    args = parser.parse_args(argv)

    _init_user_overlay_env()

    cwd = Path(args.cwd).expanduser().resolve()
    cwd.mkdir(parents=True, exist_ok=True)
    httpd, hub = server.make_server(cwd, port=args.port, host=args.host, token=preset_token)
    port = int(httpd.server_address[1])

    def _shutdown(*_args: object) -> None:
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    sys.stdout.write("READY " + json.dumps({"port": port, "token": hub.token}) + "\n")
    sys.stdout.flush()
    try:
        httpd.serve_forever(poll_interval=0.25)
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
