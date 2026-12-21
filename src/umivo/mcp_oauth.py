"""OAuth for MCP servers reached over HTTP: the first call that gets a 401 signs in, and the token is renewed by itself.

A server that wants OAuth answers 401 with `WWW-Authenticate: Bearer resource_metadata="..."`. The call that got it
opens the person's browser (`umivo mcp login NAME` does the same on request; UMIVO_MCP_AUTOLOGIN=0 leaves it to
that command), and later calls use and renew the tokens without anyone being asked. The sign-in follows the
MCP authorization spec: find the server's authorization server (RFC 9728, then RFC 8414), register a public client
there (RFC 7591) unless config.json gives a client_id, send the person's browser through the authorization code flow
with PKCE (RFC 7636) and a loopback redirect, and keep the tokens in ~/.umivo/mcp-oauth.json (mode 0600).

    "docs": {"url": "https://example.com/mcp",
             "oauth": {"client_id": "...", "client_secret": "${SECRET}", "scope": "mcp"}}

"oauth" is optional: it is only for a server that does not allow registering a client. A server with an
`Authorization` header of its own in config.json never uses this. Standard library only.
"""
from __future__ import annotations

import contextlib
import hashlib
import http.client
import http.server
import json
import math
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any, Callable, Iterator

from umivo import __version__
from umivo.runtime import auth, osutil

STORE = "mcp-oauth.json"
SKEW_S = 60.0                                      # renew a token this long before it expires
CLIENT_NAME = "umivo"
FALLBACK_CLIENT_NAMES = ("Codex",)                 # some servers (e.g. Figma) allowlist known MCP client names on DCR
_MAX_OAUTH_JSON_BYTES = 2 * 1024 * 1024
_MAX_OAUTH_ERR_BYTES = 65536
_DISALLOWED_URL_SCHEMES = frozenset({"file", "javascript"})


class OAuthError(Exception):
    """What went wrong signing in or renewing a token, in words for whoever ran the command."""


# ---- the token file ----------------------------------------------------------------------------------------------- #
def store_path() -> Path:
    return auth.home() / STORE


def _load() -> dict[str, Any]:
    try:
        data = json.loads(store_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save(data: dict[str, Any]) -> None:
    osutil.atomic_write_text(store_path(), json.dumps(data, indent=1) + "\n", private=True, fsync=True)


_held = threading.local()


@contextlib.contextmanager
def _locked() -> Iterator[None]:
    """One process at a time renews or signs in: a rotating refresh token can be used once, and two calls that both
    find no sign-in should open the browser once. The second finds what the first saved."""
    if getattr(_held, "depth", 0):                         # this thread has it: re-locking on a second descriptor would wait
        yield                                              # for itself
        return
    path = store_path().with_name("mcp-oauth.lock")
    with osutil.file_lock(path, exclusive=True, blocking=True):
        _held.depth = 1
        try:
            yield
        finally:
            _held.depth = 0


def _is_finite_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _fresh(saved: dict[str, Any]) -> bool:
    """Whether a saved token is good for use now: no expiry is known, or it is not near."""
    expires = saved.get("expires_at")
    return not _is_finite_number(expires) or float(expires) - time.time() > SKEW_S


def entry(name: str, url: str) -> dict[str, Any] | None:
    """The saved sign-in for this server; none if it was made for another URL (the server was changed)."""
    found = _load().get(name)
    return found if isinstance(found, dict) and found.get("url") == url and found.get("access_token") else None


def forget(name: str) -> bool:
    with _locked():
        data = _load()
        if name not in data:
            return False
        del data[name]
        _save(data)
        return True


def _validate_endpoint_url(raw: Any, label: str) -> str:
    """Reject malformed URLs, control chars, and file:// or javascript: schemes."""
    if not isinstance(raw, str):
        raise OAuthError(f"{label} must be a URL")
    clean = raw.strip()
    if not clean or any(ch.isspace() or ord(ch) < 32 for ch in clean):
        raise OAuthError(f"{label} is not a valid URL")
    try:
        parsed = urllib.parse.urlsplit(clean)
        _ = parsed.port
    except ValueError:
        raise OAuthError(f"{label} is not a valid URL") from None
    scheme = parsed.scheme.lower()
    if scheme in _DISALLOWED_URL_SCHEMES:
        raise OAuthError(f"{label} uses a disallowed URL scheme ({scheme})")
    return clean


# ---- http --------------------------------------------------------------------------------------------------------- #
def _fetch(url: str, form: dict[str, str] | None = None, js: dict[str, Any] | None = None,
           headers: dict[str, str] | None = None, timeout: float = 30.0) -> tuple[int, Any, Any]:
    """(status, response headers, parsed JSON or None). An HTTP error status is returned, not raised."""
    clean_url = _validate_endpoint_url(url, "OAuth endpoint")
    head = {"Accept": "application/json", "User-Agent": f"umivo/{__version__}", **(headers or {})}
    body = None
    if form is not None:
        body, head["Content-Type"] = urllib.parse.urlencode(form).encode(), "application/x-www-form-urlencoded"
    elif js is not None:
        body, head["Content-Type"] = json.dumps(js).encode(), "application/json"
    req = urllib.request.Request(clean_url, data=body, headers=head, method="POST" if body is not None else "GET")
    try:
        with auth._http_opener().open(req, timeout=timeout) as resp:
            status, hdrs, raw = resp.status, resp.headers, auth.read_bounded(resp, _MAX_OAUTH_JSON_BYTES)
    except urllib.error.HTTPError as exc:
        status, hdrs = exc.code, exc.headers
        raw = exc.read(_MAX_OAUTH_ERR_BYTES) if exc.fp is not None else b""
    except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError, ValueError) as exc:
        raise OAuthError(f"could not reach {clean_url} ({getattr(exc, 'reason', exc)})") from None
    try:
        parsed = json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        parsed = None
    return status, hdrs, parsed


