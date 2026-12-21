"""Built-in image generation tool backed by Umivo Gateway (`/v1/images/generations`, GPT Image 2.6).

Standard library only (cross-platform macOS, Linux, Windows, and PyInstaller-safe).
Credentials are resolved from session config / auth store on the server side and never exposed to shell/stdout.
"""
from __future__ import annotations

import base64
import datetime as _dt
import io
import json
import re
import struct
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zlib
from pathlib import Path, PurePosixPath
from typing import Any, Callable

try:
    from . import auth as _auth, browser_tool as _browser_tool, hashline as _hashline, osutil as _osutil, providers as _providers, remote as _remote
except ImportError:
    import auth as _auth  # type: ignore[no-redef]
    import browser_tool as _browser_tool  # type: ignore[no-redef]
    import hashline as _hashline  # type: ignore[no-redef]
    import osutil as _osutil  # type: ignore[no-redef]
    import providers as _providers  # type: ignore[no-redef]
    import remote as _remote  # type: ignore[no-redef]

image_mime = _providers.image_mime

DEFAULT_MODEL = "gpt-image-2.6-sunburst"
SUPPORTED_MODELS = ("gpt-image-2.6-sunburst", "gpt-image-2.6-sunburst-4k-upscale", "gpt-image-2.6-flare-4k-upscale")
SUPPORTED_SIZES = ("1024x1024", "1536x1024", "1024x1536", "auto")
SUPPORTED_QUALITIES = ("auto", "low", "medium", "high")
DEFAULT_DIR = "generated_images"
DEFAULT_TIMEOUT_S = 180.0
MAX_IMAGE_BYTES = 40_000_000
MAX_RESPONSE_BYTES = int(MAX_IMAGE_BYTES * 1.5) + 1_048_576
MAX_REDIRECTS = 5

_MIME_EXT = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "image/gif": ".gif"}
_EXT_FORMAT = {
    ".png": ("PNG", "image/png"),
    ".jpg": ("JPEG", "image/jpeg"),
    ".jpeg": ("JPEG", "image/jpeg"),
    ".webp": ("WEBP", "image/webp"),
    ".gif": ("GIF", "image/gif"),
}
_FMT_MIME = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp", "GIF": "image/gif"}
_VALID_EXTS = frozenset(_EXT_FORMAT)
_SLUG_RE = re.compile(r"[^a-zA-Z0-9а-яА-ЯёЁ_-]+")
_ASCII_SLUG_RE = re.compile(r"[^a-zA-Z0-9_-]+")
_SAFE_ABS_REMOTE_RE = re.compile(r"/[0-9A-Za-z._/-]+")
_RETRY_PARAM_RE = re.compile(r"\b(quality|size|unsupported|unknown parameter)\b", re.I)

_is_umivo_api_base = _auth.is_umivo_host


def is_enabled(cfg: dict[str, Any] | None) -> bool:
    """Enable `generate_image` automatically on Umivo sessions or when explicitly configured."""
    if not isinstance(cfg, dict) or cfg.get("image_generation") is False:
        return False
    return (
        cfg.get("image_generation") is True
        or bool(str(cfg.get("image_model") or "").strip())
        or str(cfg.get("api_key_env") or "").strip() == "UMIVO_API_KEY"
        or _is_umivo_api_base(str(cfg.get("api_base") or "").strip())
    )


def tool_spec() -> dict[str, Any]:
    return {
        "type": "function",
        "name": "generate_image",
        "description": "Generate a workspace image. Returns path, dimensions and Markdown. -4k-upscale models support 4K.",
        "parameters": {
            "type": "object",
            "properties": {
                "prompt": {"type": "string"},
                "output_path": {"type": "string", "description": "Workspace-relative path; default generated_images/<slug>.png."},
                "size": {"type": "string", "enum": list(SUPPORTED_SIZES), "description": "1024x1024 (default), 1536x1024, 1024x1536, or auto."},
                "model": {"type": "string", "enum": list(SUPPORTED_MODELS)},
                "quality": {"type": "string", "enum": list(SUPPORTED_QUALITIES)},
            },
            "required": ["prompt"],
            "additionalProperties": False,
        },
    }


def _resolve_key(env_name: str) -> str:
    return (_providers.api_key(env_name) or "").strip()


