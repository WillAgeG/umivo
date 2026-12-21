"""`umivo web`: the sessions of this machine in a browser window, and what the desktop app shows.

A small HTTP server on the loopback interface, standard library only. It serves the page in web/ and a JSON API over
the same sessions the terminal interface uses (control.py runs them), with one stream of events per session
(server-sent events).

Whoever can call this API can run commands as you, so three things keep it to the person who started it:
- it listens on 127.0.0.1 only;
- every request needs the token made at startup. The address `umivo web` opens carries it once; the page keeps
  it in this origin's storage and sends it with each request. URLs the browser loads itself (images, PDFs,
  EventSource, downloads and the UI bootstrap) use short-lived, path-scoped tickets instead of the token;
- the Host header must be this server's own, so a foreign name that was pointed at 127.0.0.1 (DNS rebinding) is
  refused, and a request that changes something must come from this server's own page (Origin).
"""
from __future__ import annotations

import base64
import binascii
import csv
import gzip
import hashlib
import hmac
import io
import ipaddress
import itertools
import json
import os
import queue
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import weakref
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from umivo import (__version__, attachments, chat_catalog, cloud_tasks, connections, export, mcp, memory, modelicons, remotehost, session,
                   ui, usercommands, workbench)
from umivo.control import ControlError, Controller, history
from umivo.html_preview import HTML_FILES, HTMLPreviews
from umivo.inputs import windows_path
from umivo.runtime import auth, media, osutil, providers, remote, shellenv
from umivo.runtime.agent import plan_signs

WEB = Path(__file__).resolve().parent / "web"
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
         ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml",
         ".webmanifest": "application/manifest+json; charset=utf-8", ".png": "image/png"}
# every file of the page, by the address it is asked for at, read once: the page a server hands out is the one it
# was started with, so an update on disk does not pair a new page with the old API until the server restarts
STATIC = {"/" + ("" if p.name == "index.html" else p.name): (p.read_bytes(), TYPES[p.suffix])
          for p in sorted(WEB.iterdir()) if p.suffix in TYPES}
STATIC_GZ = {
    k: gzip.compress(v[0], compresslevel=6)
    for k, v in STATIC.items()
    if k != "/" and len(v[0]) >= 1024 and not k.endswith(".png")
}
STATIC_VER = hashlib.sha256(
    b"".join(k.encode() + b"\0" + v[0] for k, v in sorted(STATIC.items()))
).hexdigest()[:10]
def _cloud_mode() -> bool:
    return os.environ.get("UMIVO_WEB_CLOUD") == "1"


def _cloud_sandbox_root() -> Path | None:
    raw = (os.environ.get("UMIVO_WEB_SANDBOX_ROOT") or "").strip()
    return Path(raw).resolve() if raw else None


def _cloud_umivo_home() -> Path | None:
    """Return UMIVO_HOME when it sits inside the cloud sandbox root (contains auth.json/config.json)."""
    sandbox_root = _cloud_sandbox_root()
    if sandbox_root is None:
        return None
    home_dir = auth.home().resolve()
    if home_dir == sandbox_root or sandbox_root in home_dir.parents:
        return home_dir
    return None


def _cloud_projects_root() -> Path | None:
    """Preferred parent directory for cloud projects & '~' browsing (avoids exposing sibling home/tmp dirs)."""
    sandbox_root = _cloud_sandbox_root()
    if sandbox_root is None:
        return None
    if _cloud_umivo_home() is not None:
        ws = (sandbox_root / "workspace").resolve()
        if ws.is_dir() and sandbox_root in ws.parents:
            return ws
    return sandbox_root


def _is_cloud_user_subdir(resolved: Path, umivo_home: Path) -> bool:
    """True if *resolved* is strictly inside `~/.umivo/workspaces/<id>` or `~/.umivo/worktrees/<id>`."""
    for sub in ("workspaces", "worktrees"):
        root = (umivo_home / sub).resolve()
        if root in resolved.parents:
            return True
    return False


def _is_cloud_reserved_folder(resolved: Path, sandbox_root: Path | None) -> bool:
    """Block selecting UMIVO_HOME (auth.json/config.json), its parent container root, or tmp as a project folder."""
    if sandbox_root is None:
        return False
    umivo_home = _cloud_umivo_home()
    if umivo_home is None:
        return False
    if resolved == sandbox_root or resolved == umivo_home:
        return True
    if umivo_home in resolved.parents:
        return not _is_cloud_user_subdir(resolved, umivo_home)
    tmp_dir = (sandbox_root / "tmp").resolve()
    return resolved == tmp_dir or tmp_dir in resolved.parents


def themed(page: bytes, *, hub: Any = None) -> bytes:
    """The page with the chosen theme already on it: the opening animation and the first paint come before the
    script that asks for the settings, and would otherwise be in the system's colours."""
    try:
        theme = session.load_settings().get("web_theme") or "dark"
    except Exception:  # noqa: BLE001 - keep the default when settings cannot be read
        theme = "dark"
    if theme in ("light", "dark"):
        page = re.sub(
            rb'<html lang="([A-Za-z-]+)">',
            rb'<html lang="\1" data-theme="' + theme.encode() + rb'">',
            page,
            count=1,
        )
        if theme == "light":
            page = page.replace(
                b'<meta name="theme-color" content="#0f0f11">',
                b'<meta name="theme-color" content="#ffffff">',
                1,
            )
    if _cloud_mode():
        cloud_meta = b'<head>\n<meta name="umivo-cloud" content="1">'
        if hub is not None:
            ticket = hub.issue_ticket("/api/workbench/bootstrap.js")
            cloud_meta += b'\n<meta name="umivo-bootstrap-ready" content="1">'
            bootstrap_tag = (
                b'<script defer src="/api/workbench/bootstrap.js?ticket='
                + urllib.parse.quote(ticket, safe="").encode()
                + b'"></script>\n<script defer src="/state.js">'
            )
            page = page.replace(b'<script defer src="/state.js">', bootstrap_tag, 1)
        page = page.replace(b"<head>", cloud_meta, 1)
    page = re.sub(
        rb'((?:src|href)="/[^"?]+\.(?:js|css))"',
        rb'\1?v=' + STATIC_VER.encode() + rb'"',
        page,
    )
    return page


PING_S = 15.0                  # a comment line this often keeps an idle event stream open through proxies and sleeps
TICKET_TTL_S = 1800.0          # a short-lived, path-scoped ticket for URLs that cannot carry an Authorization header
TICKET_ROUTES = frozenset({"images", "queued-images", "file", "pdf", "events", "office-page"})
BODY_MAX = 64_000_000          # a message may carry a few images
UPLOAD_MAX_FILES = 500
UPLOAD_MAX_BYTES = 48_000_000
CLONE_TIMEOUT_S = 90
GITLAB_DEFAULT_HOST = (os.environ.get("UMIVO_GITLAB_HOST") or "gitlab.com").strip().rstrip("/")
BLOCKED_GIT_HOSTS = frozenset({
    "localhost", "localhost.localdomain", "ip6-localhost", "metadata.google.internal",
    "umivo-api", "umivo-web", "umivo-admin", "umivo-postgres", "umivo-redis",
    "new-api", "umivo-caddy", "umivo-gitlab", "umivo-api.internal",
})
BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,119}$")


def _safe_project_name(raw: Any, fallback: str = "project") -> str:
    text = str(raw or "").strip()
    if text.endswith(".git"):
        text = text[:-4]
    text = text.replace("\\", "/").strip("/")
    if "/" in text:
        text = text.rsplit("/", 1)[-1]
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", text).strip(".-")
    if not cleaned or cleaned in (".", ".."):
        return fallback
    return cleaned[:64]


def _unique_project_dir(base: Path, name: str, *, allow_existing_empty: bool = False) -> Path:
    stem = _safe_project_name(name)
    for idx in range(0, 100):
        cand_name = stem if idx == 0 else f"{stem}-{idx + 1}"
        cand = (base / cand_name).resolve()
        if base.resolve() not in cand.parents:
            raise ApiError(400, "Invalid project folder name.")
        if not cand.exists():
            return cand
        if allow_existing_empty and cand.is_dir() and not any(cand.iterdir()):
            return cand
    raise ApiError(409, "Too many folders with that name already exist.")


def _save_session_upload(c: Controller, data: dict[str, Any], *, stream=None, size: int = 0) -> dict[str, Any]:
    """Keep native recordings in the session and ordinary uploaded files in the workspace."""
    info = c.agent.cfg.get("remote")
    if isinstance(info, dict) and info.get("host"):
        raise ApiError(409, "Uploading files directly to an SSH session is not supported yet.")

    raw_name = str(data.get("name") or "").replace("\\", "/").strip()
    leaf = raw_name.rsplit("/", 1)[-1].strip()
    leaf = "".join(ch for ch in leaf if ord(ch) >= 32 and ord(ch) != 127)
    leaf = re.sub(r'[<>:"/\\|?*]+', "_", leaf).strip(" .")
    if not leaf or leaf in (".", ".."):
        leaf = "attachment.bin"
    if len(leaf.encode("utf-8")) > 220:
        p = Path(leaf)
        ext = p.suffix[:16]
        stem = p.stem.encode("utf-8")[:220 - len(ext.encode("utf-8"))].decode("utf-8", "ignore")
        leaf = stem + ext

    if stream is None:  # Older clients send small attachments as JSON.
        try:
            raw_bytes = base64.b64decode(data["data"], validate=True)
        except (KeyError, TypeError, binascii.Error, ValueError):
            raise ApiError(400, "Could not read the uploaded file.") from None
        stream, size = io.BytesIO(raw_bytes), len(raw_bytes)

    recording = data.get("recording") is True
    workdir = Path(c.agent.cfg.get("workdir") or c.cwd).resolve()
    if recording:
        suffix = Path(leaf).suffix.lower()
        if not media.supported(c.agent.cfg) or suffix not in media.EXTENSIONS:
            raise ApiError(400, "Recording analysis requires GPT-6.3 Astra on the Responses API.")
        workdir = c.dir.resolve()
        leaf = secrets.token_hex(16) + suffix
    uploads_dir = workdir / (".state/media" if recording else "uploads")
    if (uploads_dir.resolve() != uploads_dir if recording else workdir not in uploads_dir.resolve().parents):
        raise ApiError(400, "Invalid workspace uploads folder.")
    uploads_dir.mkdir(parents=True, exist_ok=True)

    stem, suffix = Path(leaf).stem, Path(leaf).suffix
    # Exclusive creation prevents simultaneous uploads overwriting an existing file.
    for idx in itertools.count(1):
        dest = uploads_dir / (leaf if idx == 1 else f"{stem}-{idx}{suffix}")
        try:
            output = dest.open("xb")
        except FileExistsError:
            continue
        break
    try:
        remaining = size
        with output:
            while remaining:
                chunk = stream.read(min(remaining, 1024 * 1024))
                if not chunk:
                    raise ApiError(400, "File upload interrupted.")
                output.write(chunk)
                remaining -= len(chunk)
    except BaseException:
        dest.unlink(missing_ok=True)
        raise
    if recording:
        return {"recording": dest.name, "size": size}
    return {"path": str(dest), "name": dest.name, "size": size}


def _normalize_git_host(raw_host: str) -> tuple[str, int | None]:
    raw = str(raw_host or "").strip()
    if raw.lower().startswith("https://"):
        raw = raw[8:]
    raw = raw.rstrip("/")
    if not raw or any(ch.isspace() or ord(ch) < 32 for ch in raw) or any(ch in raw for ch in "/?#@\\"):
        raise ApiError(400, "Недопустимый хост Git-подключения.")
    try:
        parsed = urllib.parse.urlsplit(f"https://{raw}")
        port = parsed.port
    except ValueError:
        raise ApiError(400, "Недопустимый хост Git-подключения.") from None
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host or "." not in host or parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment:
        raise ApiError(400, "Недопустимый хост Git-подключения.")
    return host, port


def _validate_git_clone_url(raw_url: Any, provider: str = "gitlab", *, default_host: str = "") -> tuple[str, str]:
    """Validates and normalizes an HTTPS Git repository URL (blocking SSRF to loopback/private/internal hosts)."""
    raw = str(raw_url or "").strip()
    if not raw:
        raise ApiError(400, "Укажите адрес репозитория.")
    if any(ch.isspace() or ord(ch) < 32 for ch in raw) or raw.startswith("-"):
        raise ApiError(400, "Некорректный адрес репозитория.")
    prov = str(provider or "gitlab").strip().lower()
    if "://" not in raw:
        if raw.startswith("git@"):
            raise ApiError(400, "Используйте HTTPS-адрес репозитория (например https://gitlab.com/group/project).")
        shorthand = raw.lstrip("/")
        if "/" not in shorthand:
            raise ApiError(400, "Укажите полный HTTPS URL или путь вида группа/проект.")
        if default_host:
            norm_h, norm_p = _normalize_git_host(default_host)
            base_host = f"{norm_h}:{norm_p}" if norm_p else norm_h
        else:
            base_host = "github.com" if prov == "github" else GITLAB_DEFAULT_HOST
        raw = f"https://{base_host}/{shorthand}"
    try:
        parsed = urllib.parse.urlsplit(raw)
        port = parsed.port
    except ValueError:
        raise ApiError(400, "Некорректный адрес репозитория.") from None
    if parsed.scheme.lower() != "https":
        raise ApiError(400, "Поддерживается только защищённый протокол HTTPS.")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host or "." not in host or host in BLOCKED_GIT_HOSTS or host.endswith(".internal") or host.endswith(".local"):
        raise ApiError(400, "Этот хост запрещён для клонирования.")
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
            raise ApiError(400, "Клонирование с внутренних IP-адресов запрещено.")
    except ValueError:
        pass
    path = (parsed.path or "").strip()
    if not path or path == "/" or ".." in path.split("/"):
        raise ApiError(400, "Укажите путь к репозиторию в URL.")
    port_part = f":{port}" if port else ""
    clean_url = urllib.parse.urlunsplit(("https", f"{host}{port_part}", path, "", ""))
    repo_name = _safe_project_name(path.rstrip("/").rsplit("/", 1)[-1], fallback="repo")
    return clean_url, repo_name
IMAGE_MAX = attachments.OUTPUT_MAX       # prepared attachments and local file previews
FILES_MAX = 20000              # files looked through for an @ mention
# what the page may change in config.json, and the values each takes (None: back to the default)
MAX_LISTED = 60                                   # projects in the sidebar, and sessions sent for each, at first
MAX_CACHED_CONTROLLERS = max(4, int(os.environ.get("UMIVO_MAX_CACHED_CONTROLLERS") or "16"))
CONTROLLER_IDLE_TTL_S = max(60, int(os.environ.get("UMIVO_CONTROLLER_IDLE_TTL_S") or "1800"))
PICTURE = re.compile(r"\d{4}\.(png|jpg|gif|webp)")    # an image kept with a session (export.store_image)
# the page's own slash commands: a command file or skill of the same name does not take their place
PAGE_COMMANDS = ("new", "model", "connection", "effort", "plan", "diff", "undo", "rewind", "context", "rename",
                 "export", "copy", "mcp", "memory", "skills", "login", "settings", "help", "pin", "archive")
SETTINGS = {"show_thinking": (None, "titles", "full", "off"), "web_theme": (None, "system", "light", "dark"),
            "notify": (None, "bell", "system", "off"), "progress_updates": (None, False, True),
            "next_question": (None, False, True), "web_title_prefix": (),
            "permission_mode": (None, "ask", "default", "auto", "turbo"),
            "plan_mode": (None, False, True)}
KEYS = {name: (f"{spec['label']} API key", spec["provider"], spec["api_key_env"])
        for name, spec in session.SERVICES.items() if spec.get("api_key_env")}


def valid_title_prefix(value: Any) -> bool:
    """A single bounded line safe to persist as UTF-8."""
    return (isinstance(value, str) and len(value) <= 80
            and not any(ord(c) < 32 or ord(c) == 127 or 0xD800 <= ord(c) <= 0xDFFF for c in value))


def title_prefix(value: Any) -> str | None:
    """Ignore an invalid value manually placed in config.json."""
    return (value.strip() or None) if valid_title_prefix(value) else None


class ApiError(Exception):
    def __init__(self, status: int, message: str, code: str = "error", **extra: Any) -> None:
        super().__init__(message)
        self.status, self.payload = status, {"error": message, "code": code, **extra}