def _problem(what: str, status: int, body: Any) -> OAuthError:
    detail = ""
    if isinstance(body, dict):
        detail = ": " + " - ".join(str(body[k]) for k in ("error", "error_description") if body.get(k))
    return OAuthError(f"{what} answered HTTP {status}{detail}")


# ---- discovery ---------------------------------------------------------------------------------------------------- #
def challenge(url: str) -> str:
    """The server's `WWW-Authenticate` header, from a request that carries no credentials."""
    ping = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {},
        "clientInfo": {"name": "umivo", "version": __version__}}}
    status, hdrs, _ = _fetch(url, js=ping, headers={"Accept": "application/json, text/event-stream"})
    if status != 401:
        raise OAuthError(f"the server answered HTTP {status} without credentials, so it does not ask for a sign-in")
    return str(hdrs.get("WWW-Authenticate") or "")


def _param(header: str, key: str) -> str | None:
    found = re.search(rf'{key}="([^"]*)"', header)
    return found.group(1) if found else None


def discover(url: str, header: str = "") -> dict[str, Any]:
    """Where to sign in: {"issuer", "authorization_endpoint", "token_endpoint", "registration_endpoint", "scope"}."""
    _validate_endpoint_url(url, "MCP server URL")
    parts = urllib.parse.urlparse(url)
    root, path = f"{parts.scheme}://{parts.netloc}", parts.path.rstrip("/")
    rm_raw = _param(header, "resource_metadata")
    rm_url: str | None = None
    if rm_raw:
        try:
            rm_url = _validate_endpoint_url(rm_raw, "resource_metadata")
        except OAuthError:
            rm_url = None
    resource = [u for u in (rm_url,
                            f"{root}/.well-known/oauth-protected-resource{path}" if path else None,
                            f"{root}/.well-known/oauth-protected-resource") if u]
    issuer, scopes = root, []                                # a server without resource metadata is its own issuer
    for candidate in resource:
        status, _, meta = _fetch(candidate)
        if status == 200 and isinstance(meta, dict) and meta.get("authorization_servers"):
            raw_issuer = str(meta["authorization_servers"][0]).rstrip("/")
            issuer = _validate_endpoint_url(raw_issuer, "OAuth issuer")
            scopes = [str(s) for s in meta.get("scopes_supported") or []]
            break
    ip = urllib.parse.urlparse(issuer)
    iroot, ipath = f"{ip.scheme}://{ip.netloc}", ip.path.rstrip("/")
    urls = [f"{iroot}/.well-known/{kind}{ipath}" for kind in ("oauth-authorization-server", "openid-configuration")]
    urls += [f"{iroot}/.well-known/oauth-authorization-server", f"{issuer}/.well-known/openid-configuration"]
    for candidate in dict.fromkeys(urls):
        status, _, meta = _fetch(candidate)
        if status == 200 and isinstance(meta, dict) and meta.get("authorization_endpoint") \
                and meta.get("token_endpoint"):
            methods = meta.get("code_challenge_methods_supported")
            if methods is not None and "S256" not in methods:
                raise OAuthError(f"{issuer} does not support PKCE with S256, which the sign-in needs")
            auth_ep = _validate_endpoint_url(meta["authorization_endpoint"], "authorization_endpoint")
            token_ep = _validate_endpoint_url(meta["token_endpoint"], "token_endpoint")
            reg_raw = meta.get("registration_endpoint")
            reg_ep = _validate_endpoint_url(reg_raw, "registration_endpoint") if reg_raw else None
            return {"issuer": issuer, "authorization_endpoint": auth_ep,
                    "token_endpoint": token_ep,
                    "registration_endpoint": reg_ep,
                    "scope": _param(header, "scope") or " ".join(scopes)}
    raise OAuthError(f"found no OAuth server for {url}; looked at {issuer}")


