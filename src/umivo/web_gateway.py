"""Multi-tenant OS-isolated cloud web gateway for Umivo on umivo.pro.

Runs on port 8000 behind Caddy (`https://umivo.pro/`). Each authenticated user (`umivo_session`
cookie validated against `umivo-api`) gets a deterministic unprivileged UID/GID in [10000, 59999],
`0700` isolated directories, transparent `UMIVO_API_KEY` provisioning, and a dedicated isolated
Docker container (or `setpriv` subprocess in local dev/tests) with busy-aware idle reaping and LRU cap.
"""
from __future__ import annotations

import collections
import functools
import gzip
import hashlib
import hmac
import http.client
import json
import os
import re
import resource
import secrets
import selectors
import shutil
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from umivo import docker_runtime as _docker, modelicons
from umivo.docker_runtime import safe_close as _safe_close
from umivo.runtime import osutil

WEB_DIR = Path(__file__).resolve().parent / "web"

PORT = int(os.environ.get("PORT") or "8000")
UMIVO_API_INTERNAL_URL = (os.environ.get("UMIVO_API_INTERNAL_URL") or "http://umivo-api.internal:8080").rstrip("/")
UMIVO_PUBLIC_ORIGIN = (os.environ.get("UMIVO_PUBLIC_ORIGIN") or "https://umivo.pro").rstrip("/")
BILLING_PUBLIC_URL = (os.environ.get("BILLING_PUBLIC_URL") or "https://billing.umivo.pro/").rstrip("/") + "/"
CLOUD_DATA_DIR = Path(os.environ.get("UMIVO_CLOUD_DATA_DIR") or "/srv/umivo/workspaces").resolve()
MAX_ACTIVE_USERS = max(1, int(os.environ.get("UMIVO_MAX_ACTIVE_USERS") or "16"))
WORKER_IDLE_S = max(60, int(os.environ.get("UMIVO_WORKER_IDLE_S") or "900"))
HOST_MIN_FREE_MB = max(0, int(os.environ.get("UMIVO_HOST_MIN_FREE_MB") or "2560"))
HOST_EMERGENCY_FREE_MB = max(0, int(os.environ.get("UMIVO_HOST_EMERGENCY_FREE_MB") or "1536"))
WORKER_SPAWN_RAM_RESERVE_MB = max(0, int(os.environ.get("UMIVO_WORKER_SPAWN_RAM_RESERVE_MB") or "256"))
SLOT_WAIT_TIMEOUT_S = max(0.0, float(os.environ.get("UMIVO_SLOT_WAIT_TIMEOUT_S") or "20"))
SLOT_QUEUE_MAX = max(0, int(os.environ.get("UMIVO_SLOT_QUEUE_MAX") or "32"))
HOST_DISK_MIN_FREE_MB = max(0, int(os.environ.get("UMIVO_HOST_DISK_MIN_FREE_MB") or "10240"))
HOST_DISK_EMERGENCY_FREE_MB = max(0, int(os.environ.get("UMIVO_HOST_DISK_EMERGENCY_FREE_MB") or "5120"))
ADMIN_INTERNAL_TOKEN = (os.environ.get("UMIVO_ADMIN_INTERNAL_TOKEN") or "").strip()
TASK_MAX_RUNTIME_S = max(300, int(os.environ.get("UMIVO_TASK_MAX_RUNTIME_S") or "14400"))
SANDBOX_NPROC = max(64, int(os.environ.get("UMIVO_SANDBOX_NPROC") or "512"))
SANDBOX_NOFILE = max(512, int(os.environ.get("UMIVO_SANDBOX_NOFILE") or "4096"))
USER_DISK_QUOTA_DEFAULT_MB = max(64, int(os.environ.get("UMIVO_USER_DISK_QUOTA_MB") or "5120"))
USER_CACHE_QUOTA_DEFAULT_MB = max(64, int(os.environ.get("UMIVO_USER_CACHE_QUOTA_MB") or "1024"))
USER_TMP_MAX_AGE_S = max(300, int(os.environ.get("UMIVO_USER_TMP_MAX_AGE_H") or "24") * 3600)
DISK_USAGE_CACHE_TTL_S = 30.0
DISK_USAGE_NEAR_LIMIT_TTL_S = 5.0
DISK_HARD_KILL_FACTOR = 1.15
PLAN_DISK_QUOTA_MB: dict[str, int] = {
    "free": max(64, int(os.environ.get("UMIVO_USER_DISK_QUOTA_FREE_MB") or "2048")),
    "plus": max(64, int(os.environ.get("UMIVO_USER_DISK_QUOTA_PLUS_MB") or "5120")),
    "pro": max(64, int(os.environ.get("UMIVO_USER_DISK_QUOTA_PRO_MB") or "10240")),
    "ultra": max(64, int(os.environ.get("UMIVO_USER_DISK_QUOTA_ULTRA_MB") or "20480")),
    "ultra_x5": max(64, int(os.environ.get("UMIVO_USER_DISK_QUOTA_ULTRA_MB") or "20480")),
    "max": max(64, int(os.environ.get("UMIVO_USER_DISK_QUOTA_MAX_MB") or "20480")),
    "ultra_x20": max(64, int(os.environ.get("UMIVO_USER_DISK_QUOTA_MAX_MB") or "20480")),
    "enterprise": max(64, int(os.environ.get("UMIVO_USER_DISK_QUOTA_ENTERPRISE_MB") or "30720")),
}
SESSION_CACHE_TTL_S = 25.0
WORKER_ALIVE_CACHE_S = 8.0
BODY_MAX = 64_000_000

SAFE_USER_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,80}$")
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_O_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
_O_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_JSON_MAX_BYTES = 2 * 1024 * 1024
_UPSTREAM_JSON_MAX_BYTES = 8 * 1024 * 1024
_STREAM_THRESHOLD_BYTES = 256 * 1024
_LOG_SECRET_QS_RE = re.compile(
    r"([?&](?:umivo_key|api_key|access_token|token|ticket|key|code)=)[^&\s\"']+",
    re.IGNORECASE,
)
_LOG_PREVIEW_RE = re.compile(r"(/__preview/)[^/\s\"']+")
_ACCEPT_LANG_RU_RE = re.compile(r"^\s*(?:ru|be|kk)(?:$|[-_;,\s])", re.IGNORECASE)

LOGIN_ASSETS: dict[str, tuple[str, str]] = {
    "/_umivo_login.css": ("_umivo_login.css", "text/css; charset=utf-8"),
    "/_umivo_login.js": ("_umivo_login.js", "text/javascript; charset=utf-8"),
    "/voice-worklet.js": ("voice-worklet.js", "text/javascript; charset=utf-8"),
    "/logo-on-dark.svg": ("logo-on-dark.svg", "image/svg+xml"),
    "/logo-on-light.svg": ("logo-on-light.svg", "image/svg+xml"),
    "/favicon.svg": ("favicon.svg", "image/svg+xml"),
    "/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json; charset=utf-8"),
    "/apple-touch-icon.png": ("apple-touch-icon.png", "image/png"),
    "/icon-192.png": ("icon-192.png", "image/png"),
    "/icon-512.png": ("icon-512.png", "image/png"),
}
_ASSET_CACHE: dict[Path, tuple[int, int, bytes]] = {}
_STATIC_WEB_TYPES: dict[str, str] = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".webmanifest": "application/manifest+json; charset=utf-8",
    ".png": "image/png",
}
_ALL_WEB_FILES: dict[str, tuple[bytes, str]] = (
    {"/" + ("" if p.name == "index.html" else p.name): (p.read_bytes(), _STATIC_WEB_TYPES[p.suffix])
     for p in sorted(WEB_DIR.iterdir()) if p.suffix in _STATIC_WEB_TYPES}
    if WEB_DIR.is_dir() else {}
)
_STATIC_WEB_VER: str = hashlib.sha256(
    b"".join(k.encode() + b"\0" + v[0] for k, v in sorted(_ALL_WEB_FILES.items()))
).hexdigest()[:10]
# Serve static JS/CSS/SVG assets straight from the gateway (skipping per-user lock, docker inspect, and worker hop).
# HTML ("/") still proxies to the user's worker so server.py injects per-user theme and cloud flags.
_STATIC_WEB_ASSETS: dict[str, tuple[bytes, str]] = {k: v for k, v in _ALL_WEB_FILES.items() if k != "/"}
_STATIC_WEB_GZ: dict[str, bytes] = {
    k: gzip.compress(v[0], compresslevel=6)
    for k, v in _STATIC_WEB_ASSETS.items()
    if len(v[0]) >= 1024 and not k.endswith(".png")
}
_APP_STATIC_CSP = (
    "default-src 'self'; img-src 'self' data: blob: https://www.google.com https://*.gstatic.com; "
    "frame-src 'self' blob: http://localhost:* http://127.0.0.1:*; frame-ancestors 'none'"
)

HOP_BY_HOP_HEADERS = frozenset({
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailers", "transfer-encoding", "upgrade",
})
_STRIP_FWD_HEADERS = HOP_BY_HOP_HEADERS | frozenset({"host", "origin", "authorization", "cookie", "content-length"})
_LOGIN_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; "
    "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'"
)
_CONN_RESET_ERRORS = (http.client.RemoteDisconnected, http.client.BadStatusLine, BrokenPipeError, ConnectionResetError)


@functools.lru_cache(maxsize=8)
def _build_allowed_origins(public_origin: str, extra_raw: str) -> frozenset[str]:
    origins = {public_origin, "https://canvas-origin.umivo.pro"}
    for item in extra_raw.split(","):
        clean = item.strip().rstrip("/")
        if clean:
            origins.add(clean)
    return frozenset(origins)


def _allowed_origins() -> frozenset[str]:
    return _build_allowed_origins(UMIVO_PUBLIC_ORIGIN, (os.environ.get("UMIVO_ALLOWED_ORIGINS") or "").strip())


def _origin_allowed(origin_header: str | None) -> bool:
    if not origin_header:
        return True
    clean = origin_header.strip().rstrip("/")
    if clean in _allowed_origins():
        return True
    try:
        parsed = urllib.parse.urlsplit(clean)
        return (
            parsed.scheme in ("http", "https")
            and parsed.hostname in ("localhost", "127.0.0.1")
            and not parsed.username
            and not parsed.password
            and parsed.path in ("", "/")
            and not parsed.query
            and not parsed.fragment
        )
    except ValueError:
        return False


def _referer_origin(referer_header: str | None) -> str | None:
    if not referer_header:
        return None
    try:
        parsed = urllib.parse.urlsplit(referer_header.strip())
    except ValueError:
        return ""
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return ""
    return f"{parsed.scheme}://{parsed.netloc}"


def _extract_session_cookies(cookie_header: str) -> str:
    """Keep only `umivo_session=<val>` cookie pairs (preserving duplicates for host/domain fallback)."""
    pairs: list[str] = []
    for part in (cookie_header or "").split(";"):
        if "=" not in part:
            continue
        k, v = part.split("=", 1)
        val = v.strip()
        if k.strip() == "umivo_session" and val:
            pairs.append(f"umivo_session={val}")
    return "; ".join(pairs)


def _sanitize_log_text(text: str) -> str:
    clean = _LOG_SECRET_QS_RE.sub(r"\1[REDACTED]", text)
    clean = _LOG_PREVIEW_RE.sub(r"\1[REDACTED]", clean)
    return clean.replace("\r", "\\r").replace("\n", "\\n")


def _read_cached_asset(asset_path: Path) -> bytes | None:
    try:
        st = asset_path.stat()
    except OSError:
        return None
    if not asset_path.is_file():
        return None
    hit = _ASSET_CACHE.get(asset_path)
    if hit and hit[0] == st.st_mtime_ns and hit[1] == st.st_size:
        return hit[2]
    data = asset_path.read_bytes()
    _ASSET_CACHE[asset_path] = (st.st_mtime_ns, st.st_size, data)
    return data


def _resolve_login_lang(query_str: str, cookie_header: str, accept_lang: str) -> tuple[str, bool]:
    """Resolve login page language ('en' or 'ru') and whether `?lang=` was explicitly requested."""
    if query_str:
        qs = urllib.parse.parse_qs(query_str, keep_blank_values=False)
        raw_q = (qs.get("lang") or [""])[0].strip().lower()
        if raw_q in ("en", "ru"):
            return raw_q, True
    for part in (cookie_header or "").split(";"):
        if "=" not in part:
            continue
        k, v = part.split("=", 1)
        if k.strip() == "umivo_lang":
            val = v.strip().lower()
            if val in ("en", "ru"):
                return val, False
    if accept_lang and _ACCEPT_LANG_RU_RE.match(accept_lang):
        return "ru", False
    return "en", False


def _lang_cookie_header(lang: str) -> str:
    parts = [f"umivo_lang={lang}", "Path=/", "Max-Age=31536000", "SameSite=Lax"]
    parsed = urllib.parse.urlsplit(UMIVO_PUBLIC_ORIGIN)
    host = (parsed.hostname or "").lower()
    if parsed.scheme == "https":
        parts.append("Secure")
    if host == "umivo.pro" or host.endswith(".umivo.pro"):
        parts.append("Domain=.umivo.pro")
    return "; ".join(parts)