# A reply may point at a document, not launch a program. Unknown types can still be revealed or downloaded.
PREVIEW_FILES = {".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".tif", ".tiff", ".bmp", ".heic"}
OPEN_FILES = PREVIEW_FILES | {".txt", ".md", ".csv", ".tsv", ".json", ".log", ".rtf", ".docx", ".xlsx", ".pptx",
                              ".odt", ".ods", ".odp", ".svg"}
EDITOR_FILES = {".txt", ".md", ".markdown", ".json", ".jsonl", ".log", ".csv", ".tsv", ".yaml", ".yml", ".toml",
                ".ini", ".cfg", ".xml", ".svg", ".css", ".scss", ".less", ".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx",
                ".py", ".pyi", ".rb", ".go", ".rs", ".java", ".c", ".h", ".cpp", ".hpp", ".cs", ".swift", ".kt",
                ".sh", ".bash", ".zsh", ".sql", ".r", ".vue", ".svelte"} | HTML_FILES
DOWNLOAD_MAX = 100_000_000
TEXT_PREVIEW_MAX = 2_000_000


def _strip_virtual_file_scheme(raw: str) -> str | None:
    """Strip OpenAI/agent virtual file schemes (`sandbox:/...`, `computer:/...`), rejecting remote hosts."""
    m = re.match(r"^(?:sandbox|computer):(.*)$", raw, re.IGNORECASE)
    if not m:
        return None
    rest = m.group(1)
    if not rest:
        raise ApiError(400, "That is not a local file path.")
    if re.match(r"^//localhost/[^/]", rest, re.IGNORECASE):
        rest = rest[len("//localhost"):]
    elif re.match(r"^///[^/]", rest):
        rest = rest[2:]
    elif rest.startswith(("//", "\\")):
        raise ApiError(400, "That is not a local file path.")
    if os.name == "nt" and re.match(r"^/[a-zA-Z]:/", rest):
        rest = rest[1:]
    return rest


def linked_file(c: Controller, raw: str) -> Any:
    """Use the session's actual cwd (also for No project), never the server's launch directory.

    Resolve symlinks before checking the same roots and registered Git worktrees used for reply images.
    A link in a reply is not permission to read or open unrelated files elsewhere on the machine. In a remote
    session the check runs on the remote (the allowed roots are the remote workdir, the remote session directory
    and the remote /tmp; Git worktrees count only in a local session), and a RemoteFile comes back.
    """
    if not isinstance(raw, str) or not raw or any(ord(ch) < 32 for ch in raw):
        raise ApiError(400, "That is not a local file path.")
    info = c.agent.cfg.get("remote")
    if isinstance(info, dict) and info.get("host"):
        # the page sends back the canonical HOST:/abs paths this server gave it: accept this host's, refuse
        # others; file:// URLs and relative names with a colon pass through and are resolved as paths
        loc = remote.parse(str(c.agent.cfg.get("workdir") or c.cwd))
        kind, raw = remotehost.unhost(raw, info["host"])
        if kind == "foreign":
            raise ApiError(403, "That path is outside this working folder.")
        stripped = _strip_virtual_file_scheme(raw)
        if stripped is not None:
            raw = stripped
        raw = urllib.parse.unquote(raw).removeprefix("file://")
        if raw.startswith(("//", "\\")) or any(ord(ch) < 32 for ch in raw):
            raise ApiError(400, "That is not a local file path.")
        workdir = loc.path
        roots = [workdir, f"{info.get('home')}/.cache/umivo/sessions/{c.dir.name}", "/tmp"]
        try:
            status, path = remotehost.resolve_roots(loc.host, workdir, raw, roots)
        except remote.RemoteError:
            raise ApiError(404, "This file could not be found or read.") from None
        if status == "missing":
            raise ApiError(404, "This file no longer exists, or is not a regular file.")
        if status != "ok":
            raise ApiError(404, "This file is outside the session's working, session and temporary directories.")
        return remotehost.RemoteFile(loc.host, path)
    stripped = _strip_virtual_file_scheme(raw)
    if stripped is not None:
        raw = stripped
    elif raw.lower().startswith("file:"):
        try:
            url = urllib.parse.urlsplit(raw)
        except ValueError:
            raise ApiError(400, "That is not a local file path.") from None
        if url.netloc not in ("", "localhost") or not url.path.startswith("/"):
            raise ApiError(400, "That is not a local file path.")
        raw = url.path
        if os.name == "nt" and re.match(r"^/[a-zA-Z]:/", raw):
            raw = raw[1:]
    elif (re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", raw)
          and not (os.name == "nt" and re.match(r"^[a-zA-Z]:[/\\]", raw))):
        raise ApiError(400, "That is not a local file path.")
    raw = urllib.parse.unquote(raw)
    if raw.startswith(("//", "\\")) or any(ord(ch) < 32 for ch in raw):
        raise ApiError(400, "That is not a local file path.")
    workdir = Path(c.agent.cfg.get("workdir") or c.cwd).expanduser().resolve()
    c_dir = c.dir.resolve()
    sandbox_root = _cloud_sandbox_root()
    umivo_home = _cloud_umivo_home()
    if sandbox_root is not None:
        roots = {workdir, c_dir, Path(tempfile.gettempdir()).resolve()}
    else:
        roots = {workdir, c_dir, Path(tempfile.gettempdir()).resolve(), Path("/tmp").resolve()}
    try:
        path = Path(raw).expanduser()
        path = (path if path.is_absolute() else workdir / path).resolve()
        if sandbox_root is not None and not (path == sandbox_root or sandbox_root in path.parents):
            raise ApiError(403, "This path is outside your cloud workspace.")
        if umivo_home is not None and (path == umivo_home or umivo_home in path.parents):
            allowed_under_home = (
                path == c_dir or c_dir in path.parents
                or (_is_cloud_user_subdir(path, umivo_home) and (
                    path == workdir or workdir in path.parents or workbench.in_related_worktree(workdir, path)
                ))
            )
            if not allowed_under_home:
                raise ApiError(403, "This path is outside your cloud workspace.")
        if (not any(path == r or r in path.parents for r in roots)
                and not workbench.in_related_worktree(workdir, path)):
            raise ApiError(404, "This file is outside the session's working directory, its Git worktrees, "
                           "and the session or temporary directories.")
        if not path.is_file():
            raise ApiError(404, "This file no longer exists, or is not a regular file.")
        return path
    except (OSError, ValueError, RuntimeError):
        raise ApiError(404, "This file could not be found or read.") from None


def linked_file_info(path: Any) -> dict[str, Any]:
    if isinstance(path, remotehost.RemoteFile):
        # none of the local-app actions work in an SSH workspace; the page reads these flags, never the path shape
        return {"path": str(path), "name": path.name, "can_open": False, "can_browse": False, "can_edit": False,
                "can_preview": False, "ssh": True,
                "reveal_label": "Show in Finder" if sys.platform == "darwin" else "Show in folder"}
    if _cloud_mode():
        return {"path": str(path), "name": path.name, "can_open": False, "can_browse": False, "can_edit": False,
                "can_preview": False, "cloud": True, "reveal_label": ""}
    # The executable bit is not meaningful on Windows; the extension allowlist still applies there.
    can_open = path.suffix.lower() in OPEN_FILES and (os.name == "nt" or not os.access(path, os.X_OK))
    return {"path": str(path), "name": path.name, "can_open": can_open,
            "can_browse": path.suffix.lower() in HTML_FILES,
            "can_edit": path.suffix.lower() in EDITOR_FILES or path.name in ("Makefile", "Dockerfile"),
            "can_preview": can_open and sys.platform == "darwin" and path.suffix.lower() in PREVIEW_FILES,
            "reveal_label": "Show in Finder" if sys.platform == "darwin" else "Show in folder"}


OFFICE_PREVIEW_MAX = 20_000_000
OFFICE_XML_MAX = 8_000_000
OFFICE_TEXT_MAX = 160_000
OFFICE_VISUAL_EXTS = frozenset({".docx", ".doc", ".odt", ".rtf", ".pptx", ".ppt", ".odp", ".xlsx", ".xls", ".ods"})
OFFICE_MAX_PAGES = 40
OFFICE_RENDER_DPI = 150
OFFICE_CACHE_MAX_DOCS = 12
_office_render_lock = threading.Lock()


def _find_libreoffice() -> str | None:
    for name in ("soffice", "libreoffice"):
        found = shutil.which(name)
        if found:
            return found
    mac_lo = Path("/Applications/LibreOffice.app/Contents/MacOS/soffice")
    return str(mac_lo) if mac_lo.is_file() else None


def _find_pdftoppm() -> str | None:
    return shutil.which("pdftoppm")


def _png_dimensions(png_path: Path) -> tuple[int, int]:
    try:
        with png_path.open("rb") as stream:
            head = stream.read(24)
        if len(head) >= 24 and head[:8] == b"\x89PNG\r\n\x1a\n":
            w = int.from_bytes(head[16:20], "big")
            h = int.from_bytes(head[20:24], "big")
            if w > 0 and h > 0:
                return w, h
    except OSError:
        pass
    return 1240, 1754


def _render_office_pages(c: Controller | None, path: Any, info: dict[str, Any]) -> dict[str, Any] | None:
    """Render Office documents (docx/doc/pptx/xlsx/odt/rtf) to cached high-DPI visual PNG pages via LibreOffice."""
    if c is None or isinstance(path, remotehost.RemoteFile) or not isinstance(path, Path):
        return None
    if path.suffix.lower() not in OFFICE_VISUAL_EXTS:
        return None
    lo_bin = _find_libreoffice()
    ppm_bin = _find_pdftoppm()
    if not lo_bin or not ppm_bin:
        return None
    try:
        st = path.stat()
    except OSError:
        return None
    if st.st_size <= 0 or st.st_size > OFFICE_PREVIEW_MAX:
        return None

    # LibreOffice can silently import a corrupt OOXML file as plain text.
    if path.suffix.lower() in {".docx", ".xlsx", ".pptx"}:
        import zipfile
        if not zipfile.is_zipfile(path):
            return None

    render_key = hashlib.sha256(
        f"{path.resolve()}\0{st.st_mtime_ns}\0{st.st_size}\0{OFFICE_RENDER_DPI}".encode("utf-8", "surrogateescape")
    ).hexdigest()[:24]
    cache_root = c.dir / ".state" / "office_pages"
    cache_dir = cache_root / render_key
    meta_path = cache_dir / "meta.json"

    def read_cached() -> dict[str, Any] | None:
        if not meta_path.is_file():
            return None
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            pages = meta.get("pages")
            if not isinstance(pages, list) or not pages:
                return None
            if all((cache_dir / f"p{int(p['n']):03d}.png").is_file() for p in pages):
                return {
                    **info,
                    "kind": "pages",
                    "size": st.st_size,
                    "render_key": render_key,
                    "dpi": int(meta.get("dpi") or OFFICE_RENDER_DPI),
                    "pages": pages,
                    "total_pages": int(meta.get("total_pages") or len(pages)),
                    "cut": bool(meta.get("cut")),
                }
        except (OSError, ValueError, KeyError, TypeError):
            return None
        return None

    cached = read_cached()
    if cached is not None:
        return cached

    with _office_render_lock:
        cached = read_cached()
        if cached is not None:
            return cached

        try:
            with tempfile.TemporaryDirectory(prefix="umivo-lo-") as tmp_raw:
                tmp_dir = Path(tmp_raw)
                profile_dir = tmp_dir / "profile"
                xdg_cfg = tmp_dir / "xdg_config"
                xdg_cache = tmp_dir / "xdg_cache"
                for d in (profile_dir, xdg_cfg, xdg_cache):
                    d.mkdir(parents=True, exist_ok=True)
                # Copy to an ASCII temp filename so LibreOffice never touches the project dir (no .~lock files)
                # and never chokes on Cyrillic/spaces/leading-dash filenames under minimal locales.
                src_copy = tmp_dir / f"input{path.suffix.lower()}"
                shutil.copyfile(path, src_copy)
                lo_env = os.environ.copy()
                lo_env["HOME"] = str(tmp_dir)
                lo_env["TMPDIR"] = str(tmp_dir)
                lo_env["XDG_CONFIG_HOME"] = str(xdg_cfg)
                lo_env["XDG_CACHE_HOME"] = str(xdg_cache)
                lo_env.setdefault("LANG", "C.UTF-8")
                lo_env.setdefault("LC_ALL", "C.UTF-8")
                lo_cmd = [
                    lo_bin,
                    "--headless",
                    "--nologo",
                    "--nodefault",
                    "--nofirststartwizard",
                    "--norestore",
                    f"-env:UserInstallation={profile_dir.as_uri()}",
                    "--convert-to",
                    "pdf",
                    "--outdir",
                    str(tmp_dir),
                    str(src_copy),
                ]
                proc = subprocess.run(
                    lo_cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    env=lo_env,
                    timeout=45,
                )
                if proc.returncode != 0:
                    return None
                pdfs = sorted(tmp_dir.glob("*.pdf"))
                if not pdfs:
                    return None
                pdf_file = pdfs[0]

                total_pages = 0
                pdfinfo_bin = shutil.which("pdfinfo")
                if pdfinfo_bin:
                    try:
                        pinfo = subprocess.run(
                            [pdfinfo_bin, str(pdf_file)],
                            stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL,
                            text=True,
                            timeout=10,
                        )
                        if pinfo.returncode == 0:
                            m = re.search(r"^Pages:\s*(\d+)", pinfo.stdout, re.MULTILINE)
                            if m:
                                total_pages = int(m.group(1))
                    except (OSError, subprocess.SubprocessError):
                        pass

                out_prefix = tmp_dir / "page"
                ppm_proc = subprocess.run(
                    [
                        ppm_bin,
                        "-png",
                        "-r",
                        str(OFFICE_RENDER_DPI),
                        "-f",
                        "1",
                        "-l",
                        str(OFFICE_MAX_PAGES),
                        str(pdf_file),
                        str(out_prefix),
                    ],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    timeout=45,
                )
                if ppm_proc.returncode != 0:
                    return None

                def _page_sort_key(p: Path) -> int:
                    m = re.search(r"(\d+)$", p.stem)
                    return int(m.group(1)) if m else 0

                rendered = sorted(tmp_dir.glob("page-*.png"), key=_page_sort_key)
                if not rendered:
                    return None

                cache_dir.mkdir(parents=True, exist_ok=True)
                pages: list[dict[str, int]] = []
                for idx, src_png in enumerate(rendered, 1):
                    w, h = _png_dimensions(src_png)
                    dst_png = cache_dir / f"p{idx:03d}.png"
                    shutil.copy2(src_png, dst_png)
                    pages.append({"n": idx, "w": w, "h": h})

                total = max(total_pages, len(pages))
                cut = total > len(pages)
                meta_obj = {"dpi": OFFICE_RENDER_DPI, "pages": pages, "total_pages": total, "cut": cut}
                meta_path.write_text(json.dumps(meta_obj), encoding="utf-8")

                # Prune oldest cached document renders to keep session state tidy.
                try:
                    existing = sorted(
                        (d for d in cache_root.iterdir() if d.is_dir()),
                        key=lambda d: d.stat().st_mtime,
                        reverse=True,
                    )
                    for stale in existing[OFFICE_CACHE_MAX_DOCS:]:
                        shutil.rmtree(stale, ignore_errors=True)
                except OSError:
                    pass

                return {
                    **info,
                    "kind": "pages",
                    "size": st.st_size,
                    "render_key": render_key,
                    "dpi": OFFICE_RENDER_DPI,
                    "pages": pages,
                    "total_pages": total,
                    "cut": cut,
                }
        except (OSError, subprocess.SubprocessError):
            return None


def _read_zip_xml(zf: Any, name: str) -> bytes | None:
    try:
        info = zf.getinfo(name)
    except KeyError:
        return None
    if info.file_size > OFFICE_XML_MAX:
        return None
    with zf.open(info, "r") as stream:
        raw = stream.read(OFFICE_XML_MAX + 1)
    return None if len(raw) > OFFICE_XML_MAX else raw


def _md_cell(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().replace("|", "\\|")


def _extract_docx_preview(raw_bytes: bytes) -> dict[str, Any] | None:
    import xml.etree.ElementTree as ET
    import zipfile

    try:
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
            doc_xml = _read_zip_xml(zf, "word/document.xml")
            if not doc_xml:
                return None
            image_count = sum(1 for n in zf.namelist() if n.startswith("word/media/"))
    except (zipfile.BadZipFile, OSError):
        return None

    try:
        root = ET.fromstring(doc_xml)
    except ET.ParseError:
        return None

    w_ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    body = root.find(f"{w_ns}body")
    if body is None:
        return None

    def para_text(p_el: Any) -> str:
        parts: list[str] = []
        for elem in p_el.iter():
            tag = elem.tag
            if tag == f"{w_ns}t" and elem.text:
                parts.append(elem.text)
            elif tag == f"{w_ns}tab":
                parts.append(" ")
            elif tag in (f"{w_ns}br", f"{w_ns}cr"):
                parts.append("\n")
        return "".join(parts).strip()

    blocks: list[str] = []
    total_chars = 0
    cut = False
    for child in body:
        if total_chars >= OFFICE_TEXT_MAX:
            cut = True
            break
        if child.tag == f"{w_ns}p":
            txt = para_text(child)
            if not txt:
                continue
            style_el = child.find(f"{w_ns}pPr/{w_ns}pStyle")
            style_val = (style_el.attrib.get(f"{w_ns}val") or "") if style_el is not None else ""
            m_head = re.match(r"^(?:Heading|Заголовок)\s*([1-6])$", style_val, re.IGNORECASE)
            if m_head:
                block = f"{'#' * int(m_head.group(1))} {txt}"
            elif style_val.lower() == "title":
                block = f"# {txt}"
            elif child.find(f"{w_ns}pPr/{w_ns}numPr") is not None:
                block = f"- {txt}"
            else:
                block = txt
            blocks.append(block)
            total_chars += len(block)
        elif child.tag == f"{w_ns}tbl":
            rows_data: list[list[str]] = []
            for tr in child.findall(f"{w_ns}tr"):
                row_cells: list[str] = []
                for tc in tr.findall(f"{w_ns}tc"):
                    cell_paras = [para_text(p) for p in tc.findall(f"{w_ns}p")]
                    row_cells.append(_md_cell(" ".join(p for p in cell_paras if p)))
                if row_cells:
                    rows_data.append(row_cells)
            if not rows_data:
                continue
            cols = max(len(r) for r in rows_data)
            norm_rows = [r + [""] * (cols - len(r)) for r in rows_data]
            header = norm_rows[0]
            lines = [
                "| " + " | ".join(header) + " |",
                "| " + " | ".join("---" for _ in range(cols)) + " |",
            ]
            for r in norm_rows[1:]:
                lines.append("| " + " | ".join(r) + " |")
            block = "\n".join(lines)
            blocks.append(block)
            total_chars += len(block)

    md = "\n\n".join(blocks).strip()
    if not md:
        md = "*(Пустой документ)*" if image_count == 0 else f"*(Документ без текста; изображений: {image_count})*"
    return {"kind": "office", "format": "docx", "markdown": md, "images": image_count, "cut": cut}


def _extract_xlsx_preview(raw_bytes: bytes) -> dict[str, Any] | None:
    import xml.etree.ElementTree as ET
    import zipfile

    try:
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
            wb_xml = _read_zip_xml(zf, "xl/workbook.xml")
            sheet_names = sorted(
                n for n in zf.namelist() if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n)
            )
            if not wb_xml or not sheet_names:
                return None
            first_sheet_xml = _read_zip_xml(zf, sheet_names[0])
            if not first_sheet_xml:
                return None
            shared_xml = _read_zip_xml(zf, "xl/sharedStrings.xml")
    except (zipfile.BadZipFile, OSError):
        return None

    shared: list[str] = []
    if shared_xml:
        try:
            sroot = ET.fromstring(shared_xml)
            for si in sroot:
                if si.tag.endswith("}si") or si.tag == "si":
                    shared.append("".join(el.text or "" for el in si.iter() if el.tag.endswith("}t") or el.tag == "t"))
        except ET.ParseError:
            pass

    try:
        root = ET.fromstring(first_sheet_xml)
    except ET.ParseError:
        return None

    def col_idx(ref: str) -> int:
        letters = "".join(ch for ch in ref if ch.isalpha()).upper()
        n = 0
        for ch in letters:
            n = n * 26 + (ord(ch) - ord("A") + 1)
        return max(0, n - 1)

    rows: list[list[str]] = []
    cut = False
    for row_el in root.iter():
        if not (row_el.tag.endswith("}row") or row_el.tag == "row"):
            continue
        if len(rows) >= 500:
            cut = True
            break
        cells: dict[int, str] = {}
        max_c = -1
        for c_el in row_el:
            if not (c_el.tag.endswith("}c") or c_el.tag == "c"):
                continue
            ref = c_el.attrib.get("r", "")
            idx = col_idx(ref) if ref else (max_c + 1)
            if idx >= 60:
                continue
            ctype = c_el.attrib.get("t", "")
            val = ""
            if ctype == "inlineStr":
                val = "".join(t.text or "" for t in c_el.iter() if t.tag.endswith("}t") or t.tag == "t")
            else:
                v_el = next((ch for ch in c_el if ch.tag.endswith("}v") or ch.tag == "v"), None)
                raw_v = (v_el.text or "") if v_el is not None else ""
                if ctype == "s" and raw_v.isdigit() and int(raw_v) < len(shared):
                    val = shared[int(raw_v)]
                elif ctype == "b":
                    val = "TRUE" if raw_v == "1" else "FALSE"
                else:
                    val = raw_v
            cells[idx] = val
            if idx > max_c:
                max_c = idx
        if max_c >= 0:
            rows.append([cells.get(i, "") for i in range(max_c + 1)])
    return {"kind": "csv", "rows": rows, "cut": cut}


def _extract_pptx_preview(raw_bytes: bytes) -> dict[str, Any] | None:
    import xml.etree.ElementTree as ET
    import zipfile

    try:
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
            slide_paths = sorted(
                (int(m.group(1)), n)
                for n in zf.namelist()
                if (m := re.fullmatch(r"ppt/slides/slide(\d+)\.xml", n))
            )
            if not slide_paths:
                return None
            slides_md: list[str] = []
            total_chars = 0
            cut = False
            a_ns = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
            for num, spath in slide_paths:
                if total_chars >= OFFICE_TEXT_MAX:
                    cut = True
                    break
                sxml = _read_zip_xml(zf, spath)
                if not sxml:
                    continue
                try:
                    sroot = ET.fromstring(sxml)
                except ET.ParseError:
                    continue
                paras: list[str] = []
                for p_el in sroot.iter(f"{a_ns}p"):
                    line = "".join(t.text or "" for t in p_el.iter(f"{a_ns}t")).strip()
                    if line:
                        paras.append(line)
                heading = f"## Слайд {num}"
                body = "\n\n".join(paras) if paras else "*(Без текста)*"
                block = f"{heading}\n\n{body}"
                slides_md.append(block)
                total_chars += len(block)
    except (zipfile.BadZipFile, OSError):
        return None
    if not slides_md:
        return None
    return {"kind": "office", "format": "pptx", "markdown": "\n\n---\n\n".join(slides_md),
            "slides": len(slide_paths), "cut": cut}


def _office_preview(path: Any, info: dict[str, Any]) -> dict[str, Any] | None:
    ext = path.suffix.lower()
    if ext not in {".docx", ".xlsx", ".pptx"}:
        return None
    try:
        size = _file_size(path)
        if size <= 0 or size > OFFICE_PREVIEW_MAX:
            return None
        raw = _read_bytes(path, OFFICE_PREVIEW_MAX + 1)
        if len(raw) > OFFICE_PREVIEW_MAX or not raw.startswith(b"PK"):
            return None
    except (OSError, ApiError):
        return None
    extracted = (
        _extract_docx_preview(raw) if ext == ".docx"
        else _extract_xlsx_preview(raw) if ext == ".xlsx"
        else _extract_pptx_preview(raw)
    )
    if extracted is None:
        return None
    return {**info, "size": size, **extracted}


def file_preview(path: Any, *, controller: Controller | None = None) -> dict[str, Any]:
    """Only data; executable documents are served separately by HTMLPreviews. A RemoteFile is read over ssh with
    the same limits and the same image/text decision from the bytes."""
    info = linked_file_info(path)
    ext = path.suffix.lower()
    image = ext in {".png", ".jpg", ".jpeg", ".gif", ".webp"}
    if ext in OFFICE_VISUAL_EXTS or ext == ".zip":
        rendered = _render_office_pages(controller, path, info)
        if rendered is not None:
            return rendered
        office = _office_preview(path, info)
        if office is not None:
            return office
        msg = ("This document type has no inline preview. Download it instead."
               if _cloud_mode() else "This document type has no inline preview. Download it or open it with an app instead.")
        raise ApiError(415, msg, file=info)
    if path.suffix.lower() == ".pdf":
        size = _file_size(path)
        if size > 30_000_000:
            raise ApiError(413, "PDF preview is limited to 30 MB. Use Download or Open in app.", file=info)
        head = _read_head(path, 5)
        if not head.startswith(b"%PDF-"):
            raise ApiError(415, "This file does not look like a PDF.", file=info)
        return {**info, "kind": "pdf", "size": size}
    limit = IMAGE_MAX if image else TEXT_PREVIEW_MAX
    try:
        size = _file_size(path)
        if size > limit:
            raise ApiError(413, f"This file is too large to preview (limit {limit // 1_000_000} MB). "
                           "Download it or open it with an app instead.", file=info)
        if image:
            return {**info, "kind": "image", "size": size}
        data = _read_bytes(path, limit + 1)
        if len(data) > limit:
            raise ApiError(413, "This file grew beyond the preview limit. Download it instead.", file=info)
        text = data.decode("utf-8-sig")
        # A log's colours are text, not binary data: judge and show it without its escape sequences. Anything else
        # that is a control character (a stray ESC, NUL) still makes it binary.
        text = ui.SEQUENCES.sub("", text)
        if any(ord(c) < 32 and c not in "\n\r\t\f" for c in text):
            raise ValueError
    except (UnicodeError, ValueError):
        msg = ("This is a binary file or not UTF-8 text. Download it instead."
               if _cloud_mode() else "This is a binary file or not UTF-8 text. Download it or open it with an app instead.")
        raise ApiError(415, msg, file=info) from None
    except OSError:
        raise ApiError(404, "This file could not be found or read.") from None
    if path.suffix.lower() in (".csv", ".tsv"):
        delimiter = "\t" if path.suffix.lower() == ".tsv" else ","
        try:
            # Recognize every record ending without translating newlines inside quoted fields.
            reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
            rows = []
            for row in reader:
                rows.append(row[:100])
                if len(rows) > 1000:
                    break
        except csv.Error:
            raise ApiError(415, "The CSV could not be parsed.", file=info) from None
        return {**info, "kind": "csv", "size": len(data), "rows": rows[:1000], "cut": len(rows) > 1000}
    return {**info, "kind": "html" if path.suffix.lower() in HTML_FILES else "text", "size": len(data), "text": text}


def _file_size(path: Any) -> int:
    if isinstance(path, remotehost.RemoteFile):
        try:
            return remotehost.file_size(path.host, path.path)
        except remote.RemoteError:
            raise ApiError(404, "This file could not be found or read.") from None
    return path.stat().st_size


def _read_head(path: Any, n: int) -> bytes:
    if isinstance(path, remotehost.RemoteFile):
        try:
            return remotehost.read_path(path.host, path.path, n, head=True)
        except remote.RemoteError:
            raise ApiError(404, "This file could not be found or read.") from None
    with path.open("rb") as stream:
        return stream.read(n)


def _read_bytes(path: Any, n: int) -> bytes:
    if isinstance(path, remotehost.RemoteFile):
        try:
            return remotehost.read_path(path.host, path.path, n)
        except remote.RemoteError as exc:
            if "too large" in str(exc):
                raise ApiError(413, "This file is too large to preview. Download it instead.") from None
            raise ApiError(404, "This file could not be found or read.") from None
    with path.open("rb") as f:
        return f.read(n)


def linked_file_action(path: Any, action: str, *, browser_url: str = "", editor: str = "code") -> None:
    if isinstance(path, remotehost.RemoteFile):
        raise ApiError(409, "Not available in SSH workspaces.")
    if _cloud_mode():
        raise ApiError(415, "В веб-версии Umivo используйте «Скачать» или встроенный предпросмотр.")
    info = linked_file_info(path)
    if action not in ("open", "reveal", "preview", "browser", "editor"):
        raise ApiError(400, "Unknown file action.")
    if action == "open" and not info["can_open"]:
        raise ApiError(415, "This type of file is not opened automatically. Use Show in folder or Download instead.")
    if action == "preview" and not info["can_preview"]:
        raise ApiError(415, "Preview is available for PDFs and images on macOS.")
    if action == "browser" and (not info["can_browse"] or not browser_url):
        raise ApiError(415, "Open in browser is available for HTML pages.")
    if action == "editor" and (not info["can_edit"] or editor not in ("code", "cursor", "windsurf", "zed")):
        raise ApiError(415, "Choose a supported editor and a text or code file.")
    target = browser_url if action == "browser" else str(path)
    if action == "editor":
        apps = {"code": "Visual Studio Code", "cursor": "Cursor", "windsurf": "Windsurf", "zed": "Zed"}
        # GUI installations on macOS need not install the optional shell command.
        args = (["/usr/bin/open", "-a", apps[editor], str(path)] if sys.platform == "darwin"
                else [osutil.resolve_executable(editor) if sys.platform == "win32" else editor, str(path)])
    elif sys.platform == "darwin":
        args = ["/usr/bin/open", *({"reveal": ["-R"], "preview": ["-a", "Preview"]}.get(action, [])), target]
    elif sys.platform == "win32":
        args = ["explorer.exe", f"/select,{path}"]
    else:
        args = ["xdg-open", str(path.parent) if action == "reveal" else target]
    try:
        if sys.platform == "win32" and action in ("open", "browser"):
            os.startfile(target)
            return
        # Paths are absolute, separate argv entries: spaces, quotes and shell syntax are just filename characters.
        result = subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, timeout=10,
                                env=shellenv.clean_bundle_env(dict(os.environ)))
        # explorer.exe /select,<path> exits 1 even on success.
        if result.returncode and not (sys.platform == "win32" and action == "reveal" and result.returncode == 1):
            raise ApiError(409, "The system could not open this file. Check that a suitable application is installed.")
    except (OSError, subprocess.TimeoutExpired):
        raise ApiError(409, "The system could not open this file. Use Download or Copy path instead.") from None


