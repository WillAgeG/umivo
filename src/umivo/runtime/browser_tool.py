"""Built-in headless Playwright browser tool for Umivo (Web Cloud + Desktop/CLI).

Owns `sync_playwright()` on a dedicated daemon worker thread (zero cross-thread greenlet issues),
starts lazily with 180s idle auto-close, enforces SSRF/IMDS/workspace guards on both top-level
navigations and subrequests, and returns numbered `[1]..[N]` interactive snapshots + optional vision screenshots.
"""
from __future__ import annotations

import atexit
import datetime as _dt
import functools
import importlib.util
import io
import ipaddress
import json
import os
import queue
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

try:
    from . import auth as _auth, osutil as _osutil
except ImportError:
    import auth as _auth  # type: ignore[no-redef]
    import osutil as _osutil  # type: ignore[no-redef]

DEFAULT_VIEWPORT = (1280, 800)
VIEWPORT_PRESETS: dict[str, tuple[int, int]] = {"desktop": (1280, 800), "tablet": (768, 1024), "mobile": (390, 844)}
SUPPORTED_ACTIONS = (
    "open", "snapshot", "screenshot", "click", "type", "select", "press",
    "scroll", "wait", "back", "forward", "reload", "eval", "batch", "close",
)
_BATCH_STEP_ACTIONS = frozenset({
    "open", "click", "type", "select", "press", "scroll", "wait", "back", "forward", "reload", "eval", "screenshot",
})
MAX_BATCH_ACTIONS = 32
DEFAULT_DIR = "browser_screenshots"
DOWNLOADS_DIR = "browser_downloads"
MAX_DOWNLOAD_BYTES = 25 * 1024 * 1024
MAX_LOCAL_IMAGE_DISK_BYTES = 50 * 1024 * 1024
_RASTER_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif"})
_IMAGE_VIEW_EXTS = _RASTER_IMAGE_EXTS | frozenset({".svg", ".bmp", ".avif"})
IDLE_TIMEOUT_S = 180.0
DEFAULT_ACTION_TIMEOUT_S = 45.0
MAX_REFS = 80
MAX_TEXT_CHARS = 20000
PREVIEW_REFS = 16
PREVIEW_TEXT_CHARS = 1200
PREVIEW_ELEMENT_CHARS = 2000
MAX_EVAL_CHARS = 20000
MAX_CONSOLE_LOGS = 20
MAX_VISION_BYTES = 384_000
_MAX_REDIRECTS = 10
_DNS_CACHE_TTL_S = 5.0
_DNS_CACHE_MAX = 256
_LOCALHOST_RE = re.compile(r"^(localhost|127\.0\.0\.1)(:\d+)?(/|$)", re.IGNORECASE)
_DOMAIN_HOST_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)+(?::\d+)?$")
_INT_IP_RE = re.compile(r"^(?:0x[0-9a-f]+|[0-9]+)$", re.IGNORECASE)
_CLOUD_META_HOSTS = frozenset({"169.254.169.254", "metadata.google.internal", "metadata.goog", "metadata", "fd00:ec2::254"})
_JPEG_SOF_MARKERS = frozenset({0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF})
_BASE_LAUNCH_ARGS = (
    "--disable-dev-shm-usage", "--disable-gpu",
    "--disable-background-networking", "--disable-default-apps", "--disable-extensions",
    "--disable-sync", "--mute-audio", "--no-first-run",
)
_USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36"
_PLAN_MODE_MUTATING_ACTIONS = frozenset({"screenshot", "click", "type", "select", "press", "eval"})
_PW_BINARY_NAMES = ("chrome", "chrome-headless-shell", "headless_shell", "chrome.exe", "Google Chrome for Testing", "Chromium")

_SNAPSHOT_JS = """(maxRefs) => {
  for (const old of document.querySelectorAll('[data-umivo-ref]')) old.removeAttribute('data-umivo-ref');
  const vw = window.innerWidth || 1280, vh = window.innerHeight || 800;
  const sel = 'a[href],button,input,textarea,select,summary,[role="button"],[role="link"],[role="textbox"],'
    + '[role="searchbox"],[role="tab"],[role="checkbox"],[role="radio"],[role="combobox"],[role="menuitem"],[contenteditable="true"]';
  const candidates = [];
  for (const el of document.querySelectorAll(sel)) {
    if (el.disabled || el.getAttribute('aria-hidden') === 'true') continue;
    const tag = el.tagName.toLowerCase();
    if (tag === 'input' && (el.type || '').toLowerCase() === 'hidden') continue;
    const st = window.getComputedStyle(el);
    if (!st || st.display === 'none' || st.visibility === 'hidden' || Number(st.opacity) === 0) continue;
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) continue;
    const inView = r.bottom >= 0 && r.top <= vh && r.right >= 0 && r.left <= vw;
    if (!inView && (r.top > vh * 4 || r.bottom < -vh * 2)) continue;
    candidates.push({ el, r, inView, tag });
  }
  candidates.sort((a, b) => a.inView !== b.inView ? (a.inView ? -1 : 1)
    : Math.abs(a.r.top - b.r.top) > 12 ? a.r.top - b.r.top : a.r.left - b.r.left);
  const clip = (s, n) => s.length > n ? s.slice(0, n - 3) + '...' : s;
  const elements = [];
  for (const { el, r, inView, tag } of candidates) {
    if (elements.length >= maxRefs) break;
    const idx = elements.length + 1;
    el.setAttribute('data-umivo-ref', String(idx));
    const role = el.getAttribute('role') || '';
    const type = tag === 'input' ? (el.type || 'text').toLowerCase() : '';
    const aria = (el.getAttribute('aria-label') || '').trim();
    const placeholder = (el.getAttribute('placeholder') || '').trim();
    const label = clip(aria || (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim() || placeholder || (el.getAttribute('title') || '').trim(), 90);
    const value = (tag === 'input' || tag === 'textarea' || tag === 'select') && type !== 'password' ? clip(String(el.value || '').trim(), 50) : '';
    const href = tag === 'a' ? clip((el.getAttribute('href') || '').trim(), 90) : '';
    const options = tag === 'select'
      ? Array.from(el.options || []).slice(0, 10).map((o) => clip((o.textContent || o.value || '').trim(), 32)).filter(Boolean)
      : [];
    elements.push({
      ref: idx, tag, type, role, label, placeholder: placeholder && placeholder !== label ? placeholder.slice(0, 60) : '',
      value, href, options, in_view: inView, x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2),
    });
  }
  const text = document.body ? (document.body.innerText || '').replace(/[ \\t]+/g, ' ').replace(/\\n{3,}/g, '\\n\\n').trim() : '';
  return {
    url: window.location.href, title: document.title || '', viewport: { width: vw, height: vh },
    scroll: { y: Math.round(window.scrollY || 0), height: Math.round(document.documentElement ? document.documentElement.scrollHeight : 0) },
    elements, text,
  };
}"""


def _is_cloud_mode() -> bool:
    return os.environ.get("UMIVO_WEB_CLOUD") == "1"


def _playwright_driver_dir() -> Path | None:
    spec = importlib.util.find_spec("playwright")
    if spec is None or not spec.origin:
        return None
    return Path(spec.origin).resolve().parent / "driver"


def _playwright_node_executable() -> tuple[str | None, bool]:
    """Return `(node_exe, use_electron_run_as_node)` for the Playwright driver."""
    env_node = (os.environ.get("PLAYWRIGHT_NODEJS_PATH") or "").strip()
    if env_node and Path(env_node).is_file():
        return env_node, False
    driver_dir = _playwright_driver_dir()
    if driver_dir is not None:
        bundled = driver_dir / ("node.exe" if sys.platform == "win32" else "node")
        if bundled.is_file():
            return str(bundled), False
    electron_node = (os.environ.get("UMIVO_ELECTRON_NODE_PATH") or "").strip()
    if electron_node and Path(electron_node).is_file():
        return electron_node, True
    sys_node = shutil.which("node")
    if sys_node:
        return sys_node, False
    return None, False


def _playwright_installed() -> bool:
    if importlib.util.find_spec("playwright") is None:
        return False
    driver_dir = _playwright_driver_dir()
    if driver_dir is None or not (driver_dir / "package" / "cli.js").is_file():
        return False
    return _playwright_node_executable()[0] is not None