@functools.lru_cache(maxsize=8)
def _render_login_html(public_origin: str, billing_url: str, lang: str = "en") -> bytes:
    is_ru = lang == "ru"
    html_lang = "ru" if is_ru else "en"
    google_start = f"/api/v1/auth/google/start?next={urllib.parse.quote(public_origin + '/', safe='')}"
    telegram_start = f"/subscriptions/?auth=telegram&return_to={urllib.parse.quote(public_origin + '/', safe='')}"
    if is_ru:
        t_title = "Umivo — Вход в рабочее пространство"
        t_nav_aria = "Навигация"
        t_nav_about = "О платформе"
        t_nav_pricing = "Тарифы"
        t_card_aria = "Вход в Umivo"
        t_h1 = "Войдите в Umivo"
        t_lede = "Ваше изолированное облачное рабочее пространство с моделями тарифа и квотами 5ч / 7д / месяц."
        t_google = "Войти через Google"
        t_telegram = "Войти через Telegram"
        t_divider = "или по коду на email"
        t_email_aria = "Электронная почта"
        t_email_btn = "Получить код на почту"
        t_otp_aria = "6 цифр из письма"
        t_verify_btn = "Войти"
        t_resend = "Отправить ещё раз"
        t_reset = "Изменить почту"
        t_foot_about = "О Umivo"
        t_foot_pricing = "Тарифы"
        t_foot_account = "Кабинет"
        t_dl_mac = "Скачать macOS"
        t_dl_win = "Скачать Windows"
        t_dl_linux = "Скачать Linux"
        t_lang_aria = "Язык"
        en_curr = ""
        ru_curr = ' aria-current="true"'
    else:
        t_title = "Umivo — Sign in to Workspace"
        t_nav_aria = "Navigation"
        t_nav_about = "About"
        t_nav_pricing = "Pricing"
        t_card_aria = "Sign in to Umivo"
        t_h1 = "Sign in to Umivo"
        t_lede = "Your isolated cloud workspace with frontier models and transparent 5h / 7d / monthly quotas."
        t_google = "Continue with Google"
        t_telegram = "Continue with Telegram"
        t_divider = "or sign in with an email code"
        t_email_aria = "Email address"
        t_email_btn = "Send 6-digit code"
        t_otp_aria = "6-digit code from email"
        t_verify_btn = "Sign in"
        t_resend = "Resend code"
        t_reset = "Change email"
        t_foot_about = "About Umivo"
        t_foot_pricing = "Pricing"
        t_foot_account = "Account"
        t_dl_mac = "Download macOS"
        t_dl_win = "Download Windows"
        t_dl_linux = "Download Linux"
        t_lang_aria = "Language"
        en_curr = ' aria-current="true"'
        ru_curr = ""
    return f"""<!doctype html>
<html lang="{html_lang}">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover, interactive-widget=resizes-content">
  <meta name="color-scheme" content="dark">
  <meta name="theme-color" content="#0c0d10">
  <meta name="apple-mobile-web-app-capable" content="yes">
  <meta name="mobile-web-app-capable" content="yes">
  <meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
  <meta name="apple-mobile-web-app-title" content="Umivo">
  <title>{t_title}</title>
  <link rel="icon" type="image/svg+xml" href="/favicon.svg">
  <link rel="apple-touch-icon" sizes="180x180" href="/apple-touch-icon.png">
  <link rel="manifest" href="/manifest.webmanifest">
  <link rel="stylesheet" href="/_umivo_login.css?v=20261222i18n1">
</head>
<body>
  <header class="topbar">
    <a class="brand-link" href="/land"><img src="/logo-on-dark.svg" alt="Umivo"></a>
    <nav class="nav-links" aria-label="{t_nav_aria}">
      <a href="/land">{t_nav_about}</a>
      <a href="{billing_url}">{t_nav_pricing}</a>
      <a href="/api/v1/downloads/macos">macOS</a>
      <a href="/api/v1/downloads/windows">Windows</a>
      <a href="/api/v1/downloads/linux">Linux</a>
      <div class="lang-switch" role="group" aria-label="{t_lang_aria}">
        <a href="/?lang=en" class="lang-btn"{en_curr}>EN</a>
        <a href="/?lang=ru" class="lang-btn"{ru_curr}>RU</a>
      </div>
    </nav>
  </header>
  <main class="main">
    <section class="card" aria-label="{t_card_aria}">
      <div class="logo-center"><img src="/logo-on-dark.svg" alt="Umivo"></div>
      <h1>{t_h1}</h1>
      <p class="lede">{t_lede}</p>
      <div class="auth-providers">
        <a id="google-btn" class="btn btn-primary" href="{google_start}">
          <svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true">
            <path fill="#4285F4" d="M22.56 12.25c0-.78-.07-1.53-.2-2.25H12v4.26h5.92c-.26 1.37-1.04 2.53-2.21 3.31v2.77h3.57c2.08-1.92 3.28-4.74 3.28-8.09z"/>
            <path fill="#34A853" d="M12 23c2.97 0 5.46-.98 7.28-2.66l-3.57-2.77c-.98.66-2.23 1.06-3.71 1.06-2.86 0-5.29-1.93-6.16-4.53H2.18v2.84C3.99 20.53 7.7 23 12 23z"/>
            <path fill="#FBBC05" d="M5.84 14.09c-.22-.66-.35-1.36-.35-2.09s.13-1.43.35-2.09V7.07H2.18C1.43 8.55 1 10.22 1 12s.43 3.45 1.18 4.93l2.85-2.22.81-.62z"/>
            <path fill="#EA4335" d="M12 5.38c1.62 0 3.06.56 4.21 1.64l3.15-3.15C17.45 2.09 14.97 1 12 1 7.7 1 3.99 3.47 2.18 7.07l3.66 2.84c.87-2.6 3.3-4.53 6.16-4.53z"/>
          </svg>
          <span>{t_google}</span>
        </a>
        <a id="telegram-btn" class="btn" href="{telegram_start}">
          <svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true">
            <circle cx="12" cy="12" r="10.5" fill="#2AABEE"/>
            <path fill="#ffffff" d="M16.95 7.56c.16-.72-.27-1.01-.75-.83L5.64 10.8c-.72.28-.71.68-.13.86l2.7.84 6.26-3.95c.3-.18.57-.08.34.12l-5.07 4.58-.2 2.86c.29 0 .41-.13.57-.29l1.36-1.32 2.83 2.09c.52.29.9.14 1.03-.48l1.62-8.55z"/>
          </svg>
          <span>{t_telegram}</span>
        </a>
      </div>
      <div class="divider">{t_divider}</div>
      <form id="email-form" class="email-form" autocomplete="on">
        <input id="email-input" class="text-input" type="email" name="email" inputmode="email" autocomplete="email"
               placeholder="name@example.com" aria-label="{t_email_aria}" required>
        <button id="email-btn" class="btn" type="submit">{t_email_btn}</button>
      </form>
      <form id="email-code-form" class="email-form" hidden novalidate>
        <input id="email-code-input" class="text-input otp-input" type="text" name="code" inputmode="numeric"
               autocomplete="one-time-code" maxlength="6" pattern="[0-9]{{6}}" placeholder="000000" aria-label="{t_otp_aria}" required>
        <button id="email-verify-btn" class="btn btn-primary" type="submit">{t_verify_btn}</button>
        <div class="otp-actions">
          <button id="email-resend-btn" class="btn-link" type="button">{t_resend}</button>
          <button id="email-reset-btn" class="btn-link" type="button">{t_reset}</button>
        </div>
      </form>
      <div id="auth-status" class="status" role="status" hidden></div>
      <div class="foot-links">
        <a href="/land">{t_foot_about}</a>
        <a href="{billing_url}">{t_foot_pricing}</a>
        <a href="/account/">{t_foot_account}</a>
        <a href="/api/v1/downloads/macos">{t_dl_mac}</a>
        <a href="/api/v1/downloads/windows">{t_dl_win}</a>
        <a href="/api/v1/downloads/linux">{t_dl_linux}</a>
      </div>
    </section>
  </main>
  <script src="/_umivo_login.js?v=20261222i18n1"></script>
</body>
</html>
""".encode("utf-8")


def _login_page_html(lang: str = "en") -> bytes:
    return _render_login_html(UMIVO_PUBLIC_ORIGIN, BILLING_PUBLIC_URL, lang)


@dataclass
class UserIdentity:
    user_id: str
    email: str
    display_name: str
    plan_code: str
    plan_title: str
    api_frozen: bool
    api_freeze_reason: str


@dataclass
class WorkerHandle:
    user_id: str
    uid: int
    gid: int
    port: int
    token: str
    proc: subprocess.Popen[Any] | None
    last_active: float
    host: str = "127.0.0.1"
    container_id: str | None = None
    runtime: str = "process"
    started_at: float = field(default_factory=time.monotonic)
    alive_checked_at: float = 0.0
    plan_code: str = "free"


def _dir_disk_bytes(root: Path) -> int:
    """Compute disk usage under `root` safely without following symlinks or double-counting hardlinks."""
    if not root.exists():
        return 0
    total = 0
    seen_inodes: set[tuple[int, int]] = set()
    stack: list[str] = [str(root)]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                            continue
                        st = entry.stat(follow_symlinks=False)
                        if st.st_nlink > 1:
                            ino_key = (st.st_dev, st.st_ino)
                            if ino_key in seen_inodes:
                                continue
                            seen_inodes.add(ino_key)
                        blocks = getattr(st, "st_blocks", 0)
                        total += (blocks * 512) if blocks > 0 else st.st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def _prune_dir_lru(root: Path, target_bytes: int) -> int:
    """Remove oldest regular files inside `root` until total size <= `target_bytes`. Never follows symlinks."""
    if not root.is_dir():
        return 0
    files: list[tuple[float, int, str]] = []
    dirs: list[str] = []
    total = 0
    stack: list[str] = [str(root)]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            dirs.append(entry.path)
                            stack.append(entry.path)
                            continue
                        st = entry.stat(follow_symlinks=False)
                        sz = (st.st_blocks * 512) if getattr(st, "st_blocks", 0) > 0 else st.st_size
                        files.append((st.st_mtime, sz, entry.path))
                        total += sz
                    except OSError:
                        continue
        except OSError:
            continue
    if total <= target_bytes:
        return 0
    files.sort(key=lambda item: item[0])
    freed = 0
    for _mtime, sz, fpath in files:
        if total <= target_bytes:
            break
        try:
            os.unlink(fpath)
            total = max(0, total - sz)
            freed += sz
        except OSError:
            continue
    for dpath in reversed(dirs):
        try:
            os.rmdir(dpath)
        except OSError:
            pass
    return freed


def _prune_stale_tmp(tmpdir: Path, max_age_s: float) -> int:
    """Remove stale files/dirs older than `max_age_s` inside a user's `tmp/` directory."""
    if not tmpdir.is_dir() or max_age_s <= 0:
        return 0
    cutoff = time.time() - max_age_s
    freed = 0
    try:
        with os.scandir(tmpdir) as it:
            entries = list(it)
    except OSError:
        return 0
    for entry in entries:
        try:
            st = entry.stat(follow_symlinks=False)
            if st.st_mtime >= cutoff:
                continue
            if entry.is_dir(follow_symlinks=False):
                sz = _dir_disk_bytes(Path(entry.path))
                shutil.rmtree(entry.path, ignore_errors=True)
                freed += sz
            else:
                sz = (st.st_blocks * 512) if getattr(st, "st_blocks", 0) > 0 else st.st_size
                os.unlink(entry.path)
                freed += sz
        except OSError:
            continue
    return freed


def _is_disk_growing_request(method: str, path: str, req_body: bytes | None = None) -> bool:
    """Return True for mutation endpoints that can grow user workspace disk usage.
    Allows read, deletion, stop, rewind, shell cleanup, and logout even when over quota."""
    if method not in ("POST", "PUT", "PATCH"):
        return False
    parts = [p for p in path.split("/") if p]
    if parts in (
        ["api", "projects", "upload"],
        ["api", "projects", "clone"],
        ["api", "projects", "connect-env"],
        ["api", "cloud", "tasks", "launch"],
    ):
        return True
    if parts == ["api", "sessions"] and req_body and b'"message"' in req_body:
        return True
    if len(parts) == 4 and parts[:2] == ["api", "sessions"] and parts[3] in ("upload", "message"):
        return True
    return False


class CloudCapacityError(RuntimeError):
    """Raised when the host lacks RAM or active slots to safely start another cloud worker."""


def _host_available_memory_bytes() -> int | None:
    """Read Linux `/proc/meminfo` MemAvailable (bytes), or None on non-Linux hosts."""
    try:
        with open("/proc/meminfo", "r", encoding="ascii", errors="ignore") as fh:
            for line in fh:
                if line.startswith("MemAvailable:"):
                    parts = line.split()
                    if len(parts) >= 2:
                        return int(parts[1]) * 1024
    except (OSError, ValueError):
        return None
    return None


def _host_disk_usage(path: Path) -> dict[str, int] | None:
    """Return total/used/free bytes and used_pct for the filesystem hosting `path`."""
    try:
        du = shutil.disk_usage(path)
        total = int(du.total)
        used = int(du.used)
        free = int(du.free)
        used_pct = round((used / total) * 100.0, 1) if total > 0 else 0.0
        return {
            "total_bytes": total,
            "used_bytes": used,
            "free_bytes": free,
            "used_pct": used_pct,
        }
    except OSError:
        return None


def _fmt_gb_mb(nbytes: int) -> str:
    gb = nbytes / (1024 * 1024 * 1024)
    if gb >= 1.0:
        return f"{gb:.2f} ГБ"
    return f"{nbytes / (1024 * 1024):.1f} МБ"


class _NoDelayHTTPConnection(http.client.HTTPConnection):
    def connect(self) -> None:
        super().connect()
        if self.sock is not None:
            try:
                self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass


class _HttpKeepAlivePool:
    """Thread-safe HTTP/1.1 keep-alive connection pool for internal gateway <-> umivo-api / worker hops."""

    def __init__(self, *, max_idle_per_host: int = 16, max_age_s: float = 45.0) -> None:
        self._lock = threading.Lock()
        self._idle: dict[tuple[str, int], list[tuple[float, http.client.HTTPConnection]]] = {}
        self._max_idle = max_idle_per_host
        self._max_age_s = max_age_s

    def acquire(self, host: str, port: int, timeout: float) -> tuple[http.client.HTTPConnection, bool]:
        now = time.monotonic()
        with self._lock:
            bucket = self._idle.get((host, port))
            while bucket:
                ts, conn = bucket.pop()
                if (now - ts) < self._max_age_s and conn.sock is not None:
                    conn.timeout = timeout
                    try:
                        conn.sock.settimeout(timeout)
                        return conn, True
                    except OSError:
                        pass
                _safe_close(conn)
        return _NoDelayHTTPConnection(host, port, timeout=timeout), False

    def release(self, host: str, port: int, conn: http.client.HTTPConnection) -> None:
        if conn.sock is None:
            return
        with self._lock:
            bucket = self._idle.setdefault((host, port), [])
            if len(bucket) >= self._max_idle:
                _safe_close(conn)
                return
            bucket.append((time.monotonic(), conn))

    def drop_host(self, host: str, port: int) -> None:
        with self._lock:
            bucket = self._idle.pop((host, port), [])
        for _, conn in bucket:
            _safe_close(conn)


