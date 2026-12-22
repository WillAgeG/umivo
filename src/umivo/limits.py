"""How much of a plan is left, for the services that can say.

One reader per service, keyed by the row ID of `Hub.credentials()`; a reader returns the same shape whatever is behind
it, so the page draws every service the same way and a new one is added here only:

    {"state": "ok", "plan": "plus", "source": "Codex CLI",
     "windows": [{"id": "primary", "minutes": 300, "used_percent": 4.0, "resets_at": 1796487151}]}

or a state that says why there is nothing: "missing" (the program that knows is not installed), "signed_out" or
"error", each with a `detail` the page can show. Nothing is estimated: a service without a reader has no row.

ChatGPT: the sign-in's own token cannot read the plan's limits (api.openai.com reports none, checked 2026-12-05), but
the Codex CLI can, through its app server (`account/rateLimits/read`). So that is asked, when it is installed and
signed in; its numbers are those of the account Codex is signed in to.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

from umivo import __version__
from umivo.runtime import auth, osutil, shellenv

CODEX_TIMEOUT_S = 15
INSTALL_TIMEOUT_S = 300
CACHE_S = 60                    # the page may be opened often; the service is asked at most this often
CODEX_INSTALL = "npm install -g @openai/codex"
CODEX_LOGIN = "codex login"

_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_lock = threading.Lock()


def find_codex() -> str | None:
    """The Codex CLI: on PATH, or where npm puts global programs, which a server started from the desktop (with the
    short PATH of a graphical session) would not find by PATH alone."""
    found = shutil.which("codex")
    if found:
        return found
    places = [Path.home() / ".local" / "bin", Path("/opt/homebrew/bin"), Path("/usr/local/bin")]
    if osutil.IS_WINDOWS and os.environ.get("APPDATA"):
        places.insert(0, Path(os.environ["APPDATA"]) / "npm")
    node = shutil.which("node")
    if node:
        places.insert(0, Path(os.path.realpath(node)).parent)
    names = ("codex.cmd", "codex.exe", "codex") if osutil.IS_WINDOWS else ("codex",)
    for place in places:
        for name in names:
            cand = place / name
            if cand.is_file() and (osutil.IS_WINDOWS or os.access(cand, os.X_OK)):
                return str(cand)
    return None


def find_npm() -> str | None:
    found = shutil.which("npm")
    if found:
        return found
    node = shutil.which("node")
    if not node:
        return None
    parent = Path(os.path.realpath(node)).parent
    for name in (("npm.cmd", "npm.exe", "npm") if osutil.IS_WINDOWS else ("npm",)):
        beside = parent / name
        if beside.is_file() and (osutil.IS_WINDOWS or os.access(beside, os.X_OK)):
            return str(beside)
    return None


def install_codex() -> dict[str, Any]:
    """Install the Codex CLI with npm, as the person asked with the page's button. The command is fixed: nothing the
    page sends becomes part of it."""
    npm = find_npm()
    if not npm:
        return {"ok": False, "detail": "npm was not found. Install Node.js first, then try again."}
    try:
        done = subprocess.run([npm, *CODEX_INSTALL.split()[1:]], capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=INSTALL_TIMEOUT_S, stdin=subprocess.DEVNULL,
                              env=shellenv.clean_bundle_env(dict(os.environ)))
    except subprocess.TimeoutExpired:
        return {"ok": False, "detail": "The installation did not finish in time."}
    except OSError as exc:
        return {"ok": False, "detail": str(exc)[:300]}
    tail = "\n".join((done.stderr or done.stdout or "").strip().splitlines()[-6:])[:600]
    return {"ok": done.returncode == 0 and find_codex() is not None, "detail": tail}


def _rpc(command: list[str], calls: list[tuple[str, dict[str, Any] | None]], timeout: float) -> list[dict[str, Any]]:
    """Run an app server over standard input and output (a JSON object a line) and return the reply to each call."""
    job = osutil.create_process_job()
    proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            text=True, encoding="utf-8", env=shellenv.clean_bundle_env(dict(os.environ)),
                            **osutil.popen_group_kwargs())
    osutil.assign_process_job(job, proc)
    timer = threading.Timer(timeout, lambda: osutil.kill_process_tree(proc, job))
    timer.start()
    try:
        def send(obj: dict[str, Any]) -> None:
            assert proc.stdin is not None
            proc.stdin.write(json.dumps(obj) + "\n")
            proc.stdin.flush()

        def reply(want: int) -> dict[str, Any]:
            assert proc.stdout is not None
            for line in proc.stdout:
                try:
                    data = json.loads(line)
                except ValueError:
                    continue
                if isinstance(data, dict) and data.get("id") == want:
                    return data
            raise OSError("the app server closed before it answered")

        send({"id": 0, "method": "initialize", "params": {"clientInfo": {
            "name": "umivo", "title": "Umivo", "version": __version__}}})
        reply(0)
        send({"method": "initialized"})
        out = []
        for n, (method, params) in enumerate(calls, 1):
            send({"id": n, "method": method, **({"params": params} if params is not None else {})})
            out.append(reply(n))
        return out
    finally:
        timer.cancel()
        osutil.kill_process_tree(proc, job)
        osutil.close_process_job(job)
        proc.wait()


def _codex_windows(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    windows = []
    for key in ("primary", "secondary"):
        w = snapshot.get(key)
        if not isinstance(w, dict) or not isinstance(w.get("usedPercent"), (int, float)):
            continue
        resets, minutes = w.get("resetsAt"), w.get("windowDurationMins")
        windows.append({"id": key, "used_percent": max(0.0, min(100.0, float(w["usedPercent"]))),
                        "minutes": int(minutes) if isinstance(minutes, (int, float)) and minutes > 0 else None,
                        "resets_at": float(resets) if isinstance(resets, (int, float)) and resets > 0 else None})
    return windows


def chatgpt() -> dict[str, Any]:
    """The ChatGPT plan's limits as the Codex CLI reports them."""
    # "service" is the name ui.service_text gives a session on this plan: how the page pairs the two
    base = {"source": "Codex CLI", "manage": auth.USAGE_URL, "service": "ChatGPT plan"}
    codex = find_codex()
    if not codex:
        return {**base, "state": "missing", "install": CODEX_INSTALL, "login": CODEX_LOGIN,
                "can_install": find_npm() is not None}
    try:
        # account/read first: it refreshes a token that has expired since Codex was last used
        _, limits = _rpc([codex, "app-server"], [("account/read", {"refreshToken": True}),
                                                 ("account/rateLimits/read", None)], CODEX_TIMEOUT_S)
    except (OSError, ValueError) as exc:
        return {**base, "state": "error", "detail": str(exc)[:200]}
    if "error" in limits:
        message = str((limits["error"] or {}).get("message") or "")
        signed_out = any(word in message.lower() for word in ("401", "unauthorized", "not logged in", "auth"))
        return {**base, "state": "signed_out" if signed_out else "error", "login": CODEX_LOGIN,
                "detail": message.splitlines()[0][:200] if message else ""}
    result = limits.get("result") or {}
    snapshot = (result.get("rateLimitsByLimitId") or {}).get("codex") or result.get("rateLimits") or {}
    windows = _codex_windows(snapshot)
    if not windows:
        return {**base, "state": "error", "detail": "Codex returned no limits for this account."}
    return {**base, "state": "ok", "plan": str(snapshot.get("planType") or ""), "windows": windows}