def resolve_endpoint(cfg: dict[str, Any]) -> tuple[str, str]:
    """Return `(api_base, api_key)` for `/images/generations`, preferring the active Umivo gateway."""
    explicit_base = str(cfg.get("image_api_base") or "").strip().rstrip("/")
    api_base = str(cfg.get("api_base") or "").strip().rstrip("/")
    api_key_env = str(cfg.get("api_key_env") or "").strip()
    default_v1 = _auth.default_umivo_v1(cloud_mode=_browser_tool._is_cloud_mode())

    if explicit_base:
        key = _resolve_key(str(cfg.get("image_api_key_env") or api_key_env or "UMIVO_API_KEY"))
        base = _auth.normalize_umivo_v1(explicit_base) if _is_umivo_api_base(explicit_base) else explicit_base
        return base, key
    if api_key_env == "UMIVO_API_KEY" or _is_umivo_api_base(api_base):
        base = _auth.normalize_umivo_v1(api_base) if api_base else default_v1
        return base, _resolve_key("UMIVO_API_KEY")
    umivo_key = _resolve_key("UMIVO_API_KEY")
    if umivo_key:
        return default_v1, umivo_key
    if api_base and api_key_env:
        return api_base, _resolve_key(api_key_env)
    return "https://api.openai.com/v1", _resolve_key("OPENAI_API_KEY")


def _slugify(text: str, *, ascii_only: bool = False) -> str:
    pattern = _ASCII_SLUG_RE if ascii_only else _SLUG_RE
    cleaned = pattern.sub("-", text.strip().lower()).strip("-_")
    return (cleaned[:40].rstrip("-_") or "image") if cleaned else "image"


def _ensure_ext(p: Any, ext: str, *, force_match: bool = False) -> Any:
    if not p.suffix:
        return p.with_suffix(ext)
    suf = p.suffix.lower()
    if suf in _VALID_EXTS:
        if force_match:
            req_mime = _EXT_FORMAT[suf][1]
            ext_spec = _EXT_FORMAT.get(ext.lower())
            if ext_spec and req_mime != ext_spec[1]:
                return p.with_suffix(ext)
        return p
    return p.with_name(p.name + ext)


def _requested_ext(output_path: str | None) -> str | None:
    if not output_path or not output_path.strip():
        return None
    suf = Path(output_path.strip().replace("\\", "/")).suffix.lower()
    return suf if suf in _VALID_EXTS else None


def _validate_image_stdlib(raw_bytes: bytes, mime: str) -> tuple[int, int]:
    """Structural image validation without Pillow so truncated/corrupted payloads never overwrite good files."""
    if mime == "image/png":
        if len(raw_bytes) < 33 or raw_bytes[:8] != b"\x89PNG\r\n\x1a\n":
            raise RuntimeError("полученные данные не являются корректным изображением (повреждённый PNG)")
        pos = 8
        n = len(raw_bytes)
        width = height = 0
        saw_ihdr = saw_idat = saw_iend = False
        while pos + 12 <= n:
            length = struct.unpack(">I", raw_bytes[pos:pos + 4])[0]
            tag = raw_bytes[pos + 4:pos + 8]
            end = pos + 8 + length
            if end + 4 > n:
                raise RuntimeError("полученные данные не являются корректным изображением (обрезанный PNG)")
            payload = raw_bytes[pos + 8:end]
            crc = struct.unpack(">I", raw_bytes[end:end + 4])[0]
            if (zlib.crc32(tag + payload) & 0xFFFFFFFF) != crc:
                raise RuntimeError("полученные данные не являются корректным изображением (ошибка CRC PNG)")
            if not saw_ihdr:
                if tag != b"IHDR" or length != 13:
                    raise RuntimeError("полученные данные не являются корректным изображением (неверный заголовок PNG)")
                width, height = struct.unpack(">II", payload[:8])
                saw_ihdr = True
            elif tag == b"IDAT":
                saw_idat = True
            elif tag == b"IEND":
                saw_iend = True
                break
            pos = end + 4
        if not (saw_ihdr and saw_idat and saw_iend and width > 0 and height > 0):
            raise RuntimeError("полученные данные не являются корректным изображением (неполный PNG)")
        return width, height
    if mime == "image/jpeg":
        w, h = _browser_tool._image_dimensions(raw_bytes)
        if w <= 0 or h <= 0 or b"\xff\xd9" not in raw_bytes[2:]:
            raise RuntimeError("полученные данные не являются корректным изображением (повреждённый JPEG)")
        return w, h
    if mime == "image/gif":
        if len(raw_bytes) < 14 or raw_bytes[-1:] != b"\x3b":
            raise RuntimeError("полученные данные не являются корректным изображением (повреждённый GIF)")
        w, h = struct.unpack("<HH", raw_bytes[6:10])
        if w <= 0 or h <= 0:
            raise RuntimeError("полученные данные не являются корректным изображением (неверный GIF)")
        return w, h
    if mime == "image/webp":
        if len(raw_bytes) < 16:
            raise RuntimeError("полученные данные не являются корректным изображением (повреждённый WebP)")
        riff_size = struct.unpack("<I", raw_bytes[4:8])[0]
        if len(raw_bytes) < 8 + riff_size:
            raise RuntimeError("полученные данные не являются корректным изображением (обрезанный WebP)")
        w, h = _browser_tool._image_dimensions(raw_bytes)
        if w <= 0 or h <= 0:
            raise RuntimeError("полученные данные не являются корректным изображением (неверный WebP)")
        return w, h
    raise RuntimeError("полученные данные не являются корректным изображением (PNG/JPEG/WebP/GIF)")