SEARCH_RESULTS = 30
BROWSE_RESULTS = 500         # folders a typed-path listing returns (the ranked search keeps SEARCH_RESULTS)
INDEX_CAP = 20000
INDEX_DEPTH = 8
INDEX_SECONDS = 5.0            # here: the walk stops after this
INDEX_TTL = 60.0               # the folder index is cached this long per host
FILE_CACHE_LIMIT = 16          # each location can retain up to 20,000 names
_index_cache: dict[str, tuple[float, list[str]]] = {}          # host key -> (built at, paths relative to home)
_index_locks = weakref.WeakValueDictionary()
_index_guard = threading.Lock()


def _cache_paths(cache: dict[str, tuple[float, list[str]]], key: str, paths: list[str], ttl: float) -> None:
    """Keep only fresh locations, dropping the oldest first. Called under the cache guard."""
    now = time.time()
    for location, (built, _) in list(cache.items()):
        if location == key or now - built >= ttl:
            del cache[location]
    while len(cache) >= FILE_CACHE_LIMIT:
        del cache[next(iter(cache))]
    cache[key] = (now, paths)


def _word_boundary(ch: str) -> bool:
    return not ch or not ch.isalnum()


def score_match(query: str, text: str) -> tuple[int, int] | None:
    """Text-match tiers, case-insensitive, no typo matching: exact, whole word, prefix, word start,
    substring, subsequence. (tier, offset); lower is better."""
    q, text = query.lower(), text.lower()
    if not q:
        return None
    if q == text:
        return (0, 0)
    best = None
    pos = 0
    while pos <= len(text) - len(q):
        found = text.find(q, pos)
        if found < 0:
            break
        before = text[found - 1] if found > 0 else ""
        after = text[found + len(q)] if found + len(q) < len(text) else ""
        starts = found == 0 or _word_boundary(before)
        ends = after == "" or _word_boundary(after)
        tier = 1 if (starts and ends) else 2 if found == 0 else 3 if starts else 4
        if best is None or tier < best[0] or (tier == best[0] and found < best[1]):
            best = (tier, found)
        pos = found + 1
    for word in text.split():                        # the letters in order within one word
        at = 0
        for letter in q:
            at = word.find(letter, at)
            if at < 0:
                break
            at += 1
        else:
            cand = (5, word.find(q[0]))
            if best is None or cand < best:
                best = cand
    return best


def _path_depth(rel: str) -> int:
    return rel.count("/") + 1


def _parent_of(raw: str) -> str:
    """The folder the typed path's last segment filters: everything before the last /, or ~ for a bare name."""
    q = raw.strip()
    if q in ("", "~", "~/"):
        return "~"
    if q == "/":
        return "/"
    cut = q.rfind("/")
    if cut < 0:
        return "~"
    if cut == 0:
        return "/"
    return q[:cut]


def _last_segment(raw: str) -> str:
    q = raw.strip()
    if q in ("", "~", "~/", "/"):
        return ""
    cut = q.rfind("/")
    return q[cut + 1:] if cut >= 0 else q


def _short(path: str, home: str) -> str:
    home = home.rstrip("/") + "/"
    return "~/" + path[len(home):] if path.startswith(home) else path


def _resolve_local_folder(raw: str, sandbox_root: Path | None) -> Path:
    if sandbox_root is not None:
        projects_root = _cloud_projects_root() or sandbox_root
        if raw in ("", "~", "~/"):
            return projects_root
        if raw.startswith("~/"):
            cand = (projects_root / raw[2:]).resolve()
        else:
            cand = Path(raw).expanduser().resolve()
        if not (cand == sandbox_root or sandbox_root in cand.parents) or _is_cloud_reserved_folder(cand, sandbox_root):
            raise ApiError(403, "That folder is outside your cloud workspace.")
        return cand
    return Path(raw).expanduser()


def _typed_path_search(query: str, ssh: str, home: str) -> tuple[list[str], bool]:
    """Folders inside the typed parent whose names start with the last segment, hidden ones only when the
    segment starts with a dot. At most BROWSE_RESULTS, sorted by name; the flag says more were cut."""
    parent, seg = _parent_of(query), _last_segment(query)
    if ssh:
        names, shown = remotehost.list_folders(ssh, parent)
    else:
        sandbox_root = _cloud_sandbox_root()
        path = _resolve_local_folder(parent, sandbox_root)
        if not path.is_dir():
            raise ApiError(400, f"{path} does not exist.")
        try:
            names = sorted(
                (
                    entry.name for entry in path.iterdir()
                    if entry.is_dir() and not _is_cloud_reserved_folder(entry.resolve(), sandbox_root)
                ),
                key=str.casefold,
            )
        except PermissionError:
            raise ApiError(400, f"{path} cannot be read.") from None
        shown = str(path.resolve())
    low = seg.lower()
    keep = [n for n in names if n.lower().startswith(low) and (n.startswith(".") == seg.startswith("."))]
    kept = sorted(keep, key=str.casefold)
    return ([f"{shown.rstrip('/')}/{n}" for n in kept[:BROWSE_RESULTS]], len(kept) > BROWSE_RESULTS)


def _index_key(ssh: str) -> str:
    if ssh:
        return f"ssh:{ssh}"
    sandbox_root = _cloud_sandbox_root()
    return f"local:{sandbox_root}" if sandbox_root is not None else "local"


def _build_index_here(home: Path) -> list[str]:
    """Breadth-first walk of the home folder: names only, symlinks not followed, hidden and skip
    names pruned, ~/Library skipped on macOS, unreadable folders skipped silently, depth <= 8, at most
    INDEX_CAP folders, at most INDEX_SECONDS."""
    found: list[str] = []
    frontier = [home]
    deadline = time.time() + INDEX_SECONDS
    depth = 0
    while frontier and len(found) < INDEX_CAP and time.time() < deadline and depth < INDEX_DEPTH:
        depth += 1
        next_frontier: list[Path] = []
        for base in frontier:
            try:
                with os.scandir(base) as it:
                    entries = list(it)
            except OSError:
                continue
            for entry in entries:
                if len(found) >= INDEX_CAP or time.time() >= deadline:
                    break
                if not entry.is_dir(follow_symlinks=False):
                    continue
                name = entry.name
                if name.startswith(".") or name in remotehost.FOLDER_SKIP:
                    continue
                if sys.platform == "darwin" and str(entry.path) == str(home / "Library"):
                    continue
                found.append(str(entry.path))
                next_frontier.append(Path(entry.path))
        frontier = next_frontier
    return found


def _index_ssh(ssh: str, home: str) -> list[str]:
    """The remote index: one call, breadth-first by depth, capped. Paths come back relative to the remote
    home, the form the ranking matches against."""
    home = home.rstrip("/") + "/"
    return [f"{home.rstrip('/')}/{p}" for p in remotehost.folder_index(ssh)]


def _ssh_home(ssh: str) -> str:
    """The remote home: the probe's cached result when there is one, else one probe."""
    cached = remotehost.known_host(ssh)
    return cached["home"] if cached.get("home") else remotehost.probe(ssh, "~")["home"]


def _index_for(ssh: str, warm: bool = False) -> list[str]:
    """The host's folder index, built once and cached for INDEX_TTL; concurrent callers for the same host wait
    for the same build, while another host builds under its own lock. warm builds it and returns nothing."""
    key = _index_key(ssh)
    with _index_guard:
        lock = _index_locks.setdefault(key, threading.Lock())
    with lock:
        with _index_guard:
            cached = _index_cache.get(key)
        if cached and time.time() - cached[0] < INDEX_TTL:
            return [] if warm else cached[1]
        projects_root = _cloud_projects_root()
        base = projects_root if projects_root is not None else Path.home()
        paths = _index_ssh(ssh, _ssh_home(ssh)) if ssh else _build_index_here(base)
        with _index_guard:
            _cache_paths(_index_cache, key, paths, INDEX_TTL)
        return [] if warm else paths


def _rank(index: list[str], query: str, home: str) -> list[str]:
    """The index entries best matching *query*: matched against the name, or the home-relative path when the
    query has a /; sorted by tier, depth, offset, path length, name. The answers are absolute paths (the
    page adds them as projects), ranking happens on the relative form."""
    q = query.strip()
    slashed = "/" in q
    scored: list[tuple[tuple[int, int, int, int, str], str]] = []
    for path in index:
        rel = _short(path, home) if path.startswith(home.rstrip("/") + "/") else path
        hay = rel if slashed else rel.rsplit("/", 1)[-1]
        score = score_match(q, hay)
        if score is None:
            continue
        scored.append(((score[0], _path_depth(rel), score[1], len(rel), rel.lower()), path))
    scored.sort(key=lambda pair: pair[0])
    return [path for _, path in scored[:SEARCH_RESULTS]]


def folders_search(data: dict[str, Any]) -> dict[str, Any]:
    """POST /api/folders/search: the folders behind the Existing tab's query. A typed path lists its parent
    with the last segment as a prefix filter; a name query searches the host's folder index (built once per
    host, cached for a minute). warm builds the index and returns no paths."""
    ssh = data.get("ssh")
    host = ""
    if isinstance(ssh, str) and ssh.strip():
        host = ssh.strip()
        try:
            remote.parse(f"{host}:~")
        except ValueError as exc:
            raise ApiError(400, str(exc)) from None
        try:
            home = _ssh_home(host)
        except remote.RemoteError as exc:
            raise ApiError(400, str(exc)) from None
    else:
        projects_root = _cloud_projects_root()
        home = str(projects_root if projects_root is not None else Path.home())
    query = str(data.get("query") or "").strip()
    warm = data.get("warm") is True
    try:
        if not query:
            if warm:
                _index_for(host, warm=True)
            return {"paths": [], "home": home, "more": False}
        if query.startswith("/") or query.startswith("~"):
            paths, cut = _typed_path_search(query, host, home)
            return {"paths": paths, "home": home, "more": cut}
        index = _index_for(host, warm=warm)
        if warm:
            return {"paths": [], "home": home, "more": False}
        ranked = _rank(index, query, home)
        return {"paths": ranked, "home": home, "more": len(ranked) >= SEARCH_RESULTS}
    except remote.RemoteError as exc:
        raise ApiError(400, str(exc)) from None


