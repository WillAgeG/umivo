"""Sign in with ChatGPT: OpenAI's documented self-serve flow for open-source, locally run apps.

Docs: developers.openai.com/siwc/token-sharing-open-source (sign-in, token-reference, errors-and-recovery).
The first sign-in registers this app with `client_id=dynamic_agent_client`; OpenAI returns an issued client ID bound to
the user and workspace, which every later sign-in and refresh uses. The access token is a Bearer token for the normal
`api.openai.com/v1/responses` endpoint and draws on the user's ChatGPT plan usage.

Credentials live in $UMIVO_HOME/auth.json (default ~/.umivo), written atomically with mode 0600. Tokens are never
logged or printed. Standard library only, Python 3.9+.
"""
from __future__ import annotations

import base64
import contextlib
import functools
import hashlib
import importlib.util
import json
import math
import os
import secrets
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Iterator

try:
    from . import osutil as _osutil
except ImportError:
    import osutil as _osutil

try:
    from .. import __version__ as _version
except (ImportError, ValueError):  # copied into a container, where the package around it is absent
    _version = ""
# Some gateways refuse urllib's own "Python-urllib/3.x" (Cloudflare answers 403, error 1010).
USER_AGENT = f"umivo/{_version}" if _version else "umivo"

AGENT_NAME = "Umivo"
DYNAMIC_CLIENT_ID = "dynamic_agent_client"
RESOURCE = "https://api.openai.com/v1"
PLAN_SCOPE = "chatgpt.tokens.use.direct"
SCOPE = f"openid profile email offline_access resource.invoke {PLAN_SCOPE}"
CALLBACK_PATH = "/auth/callback"
DEFAULT_PORT = 1455
USAGE_URL = "https://chatgpt.com/settings/usage"
REFRESH_MARGIN_S = 300           # refresh this close to expiry so no request starts with a token about to lapse
MAX_JSON_BYTES = 16 * 1024 * 1024
MAX_ERROR_BYTES = 65536
_SENSITIVE_REDIRECT_HEADERS = frozenset({"authorization", "proxy-authorization", "cookie", "x-api-key", "api-key"})
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
# Refresh errors after which the token set is unusable: clear it and sign in again with the issued client ID.
TERMINAL_REFRESH_ERRORS = {"invalid_grant", "invalid_refresh_token", "token_expired", "refresh_token_expired",
                           "refresh_token_invalidated", "refresh_token_reused"}


class AuthError(Exception):
    """A sign-in or refresh problem; temporary unless it is a NeedLogin."""


class NeedLogin(AuthError):
    """No usable credentials: the user has to run `umivo login`."""


_PRIVATE_HOMES: set[str] = set()


def home() -> Path:
    """$UMIVO_HOME (default ~/.umivo), kept private to its owner (0700) like ~/.ssh.

    Everything under it (sessions, transcripts, traces, snapshots, logs) is written with the default umask, so the
    directory itself is what keeps other local accounts out. A home created or left wider by an older version is
    tightened the first time this process uses it."""
    path = Path(os.environ.get("UMIVO_HOME") or (Path.home() / ".umivo"))
    key = str(path)
    if key not in _PRIVATE_HOMES:
        _PRIVATE_HOMES.add(key)
        with contextlib.suppress(OSError):
            path.mkdir(parents=True, exist_ok=True, mode=0o700)
            if hasattr(os, "getuid"):
                st = path.stat()
                if st.st_mode & 0o077 and st.st_uid == os.getuid():
                    path.chmod(0o700)
    return path


def auth_base() -> str:
    return (os.environ.get("UMIVO_AUTH_BASE") or "https://auth.openai.com").rstrip("/")


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def jwt_claims(token: str) -> dict[str, Any]:
    try:
        payload = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except Exception as exc:  # noqa: BLE001
        raise AuthError(f"malformed ID token ({exc})") from None
    if not isinstance(claims, dict):
        raise AuthError("malformed ID token (payload is not an object)")
    return claims