def _validate_and_prepare_image(raw_bytes: bytes, requested_ext: str | None) -> tuple[bytes, str, int, int]:
    """Decode-verify image bytes, measure true pixel dimensions, and convert to *requested_ext* if needed."""
    mime = image_mime(raw_bytes)
    if not mime:
        raise RuntimeError("полученные данные не являются корректным изображением (PNG/JPEG/WebP/GIF)")
    try:
        from PIL import Image  # type: ignore[import-not-found]
    except ImportError:
        w, h = _validate_image_stdlib(raw_bytes, mime)
        return raw_bytes, mime, w, h

    try:
        with Image.open(io.BytesIO(raw_bytes), formats=("PNG", "JPEG", "GIF", "WEBP")) as im:
            im.verify()
        with Image.open(io.BytesIO(raw_bytes), formats=("PNG", "JPEG", "GIF", "WEBP")) as im:
            im.load()
            width, height = int(im.width), int(im.height)
            actual_fmt = str(im.format or "").upper()
            actual_mime = _FMT_MIME.get(actual_fmt, mime)
            if width <= 0 or height <= 0:
                raise ValueError("invalid image dimensions")
            target_spec = _EXT_FORMAT.get(requested_ext) if requested_ext else None
            if target_spec is not None and target_spec[0] != actual_fmt:
                target_fmt, target_mime = target_spec
                buf = io.BytesIO()
                save_im = im
                save_kw: dict[str, Any] = {}
                if target_fmt == "JPEG":
                    if save_im.mode in ("RGBA", "LA") or (save_im.mode == "P" and "transparency" in save_im.info):
                        rgba = save_im.convert("RGBA")
                        bg = Image.new("RGB", rgba.size, (255, 255, 255))
                        bg.paste(rgba, mask=rgba.getchannel("A"))
                        save_im = bg
                    elif save_im.mode != "RGB":
                        save_im = save_im.convert("RGB")
                    save_kw["quality"] = 92
                elif target_fmt == "WEBP":
                    save_kw["quality"] = 90
                save_im.save(buf, format=target_fmt, **save_kw)
                out_bytes = buf.getvalue()
                if len(out_bytes) > MAX_IMAGE_BYTES:
                    raise RuntimeError(f"изображение превышает лимит {MAX_IMAGE_BYTES // (1024 * 1024)} МБ")
                return out_bytes, target_mime, width, height
            return raw_bytes, actual_mime, width, height
    except RuntimeError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"полученные данные не являются корректным изображением ({exc})") from None