def folders_create(data: dict[str, Any]) -> dict[str, Any]:
    """POST /api/folders/create: make the folder, then the caller adds it as a project. The name follows the
    page's validation; the parent uses the ~ rules. Returns the absolute path."""
    ssh = data.get("ssh")
    host = ""
    if isinstance(ssh, str) and ssh.strip():
        host = ssh.strip()
        try:
            remote.parse(f"{host}:~")
        except ValueError as exc:
            raise ApiError(400, str(exc)) from None
    parent = str(data.get("parent") or "~")
    name = str(data.get("name") or "").strip()
    if not name or name in (".", ".."):
        raise ApiError(400, "Enter a folder name")
    if "/" in name or "\\" in name:
        raise ApiError(400, "Use a name without slashes")
    if len(name) >= 2 and name[1] == ":":
        raise ApiError(400, "Use a name without a drive letter")
    if host:
        try:
            return {"path": remotehost.create_folder(host, parent, name)}
        except remote.RemoteError as exc:
            raise ApiError(400, str(exc)) from None
    sandbox_root = _cloud_sandbox_root()
    base = _resolve_local_folder(parent, sandbox_root)
    if not base.is_dir():
        raise ApiError(400, f"{parent} does not exist.")
    target = (base / name)
    if sandbox_root is not None:
        target_res = target.resolve()
        if not (target_res == sandbox_root or sandbox_root in target_res.parents) or _is_cloud_reserved_folder(target_res, sandbox_root):
            raise ApiError(403, "That folder is outside your cloud workspace.")
    if target.exists():
        raise ApiError(400, f"{target} already exists.")
    try:
        target.mkdir()
    except OSError as exc:
        raise ApiError(400, f"{target} cannot be created: {exc}.") from None
    return {"path": str(target.resolve())}