_HTTP_POOL = _HttpKeepAlivePool()


def _parse_json_bytes(raw: bytes) -> Any:
    if not raw:
        return {}
    try:
        return json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        return None


def _http_json(
    url: str, *, method: str = "GET", headers: dict[str, str] | None = None,
    body: dict[str, Any] | None = None, timeout: float = 10.0,
) -> tuple[int, Any]:
    req_headers = {"Accept": "application/json", **(headers or {})}
    raw_body: bytes | None = None
    if body is not None:
        raw_body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        req_headers["Content-Type"] = "application/json"

    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme == "http" and parsed.hostname:
        host, port = parsed.hostname, parsed.port or 80
        target = (parsed.path or "/") + (f"?{parsed.query}" if parsed.query else "")
        req_headers["Connection"] = "keep-alive"
        if raw_body is not None:
            req_headers["Content-Length"] = str(len(raw_body))
        for attempt in range(2):
            conn, reused = _HTTP_POOL.acquire(host, port, timeout)
            try:
                conn.request(method, target, body=raw_body, headers=req_headers)
                resp = conn.getresponse()
                raw, status = resp.read(_UPSTREAM_JSON_MAX_BYTES + 1), int(resp.status)
                if len(raw) > _UPSTREAM_JSON_MAX_BYTES:
                    _safe_close(conn)
                    return 0, None
                if not resp.will_close:
                    _HTTP_POOL.release(host, port, conn)
                else:
                    conn.close()
                return status, _parse_json_bytes(raw)
            except _CONN_RESET_ERRORS:
                _safe_close(conn)
                if reused and attempt == 0 and method in ("GET", "HEAD"):
                    continue
                return 0, None
            except (http.client.HTTPException, TimeoutError, OSError):
                _safe_close(conn)
                return 0, None

    req = urllib.request.Request(url, data=raw_body, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(_UPSTREAM_JSON_MAX_BYTES + 1)
            if len(raw) > _UPSTREAM_JSON_MAX_BYTES:
                return 0, None
            return int(resp.status), _parse_json_bytes(raw)
    except urllib.error.HTTPError as exc:
        raw = exc.read(_UPSTREAM_JSON_MAX_BYTES)
        return int(exc.code), _parse_json_bytes(raw)
    except (urllib.error.URLError, TimeoutError, OSError):
        return 0, None


def _ensure_dir_fd(parent_fd: int | None, name: str, uid: int = 0, mode: int = 0o700) -> int:
    """Create (if missing) and open a real directory without following symlinks, applying fchown/fchmod on the fd."""
    try:
        if parent_fd is None:
            os.mkdir(name, mode)
        else:
            os.mkdir(name, mode, dir_fd=parent_fd)
    except FileExistsError:
        pass
    flags = os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW | _O_CLOEXEC
    try:
        fd = os.open(name, flags) if parent_fd is None else os.open(name, flags, dir_fd=parent_fd)
    except OSError as exc:
        raise PermissionError(f"Refusing non-directory or symlink at {name!r}") from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISDIR(st.st_mode):
            raise PermissionError(f"Refusing non-directory at {name!r}")
        if os.geteuid() == 0 and uid >= 10000:
            os.fchown(fd, uid, uid)
        os.fchmod(fd, mode)
    except Exception:
        os.close(fd)
        raise
    return fd


def _write_owned_json(
    path: Path, data: dict[str, Any], uid: int = 0, gid: int = 0, mode: int = 0o600,
    *, indent: int = 1, sort_keys: bool = False, dir_fd: int | None = None,
) -> None:
    close_parent = False
    dfd = dir_fd
    if dfd is None:
        path.parent.mkdir(parents=True, exist_ok=True)
        dfd = os.open(str(path.parent), os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW | _O_CLOEXEC)
        close_parent = True
    name = path.name
    tmp_name = f".{name}.tmp.{secrets.token_hex(8)}"
    payload = (json.dumps(data, indent=indent, sort_keys=sort_keys, ensure_ascii=False) + "\n").encode("utf-8")
    created = False
    try:
        fd = os.open(
            tmp_name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_NOFOLLOW | _O_CLOEXEC,
            0o600,
            dir_fd=dfd,
        )
        created = True
        try:
            view = memoryview(payload)
            while view:
                written = os.write(fd, view)
                if written <= 0:
                    raise OSError("short write")
                view = view[written:]
            if os.geteuid() == 0 and uid >= 10000:
                os.fchown(fd, uid, gid)
            os.fchmod(fd, mode)
        finally:
            os.close(fd)
        os.replace(tmp_name, name, src_dir_fd=dfd, dst_dir_fd=dfd)
        created = False
    finally:
        if created:
            try:
                os.unlink(tmp_name, dir_fd=dfd)
            except OSError:
                pass
        if close_parent:
            os.close(dfd)


def _read_json(
    path: Path, *, dir_fd: int | None = None, expected_uid: int | None = None,
) -> dict[str, Any]:
    flags = os.O_RDONLY | _O_NOFOLLOW | _O_CLOEXEC
    try:
        fd = os.open(str(path), flags) if dir_fd is None else os.open(path.name, flags, dir_fd=dir_fd)
    except OSError:
        return {}
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > _JSON_MAX_BYTES:
            return {}
        if os.geteuid() == 0 and expected_uid is not None and expected_uid >= 10000 and st.st_uid != expected_uid:
            return {}
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            total += len(chunk)
            if total > _JSON_MAX_BYTES:
                return {}
            chunks.append(chunk)
    except OSError:
        return {}
    finally:
        os.close(fd)
    try:
        data = json.loads(b"".join(chunks).decode("utf-8"))
        return data if isinstance(data, dict) else {}
    except (ValueError, UnicodeDecodeError):
        return {}


def _reg_file_exists_in_dir(dir_fd: int, name: str) -> bool:
    try:
        st = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
        return stat.S_ISREG(st.st_mode)
    except OSError:
        return False


class GatewaySupervisor:
    """Manages session validation cache, UID allocation, key provisioning, and isolated worker lifecycle."""

    def __init__(
        self,
        data_dir: Path | None = None,
        api_url: str | None = None,
        *,
        docker_config: _docker.DockerRuntimeConfig | None = None,
        docker_client: _docker.DockerEngineClient | None = None,
        disk_quota_bytes: int | None = None,
        cache_quota_bytes: int | None = None,
        tmp_max_age_s: float | None = None,
        host_min_free_bytes: int | None = None,
        host_emergency_free_bytes: int | None = None,
        worker_spawn_ram_reserve_bytes: int | None = None,
        host_mem_provider: Any = None,
        host_disk_min_free_bytes: int | None = None,
        host_disk_emergency_free_bytes: int | None = None,
        host_disk_provider: Any = None,
        max_active_users: int | None = None,
        slot_wait_timeout_s: float | None = None,
        slot_queue_max: int | None = None,
        admin_internal_token: str | None = None,
        standby: bool = False,
    ) -> None:
        self.data_dir = (data_dir or CLOUD_DATA_DIR).resolve()
        self.api_url = (api_url or UMIVO_API_INTERNAL_URL).rstrip("/")
        self.users_dir = self.data_dir / "users"
        self.caches_dir = self.data_dir / "caches"
        self.registry_path = self.data_dir / "uid-registry.json"
        self.workers_state_path = self.data_dir / "workers-state.json"
        self._disk_quota_override_bytes = disk_quota_bytes if (disk_quota_bytes is not None and disk_quota_bytes > 0) else None
        self.cache_quota_bytes = (
            cache_quota_bytes
            if (cache_quota_bytes is not None and cache_quota_bytes > 0)
            else USER_CACHE_QUOTA_DEFAULT_MB * 1024 * 1024
        )
        self.tmp_max_age_s = float(tmp_max_age_s) if (tmp_max_age_s is not None and tmp_max_age_s > 0) else float(USER_TMP_MAX_AGE_S)
        self.host_min_free_bytes = (
            max(0, int(host_min_free_bytes))
            if host_min_free_bytes is not None
            else HOST_MIN_FREE_MB * 1024 * 1024
        )
        self.host_emergency_free_bytes = (
            max(0, int(host_emergency_free_bytes))
            if host_emergency_free_bytes is not None
            else HOST_EMERGENCY_FREE_MB * 1024 * 1024
        )
        self.worker_spawn_ram_reserve_bytes = (
            max(0, int(worker_spawn_ram_reserve_bytes))
            if worker_spawn_ram_reserve_bytes is not None
            else WORKER_SPAWN_RAM_RESERVE_MB * 1024 * 1024
        )
        self._host_mem_provider = host_mem_provider or _host_available_memory_bytes
        self.host_disk_min_free_bytes = (
            max(0, int(host_disk_min_free_bytes))
            if host_disk_min_free_bytes is not None
            else HOST_DISK_MIN_FREE_MB * 1024 * 1024
        )
        self.host_disk_emergency_free_bytes = (
            max(0, int(host_disk_emergency_free_bytes))
            if host_disk_emergency_free_bytes is not None
            else HOST_DISK_EMERGENCY_FREE_MB * 1024 * 1024
        )
        self._host_disk_provider = host_disk_provider or (lambda: _host_disk_usage(self.data_dir))
        self._max_active_users_override = max(1, int(max_active_users)) if max_active_users is not None else None
        self.slot_wait_timeout_s = max(0.0, float(slot_wait_timeout_s)) if slot_wait_timeout_s is not None else SLOT_WAIT_TIMEOUT_S
        self.slot_queue_max = max(0, int(slot_queue_max)) if slot_queue_max is not None else SLOT_QUEUE_MAX
        self.admin_internal_token = (
            admin_internal_token.strip() if admin_internal_token is not None else ADMIN_INTERNAL_TOKEN
        )
        for d in (self.data_dir, self.users_dir, self.caches_dir):
            d.mkdir(parents=True, exist_ok=True)
        if os.geteuid() == 0:
            os.chmod(self.users_dir, 0o711)
            os.chmod(self.caches_dir, 0o711)

        self.docker_config = docker_config or _docker.DockerRuntimeConfig.from_env(self.data_dir)
        self.docker_client: _docker.DockerEngineClient | None = None
        self.runtime_mode = "process"
        self._init_runtime(docker_client)

        self._lock = threading.RLock()
        self._admission_cond = threading.Condition(self._lock)
        self._user_locks: dict[str, threading.RLock] = {}
        self._session_locks: dict[str, threading.Lock] = {}
        self._session_cache: dict[str, tuple[float, UserIdentity | None]] = {}
        self._disk_cache: dict[str, tuple[float, int, int]] = {}
        self._workers: dict[str, WorkerHandle] = {}
        self._pending_spawns: set[str] = set()
        self._stopping_workers: set[str] = set()
        self._slot_waiters: collections.deque[str] = collections.deque()
        self._total_queued = 0
        self._total_queue_admitted = 0
        self._total_capacity_rejected = 0
        self._total_ram_evictions = 0
        self._total_disk_evictions = 0
        self._peak_active_workers = 0
        self._last_wait_ms = 0
        self._preview_grants: dict[str, str] = {}
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._drain = threading.Condition()
        self._retired = False
        self._requests = self._streams = 0
        if not standby:
            self.activate()

    def activate(self) -> None:
        # The old supervisor can still allocate UIDs and start workers during preflight.
        # Read both registries only after taking the exclusive lease.
        self._workers.clear()
        self._preview_grants.clear()
        self._stop.clear()
        self._uids: dict[str, int] = {
            k: v for k, v in _read_json(self.registry_path).items()
            if isinstance(k, str) and isinstance(v, int) and 10000 <= v < 60000
        }
        if self.runtime_mode == "docker":
            self._adopt_running_containers()
        self._reaper = threading.Thread(target=self._reap_loop, name="umivo-worker-reaper", daemon=True)
        self._reaper.start()
        self._ready.set()

    def relinquish(self) -> None:
        # Only established SSE sockets may survive the lease. Their handlers
        # cannot create, stop or write registry entries for any worker.
        with self._drain:
            self._ready.clear()
            self._drain.wait_for(lambda: not self._requests)
        self._stop.set()
        self._reaper.join()
        self._save_workers_state()

    def _init_runtime(self, injected_client: _docker.DockerEngineClient | None) -> None:
        cfg = self.docker_config
        if cfg.mode == "process":
            return
        client = injected_client or _docker.DockerEngineClient(cfg.socket_path)
        if cfg.mode == "docker":
            if not cfg.image:
                raise RuntimeError("UMIVO_WORKER_RUNTIME=docker requires UMIVO_WORKER_IMAGE")
            if not client.ping():
                raise RuntimeError(f"UMIVO_WORKER_RUNTIME=docker cannot reach Docker socket {cfg.socket_path}")
            client.ensure_network(cfg.network)
            self.docker_client, self.runtime_mode = client, "docker"
            return
        if cfg.image and client.ping():
            try:
                client.ensure_network(cfg.network)
                self.docker_client, self.runtime_mode = client, "docker"
            except _docker.DockerError as exc:
                sys.stderr.write(f"[umivo-web] docker runtime unavailable, falling back to process: {exc}\n")

    def quota_bytes_for_plan(self, plan_code: str | None) -> int:
        if self._disk_quota_override_bytes is not None:
            return self._disk_quota_override_bytes
        key = (plan_code or "free").strip().lower()
        mb = PLAN_DISK_QUOTA_MB.get(key, USER_DISK_QUOTA_DEFAULT_MB)
        return mb * 1024 * 1024

    def get_user_disk_status(
        self, user_id: str, plan_code: str = "free", *, force: bool = False, auto_reclaim: bool = False,
    ) -> dict[str, Any]:
        quota_bytes = self.quota_bytes_for_plan(plan_code)
        now = time.monotonic()
        if not force:
            with self._lock:
                hit = self._disk_cache.get(user_id)
            if hit is not None:
                ts, cached_ws, cached_cache = hit
                ttl = DISK_USAGE_NEAR_LIMIT_TTL_S if cached_ws >= int(quota_bytes * 0.85) else DISK_USAGE_CACHE_TTL_S
                if (now - ts) < ttl and not (auto_reclaim and (cached_ws > quota_bytes or cached_cache > self.cache_quota_bytes)):
                    pct = round((cached_ws / quota_bytes) * 100.0, 1) if quota_bytes > 0 else 0.0
                    return {
                        "used_bytes": cached_ws,
                        "quota_bytes": quota_bytes,
                        "cache_bytes": cached_cache,
                        "cache_quota_bytes": self.cache_quota_bytes,
                        "percent": pct,
                        "over_quota": cached_ws > quota_bytes,
                        "plan_code": (plan_code or "free").strip().lower(),
                    }

        root, _home, _ws, tmpdir = self.user_paths(user_id)
        cache_dir = self.user_cache_dir(user_id)
        ws_bytes = _dir_disk_bytes(root)
        cache_bytes = _dir_disk_bytes(cache_dir)

        if auto_reclaim:
            if cache_bytes > self.cache_quota_bytes:
                target = int(self.cache_quota_bytes * 0.6)
                freed = _prune_dir_lru(cache_dir, target)
                if freed > 0:
                    cache_bytes = _dir_disk_bytes(cache_dir)
            if ws_bytes > quota_bytes:
                freed_tmp = _prune_stale_tmp(tmpdir, self.tmp_max_age_s)
                if freed_tmp > 0:
                    ws_bytes = _dir_disk_bytes(root)

        with self._lock:
            self._disk_cache[user_id] = (time.monotonic(), ws_bytes, cache_bytes)
        pct = round((ws_bytes / quota_bytes) * 100.0, 1) if quota_bytes > 0 else 0.0
        return {
            "used_bytes": ws_bytes,
            "quota_bytes": quota_bytes,
            "cache_bytes": cache_bytes,
            "cache_quota_bytes": self.cache_quota_bytes,
            "percent": pct,
            "over_quota": ws_bytes > quota_bytes,
            "plan_code": (plan_code or "free").strip().lower(),
        }

    def _effective_max_active_users(self) -> int:
        if self._max_active_users_override is not None:
            return self._max_active_users_override
        return MAX_ACTIVE_USERS

    def get_host_disk_status(self) -> dict[str, Any] | None:
        du = self._host_disk_provider()
        if not isinstance(du, dict):
            return None
        free_b = max(0, int(du.get("free_bytes", 0)))
        return {
            **du,
            "min_free_bytes": self.host_disk_min_free_bytes,
            "min_free_mb": self.host_disk_min_free_bytes // (1024 * 1024),
            "low_disk": self.host_disk_min_free_bytes > 0 and free_b < self.host_disk_min_free_bytes,
        }

    def enforce_user_disk_quota(
        self, identity: UserIdentity, *, incoming_bytes: int = 0, force: bool = False,
    ) -> tuple[bool, dict[str, Any]]:
        """Check whether user and host disk have headroom; auto-reclaims cache/stale tmp first."""
        extra = max(0, int(incoming_bytes))
        st = self.get_user_disk_status(identity.user_id, identity.plan_code, force=force, auto_reclaim=True)
        if not force and (st["over_quota"] or (st["used_bytes"] + extra) > st["quota_bytes"]):
            st = self.get_user_disk_status(identity.user_id, identity.plan_code, force=True, auto_reclaim=True)
        projected_over = st["over_quota"] or (st["used_bytes"] + extra) > st["quota_bytes"]
        if projected_over:
            return False, st
        if self.host_disk_min_free_bytes > 0:
            hdu = self.get_host_disk_status()
            if hdu is not None and (int(hdu["free_bytes"]) - extra) < self.host_disk_min_free_bytes:
                return False, {**st, "host_disk_low": True, "host_disk": hdu}
        return True, st

    def runtime_info(self) -> dict[str, Any]:
        with self._lock:
            active_workers = len(self._workers)
            pending_spawns = len(self._pending_spawns)
            stopping_workers = len(self._stopping_workers)
            queued_waiters = len(self._slot_waiters)
            stats = {
                "total_queued": self._total_queued,
                "total_queue_admitted": self._total_queue_admitted,
                "total_capacity_rejected": self._total_capacity_rejected,
                "total_ram_evictions": self._total_ram_evictions,
                "total_disk_evictions": self._total_disk_evictions,
                "peak_active_workers": self._peak_active_workers,
                "last_wait_ms": self._last_wait_ms,
            }
        max_users = self._effective_max_active_users()
        avail_mem = self._host_mem_provider()
        host_disk = self.get_host_disk_status()
        info: dict[str, Any] = {
            "runtime": self.runtime_mode,
            "max_active_users": max_users,
            "active_workers": active_workers,
            "pending_spawns": pending_spawns,
            "stopping_workers": stopping_workers,
            "slots_in_use": active_workers + pending_spawns + stopping_workers,
            "queued_waiters": queued_waiters,
            "slot_queue_max": self.slot_queue_max,
            "slot_wait_timeout_s": self.slot_wait_timeout_s,
            "worker_idle_s": WORKER_IDLE_S,
            "task_max_runtime_s": TASK_MAX_RUNTIME_S,
            "host_min_free_mb": self.host_min_free_bytes // (1024 * 1024),
            "host_emergency_free_mb": self.host_emergency_free_bytes // (1024 * 1024),
            "worker_spawn_ram_reserve_mb": self.worker_spawn_ram_reserve_bytes // (1024 * 1024),
            "host_mem_available_mb": (avail_mem // (1024 * 1024)) if avail_mem is not None else None,
            "host_disk": host_disk,
            "stats": stats,
            "disk_quotas": {
                "thin_provisioned": True,
                "plans_mb": dict(PLAN_DISK_QUOTA_MB),
                "cache_mb": self.cache_quota_bytes // (1024 * 1024),
                "tmp_max_age_h": round(self.tmp_max_age_s / 3600.0, 1),
            },
        }
        shared_manifest = _docker.read_shared_env_manifest(
            (os.environ.get("UMIVO_SHARED_MANIFEST") or "").strip() or _docker.DEFAULT_SHARED_MANIFEST_PATH
        )
        if shared_manifest:
            info["shared_env"] = {
                "readonly_shared": bool(shared_manifest.get("readonly_shared", True)),
                "python_version": shared_manifest.get("python_version"),
                "node_version": shared_manifest.get("node_version"),
                "npm_version": shared_manifest.get("npm_version"),
                "git_version": shared_manifest.get("git_version"),
                "uv_version": shared_manifest.get("uv_version"),
                "chromium_installed": bool(shared_manifest.get("chromium_installed")),
                "curated_packages": shared_manifest.get("curated_packages") or {},
                "total_shared_packages": int(shared_manifest.get("total_shared_packages") or 0),
                "shared_site_mb": round(int(shared_manifest.get("shared_site_bytes") or 0) / (1024 * 1024), 1),
                "chromium_mb": round(int(shared_manifest.get("chromium_bytes") or 0) / (1024 * 1024), 1),
            }
        if self.runtime_mode == "docker":
            c = self.docker_config
            info["limits"] = {
                "memory_mb": c.memory_mb, "memory_swap_mb": c.memory_swap_mb,
                "oom_score_adj": c.oom_score_adj,
                "cpus": c.cpus, "pids_limit": c.pids_limit, "tmpfs_mb": c.tmpfs_mb,
                "max_file_mb": c.max_file_mb, "network": c.network,
                "readonly_rootfs": bool(c.readonly_rootfs),
            }
        return info

    def _save_workers_state(self) -> None:
        if self.runtime_mode != "docker":
            return
        with self._lock:
            snapshot = {
                k: {"container_id": w.container_id, "host": w.host, "port": w.port, "token": w.token,
                    "uid": w.uid, "plan": w.plan_code, "started": time.time() - (time.monotonic() - w.started_at),
                    "previews": [grant for grant, owner in self._preview_grants.items() if owner == k]}
                for k, w in self._workers.items() if w.container_id
            }
            _write_owned_json(self.workers_state_path, snapshot, indent=2, sort_keys=True)

    def _adopt_running_containers(self) -> None:
        if self.docker_client is None:
            return
        saved, now, adopted = _read_json(self.workers_state_path), time.monotonic(), 0
        for item in self.docker_client.list_managed_containers(only_running=False):
            cid = str(item.get("Id") or "")
            labels = item.get("Labels") if isinstance(item.get("Labels"), dict) else {}
            uid_key = str(labels.get("umivo.user_id") or "").strip()
            meta = saved.get(uid_key) if isinstance(saved.get(uid_key), dict) else None
            if (
                str(item.get("State") or "").lower() == "running" and uid_key and SAFE_USER_ID_RE.fullmatch(uid_key)
                and meta and meta.get("container_id") == cid and meta.get("token")
            ):
                ip = _docker.extract_container_ip(item, self.docker_config.network)
                if not ip:
                    insp = self.docker_client.inspect_container(cid)
                    ip = _docker.extract_container_ip(insp or {}, self.docker_config.network)
                port = int(meta.get("port") or self.docker_config.worker_port)
                # The saved ID and token identify this exact container. A slow HTTP
                # response during adoption is not evidence that a running job died.
                if ip:
                    started = meta.get("started")
                    age = max(0.0, time.time() - started) if isinstance(started, (float, int)) else 0.0
                    uid_num = int(meta.get("uid") or self.allocate_uid(uid_key))
                    with self._lock:
                        self._workers[uid_key] = WorkerHandle(
                            user_id=uid_key, uid=uid_num, gid=uid_num, host=ip, port=port, token=str(meta["token"]),
                            proc=None, container_id=cid, runtime="docker", last_active=now, started_at=now - age,
                            alive_checked_at=now, plan_code=str(meta.get("plan") or "free"),
                        )
                        for grant in meta.get("previews") or []:
                            self._preview_grants[grant] = uid_key
                    adopted += 1
                    continue
            if str(item.get("State") or "").lower() == "running":
                # A torn registry must never result in deleting a live user's job.
                raise RuntimeError("Running worker does not match the saved registry")
            if cid:
                try:
                    self.docker_client.remove_container(cid, force=True)
                except _docker.DockerError:
                    pass
        if adopted:
            sys.stderr.write(f"[umivo-web] adopted {adopted} running isolated worker container(s)\n")
            sys.stderr.flush()
        self._save_workers_state()

    def _user_lock(self, user_id: str) -> threading.RLock:
        with self._lock:
            return self._user_locks.setdefault(user_id, threading.RLock())

    def allocate_uid(self, user_id: str) -> int:
        if not SAFE_USER_ID_RE.fullmatch(user_id):
            raise ValueError(f"Unsafe user_id: {user_id!r}")
        with self._lock:
            if user_id in self._uids:
                return self._uids[user_id]
            used = set(self._uids.values())
            cand = 10000 + (int.from_bytes(hashlib.sha256(user_id.encode("utf-8")).digest()[:4], "big") % 50000)
            while cand in used:
                cand = 10000 + ((cand - 9999) % 50000)
            self._uids[user_id] = cand
            _write_owned_json(self.registry_path, self._uids, indent=2, sort_keys=True)
            return cand

    @staticmethod
    def _safe_user_dir(base: Path, user_id: str) -> Path:
        if not SAFE_USER_ID_RE.fullmatch(user_id):
            raise ValueError(f"Unsafe user_id: {user_id!r}")
        target = (base / user_id).resolve()
        if base not in target.parents:
            raise ValueError("Path traversal refused")
        return target

    def user_paths(self, user_id: str) -> tuple[Path, Path, Path, Path]:
        root = self._safe_user_dir(self.users_dir, user_id)
        return root, root / "home", root / "workspace", root / "tmp"

    def user_cache_dir(self, user_id: str) -> Path:
        return self._safe_user_dir(self.caches_dir, user_id)

    def _open_user_dirs(self, user_id: str) -> tuple[int, Path, Path, Path, Path, int]:
        uid = self.allocate_uid(user_id)
        root, home, workspace, tmpdir = self.user_paths(user_id)
        cache_dir = self.user_cache_dir(user_id)
        dir_flags = os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW | _O_CLOEXEC
        users_fd = os.open(str(self.users_dir), dir_flags)
        root_fd: int | None = None
        home_fd: int | None = None
        try:
            root_fd = _ensure_dir_fd(users_fd, user_id, uid, 0o700)
            home_fd = _ensure_dir_fd(root_fd, "home", uid, 0o700)
            for sub in ("workspace", "tmp", "env"):
                sub_fd = _ensure_dir_fd(root_fd, sub, uid, 0o700)
                os.close(sub_fd)
            caches_fd = os.open(str(self.caches_dir), dir_flags)
            try:
                c_fd = _ensure_dir_fd(caches_fd, cache_dir.name, uid, 0o700)
                os.close(c_fd)
            finally:
                os.close(caches_fd)
        except Exception:
            if home_fd is not None:
                os.close(home_fd)
            raise
        finally:
            if root_fd is not None:
                os.close(root_fd)
            os.close(users_fd)
        return uid, root, home, workspace, tmpdir, home_fd

    def ensure_user_dirs(self, user_id: str) -> tuple[int, Path, Path, Path, Path]:
        uid, root, home, workspace, tmpdir, home_fd = self._open_user_dirs(user_id)
        os.close(home_fd)
        return uid, root, home, workspace, tmpdir

    def _session_lock(self, cache_key: str) -> threading.Lock:
        with self._lock:
            if len(self._session_locks) >= 2048:
                self._session_locks = {
                    k: lk for k, lk in self._session_locks.items() if k in self._session_cache or lk.locked()
                }
            return self._session_locks.setdefault(cache_key, threading.Lock())

    def verify_session(self, cookie_header: str) -> UserIdentity | None:
        session_cookie = _extract_session_cookies(cookie_header)
        if not session_cookie:
            return None
        cache_key = hashlib.sha256(session_cookie.encode("utf-8", "ignore")).hexdigest()
        now = time.monotonic()
        with self._lock:
            hit = self._session_cache.get(cache_key)
            if hit and hit[0] > now:
                return hit[1]
        # Single-flight refresh per cookie so burst page-load requests don't stampede /api/v1/me on TTL expiry.
        with self._session_lock(cache_key):
            now = time.monotonic()
            with self._lock:
                hit = self._session_cache.get(cache_key)
                if hit and hit[0] > now:
                    return hit[1]
            status, data = _http_json(
                f"{self.api_url}/api/v1/me",
                headers={"Cookie": session_cookie, "X-Umivo-Harness": "umivo-web"}, timeout=8.0,
            )
            identity: UserIdentity | None = None
            if status == 200 and isinstance(data, dict) and isinstance(data.get("user"), dict):
                user = data["user"]
                sub = data.get("subscription") if isinstance(data.get("subscription"), dict) else {}
                uid_str = str(user.get("id") or "").strip()
                if SAFE_USER_ID_RE.fullmatch(uid_str):
                    identity = UserIdentity(
                        user_id=uid_str, email=str(user.get("email") or "").strip(),
                        display_name=str(user.get("display_name") or "").strip(),
                        plan_code=str(sub.get("plan_code") or "free").strip(),
                        plan_title=str(sub.get("plan_title") or sub.get("plan_code") or "Free").strip(),
                        api_frozen=bool(user.get("api_frozen")),
                        api_freeze_reason=str(user.get("api_freeze_reason") or "").strip(),
                    )
            if identity is not None or status in (401, 403):
                with self._lock:
                    if len(self._session_cache) >= 1024:
                        expired = [k for k, (exp, _) in self._session_cache.items() if exp <= now]
                        for k in expired:
                            self._session_cache.pop(k, None)
                        while len(self._session_cache) >= 1024:
                            self._session_cache.pop(next(iter(self._session_cache)), None)
                    self._session_cache[cache_key] = (
                        now + (SESSION_CACHE_TTL_S if identity is not None else 3.0),
                        identity,
                    )
            return identity

    def invalidate_session(self, cookie_header: str, user_id: str | None = None) -> None:
        session_cookie = _extract_session_cookies(cookie_header)
        if session_cookie:
            cache_key = hashlib.sha256(session_cookie.encode("utf-8", "ignore")).hexdigest()
            with self._lock:
                self._session_cache.pop(cache_key, None)
        if user_id:
            self.stop_worker(user_id)

    def _key_is_valid(self, api_key: str) -> dict[str, Any] | None:
        if not api_key or any(ch in api_key for ch in "\r\n\x00 \t"):
            return None
        status, data = _http_json(
            f"{self.api_url}/v1/gateway/status",
            headers={"Authorization": f"Bearer {api_key}", "X-Umivo-Harness": "umivo-web"}, timeout=8.0,
        )
        return data if status == 200 and isinstance(data, dict) and data.get("ok") else None

    @staticmethod
    def _key_matches_identity(status_payload: dict[str, Any] | None, identity: UserIdentity) -> bool:
        if not isinstance(status_payload, dict) or not status_payload.get("ok"):
            return False
        user_obj = status_payload.get("user")
        if not isinstance(user_obj, dict):
            return False
        return str(user_obj.get("id") or "").strip() == identity.user_id

    def sync_user_credentials(
        self, identity: UserIdentity, cookie_header: str, *, explicit_api_key: str | None = None,
    ) -> None:
        """Ensure isolated auth.json, config.json, and umivo-profile.json are ready for this user."""
        uid, _root, home, workspace, _tmp, home_fd = self._open_user_dirs(identity.user_id)
        try:
            auth_path, config_path, profile_path = home / "auth.json", home / "config.json", home / "umivo-profile.json"

            auth_data = _read_json(auth_path, dir_fd=home_fd, expected_uid=uid)
            api_keys = dict(auth_data.get("api_keys") or {}) if isinstance(auth_data.get("api_keys"), dict) else {}
            current_key = str(api_keys.get("UMIVO_API_KEY") or "").strip()
            status_payload: dict[str, Any] | None = None
            chosen_key = ""

            if explicit_api_key:
                candidate = explicit_api_key.strip()
                if candidate.startswith("umv_") and not any(ch in candidate for ch in "\r\n\x00 \t"):
                    candidate_status = self._key_is_valid(candidate)
                    if self._key_matches_identity(candidate_status, identity):
                        chosen_key = candidate
                        status_payload = candidate_status

            if not chosen_key and current_key:
                cur_status = self._key_is_valid(current_key)
                if self._key_matches_identity(cur_status, identity):
                    chosen_key = current_key
                    status_payload = cur_status

            if not chosen_key:
                session_cookie = _extract_session_cookies(cookie_header) or cookie_header
                st, tok_data = _http_json(
                    f"{self.api_url}/api/v1/auth/canvas-token", method="POST",
                    headers={"Cookie": session_cookie, "X-Umivo-Harness": "umivo-web"}, body={}, timeout=10.0,
                )
                if st == 200 and isinstance(tok_data, dict) and tok_data.get("ok") and tok_data.get("api_key"):
                    minted_key = str(tok_data["api_key"]).strip()
                    minted_status = self._key_is_valid(minted_key)
                    if minted_status is None or self._key_matches_identity(minted_status, identity):
                        chosen_key = minted_key
                        status_payload = minted_status

            if chosen_key and chosen_key != current_key:
                api_keys["UMIVO_API_KEY"] = chosen_key
                auth_data["api_keys"] = api_keys
                _write_owned_json(auth_path, auth_data, uid, uid, dir_fd=home_fd)

            from umivo import umivo_cloud as _umivo
            models: list[str] = []
            preferred_default = _umivo.status_default_model(status_payload) if status_payload else None
            if status_payload:
                models = _umivo.filter_chat_models(status_payload.get("models"))
                default_model = _umivo.pick_default_model(models, preferred=preferred_default) or _umivo.DEFAULT_MODEL
                user_obj = status_payload.get("user") if isinstance(status_payload.get("user"), dict) else {}
                sub_obj = status_payload.get("subscription") if isinstance(status_payload.get("subscription"), dict) else {}
                _write_owned_json(profile_path, {
                    "display_name": str(user_obj.get("display_name") or identity.display_name).strip(),
                    "email": str(user_obj.get("email") or identity.email).strip(),
                    "phone_display": str(user_obj.get("phone_display") or "").strip(),
                    "plan_code": str(sub_obj.get("plan_code") or identity.plan_code).strip(),
                    "plan_title": str(sub_obj.get("plan_title") or identity.plan_title).strip(),
                    "gateway_url": f"{self.api_url}/v1", "models": models,
                    "default_model": default_model, "updated_at": time.time(),
                }, uid, uid, dir_fd=home_fd)
            else:
                default_model = preferred_default or _umivo.DEFAULT_MODEL
            cfg = _read_json(config_path, dir_fd=home_fd, expected_uid=uid)
            cfg_changed = False
            for k, default in (("web_theme", "dark"), ("language", "ru-RU")):
                if k not in cfg:
                    cfg[k] = default
                    cfg_changed = True

            projects = dict(cfg.get("projects") or {}) if isinstance(cfg.get("projects"), dict) else {}
            ws_key = str(workspace)
            if projects.get(ws_key) != "trusted":
                projects[ws_key] = "trusted"
                cfg["projects"] = projects
                cfg_changed = True

            conns = dict(cfg.get("connections") or {}) if isinstance(cfg.get("connections"), dict) else {}
            umivo_entry = dict(conns.get("umivo") or {}) if isinstance(conns.get("umivo"), dict) else {}
            umivo_cfg = dict(umivo_entry.get("config") or {}) if isinstance(umivo_entry.get("config"), dict) else {}
            target_base = f"{self.api_url}/v1"
            next_model = default_model
            cur_effort = str(umivo_cfg.get("reasoning_effort") or cfg.get("reasoning_effort") or "").strip()
            if not cfg.get(_umivo.PERF_MIGRATION_FLAG):
                if _umivo._should_migrate_effort(next_model, cur_effort):
                    cur_effort = _umivo.DEFAULT_EFFORT
                cfg[_umivo.PERF_MIGRATION_FLAG] = True
                cfg_changed = True
            next_effort = cur_effort or _umivo.default_effort(next_model)
            desired = {
                "provider": "openai-responses", "api_base": target_base,
                "api_key_env": "UMIVO_API_KEY", "auth": "api_key",
                "model": next_model, "reasoning_effort": next_effort,
            }
            if (
                umivo_entry.get("name") != "Umivo"
                or any(umivo_cfg.get(k) != v for k, v in desired.items())
                or cfg.get("active_connection") != "umivo"
                or any(cfg.get(k) != desired[k] for k in ("api_base", "api_key_env", "provider"))
            ):
                umivo_cfg.update(desired)
                conns["umivo"] = {"name": "Umivo", "config": umivo_cfg}
                cfg.update({"connections": conns, "active_connection": "umivo", **desired})
                cfg_changed = True

            if cfg_changed or not _reg_file_exists_in_dir(home_fd, config_path.name):
                _write_owned_json(config_path, cfg, uid, uid, dir_fd=home_fd)
        finally:
            os.close(home_fd)

    def _worker_alive(self, handle: WorkerHandle, *, force: bool = False, timeout: float | None = None) -> tuple[bool, bool]:
        if handle.runtime == "docker" and handle.container_id and self.docker_client is not None:
            now = time.monotonic()
            if not force and handle.alive_checked_at > 0 and (now - handle.alive_checked_at) < WORKER_ALIVE_CACHE_S:
                return True, False
            try:
                if timeout is not None:
                    try:
                        insp = self.docker_client.inspect_container(handle.container_id, timeout=timeout)
                    except TypeError:
                        insp = self.docker_client.inspect_container(handle.container_id)
                else:
                    insp = self.docker_client.inspect_container(handle.container_id)
            except _docker.DockerError:
                # A timeout on the Docker socket must not force-remove a running worker.
                handle.alive_checked_at = 0.0
                return True, False
            st = insp.get("State") if isinstance(insp, dict) and isinstance(insp.get("State"), dict) else None
            running = bool(st.get("Running")) if st else False
            oom = bool(st.get("OOMKilled")) if st else False
            handle.alive_checked_at = now if running else 0.0
            return running, oom
        return (handle.proc.poll() is None, False) if handle.proc is not None else (False, False)

    def _query_worker_status(self, handle: WorkerHandle, *, timeout: float = 2.5) -> dict[str, Any] | None:
        status, data = _http_json(
            f"http://{handle.host}:{handle.port}/api/worker/status",
            headers={"Host": f"127.0.0.1:{handle.port}", "Origin": f"http://127.0.0.1:{handle.port}", "Authorization": f"Bearer {handle.token}"},
            timeout=max(0.02, float(timeout)),
        )
        return data if status == 200 and isinstance(data, dict) else None

    def _remove_waiter_locked(self, user_id: str) -> None:
        try:
            self._slot_waiters.remove(user_id)
        except ValueError:
            pass

    def _effective_ram_ok_locked(self) -> tuple[bool, int | None]:
        mem_avail = self._host_mem_provider()
        if self.host_min_free_bytes <= 0 or mem_avail is None:
            return True, mem_avail
        # Include the container about to be spawned (+1) alongside already-spawning containers.
        pending_ram = (len(self._pending_spawns) + 1) * self.worker_spawn_ram_reserve_bytes
        eff_avail = mem_avail - pending_ram
        return eff_avail >= self.host_min_free_bytes, mem_avail

    def _slots_in_use_locked(self) -> int:
        return len(self._workers) + len(self._pending_spawns) + len(self._stopping_workers)

    def _try_evict_worker(self, cand: WorkerHandle) -> bool:
        """Non-blocking eviction of a candidate worker; skips locked users to guarantee zero deadlocks."""
        ulock = self._user_lock(cand.user_id)
        if not ulock.acquire(blocking=False):
            return False
        try:
            with self._admission_cond:
                if self._workers.get(cand.user_id) is not cand:
                    return False
            self.stop_worker(cand.user_id)
            return True
        finally:
            ulock.release()

    def _reserve_slot(self, user_id: str) -> None:
        """Atomically reserve one cloud worker slot + RAM headroom before spawning.

        Holds `self._admission_cond` when checking capacity and adding `user_id` to
        `self._pending_spawns` so concurrent requests for different users can NEVER
        oversubscribe `max_active_users` or burst past `host_min_free_bytes`.
        If full, attempts LRU idle eviction first, then waits in a fair FIFO queue up to
        `self.slot_wait_timeout_s` before raising `CloudCapacityError`.
        """
        deadline = time.monotonic() + self.slot_wait_timeout_s
        queued = False
        wait_started = 0.0
        last_reason = "slots"
        try:
            while True:
                evict_candidates: list[WorkerHandle] = []
                with self._admission_cond:
                    if user_id in self._workers or user_id in self._pending_spawns:
                        if queued:
                            self._remove_waiter_locked(user_id)
                            queued = False
                        return

                    max_users = self._effective_max_active_users()
                    in_use = self._slots_in_use_locked()
                    slots_ok = in_use < max_users
                    ram_ok, mem_avail = self._effective_ram_ok_locked()
                    is_front = (not self._slot_waiters) or (self._slot_waiters[0] == user_id)

                    if slots_ok and ram_ok and is_front:
                        self._pending_spawns.add(user_id)
                        if queued:
                            self._remove_waiter_locked(user_id)
                            queued = False
                            self._total_queue_admitted += 1
                            self._last_wait_ms = int((time.monotonic() - wait_started) * 1000)
                        total_now = len(self._workers) + len(self._pending_spawns)
                        if total_now > self._peak_active_workers:
                            self._peak_active_workers = total_now
                        self._admission_cond.notify_all()
                        return

                    last_reason = "slots" if not slots_ok else ("ram" if not ram_ok else "queue")
                    if slots_ok and ram_ok and not is_front:
                        self._admission_cond.notify_all()

                    if not queued and self.slot_wait_timeout_s > 0 and self.slot_queue_max > 0:
                        if len(self._slot_waiters) < self.slot_queue_max:
                            self._slot_waiters.append(user_id)
                            queued = True
                            wait_started = time.monotonic()
                            self._total_queued += 1

                    # Snapshot eviction candidates only when capacity is needed and we are at queue front (or not queued)
                    if (not slots_ok or not ram_ok) and (not self._slot_waiters or self._slot_waiters[0] == user_id):
                        evict_candidates = sorted(
                            (w for k, w in self._workers.items() if k != user_id),
                            key=lambda w: w.last_active,
                        )

                evicted_any = False
                has_deadline = self.slot_wait_timeout_s > 0
                for cand in evict_candidates:
                    with self._admission_cond:
                        in_use = self._slots_in_use_locked()
                        ram_now_ok, _ = self._effective_ram_ok_locked()
                        if in_use < self._effective_max_active_users() and ram_now_ok:
                            break
                    probe_timeout = 2.5
                    if has_deadline:
                        rem = deadline - time.monotonic()
                        if rem <= 0.01:
                            break
                        probe_timeout = max(0.02, min(2.5, rem))
                    try:
                        alive, _ = self._worker_alive(cand, timeout=probe_timeout)
                    except TypeError:
                        alive, _ = self._worker_alive(cand)
                    if not alive:
                        if self._try_evict_worker(cand):
                            evicted_any = True
                        continue
                    if has_deadline:
                        rem = deadline - time.monotonic()
                        if rem <= 0.01:
                            break
                        probe_timeout = max(0.02, min(2.5, rem))
                    try:
                        st = self._query_worker_status(cand, timeout=probe_timeout)
                    except TypeError:
                        st = self._query_worker_status(cand)
                    if st is not None and not st.get("busy") and not st.get("warming"):
                        if self._try_evict_worker(cand):
                            evicted_any = True

                if evicted_any:
                    continue

                with self._admission_cond:
                    in_use = self._slots_in_use_locked()
                    ram_ok_now, mem_avail_now = self._effective_ram_ok_locked()
                    is_front_now = (not self._slot_waiters) or (self._slot_waiters[0] == user_id)
                    if in_use < self._effective_max_active_users() and ram_ok_now and is_front_now:
                        continue
                    # Fast-fail if zero workers are running/pending/stopping and host RAM is still critically low
                    no_workers_to_free = (in_use == 0 and not ram_ok_now)
                    remaining = deadline - time.monotonic()
                    if not queued or no_workers_to_free or remaining <= 0 or self._stop.is_set():
                        if queued:
                            self._remove_waiter_locked(user_id)
                            queued = False
                        self._total_capacity_rejected += 1
                        self._admission_cond.notify_all()
                        if last_reason == "ram" or no_workers_to_free:
                            avail_mb = (mem_avail_now or 0) // (1024 * 1024)
                            need_mb = self.host_min_free_bytes // (1024 * 1024)
                            sys.stderr.write(
                                f"[umivo-web] refusing worker spawn for {user_id}: "
                                f"host MemAvailable={avail_mb} MiB < reserve {need_mb} MiB "
                                f"(active={len(self._workers)}, pending={len(self._pending_spawns)})\n"
                            )
                            sys.stderr.flush()
                            raise CloudCapacityError(
                                "Облачный сервер временно под высокой нагрузкой по памяти. Повторите через минуту или используйте десктоп-приложение Umivo."
                            )
                        raise CloudCapacityError(
                            "Все облачные слоты сейчас заняты активными задачами. Повторите через минуту или используйте десктоп-приложение Umivo."
                        )
                    self._admission_cond.wait(timeout=min(remaining, 1.0))
        except BaseException:
            if queued:
                with self._admission_cond:
                    self._remove_waiter_locked(user_id)
                    self._admission_cond.notify_all()
            raise

    def _release_slot_reservation(self, user_id: str) -> None:
        with self._admission_cond:
            self._pending_spawns.discard(user_id)
            self._admission_cond.notify_all()

    def _spawn_docker_worker(self, user_id: str, *, plan_code: str = "free") -> WorkerHandle:
        assert self.docker_client is not None
        uid, root, home, workspace, tmpdir = self.ensure_user_dirs(user_id)
        token, cname = secrets.token_urlsafe(24), _docker.worker_container_name(user_id)
        try:
            if self.docker_client.inspect_container(cname) is not None:
                self.docker_client.remove_container(cname, force=True)
        except _docker.DockerError:
            pass

        quota_mb = max(1, self.quota_bytes_for_plan(plan_code) // (1024 * 1024))
        spec = _docker.build_worker_container_spec(
            config=self.docker_config, user_id=user_id, uid=uid, token=token,
            container_user_root=root, container_home=home, container_workspace=workspace, container_tmp=tmpdir,
            api_url=self.api_url, public_origin=UMIVO_PUBLIC_ORIGIN,
            playwright_dir=(os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or "").strip() or "/opt/ms-playwright",
            disk_quota_mb=quota_mb, container_user_env=root / "env",
        )
        cid = self.docker_client.create_container(cname, spec)
        try:
            self.docker_client.start_container(cid)
            insp = self.docker_client.inspect_container(cid) or {}
            ip = _docker.extract_container_ip(insp, self.docker_config.network) or cname
            port = self.docker_config.worker_port
            if not _docker.wait_for_worker_ready(ip, port, token, timeout_s=20.0):
                raise RuntimeError(f"Isolated worker container for {user_id} did not become ready in time")
        except Exception:
            try:
                self.docker_client.remove_container(cid, force=True)
            except _docker.DockerError:
                pass
            raise

        now = time.monotonic()
        return WorkerHandle(
            user_id=user_id, uid=uid, gid=uid, host=ip, port=port, token=token,
            proc=None, container_id=cid, runtime="docker", last_active=now, started_at=now,
            alive_checked_at=now, plan_code=plan_code,
        )

    def _spawn_worker(self, user_id: str, *, plan_code: str = "free") -> WorkerHandle:
        if self.runtime_mode == "docker":
            return self._spawn_docker_worker(user_id, plan_code=plan_code)

        uid, root, home, workspace, tmpdir = self.ensure_user_dirs(user_id)
        pw_dir = (os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or "").strip()
        if not pw_dir and Path("/opt/ms-playwright").is_dir():
            pw_dir = "/opt/ms-playwright"
        quota_mb = max(1, self.quota_bytes_for_plan(plan_code) // (1024 * 1024))
        clean_env = _docker.worker_env(
            uid=uid, root=root, home=home, tmpdir=tmpdir, cache_dir=str(self.user_cache_dir(user_id)),
            api_url=self.api_url, public_origin=UMIVO_PUBLIC_ORIGIN, isolation="process",
            path_env=os.environ.get("PATH") or "/usr/local/bin:/usr/bin:/bin",
            playwright_dir=pw_dir, disk_quota_mb=quota_mb, user_env_dir=root / "env",
        )
        if os.environ.get("PYTHONPATH"):
            clean_env["PYTHONPATH"] = os.environ["PYTHONPATH"]
        osutil.add_source_checkout(clean_env)

        py_cmd = [sys.executable, "-m", "umivo.web_worker", "--cwd", str(workspace), "--port", "0"]
        setpriv = shutil.which("setpriv")
        cmd = (
            [setpriv, f"--reuid={uid}", f"--regid={uid}", "--clear-groups", "--no-new-privs", "--", *py_cmd]
            if os.geteuid() == 0 and setpriv else py_cmd
        )

        def _preexec() -> None:
            os.umask(0o077)
            for res_name, val in ((resource.RLIMIT_CORE, (0, 0)), (resource.RLIMIT_NOFILE, (SANDBOX_NOFILE, SANDBOX_NOFILE)), (resource.RLIMIT_NPROC, (SANDBOX_NPROC, SANDBOX_NPROC))):
                try:
                    resource.setrlimit(res_name, val)
                except (OSError, ValueError):
                    pass
            if os.geteuid() == 0 and not setpriv:
                os.setgroups([])
                os.setgid(uid)
                os.setuid(uid)

        proc = subprocess.Popen(
            cmd, cwd=str(workspace), env=clean_env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, preexec_fn=_preexec, start_new_session=True,
        )
        ready_line, deadline = "", time.monotonic() + 15.0
        stdout_buf, stderr_tail = bytearray(), bytearray()
        assert proc.stdout is not None and proc.stderr is not None
        sel = selectors.DefaultSelector()
        try:
            sel.register(proc.stdout, selectors.EVENT_READ, "stdout")
            sel.register(proc.stderr, selectors.EVENT_READ, "stderr")
            while not ready_line and sel.get_map():
                rem = deadline - time.monotonic()
                if rem <= 0:
                    break
                for key, _mask in sel.select(timeout=min(0.25, rem)):
                    try:
                        chunk = os.read(key.fd, 4096)
                    except OSError:
                        chunk = b""
                    if not chunk:
                        sel.unregister(key.fileobj)
                        continue
                    if key.data == "stderr":
                        stderr_tail.extend(chunk)
                        if len(stderr_tail) > 8192:
                            del stderr_tail[:-8192]
                    else:
                        stdout_buf.extend(chunk)
                        while b"\n" in stdout_buf:
                            nl = stdout_buf.index(b"\n")
                            raw_line = bytes(stdout_buf[:nl])
                            del stdout_buf[:nl + 1]
                            if raw_line.startswith(b"READY "):
                                ready_line = raw_line[6:].decode("utf-8", "replace").strip()
                                break
                        if len(stdout_buf) > 65536:
                            del stdout_buf[:-65536]
                        if ready_line:
                            break
        finally:
            sel.close()

        info: dict[str, Any] | None = None
        if ready_line:
            try:
                parsed_info = json.loads(ready_line)
                if isinstance(parsed_info, dict) and "port" in parsed_info and "token" in parsed_info:
                    info = parsed_info
            except ValueError:
                info = None

        if info is None:
            self._terminate_proc(proc)
            for pipe in (proc.stdout, proc.stderr):
                if pipe is not None:
                    try:
                        pipe.close()
                    except OSError:
                        pass
            err_tail = stderr_tail.decode("utf-8", "replace").strip()
            raise RuntimeError(f"Worker for {user_id} failed to start: {err_tail[:400]}")

        now = time.monotonic()
        handle = WorkerHandle(
            user_id=user_id, uid=uid, gid=uid, host="127.0.0.1", port=int(info["port"]), token=str(info["token"]),
            proc=proc, container_id=None, runtime="process", last_active=now, started_at=now, plan_code=plan_code,
        )
        threading.Thread(target=self._drain_pipes, args=(proc,), daemon=True).start()
        return handle

    @staticmethod
    def _terminate_proc(proc: subprocess.Popen[Any], timeout_s: float = 4.0) -> None:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except OSError:
            try:
                proc.terminate()
            except OSError:
                pass
        try:
            proc.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                try:
                    proc.kill()
                except OSError:
                    pass
            try:
                proc.wait(timeout=2.0)
            except Exception:  # noqa: BLE001
                pass

    @staticmethod
    def _drain_pipes(proc: subprocess.Popen[Any]) -> None:
        pipes = [p for p in (proc.stdout, proc.stderr) if p is not None]
        sel = selectors.DefaultSelector()
        try:
            for pipe in pipes:
                try:
                    sel.register(pipe, selectors.EVENT_READ)
                except (OSError, ValueError):
                    pass
            while sel.get_map():
                for key, _mask in sel.select(timeout=1.0):
                    try:
                        chunk = os.read(key.fd, 8192)
                    except OSError:
                        chunk = b""
                    if not chunk:
                        sel.unregister(key.fileobj)
        except OSError:
            pass
        finally:
            sel.close()
            for pipe in pipes:
                try:
                    pipe.close()
                except OSError:
                    pass

    def get_worker(self, identity: UserIdentity, cookie_header: str) -> WorkerHandle:
        with self._user_lock(identity.user_id):
            with self._lock:
                existing = self._workers.get(identity.user_id)
            if existing is not None:
                alive, oom = self._worker_alive(existing)
                if alive:
                    existing.last_active = time.monotonic()
                    existing.plan_code = identity.plan_code
                    return existing
                if oom:
                    sys.stderr.write(f"[umivo-web] worker for {identity.user_id} was OOMKilled; respawning fresh container\n")
                    sys.stderr.flush()
                self.stop_worker(identity.user_id)
            self.sync_user_credentials(identity, cookie_header)
            self._reserve_slot(identity.user_id)
            try:
                worker = self._spawn_worker(identity.user_id, plan_code=identity.plan_code)
            except BaseException:
                self._release_slot_reservation(identity.user_id)
                raise
            with self._admission_cond:
                self._pending_spawns.discard(identity.user_id)
                self._workers[identity.user_id] = worker
                if len(self._workers) > self._peak_active_workers:
                    self._peak_active_workers = len(self._workers)
                self._admission_cond.notify_all()
            self._save_workers_state()
            return worker

    def register_preview_grant(self, grant: str, user_id: str) -> None:
        if not grant or len(grant) < 16:
            return
        with self._lock:
            existing = self._preview_grants.get(grant)
            if existing is not None and existing != user_id:
                return
            if existing == user_id:
                del self._preview_grants[grant]
            user_grants = [g for g, u in self._preview_grants.items() if u == user_id]
            while len(user_grants) >= 64:
                self._preview_grants.pop(user_grants.pop(0), None)
            while len(self._preview_grants) >= 1024:
                self._preview_grants.pop(next(iter(self._preview_grants)), None)
            self._preview_grants[grant] = user_id

    def worker_for_preview_grant(self, grant: str) -> WorkerHandle | None:
        with self._lock:
            uid_key = self._preview_grants.get(grant)
            handle = self._workers.get(uid_key) if uid_key else None
        if handle is not None and self._worker_alive(handle)[0]:
            handle.last_active = time.monotonic()
            return handle
        return None

    def _stop_worker_if(
        self,
        user_id: str,
        *,
        expected: WorkerHandle | None = None,
        min_idle_s: float | None = None,
    ) -> None:
        with self._user_lock(user_id):
            with self._lock:
                cur = self._workers.get(user_id)
                if cur is None or (expected is not None and cur is not expected):
                    return
                if min_idle_s is not None and (time.monotonic() - cur.last_active) <= min_idle_s:
                    return
            self.stop_worker(user_id)

    def stop_worker(self, user_id: str) -> None:
        with self._user_lock(user_id):
            with self._admission_cond:
                handle = self._workers.pop(user_id, None)
                self._preview_grants = {g: u for g, u in self._preview_grants.items() if u != user_id}
                if handle is None:
                    return
                self._stopping_workers.add(user_id)
            try:
                _HTTP_POOL.drop_host(handle.host, handle.port)
                if handle.runtime == "docker" and handle.container_id and self.docker_client is not None:
                    for fn in (lambda: self.docker_client.stop_container(handle.container_id, timeout_s=5),  # type: ignore[union-attr,arg-type]
                               lambda: self.docker_client.remove_container(handle.container_id, force=True)):  # type: ignore[union-attr,arg-type]
                        try:
                            fn()
                        except _docker.DockerError:
                            pass
                    self._save_workers_state()
                    return
                if handle.proc is None:
                    return
                self._terminate_proc(handle.proc, timeout_s=4.0)
            finally:
                with self._admission_cond:
                    self._stopping_workers.discard(user_id)
                    self._admission_cond.notify_all()

    def _evict_under_ram_pressure(self) -> None:
        """Proactively evict idle workers if already-running containers push host RAM below emergency reserve."""
        if self.host_emergency_free_bytes <= 0:
            return
        mem_avail = self._host_mem_provider()
        if mem_avail is None or mem_avail >= self.host_emergency_free_bytes:
            return
        with self._lock:
            candidates = sorted(self._workers.values(), key=lambda w: w.last_active)
        if not candidates:
            return
        avail_mb = mem_avail // (1024 * 1024)
        emerg_mb = self.host_emergency_free_bytes // (1024 * 1024)
        sys.stderr.write(
            f"[umivo-web] host RAM pressure detected (MemAvailable={avail_mb} MiB < {emerg_mb} MiB); "
            f"proactively evicting idle workers\n"
        )
        sys.stderr.flush()
        for cand in candidates:
            cur_mem = self._host_mem_provider()
            if cur_mem is None or cur_mem >= self.host_min_free_bytes:
                break
            st = self._query_worker_status(cand)
            if st is not None and not st.get("busy") and not st.get("warming"):
                if self._try_evict_worker(cand):
                    with self._lock:
                        self._total_ram_evictions += 1

    def _enforce_host_disk_pressure(self) -> None:
        """Actively reclaim caches/stale tmp under low host disk, and stop largest runaway worker under emergency."""
        if self.host_disk_min_free_bytes <= 0:
            return
        hdu = self.get_host_disk_status()
        if hdu is None or int(hdu["free_bytes"]) >= self.host_disk_min_free_bytes:
            return
        with self._lock:
            snapshot = list(self._workers.items())
        # Step 1: reclaim reproducible caches & stale tmp across running users (never deletes project files)
        for uid_key, _w in snapshot:
            try:
                _prune_stale_tmp(self.user_paths(uid_key)[3], self.tmp_max_age_s)
                _prune_dir_lru(self.user_cache_dir(uid_key), int(self.cache_quota_bytes * 0.3))
            except OSError:
                continue
        if self.host_disk_emergency_free_bytes <= 0:
            return
        hdu = self.get_host_disk_status()
        if hdu is None or int(hdu["free_bytes"]) >= self.host_disk_emergency_free_bytes:
            return
        # Step 2: emergency host disk (<5 GiB free) -> stop running worker(s) with largest workspace usage to halt writes
        ranked: list[tuple[int, str, WorkerHandle]] = []
        for uid_key, w in snapshot:
            try:
                used_b = self.get_user_disk_status(uid_key, w.plan_code, force=True, auto_reclaim=False)["used_bytes"]
                ranked.append((int(used_b), uid_key, w))
            except Exception:  # noqa: BLE001
                continue
        ranked.sort(key=lambda item: item[0], reverse=True)
        for used_b, uid_key, w in ranked:
            cur_hdu = self.get_host_disk_status()
            if cur_hdu is None or int(cur_hdu["free_bytes"]) >= self.host_disk_emergency_free_bytes:
                break
            sys.stderr.write(
                f"[umivo-web] host disk emergency (free={_fmt_gb_mb(int(cur_hdu['free_bytes']))}); "
                f"stopping largest worker {uid_key} ({_fmt_gb_mb(used_b)}) to halt disk writes\n"
            )
            sys.stderr.flush()
            if self._try_evict_worker(w):
                with self._lock:
                    self._total_disk_evictions += 1

    def _reap_loop(self) -> None:
        while not self._stop.wait(15.0):
            try:
                now = time.monotonic()
                with self._lock:
                    snapshot = list(self._workers.items())
                dead: list[tuple[str, WorkerHandle]] = []
                idle_stale: list[tuple[str, WorkerHandle]] = []
                for uid_key, w in snapshot:
                    if self._stop.is_set():
                        return
                    alive, oom = self._worker_alive(w)
                    if not alive:
                        if oom:
                            sys.stderr.write(f"[umivo-web] reaping OOMKilled container for {uid_key}\n")
                            sys.stderr.flush()
                        dead.append((uid_key, w))
                    elif (now - w.last_active) > WORKER_IDLE_S:
                        st = self._query_worker_status(w)
                        if st is None:
                            # Status timeout on a live worker may indicate heavy load; do not kill mid-turn.
                            continue
                        # An older gateway can still own the browser socket. Only
                        # the worker knows when that listener last saw activity.
                        if not st.get("busy") and st.get("idle_for", WORKER_IDLE_S) < WORKER_IDLE_S:
                            w.last_active = now - max(0, st["idle_for"])
                        elif (st.get("busy") or st.get("warming")) and (now - w.started_at) < TASK_MAX_RUNTIME_S:
                            w.last_active = now
                        else:
                            idle_stale.append((uid_key, w))
                for uid_key, w in dead:
                    self._stop_worker_if(uid_key, expected=w)
                for uid_key, w in idle_stale:
                    self._stop_worker_if(uid_key, expected=w, min_idle_s=WORKER_IDLE_S)
                    _prune_stale_tmp(self.user_paths(uid_key)[3], self.tmp_max_age_s)
                self._evict_under_ram_pressure()
                self._enforce_host_disk_pressure()
                # Active disk-quota & cache-cap enforcement across running workers
                for uid_key, w in snapshot:
                    try:
                        dst = self.get_user_disk_status(uid_key, w.plan_code, force=False, auto_reclaim=True)
                        hard_cap = int(dst["quota_bytes"] * DISK_HARD_KILL_FACTOR)
                        if dst["used_bytes"] > hard_cap:
                            dst = self.get_user_disk_status(uid_key, w.plan_code, force=True, auto_reclaim=True)
                            if dst["used_bytes"] > hard_cap:
                                sys.stderr.write(
                                    f"[umivo-web] stopping runaway worker for {uid_key}: "
                                    f"disk usage {_fmt_gb_mb(dst['used_bytes'])} > hard limit {_fmt_gb_mb(hard_cap)}\n"
                                )
                                sys.stderr.flush()
                                self._stop_worker_if(uid_key, expected=w)
                    except Exception:  # noqa: BLE001
                        continue
            except Exception as exc:  # noqa: BLE001
                sys.stderr.write(f"[umivo-web] reaper error: {exc}\n")
                sys.stderr.flush()

    def shutdown(self) -> None:
        self._stop.set()
        with self._admission_cond:
            self._admission_cond.notify_all()
        if self.runtime_mode == "docker":
            self._save_workers_state()
            with self._lock:
                snapshot = list(self._workers.items())
            for uid_key, w in snapshot:
                st = self._query_worker_status(w)
                # Leave active workers for the replacement gateway to adopt.
                if st is not None and not any(st.get(k) for k in
                                              ("busy", "warming", "terminals", "active_turns", "active_tasks")):
                    self._stop_worker_if(uid_key, expected=w)
            return
        with self._lock:
            snapshot = list(self._workers.items())
        for uid_key, w in snapshot:
            self._stop_worker_if(uid_key, expected=w)


class GatewayHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True
    supervisor: GatewaySupervisor

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        msg = _sanitize_log_text((format % args) if args else str(format))
        sys.stderr.write(f"[umivo-web] {self.address_string()} - {msg}\n")
        sys.stderr.flush()

    def _reply(self, status: int, body: bytes, content_type: str, headers: dict[str, str] | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if not any(k.lower() == "cache-control" for k in (headers or ())):
            self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
        if self.close_connection:
            self.send_header("Connection", "close")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, payload: Any) -> None:
        self._reply(status, json.dumps(payload, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def _read_request_body(self) -> bytes:
        te = (self.headers.get("Transfer-Encoding") or "").strip().lower()
        if te:
            if te != "chunked":
                raise ValueError("unsupported_transfer_encoding")
            chunks = bytearray()
            while True:
                size_line = self.rfile.readline(128)
                if not size_line or not size_line.endswith(b"\n"):
                    raise ValueError("malformed_body")
                size_token = size_line.split(b";", 1)[0].strip()
                try:
                    chunk_len = int(size_token, 16)
                except ValueError as exc:
                    raise ValueError("malformed_body") from exc
                if chunk_len < 0:
                    raise ValueError("malformed_body")
                if chunk_len == 0:
                    for _ in range(64):
                        tr = self.rfile.readline(4096)
                        if tr in (b"", b"\r\n", b"\n"):
                            break
                    break
                if len(chunks) + chunk_len > BODY_MAX:
                    raise ValueError("body_too_large")
                data = self.rfile.read(chunk_len)
                if len(data) != chunk_len:
                    raise ValueError("malformed_body")
                chunks.extend(data)
                if self.rfile.read(2) != b"\r\n":
                    raise ValueError("malformed_body")
            return bytes(chunks)

        raw_cl = self.headers.get("Content-Length")
        if raw_cl is None:
            return b""
        try:
            n = int(raw_cl.strip())
        except ValueError as exc:
            raise ValueError("malformed_body") from exc
        if n < 0:
            raise ValueError("malformed_body")
        if n == 0:
            return b""
        if n > BODY_MAX:
            raise ValueError("body_too_large")
        data = self.rfile.read(n)
        if len(data) != n:
            raise ValueError("malformed_body")
        return data

    def _send_upstream_headers(self, resp: http.client.HTTPResponse) -> None:
        self.send_response(resp.status, resp.reason)
        for k, v in resp.getheaders():
            low = k.lower()
            if low not in HOP_BY_HOP_HEADERS and low != "content-length":
                self.send_header(k, v)

    def _proxy(self, worker: WorkerHandle, method: str, target_path: str, req_body: bytes | None) -> int:
        is_sse_route = target_path.split("?", 1)[0].endswith("/events")
        fwd_headers: dict[str, str] = {
            "Host": f"127.0.0.1:{worker.port}",
            "Origin": f"http://127.0.0.1:{worker.port}",
            "Authorization": f"Bearer {worker.token}",
            "Connection": "close" if is_sse_route else "keep-alive",
            **{k: v for k, v in self.headers.items() if k.lower() not in _STRIP_FWD_HEADERS},
        }
        if req_body is not None:
            fwd_headers["Content-Length"] = str(len(req_body))

        conn: http.client.HTTPConnection | None = None
        keep_pooled = False
        headers_sent = False
        upstream_status = 0
        try:
            resp = None
            for attempt in range(2):
                conn, reused = (
                    (http.client.HTTPConnection(worker.host, worker.port, timeout=300), False)
                    if is_sse_route else _HTTP_POOL.acquire(worker.host, worker.port, timeout=300)
                )
                try:
                    conn.request(method, target_path, body=req_body, headers=fwd_headers)
                    resp = conn.getresponse()
                    break
                except _CONN_RESET_ERRORS:
                    _safe_close(conn)
                    conn = None
                    if reused and attempt == 0 and method in ("GET", "HEAD"):
                        continue
                    raise
            assert conn is not None and resp is not None
            upstream_status = int(resp.status)

            if "text/event-stream" in (resp.getheader("Content-Type") or "").lower():
                headers_sent = True
                self._send_upstream_headers(resp)
                self.send_header("X-Accel-Buffering", "no")
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True
                with self.supervisor._drain:
                    self._streaming = True
                    self.supervisor._requests -= 1
                    self.supervisor._streams += 1
                    self.supervisor._drain.notify_all()
                raw_sock = getattr(resp, "fp", None)
                while True:
                    chunk = raw_sock.read1(4096) if hasattr(raw_sock, "read1") else resp.read(1024)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    self.wfile.flush()
                    worker.last_active = time.monotonic()
            else:
                cl_hdr = resp.getheader("Content-Length")
                cl: int | None = None
                if cl_hdr is not None:
                    try:
                        parsed_cl = int(cl_hdr.strip())
                        if parsed_cl >= 0:
                            cl = parsed_cl
                    except ValueError:
                        cl = None
                if method == "HEAD" or resp.status in (204, 304):
                    resp.read()
                    if not is_sse_route and not resp.will_close:
                        _HTTP_POOL.release(worker.host, worker.port, conn)
                        keep_pooled = True
                    headers_sent = True
                    self._send_upstream_headers(resp)
                    if cl is not None and resp.status != 204:
                        self.send_header("Content-Length", str(cl))
                    self.end_headers()
                elif cl is not None and cl <= _STREAM_THRESHOLD_BYTES:
                    data = resp.read()
                    if not is_sse_route and not resp.will_close:
                        _HTTP_POOL.release(worker.host, worker.port, conn)
                        keep_pooled = True
                    headers_sent = True
                    self._send_upstream_headers(resp)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    if data:
                        self.wfile.write(data)
                elif cl is not None:
                    headers_sent = True
                    self._send_upstream_headers(resp)
                    self.send_header("Content-Length", str(cl))
                    self.end_headers()
                    remaining = cl
                    while remaining > 0:
                        chunk = resp.read(min(65536, remaining))
                        if not chunk:
                            self.close_connection = True
                            break
                        self.wfile.write(chunk)
                        remaining -= len(chunk)
                        worker.last_active = time.monotonic()
                    if remaining == 0 and not is_sse_route and not resp.will_close:
                        _HTTP_POOL.release(worker.host, worker.port, conn)
                        keep_pooled = True
                else:
                    headers_sent = True
                    self._send_upstream_headers(resp)
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.close_connection = True
                    while True:
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        worker.last_active = time.monotonic()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True
        except Exception as exc:  # noqa: BLE001
            self.close_connection = True
            if self._streaming:
                return upstream_status
            alive, oom = self.supervisor._worker_alive(worker, force=True)
            if not alive:
                self.supervisor._stop_worker_if(worker.user_id, expected=worker)
                if oom and not headers_sent:
                    self._json(503, {
                        "error": "Рабочий контейнер превысил лимит памяти и был остановлен. Повторите запрос — запустится чистый контейнер.",
                        "code": "worker_oom",
                    })
                    return 503
            if not headers_sent:
                self._json(502, {"error": f"Ошибка связи с рабочим процессом Umivo: {exc}", "code": "bad_gateway"})
        finally:
            if conn is not None and not keep_pooled:
                _safe_close(conn)
        return upstream_status

    def _handle(self, method: str) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path

        sup = self.supervisor
        if method in ("GET", "HEAD") and path in ("/alive", "/health"):
            payload = {"status": "ok", "service": "umivo-web"}
            if sup._retired:
                payload["status"] = "draining"
            self._json(200, payload)
            return

        if sup._retired:
            self.close_connection = True
            self._json(503, {"ready": False})
            return
        if method in ("GET", "HEAD") and path == "/_umivo/standby":
            self._json(200 if not sup._ready.is_set() else 409, {"standby": not sup._ready.is_set()})
            return
        if method in ("GET", "HEAD") and path == "/_umivo/ready":
            self._json(200 if sup._ready.is_set() else 503, {"ready": sup._ready.is_set()})
            return
        # Hold the original request during handoff. Do not forward or retry a POST twice.
        sup._ready.wait(45)
        with sup._drain:
            active = sup._ready.is_set()
            if active:
                self._streaming = False
                sup._requests += 1
        if not active:
            self.close_connection = True
            self._json(503, {"error": "Gateway handoff in progress"})
            return
        try:
            self._dispatch(method, parsed)
        finally:
            with sup._drain:
                if self._streaming:
                    sup._streams -= 1
                else:
                    sup._requests -= 1
                sup._drain.notify_all()

    def _dispatch(self, method: str, parsed: urllib.parse.SplitResult) -> None:
        path = parsed.path
        if method in ("GET", "HEAD") and path == "/_umivo/capacity":
            expected_tok = self.supervisor.admin_internal_token
            got_tok = (self.headers.get("X-Umivo-Internal-Token") or "").strip()
            if not expected_tok or not got_tok or not hmac.compare_digest(got_tok, expected_tok):
                self._json(401, {"error": "unauthorized", "code": "unauthorized"})
                return
            self._json(200, self.supervisor.runtime_info())
            return

        if method in ("GET", "HEAD") and path in LOGIN_ASSETS:
            fname, ctype = LOGIN_ASSETS[path]
            raw = _read_cached_asset(WEB_DIR / fname)
            if raw is not None:
                self._reply(200, raw, ctype, {"Cache-Control": "public, max-age=300"})
                return

        if method in ("GET", "HEAD") and path.startswith("/__preview/"):
            parts = path.split("/")
            preview_worker = self.supervisor.worker_for_preview_grant(parts[2] if len(parts) > 3 else "")
            if preview_worker is not None:
                self._proxy(preview_worker, method, self.path, None)
                return

        cookie_header = self.headers.get("Cookie") or ""
        identity = self.supervisor.verify_session(cookie_header)
        if identity is None:
            lang, explicit_lang = _resolve_login_lang(
                parsed.query, cookie_header, self.headers.get("Accept-Language") or "",
            )
            if path.startswith(("/api/", "/__preview/", "/_umivo/")) or method not in ("GET", "HEAD"):
                if method not in ("GET", "HEAD"):
                    self.close_connection = True
                err_msg = "Sign in to Umivo required." if lang == "en" else "Требуется вход в аккаунт Umivo."
                self._json(401, {"error": err_msg, "code": "unauthenticated"})
                return
            login_hdrs = {
                "Content-Security-Policy": _LOGIN_CSP,
                "Content-Language": lang,
                "Vary": "Cookie, Accept-Language",
            }
            if explicit_lang:
                login_hdrs["Set-Cookie"] = _lang_cookie_header(lang)
            self._reply(200, _login_page_html(lang), "text/html; charset=utf-8", login_hdrs)
            return

        if method not in ("GET", "HEAD"):
            origin_hdr = self.headers.get("Origin")
            if origin_hdr:
                if not _origin_allowed(origin_hdr):
                    self.close_connection = True
                    self._json(403, {"error": "Недопустимый Origin запроса.", "code": "csrf_rejected"})
                    return
            else:
                fetch_site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
                ref_origin = _referer_origin(self.headers.get("Referer"))
                if fetch_site == "cross-site" or (
                    ref_origin is not None and (not ref_origin or not _origin_allowed(ref_origin))
                ):
                    self.close_connection = True
                    self._json(403, {"error": "Недопустимый Origin запроса.", "code": "csrf_rejected"})
                    return

        if method in ("GET", "HEAD") and path.startswith("/api/model-icons/") and path.endswith(".svg"):
            icon_body = modelicons.svg(path[len("/api/model-icons/"):-4])
            if icon_body is None:
                self._reply(404, b"No such icon.\n", "text/plain; charset=utf-8")
                return
            self._reply(200, icon_body, "image/svg+xml", {
                "Cache-Control": "public, max-age=604800",
                "Content-Security-Policy": "sandbox; default-src 'none'; style-src 'unsafe-inline'",
            })
            return

        if method in ("GET", "HEAD") and path in _STATIC_WEB_ASSETS:
            data, ctype = _STATIC_WEB_ASSETS[path]
            etag = f'"{_STATIC_WEB_VER}"'
            qs_v = urllib.parse.parse_qs(parsed.query).get("v", [""])[0]
            cache_hdr = "public, max-age=31536000, immutable" if qs_v == _STATIC_WEB_VER else "no-cache"
            extra_hdrs = {
                "Cache-Control": cache_hdr,
                "ETag": etag,
                "Content-Security-Policy": _APP_STATIC_CSP,
            }
            if etag in (self.headers.get("If-None-Match") or ""):
                self._reply(304, b"", ctype, extra_hdrs)
                return
            if path in _STATIC_WEB_GZ and "gzip" in (self.headers.get("Accept-Encoding") or "").lower():
                data = _STATIC_WEB_GZ[path]
                extra_hdrs["Content-Encoding"] = "gzip"
                extra_hdrs["Vary"] = "Accept-Encoding"
            self._reply(200, data, ctype, extra_hdrs)
            return

        if method == "GET" and path == "/" and parsed.query:
            qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
            if "umivo_key" in qs:
                raw_key = (qs.get("umivo_key") or [""])[0].strip()
                if raw_key:
                    with self.supervisor._user_lock(identity.user_id):
                        self.supervisor.sync_user_credentials(identity, cookie_header, explicit_api_key=raw_key)
                qs.pop("umivo_key", None)
                rest = urllib.parse.urlencode(qs, doseq=True)
                self._reply(302, b"", "text/plain; charset=utf-8", {"Location": "/" + (f"?{rest}" if rest else "")})
                return

        if method == "GET" and path == "/_umivo/runtime":
            self._json(200, self.supervisor.runtime_info())
            return

        if method == "GET" and path == "/_umivo/disk":
            st = self.supervisor.get_user_disk_status(identity.user_id, identity.plan_code, force=False, auto_reclaim=False)
            self._json(200, st)
            return

        if method == "POST" and path == "/_umivo/logout":
            try:
                self._read_request_body()
            except ValueError:
                self.close_connection = True
            self.supervisor.invalidate_session(cookie_header, identity.user_id)
            self._json(200, {"ok": True})
            return

        req_body: bytes | None = None
        if method not in ("GET", "HEAD"):
            try:
                req_body = self._read_request_body()
            except ValueError as exc:
                self.close_connection = True
                if str(exc) == "body_too_large":
                    self._json(413, {"error": "Слишком большой размер запроса.", "code": "payload_too_large"})
                else:
                    self._json(400, {"error": "Некорректное тело HTTP-запроса.", "code": "bad_request"})
                return

        if _is_disk_growing_request(method, path, req_body):
            is_bulk = path.endswith(("/upload", "/clone", "/connect-env"))
            ok_disk, disk_st = self.supervisor.enforce_user_disk_quota(
                identity, incoming_bytes=len(req_body or b""), force=is_bulk,
            )
            if not ok_disk:
                self.close_connection = True
                if disk_st.get("host_disk_low"):
                    self._json(507, {
                        "error": (
                            "На облачном сервере временно недостаточно свободного места на диске. "
                            "Повторите позже или удалите ненужные файлы."
                        ),
                        "code": "host_disk_low",
                        **disk_st,
                    })
                    return
                self._json(507, {
                    "error": (
                        f"Превышен лимит дискового пространства ({_fmt_gb_mb(disk_st['used_bytes'])} / "
                        f"{_fmt_gb_mb(disk_st['quota_bytes'])}). Удалите ненужные файлы или крупные каталоги "
                        "(например, node_modules, .venv, build) и повторите запрос."
                    ),
                    "code": "disk_quota_exceeded",
                    **disk_st,
                })
                return

        try:
            worker = self.supervisor.get_worker(identity, cookie_header)
        except CloudCapacityError as exc:
            self._reply(
                503,
                json.dumps({"error": str(exc), "code": "cloud_capacity_busy"}, ensure_ascii=False).encode("utf-8"),
                "application/json; charset=utf-8",
                {"Retry-After": "15"},
            )
            return
        except Exception as exc:  # noqa: BLE001
            self._json(503, {"error": f"Не удалось запустить рабочее пространство: {exc}", "code": "worker_unavailable"})
            return

        preview_grant = ""
        if method in ("GET", "HEAD") and path.startswith("/__preview/"):
            parts = path.split("/")
            if len(parts) > 3 and parts[2]:
                preview_grant = parts[2]
        status = self._proxy(worker, method, self.path, req_body)
        if preview_grant and status == 200:
            self.supervisor.register_preview_grant(preview_grant, identity.user_id)

    def do_GET(self) -> None: self._handle("GET")
    def do_HEAD(self) -> None: self._handle("HEAD")
    def do_POST(self) -> None: self._handle("POST")
    def do_DELETE(self) -> None: self._handle("DELETE")
    def do_PATCH(self) -> None: self._handle("PATCH")


def make_gateway_server(
    host: str = "0.0.0.0", port: int = PORT, supervisor: GatewaySupervisor | None = None,
) -> tuple[ThreadingHTTPServer, GatewaySupervisor]:
    sup = supervisor or GatewaySupervisor()
    handler = type("UmivoGatewayHandler", (GatewayHandler,), {"supervisor": sup})
    httpd = ThreadingHTTPServer((host, port), handler)
    httpd.daemon_threads = True
    return httpd, sup


def _serve_rolling(httpd: ThreadingHTTPServer, sup: GatewaySupervisor) -> int:
    import fcntl

    if sup.runtime_mode != "docker":
        raise RuntimeError("Rolling gateway requires isolated Docker workers")
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    threading.Thread(target=httpd.serve_forever, args=(0.05,), daemon=True).start()
    with (sup.data_dir / ".gateway.lock").open("a") as lease:
        # This flag is private to this container and survives Docker restarts.
        promoted = Path("/tmp/umivo-promoted")
        while not stop.is_set():
            if not promoted.exists():
                stop.wait(0.1)
                continue
            fcntl.flock(lease, fcntl.LOCK_EX)
            if promoted.exists() and not stop.is_set():
                sup.activate()
                while not stop.wait(0.1) and promoted.exists():
                    pass
                sup.relinquish()
            fcntl.flock(lease, fcntl.LOCK_UN)
    # Keep liveness probes available until the last SSE closes. Only the
    # promoted supervisor accepts new work.
    with sup._drain:
        sup._retired = True
        sup._drain.wait_for(lambda: not sup._streams)
    httpd.shutdown()
    httpd.server_close()
    return 0


def main() -> int:
    if os.environ.get("UMIVO_ROLLING_GATEWAY") == "1":
        return _serve_rolling(*make_gateway_server("0.0.0.0", PORT, GatewaySupervisor(standby=True)))
    httpd, sup = make_gateway_server("0.0.0.0", PORT)
    stop = lambda *_a: threading.Thread(target=httpd.shutdown, daemon=True).start()  # noqa: E731
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    sys.stderr.write(
        f"[umivo-web] listening on http://0.0.0.0:{PORT} "
        f"(runtime={sup.runtime_mode}, api={sup.api_url}, data={sup.data_dir}, "
        f"max_users={MAX_ACTIVE_USERS}, idle_s={WORKER_IDLE_S}, task_max_s={TASK_MAX_RUNTIME_S})\n"
    )
    sys.stderr.flush()
    try:
        httpd.serve_forever(poll_interval=0.25)
    finally:
        sup.shutdown()
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