def _resolve_target_path(
    workdir: str, output_path: str | None, prompt: str, ext: str, *, create_dirs: bool = True,
    force_match: bool = False,
) -> tuple[Path, str]:
    root = Path(workdir).expanduser().resolve()
    if create_dirs:
        root.mkdir(parents=True, exist_ok=True)
    if output_path and output_path.strip():
        raw = output_path.strip()
        if "\x00" in raw or "\r" in raw or "\n" in raw:
            raise ValueError("output_path contains invalid control characters")
        candidate = Path(raw).expanduser()
        base_target = candidate if candidate.is_absolute() else root / candidate
        pre = base_target.resolve()
        if pre != root and root not in pre.parents:
            raise ValueError(f"output_path must stay inside workspace ({root})")
        if pre == root or pre.is_dir():
            raise ValueError("output_path must be a file path, not a directory")
        # Append extension BEFORE resolving so a symlink matching `<name><ext>` cannot escape the workspace.
        target = _ensure_ext(base_target, ext, force_match=force_match).resolve()
        if target != root and root not in target.parents:
            raise ValueError(f"output_path must stay inside workspace ({root})")
        if target == root or target.is_dir():
            raise ValueError("output_path must be a file path, not a directory")
        if create_dirs:
            target.parent.mkdir(parents=True, exist_ok=True)
        return target, target.relative_to(root).as_posix()

    out_dir = (root / DEFAULT_DIR).resolve()
    if out_dir != root and root not in out_dir.parents:
        raise ValueError(f"{DEFAULT_DIR} resolves outside workspace ({root})")
    if create_dirs:
        out_dir.mkdir(parents=True, exist_ok=True)
    stem = f"{_slugify(prompt)}-{_dt.datetime.now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    target = out_dir / f"{stem}{ext}"
    idx = 2
    while target.exists():
        target = out_dir / f"{stem}-{idx}{ext}"
        idx += 1
    return target, target.relative_to(root).as_posix()


def _resolve_remote_rel(
    output_path: str | None, prompt: str, ext: str, *, force_match: bool = False,
) -> str:
    if output_path and output_path.strip():
        raw = output_path.strip().replace("\\", "/")
        if any(c in raw for c in ("\x00", "\r", "\n")):
            raise ValueError("output_path contains invalid control characters")
        if raw.startswith(("/", "~")) or (len(raw) >= 2 and raw[1] == ":"):
            raise ValueError("output_path must be a safe relative path inside the remote workspace")
        p = PurePosixPath(raw)
        if not p.parts or p.parts == (".",) or ".." in p.parts:
            raise ValueError("output_path must be a safe relative path inside the remote workspace")
        if raw.endswith("/"):
            raise ValueError("output_path must be a file path, not a directory")
        return _ensure_ext(p, ext, force_match=force_match).as_posix()
    return f"{DEFAULT_DIR}/{_slugify(prompt, ascii_only=True)}-{_dt.datetime.now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}{ext}"


def _remote_location(remote: dict[str, Any], workdir: str) -> tuple[str, str, str]:
    host = str(remote.get("host") or "").strip()
    path = str(remote.get("path") or "").strip()
    home = str(remote.get("home") or "").strip().rstrip("/")
    if not host or not path:
        loc = _remote.parse(workdir)
        host, path = loc.host, loc.path
    path = path.rstrip("/")
    if not path or path == "/":
        raise ValueError("remote workspace path must not be root")
    return host, path, home


def _write_remote_image(
    host: str, base_path: str, home_path: str, rel_posix: str, data: bytes,
    ctrl: _AbortController | None = None,
) -> str:
    """Write image bytes atomically to `<base_path>/<rel_posix>` on SSH remote *host*."""
    remote_target = f"{base_path}/{rel_posix}"
    started = ctrl.track_proc if ctrl is not None else None
    home_rel: str | None = None
    if base_path == "~":
        home_rel = rel_posix
    elif base_path.startswith("~/"):
        home_rel = f"{base_path[2:]}/{rel_posix}"
    elif home_path and remote_target.startswith(home_path + "/"):
        home_rel = remote_target[len(home_path) + 1:]
    if home_rel is not None and _remote._rel_ok(home_rel):
        _remote.write_file(host, home_rel, data, started=started)
        return f"{host}:{remote_target}"
    size = len(data)
    timeout = 120 + size // 1_000_000
    if _SAFE_ABS_REMOTE_RE.fullmatch(remote_target) and ".." not in remote_target.split("/"):
        parent = remote_target.rsplit("/", 1)[0] or "/"
        script = (
            f"mkdir -p -- {parent} && t={remote_target}.tmp.$$ && cat > \"$t\" && "
            f"[ $(wc -c < \"$t\") -eq {size} ] && mv -f -- \"$t\" {remote_target} && "
            f"cksum < {remote_target} | tr \" \" : || {{ rm -f -- \"$t\"; exit 1; }}"
        )
    else:
        raw_p = home_rel if home_rel is not None else remote_target
        b64_p = base64.b64encode(raw_p.encode("utf-8")).decode("ascii")
        assign = (f'p="$HOME/$(printf %s {b64_p} | base64 -d)"' if home_rel is not None
                  else f"p=$(printf %s {b64_p} | base64 -d)")
        script = (
            f"{assign} && d=$(dirname -- \"$p\") && mkdir -p -- \"$d\" && "
            f"t=\"$p.tmp.$$\" && cat > \"$t\" && [ $(wc -c < \"$t\") -eq {size} ] && "
            f"mv -f -- \"$t\" \"$p\" && cksum < \"$p\" | tr \" \" : || {{ rm -f -- \"$t\"; exit 1; }}"
        )
    done = _remote.run_fixed(host, script, stdin_data=data, timeout=timeout, started=started)
    _remote._parse_write_result(done, host, rel_posix)
    return f"{host}:{remote_target}"