# ---- sign in ------------------------------------------------------------------------------------------------------ #
class _Callback(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        query = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
        if (parsed.path == "/callback" and ("code" in query or "error" in query)
                and self.server.result is None):            # type: ignore[attr-defined]
            self.server.result = query                     # type: ignore[attr-defined]
        body = b"Umivo: sign-in finished. You can close this tab."
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: Any) -> None:
        pass


def login(name: str, spec: dict[str, Any], *, open_browser: bool = True, port: int = 0, timeout: float = 300.0,
          say: Callable[[str], None] = print, header: str | None = None,
          on_url: Callable[[str], None] | None = None) -> dict[str, Any]:
    """Sign in to the server called *name* and save the tokens. Returns what was saved, without the tokens.
    *header* is the `WWW-Authenticate` the server already sent; without it one is asked for."""
    url = str(spec["url"])
    conf = spec.get("oauth") if isinstance(spec.get("oauth"), dict) else {}
    found = discover(url, challenge(url) if header is None else header)
    scope = str(conf.get("scope") or found["scope"] or "")
    try:
        httpd = http.server.HTTPServer(("127.0.0.1", port), _Callback)
    except OSError as exc:
        raise OAuthError(f"could not listen on 127.0.0.1:{port} for the sign-in ({exc.strerror or exc})") from None
    httpd.result = None                                    # type: ignore[attr-defined]
    redirect = f"http://127.0.0.1:{httpd.server_address[1]}/callback"
    try:
        client_id, secret = str(conf.get("client_id") or ""), expand(conf.get("client_secret") or "")
        if not client_id:
            if not found["registration_endpoint"]:
                raise OAuthError("the server does not allow registering a client; put a client_id under "
                                 f'"oauth" for {name} in config.json')
            preferred = str(conf.get("client_name") or CLIENT_NAME)
            candidates = (preferred,) if conf.get("client_name") else (preferred, *FALLBACK_CLIENT_NAMES)
            status, reg = 0, None
            for candidate in candidates:
                status, _, reg = _fetch(found["registration_endpoint"], js={
                    "client_name": candidate, "redirect_uris": [redirect], "grant_types": ["authorization_code",
                    "refresh_token"], "response_types": ["code"], "token_endpoint_auth_method": "none",
                    **({"scope": scope} if scope else {})})
                if status < 300 and isinstance(reg, dict) and reg.get("client_id"):
                    break
                if status != 403:
                    break
            if status >= 300 or not isinstance(reg, dict) or not reg.get("client_id"):
                raise _problem("the client registration", status, reg)
            client_id, secret = str(reg["client_id"]), str(reg.get("client_secret") or "")
        verifier, state = secrets.token_urlsafe(64), secrets.token_urlsafe(16)
        query = {"response_type": "code", "client_id": client_id, "redirect_uri": redirect, "state": state,
                 "code_challenge": auth.b64url(hashlib.sha256(verifier.encode("ascii")).digest()),
                 "code_challenge_method": "S256", "resource": url, **({"scope": scope} if scope else {})}
        auth_ep = _validate_endpoint_url(found["authorization_endpoint"], "authorization_endpoint")
        link = auth_ep + ("&" if "?" in auth_ep else "?") + urllib.parse.urlencode(query)
        if on_url is not None:
            on_url(link)
        say(f"Sign in to {name} in your browser. If it does not open, visit:\n{link}")
        if open_browser:
            webbrowser.open(link)
        httpd.timeout, deadline = 0.5, time.monotonic() + timeout
        while httpd.result is None and time.monotonic() < deadline:     # type: ignore[attr-defined]
            httpd.handle_request()
        result = httpd.result                              # type: ignore[attr-defined]
    finally:
        httpd.server_close()
    if result is None:
        raise OAuthError(f"no sign-in came back within {timeout:g} seconds")
    if not auth._const_eq(str(result.get("state") or ""), state):
        raise OAuthError("the sign-in came back with the wrong state; try again")
    if "error" in result:
        why = f"{result['error']} {result.get('error_description', '')}".strip()
        raise OAuthError(f"the server refused the sign-in: {why}")
    code = str(result.get("code") or "")
    if not code:
        raise OAuthError("the sign-in came back without an authorization code")
    form = {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect,
            "client_id": client_id, "code_verifier": verifier, "resource": url}
    if secret:
        form["client_secret"] = secret
    status, _, token = _fetch(found["token_endpoint"], form=form)
    if status >= 300 or not isinstance(token, dict) or not token.get("access_token"):
        raise _problem("the token endpoint", status, token)
    saved = {"url": url, "client_id": client_id, "token_endpoint": found["token_endpoint"], "scope": scope,
             **({"client_secret": secret} if secret and not conf.get("client_secret") else {}), **_tokens(token, {})}
    with _locked():
        data = _load()
        data[name] = saved
        _save(data)
    return {k: saved.get(k) for k in ("url", "scope", "expires_at")} | {"refreshable": bool(saved.get("refresh_token"))}