def _configure_playwright_driver() -> None:
    """When Playwright's bundled Node binary was stripped (Desktop bundle), run its driver via Electron RunAsNode."""
    if (os.environ.get("PLAYWRIGHT_NODEJS_PATH") or "").strip():
        return
    driver_dir = _playwright_driver_dir()
    if driver_dir is None:
        return
    bundled = driver_dir / ("node.exe" if sys.platform == "win32" else "node")
    if bundled.is_file():
        return
    node_exe, is_electron = _playwright_node_executable()
    if not node_exe:
        return
    cli_path = str(driver_dir / "package" / "cli.js")
    import playwright._impl._driver as _pw_driver  # type: ignore[import-not-found]
    import playwright._impl.transport as _pw_transport  # type: ignore[import-not-found]

    def _compute_driver() -> tuple[str, str]:
        return (node_exe, cli_path)

    _pw_driver.compute_driver_executable = _compute_driver
    _pw_transport.compute_driver_executable = _compute_driver
    if is_electron and not getattr(_pw_driver, "_umivo_electron_env_patched", False):
        orig_get_env = _pw_driver.get_driver_env

        def _electron_driver_env() -> dict[str, str]:
            env = orig_get_env()
            env["ELECTRON_RUN_AS_NODE"] = "1"
            return env

        _pw_driver.get_driver_env = _electron_driver_env
        _pw_transport.get_driver_env = _electron_driver_env
        _pw_driver._umivo_electron_env_patched = True  # type: ignore[attr-defined]


def _launch_args() -> list[str]:
    """Keep Chromium's renderer sandbox enabled on desktops; only add --no-sandbox inside Linux containers."""
    args = list(_BASE_LAUNCH_ARGS)
    if sys.platform == "linux" and (
        _is_cloud_mode()
        or Path("/.dockerenv").exists()
        or (hasattr(os, "geteuid") and os.geteuid() == 0)
        or os.environ.get("UMIVO_BROWSER_NO_SANDBOX") == "1"
    ):
        args[:0] = ["--no-sandbox", "--disable-setuid-sandbox"]
    return args