class _AbortController:
    """Tracks live sockets and remote SSH uploads so Agent.cancel() aborts immediately."""

    def __init__(self, set_abort: Callable[[Callable[[], None] | None], None] | None) -> None:
        self._set_abort = set_abort
        self._lock = threading.Lock()
        self._socks: list[Any] = []
        self._procs: list[Any] = []
        self.aborted = False

    def is_cancelled(self) -> bool:
        return self.aborted

    def check(self) -> None:
        if self.aborted:
            raise RuntimeError("cancelled")

    def track(self, sock: Any) -> Any:
        if sock is None:
            return sock
        with self._lock:
            if self.aborted:
                _providers._abort_socket(sock)
                raise OSError("cancelled")
            self._socks.append(sock)
        return sock

    track_socket = track

    def track_proc(self, proc: Any) -> None:
        if proc is None:
            return
        with self._lock:
            if self.aborted:
                _osutil.kill_process_tree(proc)
                raise RuntimeError("cancelled")
            self._procs.append(proc)

    def abort(self) -> None:
        with self._lock:
            self.aborted = True
            socks, procs = list(self._socks), list(self._procs)
        for sock in socks:
            _providers._abort_socket(sock)
        for proc in procs:
            _osutil.kill_process_tree(proc)

    def __enter__(self) -> _AbortController:
        if self._set_abort is not None:
            self._set_abort(self.abort)
        return self

    def __exit__(self, *_: Any) -> None:
        if self._set_abort is not None:
            self._set_abort(None)


def _abortable_opener(
    ctrl: _AbortController | None,
    redirect_handler: urllib.request.HTTPRedirectHandler,
) -> urllib.request.OpenerDirector:
    return _providers._abortable_opener(ctrl, redirect_handler)  # type: ignore[arg-type]


def _validate_download_url(
    url: str, *, workdir: Path, api_origin: tuple[str, str, int] | None = None,
) -> None:
    parsed = urllib.parse.urlsplit(url)
    scheme = (parsed.scheme or "").lower()
    if scheme != "https":
        raise RuntimeError(f"refused non-HTTPS image URL ({scheme or 'missing scheme'})")
    cloud = _browser_tool._is_cloud_mode()
    require_public = cloud or api_origin is None or _auth._url_origin(url) != api_origin
    try:
        _browser_tool.validate_url(url, workdir=workdir, cloud_mode=require_public)
    except ValueError as exc:
        # Allow corporate proxy DNS resolution on desktop when local DNS cannot resolve an external domain.
        if not cloud and str(exc).startswith("DNS lookup failed") and bool(urllib.request.getproxies()):
            return
        raise RuntimeError(f"refused unsafe image URL: {exc}") from None


class _ImageDownloadRedirectHandler(_auth._SafeRedirectHandler):
    def __init__(self, *, workdir: Path, api_origin: tuple[str, str, int] | None = None) -> None:
        self._workdir = workdir
        self._api_origin = api_origin
        self._hops = 0

    def redirect_request(
        self, req: urllib.request.Request, fp: Any, code: int, msg: str, headers: Any, newurl: str,
    ) -> urllib.request.Request | None:
        self._hops += 1
        if self._hops > MAX_REDIRECTS:
            raise urllib.error.HTTPError(newurl, code, "too many image redirects", headers, fp)
        try:
            _validate_download_url(newurl, workdir=self._workdir, api_origin=self._api_origin)
        except RuntimeError as exc:
            raise urllib.error.HTTPError(newurl, code, str(exc), headers, fp) from None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_extract_error_message = _auth.extract_http_error_message