def umivo() -> dict[str, Any]:
    """The Umivo subscription's 5h and 7d quota windows from https://umivo.pro/v1/gateway/status."""
    from umivo import umivo_cloud as _umivo
    return _umivo.limits_snapshot()


READERS: dict[str, Callable[[], dict[str, Any]]] = {"chatgpt": chatgpt, "umivo": umivo}


INSTALLERS: dict[str, Callable[[], dict[str, Any]]] = {"chatgpt": install_codex}


def clear_cache(service: str | None = None) -> None:
    with _lock:
        if service is None:
            _cache.clear()
        else:
            _cache.pop(service, None)


def install(service: str) -> dict[str, Any]:
    """Install the program that reports *service*'s limits, then forget what was read before it was there."""
    installer = INSTALLERS.get(service)
    if installer is None:
        return {"ok": False, "detail": "Nothing to install for this service."}
    result = installer()
    with _lock:
        _cache.pop(service, None)
    return result


_EXPIRED_MIN_AGE_S = 5.0


def _has_expired_window(value: dict[str, Any], now: float) -> bool:
    windows = value.get("windows")
    if not isinstance(windows, list):
        return False
    return any(
        isinstance(w, dict) and isinstance(w.get("resets_at"), (int, float)) and 0 < float(w["resets_at"]) <= now
        for w in windows
    )


def read(service: str, fresh: bool = False) -> dict[str, Any] | None:
    """The limits of one service, or None when nothing can report them. Cached for a minute unless *fresh*."""
    reader = READERS.get(service)
    if reader is None:
        return None
    now = time.time()
    with _lock:
        hit = _cache.get(service)
        if hit and not fresh and now - hit[0] < CACHE_S:
            if not (_has_expired_window(hit[1], now) and now - hit[0] >= _EXPIRED_MIN_AGE_S):
                return hit[1]
    try:
        raw = reader()
    except Exception as exc:  # a network/TLS reader must not erase a useful snapshot
        raw = {"state": "error", "detail": str(exc)[:200]}
    value = {**raw, "checked": now}
    with _lock:
        previous = _cache.get(service)
        # Umivo quotas are safe to display as a stale snapshot when the gateway is
        # temporarily unreachable. Never replace useful numbers with a transient TLS
        # or timeout error; a successful fresh response clears `stale` below.
        if service == "umivo" and value.get("state") == "error" and previous:
            old = previous[1]
            if old.get("state") == "ok" and old.get("windows"):
                value = {**old, "checked": now, "stale": True}
        _cache[service] = (now, value)
    return value