def _const_eq(a: str, b: str) -> bool:
    return secrets.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def _read_http_error(exc: urllib.error.HTTPError) -> str:
    try:
        raw = exc.read(MAX_ERROR_BYTES) if exc.fp is not None else b""
    except OSError:
        raw = b""
    return raw.decode("utf-8", "replace")


def extract_http_error_message(body: bytes | str, status: int, *, limit: int = 400) -> str:
    """Extract a concise human-readable error message from a JSON or plain-text HTTP error body."""
    text = (body.decode("utf-8", errors="replace") if isinstance(body, (bytes, bytearray)) else str(body)).strip()
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            err = parsed.get("error")
            if isinstance(err, dict) and err.get("message"):
                return str(err["message"])[:limit]
            if isinstance(err, str) and err:
                return err[:limit]
            detail = parsed.get("detail")
            if isinstance(detail, dict) and detail.get("error"):
                return str(detail["error"])[:limit]
            if isinstance(detail, str) and detail:
                return detail[:limit]
            if isinstance(parsed.get("message"), str) and parsed["message"]:
                return parsed["message"][:limit]
    except Exception:  # noqa: BLE001
        pass
    return text[:limit] or f"HTTP {status}"


_UMIVO_HOSTS = frozenset({"umivo.pro", "gw.umivo.pro", "api-origin.umivo.pro", "umivo-api", "umivo-api.internal"})


def is_umivo_host(url_or_host: str) -> bool:
    """True if *url_or_host* targets Umivo Gateway (public, internal Docker, or configured UMIVO_API_ORIGIN)."""
    raw = (url_or_host or "").strip()
    if not raw:
        return False
    try:
        host = (urllib.parse.urlsplit(raw).hostname or "").lower() if "://" in raw else raw.lower().split(":", 1)[0]
    except ValueError:
        return False
    if host in _UMIVO_HOSTS or host.endswith(".umivo.pro"):
        return True
    for env_key in ("UMIVO_API_ORIGIN", "UMIVO_API_INTERNAL_URL"):
        env_url = (os.environ.get(env_key) or "").strip()
        if env_url:
            try:
                env_host = (urllib.parse.urlsplit(env_url).hostname or "").lower()
                if env_host and host == env_host:
                    return True
            except ValueError:
                pass
    return False


def default_umivo_v1(*, cloud_mode: bool = False) -> str:
    """Default Umivo `/v1` base URL, preferring `UMIVO_API_INTERNAL_URL` in cloud mode."""
    if cloud_mode:
        internal = (os.environ.get("UMIVO_API_INTERNAL_URL") or "").strip().rstrip("/")
        if internal:
            return normalize_umivo_v1(internal)
    origin = (os.environ.get("UMIVO_API_ORIGIN") or "https://umivo.pro").strip().rstrip("/")
    return normalize_umivo_v1(origin)


def normalize_umivo_v1(base: str) -> str:
    """Normalize an Umivo gateway base URL (root origin, `/v1beta`, `/v1beta/openai`, or `/v1`) to `.../v1`."""
    clean = base.strip().rstrip("/")
    for suffix in ("/v1beta/openai", "/v1beta"):
        if clean.endswith(suffix):
            return clean[:-len(suffix)] + "/v1"
    return clean if clean.endswith("/v1") else f"{clean}/v1"


def _as_finite_float(value: Any, default: float = 0.0) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return default
    return num if math.isfinite(num) else default


def _url_origin(url: str) -> tuple[str, str, int]:
    u = urllib.parse.urlsplit(url)
    scheme = u.scheme.lower()
    host = (u.hostname or "").lower()
    port = u.port or (443 if scheme == "https" else 80 if scheme == "http" else 0)
    return scheme, host, port


def _check_http_url(url: str) -> None:
    scheme = urllib.parse.urlsplit(url).scheme.lower()
    if scheme not in ("http", "https"):
        raise ValueError(f"unsupported URL scheme: {scheme or '<empty>'}")