def _post_json(
    url: str, api_key: str, payload: dict[str, Any], timeout_s: float,
    set_abort: Callable[[Callable[[], None] | None], None] | None = None,
    *, abort: _AbortController | None = None,
) -> dict[str, Any]:
    _auth._check_http_url(url)
    body_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8", "backslashreplace")
    req = urllib.request.Request(
        url, data=body_bytes, method="POST",
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json",
                 "Accept": "application/json", "User-Agent": _auth.USER_AGENT},
    )
    own_ctrl = abort is None and set_abort is not None
    ctrl = _AbortController(set_abort) if own_ctrl else abort
    if own_ctrl and ctrl is not None:
        ctrl.__enter__()
    try:
        if ctrl is not None:
            ctrl.check()
        opener = _abortable_opener(ctrl, _auth._SafeRedirectHandler())
        with opener.open(req, timeout=timeout_s) as resp:
            raw = resp.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise RuntimeError("image API response exceeded size limit")
        parsed = json.loads(raw.decode("utf-8", errors="replace"))
        if not isinstance(parsed, dict):
            raise RuntimeError("image API returned a non-object JSON payload")
        return parsed
    finally:
        if own_ctrl and ctrl is not None:
            ctrl.__exit__(None, None, None)


def _download_image_url(
    url: str, timeout_s: float, *, workdir: Path | None = None,
    api_origin: tuple[str, str, int] | None = None, abort: _AbortController | None = None,
) -> bytes:
    ws = workdir or Path.cwd()
    _validate_download_url(url, workdir=ws, api_origin=api_origin)
    if abort is not None:
        abort.check()
    req = urllib.request.Request(url, headers={"User-Agent": _auth.USER_AGENT})
    opener = _abortable_opener(abort, _ImageDownloadRedirectHandler(workdir=ws, api_origin=api_origin))
    with opener.open(req, timeout=timeout_s) as resp:
        data = resp.read(MAX_IMAGE_BYTES + 1)
    if len(data) > MAX_IMAGE_BYTES:
        raise RuntimeError(f"downloaded image exceeds {MAX_IMAGE_BYTES // (1024 * 1024)} MiB limit")
    return data


def _human_size(n: int) -> str:
    return f"{n / (1024 * 1024):.1f} MiB" if n >= 1024 * 1024 else f"{max(1, n // 1024)} KiB"