def _tokens(token: dict[str, Any], old: dict[str, Any]) -> dict[str, Any]:
    """The token fields to keep from a token response; a refresh that returns no new refresh token keeps the old."""
    expires = token.get("expires_in")
    return {"access_token": str(token["access_token"]),
            "refresh_token": str(token.get("refresh_token") or old.get("refresh_token") or "") or None,
            "expires_at": time.time() + float(expires) if _is_finite_number(expires) else None}


def expand(value: Any) -> str:
    return re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", lambda m: os.environ.get(m.group(1), ""), str(value))


# ---- using the token ---------------------------------------------------------------------------------------------- #
def refresh(name: str, url: str, spec: dict[str, Any] | None = None) -> str | None:
    """Trade the refresh token for a new access token and save it. None if there is nothing to refresh with or the
    server refuses (the person must sign in again)."""
    data = _load()
    saved = data.get(name)
    if not isinstance(saved, dict) or saved.get("url") != url or not saved.get("refresh_token"):
        return None
    conf = (spec or {}).get("oauth") if isinstance((spec or {}).get("oauth"), dict) else {}
    secret = expand(conf.get("client_secret") or "") or str(saved.get("client_secret") or "")
    form = {"grant_type": "refresh_token", "refresh_token": saved["refresh_token"], "client_id": saved["client_id"],
            "resource": url, **({"client_secret": secret} if secret else {})}
    try:
        status, _, token = _fetch(saved["token_endpoint"], form=form)
    except OAuthError:
        return None
    if status >= 300 or not isinstance(token, dict) or not token.get("access_token"):
        return None
    data[name] = {**saved, **_tokens(token, saved)}
    _save(data)
    return str(data[name]["access_token"])


def access_token(name: str, url: str, spec: dict[str, Any] | None = None) -> str | None:
    """A bearer token for this server that should still work, renewed first if it is about to expire."""
    saved = entry(name, url)
    if saved is None:
        return None
    if _fresh(saved):
        return str(saved["access_token"])
    with _locked():
        saved = entry(name, url)                           # another call may have renewed it while this one waited
        if saved is None:
            return None
        return str(saved["access_token"]) if _fresh(saved) else refresh(name, url, spec)


def renew(name: str, url: str, spec: dict[str, Any], stale: str | None, header: str,
          say: Callable[[str], None], signin: bool = True) -> str | None:
    """A token to try again with after the server answered 401 to *stale* (None: no token was sent). Another call's
    new token if there is one, else a renewed one, else, when allowed, a new sign-in. None if nothing works."""
    with _locked():
        saved = entry(name, url)
        if saved is not None and saved["access_token"] != stale and _fresh(saved):
            return str(saved["access_token"])
        token = refresh(name, url, spec)
        if token or not signin:
            return token
        login(name, spec, say=say, header=header)
        saved = entry(name, url)
        return str(saved["access_token"]) if saved else None