class Hub:
    """What one server process holds: the token, the folder it was started in, and the sessions it has open."""

    def __init__(self, cwd: Path) -> None:
        self.cwd = cwd.resolve()
        self.token = secrets.token_urlsafe(24)
        self.tickets: dict[str, tuple[str, float]] = {}
        self.controllers: dict[str, Controller] = {}
        self.catalog = chat_catalog.Catalog()
        self._controller_access: dict[str, float] = {}
        self.max_cached_controllers: int = MAX_CACHED_CONTROLLERS
        self.controller_idle_ttl_s: float = float(CONTROLLER_IDLE_TTL_S)
        self.lock = threading.Lock()
        # A caller holds a strong reference while waiting or loading. This also
        # releases locks for missing sessions and failed controller creation.
        self._ctrl_locks = weakref.WeakValueDictionary()
        self._files_locks = weakref.WeakValueDictionary()
        self._signin_lock = threading.Lock()
        self.signin: dict[str, Any] = {}             # the ChatGPT sign-in under way, if any: its address, how it ended
        self.mcp_signins: dict[str, dict[str, Any]] = {}
        self.build = ""                              # set by a background server (daemon.py), for its client
        self.active = time.time()                    # the last request: a background server ends once idle
        self.workbench = workbench.Workbench(self)
        self.cloud_tasks = cloud_tasks.CloudTaskManager()
        self.html_previews = HTMLPreviews()
        self._files_cache: dict[str, tuple[float, list[str]]] = {}   # remote @ completion, per location
        self.on_shutdown: Any = None                 # a background server: how /api/shutdown stops it

    def issue_ticket(self, scope: str, held: str = "") -> str:
        """A value for one GET scope, so an image/PDF/EventSource URL does not have to carry the session token.

        *held* is the ticket the page already has for this scope. While it is still good it is given more time
        rather than replaced, so the URLs the page built with it (an image not loaded yet, the event stream when it
        reconnects) stay good for as long as the page is open, and run out once it stops asking."""
        with self.lock:
            now = time.time()
            self.tickets = {value: item for value, item in self.tickets.items() if item[1] > now}
            ticket = held if held and self.tickets.get(held, ("", 0.0))[0] == scope else secrets.token_urlsafe(24)
            self.tickets[ticket] = (scope, now + TICKET_TTL_S)
        return ticket

    def ticket_allows(self, ticket: str, path: str) -> bool:
        with self.lock:
            item = self.tickets.get(ticket)
            if not item or item[1] <= time.time():
                self.tickets.pop(ticket, None)
                return False
            scope = item[0]
        if scope == "/api/workbench/bootstrap.js":
            return path == scope
        if scope.startswith("/api/sessions/") and scope.endswith("/") and path.startswith(scope):
            # A ticket that ends up in a copied image URL must not read the whole session.
            return path[len(scope):].split("/", 1)[0] in TICKET_ROUTES
        return False

    def busy(self) -> bool:
        with self.lock:
            turning = any(c.busy for c in self.controllers.values())
        return turning or self.cloud_tasks.active_count() > 0

    def any_warming(self) -> bool:
        with self.lock:
            return any(c.keepalive.is_warming() for c in self.controllers.values())

    def active_turns_count(self) -> int:
        with self.lock:
            return sum(1 for c in self.controllers.values() if c.busy)

    def idle_for(self) -> float:
        """How long nothing has run and no page has been open (0 while either)."""
        self.evict_idle_controllers()
        with self.lock:
            watched = any(c.listeners for c in self.controllers.values())
        if self.busy() or watched or self.workbench.terminals_running():
            self.active = time.time()
            return 0.0
        return time.time() - self.active

    @staticmethod
    def _controller_evictable(ctrl: Controller) -> bool:
        with ctrl.lock:
            if (ctrl.busy or ctrl.stopping or ctrl.listeners or ctrl.deferred or ctrl.queued
                    or ctrl.waiting or ctrl.pending or ctrl.idle_title.pending or ctrl.elsewhere
                    or ctrl.shell_proc is not None):
                return False
            snap = ctrl._last_snap
            if snap is not None and not snap.is_set():
                return False
            if getattr(ctrl.agent, "notes", None):
                return False
            if getattr(ctrl.snaps, "overwritten", None):
                return False
        return not ctrl.keepalive.is_warming()

    def evict_idle_controllers(self, *, keep: str | None = None) -> int:
        """Close and release idle, unwatched session controllers beyond the LRU cap or idle TTL."""
        now = time.time()
        to_close: list[Controller] = []
        with self.lock:
            ordered = sorted(
                self.controllers.items(),
                key=lambda kv: self._controller_access.get(kv[0], 0.0),
            )
            remaining = len(ordered)
            for sid, ctrl in ordered:
                if sid == keep:
                    continue
                last_used = self._controller_access.get(sid, 0.0)
                expired = last_used > 0.0 and (now - last_used) >= self.controller_idle_ttl_s
                over_cap = remaining > self.max_cached_controllers
                if not expired and not over_cap:
                    break
                if not self._controller_evictable(ctrl):
                    continue
                self.controllers.pop(sid, None)
                self._controller_access.pop(sid, None)
                to_close.append(ctrl)
                remaining -= 1
        for ctrl in to_close:
            try:
                ctrl.close()
            except Exception:  # noqa: BLE001
                pass
        return len(to_close)

    def folder(self, raw: Any) -> Path:
        text = str(raw) if raw else ""
        path = Path(text).expanduser() if raw else self.cwd
        try:
            literal_exists = bool(raw) and path.exists()
        except (OSError, ValueError):
            literal_exists = False
        unquoted = text[1:-1] if len(text) > 1 and text[0] == text[-1] and text[0] in "\"'" else text
        win_abs = bool(raw) and PureWindowsPath(unquoted).is_absolute()
        if raw and not literal_exists and remotehost.is_remote(text):
            listed = {p["path"] for p in self.projects(self.cwd, limit=10**6)}
            known = {str(s.get("cwd") or "") for s in session.all_sessions()}
            if text in listed or text in known:
                return Path(text)                # a canonical remote location: never a local is_dir()
            if not PureWindowsPath(unquoted).drive and not win_abs:
                raise ApiError(400, f"{text} is not a project of the sidebar or the folder of a session.")
        sandbox_root = _cloud_sandbox_root()
        if raw and not literal_exists and sandbox_root is None:
            path = windows_path(text) or path
        try:
            resolved = path.resolve()
        except (OSError, ValueError):
            raise ApiError(400, f"{path} does not exist.")
        if sandbox_root is not None and (
            not (resolved == sandbox_root or sandbox_root in resolved.parents)
            or _is_cloud_reserved_folder(resolved, sandbox_root)
        ):
            raise ApiError(403, "That folder is outside your cloud workspace.")
        try:
            exists = resolved.exists()
        except (OSError, ValueError):
            exists = False
        if not exists:
            raise ApiError(400, f"{path} does not exist.")
        if not resolved.is_dir():
            raise ApiError(400, f"{path} is not a folder.")
        return resolved

    def location(self, data: dict[str, Any]) -> Path | None:
        """An explicit No project selection is different from omitting cwd (the server's launch folder)."""
        if data.get("no_project") in (True, "1") or ("project" in data and data["project"] is None):
            return None
        return self.folder(data.get("cwd"))

    def _hydrate_controller_env(self, ctrl: Controller) -> None:
        if not _cloud_mode():
            return
        try:
            link = cloud_tasks.lookup_project_env_link(ctrl.cwd)
            if not link or not link.get("environment_id"):
                return
            env_data = self.cloud_tasks.api.resolve_environment(str(link["environment_id"]))
            env_vars = env_data.get("env_vars") if isinstance(env_data.get("env_vars"), dict) else {}
            secret_vars = env_data.get("secrets") if isinstance(env_data.get("secrets"), dict) else {}
            merged, masked = cloud_tasks._build_env_and_masks(
                env_vars, secret_vars, bool(env_data.get("cache_enabled", True)),
            )
            if merged:
                ctrl.agent.extra_env.update(merged)
            if masked:
                ctrl.agent.masked_values = masked
        except Exception:  # noqa: BLE001
            pass

    def controller(self, sid: str) -> Controller:
        now = time.time()
        existing = None
        with self.lock:
            existing = self.controllers.get(sid)
            if existing is not None:
                self._controller_access[sid] = now
        if existing is not None:
            providers.prewarm_connection(existing.agent.cfg.get("api_base"))
            return existing
        with self.lock:
            if "/" in sid or "\\" in sid or sid in (".", ".."):
                raise ApiError(404, "No such session.")
            sid_lock = self._ctrl_locks.setdefault(sid, threading.Lock())
        with sid_lock:
            with self.lock:
                existing = self.controllers.get(sid)
                if existing is not None:
                    self._controller_access[sid] = now
                    return existing
            d = session.sessions_dir() / sid
            if not (d / "session.json").is_file():
                raise ApiError(404, "No such session.")
            ctrl = Controller(d, Path(session.info(d).get("cwd") or self.cwd))
            self._hydrate_controller_env(ctrl)
            with self.lock:
                self.controllers[sid] = ctrl
                self._controller_access[sid] = time.time()
        self.evict_idle_controllers(keep=sid)
        providers.prewarm_connection(ctrl.agent.cfg.get("api_base"))
        return ctrl

    def listed_sessions(self) -> list[dict[str, Any]]:
        found = self.catalog.sessions()
        self.catalog.index.warm(found)
        known = {s["id"] for s in found}
        with self.lock:                     # a first message being set up (snapshot, files) is not on disk yet
            starting = [c for c in self.controllers.values() if c.busy and c.dir.name not in known]
        for c in starting:
            s = session.info(c.dir)
            if s:
                found.append({**s, "asked": c.asked_at or s["asked"]})
        found.sort(key=lambda s: s["asked"], reverse=True)
        return found

    def projects(self, cwd: Path | None, limit: int = MAX_LISTED, every: Any = (),
                 found: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
        """The sidebar's projects, each a folder with its sessions: every folder an interactive session was started
        in and every folder added by hand, less the ones taken off the list. *cwd*, the folder being looked at, is
        always there. Folders with sessions come first, the one written to last at the top (a session that is working
        does not move it), then folders without a session yet. The first *limit* projects are listed, each with its
        first MAX_LISTED sessions, or all of them for a folder in *every* (the page asked for them); pinned sessions
        come first in their project, and archived ones are left out (search finds them)."""
        saved = session.load_settings().get("web_projects") or {}
        rows: dict[str, list[dict[str, Any]]] = {}
        found = self.listed_sessions() if found is None else found
        archived: dict[str, int] = {}
        for s in found:
            folder = session.project_path(s)
            if s.get("interactive") and folder:          # a worktree's conversations are listed under its project
                if s.get("archived"):
                    archived[folder] = archived.get(folder, 0) + 1
                    rows.setdefault(folder, [])
                    continue
                rows.setdefault(folder, []).append(s)
        for listed in rows.values():
            listed.sort(key=lambda r: not r.get("pinned"))         # stable: pinned first, each part newest first
        fresh = [p for p in dict.fromkeys(([str(cwd)] if cwd else []) + list(reversed(saved.get("added") or [])))
                 if p not in rows and (remotehost.is_remote(p) or Path(p).is_dir())]
        hidden = set(saved.get("hidden") or []) - {str(cwd)}
        every = set(every)
        shown = [p for p in list(rows) + fresh if p not in hidden]
        # Keep labels as short as possible, even when other projects need more parents to tell them apart.
        def _label_candidates(p: str) -> list[str]:
            if remotehost.is_remote(p):
                loc = remote.parse(p)
                parts = PurePosixPath(loc.path).parts
                if not parts:
                    return [p]
                return [f"{loc.host}:{PurePosixPath(*parts[i:]).as_posix()}" for i in range(len(parts) - 1, -1, -1)]
            parts = Path(p).parts
            if not parts:
                return [p]
            return [Path(*parts[i:]).as_posix() for i in range(len(parts) - 1, -1, -1)]

        candidates = {p: _label_candidates(p) for p in shown}
        suffix_counts = Counter(cand for cands in candidates.values() for cand in cands)
        names = {p: next((cand for cand in cands if suffix_counts[cand] == 1), p) for p, cands in candidates.items()}
        return [{"path": p, "name": names[p],
                 "missing": not remotehost.is_remote(p) and not Path(p).is_dir(),
                 "sessions": [self.row(s) for s in rows.get(p, [])[:None if p in every else MAX_LISTED]],
                 "count": len(rows.get(p, [])), "archived": archived.get(p, 0),
                 **({"ssh": True} if remotehost.is_remote(p) else {})}
                for p in shown[:max(limit, 1)]]

    @staticmethod
    def project_label(s):
        folder = session.project_path(s)
        if folder and remotehost.is_remote(folder):
            return f"{remote.parse(folder).host}:{Path(folder).name}"
        return Path(folder).name if folder else "No project"

    def row(self, s: dict[str, Any]) -> dict[str, Any]:
        """A session as the sidebar lists it."""
        c = self.controllers.get(s["id"])
        folder = session.project_path(s)
        project = self.project_label(s)
        is_remote_project = folder and remotehost.is_remote(folder)
        return {"id": s["id"], "title": s.get("title") or "", "updated": s["updated"], "asked": s["asked"],
                **session.copy_path_fields(s["path"]),
                "project": project,
                **({"ssh": True} if is_remote_project else {}),
                "branch": (s.get("worktree") or {}).get("branch") or "",
                "calls": s.get("turns", 0), "busy": bool(c and (c.busy or c.elsewhere)),
                "pinned": bool(s.get("pinned")), "archived": bool(s.get("archived"))}

    def flag(self, sid: str, name: str, on: bool) -> None:
        """Pin a session to the top of its project, or archive it out of the list (search still finds it). Kept in
        its session.json, as its title is."""
        c = self.controller(sid)
        path = c.dir / "session.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        if on:
            data[name] = True
        else:
            data.pop(name, None)
        if name == "archived" and on:
            data.pop("pinned", None)                         # an archived session is out of the list, pins too
        session._atomic_write_json(path, data)
        c.emit({"type": "flags", "state": c.state()})       # the other tabs

    def search(self, q: str, limit: int = 40, *, found=None) -> list[dict[str, Any]]:
        """The sessions whose name, project or conversation (the person's messages and the replies) has *q* in it,
        newest first, with the line it is in: the sidebar's search, which otherwise only sees the names it lists.
        Archived sessions are found too, and say so."""
        needle = q.strip().lower()
        if not needle:
            return []
        hits: list[dict[str, Any]] = []
        encoded = json.dumps(needle, ensure_ascii=False)[1:-1]
        excluded = self.catalog.index.excluded(encoded)
        for s in self.listed_sessions() if found is None else found:
            if not (s.get("interactive") and s.get("cwd")):
                continue
            title = s.get("title") or ""
            line = ""
            project = self.project_label(s)
            if needle not in title.lower() and needle not in project.lower():
                d = s["path"]
                path = d / "log/journal.jsonl"
                if d in excluded and chat_catalog.stamp(path) == excluded[d]:
                    continue
                try:
                    raw = path.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                # most sessions are passed over without parsing, so q is looked for as Agent.journal() writes it
                # (JSON with ensure_ascii=False: `"` and `\` escaped, other text as it is)
                if encoded not in raw.lower():
                    continue
                said = (e.get("text") or "" for e in export.timeline(d) if e["kind"] in ("user", "assistant"))
                line = next((ln.strip() for text in said for ln in text.splitlines() if needle in ln.lower()), "")
                if not line:
                    continue                                    # only in commands or their output
                at = line.lower().index(needle)
                line = ("…" if at > 40 else "") + line[max(0, at - 40):at + 80]
            hits.append({**self.row(s), "line": line})
            if len(hits) >= limit:
                break
        return hits

    def list_project(self, raw: Any, listed: bool, *, is_remote: bool = False) -> str:
        """Put a folder on the sidebar's list of projects, or take it off. Its sessions are not touched.
        Adding a canonical remote location (from POST /api/projects with ssh, *is_remote=True*) does not go through
        folder()'s acceptance check: it was probed just before."""
        if listed and raw and is_remote:
            path = str(raw)
        else:
            path = str(self.folder(raw)) if listed else str(raw or "")
        if not path:
            raise ApiError(400, "Which folder?")
        saved = session.load_settings().get("web_projects") or {}
        added = [p for p in saved.get("added") or [] if p != path]
        hidden = [p for p in saved.get("hidden") or [] if p != path]
        session.save_setting("web_projects", {"added": added + [path] if listed else added,
                                              "hidden": hidden if listed else hidden + [path]})
        return path

    def projects_base_dir(self) -> Path:
        projects_root = _cloud_projects_root()
        if projects_root is not None:
            projects_root.mkdir(parents=True, exist_ok=True)
            return projects_root
        if self.cwd and self.cwd.is_dir():
            return self.cwd.resolve()
        fallback = (Path.home() / "Projects").resolve()
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback

    def create_project_folder(self, name: Any) -> dict[str, Any]:
        raw_name = str(name or "").strip()
        if not raw_name:
            raise ApiError(400, "Укажите название проекта.")
        base = self.projects_base_dir()
        safe = _safe_project_name(raw_name)
        target = (base / safe).resolve()
        if base.resolve() not in target.parents:
            raise ApiError(400, "Недопустимое имя папки проекта.")
        target.mkdir(parents=True, exist_ok=True)
        session.set_trust(target, True)
        listed = self.list_project(str(target), True)
        return {"path": listed, "name": target.name}

    def upload_project_files(self, name: Any, files: Any) -> dict[str, Any]:
        if not isinstance(files, list) or not files:
            raise ApiError(400, "Выберите хотя бы один файл для загрузки.")
        if len(files) > UPLOAD_MAX_FILES:
            raise ApiError(400, f"Можно загрузить не более {UPLOAD_MAX_FILES} файлов за один раз.")

        # Normalize relative paths and detect an optional shared top-level folder prefix (from webkitdirectory).
        entries: list[tuple[list[str], bytes]] = []
        total_bytes = 0
        for item in files:
            if not isinstance(item, dict):
                continue
            raw_rel = str(item.get("path") or item.get("name") or "").replace("\\", "/").strip("/")
            parts = [p for p in raw_rel.split("/") if p and p != "."]
            if not parts or any(p == ".." or "\x00" in p for p in parts):
                raise ApiError(400, f"Недопустимый путь файла: {raw_rel!r}")
            try:
                raw_bytes = base64.b64decode(str(item.get("data") or ""), validate=True)
            except (binascii.Error, ValueError, AttributeError):
                raise ApiError(400, f"Не удалось прочитать файл {raw_rel}.") from None
            total_bytes += len(raw_bytes)
            if total_bytes > UPLOAD_MAX_BYTES:
                raise ApiError(413, "Суммарный размер загружаемых файлов превышает 48 МБ.")
            entries.append((parts, raw_bytes))

        if not entries:
            raise ApiError(400, "Нет корректных файлов для загрузки.")

        # If all entries share a common folder root (e.g. my-app/src/index.ts), use it as project name and strip prefix.
        shared_root = None
        if all(len(parts) >= 2 for parts, _ in entries):
            first_heads = {parts[0] for parts, _ in entries}
            if len(first_heads) == 1:
                shared_root = next(iter(first_heads))

        project_label = str(name or "").strip() or shared_root or "uploaded-project"
        base = self.projects_base_dir()
        target = _unique_project_dir(base, project_label, allow_existing_empty=True)
        target.mkdir(parents=True, exist_ok=True)
        target_resolved = target.resolve()

        written = 0
        try:
            for parts, raw_bytes in entries:
                rel_parts = parts[1:] if shared_root else parts
                dest = (target_resolved / Path(*rel_parts)).resolve()
                if target_resolved not in dest.parents:
                    raise ApiError(400, "Путь файла выходит за пределы папки проекта.")
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(raw_bytes)
                written += 1
        except Exception:
            shutil.rmtree(target_resolved, ignore_errors=True)
            raise

        session.set_trust(target_resolved, True)
        listed = self.list_project(str(target_resolved), True)
        return {"path": listed, "name": target_resolved.name, "files": written}

    def clone_project_repo(
        self,
        url: Any,
        *,
        provider: Any = "gitlab",
        token: Any = "",
        username: Any = "",
        branch: Any = "",
        name: Any = "",
        connection_id: Any = "",
    ) -> dict[str, Any]:
        clean_provider = str(provider or "gitlab").strip().lower() or "gitlab"
        clean_token = str(token or "").strip()
        clean_user = str(username or "").strip()
        clean_conn_id = str(connection_id or "").strip()
        conn_host = ""
        resolved_conn = False
        if clean_conn_id and not clean_token:
            try:
                resolved = self.cloud_tasks.api.resolve_connection_token(clean_conn_id)
                clean_token = str(resolved.get("git_token") or "").strip()
                clean_user = clean_user or str(resolved.get("git_username") or "").strip()
                if resolved.get("provider"):
                    clean_provider = str(resolved["provider"]).strip().lower()
                conn_host = str(resolved.get("host") or "").strip()
                resolved_conn = True
            except Exception as exc:  # noqa: BLE001
                raise ApiError(401, f"Не удалось получить токен Git-подключения: {exc}") from None

        clean_url, default_repo_name = _validate_git_clone_url(url, clean_provider, default_host=conn_host)
        if resolved_conn and clean_token:
            if conn_host:
                exp_host, exp_port = _normalize_git_host(conn_host)
            elif clean_provider == "github":
                exp_host, exp_port = "github.com", None
            else:
                raise ApiError(400, "У выбранного Git-подключения не задан разрешённый хост.")
            parsed_target = urllib.parse.urlsplit(clean_url)
            url_host = (parsed_target.hostname or "").strip().lower().rstrip(".")
            url_port = parsed_target.port
            if url_host != exp_host or (url_port or 443) != (exp_port or 443):
                raise ApiError(
                    400,
                    f"Адрес репозитория ({url_host}) не совпадает с хостом выбранного Git-подключения ({exp_host}).",
                )
        clean_branch = str(branch or "").strip()
        if clean_branch and (not BRANCH_RE.fullmatch(clean_branch) or ".." in clean_branch):
            raise ApiError(400, "Недопустимое имя ветки Git.")
        clean_user = clean_user or (
            "x-access-token" if clean_provider == "github" else "oauth2"
        )

        base = self.projects_base_dir()
        target = _unique_project_dir(base, str(name or "").strip() or default_repo_name)
        cmd = ["git", "-c", "protocol.allow=never", "-c", "protocol.https.allow=always", "clone", "--depth", "1"]
        if clean_branch:
            cmd += ["--branch", clean_branch]
        cmd += ["--", clean_url, str(target)]

        env = {
            "PATH": os.environ.get("PATH") or "/usr/local/bin:/usr/bin:/bin",
            "HOME": os.environ.get("HOME") or str(Path.home()),
            "LANG": "C.UTF-8",
            "GIT_TERMINAL_PROMPT": "0",
        }
        askpass_path: Path | None = None
        try:
            if clean_token:
                # Pass credentials exclusively via a short-lived GIT_ASKPASS script so the token never
                # enters command-line argv or `.git/config` on disk.
                fd, tmp_name = tempfile.mkstemp(prefix="umivo-git-askpass-", suffix=".sh")
                askpass_path = Path(tmp_name)
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(
                        "#!/bin/sh\n"
                        "case \"$1\" in\n"
                        "  *Username*|*username*) printf '%s\\n' \"$UMIVO_GIT_USER\" ;;\n"
                        "  *) printf '%s\\n' \"$UMIVO_GIT_TOKEN\" ;;\n"
                        "esac\n"
                    )
                os.chmod(askpass_path, 0o700)
                env["GIT_ASKPASS"] = str(askpass_path)
                env["UMIVO_GIT_USER"] = clean_user
                env["UMIVO_GIT_TOKEN"] = clean_token

            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                env=env,
                timeout=CLONE_TIMEOUT_S,
            )
        except subprocess.TimeoutExpired:
            shutil.rmtree(target, ignore_errors=True)
            raise ApiError(504, "Клонирование репозитория заняло слишком много времени (>90с).") from None
        except FileNotFoundError:
            raise ApiError(500, "Git не установлен в этой среде.") from None
        finally:
            if askpass_path is not None:
                try:
                    askpass_path.unlink(missing_ok=True)
                except OSError:
                    pass

        if proc.returncode != 0:
            shutil.rmtree(target, ignore_errors=True)
            err = (proc.stderr or proc.stdout or "git clone failed").strip()
            if clean_token:
                err = err.replace(clean_token, "***")
            lower = err.lower()
            if "authentication failed" in lower or "could not read username" in lower or "access denied" in lower or "403" in lower or "401" in lower:
                raise ApiError(401, "Не удалось авторизоваться в репозитории. Укажите действующий Personal Access Token (PAT).")
            if "not found" in lower or "404" in lower:
                raise ApiError(404, "Репозиторий или ветка не найдены. Проверьте URL и права доступа токена.")
            first_line = next((ln.strip() for ln in err.splitlines() if ln.strip()), "Ошибка клонирования Git.")
            raise ApiError(400, f"Не удалось клонировать репозиторий: {first_line[:220]}")

        session.set_trust(target, True)
        if clean_conn_id:
            parsed_repo = urllib.parse.urlsplit(clean_url)
            repo_full = parsed_repo.path.strip("/").removesuffix(".git")
            cloud_tasks.save_project_env_link(
                target,
                {
                    "connection_id": clean_conn_id,
                    "provider": clean_provider,
                    "host": conn_host or (parsed_repo.hostname or ""),
                    "repo_full_name": repo_full,
                    "repo_url": clean_url,
                    "default_branch": clean_branch or "main",
                },
            )
        listed = self.list_project(str(target), True)
        return {"path": listed, "name": target.name, "remote": clean_url}

    def found_projects(self, q: str, cwd: Path | None, *, found=None) -> list[dict[str, Any]]:
        """The sidebar's projects whose folder name has *q* in it, for the search to offer them."""
        needle = q.strip().lower()
        if not needle:
            return []
        return [{"path": p["path"], "name": p["name"], "count": p["count"]}
                for p in self.projects(cwd, limit=10**6, found=found) if needle in p["name"].lower() and not p["missing"]][:10]

    def overview(self, cwd: Path | None, limit: int = MAX_LISTED, every: Any = ()) -> dict[str, Any]:
        found = self.listed_sessions()
        projects = self.projects(cwd, limit=10**6, every=every, found=found)
        listed = {p["path"] for p in projects}           # a project taken off the sidebar takes its pins with it
        loose = [s for s in found if s.get("interactive") and session.project_path(s) is None]
        archived = sum(bool(s.get("archived")) for s in loose)
        loose = sorted((s for s in loose if not s.get("archived")), key=lambda r: not r.get("pinned"))
        no_project = {"path": None, "name": "No project", "missing": False,
                      "sessions": [self.row(s) for s in loose[:None if None in every else MAX_LISTED]],
                      "count": len(loose), "archived": archived}
        # every pinned conversation, from any project or none, also above both lists: newest first, as found is
        pinned = [self.row(s) for s in found if s.get("interactive") and s.get("pinned") and not s.get("archived")
                  and (session.project_path(s) is None or session.project_path(s) in listed)]
        total, projects = len(projects), projects[:max(limit, 1)]
        rows = next((p["sessions"] for p in projects if p["path"] == str(cwd)), []) if cwd else no_project["sessions"]
        settings = session.load_settings()
        fresh = session.new_config(cwd or self.cwd, interactive=True)
        ui.warm_models(fresh)
        providers.prewarm_connection(fresh.get("api_base"))
        cached_models = ui.cached_models_reply(fresh)
        sandbox_root = _cloud_projects_root()
        with session.reuse_git_root():
            cwd_trust = session.trust(cwd) if cwd else None
            cwd_project = session.project_key(cwd) if cwd else None
            cwd_is_git = bool(cwd and session.git_root(cwd) is not None)
        out = {"version": __version__, "message_modes": ["steer", "queue"],
               "cloud": _cloud_mode(),
               "sandbox_root": str(sandbox_root) if sandbox_root else None,
               "cwd": str(cwd) if cwd else None, "no_project": no_project,
               "home": str(Path.home()), "sessions": rows,
               "image_max_bytes": attachments.budget(fresh),
               "model": fresh.get("model"), "reasoning_effort": fresh.get("reasoning_effort"),
               "models_scope": ui.models_scope(fresh), "service": ui.service_text(fresh),
               "connection": fresh.get("connection_id") or "current",
               # An open conversation can still use a different connection from the new-session default.
               "connection_names": {cid: profile["name"] for cid, profile in settings.get("connections", {}).items()
                                    if isinstance(profile, dict) and isinstance(profile.get("name"), str)},
               "projects": projects, "projects_total": total, "listed": MAX_LISTED, "pinned": pinned,
               "trust": cwd_trust, "project": cwd_project,
               "efforts": session.model_efforts(fresh), "default_efforts": list(ui.EFFORTS),
               "theme": settings.get("web_theme") or "dark",
               "title_prefix": title_prefix(settings.get("web_title_prefix")) or "",
               "permission_mode": settings.get("permission_mode") or "turbo",
               "permission_from_settings": bool(settings.get("permission_mode")),
               "plan_mode": settings.get("plan_mode") is True,
               # not set, the page shows thoughts as text (the terminal, short of room, shows their titles); the
               # work of a turn is folded into one line either way
               "show_thinking": settings.get("show_thinking") or "full",
               "ready": self.ready(settings), "git": cwd_is_git}
        if cached_models:
            out["cached_models"] = cached_models["models"]
            out["cached_model_efforts"] = cached_models["efforts"]
            if cached_models.get("badges"):
                out["cached_model_badges"] = cached_models["badges"]
            if cached_models.get("default_model"):
                out["default_model"] = cached_models["default_model"]
        return out

    def ready(self, settings: dict[str, Any]) -> bool:
        """Whether a new session would have something to sign its requests with."""
        cfg = {k: settings.get(k) for k in ("provider", "api_base", "api_key_env", "auth")}
        if settings.get("gateway"):
            return True
        if settings.get("active_connection"):
            from umivo import connections
            return connections.credential(settings)["ready"]
        return session.credentials_problem({k: v for k, v in cfg.items() if v is not None}) is None

    def credentials(self) -> list[dict[str, Any]]:
        """Every credential Umivo could use; never the credentials themselves."""
        store = auth.Store()
        acct = store.active() or {}
        signed_in = bool(acct.get("refresh_token"))
        rows = [{"id": "chatgpt", "label": "ChatGPT", "present": signed_in, "source": "sign-in" if signed_in else "",
                 "detail": str(acct.get("email") or acct.get("plan") or "") if signed_in else "", "primary": True}]
        rows[0]["name"] = "ChatGPT"
        from umivo.runtime import copilot
        ready = copilot.ready()
        rows.append({"id": "copilot", "name": "GitHub Copilot", "label": "GitHub Copilot",
                     "present": ready, "source": "sign-in" if ready else "",
                     "detail": copilot.cached_status().get("login", ""), "provider": providers.COPILOT,
                     "primary": True})
        saved = store.api_keys()
        from umivo import umivo_cloud as _umivo
        umivo_profile = _umivo.load_profile()
        for name, (label, prov, env) in KEYS.items():
            source = "environment" if os.environ.get(env) else "saved" if saved.get(env) else ""
            detail = env
            if name == "umivo" and source:
                if source == "saved" and umivo_profile:
                    source = "sign-in"
                detail = _umivo.profile_label(umivo_profile) or env
            rows.append({"id": name, "label": label, "name": session.SERVICES[name]["label"], "present": bool(source),
                         "source": source, "detail": detail, "provider": prov,
                         "primary": name in ("openai", "anthropic")})
        google = auth.google_problem() is None                  # Vertex AI: the Google Cloud sign-in, no key
        for name, spec in session.SERVICES.items():
            if spec.get("auth") == "google":
                rows.append({"id": name, "label": spec["label"], "name": spec["label"], "present": google,
                             "source": "sign-in" if google else "", "detail": "Google Cloud sign-in",
                             "provider": spec["provider"], "primary": False})
        return rows

    @staticmethod
    def current_service(s: dict[str, Any]) -> str | None:
        """Which row of credentials() new sessions use: None for a gateway or an endpoint of the person's own."""
        if s.get("gateway"):
            return None
        name = str(s.get("provider") or providers.RESPONSES)
        try:
            own = providers.get(name).api_base.rstrip("/")
        except Exception:                       # a provider this version does not know: not one of the rows
            return None
        base = str(s.get("api_base") or own).rstrip("/")
        if name == providers.COPILOT:
            return "copilot"
        if name == providers.RESPONSES and base == own:
            return "chatgpt" if plan_signs(s) else "openai"
        return session.service_of(name, base)

    def settings(self, cwd: Path | None) -> dict[str, Any]:
        """What the settings panel shows: credentials, the defaults of new sessions, MCP servers, skills."""
        from umivo import connections
        s = session.load_settings()
        user = session.user_file()
        with session.reuse_git_root():
            skills = session.skills(cwd or auth.home(), project=cwd is not None and session.trust(cwd) is True)
        personal_dirs = session.skill_dirs(cwd or auth.home(), project=False)
        managed = auth.home().absolute() / "skills"
        sources = {d: ("umivo" if d == managed else "shared") for d in personal_dirs}
        for skill in skills:
            skill["source"] = sources.get(Path(skill["path"]).parent.parent, "project")
        return {"credentials": self.credentials(),
                "signin": {k: self.signin.get(k) for k in ("url", "error", "done", "code", "service",
                                                           "mode", "phone", "bot")},
                "provider": s.get("provider") or providers.RESPONSES,
                "model": session.new_config(cwd or self.cwd, interactive=True).get("model"),
                "current": self.current_service(s),
                "gateway": bool(s.get("gateway")), "api_base": s.get("api_base"),
                "connection_name": (s.get("connections", {}).get(s.get("active_connection")) or {}).get("name"),
                "connection_credential": connections.credential(s),
                "values": {k: title_prefix(s.get(k)) if k == "web_title_prefix" else s.get(k) for k in SETTINGS},
                "mcp": [self._mcp_row(n, spec) for n, spec in mcp.servers(s).items()],
                "skills": skills,
                "instructions": str(user) if user else None, "home": str(auth.home()), "version": __version__,
                "paths": {"config": str(session.settings_path()), "sessions": str(session.sessions_dir())}}

    def _mcp_row(self, name: str, spec: dict[str, Any]) -> dict[str, Any]:
        from umivo import mcp_oauth
        url = str(spec.get("url") or "")
        has_auth = any(str(k).lower() == "authorization" for k in (spec.get("headers") or {}))
        oauth = bool(url and not has_auth)
        return {"name": name, "target": mcp.describe(spec), "kind": "url" if url else "command",
                "oauth": oauth, "signed_in": bool(oauth and mcp_oauth.entry(name, url))}

    def notify_mcp_changed(self) -> None:
        """Refresh MCP context and sandbox bridges on all open controllers after add/remove/login/logout."""
        names = list(mcp.servers(session.load_settings()))
        with self.lock:
            controllers = list(self.controllers.values())
        for ctl in controllers:
            try:
                ctl.notify_mcp_changed(names)
            except Exception:  # noqa: BLE001
                pass

    def start_mcp_signin(self, name: str) -> dict[str, Any]:
        from umivo import mcp_oauth
        if _cloud_mode():
            raise ApiError(400, "Browser loopback OAuth sign-in is not available in cloud web sessions. "
                           "Configure an Authorization header in Settings → MCP or use Umivo Desktop.")
        spec = mcp.servers(session.load_settings()).get(name)
        if spec is None:
            raise ApiError(404, "No such MCP server.")
        url = str(spec.get("url") or "")
        if not url:
            raise ApiError(400, f"{name} is a local command server and does not use OAuth.")
        if any(str(k).lower() == "authorization" for k in (spec.get("headers") or {})):
            raise ApiError(400, f"{name} already uses an Authorization header.")
        with self._signin_lock:
            prev = self.mcp_signins.get(name)
            if prev and not prev.get("done") and not prev.get("error") and prev.get("url"):
                return {**prev, "signed_in": bool(mcp_oauth.entry(name, url))}
            state: dict[str, Any] = {"server": name, "url": None, "done": False, "error": None}
            self.mcp_signins[name] = state
        ready = threading.Event()

        def on_url(link: str) -> None:
            state["url"] = link
            ready.set()

        def run() -> None:
            try:
                mcp.forget_http_cache(name)
                mcp_oauth.login(name, spec, open_browser=False, say=lambda _: None, on_url=on_url)
                state["done"] = True
                self.notify_mcp_changed()
            except Exception as exc:  # noqa: BLE001
                state["error"] = str(exc) or exc.__class__.__name__
            finally:
                ready.set()

        threading.Thread(target=run, name=f"umivo-mcp-signin-{name}", daemon=True).start()
        ready.wait(15)
        return {**state, "signed_in": bool(mcp_oauth.entry(name, url))}

    def mcp_signin_status(self, name: str) -> dict[str, Any]:
        from umivo import mcp_oauth
        spec = mcp.servers(session.load_settings()).get(name)
        url = str((spec or {}).get("url") or "")
        state = self.mcp_signins.get(name) or {"server": name, "url": None, "done": False, "error": None}
        return {**state, "signed_in": bool(url and mcp_oauth.entry(name, url))}

    def save_key(self, service: str, key: str, make_default: bool = False) -> None:
        """An API key typed into the page: kept in auth.json like `umivo login <service>` keeps it. The only
        credential there is (or when *make_default* is set) becomes what new sessions use."""
        if service not in KEYS or not key.strip():
            raise ApiError(400, "No key was given.")
        _, provider, env = KEYS[service]
        store = auth.Store()
        from umivo.runtime import copilot
        others = store.has_login() or copilot.ready() or any(providers.api_key(v[2]) for v in KEYS.values())
        preset = self.preset(service) if make_default or not others else None
        store.set_api_key(env, key.strip())
        if service == "umivo":
            from umivo import limits as _limits, umivo_cloud as _umivo
            try:
                status_data = _umivo.fetch_status(key.strip())
                models = _umivo.filter_chat_models(status_data.get("models"))
                if make_default or not others:
                    _umivo.activate_connection(
                        gateway_url=status_data.get("gateway_url"),
                        models=models or None,
                        default_model=_umivo.pick_default_model(
                            models,
                            preferred=_umivo.status_default_model(status_data),
                        ),
                    )
                    preset = None
            except _umivo.UmivoError:
                pass
            _limits.clear_cache("umivo")
        ui.invalidate_models_cache()
        if preset is not None:
            session.set_default_provider(provider, preset)

    def use_service(self, service: str) -> None:
        """Make an already-configured built-in service (or chatgpt) the default for new sessions."""
        if service == "copilot":
            session.set_default_provider(providers.COPILOT)
            return
        if service == "chatgpt":
            session.set_default_provider(providers.RESPONSES, self.preset(service))
            return
        if service not in KEYS:
            raise ApiError(400, f"Unknown service {service!r}.")
        session.set_default_provider(KEYS[service][1], self.preset(service))

    @staticmethod
    def preset(service: str) -> dict[str, Any]:
        """The settings that pick *service* out of the others on its provider. The sign-in and an OpenAI key share
        one provider, and auth says which of the two signs (without it the sign-in always would)."""
        if service == "chatgpt":
            return {"auth": "auto"}
        if service == "openai":
            return {"auth": "api_key"}
        try:
            return session.service_settings(service)
        except ValueError as exc:            # an Azure resource's name: asked for where a connection is added
            raise ApiError(400, f"{exc} Add it in Settings → Models.") from None

    def sign_out(self, service: str) -> None:
        store = auth.Store()
        if service == "umivo":
            from umivo import umivo_cloud as _umivo
            _umivo.logout()
            ui.invalidate_models_cache()
            return
        if service in KEYS:
            store.set_api_key(KEYS[service][2], None)
        elif service == "copilot":
            from umivo.runtime import copilot
            try:
                copilot.invoke("logout")
            except copilot.CopilotError as exc:
                raise ApiError(400, str(exc)) from None
        elif service == "chatgpt":
            auth.logout(store)
        else:
            raise ApiError(400, "There is no such credential.")
        ui.invalidate_models_cache()

    def sign_in_copilot(self, allow_plaintext: bool = False) -> dict[str, Any]:
        from umivo.runtime import copilot
        if not copilot.available():
            raise ApiError(400, copilot.INSTALL)
        if not allow_plaintext:
            # Nothing is started: the page asks first, so that no device code is issued for a sign-in that the
            # runtime, its keychain turned off, could then only keep in a file the person never agreed to.
            return {"service": "copilot", "consent": str(copilot.storage()), "url": None, "code": None,
                    "error": None, "done": False}
        state: dict[str, Any] = {"url": None, "code": None, "error": None, "done": False, "service": "copilot"}
        ready = threading.Event()

        def notify(message: dict) -> None:
            if message.get("login"):
                state.update(message["login"])
                ready.set()

        def run() -> None:
            try:
                result = copilot.invoke("login", notify=notify, timeout=600, data={"allow_plaintext": True})
                if not result.get("authenticated"):
                    raise copilot.CopilotError("GitHub Copilot sign-in was not completed.")
                state["done"] = True
            except copilot.CopilotError as exc:
                state["error"] = str(exc)
            except Exception:
                state["error"] = "Could not sign in with GitHub Copilot. Check the SDK installation and network."
            finally:
                ready.set()
        with self._signin_lock:
            if self.signin.get("service") == "copilot" and not (self.signin.get("done") or self.signin.get("error")):
                return dict(self.signin)
            self.signin = state
        threading.Thread(target=run, name="umivo-copilot-signin", daemon=True).start()
        ready.wait(1)
        return dict(state)

    def sign_in(self) -> dict[str, Any]:
        """Start the ChatGPT sign-in: the browser part happens at the address returned, and settings() says when
        it is done."""
        state: dict[str, Any] = {"url": None, "error": None, "done": False}
        ready = threading.Event()

        def opened(url: str) -> None:
            state["url"] = url
            ready.set()

        def run() -> None:
            try:
                auth.login(auth.Store(), open_browser=opened, notify=lambda text: None)
                state["done"] = True
            except Exception as exc:  # noqa: BLE001  (AuthError, a port in use, no network: all are told to the person)
                state["error"] = str(exc) or exc.__class__.__name__
            ready.set()

        self.signin = state
        threading.Thread(target=run, name="umivo-signin", daemon=True).start()
        ready.wait(20)
        return {k: state.get(k) for k in ("url", "error", "done", "code", "service", "mode", "phone", "bot")}

    def _cancel_umivo_signin(self) -> None:
        prev = getattr(self, "_umivo_cancel", None)
        if prev is not None:
            prev.set()

    def sign_in_umivo_google(self) -> dict[str, Any]:
        """Start Umivo Google OAuth PKCE flow; callback completes and activates the Umivo connection."""
        from umivo import umivo_cloud as _umivo
        self._cancel_umivo_signin()
        cancel = threading.Event()
        self._umivo_cancel = cancel
        state: dict[str, Any] = {"url": None, "error": None, "done": False, "service": "umivo", "mode": "google"}
        ready = threading.Event()

        def opened(url: str) -> None:
            state["url"] = url
            ready.set()

        def run() -> None:
            try:
                _umivo.login_google(open_browser=opened, port=0, cancel=cancel, activate=True)
                state["done"] = True
            except Exception as exc:  # noqa: BLE001
                state["error"] = str(exc) or exc.__class__.__name__
            finally:
                ready.set()

        self.signin = state
        threading.Thread(target=run, name="umivo-umivo-google-signin", daemon=True).start()
        ready.wait(10)
        return {k: state.get(k) for k in ("url", "error", "done", "code", "service", "mode", "phone", "bot")}

    def sign_in_umivo_phone(self, phone: str) -> dict[str, Any]:
        """Start Umivo Telegram phone-bot (@umivoai) login and listen on SSE in the background."""
        from umivo import umivo_cloud as _umivo
        self._cancel_umivo_signin()
        try:
            started = _umivo.start_phone(phone)
        except _umivo.UmivoError as exc:
            raise ApiError(400, str(exc)) from None
        cancel = threading.Event()
        self._umivo_cancel = cancel
        state: dict[str, Any] = {
            "url": started.get("bot_deep_link"),
            "bot": started.get("bot_username") or "umivoai",
            "phone": started.get("phone_display") or phone,
            "error": None,
            "done": False,
            "service": "umivo",
            "mode": "phone",
        }
        challenge_id = str(started["challenge_id"])

        def run() -> None:
            try:
                exchange_code = _umivo.wait_phone_exchange(challenge_id, cancel=cancel)
                _umivo.complete_phone(exchange_code, activate=True)
                state["done"] = True
            except Exception as exc:  # noqa: BLE001
                state["error"] = str(exc) or exc.__class__.__name__

        self.signin = state
        threading.Thread(target=run, name="umivo-umivo-phone-signin", daemon=True).start()
        return {k: state.get(k) for k in ("url", "error", "done", "code", "service", "mode", "phone", "bot")}

    def remove(self, sid: str) -> None:
        """Take a session out of the list. Its directory is moved to trash/ under Umivo's home, not deleted."""
        c = self.controller(sid)
        owned = [t for t in list(self.workbench.terminals.values()) if t.owner == sid]
        if any(t.process.poll() is None for t in owned):
            raise ApiError(409, "Close this conversation's integrated terminals before deleting it.")
        with c.lock:
            if c.busy:
                raise ControlError("This waits until the model is done.")
            if c.locked_elsewhere():
                raise ApiError(409, "This session is working in another process. Stop it before deleting it.")
            c.closed = True
        for terminal in owned:
            self.workbench.terminals.pop(terminal.id, None)
        c.emit({"type": "deleted"})                     # a page open on it elsewhere moves on, and says why
        with self.lock:
            self.controllers.pop(sid, None)
            self._controller_access.pop(sid, None)
        c.close()
        session._move_to_trash(c.dir)

    def files(self, cwd: Path, q: str) -> list[str]:
        """Paths in *cwd* that match what was typed after an @, best first: git's own list where there is one.
        A remote folder is listed over ssh (git ls-files, else find), cached for a few seconds per location."""
        if remotehost.is_remote(cwd):
            return self._remote_files(cwd, q)
        names = session.git_file_names(cwd, timeout=10)
        if names is None:
            names = []
            for root, dirs, found in os.walk(cwd):
                dirs[:] = [d for d in dirs if not d.startswith(".") and d not in ("node_modules", "__pycache__")]
                names += [os.path.relpath(os.path.join(root, f), cwd).replace(os.sep, "/") for f in found]
                if len(names) > FILES_MAX:
                    break
        q = q.lower()
        hits = [n for n in names[:FILES_MAX] if q in n.lower()]
        hits.sort(key=lambda n: (q not in os.path.basename(n).lower(), not os.path.basename(n).lower().startswith(q),
                                 len(n)))
        return hits[:30]

    def _remote_files(self, cwd: Path, q: str) -> list[str]:
        loc = remote.parse(str(cwd))
        key = str(cwd)
        with self.lock:
            lock = self._files_locks.setdefault(key, threading.Lock())
        with lock:
            with self.lock:
                cached = self._files_cache.get(key)
            if cached and time.time() - cached[0] < 5:
                names = cached[1]
            else:
                try:
                    names = remotehost.list_files(loc.host, loc.path)[:FILES_MAX]
                except remote.RemoteError:
                    names = []
                with self.lock:
                    _cache_paths(self._files_cache, key, names, 5)
        q = q.lower()
        hits = [n for n in names[:FILES_MAX] if q in n.lower()]
        hits.sort(key=lambda n: (q not in os.path.basename(n).lower(), not os.path.basename(n).lower().startswith(q),
                                 len(n)))
        return hits[:30]

    def commands(self, cwd: Path | None, c: Controller | None) -> list[dict[str, str]]:
        """The slash commands that are messages (usercommands.py), for the page's `/` menu: the project's own only
        where the session (or, before there is one, the folder) is trusted, as for its skills."""
        project = (c.agent.cfg.get("project_instructions", True) is not False if c
                   else cwd is not None and session.trust(cwd) is True)
        return [{k: cmd[k] for k in ("name", "description", "kind")}
                for cmd in usercommands.available(c.cwd if c else cwd or auth.home(), project, PAGE_COMMANDS)]

    def expand(self, c: Controller, text: str) -> str:
        """A message that starts with the name of a command (`/review this`): the text it stands for. Anything else
        is sent as it was written."""
        if not text.lstrip().startswith("/"):
            return text
        project = c.agent.cfg.get("project_instructions", True) is not False
        return usercommands.expand(c.cwd, text, project, PAGE_COMMANDS) or text

    def pictures(self, c: Controller, names: Any) -> list[tuple[str, bytes]]:
        """Images kept with the session, by name, to send again (a message tried again or edited)."""
        found = []
        for name in names if isinstance(names, list) else []:
            path = c.dir / "images" / str(name)
            if not PICTURE.fullmatch(str(name)) or not path.is_file():
                raise ApiError(404, "An image of that message is no longer there.")
            found.append((str(name), path.read_bytes()))
        return found

    def create(self, cwd: Path | None, worktree: Any = None) -> Controller:
        """A new session in *cwd*, started as the terminal interface starts one: whether the folder's AGENTS.md and
        skills are loaded follows whether it is trusted, and a folder nobody has decided about is asked about first
        (code "needs_trust"). A remote location is probed again here, so the session's values are fresh."""
        if self.workbench.config_problem():
            raise ApiError(409, "Fix the invalid configuration in Service health before starting a conversation.")
        with session.reuse_git_root():
            if cwd is not None and remotehost.is_remote(cwd):
                if worktree:
                    raise ApiError(409, "New worktrees are not available in SSH workspaces yet.")
                if session.trust(cwd) is None:
                    raise ApiError(409, "Do you trust the files in this folder?", "needs_trust",
                                   project=session.project_key(cwd))
                loc = remote.parse(str(cwd))
                try:
                    probe = remotehost.probe(loc.host, loc.path)
                except remote.RemoteError as exc:
                    raise ApiError(400, str(exc)) from None
                cwd = Path(remotehost.canonical(loc.host, probe["path"]))
                d = session.create(cwd, interactive=True, web=True, remote=probe)
            elif cwd is not None and session.trust(cwd) is None:
                raise ApiError(409, "Do you trust the files in this folder?", "needs_trust",
                               project=session.project_key(cwd))
            elif worktree and cwd is not None:              # a branch and folder of its own, then the session in it
                if not isinstance(worktree, dict):
                    raise ApiError(400, "Invalid worktree.")
                from umivo import gitflow
                base = str(worktree.get("base") or "")
                target = gitflow.new_worktree(cwd, worktree.get("branch"), base)
                d = session.create(target, interactive=True, web=True,
                                   worktree={"project": cwd, "branch": worktree["branch"], "base": base})
            else:
                d = session.create(cwd, interactive=True, web=True)
            if str(cwd) in ((session.load_settings().get("web_projects") or {}).get("hidden") or []):
                self.list_project(cwd, True, is_remote=remotehost.is_remote(cwd))  # worked in again: back on the sidebar
            # A concurrent open may already have found the new session on disk.
            # Share its per-session lock and publish only a fully initialized controller.
            return self.controller(d.name)