def generate(
    cfg: dict[str, Any], args: dict[str, Any], *, remote: dict[str, Any] | None = None,
    set_abort: Callable[[Callable[[], None] | None], None] | None = None,
    sandbox_policy: Any = None,
) -> dict[str, Any]:
    """Call `/images/generations`, validate and save the resulting image, and return structured metadata."""
    if cfg.get("plan_mode"):
        raise RuntimeError("Plan Mode is active: `generate_image` is blocked because it writes files and calls a paid API.")
    prompt = str(args.get("prompt") or "").strip()
    if not prompt:
        raise ValueError("prompt must be a non-empty string")
    api_base, api_key = resolve_endpoint(cfg)
    if not api_key:
        raise RuntimeError("нет API-ключа Umivo для генерации изображений. Войдите в аккаунт umivo.pro в настройках.")

    default_model = str(cfg.get("image_model") or DEFAULT_MODEL).strip() or DEFAULT_MODEL
    model = str(args.get("model") or default_model).strip() or default_model
    size = str(args.get("size") or "1024x1024").strip() or "1024x1024"
    if size not in SUPPORTED_SIZES:
        size = "1024x1024"
    quality = str(args.get("quality") or "auto").strip().lower()
    out_opt = args.get("output_path")
    output_path_str = out_opt.strip() if isinstance(out_opt, str) and out_opt.strip() else None
    raw_timeout = cfg.get("image_timeout_s")
    timeout_s = _auth._as_finite_float(raw_timeout, default=0.0) if not isinstance(raw_timeout, bool) else 0.0
    if timeout_s <= 0:
        timeout_s = DEFAULT_TIMEOUT_S

    # Validate destination path and sandbox policy BEFORE spending money on the image generation request.
    workdir = str(cfg.get("workdir") or _osutil.default_workdir())
    ws_path = Path(workdir).expanduser().resolve()
    remote_info: tuple[str, str, str] | None = None
    if remote is not None:
        remote_info = _remote_location(remote, workdir)
        _resolve_remote_rel(output_path_str, prompt, ".png")
    else:
        pre_target, pre_rel = _resolve_target_path(workdir, output_path_str, prompt, ".png", create_dirs=False)
        _hashline._enforce_sandbox(cfg, "write", pre_target, pre_rel, ws_path, sandbox_policy=sandbox_policy)

    url = f"{api_base.rstrip('/')}/images/generations"
    api_origin = _auth._url_origin(url)
    payload: dict[str, Any] = {"model": model, "prompt": prompt, "size": size, "n": 1}
    if quality in ("low", "medium", "high"):
        payload["quality"] = quality

    t0 = time.monotonic()
    with _AbortController(set_abort) as ctrl:
        try:
            data = _post_json(url, api_key, payload, timeout_s, abort=ctrl)
        except urllib.error.HTTPError as exc:
            msg = _extract_error_message(_auth._read_http_error(exc), exc.code)
            if exc.code == 400 and ("quality" in payload or size != "1024x1024") and _RETRY_PARAM_RE.search(msg):
                ctrl.check()
                try:
                    data = _post_json(url, api_key, {"model": model, "prompt": prompt, "size": "1024x1024", "n": 1},
                                      timeout_s, abort=ctrl)
                except urllib.error.HTTPError as exc2:
                    raise RuntimeError(f"HTTP {exc2.code}: {_extract_error_message(_auth._read_http_error(exc2), exc2.code)}") from None
            else:
                raise RuntimeError(f"HTTP {exc.code}: {msg}") from None

        items = data.get("data")
        if not isinstance(items, list) or not items or not isinstance(items[0], dict):
            raise RuntimeError("API вернул пустой ответ без изображения")
        first = items[0]

        b64, img_url = first.get("b64_json"), first.get("url")
        if isinstance(b64, str) and b64.strip():
            if len(b64) > MAX_RESPONSE_BYTES:
                raise RuntimeError(f"изображение превышает лимит {MAX_IMAGE_BYTES // (1024 * 1024)} МБ")
            try:
                raw_bytes = base64.b64decode(b64, validate=False)
            except Exception as exc:  # noqa: BLE001
                raise RuntimeError(f"некорректный base64 изображения ({exc})") from None
        elif isinstance(img_url, str) and img_url.strip():
            ws_dir = Path(workdir).expanduser() if remote is None else Path.cwd()
            raw_bytes = _download_image_url(
                img_url.strip(), timeout_s=min(60.0, timeout_s), workdir=ws_dir, api_origin=api_origin, abort=ctrl,
            )
        else:
            raise RuntimeError("ответ API не содержит ни b64_json, ни url изображения")

        if len(raw_bytes) > MAX_IMAGE_BYTES:
            raise RuntimeError(f"изображение превышает лимит {MAX_IMAGE_BYTES // (1024 * 1024)} МБ")
        raw_bytes, mime, width, height = _validate_and_prepare_image(raw_bytes, _requested_ext(output_path_str))
        ext = _MIME_EXT.get(mime, ".png")

        if remote_info is not None:
            rhost, rbase, rhome = remote_info
            rel_posix = _resolve_remote_rel(output_path_str, prompt, ext, force_match=True)
            abs_display = _write_remote_image(rhost, rbase, rhome, rel_posix, raw_bytes, ctrl=ctrl)
        else:
            target, rel_posix = _resolve_target_path(
                workdir, output_path_str, prompt, ext, create_dirs=False, force_match=True,
            )
            _hashline._enforce_sandbox(cfg, "write", target, rel_posix, ws_path, sandbox_policy=sandbox_policy)
            target.parent.mkdir(parents=True, exist_ok=True)
            _osutil.atomic_write_bytes(target, raw_bytes)
            abs_display = str(target)

    duration_s = round(time.monotonic() - t0, 1)
    dim_text = f"{width}x{height}" if width and height else size
    summary = (
        f"Saved image: {rel_posix} ({dim_text}, {mime}, {_human_size(len(raw_bytes))}, model: {model}, {duration_s:.1f}s)\n"
        f"Path: {abs_display}\n"
        f"To display this image inline in your reply, include Markdown: ![image]({rel_posix})"
    )
    revised = first.get("revised_prompt")
    if isinstance(revised, str) and revised.strip():
        summary += f"\nRevised prompt: {revised.strip()[:500]}"

    return {
        "ok": True, "path": abs_display, "rel_path": rel_posix, "mime": mime, "size_bytes": len(raw_bytes),
        "width": width, "height": height, "model": model, "duration_s": duration_s, "text": summary,
    }