def _valid_auth_endpoint(endpoint: Any, base: str) -> bool:
    if not isinstance(endpoint, str) or not endpoint:
        return False
    ep_scheme, ep_host, ep_port = _url_origin(endpoint)
    base_scheme, base_host, base_port = _url_origin(base)
    if not ep_host or (ep_scheme, ep_host, ep_port) != (base_scheme, base_host, base_port):
        return False
    return ep_scheme == "https" or (ep_scheme == "http" and ep_host in _LOOPBACK_HOSTS)


@functools.lru_cache(maxsize=1)
def ssl_context() -> ssl.SSLContext:
    """Cached TLS client context using the OS trust store (truststore) when installed."""
    try:
        import truststore  # type: ignore[import-not-found]
        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except Exception:  # noqa: BLE001
        return ssl.create_default_context()


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Strip credentials on cross-origin redirects, refuse HTTPS->HTTP downgrades and cross-origin POST replays."""

    def redirect_request(self, req: urllib.request.Request, fp: Any, code: int, msg: str,
                         headers: Any, newurl: str) -> urllib.request.Request | None:
        old_origin = _url_origin(req.full_url)
        new_origin = _url_origin(newurl)
        if new_origin[0] not in ("http", "https"):
            raise urllib.error.HTTPError(newurl, code, "unsupported redirect scheme", headers, fp)
        if old_origin[0] == "https" and new_origin[0] != "https":
            raise urllib.error.HTTPError(newurl, code, "refusing HTTPS to HTTP redirect", headers, fp)
        if old_origin != new_origin and req.get_method().upper() == "POST" and code in (307, 308):
            raise urllib.error.HTTPError(newurl, code, "refusing cross-origin POST redirect", headers, fp)
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is None:
            return None
        if old_origin != new_origin:
            if req.get_method().upper() == "POST" and new_req.get_method().upper() == "POST":
                raise urllib.error.HTTPError(newurl, code, "refusing cross-origin POST redirect", headers, fp)
            for hdr_map in (new_req.headers, new_req.unredirected_hdrs):
                for key in list(hdr_map):
                    if key.lower() in _SENSITIVE_REDIRECT_HEADERS:
                        hdr_map.pop(key, None)
        return new_req


def _http_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(_SafeRedirectHandler(), urllib.request.HTTPSHandler(context=ssl_context()))


def read_bounded(resp: Any, max_bytes: int = MAX_JSON_BYTES) -> bytes:
    raw = resp.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise ValueError(f"HTTP response exceeded {max_bytes} bytes")
    return raw


def error_code(body: str) -> str | None:
    try:
        data = json.loads(body)
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    err = data.get("error")
    if isinstance(err, dict):
        return err.get("code") or err.get("type")
    return err if isinstance(err, str) else data.get("code")


def post_form(url: str, fields: dict[str, str], timeout: float = 60) -> dict[str, Any]:
    _check_http_url(url)
    req = urllib.request.Request(url, data=urllib.parse.urlencode(fields).encode(), method="POST", headers={
        "Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json",
        "User-Agent": USER_AGENT})
    with _http_opener().open(req, timeout=timeout) as resp:
        raw = read_bounded(resp)
    return json.loads(raw) if raw.strip() else {}


def get_json(url: str, token: str | None = None, timeout: float = 60) -> Any:
    _check_http_url(url)
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    with _http_opener().open(urllib.request.Request(url, headers=headers), timeout=timeout) as resp:
        return json.loads(read_bounded(resp))


# ----------------------------------------------------------------------------------------------------------------- #
class Store:
    """auth.json: {"active": <subject>, "accounts": {<subject>: record}}, plus a stable per-install host ID."""

    def __init__(self, root: Path | None = None) -> None:
        self.root = Path(root) if root else home()
        self.path = self.root / "auth.json"

    def load(self) -> dict[str, Any]:
        """auth.json as a usable record. A file that cannot be read is treated as signed out (and kept by save()
        as a backup), never as a crash in every command that checks the sign-in."""
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}                                 # a list or a bare string holds no account either
        if not isinstance(data.get("active"), str) or not data["active"]:
            data["active"] = None
        if not isinstance(data.get("accounts"), dict):
            data["accounts"] = {}
        return data

    def _write_private(self, path: Path, text: str) -> None:
        _osutil.atomic_write_text(path, text, private=True, fsync=True)

    def save(self, data: dict[str, Any]) -> None:
        self._keep_unreadable()
        self._write_private(self.path, json.dumps(data, indent=1) + "\n")

    def _keep_unreadable(self) -> None:
        """A file that cannot be read as an object may still hold keys the person can recover: move it aside
        instead of writing over it."""
        try:
            readable = isinstance(json.loads(self.path.read_text(encoding="utf-8")), dict)
        except FileNotFoundError:
            return
        except (OSError, ValueError):
            readable = False
        if readable:
            return
        backup = self.path.with_name(f"{self.path.name}.unreadable-{int(time.time())}")
        try:
            os.replace(self.path, backup)
        except OSError:
            pass

    def host_id(self) -> str:
        """Opaque, stable, per-install ID (urn:uuid form), created once before the first sign-in."""
        path = self.root / "host_id"
        try:
            value = path.read_text(encoding="utf-8").strip()
            if value.startswith("urn:uuid:"):
                return value
        except FileNotFoundError:
            pass
        with self._locked():
            try:
                value = path.read_text(encoding="utf-8").strip()
                if value.startswith("urn:uuid:"):
                    return value
            except FileNotFoundError:
                pass
            value = f"urn:uuid:{uuid.uuid4()}"
            self._write_private(path, value + "\n")
            return value

    def active(self) -> dict[str, Any] | None:
        data = self.load()
        sub = data.get("active")
        acct = data["accounts"].get(sub) if isinstance(sub, str) and sub else None
        return acct if isinstance(acct, dict) else None

    def has_login(self) -> bool:
        acct = self.active()
        return bool(acct and acct.get("refresh_token") and acct.get("plan_usage"))

    def api_keys(self) -> dict[str, str]:
        """API keys saved with `umivo login <provider>`, each under the name of the environment variable it
        stands in for (OPENAI_API_KEY, ANTHROPIC_API_KEY, ...)."""
        try:
            keys = self.load().get("api_keys")
        except (OSError, ValueError):
            return {}
        return {k: v for k, v in keys.items() if isinstance(v, str) and v} if isinstance(keys, dict) else {}

    def set_api_key(self, name: str, value: str | None) -> bool:
        """Save a key under *name*, or remove it with None. Returns whether anything changed."""
        with self._locked():
            data = self.load()
            keys = data.get("api_keys") if isinstance(data.get("api_keys"), dict) else {}
            if value is None and name not in keys:
                return False
            if value is None:
                keys.pop(name)
            else:
                keys[name] = value
            data["api_keys"] = keys
            self.save(data)
            return True

    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        """Serialize refreshes across processes: refresh tokens rotate, and a race invalidates one of them."""
        with _osutil.file_lock(self.root / "auth.lock", exclusive=True, blocking=True):
            yield

    def access_token(self, force_refresh: bool = False, timeout: float = 60) -> str:
        """A valid access token for the active account, refreshing it when it is near expiry (or when forced)."""
        acct = self.active()
        if not acct or not acct.get("refresh_token"):
            raise NeedLogin("not signed in with ChatGPT; run `umivo login`")
        tok = acct.get("access_token")
        if (not force_refresh and isinstance(tok, str) and tok
                and _as_finite_float(acct.get("expires_at")) - REFRESH_MARGIN_S > time.time()):
            return tok
        seen = tok
        with self._locked():
            data = self.load()                       # another process may have refreshed while we waited
            sub = data.get("active")
            acct = data["accounts"].get(sub) if isinstance(sub, str) and sub else None
            if not isinstance(acct, dict) or not acct.get("refresh_token") or not acct.get("client_id"):
                raise NeedLogin("not signed in with ChatGPT; run `umivo login`")
            cur = acct.get("access_token")
            fresh = (isinstance(cur, str) and bool(cur)
                     and _as_finite_float(acct.get("expires_at")) - REFRESH_MARGIN_S > time.time())
            if fresh and (not force_refresh or cur != seen):
                return cur
            try:
                token = post_form(f"{auth_base()}/api/accounts/oauth/token", {
                    "grant_type": "refresh_token", "client_id": acct["client_id"],
                    "refresh_token": acct["refresh_token"], "resource": RESOURCE},
                    timeout=timeout)                # no scope: keep the grant
            except urllib.error.HTTPError as exc:
                code = error_code(_read_http_error(exc))
                if code in TERMINAL_REFRESH_ERRORS:
                    _clear_tokens(acct)
                    self.save(data)
                    raise NeedLogin(f"the ChatGPT sign-in is no longer valid ({code}); run `umivo login`") from None
                raise AuthError(f"token refresh failed (HTTP {exc.code}, {code or 'no error code'})") from None
            except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
                raise AuthError(f"token refresh failed ({exc.__class__.__name__})") from None
            _apply_token_response(acct, token)
            self.save(data)
            return acct["access_token"]


def _clear_tokens(acct: dict[str, Any]) -> None:
    for key in ("access_token", "refresh_token", "id_token", "expires_at"):
        acct.pop(key, None)


def _apply_token_response(acct: dict[str, Any], token: dict[str, Any]) -> None:
    """Replace access token, expiry, scopes and (rotated) refresh token together."""
    if not isinstance(token, dict):
        raise AuthError("token response is not a JSON object")
    for field in ("access_token", "refresh_token"):
        val = token.get(field)
        if not isinstance(val, str) or not val:
            raise AuthError(f"token response is missing {field}")
    ttl = _as_finite_float(token.get("expires_in"), default=-1.0)
    if ttl <= 0:
        raise AuthError("token response is missing expires_in")
    scopes = str(token.get("scope") or "").split() or acct.get("scopes") or []
    acct.update(access_token=token["access_token"], refresh_token=token["refresh_token"],
                token_type=token.get("token_type") or "Bearer", expires_at=time.time() + ttl,
                scopes=scopes, plan_usage=PLAN_SCOPE in scopes, saved_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
    if isinstance(token.get("id_token"), str) and token["id_token"]:
        acct["id_token"] = token["id_token"]


# ----------------------------------------------------------------------------------------------------------------- #
class _Callback:
    """Loopback listener for the browser redirect. It is started before the browser opens."""

    def __init__(self, state: str, port: int) -> None:
        self.state = state
        self.result: dict[str, str] = {}
        self.done = threading.Event()
        self._lock = threading.Lock()
        self._claimed = False
        cb = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a: Any) -> None:
                pass

            def _page(self, status: int, text: str) -> None:
                body = (f"<!doctype html><meta charset=utf-8><title>Umivo</title>"
                        f"<body style='font-family:system-ui;padding:3em'><p>{text}</p></body>").encode()
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Pragma", "no-cache")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                url = urllib.parse.urlsplit(self.path)
                if url.path != CALLBACK_PATH:
                    self._page(404, "Not found.")
                    return
                q = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
                if not _const_eq(q.get("state", ""), cb.state):   # validate state before anything else
                    self._page(400, "This sign-in link does not match the pending Umivo sign-in.")
                    return
                with cb._lock:
                    if cb._claimed:
                        self._page(400, "This sign-in has already been completed.")
                        return
                    cb._claimed = True
                    if q.get("error"):
                        cb.result = q
                        status, msg = 400, "ChatGPT was not connected. You can close this window."
                    elif not q.get("code"):
                        cb.result = {"error": "missing_code"}
                        status, msg = 400, "The callback did not contain an authorization code."
                    else:
                        cb.result = q
                        status, msg = 200, "Signed in. You can close this window and return to the terminal."
                try:
                    self._page(status, msg)
                finally:
                    cb.done.set()

        try:
            self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        except OSError:
            if port == 0:
                raise
            self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)   # only the port may vary
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def redirect_uri(self) -> str:
        return f"http://127.0.0.1:{self.port}{CALLBACK_PATH}"   # 127.0.0.1, never localhost

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def check_id_token(id_token: str, client_id: str, nonce: str) -> dict[str, Any]:
    """Validate the ID token's claims. It comes straight from the token endpoint over TLS, which OpenID Connect Core
    (3.1.3.7) accepts in place of checking the signature; the standard library has no RS256 verifier."""
    claims = jwt_claims(id_token)
    aud = claims.get("aud")
    if claims.get("iss") != auth_base():
        raise AuthError("ID token issuer does not match")
    if client_id not in (aud if isinstance(aud, list) else [aud]):
        raise AuthError("ID token audience does not match the issued client ID")
    exp = _as_finite_float(claims.get("exp"), default=-1.0)
    if exp < time.time() - 60:
        raise AuthError("ID token has expired")
    claim_nonce = claims.get("nonce")
    if not isinstance(claim_nonce, str) or not _const_eq(claim_nonce, nonce):
        raise AuthError("ID token nonce does not match this sign-in")
    if not isinstance(claims.get("sub"), str) or not claims["sub"]:
        raise AuthError("ID token has no subject")
    return claims


def login(store: Store, *, new_account: bool = False, port: int = DEFAULT_PORT,
          open_browser: Callable[[str], Any] | None = None, notify: Callable[[str], Any] = print,
          timeout: float = 600) -> tuple[dict[str, Any], bool]:
    """Run the browser sign-in. Returns (account record, first_sign_in)."""
    host_id = store.host_id()
    existing = None if new_account else store.active()
    reauth = bool(existing and existing.get("client_id"))
    client_id = existing["client_id"] if reauth else DYNAMIC_CLIENT_ID
    verifier = b64url(secrets.token_bytes(32))
    state, nonce = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    cb = _Callback(state, port)
    try:
        params = {"client_id": client_id, "response_type": "code", "redirect_uri": cb.redirect_uri,
                  "scope": SCOPE, "resource": RESOURCE, "state": state, "nonce": nonce,
                  "code_challenge": b64url(hashlib.sha256(verifier.encode()).digest()),
                  "code_challenge_method": "S256", "ext_agent_host_id": host_id}
        if reauth:
            if existing.get("email"):
                params["login_hint"] = existing["email"]
        else:
            params["agent_name_hint"] = AGENT_NAME          # first registration only
        url = f"{auth_base()}/api/accounts/authorize?{urllib.parse.urlencode(params)}"
        notify(f"Continue with ChatGPT in your browser. If it does not open, visit:\n{url}")
        if open_browser is None:
            import webbrowser
            open_browser = webbrowser.open
        open_browser(url)
        if not cb.done.wait(timeout):
            raise AuthError("timed out waiting for the browser sign-in")
        result = cb.result
    finally:
        cb.close()
    if result.get("error"):
        raise AuthError(f"ChatGPT sign-in was not completed ({result['error']})")
    issued = result.get("client_id")
    if reauth:
        if issued and issued != client_id:
            raise AuthError("the callback returned a different client ID than this registration; not saved")
        issued = client_id
    elif not issued or issued == DYNAMIC_CLIENT_ID:
        raise AuthError("registration incomplete: the callback did not contain an issued client ID")
    try:
        token = post_form(f"{auth_base()}/api/accounts/oauth/token", {
            "grant_type": "authorization_code", "client_id": issued, "code": result["code"],
            "code_verifier": verifier, "redirect_uri": cb.redirect_uri, "resource": RESOURCE})
    except urllib.error.HTTPError as exc:
        code = error_code(_read_http_error(exc))
        raise AuthError(f"code exchange failed (HTTP {exc.code}, {code or 'no error code'}); run `umivo login` again") from None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        raise AuthError(f"code exchange failed ({exc.__class__.__name__}); run `umivo login` again") from None
    if not isinstance(token, dict) or not isinstance(token.get("id_token"), str) or not token["id_token"]:
        raise AuthError("token response did not contain an ID token")
    claims = check_id_token(token["id_token"], issued, nonce)
    if reauth and existing.get("subject") and claims["sub"] != existing["subject"]:
        raise AuthError("signed in as a different account; use `umivo login --new-account` to add it")
    with store._locked():
        data = store.load()
        prev = data["accounts"].get(claims["sub"])
        acct = prev if isinstance(prev, dict) else {}
        first = not acct.get("client_id")
        acct.update(subject=claims["sub"], email=claims.get("email"), issuer=claims.get("iss"),
                    client_id=issued, ext_agent_host_id=host_id)
        _apply_token_response(acct, token)
        data["accounts"][claims["sub"]] = acct
        data["active"] = claims["sub"]
        store.save(data)
    return acct, first


def logout(store: Store) -> bool:
    """Revoke the refresh token, then clear the tokens. Keeps the issued client ID and the host ID.
    Returns whether revocation was confirmed."""
    data = store.load()
    sub = data.get("active")
    acct = data["accounts"].get(sub) if isinstance(sub, str) and sub else None
    if not isinstance(acct, dict) or not acct.get("refresh_token"):
        return True
    refresh_token = acct["refresh_token"]
    client_id = acct.get("client_id")
    base = auth_base()
    revoked = False
    endpoint: str | None = None
    if isinstance(client_id, str) and client_id:
        for attempt in range(3):
            try:
                if endpoint is None:
                    discovery = get_json(f"{base}/.well-known/openid-configuration")
                    cand = discovery.get("revocation_endpoint") if isinstance(discovery, dict) else None
                    if not _valid_auth_endpoint(cand, base):
                        break
                    endpoint = cand
                post_form(endpoint, {"token": refresh_token, "token_type_hint": "refresh_token",
                                     "client_id": client_id})
                revoked = True
                break
            except urllib.error.HTTPError as exc:
                if exc.code < 500:
                    break
            except (urllib.error.URLError, TimeoutError, OSError, ValueError, KeyError):
                pass
            if attempt < 2:
                time.sleep(1.0 * (attempt + 1))
    with store._locked():
        fresh = store.load()
        target = fresh["accounts"].get(sub)
        if isinstance(target, dict):
            _clear_tokens(target)
            store.save(fresh)
    return revoked


def list_models(token: str, api_base: str = RESOURCE, timeout: float = 5) -> list[dict[str, Any]]:
    """Models this credential may use, in the server's order. Plan sign-in returns {"models": [...]} with slug,
    display_name and visibility (show only "list"); an API key returns the standard {"data": [{"id": ...}]}."""
    data = get_json(f"{api_base.rstrip('/')}/models", token, timeout=timeout)
    if not isinstance(data, dict):
        return []
    if isinstance(data.get("models"), list):
        return [{"slug": m.get("slug"), "name": m.get("display_name") or m.get("slug")}
                for m in data["models"] if isinstance(m, dict) and m.get("visibility", "list") == "list" and m.get("slug")]
    raw_default = data.get("default_model")
    top_default = raw_default.strip().lower() if isinstance(raw_default, str) and raw_default.strip() else ""
    out: list[dict[str, Any]] = []
    for m in data.get("data") or []:
        if not isinstance(m, dict) or not m.get("id"):
            continue
        mid = str(m.get("id"))
        item: dict[str, Any] = {"slug": mid, "name": mid}
        raw_badge = m.get("umivo_badge")
        if isinstance(raw_badge, str) and raw_badge.strip():
            item["badge"] = raw_badge.strip()[:32]
        if m.get("umivo_default") is True or (top_default and mid.strip().lower() == top_default):
            item["default"] = True
        out.append(item)
    return out


# ---- Google Cloud (Vertex AI) -------------------------------------------------------------------------------------- #
# Vertex AI takes no API key: requests carry an access token from the person's Google sign-in (Application Default
# Credentials: `gcloud auth application-default login`, a service account's file, or the metadata server of a Google
# machine). Google's own library reads and refreshes it; it is an optional dependency, imported only here, so that
# this module still imports with nothing but the standard library.
GOOGLE_INSTALL = "Vertex AI needs Google's sign-in library: pip install 'umivo[vertex]'"
GOOGLE_LOGIN = "Not signed in to Google Cloud. Run `gcloud auth application-default login`."
GOOGLE_SCOPES = ("https://www.googleapis.com/auth/cloud-platform",)
_google: dict[str, Any] = {}
_google_lock = threading.Lock()
_google_refresh_lock = threading.Lock()


def google_credentials_file() -> Path | None:
    """Where Application Default Credentials are kept on this machine, when they are; None on a Google machine that
    has only its metadata server."""
    named = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
    if named:
        return Path(named).expanduser()
    if os.environ.get("CLOUDSDK_CONFIG"):
        root = Path(os.environ["CLOUDSDK_CONFIG"])
    elif os.name == "nt":
        root = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "gcloud"
    else:
        root = Path.home() / ".config" / "gcloud"
    found = root / "application_default_credentials.json"
    return found if found.is_file() else None


def google_installed() -> bool:
    """Whether Google's sign-in library is there to import (`umivo[vertex]`), without importing it."""
    try:
        return importlib.util.find_spec("google.auth") is not None
    except (ImportError, ValueError):       # no "google" package at all, or one without a spec
        return False