def _safe(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    try:
        return fn(*args, **kwargs)
    except Exception:  # noqa: BLE001
        return None


def _has_chromium_binary(root: Path) -> bool:
    return any(
        hit.is_file()
        for name in _PW_BINARY_NAMES
        for hit in (_safe(lambda n=name: list(root.rglob(n))) or ())
    )


def _find_playwright_chromium() -> Path | None:
    roots: list[Path] = []
    env_dir = (os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or "").strip()
    if env_dir and env_dir != "0":
        roots.append(Path(env_dir))
    home = Path.home()
    roots.append(home / ".cache" / "ms-playwright")
    if sys.platform == "darwin":
        roots.append(home / "Library" / "Caches" / "ms-playwright")
    elif sys.platform == "win32" and os.environ.get("LOCALAPPDATA"):
        roots.append(Path(os.environ["LOCALAPPDATA"]) / "ms-playwright")
    roots.append(Path("/opt/ms-playwright"))

    for root in roots:
        if not root.is_dir():
            continue
        try:
            for child in sorted(root.iterdir(), reverse=True):
                if child.is_dir() and child.name.startswith(("chromium-", "chromium_headless_shell-")) and _has_chromium_binary(child):
                    return child
        except OSError:
            continue
    return None


def _find_system_browser() -> str | None:
    env_bin = (os.environ.get("UMIVO_BROWSER_EXECUTABLE") or "").strip()
    if env_bin and Path(env_bin).is_file():
        return env_bin
    if sys.platform == "darwin":
        for cand in (
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
            "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
        ):
            if Path(cand).is_file():
                return cand
    elif sys.platform == "win32":
        rels = (r"Google\Chrome\Application\chrome.exe", r"Microsoft\Edge\Application\msedge.exe",
                r"Chromium\Application\chrome.exe", r"BraveSoftware\Brave-Browser\Application\brave.exe")
        for base in (os.environ.get("PROGRAMFILES", r"C:\Program Files"), os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"), os.environ.get("LOCALAPPDATA", "")):
            if base:
                for rel in rels:
                    cand = Path(base) / rel
                    if cand.is_file():
                        return str(cand)
    for cmd in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable", "microsoft-edge"):
        found = shutil.which(cmd)
        if found:
            return found
    return None


@functools.lru_cache(maxsize=4)
def _cached_has_browser(pw_path: str, custom_bin: str) -> bool:
    del pw_path, custom_bin
    return _find_playwright_chromium() is not None or _find_system_browser() is not None

_is_umivo_api_base = _auth.is_umivo_host


def is_enabled(cfg: dict[str, Any] | None) -> bool:
    """Enable `browser` on Umivo cloud/desktop sessions (or when explicitly enabled) if Playwright + browser exist."""
    if not isinstance(cfg, dict) or cfg.get("browser") is False or not _playwright_installed():
        return False
    has_bin = _cached_has_browser(os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or "", os.environ.get("UMIVO_BROWSER_EXECUTABLE") or "")
    if cfg.get("browser") is True:
        return has_bin
    if not has_bin:
        return False
    return _is_cloud_mode() or str(cfg.get("api_key_env") or "").strip() == "UMIVO_API_KEY" or _is_umivo_api_base(str(cfg.get("api_base") or "").strip())


def _parse_ip_liberal(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """Parse standard IPv4/IPv6 plus legacy BSD numeric IPv4 forms (packed int, hex, octal, short dotted)."""
    bare = host.split("%", 1)[0]
    ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address | None = None
    try:
        ip_obj = ipaddress.ip_address(bare)
    except ValueError:
        try:
            ip_obj = ipaddress.IPv4Address(socket.inet_aton(bare))
        except OSError:
            if _INT_IP_RE.fullmatch(bare):
                val = int(bare, 0)
                if 0 <= val <= 0xFFFFFFFF:
                    ip_obj = ipaddress.IPv4Address(val)
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        return ip_obj.ipv4_mapped
    return ip_obj


def _is_public_ip_obj(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return bool(ip.is_global and not (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified))


def _is_meta_or_link_local(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return bool(ip.is_link_local or str(ip) in _CLOUD_META_HOSTS)


def _resolve_workspace_root(cfg: dict[str, Any]) -> Path:
    return Path(str(cfg.get("workdir") or os.getcwd())).expanduser().resolve()


def _local_tmp_roots() -> tuple[Path, ...]:
    roots: list[Path] = []
    for raw in (tempfile.gettempdir(), "/tmp"):
        try:
            p = Path(raw).resolve()
            if p not in roots:
                roots.append(p)
        except OSError:
            pass
    return tuple(roots)


def _is_in_local_tmp(resolved: Path) -> bool:
    return any(resolved == root or root in resolved.parents for root in _local_tmp_roots())


def _normalize_target_url(raw_url: str, workdir: Path, *, cloud_mode: bool = False) -> str:
    url = raw_url.strip()
    if not url:
        raise ValueError("url is required")
    low = url.lower()
    if low == "about:blank" or "://" in url or low.startswith(("data:", "blob:", "about:", "javascript:")):
        return url
    is_ws_pref = low.startswith("workspace:")
    cleaned = url[len("workspace:"):].lstrip("/\\") if is_ws_pref else url
    candidate = (workdir / cleaned).resolve()
    if (candidate == workdir or workdir in candidate.parents) and candidate.is_file():
        return candidate.as_uri()
    # Keep literal filenames containing '?' or '#' usable. Otherwise attach the URL
    # suffix only after resolving and validating the path inside the workspace.
    path = re.split(r"[?#]", cleaned, maxsplit=1)[0]
    if path and path != cleaned:
        candidate = (workdir / path).resolve()
        if workdir in candidate.parents and candidate.is_file():
            return candidate.as_uri() + cleaned[len(path):]
    if not cloud_mode and not is_ws_pref:
        abs_cand = Path(url).expanduser()
        if abs_cand.is_absolute():
            resolved = abs_cand.resolve()
            if _is_in_local_tmp(resolved) and resolved.is_file():
                return resolved.as_uri()
    if is_ws_pref:
        raise ValueError(f"Workspace file not found inside workdir: {cleaned}")
    if _LOCALHOST_RE.match(url):
        return "http://" + url
    host_part = url.split("/", 1)[0]
    if " " not in url and _DOMAIN_HOST_RE.fullmatch(host_part):
        return "https://" + url
    raise ValueError(f"Invalid URL or missing workspace file: {url}")


def _cache_put(cache: dict[str, tuple[float, bool, str]], key: str, val: tuple[float, bool, str], now_t: float) -> None:
    if len(cache) >= _DNS_CACHE_MAX:
        expired = [k for k, v in cache.items() if (now_t - v[0]) >= _DNS_CACHE_TTL_S]
        for k in expired:
            cache.pop(k, None)
        while len(cache) >= _DNS_CACHE_MAX:
            cache.pop(next(iter(cache)))
    cache[key] = val


def validate_url(
    url: str, *, workdir: Path, cloud_mode: bool, allow_subresource: bool = False,
    allow_ws: bool = False, dns_cache: dict[str, tuple[float, bool, str]] | None = None,
    allowed_file: Path | None = None,
) -> None:
    """Validate URL against SSRF, cloud IMDS, Docker internal services, UNC leaks, and path traversal."""
    if url == "about:blank":
        return
    parsed = urllib.parse.urlsplit(url)
    scheme = (parsed.scheme or "").lower()
    if scheme in ("data", "blob"):
        if allow_subresource:
            return
        raise ValueError(f"Blocked top-level {scheme}: URL")
    if scheme == "file":
        netloc = (parsed.netloc or "").strip().lower()
        if netloc and netloc != "localhost":
            raise ValueError(f"Blocked remote file:// host: {netloc}")
        raw_path = urllib.request.url2pathname(parsed.path or "")
        if not raw_path or raw_path.startswith("\\\\"):
            raise ValueError("Invalid file:// URL")
        resolved = Path(raw_path).resolve()
        ws = workdir.resolve()
        if resolved == ws or ws in resolved.parents:
            return
        if not cloud_mode and allowed_file is not None and resolved == allowed_file.resolve():
            return
        raise ValueError("Blocked file:// URL outside workspace directory")
    allowed_schemes = ("http", "https", "ws", "wss") if allow_ws else ("http", "https")
    if scheme not in allowed_schemes:
        raise ValueError(f"Unsupported URL scheme: {scheme or '(none)'}")

    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise ValueError("URL must include a hostname")
    if host in _CLOUD_META_HOSTS:
        raise ValueError(f"Blocked cloud metadata host: {host}")

    ip_obj = _parse_ip_liberal(host)
    if ip_obj is not None:
        if _is_meta_or_link_local(ip_obj):
            raise ValueError(f"Blocked link-local/metadata IP: {host}")
        if cloud_mode and not _is_public_ip_obj(ip_obj):
            raise ValueError(f"Blocked non-public IP in cloud mode: {host}")
        return

    if cloud_mode and (host == "localhost" or host.endswith((".localhost", ".local", ".internal")) or "." not in host):
        raise ValueError(f"Blocked internal hostname in cloud mode: {host}")
    if not cloud_mode and (host == "localhost" or host.endswith(".localhost")):
        return

    now_t = time.monotonic()
    cache_key = f"{'c' if cloud_mode else 'l'}:{host}"
    if dns_cache is not None:
        cached = dns_cache.get(cache_key)
        if cached is not None and (now_t - cached[0]) < _DNS_CACHE_TTL_S:
            if not cached[1]:
                raise ValueError(cached[2])
            return

    def _dns_fail(msg: str) -> None:
        if dns_cache is not None:
            _cache_put(dns_cache, cache_key, (now_t, False, msg), now_t)
        raise ValueError(msg)

    default_port = 443 if scheme in ("https", "wss") else 80
    try:
        infos = socket.getaddrinfo(host, parsed.port or default_port, type=socket.SOCK_STREAM)
    except OSError as exc:
        if cloud_mode:
            _dns_fail(f"DNS lookup failed for {host}: {exc}")
        return
    if not infos:
        if cloud_mode:
            _dns_fail(f"DNS lookup returned no addresses for {host}")
        return
    for info in infos:
        addr = info[4][0]
        res_ip = _parse_ip_liberal(addr)
        if res_ip is not None and _is_meta_or_link_local(res_ip):
            _dns_fail(f"Blocked link-local/metadata resolved IP ({addr}) for {host}")
        if cloud_mode and (res_ip is None or not _is_public_ip_obj(res_ip)):
            _dns_fail(f"Blocked non-public resolved IP ({addr}) for {host} in cloud mode")
    if dns_cache is not None:
        _cache_put(dns_cache, cache_key, (now_t, True, ""), now_t)


def _resolve_screenshot_path(workdir: Path, output_path: str | None, ext: str = ".png") -> tuple[Path, str]:
    ws = workdir.resolve()
    if output_path and output_path.strip():
        p = Path(output_path.strip())
        if p.is_absolute():
            raise ValueError("output_path must be a relative path inside workspace")
        if p.suffix.lower() not in (".png", ".jpg", ".jpeg"):
            if not p.name or p.name in (".", ".."):
                raise ValueError("output_path must name a file inside workspace")
            p = p.with_suffix(ext)
        target = (ws / p).resolve()
        if target == ws or ws not in target.parents:
            raise ValueError("output_path must resolve inside workspace")
        if target.is_dir():
            raise ValueError("output_path cannot be an existing directory")
    else:
        ts = _dt.datetime.now().strftime("%Y%m%d_%H%M%S")
        out_dir = (ws / DEFAULT_DIR).resolve()
        if out_dir != ws and ws not in out_dir.parents:
            raise ValueError(f"{DEFAULT_DIR} resolves outside workspace")
        out_dir.mkdir(parents=True, exist_ok=True)
        idx = 1
        while (target := out_dir / f"shot_{ts}_{idx:03d}{ext}").exists():
            idx += 1
    target.parent.mkdir(parents=True, exist_ok=True)
    return target, target.relative_to(ws).as_posix()


def _image_dimensions(raw: bytes) -> tuple[int, int]:
    if len(raw) >= 24 and raw[:8] == b"\x89PNG\r\n\x1a\n":
        w, h = int.from_bytes(raw[16:20], "big"), int.from_bytes(raw[20:24], "big")
        if w > 0 and h > 0:
            return w, h
    if len(raw) >= 4 and raw[:2] == b"\xff\xd8":
        i, n = 2, len(raw)
        while i + 4 < n:
            if raw[i] != 0xFF:
                i += 1
                continue
            while i < n and raw[i] == 0xFF:
                i += 1
            if i >= n:
                break
            marker = raw[i]
            i += 1
            if marker in (0xD8, 0xD9, 0x01) or (0xD0 <= marker <= 0xD7):
                continue
            if i + 2 > n:
                break
            seg_len = int.from_bytes(raw[i:i + 2], "big")
            if marker in _JPEG_SOF_MARKERS:
                if i + 7 <= n:
                    h, w = int.from_bytes(raw[i + 3:i + 5], "big"), int.from_bytes(raw[i + 5:i + 7], "big")
                    if w > 0 and h > 0:
                        return w, h
                break
            i += max(2, seg_len)
    try:
        from PIL import Image  # type: ignore[import-not-found]
        with Image.open(io.BytesIO(raw)) as im:
            return int(im.width), int(im.height)
    except Exception:  # noqa: BLE001
        return 0, 0


def _prepare_vision_bytes(raw: bytes) -> bytes | None:
    """Return valid compact image bytes <= MAX_VISION_BYTES for LLM vision, or None instead of corrupting binary data."""
    if len(raw) <= MAX_VISION_BYTES:
        return raw
    try:
        from PIL import Image  # type: ignore[import-not-found]
        with Image.open(io.BytesIO(raw)) as im:
            rgb = im.convert("RGB")
            longest = max(rgb.width, rgb.height)
            if longest > 1600:
                ratio = 1600 / longest
                rgb = rgb.resize((max(320, int(rgb.width * ratio)), max(200, int(rgb.height * ratio))))
            for scale in (1.0, 0.75, 0.5, 0.35):
                cand = rgb if scale == 1.0 else rgb.resize((max(320, int(rgb.width * scale)), max(200, int(rgb.height * scale))))
                for quality in (82, 68, 54, 44):
                    buf = io.BytesIO()
                    cand.save(buf, format="JPEG", quality=quality, optimize=True)
                    out = buf.getvalue()
                    if len(out) <= MAX_VISION_BYTES:
                        return out
    except Exception:  # noqa: BLE001
        pass
    return None


def _is_image_url(url: str) -> bool:
    path = urllib.parse.urlsplit(url).path or ""
    return Path(path).suffix.lower() in _IMAGE_VIEW_EXTS


def _is_raster_image_path(path: Path) -> bool:
    return path.suffix.lower() in _RASTER_IMAGE_EXTS


def _local_file_from_uri(url: str) -> Path | None:
    if not url.lower().startswith("file://"):
        return None
    parsed = urllib.parse.urlsplit(url)
    if parsed.netloc and parsed.netloc.lower() != "localhost":
        return None
    raw = urllib.request.url2pathname(parsed.path or "")
    if not raw or raw.startswith("\\\\"):
        return None
    try:
        p = Path(raw).resolve()
        return p if p.is_file() else None
    except OSError:
        return None


def _is_supported_raster_magic(raw: bytes) -> bool:
    return (
        raw.startswith(b"\x89PNG\r\n\x1a\n")
        or raw.startswith(b"\xff\xd8\xff")
        or raw.startswith((b"GIF87a", b"GIF89a"))
        or (len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP")
    )


def _resolve_download_path(workdir: Path, suggested_name: str) -> tuple[Path, str]:
    """Resolve a safe, non-escaping destination path inside `<workdir>/browser_downloads/`."""
    base = workdir / DOWNLOADS_DIR
    if base.is_symlink():
        raise ValueError(f"{DOWNLOADS_DIR} cannot be a symlink")
    base_resolved = base.resolve()
    if base_resolved != workdir and workdir not in base_resolved.parents:
        raise ValueError(f"{DOWNLOADS_DIR} must stay inside workspace")
    base.mkdir(parents=True, exist_ok=True)
    raw_name = Path((suggested_name or "").replace("\\", "/").replace("\x00", "")).name.strip()
    if not raw_name or raw_name in (".", ".."):
        raw_name = "download.bin"
    stem = Path(raw_name).stem or "download"
    suffix = Path(raw_name).suffix
    cand = base / raw_name
    idx = 2
    while cand.exists() or cand.is_symlink():
        cand = base / f"{stem}_{idx}{suffix}"
        idx += 1
    resolved = cand.resolve()
    if resolved != base_resolved and base_resolved not in resolved.parents:
        raise ValueError("download target escapes workspace")
    return cand, cand.relative_to(workdir).as_posix()


def _format_snapshot(
    snap: dict[str, Any], console_logs: list[str], *, status: int | None = None,
    screenshot_rel: str | None = None, screenshot_dims: tuple[int, int] | None = None,
    action_note: str | None = None, downloads: list[dict[str, Any]] | None = None,
    screenshot_inline_only: bool = False, compact: bool = False, compact_options: bool = False,
) -> str:
    lines: list[str] = [action_note] if action_note else []
    url, title = str(snap.get("url") or ""), str(snap.get("title") or "").strip()
    vp, sc = snap.get("viewport") or {}, snap.get("scroll") or {}
    lines.append(f"URL: {url}" + (f" (HTTP {status})" if status is not None else ""))
    if title:
        lines.append(f"Title: {title}")
    if vp:
        lines.append(f"Viewport: {vp.get('width', '?')}x{vp.get('height', '?')} · Scroll: {sc.get('y', 0)}/{sc.get('height', 0)}px")
    if screenshot_rel:
        dim_s = f" ({screenshot_dims[0]}x{screenshot_dims[1]})" if screenshot_dims and screenshot_dims[0] else ""
        if screenshot_inline_only:
            lines.append(f"Image loaded: {screenshot_rel}{dim_s} (attached to vision context)")
        else:
            lines.append(f"Screenshot saved: {screenshot_rel}{dim_s} — embed with `![screenshot]({screenshot_rel})`")
    if downloads:
        lines.append("\nDownloads saved:")
        for dl in downloads:
            if dl.get("error"):
                lines.append(f"  - {dl.get('filename', 'download')}: failed ({dl['error']})")
            else:
                lines.append(f"  - {dl['rel']} ({dl['size_bytes']:,} bytes)")
    omitted = False
    if console_logs:
        lines.append("\nConsole / Page errors:")
        logs = console_logs[-3:] if compact else console_logs[-10:]
        omitted = compact and len(console_logs) > len(logs)
        for entry in logs:
            if compact and len(entry) > 240:
                entry = entry[:240] + "…"
                omitted = True
            lines.append(f"  - {entry}")
    elements = snap.get("elements") or []
    if elements:
        header = len(lines)
        lines.append("")
        remaining = PREVIEW_ELEMENT_CHARS
        for it in elements:
            if compact and len(lines) - header - 1 >= PREVIEW_REFS:
                break
            kind = f"{it['tag']}[{it['type']}]" if it.get("type") else (it.get("role") or it.get("tag") or "el")
            parts = [f"[{it['ref']}] {kind}"]
            if it.get("label"):
                parts.append(json.dumps(it["label"], ensure_ascii=False))
            for attr in ("placeholder", "value"):
                if it.get(attr):
                    parts.append(f"{attr}={json.dumps(it[attr], ensure_ascii=False)}")
            if it.get("options"):
                options = it["options"]
                sep = (",", ":") if compact_options and len(options) >= 16 else None
                parts.append("options=" + json.dumps(options, ensure_ascii=False, separators=sep))
            if it.get("href"):
                parts.append(f"-> {it['href']}")
            if not it.get("in_view", True):
                parts.append("(offscreen)")
            line = "  " + " ".join(parts)
            if compact and len(line) > remaining:
                break
            remaining -= len(line)
            lines.append(line)
        shown = len(lines) - header - 1
        count = str(shown) if shown == len(elements) else f"{shown}/{len(elements)}"
        lines[header] = f"\nInteractive elements ({count}):"
        omitted |= shown < len(elements)
    text = str(snap.get("text") or "").strip()
    if text:
        if compact and len(text) > PREVIEW_TEXT_CHARS:
            tail = PREVIEW_TEXT_CHARS // 4
            text = text[:PREVIEW_TEXT_CHARS - tail] + "\n…\n" + text[-tail:]
            omitted = True
        elif len(text) > MAX_TEXT_CHARS:
            text = text[:MAX_TEXT_CHARS] + f"\n… ({len(text) - MAX_TEXT_CHARS:,} more chars truncated)"
        lines.append("\nPage text:\n" + text)
    if omitted:
        lines.append("Preview shortened. Use snapshot for more text, refs and errors, or eval for specific data.")
    return "\n".join(lines)


def tool_spec() -> dict[str, Any]:
    # Keep argument types explicit for providers that validate nested tool calls.
    fields = {
        "url": {"type": "string", "description": "HTTP(S) URL or workspace-relative file path for open."},
        "ref": {"type": "integer", "description": "1-based [ref] from page preview for click/type/select."},
        "selector": {"type": "string", "description": "CSS or Playwright text= selector when ref is unknown."},
        "text": {"type": "string"},
        "value": {"type": "string"},
        "press_enter": {"type": "boolean"},
        "clear": {"type": "boolean"},
        "key": {"type": "string"},
        "direction": {"type": "string", "enum": ["down", "up", "top", "bottom"]},
        "amount": {"type": "integer"},
        "ms": {"type": "integer"},
        "script": {"type": "string"},
        "wait_until": {"type": "string", "enum": ["domcontentloaded", "load", "networkidle"]},
        "x": {"type": "number"},
        "y": {"type": "number"},
        "viewport": {"type": "string", "enum": list(VIEWPORT_PRESETS), "description": "Resize viewport preset before this step."},
        "width": {"type": "integer"},
        "height": {"type": "integer"},
        "output_path": {"type": "string"},
        "full_page": {"type": "boolean"},
    }
    step = {
        "type": "object",
        "properties": {"action": {"type": "string", "enum": [a for a in SUPPORTED_ACTIONS if a != "batch"]}, **fields},
        "required": ["action"],
        "additionalProperties": False,
    }
    return {
        "type": "function",
        "name": "browser",
        "description": (
            'Playwright on URLs or workspace paths; every call returns a compact page preview with [ref] IDs. '
            'Run 1+ actions in order, e.g. {"actions":[{"action":"open","url":"page.html"},{"action":"click","selector":"text=Login"}]}. '
            'Send snapshot (full text) alone.'
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "actions": {"type": "array", "minItems": 1, "maxItems": MAX_BATCH_ACTIONS, "items": step},
                "output_path": {"type": "string"},
                "full_page": {"type": "boolean"},
                "screenshot": {"type": "boolean", "description": "Capture and return a screenshot after all actions."},
            },
            "required": ["actions"],
            "additionalProperties": False,
        },
    }


def _extract_driver_pid(mgr: Any) -> int | None:
    for path in (("_client", "_transport", "_proc"), ("_connection", "_transport", "_proc")):
        cur = mgr
        for attr in path:
            cur = getattr(cur, attr, None)
            if cur is None:
                break
        pid = getattr(cur, "pid", None)
        if isinstance(pid, int) and pid > 0:
            return pid
    return None


def _kill_driver_tree(driver_pid: int | None) -> None:
    """Terminate a hung Playwright Node driver and its child Chromium processes without killing our own PGID."""
    if not driver_pid or driver_pid == os.getpid():
        return
    if _osutil.IS_WINDOWS:
        _osutil.kill_process_tree(None, pid=driver_pid)
        return
    my_pgid = os.getpgrp()
    try:
        ps = subprocess.run(["ps", "-eo", "pid=,ppid="], capture_output=True, text=True, timeout=2)
        for line in ps.stdout.splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[1] == str(driver_pid) and parts[0].isdigit():
                cpid = int(parts[0])
                try:
                    cpgid = os.getpgid(cpid)
                    if cpgid == cpid and cpgid != my_pgid:
                        os.killpg(cpid, signal.SIGKILL)
                    else:
                        os.kill(cpid, signal.SIGKILL)
                except OSError:
                    pass
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        os.kill(driver_pid, signal.SIGKILL)
    except OSError:
        pass


class BrowserSession:
    """Thread-safe Playwright browser session bound to a single dedicated worker thread."""

    def __init__(self, *, idle_timeout_s: float = IDLE_TIMEOUT_S) -> None:
        self._idle_timeout_s = max(10.0, float(idle_timeout_s))
        self._lock = threading.Lock()
        self._queue: queue.Queue[Any] | None = None
        self._thread: threading.Thread | None = None
        self._driver_pid: int | None = None
        atexit.register(self.close)

    def _ensure_worker(self) -> queue.Queue[Any]:
        with self._lock:
            if self._thread is not None and self._thread.is_alive() and self._queue is not None:
                return self._queue
            q: queue.Queue[Any] = queue.Queue()
            t = threading.Thread(target=self._worker_loop, args=(q,), name="umivo-playwright", daemon=True)
            self._queue, self._thread = q, t
            t.start()
            return q

    def execute(
        self, cfg: dict[str, Any], args: dict[str, Any], *,
        set_abort: Callable[[Callable[[], None] | None], None] | None = None,
    ) -> dict[str, Any]:
        action = str(args.get("action") or "").strip().lower()
        if action not in SUPPORTED_ACTIONS:
            raise ValueError(f"Unsupported browser action: {action!r}. Supported: {', '.join(SUPPORTED_ACTIONS)}")
        if action == "close":
            self.close()
            return {"ok": True, "action": "close", "url": "", "duration_s": 0.0, "text": "Browser closed.", "screenshot_bytes": None, "screenshot_rel": None}

        workdir = _resolve_workspace_root(cfg)
        if cfg.get("plan_mode") is True:
            if action in _PLAN_MODE_MUTATING_ACTIONS or bool(args.get("screenshot")):
                raise ValueError(f"Plan Mode (read-only): browser action '{action}' (and screenshots) is blocked.")
            if action == "open":
                norm = _normalize_target_url(str(args.get("url") or "").strip(), workdir, cloud_mode=_is_cloud_mode())
                if not norm.startswith("file://") and norm != "about:blank":
                    raise ValueError("Plan Mode (read-only): external browser network requests are blocked.")
            elif action == "batch":
                raw_steps = args.get("actions")
                if not isinstance(raw_steps, list) or not raw_steps:
                    raise ValueError("batch requires a non-empty 'actions' list")
                for st in raw_steps:
                    if not isinstance(st, dict):
                        raise ValueError("Each batch step must be an object")
                    sact = str(st.get("action") or "").strip().lower()
                    if sact in _PLAN_MODE_MUTATING_ACTIONS:
                        raise ValueError(f"Plan Mode (read-only): browser batch step '{sact}' is blocked.")
                    if sact == "open":
                        norm = _normalize_target_url(str(st.get("url") or "").strip(), workdir, cloud_mode=_is_cloud_mode())
                        if not norm.startswith("file://") and norm != "about:blank":
                            raise ValueError("Plan Mode (read-only): external browser network requests are blocked.")

        q = self._ensure_worker()
        done, cancelled, holder = threading.Event(), threading.Event(), {}

        def abort() -> None:
            cancelled.set()
            done.set()

        if set_abort is not None:
            set_abort(abort)
        try:
            q.put(("exec", workdir, _is_cloud_mode(), cfg.get("plan_mode") is True,
                   bool(cfg.get("_compact_tool_json")), dict(args), done, holder))
            deadline = time.monotonic() + DEFAULT_ACTION_TIMEOUT_S + 10.0
            while not done.wait(0.15):
                if cancelled.is_set():
                    break
                if time.monotonic() >= deadline:
                    self._force_reset(hard=True)
                    raise TimeoutError(f"browser action '{action}' timed out after {int(DEFAULT_ACTION_TIMEOUT_S)}s")
            if cancelled.is_set():
                self._force_reset(hard=True)
                raise InterruptedError("browser action cancelled")
            if "error" in holder:
                raise holder["error"]
            return holder["result"]
        finally:
            if set_abort is not None:
                set_abort(None)

    def _force_reset(self, *, hard: bool = False) -> None:
        with self._lock:
            q, t, dpid = self._queue, self._thread, self._driver_pid
            self._queue, self._thread, self._driver_pid = None, None, None
        if q is not None:
            try:
                q.put_nowait(("shutdown",))
            except Exception:  # noqa: BLE001
                pass
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=1.5 if hard else 2.0)
            if t.is_alive():
                with self._lock:
                    dpid = dpid or self._driver_pid
                _kill_driver_tree(dpid)
                t.join(timeout=2.0)

    def close(self) -> None:
        atexit.unregister(self.close)
        self._force_reset()

    def _worker_loop(self, q: queue.Queue[Any]) -> None:
        pw_mgr = pw = browser = context = page = None
        console_logs: list[str] = []
        raw_downloads: list[Any] = []
        dns_cache: dict[str, tuple[float, bool, str]] = {}
        active_workdir: Path | None = None
        active_cloud_mode = _is_cloud_mode()
        active_plan_mode = False
        active_tmp_file: Path | None = None

        def push_log(entry: str) -> None:
            console_logs.append(entry)
            if len(console_logs) > MAX_CONSOLE_LOGS:
                del console_logs[:-MAX_CONSOLE_LOGS]

        def cleanup() -> None:
            nonlocal pw_mgr, pw, browser, context, page, active_tmp_file
            for obj, method in ((page, "close"), (context, "close"), (browser, "close"), (pw, "stop")):
                if obj is not None:
                    _safe(getattr(obj, method))
            page = context = browser = pw = pw_mgr = None
            active_tmp_file = None
            with self._lock:
                if self._queue is q:
                    self._driver_pid = None
            console_logs.clear()
            raw_downloads.clear()

        def validate_page_frames(pg: Any, workdir: Path, cloud_mode: bool) -> None:
            """Re-validate top-level and iframe URLs after any navigation/click/eval (stops file:// origin escapes)."""
            for frame in [pg.main_frame, *(f for f in pg.frames if f != pg.main_frame)]:
                furl = getattr(frame, "url", "") or ""
                if not furl or furl == "about:blank":
                    continue
                try:
                    validate_url(
                        furl, workdir=workdir, cloud_mode=cloud_mode, allow_subresource=False,
                        dns_cache=dns_cache, allowed_file=active_tmp_file,
                    )
                except ValueError as exc:
                    _safe(pg.goto, "about:blank", timeout=5_000)
                    raise ValueError(f"Blocked navigation to disallowed URL: {exc}") from None

        def ensure_page(workdir: Path, cloud_mode: bool) -> Any:
            nonlocal pw_mgr, pw, browser, context, page, active_workdir, active_cloud_mode
            active_workdir, active_cloud_mode = workdir, cloud_mode
            if page is not None and not page.is_closed():
                return page

            from playwright.sync_api import sync_playwright  # type: ignore[import-not-found]
            if pw is None:
                _configure_playwright_driver()
                pw_mgr = sync_playwright()
                pw = pw_mgr.start()
                with self._lock:
                    if self._queue is q:
                        self._driver_pid = _extract_driver_pid(pw_mgr)
            if browser is None or not browser.is_connected():
                launch_kwargs: dict[str, Any] = {"headless": True, "args": _launch_args()}
                pw_exe = getattr(pw.chromium, "executable_path", "") or ""
                if not (pw_exe and Path(pw_exe).is_file()):
                    if sys_bin := _find_system_browser():
                        launch_kwargs["executable_path"] = sys_bin
                browser = pw.chromium.launch(**launch_kwargs)

            if context is not None:
                _safe(context.close)
                context = None

            context = browser.new_context(
                viewport={"width": DEFAULT_VIEWPORT[0], "height": DEFAULT_VIEWPORT[1]},
                locale="ru-RU", user_agent=_USER_AGENT, accept_downloads=True, service_workers="block",
            )
            context.set_default_timeout(20_000)
            context.set_default_navigation_timeout(30_000)

            def _route_guard(route: Any) -> None:
                req = route.request
                cur_url = req.url
                is_nav = bool(getattr(req, "is_navigation_request", lambda: False)())
                wd = active_workdir or workdir
                scheme = (urllib.parse.urlsplit(cur_url).scheme or "").lower()
                if active_plan_mode and scheme not in ("file", "data", "blob"):
                    _safe(route.abort, "blockedbyclient")
                    return
                try:
                    validate_url(
                        cur_url, workdir=wd, cloud_mode=active_cloud_mode, allow_subresource=not is_nav,
                        dns_cache=dns_cache, allowed_file=active_tmp_file,
                    )
                except ValueError:
                    _safe(route.abort, "blockedbyclient")
                    return
                if scheme not in ("http", "https"):
                    _safe(route.continue_)
                    return
                # In local desktop/CLI mode, let Chromium fetch non-navigation subresources (CSS/JS/images/fonts)
                # directly in parallel after URL validation; keep hop-by-hop redirect inspection for all navigations
                # and for every request in multi-tenant cloud mode.
                if not active_cloud_mode and not is_nav:
                    _safe(route.continue_)
                    return
                # Inspect HTTP 30x redirects hop-by-hop before Chromium ever connects to an internal/IMDS target.
                try:
                    resp = route.fetch(max_redirects=0)
                    hops = 0
                    while resp.status in (301, 302, 303, 307, 308):
                        loc = resp.headers.get("location")
                        if not loc:
                            break
                        if hops >= _MAX_REDIRECTS:
                            _safe(route.abort, "blockedbyclient")
                            return
                        next_url = urllib.parse.urljoin(cur_url, loc)
                        try:
                            validate_url(next_url, workdir=wd, cloud_mode=active_cloud_mode, allow_subresource=not is_nav, dns_cache=dns_cache)
                        except ValueError:
                            _safe(route.abort, "blockedbyclient")
                            return
                        hops += 1
                        cur_url = next_url
                        method = "GET" if resp.status in (301, 302, 303) else req.method
                        resp = route.fetch(url=next_url, method=method, max_redirects=0)
                    route.fulfill(response=resp)
                except Exception:  # noqa: BLE001
                    _safe(route.abort, "failed")

            context.route("**/*", _route_guard)
            if hasattr(context, "route_web_socket"):
                def _ws_guard(ws: Any) -> None:
                    if active_plan_mode:
                        _safe(ws.close, code=1008, reason="blocked")
                        return
                    try:
                        validate_url(ws.url, workdir=active_workdir or workdir, cloud_mode=active_cloud_mode, allow_ws=True, dns_cache=dns_cache)
                    except ValueError:
                        _safe(ws.close, code=1008, reason="blocked")
                        return
                    ws.connect_to_server()

                context.route_web_socket("**/*", _ws_guard)

            page = context.new_page()

            def _on_console(msg: Any) -> None:
                try:
                    mtype = getattr(msg, "type", "")
                    txt = str(getattr(msg, "text", "") or "").strip() if mtype in ("error", "warning") else ""
                    if txt:
                        push_log(f"[{mtype}] {txt[:240]}")
                except Exception:  # noqa: BLE001
                    pass

            page.on("console", _on_console)
            page.on("download", lambda dl: raw_downloads.append(dl))
            page.on("pageerror", lambda exc: push_log(f"[pageerror] {str(exc)[:240]}"))
            return page

        def apply_viewport(pg: Any, args: dict[str, Any]) -> None:
            preset = str(args.get("viewport") or "").strip().lower()
            w, h = args.get("width"), args.get("height")
            w_i = int(w) if w is not None and int(w) > 0 else None
            h_i = int(h) if h is not None and int(h) > 0 else None
            if preset in VIEWPORT_PRESETS:
                vw, vh = VIEWPORT_PRESETS[preset]
            elif w_i is not None or h_i is not None:
                cur = pg.viewport_size or {"width": DEFAULT_VIEWPORT[0], "height": DEFAULT_VIEWPORT[1]}
                vw = max(320, min(1920, w_i if w_i is not None else int(cur["width"])))
                vh = max(320, min(1440, h_i if h_i is not None else int(cur["height"])))
            else:
                return
            pg.set_viewport_size({"width": vw, "height": vh})

        def take_shot(pg: Any, workdir: Path, args: dict[str, Any]) -> tuple[bytes, bytes | None, str, str, tuple[int, int]]:
            raw_out = args.get("output_path")
            out_str = raw_out.strip() if isinstance(raw_out, str) and raw_out.strip() else None
            ext = ".jpg" if out_str and out_str.lower().endswith((".jpg", ".jpeg")) else ".png"
            target, rel = _resolve_screenshot_path(workdir, out_str, ext=ext)
            is_jpg = target.suffix.lower() in (".jpg", ".jpeg")
            full_page = bool(args.get("full_page"))
            raw = pg.screenshot(full_page=full_page, type="jpeg" if is_jpg else "png", **({"quality": 85} if is_jpg else {}))
            _osutil.atomic_write_bytes(target, raw)
            vision = _prepare_vision_bytes(raw)
            if vision is None and not is_jpg:
                # Chromium's native JPEG encoder produces a compact valid vision frame even when Pillow is absent.
                try:
                    jpg = pg.screenshot(full_page=full_page, type="jpeg", quality=70)
                    vision = jpg if len(jpg) <= MAX_VISION_BYTES else _prepare_vision_bytes(jpg)
                except Exception:  # noqa: BLE001
                    vision = None
            return raw, vision, rel, str(target), _image_dimensions(raw)

        def _positive_ref(args: dict[str, Any]) -> int | None:
            ref = args.get("ref")
            if ref is None:
                return None
            try:
                ref_i = int(ref)
            except (TypeError, ValueError):
                raise ValueError(f"ref must be an integer, got {ref!r}") from None
            return ref_i if ref_i > 0 else None

        def _target_label(args: dict[str, Any]) -> str:
            ref_i = _positive_ref(args)
            if ref_i is not None:
                return f"[{ref_i}]"
            return str(args.get("selector") or "").strip()

        def locator_for(pg: Any, args: dict[str, Any]) -> Any:
            # Strict-schema models often populate unused optional integer fields with 0; refs are strictly 1-based.
            ref_i = _positive_ref(args)
            if ref_i is not None:
                loc = pg.locator(f'[data-umivo-ref="{ref_i}"]').first
                if loc.count() == 0:
                    raise ValueError(f"Element [{ref_i}] not found on the current page. Call snapshot first to get fresh refs.")
                return loc
            selector = str(args.get("selector") or "").strip()
            if selector:
                return pg.locator(selector).first
            if args.get("ref") is not None:
                raise ValueError(f"Element [{args.get('ref')}] not found on the current page. Call snapshot first to get fresh refs.")
            raise ValueError("Provide either 'ref' (from interactive elements) or 'selector'")

        def settle(pg: Any, *, wait_load: bool = False, ms: int = 60) -> None:
            if wait_load:
                try:
                    pg.wait_for_load_state("domcontentloaded", timeout=4_000)
                except Exception:  # noqa: BLE001
                    pass
            if ms > 0:
                try:
                    pg.wait_for_timeout(ms)
                except Exception:  # noqa: BLE001
                    pass

        def select_on_locator(loc: Any, *, value: str | None = None, text: str | None = None) -> str:
            target_val = value if isinstance(value, str) and value != "" else None
            target_txt = text if isinstance(text, str) and text != "" else None
            if target_val is None and target_txt is None:
                raise ValueError("select requires a 'value' or 'text' option argument")
            attempts: list[dict[str, str]] = []
            if target_val is not None:
                attempts.extend([{"value": target_val}, {"label": target_val}])
            if target_txt is not None and target_txt != target_val:
                attempts.extend([{"label": target_txt}, {"value": target_txt}])
            last_exc: Exception | None = None
            for kw in attempts:
                try:
                    picked = loc.select_option(timeout=10_000, **kw)
                    return str(picked[0]) if isinstance(picked, list) and picked else str(next(iter(kw.values())))
                except Exception as exc:  # noqa: BLE001
                    last_exc = exc
            if last_exc is not None:
                raise last_exc
            raise ValueError("Failed to select option")

        def wait_cond(args: dict[str, Any]) -> str:
            val = str(args.get("wait_until") or "domcontentloaded")
            return val if val in ("domcontentloaded", "load", "networkidle") else "domcontentloaded"

        def finalize_downloads(workdir: Path, cloud_mode: bool, plan_mode: bool) -> list[dict[str, Any]]:
            saved: list[dict[str, Any]] = []
            batch = list(raw_downloads)
            raw_downloads.clear()
            for dl in batch:
                fname = str(getattr(dl, "suggested_filename", "") or "download.bin")
                dl_url = str(getattr(dl, "url", "") or "")
                if plan_mode:
                    _safe(dl.cancel)
                    continue
                scheme = (urllib.parse.urlsplit(dl_url).scheme or "").lower()
                if scheme in ("http", "https", "file"):
                    try:
                        validate_url(
                            dl_url, workdir=workdir, cloud_mode=cloud_mode, allow_subresource=False,
                            dns_cache=dns_cache, allowed_file=active_tmp_file,
                        )
                    except ValueError as exc:
                        _safe(dl.cancel)
                        saved.append({"filename": fname, "error": f"blocked download URL: {exc}"})
                        continue
                try:
                    tmp_path = dl.path()
                    if not tmp_path:
                        failure = _safe(dl.failure)
                        saved.append({"filename": fname, "error": str(failure or "download cancelled")})
                        continue
                    size_bytes = Path(tmp_path).stat().st_size
                    if size_bytes > MAX_DOWNLOAD_BYTES:
                        _safe(dl.delete)
                        saved.append({
                            "filename": fname,
                            "error": f"exceeds {MAX_DOWNLOAD_BYTES // (1024 * 1024)} MB download limit ({size_bytes:,} bytes)",
                        })
                        continue
                    target, rel = _resolve_download_path(workdir, fname)
                    dl.save_as(str(target))
                    saved.append({
                        "rel": rel,
                        "path": str(target),
                        "filename": target.name,
                        "size_bytes": target.stat().st_size,
                        "url": dl_url,
                    })
                except Exception as exc:  # noqa: BLE001
                    _safe(dl.cancel)
                    saved.append({"filename": fname, "error": str(exc)[:200]})
            return saved

        def exec_single_step(
            pg: Any, workdir: Path, cloud_mode: bool, plan_mode: bool, step_args: dict[str, Any], *, in_batch: bool = False,
        ) -> tuple[int | None, str | None, Path | None, bool, str | None]:
            nonlocal active_tmp_file
            action = str(step_args.get("action") or "").strip().lower()
            http_status: int | None = None
            action_note: str | None = None
            direct_image_file: Path | None = None
            auto_shot = False
            eval_dumped: str | None = None

            if action == "open":
                target_url = _normalize_target_url(str(step_args.get("url") or "").strip(), workdir, cloud_mode=cloud_mode)
                next_tmp_file: Path | None = None
                if not cloud_mode and target_url.lower().startswith("file://"):
                    cand_t = _local_file_from_uri(target_url)
                    if cand_t is not None and _is_in_local_tmp(cand_t):
                        next_tmp_file = cand_t
                validate_url(
                    target_url, workdir=workdir, cloud_mode=cloud_mode, dns_cache=dns_cache,
                    allowed_file=next_tmp_file,
                )
                active_tmp_file = next_tmp_file
                console_logs.clear()
                try:
                    resp = pg.goto(target_url, wait_until=wait_cond(step_args), timeout=30_000)
                except Exception:
                    # Drop the failed page so Chromium's async chrome-error:// commit cannot abort the next open().
                    _safe(pg.close)
                    raise
                http_status = resp.status if resp is not None else None
                settle(pg, ms=80)
                action_note = f"Opened {target_url}." if in_batch else None
                if not in_batch and step_args.get("screenshot") is not False and _is_image_url(target_url):
                    local_cand = _local_file_from_uri(target_url)
                    if (
                        local_cand is not None
                        and _is_raster_image_path(local_cand)
                        and not step_args.get("output_path")
                        and not step_args.get("full_page")
                    ):
                        direct_image_file = local_cand
                    elif not plan_mode:
                        auto_shot = True
            elif action == "click":
                ref_i = _positive_ref(step_args)
                sel = str(step_args.get("selector") or "").strip()
                if (
                    ref_i is None and not sel
                    and step_args.get("x") is not None and step_args.get("y") is not None
                    and (float(step_args["x"]) > 0 or float(step_args["y"]) > 0)
                ):
                    x, y = float(step_args["x"]), float(step_args["y"])
                    pg.mouse.click(x, y)
                    action_note = f"Clicked at ({int(x)}, {int(y)})."
                else:
                    locator_for(pg, step_args).click(timeout=10_000)
                    action_note = f"Clicked {_target_label(step_args)}."
                settle(pg, wait_load=True, ms=80 if in_batch else 100)
            elif action == "type":
                text = step_args.get("text")
                if not isinstance(text, str):
                    raise ValueError("type requires a string 'text' argument")
                loc = locator_for(pg, step_args)
                lbl = _target_label(step_args)
                try:
                    if step_args.get("clear", True) is not False:
                        loc.fill(text, timeout=10_000)
                    else:
                        loc.click(timeout=10_000)
                        pg.keyboard.type(text, delay=15)
                except Exception as fill_exc:
                    # Auto-handle <select> elements when a model calls type() instead of select().
                    tag_name = _safe(lambda: str(loc.evaluate("el => (el.tagName || '').toLowerCase()", timeout=500)))
                    if tag_name == "select":
                        chosen = select_on_locator(loc, text=text)
                        settle(pg, ms=30 if in_batch else 50)
                        return http_status, f"Selected {chosen!r} in {lbl}.", direct_image_file, auto_shot, eval_dumped
                    raise fill_exc
                if step_args.get("press_enter"):
                    loc.press("Enter", timeout=5_000)
                    settle(pg, wait_load=True, ms=80 if in_batch else 100)
                action_note = f"Typed {len(text)} chars" + (" + Enter." if step_args.get("press_enter") else ".")
            elif action == "select":
                loc = locator_for(pg, step_args)
                lbl = _target_label(step_args)
                val_arg = step_args.get("value")
                txt_arg = step_args.get("text")
                chosen = select_on_locator(
                    loc,
                    value=str(val_arg) if val_arg is not None else None,
                    text=str(txt_arg) if txt_arg is not None else None,
                )
                settle(pg, ms=30 if in_batch else 50)
                action_note = f"Selected {chosen!r} in {lbl}."
            elif action == "press":
                key = str(step_args.get("key") or "").strip()
                if not key:
                    raise ValueError("press requires a 'key' argument (e.g. 'Enter', 'Escape')")
                pg.keyboard.press(key)
                settle(pg, ms=30 if in_batch else 50)
                action_note = f"Pressed key '{key}'."
            elif action == "scroll":
                direction = str(step_args.get("direction") or "down").strip().lower()
                amount = max(50, min(5000, int(step_args.get("amount") or 650)))
                if direction == "top":
                    pg.evaluate("() => window.scrollTo(0, 0)")
                elif direction == "bottom":
                    pg.evaluate("() => window.scrollTo(0, document.documentElement.scrollHeight)")
                else:
                    pg.evaluate("(dy) => window.scrollBy(0, dy)", -amount if direction == "up" else amount)
                settle(pg, ms=30 if in_batch else 50)
                action_note = f"Scrolled {direction}."
            elif action == "wait":
                selector, text = str(step_args.get("selector") or "").strip(), str(step_args.get("text") or "").strip()
                if selector:
                    pg.locator(selector).first.wait_for(state="visible", timeout=15_000)
                    action_note = f"Selector '{selector}' became visible."
                elif text:
                    pg.get_by_text(text).first.wait_for(state="visible", timeout=15_000)
                    action_note = f"Text '{text}' appeared."
                else:
                    raw_ms = step_args.get("ms")
                    wait_ms = max(50, min(15_000, int(raw_ms) if raw_ms is not None and int(raw_ms) > 0 else 1000))
                    pg.wait_for_timeout(wait_ms)
                    action_note = f"Waited {wait_ms}ms."
            elif action in ("back", "forward"):
                (pg.go_back if action == "back" else pg.go_forward)(wait_until="domcontentloaded", timeout=15_000)
                settle(pg, ms=80)
                action_note = f"Navigated {action}."
            elif action == "reload":
                resp = pg.reload(wait_until=wait_cond(step_args), timeout=30_000)
                http_status = resp.status if resp is not None else None
                settle(pg, ms=80)
                action_note = "Reloaded page."
            elif action == "eval":
                script = str(step_args.get("script") or "").strip()
                if not script:
                    raise ValueError("eval requires a 'script' JavaScript expression")
                eval_dumped = json.dumps(pg.evaluate(script), ensure_ascii=False, separators=(",", ":"), default=str)
                if len(eval_dumped) > MAX_EVAL_CHARS:
                    eval_dumped = eval_dumped[:MAX_EVAL_CHARS] + f"\n… ({len(eval_dumped) - MAX_EVAL_CHARS:,} chars truncated)"
                settle(pg, ms=30)
                if in_batch:
                    one_line = eval_dumped.replace("\n", " ")
                    if len(one_line) > 512:
                        one_line = one_line[:512] + "… (truncated)"
                    action_note = f"Evaluated JS -> {one_line}"
            return http_status, action_note, direct_image_file, auto_shot, eval_dumped

        def run_action(workdir: Path, cloud_mode: bool, plan_mode: bool, compact_options: bool, args: dict[str, Any]) -> dict[str, Any]:
            nonlocal active_plan_mode
            active_plan_mode = plan_mode
            raw_downloads.clear()
            t0 = time.monotonic()
            action = str(args.get("action") or "").strip().lower()
            pg = ensure_page(workdir, cloud_mode)
            apply_viewport(pg, args)

            http_status: int | None = None
            action_note: str | None = None
            want_shot = bool(args.get("screenshot")) or action == "screenshot"
            direct_image_file: Path | None = None
            eval_dumped: str | None = None
            batch_shots: list[tuple[str, bytes]] = []
            batch_failed: str | None = None
            batch_last_shot: tuple[bytes | None, str | None, str | None, tuple[int, int] | None] | None = None
            batch_close_after = False

            if action == "batch":
                raw_steps = args.get("actions")
                if not isinstance(raw_steps, list) or not raw_steps:
                    raise ValueError("batch requires a non-empty 'actions' list")
                if len(raw_steps) > MAX_BATCH_ACTIONS:
                    raise ValueError(f"batch supports at most {MAX_BATCH_ACTIONS} actions per call (got {len(raw_steps)})")
                step_notes: list[str] = []
                for idx, st in enumerate(raw_steps, start=1):
                    if not isinstance(st, dict):
                        raise ValueError(f"batch step {idx} must be an object")
                    sact = str(st.get("action") or "").strip().lower()
                    if sact == "snapshot":
                        # Batches already end with a compact preview; keep compact=True so a trailing snapshot
                        # inside a multi-step batch never dumps unbounded page text (solo snapshot still expands).
                        step_notes.append(f"{idx}. Snapshot")
                        continue
                    if sact == "close":
                        if idx != len(raw_steps):
                            raise ValueError("close must be the last action in a batch")
                        batch_close_after = True
                        step_notes.append(f"{idx}. Closed browser")
                        break
                    if sact not in _BATCH_STEP_ACTIONS:
                        raise ValueError(f"Unsupported batch step action: {sact!r}")
                    try:
                        apply_viewport(pg, st)
                        if sact == "screenshot":
                            if plan_mode:
                                raise ValueError("Plan Mode (read-only): browser batch step 'screenshot' is blocked.")
                            _, s_bytes, s_rel, s_path, s_dims = take_shot(pg, workdir, st)
                            batch_last_shot = (s_bytes, s_rel, s_path, s_dims)
                            if s_bytes is not None:
                                # Keep the first viewports and always include the final state.
                                del batch_shots[5:]
                                batch_shots.append((s_rel, s_bytes))
                            dim_txt = f" ({s_dims[0]}x{s_dims[1]})" if s_dims else ""
                            step_notes.append(f"{idx}. Screenshot saved: {s_rel}{dim_txt}")
                            continue
                        st_status, st_note, _, _, _ = exec_single_step(pg, workdir, cloud_mode, plan_mode, st, in_batch=True)
                        if st_status is not None:
                            http_status = st_status
                        validate_page_frames(pg, workdir, cloud_mode)
                        step_notes.append(f"{idx}. {st_note or sact}")
                    except ValueError as exc:
                        msg = str(exc)
                        if msg.startswith(("Blocked", "Plan Mode", "Unsupported")):
                            raise
                        batch_failed = f"Step {idx} ({sact}) failed: {msg}"
                        break
                    except Exception as exc:  # noqa: BLE001
                        if pg.is_closed():
                            raise
                        batch_failed = f"Step {idx} ({sact}) failed: {str(exc)[:240]}"
                        break
                header = (
                    f"Batch partially completed ({len(step_notes)}/{len(raw_steps)} steps); {batch_failed}"
                    if batch_failed else f"Batch completed ({len(step_notes)}/{len(raw_steps)} steps):"
                )
                action_note = header + ("\n" + "\n".join(f"  {n}" for n in step_notes) if step_notes else "")
            elif action not in ("snapshot", "screenshot"):
                http_status, action_note, direct_image_file, auto_shot, eval_dumped = exec_single_step(
                    pg, workdir, cloud_mode, plan_mode, args, in_batch=False,
                )
                if auto_shot:
                    want_shot = True

            # Enforce URL/origin policy on main frame + iframes after any navigation/interaction/eval.
            validate_page_frames(pg, workdir, cloud_mode)

            downloads = finalize_downloads(workdir, cloud_mode, plan_mode)

            shot_bytes = shot_rel = shot_path = shot_dims = None
            shot_inline_only = False
            if direct_image_file is not None:
                try:
                    if direct_image_file.stat().st_size <= MAX_LOCAL_IMAGE_DISK_BYTES:
                        raw_img = direct_image_file.read_bytes()
                        if _is_supported_raster_magic(raw_img):
                            vision_img = _prepare_vision_bytes(raw_img)
                            if vision_img is not None:
                                shot_bytes = vision_img
                                shot_dims = _image_dimensions(raw_img)
                                shot_path = str(direct_image_file)
                                try:
                                    shot_rel = direct_image_file.relative_to(workdir).as_posix()
                                except ValueError:
                                    shot_rel = direct_image_file.name
                                shot_inline_only = True
                except OSError:
                    pass
                if shot_bytes is None and not plan_mode:
                    want_shot = True
            if want_shot:
                _, shot_bytes, shot_rel, shot_path, shot_dims = take_shot(pg, workdir, args)
                if batch_shots and shot_bytes is not None:
                    del batch_shots[5:]
                    batch_shots.append((shot_rel, shot_bytes))
            elif batch_last_shot is not None:
                shot_bytes, shot_rel, shot_path, shot_dims = batch_last_shot

            if eval_dumped is not None:
                url, title = pg.url, pg.title()
                text_out = f"URL: {url}\nResult:\n{eval_dumped}" + (
                    f"\nScreenshot saved: {shot_rel} — embed with `![screenshot]({shot_rel})`" if shot_rel else ""
                )
                if downloads:
                    dl_lines = [
                        f"  - {dl.get('filename', 'download')}: failed ({dl['error']})" if dl.get("error")
                        else f"  - {dl['rel']} ({dl['size_bytes']:,} bytes)"
                        for dl in downloads
                    ]
                    text_out += "\nDownloads saved:\n" + "\n".join(dl_lines)
            else:
                snap = pg.evaluate(_SNAPSHOT_JS, MAX_REFS)
                url, title = str(snap.get("url") or pg.url), str(snap.get("title") or "")
                text_out = _format_snapshot(
                    snap, console_logs, status=http_status, screenshot_rel=shot_rel, screenshot_dims=shot_dims,
                    action_note=action_note, downloads=downloads, screenshot_inline_only=shot_inline_only,
                    compact=action != "snapshot", compact_options=compact_options,
                )

            if batch_close_after:
                cleanup()

            return {
                "ok": True, "action": action, "url": url, "title": title, "duration_s": round(time.monotonic() - t0, 2),
                "text": text_out, "screenshot_bytes": shot_bytes, "screenshot_rel": shot_rel, "screenshot_path": shot_path,
                "screenshots": batch_shots, "batch_error": batch_failed,
                "width": shot_dims[0] if shot_dims else 0, "height": shot_dims[1] if shot_dims else 0,
                "downloads": downloads,
            }

        try:
            while True:
                try:
                    msg = q.get(timeout=self._idle_timeout_s)
                except queue.Empty:
                    break
                if not msg or msg[0] == "shutdown":
                    break
                _, workdir, cloud_mode, plan_mode, compact_options, args, done, holder = msg
                try:
                    holder["result"] = run_action(workdir, cloud_mode, plan_mode, compact_options, args)
                except Exception as exc:  # noqa: BLE001
                    holder["error"] = exc
                finally:
                    done.set()
        finally:
            cleanup()
            with self._lock:
                if self._queue is q:
                    self._queue = None
                    self._thread = None