def _decode_message_images(hub: Hub, c: Controller, data: dict[str, Any]) -> list[tuple[str, bytes]]:
    images: list[tuple[str, bytes]] = []
    limit = attachments.budget(c.agent.cfg)
    for img in data.get("images") or []:
        try:
            raw = base64.b64decode(str(img.get("data") or ""), validate=True)
        except (binascii.Error, ValueError, AttributeError):
            raise ApiError(400, "An image could not be read.") from None
        if len(raw) > limit:
            try:
                raw = attachments.prepare(raw, limit)
            except ValueError as exc:
                raise ApiError(400, str(exc)) from exc
        images.append((str(img.get("name") or "image"), raw))
    images += hub.pictures(c, data.get("pictures"))       # kept with the session: sent once more
    return images


def unexpected(exc: Exception) -> dict[str, Any]:
    """A failure nobody planned for, said as one: what to do first, and the technical detail kept apart for a bug
    report rather than shown as the message."""
    return {"error": "Something went wrong in Umivo's local service. Try again; if it happens again, Service "
                     "health in Settings has diagnostics to copy.",
            "detail": f"{exc.__class__.__name__}: {exc}"[:2000], "code": "error"}


class Handler(BaseHTTPRequestHandler):
    server_version = "umivo"
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True
    hub: Hub

    def log_message(self, *args: Any) -> None:     # the terminal that started the server stays quiet
        pass

    # ---- who is asking -------------------------------------------------------------------------------------------- #
    def own_origin(self) -> set[str]:
        port = self.server.server_address[1]
        return {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}

    def own_host(self) -> bool:
        """The Host header must be this server's own, before any static file is served too (DNS rebinding)."""
        return f"http://{self.headers.get('Host', '')}" in self.own_origin()

    def allowed(self, changing: bool, query: dict[str, str] | None = None, path: str = "") -> bool:
        if not self.own_host():
            return False
        origin = self.headers.get("Origin")
        if origin is not None and origin not in self.own_origin():
            return False
        if changing:
            media = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if path == "/api/audio/transcriptions":
                if not (media.startswith("audio/") or media in ("application/octet-stream", "multipart/form-data")):
                    return False
            elif media == "application/octet-stream" and re.fullmatch(r"/api/sessions/[^/]+/upload", path):
                pass  # Only this authenticated route accepts a raw File body.
            elif media != "application/json":
                return False                          # a plain form posted from another page cannot be JSON
        if not changing and query:
            ticket = str(query.get("ticket") or "")
            if ticket and self.hub.ticket_allows(ticket, path):
                return True                           # EventSource, images, PDF frames and downloads cannot set headers
        given = ""
        bearer = self.headers.get("Authorization") or ""
        if bearer.startswith("Bearer "):
            given = bearer[7:]
        return hmac.compare_digest(given.encode(), self.hub.token.encode())

    # ---- replies -------------------------------------------------------------------------------------------------- #
    def reply(self, status: int, body: bytes, content_type: str, headers: dict[str, str] | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if not any(k.lower() == "cache-control" for k in (headers or ())):
            self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if self.close_connection:                     # so the browser opens another for what it sends next
            self.send_header("Connection", "close")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_HEAD(self) -> None:
        self.do_GET()

    def json(self, payload: Any, status: int = 200) -> None:
        self.reply(status, json.dumps(payload, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def body(self) -> dict[str, Any]:
        raw_len = (self.headers.get("Content-Length") or "0").strip()
        try:
            n = int(raw_len)
        except ValueError:
            raise ApiError(400, "Invalid Content-Length header.") from None
        if n < 0:
            raise ApiError(400, "Invalid Content-Length header.")
        if n > BODY_MAX:
            raise ApiError(413, "The request is too large.")
        try:
            data = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            raise ApiError(400, "The request body is not JSON.") from None
        if not isinstance(data, dict):
            raise ApiError(400, "The request body must be a JSON object.")
        return data

    # ---- routes --------------------------------------------------------------------------------------------------- #
    def do_GET(self) -> None:
        self.hub.active = time.time()
        url = urllib.parse.urlsplit(self.path)
        query = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
        if not self.own_host():
            self.reply(403, b"Not this server's host.\n", "text/plain; charset=utf-8")
            return
        if url.path.startswith("/__preview/") and _cloud_mode():
            parts = urllib.parse.unquote(url.path).split("/")
            grant = parts[2] if len(parts) > 3 else ""
            relative = parts[3:]
            status, body, kind, active_grant = self.hub.html_previews.read_grant(grant, relative)
            from umivo import umivo_cloud as _umivo
            source = f"{_umivo.public_origin()}/__preview/{active_grant}/" if active_grant else "'none'"
            self.reply(status, body, kind, {
                "Access-Control-Allow-Origin": "*",
                "Content-Security-Policy": (
                    "sandbox allow-scripts; default-src 'none'; "
                    f"script-src 'unsafe-inline' {source}; style-src 'unsafe-inline' {source}; "
                    f"img-src data: blob: {source}; font-src data: {source}; media-src {source}; "
                    f"connect-src {source}; base-uri 'none'; form-action 'none'; object-src 'none'"
                ),
            })
            return
        if url.path.startswith("/api/model-icons/") and url.path.endswith(".svg"):
            body = modelicons.svg(url.path[len("/api/model-icons/"):-4])
            if body is None:
                self.reply(404, b"No such icon.\n", "text/plain; charset=utf-8")
                return
            # Public brand assets; still behind Host so a rebound name cannot read them.
            self.reply(200, body, "image/svg+xml", {"Cache-Control": "max-age=604800",
                                                    "Content-Security-Policy": "sandbox; default-src 'none'; "
                                                                               "style-src 'unsafe-inline'"})
            return
        if url.path in STATIC:
            if url.path == "/" and "token" in query:
                ok = hmac.compare_digest(query["token"].encode(), self.hub.token.encode())
                if not ok:
                    self.reply(403, b"This link is not valid for the running server.\n", "text/plain; charset=utf-8")
                    return
            data, kind = STATIC[url.path]
            extra_headers = {
                "Content-Security-Policy": "default-src 'self'; img-src 'self' data: blob: "
                                           # site icons of web links in replies (md.js `webIcon`)
                                           "https://www.google.com https://*.gstatic.com; "
                                           "frame-src 'self' blob: http://localhost:* http://127.0.0.1:*; "
                                           "frame-ancestors 'none'",
            }
            if url.path == "/":
                data = themed(data, hub=self.hub)
                cache_hdr = "no-store"
            else:
                cache_hdr = "public, max-age=31536000, immutable" if query.get("v") == STATIC_VER else "no-cache"
                if url.path in STATIC_GZ and "gzip" in (self.headers.get("Accept-Encoding") or "").lower():
                    data = STATIC_GZ[url.path]
                    extra_headers["Content-Encoding"] = "gzip"
                    extra_headers["Vary"] = "Accept-Encoding"
            extra_headers["Cache-Control"] = cache_hdr
            self.reply(200, data, kind, extra_headers)
            return
        if not self.allowed(changing=False, query=query, path=url.path):
            self.reply(403, b"Open Umivo with the address `umivo web` printed; this one carries no sign-in.\n",
                       "text/plain; charset=utf-8")
            return
        try:
            self.get(url.path, query)
        except workbench.WorkbenchError as exc:
            self.json({"error": str(exc), "code": exc.code}, exc.status)
        except ApiError as exc:
            self.json(exc.payload, exc.status)
        except (ControlError, session.SettingsError) as exc:
            self.json({"error": str(exc), "code": "refused", "detail": getattr(exc, "detail", "")}, 409)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except Exception as exc:  # noqa: BLE001
            self.json(unexpected(exc), 500)

    def get(self, path: str, query: dict[str, str]) -> None:
        hub = self.hub
        parts = [p for p in path.split("/") if p]
        if parts == ["api", "ticket"]:
            scope = str(query.get("scope") or "")
            if not (scope == "/api/workbench/bootstrap.js"
                    or re.fullmatch(r"/api/sessions/[A-Za-z0-9_.-]+/", scope)):
                raise ApiError(400, "That scope cannot receive a ticket.")
            self.json({"ticket": hub.issue_ticket(scope, str(query.get("held") or "")), "expires_in": TICKET_TTL_S})
        elif parts == ["api", "workbench", "bootstrap.js"]:
            values = json.dumps(workbench.workbench_state.read(), ensure_ascii=True).replace("<", "\\u003c")
            self.reply(200, ("window.umivoSavedState=" + values + ";").encode(), "text/javascript; charset=utf-8")
        elif len(parts) == 3 and parts[:2] == ["api", "workbench"]:
            self.json(hub.workbench.get(parts[2], query))
        elif len(parts) == 4 and parts[:2] == ["api", "sessions"] and parts[3] == "pdf":
            file = linked_file(hub.controller(parts[2]), query.get("path", ""))
            info = file_preview(file)
            if info["kind"] != "pdf":
                raise ApiError(415, "Not a PDF.")
            if isinstance(file, remotehost.RemoteFile):
                try:
                    body = remotehost.read_path(file.host, file.path, 30_000_001)
                except remote.RemoteError:
                    raise ApiError(404, "This file could not be found or read.") from None
                if len(body) > 30_000_000:
                    raise ApiError(413, "PDF is too large.")
            else:
                with file.open("rb") as stream:
                    body = stream.read(30_000_001)
                if len(body) > 30_000_000:
                    raise ApiError(413, "PDF is too large.")
            self.reply(200, body, "application/pdf", {"Content-Disposition": "inline",
                       "Content-Security-Policy": "sandbox; frame-ancestors 'self'"})
        elif parts == ["api", "ping"]:              # desktop heartbeat and build replacement safety
            self.json({"build": hub.build, "version": __version__,
                       "busy": hub.busy() or hub.workbench.terminals_running(),
                       "warming": hub.any_warming(), "pid": os.getpid()})
        elif parts == ["api", "worker", "status"]:  # supervisor busy-check before idle reap / LRU eviction
            self.json({
                "ok": True,
                "busy": hub.busy(),
                "warming": hub.any_warming(),
                "active_turns": hub.active_turns_count(),
                "active_tasks": hub.cloud_tasks.active_count(),
                "terminals": int(hub.workbench.terminals_running()),
                "idle_for": round(hub.idle_for(), 1),
                "isolation": os.environ.get("UMIVO_WORKER_ISOLATION") or "local",
            })
        elif parts == ["api", "cloud", "tasks"]:
            try:
                tasks = hub.cloud_tasks.api.list_tasks()
            except Exception as exc:  # noqa: BLE001
                raise ApiError(502, str(exc)) from None
            self.json({"tasks": tasks, "active": hub.cloud_tasks.active_tasks()})
        elif parts == ["api", "state"]:
            limit = int(query["projects"]) if str(query.get("projects") or "").isdigit() else MAX_LISTED
            every = [p for p in str(query.get("all") or "").split("\n") if p]
            if query.get("all_no_project") == "1":
                every.append(None)
            self.json(hub.overview(hub.location(query), limit, every))
        elif parts == ["api", "models"]:              # before there is a session: what one started here could use
            cid = query.get("connection")
            if cid:                                   # another saved connection's models, grouped in the picker
                cfg = connections.picker_config(cid, hub.location(query) or hub.cwd)
            else:
                cfg = session.new_config(hub.location(query) or hub.cwd, interactive=True)
            try:
                reply = ui.models_reply(cfg, refresh=query.get("refresh") == "1")
                if not cid and reply.get("default_model"):
                    from umivo import umivo_cloud as _umivo
                    if _umivo.is_umivo_config(cfg):
                        reply["current"] = reply["default_model"]
                self.json(reply)
            except Exception as exc:  # noqa: BLE001  (no key, no network, a service without a model list)
                code, message = connections.discovery_error(exc)
                raise ApiError(502, message, code="discovery_" + code) from None
        elif parts == ["api", "archived"]:            # a project's archived sessions, which the list leaves out
            project = None if query.get("no_project") == "1" else str(query.get("path") or "")
            self.json({"hits": [hub.row(s) for s in session.all_sessions()
                                if s.get("archived") and s.get("interactive") and session.project_path(s) == project]})
        elif parts == ["api", "commands"]:
            sid = str(query.get("session") or "")
            self.json({"commands": hub.commands(hub.location(query), hub.controller(sid) if sid else None)})
        elif parts == ["api", "settings"]:
            self.json(hub.settings(hub.location(query)))
        elif parts == ["api", "search"]:
            q = str(query.get("q") or "")[:200]
            found = hub.listed_sessions()
            self.json({"hits": hub.search(q, found=found), "projects": hub.found_projects(q, hub.location(query), found=found)})
        elif parts == ["api", "files"]:
            cwd = hub.location(query)
            self.json({"files": hub.files(cwd, query.get("q", "")) if cwd else []})
        elif len(parts) == 4 and parts[:2] == ["api", "mcp"] and parts[3] == "tools":
            spec = mcp.servers(session.load_settings()).get(parts[2])
            if spec is None:
                raise ApiError(404, "No such MCP server.")
            try:
                with mcp.open_client(parts[2], spec, timeout=30, autologin=False, use_cache=False) as client:
                    tools = client.tools()
            except mcp.McpError as exc:
                if exc.status == 401:
                    raise ApiError(502, f"{parts[2]}: {exc}", code="mcp_auth_required") from None
                raise ApiError(502, f"{parts[2]}: {exc}") from None
            self.json({"tools": [{"name": t["name"], "description": str(t.get("description") or "").strip()[:400]}
                                 for t in tools]})
        elif len(parts) == 4 and parts[:2] == ["api", "mcp"] and parts[3] == "login":
            self.json(hub.mcp_signin_status(parts[2]))
        elif len(parts) == 3 and parts[:2] == ["api", "sessions"]:
            c = hub.controller(parts[2])
            self.json({"state": c.state(), "history": history(c.dir),
                       "asset_ticket": hub.issue_ticket(f"/api/sessions/{parts[2]}/"),
                       "asset_ticket_expires_in": TICKET_TTL_S})
        elif len(parts) == 6 and parts[:2] == ["api", "sessions"] and parts[3] == "office-page":
            render_key, page_str = parts[4], parts[5]
            if not re.fullmatch(r"[0-9a-f]{24}", render_key) or not re.fullmatch(r"[0-9]{1,3}", page_str):
                raise ApiError(404, "No such page.")
            page_num = int(page_str)
            if page_num < 1 or page_num > OFFICE_MAX_PAGES:
                raise ApiError(404, "No such page.")
            page_file = hub.controller(parts[2]).dir / ".state" / "office_pages" / render_key / f"p{page_num:03d}.png"
            if not page_file.is_file():
                raise ApiError(404, "No such page.")
            self.reply(200, page_file.read_bytes(), "image/png", {"Cache-Control": "private, max-age=3600"})
        elif len(parts) == 5 and parts[:2] == ["api", "sessions"] and parts[3] in ("images", "queued-images"):
            if not PICTURE.fullmatch(parts[4]):
                raise ApiError(404, "No such image.")
            folder = hub.controller(parts[2]).dir
            if parts[3] == "queued-images":
                folder = folder / ".state" / "queue"
            path = folder / "images" / parts[4]
            if not path.is_file():
                raise ApiError(404, "No such image.")
            kind = {"png": "image/png", "jpg": "image/jpeg", "gif": "image/gif", "webp": "image/webp"}
            self.reply(200, path.read_bytes(), kind[path.suffix[1:]], {"Cache-Control": "private, max-age=86400"})
        elif len(parts) == 4 and parts[:2] == ["api", "sessions"] and parts[3] == "file":
            data, kind = hub.controller(parts[2]).image_file(query.get("path", ""))
            self.reply(200, data, kind, {"Cache-Control": "no-store"})
        elif (len(parts) == 4 and parts[:2] == ["api", "sessions"]
              and parts[3] in ("file-info", "file-preview", "download")):
            path = linked_file(hub.controller(parts[2]), query.get("path", ""))
            if parts[3] == "file-info":
                self.json(linked_file_info(path))
            elif parts[3] == "file-preview":
                info = file_preview(path, controller=hub.controller(parts[2]))
                # HTML is shown as source, never rendered live; remote HTML cannot be live-previewed at all
                if info["kind"] == "html" and not isinstance(path, remotehost.RemoteFile):
                    info["preview_url"] = hub.html_previews.url(path)
                self.json(info)
            else:
                try:
                    if isinstance(path, remotehost.RemoteFile):
                        if remotehost.file_size(path.host, path.path) > DOWNLOAD_MAX:
                            # no "Use Show in folder instead.": that action is refused in SSH workspaces
                            raise ApiError(413, "This file is too large to download here.")
                        body = remotehost.read_path(path.host, path.path, DOWNLOAD_MAX + 1)
                    else:
                        with path.open("rb") as f:
                            if path.stat().st_size > DOWNLOAD_MAX:
                                raise ApiError(413, "This file is too large to download here. "
                                                       "Use Show in folder instead.")
                            body = f.read(DOWNLOAD_MAX + 1)
                    if len(body) > DOWNLOAD_MAX:
                        raise ApiError(413, "This file is too large to download here. Use Show in folder instead.")
                except remote.RemoteError:
                    raise ApiError(404, "This file could not be found or read.") from None
                except OSError:
                    raise ApiError(404, "This file could not be found or read.") from None
                # Never serve model-written HTML/SVG as our page's origin, even when opened outside the UI.
                self.reply(200, body, "application/octet-stream", {
                    "Content-Disposition": "attachment; filename=download; filename*=UTF-8''"
                                           + urllib.parse.quote(path.name, safe=""),
                    "Content-Security-Policy": "sandbox; default-src 'none'; frame-ancestors 'none'",
                })
        elif len(parts) == 4 and parts[:2] == ["api", "sessions"] and parts[3] == "changes":
            c = hub.controller(parts[2])
            sha = re.compile(r"[0-9a-f]{7,64}")
            for name in ("commit", "to"):
                if query.get(name) and not sha.fullmatch(query[name]):
                    raise ApiError(400, "That is not a checkpoint.")
            self.json(c.changes(query.get("commit"), query.get("to")))
        elif len(parts) == 4 and parts[:2] == ["api", "sessions"] and parts[3] == "rewind-preview":
            c = hub.controller(parts[2])
            try:
                n_val = int(query.get("n", -1))
            except (TypeError, ValueError):
                raise ApiError(400, "Invalid message index.") from None
            preview = c.rewind_preview(n_val)
            try:
                hub.workbench.idle_folder(Path(c.agent.cfg.get("workdir") or c.cwd))
            except (ControlError, workbench.WorkbenchError):
                preview = {"files": [], "off": "Another conversation is working in this folder. "
                           "Only the conversation will be undone."}
            self.json(preview)
        elif len(parts) == 4 and parts[:2] == ["api", "sessions"] and parts[3] == "context":
            self.json(hub.controller(parts[2]).context())
        elif len(parts) == 4 and parts[:2] == ["api", "sessions"] and parts[3] == "export":
            c = hub.controller(parts[2])
            md = query.get("format") == "md"
            body = session.export_markdown(c.dir) if md else export.export_html(c.dir)
            ext = "md" if md else "html"
            # named after the session's title, cleaned of what a file name cannot hold; an ASCII name for old browsers
            title = re.sub(r"[\s.]+", "-", re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "", session.info(c.dir).get("title")
                                                  or "")).strip("-_")[:80]
            plain = re.sub(r"[^A-Za-z0-9_-]+", "", title).strip("-_") or c.dir.name
            wide = urllib.parse.quote(f"umivo-{title or c.dir.name}.{ext}", safe="")
            self.reply(200, body.encode("utf-8"), "text/markdown; charset=utf-8" if md else "text/html; charset=utf-8",
                       {"Content-Disposition": f'attachment; filename="umivo-{plain}.{ext}"; '
                                               f"filename*=UTF-8''{wide}",
                        "Content-Security-Policy": "sandbox"})
        elif len(parts) == 4 and parts[:2] == ["api", "sessions"] and parts[3] == "models":
            c = hub.controller(parts[2])
            try:
                cfg = c.agent.cfg.copy()
                reply = ui.models_reply(cfg, refresh=query.get("refresh") == "1")
                if c.reconcile_model(reply.get("models"), reply.get("default_model")):
                    reply["current"] = c.agent.cfg.get("model")
                    c.emit({"type": "state", "state": c.state()})
                self.json(reply)
            except Exception as exc:  # noqa: BLE001  (no key, no network, a service without a model list)
                code, message = connections.discovery_error(exc)
                raise ApiError(502, message, code="discovery_" + code) from None
        elif len(parts) == 4 and parts[:2] == ["api", "sessions"] and parts[3] == "events":
            raw_after = self.headers.get("Last-Event-ID") or query.get("after")
            after = int(raw_after) if raw_after and raw_after.isdigit() else None
            self.events(hub.controller(parts[2]), after=after)
        else:
            raise ApiError(404, "Not found.")

    def events(self, c: Controller, after: int | None = None) -> None:
        """Server-sent events: the session's state first, then any missed buffered events (Last-Event-ID), then live."""
        inbox: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=2048)

        def push(ev: dict[str, Any]) -> None:
            try:
                inbox.put_nowait(ev)
            except queue.Full:
                try:
                    inbox.get_nowait()
                    inbox.put_nowait(ev)
                except (queue.Empty, queue.Full):
                    pass

        with c.lock:
            if c.closed:
                raise ApiError(404, "No such session.")
            missed = c.replay_after(after) if after is not None else None
            c.listeners.append(push)
            # A disconnect mid-replay must not acknowledge the unsent tail.
            hello_seq = after if missed is not None else c.seq
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            pending: list[dict[str, Any]] = [
                {"type": "hello", "state": c.state(), "resumed": missed is not None, "seq": hello_seq},
                *(missed or []),
            ]
            while True:
                if pending:
                    event: dict[str, Any] | None = pending.pop(0)
                else:
                    if c.closed:
                        break
                    try:
                        event = inbox.get(timeout=PING_S)
                    except queue.Empty:
                        if c.closed:
                            break
                        event = None
                if event:
                    eid = f"id: {event['seq']}\n" if "seq" in event else ""
                    data = f"{eid}data: {json.dumps(event, ensure_ascii=False)}\n\n"
                else:
                    data = ": ping\n\n"
                self.wfile.write(data.encode("utf-8"))
                self.wfile.flush()
                if event and event.get("type") == "deleted":
                    break
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            with c.lock:
                if push in c.listeners:
                    c.listeners.remove(push)

    def _proxy_umivo_audio(self, path_suffix: str, raw_body: bytes, content_type: str) -> None:
        from umivo import umivo_cloud as _umivo
        key = providers.api_key("UMIVO_API_KEY") or ""
        if not key:
            self.json({"error": "Подключите аккаунт Umivo для голосового ввода.", "code": "unauthorized"}, 401)
            return
        profile = _umivo.load_profile() or {}
        gateway = str(profile.get("gateway_url") or _umivo.api_base()).strip().rstrip("/")
        parsed_gw = urllib.parse.urlsplit(gateway)
        if parsed_gw.scheme.lower() not in ("http", "https") or not parsed_gw.hostname:
            self.json({"error": "Некорректный адрес шлюза Umivo.", "code": "invalid_gateway"}, 502)
            return
        if gateway.endswith("/v1"):
            base = gateway[:-3]
        else:
            base = gateway
        url = f"{base}/v1/audio/{path_suffix.lstrip('/')}"
        req = urllib.request.Request(
            url,
            data=raw_body,
            method="POST",
            headers={
                "Authorization": f"Bearer {key}",
                "Content-Type": content_type,
                "User-Agent": f"Umivo/{__version__}",
            },
        )
        try:
            with auth._http_opener().open(req, timeout=45) as resp:
                body = auth.read_bounded(resp, 16 * 1024 * 1024)
                ct = resp.headers.get("Content-Type") or "application/json; charset=utf-8"
                self.reply(resp.status, body, ct)
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read(65536) if exc.fp else b'{"error":"STT error"}'
            finally:
                exc.close()
            ct = exc.headers.get("Content-Type") if exc.headers else "application/json; charset=utf-8"
            self.reply(exc.code, body, ct or "application/json; charset=utf-8")
        except Exception as exc:  # noqa: BLE001
            err_text = str(exc).replace(key, "***")
            self.json({"error": f"Сервис распознавания речи недоступен: {err_text}", "code": "stt_unavailable"}, 503)

    def do_POST(self) -> None:
        self.hub.active = time.time()
        split = urllib.parse.urlsplit(self.path)
        if not self.allowed(changing=True, path=split.path):
            # the body is not read: the connection cannot carry another request, which would start inside it
            self.close_connection = True
            self.json({"error": "This request did not come from Umivo's own page.", "code": "forbidden"}, 403)
            return
        parts = [p for p in split.path.split("/") if p]
        if parts == ["api", "audio", "transcriptions"]:
            try:
                length = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                self.close_connection = True
                self.json({"error": "Invalid Content-Length"}, 400)
                return
            if length <= 0 or length > 16 * 1024 * 1024:
                self.close_connection = True
                self.json({"error": "Audio size must be between 1 byte and 16 MB"}, 413 if length > 0 else 400)
                return
            raw = self.rfile.read(length)
            suffix = f"transcriptions?{split.query}" if split.query else "transcriptions"
            self._proxy_umivo_audio(suffix, raw, self.headers.get("Content-Type") or "audio/wav")
            return
        try:
            if (len(parts) == 4 and parts[:2] == ["api", "sessions"] and parts[3] == "upload"
                    and self.headers.get_content_type() == "application/octet-stream"):
                self.close_connection = True  # A failed upload may leave unread bytes.
                length = self.headers.get("Content-Length", "")
                if not re.fullmatch(r"[0-9]{1,20}", length) or self.headers.get("Transfer-Encoding"):
                    raise ApiError(400, "Invalid upload length.")
                c = self.hub.controller(parts[2])
                name = urllib.parse.unquote(self.headers.get("X-Umivo-Filename", ""))
                recording = self.headers.get("X-Umivo-Media") == "1"
                self.json(_save_session_upload(c, {"name": name, "recording": recording},
                                               stream=self.rfile, size=int(length)))
                return
            self.json(self.post(parts, self.body()))
        except ApiError as exc:
            if exc.status in (400, 413):              # perhaps refused before the body was read: as above
                self.close_connection = True
            self.json(exc.payload, exc.status)
        except workbench.WorkbenchError as exc:
            self.json({"error": str(exc), "code": exc.code}, exc.status)
        except (ControlError, session.SettingsError) as exc:
            self.json({"error": str(exc), "code": "refused", "detail": getattr(exc, "detail", "")}, 409)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except Exception as exc:  # noqa: BLE001
            self.json(unexpected(exc), 500)

    def post(self, parts: list[str], data: dict[str, Any]) -> dict[str, Any]:
        hub = self.hub
        if parts == ["api", "memory"]:
            arg = data.get("arg", "")
            if not isinstance(arg, str):
                raise ApiError(400, memory.HELP)
            if data.get("session"):
                key = session.memory_project(None, hub.controller(str(data["session"])).dir)
            else:
                key = session.memory_project(hub.folder(data["cwd"])) if data.get("cwd") else None
            try:
                return memory.command(arg, key)
            except ValueError as exc:
                raise ApiError(400, str(exc)) from exc
        if parts == ["api", "model-icons"]:          # the brand icons of model names, asked for in one batch
            asked = data.get("models") if isinstance(data.get("models"), list) else []
            names = [str(n)[:200] for n in asked[:1000] if n]
            return {"icons": modelicons.icons_for(names)}
        if len(parts) == 3 and parts[:2] == ["api", "workbench"]:
            try:
                return hub.workbench.post(parts[2], data)
            except ValueError as exc:
                if isinstance(exc, workbench.WorkbenchError):
                    raise
                raise workbench.WorkbenchError(str(exc)) from None
        if parts == ["api", "shutdown"]:             # a background server being replaced by a newer build
            if hub.on_shutdown is None:
                raise ApiError(404, "Not found.")
            if hub.busy():
                raise ApiError(409, "Something is running here.")
            hub.on_shutdown()
            return {"ok": True}
        if parts == ["api", "trust"]:
            session.set_trust(hub.folder(data.get("cwd")), bool(data.get("trusted")))
            return {"ok": True}
        if parts == ["api", "sessions"]:
            c = hub.create(hub.location(data), data.get("worktree"))
            sid = c.dir.name
            send_result = None
            try:
                model = data.get("model")
                if isinstance(model, str) and model.strip():
                    scope = data.get("models_scope")
                    if not scope or scope == c.state().get("models_scope"):
                        allow_draft = True
                        from umivo import umivo_cloud as _umivo
                        if _umivo.is_umivo_config(c.agent.cfg):
                            cached_m = ui.cached_models_reply(c.agent.cfg)
                            avail_m = _umivo.filter_chat_models(cached_m["models"]) if cached_m else _umivo.cached_catalog()[0]
                            if avail_m and not any(m.lower() == model.strip().lower() for m in avail_m):
                                allow_draft = False
                        if allow_draft and model != c.agent.cfg.get("model"):
                            c.configure("model", model)
                effort = data.get("reasoning_effort")
                if isinstance(effort, str) and effort.strip():
                    if effort != c.agent.cfg.get("reasoning_effort"):
                        c.configure("reasoning_effort", effort)
                perm_mode = data.get("permission_mode")
                if isinstance(perm_mode, str) and perm_mode.strip():
                    c.configure("permission_mode", perm_mode.strip())
                if isinstance(data.get("plan_mode"), bool):
                    c.configure("plan_mode", data["plan_mode"])
                msg = data.get("message")
                if isinstance(msg, dict):
                    images = _decode_message_images(hub, c, msg)
                    mode = msg.get("mode", "steer")
                    if mode not in ("steer", "queue"):
                        raise ApiError(400, "Message mode must be steer or queue.")
                    send_result = c.send(
                        hub.expand(c, str(msg.get("text") or "")),
                        images,
                        mode=mode,
                    )
            except Exception:
                if not c.busy and not history(c.dir):
                    try:
                        hub.remove(sid)
                    except Exception:  # noqa: BLE001
                        pass
                raise
            reply: dict[str, Any] = {
                "id": sid,
                "state": c.state(),
                "history": [],
                "asset_ticket": hub.issue_ticket(f"/api/sessions/{sid}/"),
                "asset_ticket_expires_in": TICKET_TTL_S,
            }
            if send_result is not None:
                reply["result"] = send_result
            return reply
        if parts == ["api", "folders", "search"]:
            return folders_search(data)
        if parts == ["api", "folders", "create"]:
            return folders_create(data)
        if parts == ["api", "projects"]:
            ssh = data.get("ssh")
            if isinstance(ssh, str) and ssh.strip():
                try:
                    loc = remote.parse(ssh.strip())
                    probe = remotehost.probe(loc.host, loc.path)
                except ValueError as exc:
                    raise ApiError(400, str(exc)) from None
                except remote.RemoteError as exc:
                    raise ApiError(400, str(exc)) from None
                path = remotehost.canonical(loc.host, probe["path"])
                return {"path": hub.list_project(path, not data.get("remove"), is_remote=True)}
            return {"path": hub.list_project(data.get("path"), not data.get("remove"))}
        if parts == ["api", "projects", "create"]:
            return hub.create_project_folder(data.get("name"))
        if parts == ["api", "projects", "upload"]:
            return hub.upload_project_files(data.get("name"), data.get("files"))
        if parts == ["api", "projects", "clone"]:
            return hub.clone_project_repo(
                data.get("url"),
                provider=data.get("provider", "gitlab"),
                token=data.get("token", ""),
                username=data.get("username", ""),
                branch=data.get("branch", ""),
                name=data.get("name", ""),
                connection_id=data.get("connection_id", ""),
            )
        if parts == ["api", "projects", "connect-env"]:
            env_id = str(data.get("environment_id") or "").strip()
            if not env_id:
                raise ApiError(400, "Укажите environment_id.")
            try:
                return hub.cloud_tasks.connect_environment(
                    hub,
                    env_id,
                    run_setup=data.get("run_setup", True) is not False,
                )
            except ApiError:
                raise
            except Exception as exc:  # noqa: BLE001
                raise ApiError(400, str(exc)) from None
        if parts == ["api", "cloud", "tasks", "launch"]:
            env_id = str(data.get("environment_id") or "").strip()
            if not env_id:
                raise ApiError(400, "Выберите пресет окружения репозитория.")
            try:
                return hub.cloud_tasks.launch_background_task(
                    hub,
                    environment_id=env_id,
                    prompt=str(data.get("prompt") or ""),
                    branch_name=str(data.get("branch_name") or ""),
                    auto_pr=data.get("auto_pr") if "auto_pr" in data else None,
                    notify_telegram=data.get("notify_telegram") if "notify_telegram" in data else None,
                    model=data.get("model"),
                    reasoning_effort=data.get("reasoning_effort"),
                )
            except ApiError:
                raise
            except ValueError as exc:
                raise ApiError(400, str(exc)) from None
            except Exception as exc:  # noqa: BLE001
                raise ApiError(502, str(exc)) from None
        if parts == ["api", "settings"]:
            key, value = str(data.get("key")), data.get("value")
            if key == "web_title_prefix":
                if value is not None and not valid_title_prefix(value):
                    raise ApiError(400, f"{key} cannot be set to that here.")
                value = title_prefix(value)
            elif (key not in SETTINGS or value not in SETTINGS[key]
                  or (key in ("progress_updates", "next_question", "plan_mode")
                      and value is not None and type(value) is not bool)):
                raise ApiError(400, f"{key} cannot be set to that here.")
            if value is None:
                session.remove_setting(key)
            else:
                session.save_setting(key, value)
            return hub.settings(hub.location(data))
        if parts == ["api", "login"]:
            if data.get("service") == "chatgpt":
                return {"signin": hub.sign_in()}
            if data.get("service") == "copilot":
                return {"signin": hub.sign_in_copilot(data.get("allow_plaintext") is True)}
            if data.get("service") == "umivo" and not str(data.get("key") or "").strip():
                method = str(data.get("method") or "google").strip().lower()
                if method == "phone":
                    return {"signin": hub.sign_in_umivo_phone(str(data.get("phone") or ""))}
                return {"signin": hub.sign_in_umivo_google()}
            hub.save_key(str(data.get("service")), str(data.get("key") or ""),
                         make_default=bool(data.get("default")))
            return hub.settings(hub.location(data))
        if parts == ["api", "provider"]:
            hub.use_service(str(data.get("service") or ""))
            return hub.settings(hub.location(data))
        if parts == ["api", "logout"]:
            hub.sign_out(str(data.get("service")))
            return hub.settings(hub.location(data))
        if parts == ["api", "mcp"]:
            name, raw = str(data.get("name") or ""), session.read_settings().get("mcp_servers")
            raw = raw if isinstance(raw, dict) else {}
            if data.get("remove"):
                from umivo import mcp_oauth
                session.save_setting("mcp_servers", {k: v for k, v in raw.items() if k != name})
                mcp_oauth.forget(name)
                mcp.forget_http_cache(name)
                hub.mcp_signins.pop(name, None)
                hub.notify_mcp_changed()
                return hub.settings(hub.location(data))
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", name):
                raise ApiError(400, "A server's name is letters, digits, `_`, `.` and `-`.")
            if "command_line" in data or "pairs_line" in data:
                argv, pairs = workbench.parse_mcp(str(data.get("command_line") or ""),
                                                   str(data.get("pairs_line") or ""))
                data = {**data, "argv": argv, "pairs": pairs}
            pairs = {k: v for k, v in (data.get("pairs") or {}).items() if isinstance(k, str) and isinstance(v, str)}
            if str(data.get("url") or "").startswith(("http://", "https://")):
                spec: dict[str, Any] = {"url": str(data["url"]), **({"headers": pairs} if pairs else {})}
            elif isinstance(data.get("argv"), list) and data["argv"] and all(isinstance(a, str) for a in data["argv"]):
                spec = {"command": data["argv"][0], "args": data["argv"][1:], **({"env": pairs} if pairs else {})}
            else:
                raise ApiError(400, "Give the command that starts the server, or its http(s) address.")
            session.save_setting("mcp_servers", {**raw, name: spec})
            hub.notify_mcp_changed()
            return hub.settings(hub.location(data))
        if len(parts) == 4 and parts[:2] == ["api", "mcp"] and parts[3] == "login":
            return hub.start_mcp_signin(parts[2])
        if len(parts) == 4 and parts[:2] == ["api", "mcp"] and parts[3] == "logout":
            from umivo import mcp_oauth
            mcp_oauth.forget(parts[2])
            mcp.forget_http_cache(parts[2])
            hub.mcp_signins.pop(parts[2], None)
            hub.notify_mcp_changed()
            return hub.settings(hub.location(data))
        if len(parts) == 4 and parts[:2] == ["api", "sessions"]:
            if parts[3] == "title-activity":
                with hub.lock:
                    ctrl = hub.controllers.get(parts[2])
                if ctrl:
                    ctrl.idle_title.touch()
                return {"pending": bool(ctrl and ctrl.idle_title.pending)}
            c, action = hub.controller(parts[2]), parts[3]
            if action == "upload":
                return _save_session_upload(c, data)
            if action == "file-action":
                path = linked_file(c, data.get("path", ""))
                action = str(data.get("action", ""))
                if isinstance(path, remotehost.RemoteFile):    # open/reveal/preview/browser/editor all launch local apps
                    raise ApiError(409, "Not available in SSH workspaces.")
                url = hub.html_previews.url(path) if action == "browser" and path.suffix.lower() in HTML_FILES else ""
                linked_file_action(path, action, browser_url=url, editor=str(data.get("editor", "code")))
                return {"ok": True}
            if action == "message":
                images = _decode_message_images(hub, c, data)
                keys = data.get("recordings", [])
                if not isinstance(keys, list):
                    raise ApiError(400, "Invalid recordings.")
                recordings = []
                if keys:
                    if not media.supported(c.agent.cfg):
                        raise ApiError(400, "Recording analysis requires GPT-6.3 Astra on the Responses API.")
                    remaining = media.MAX_HISTORY - media.inline_size(c.agent.items) - sum(
                        len(raw) * 4 // 3 for _, raw in images)
                    for key in keys:
                        try:
                            part = media.attachment(c.dir, key)
                        except ValueError as exc:
                            raise ApiError(400, str(exc)) from None
                        remaining -= media.inline_size(part)
                        if remaining < 0:
                            raise ApiError(413, "Media context too large. Send a shorter clip in a new chat.")
                        recordings.append(part)
                mode = data.get("mode", "steer")
                if mode not in ("steer", "queue"):
                    raise ApiError(400, "Message mode must be steer or queue.")
                return {"result": c.send(hub.expand(c, str(data.get("text") or "")),
                                         images, mode=mode, recordings=recordings)}
            if action == "shell":
                return c.shell(str(data.get("command") or ""), share=data.get("share") is not False)
            if action == "revert-files":
                paths = data.get("paths")
                if not (isinstance(paths, list) and paths and all(isinstance(p, str) for p in paths)):
                    raise ApiError(400, "Choose the files to put back.")
                hub.workbench.idle_folder(Path(c.agent.cfg.get("workdir") or c.cwd))
                return c.revert_files(paths)
            if action == "put-back":
                hub.workbench.idle_folder(Path(c.agent.cfg.get("workdir") or c.cwd))
                return {**c.put_back(), "state": c.state()}
            if action == "undo":
                hub.workbench.idle_folder(Path(c.agent.cfg.get("workdir") or c.cwd))
                return {**c.undo(), "state": c.state()}
            if action == "rewind":
                c.idle()
                if data.get("what") in ("code", "both"):
                    try:
                        hub.workbench.idle_folder(Path(c.agent.cfg.get("workdir") or c.cwd))
                    except (ControlError, workbench.WorkbenchError):
                        raise ApiError(409, "Another conversation is working in this folder. "
                                       "Uncheck ‘Revert file changes’ to undo the conversation only, "
                                       "or stop that conversation first.", code="folder_busy") from None
                try:
                    n = int(data.get("n", -1))
                except (TypeError, ValueError):
                    raise ApiError(400, "Invalid message index.") from None
                asked = [e for e in history(c.dir) if e["type"] == "user" and e.get("n") == n]
                done = c.rewind(n, str(data.get("what")), force=data.get("force") is True)
                # the message's images, for the input (or to send again): they stay in the session's folder
                pictures = asked[0].get("pictures", []) if asked and done["conversation"] else []
                return {**done, "pictures": pictures, "state": c.state(), "history": history(c.dir)}
            if action == "flag":
                name = str(data.get("name"))
                if name not in ("pinned", "archived"):
                    raise ApiError(400, "A session is pinned or archived.")
                hub.flag(parts[2], name, bool(data.get("on")))
                return {"state": c.state()}
            if action == "branch":
                try:
                    n = int(data.get("n", -1))
                except (TypeError, ValueError):
                    raise ApiError(400, "Invalid message index.") from None
                return {"id": c.branch(n).name}
            if action == "delete":
                hub.remove(parts[2])
                return {"ok": True}
            if action == "interrupt":
                c.interrupt()
                return {"ok": True}
            if action == "unqueue":
                c.unqueue(str(data.get("text") or ""), queue_id=str(data.get("queue_id") or ""))
                return {"state": c.state()}
            if action == "suggestion":
                return c.suggest(str(data.get("turn") or ""), cancel=data.get("cancel") is True)
            if action == "keepalive":
                enabled = data.get("enabled") if isinstance(data.get("enabled"), bool) else None
                quota_low = data.get("quota_low") if isinstance(data.get("quota_low"), bool) else None
                reason = str(data.get("reason") or "").strip()[:40] or None
                ka = c.set_keepalive(
                    enabled=enabled,
                    presence=bool(data.get("presence")),
                    quota_low=quota_low,
                    reason=reason,
                )
                return {"keepalive": ka, "state": c.state()}
            if action == "config":
                c.configure(str(data.get("key")), data.get("value"))
                return {"state": c.state()}
            if action == "approve":
                res = c.resolve_approval(
                    str(data.get("id") or ""),
                    str(data.get("decision") or "deny"),
                    str(data.get("note") or ""),
                )
                return {**res, "state": c.state()}
            if action == "approve-plan":
                res = c.approve_plan(str(data.get("message") or ""))
                return {"result": res, "state": c.state()}
            if action == "title":
                session.set_title(c.dir, " ".join(str(data.get("title") or "").split())[:200])
                c.emit({"type": "title", "title": c.state().get("title") or ""})   # the other tabs
                return {"state": c.state()}
        raise ApiError(404, "Not found.")


def make_server(
    cwd: Path,
    port: int = 0,
    *,
    host: str = "127.0.0.1",
    token: str | None = None,
) -> tuple[ThreadingHTTPServer, Hub]:
    hub = Hub(cwd)
    if token:
        hub.token = token
    handler = type("UmivoHandler", (Handler,), {"hub": hub})
    httpd = ThreadingHTTPServer((host, port), handler)
    httpd.daemon_threads = True
    close = httpd.server_close

    def close_workbench() -> None:
        for controller in list(hub.controllers.values()):
            controller.close()
        hub.workbench.close()
        hub.html_previews.close()
        close()

    httpd.server_close = close_workbench
    return httpd, hub


def address(httpd: ThreadingHTTPServer, hub: Hub) -> str:
    return f"http://127.0.0.1:{httpd.server_address[1]}/?token={hub.token}"