def google_problem() -> str | None:
    """Why there is no Google sign-in to use, in words for the person; None when there seems to be one. Reads files
    only: whether the sign-in still works is learned when a token is asked for."""
    if not google_installed():
        return GOOGLE_INSTALL
    creds_file = google_credentials_file()
    if os.environ.get("GOOGLE_APPLICATION_CREDENTIALS") and (creds_file is None or not creds_file.is_file()):
        return f"GOOGLE_APPLICATION_CREDENTIALS names {creds_file}, which does not exist."
    return None if creds_file else GOOGLE_LOGIN


def google_token(force_refresh: bool = False) -> str:
    """An access token from the Google sign-in, refreshed when it is about to expire (they last an hour) or when
    *force_refresh* (the service refused the last one). NeedLogin when there is none to use; AuthError when Google
    could not be reached, which is worth retrying."""
    try:
        import google.auth
        import google.auth.exceptions
        import google.auth.transport.requests
    except ImportError:
        raise NeedLogin(GOOGLE_INSTALL) from None
    with _google_lock:
        creds = _google.get("credentials")
        seen = creds.token if creds is not None else None
        if not force_refresh and creds is not None and creds.valid and seen:
            return str(seen)
    with _google_refresh_lock:
        with _google_lock:
            creds = _google.get("credentials")
        cur = creds.token if creds is not None else None
        if creds is not None and creds.valid and cur and (not force_refresh or cur != seen):
            return str(cur)
        try:
            if creds is None:
                creds, _ = google.auth.default(scopes=list(GOOGLE_SCOPES))
                with _google_lock:
                    _google["credentials"] = creds
            if force_refresh or not creds.valid or not creds.token:
                creds.refresh(google.auth.transport.requests.Request())
        except google.auth.exceptions.DefaultCredentialsError:
            raise NeedLogin(GOOGLE_LOGIN) from None
        except google.auth.exceptions.RefreshError as exc:
            with _google_lock:
                _google.clear()             # a revoked or expired sign-in: read it again once the person renews it
            raise NeedLogin(f"The Google sign-in could not be refreshed ({exc}). Run "
                            "`gcloud auth application-default login`.") from None
        except google.auth.exceptions.TransportError as exc:
            raise AuthError(f"Google's sign-in service could not be reached: {exc}") from None
        if not creds.token:
            raise AuthError("Google sign-in returned an empty access token")
        return str(creds.token)
