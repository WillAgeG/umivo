"""`umivo mcp login`: an MCP server that asks for OAuth, against a fake one on localhost (no real network)."""
from __future__ import annotations

import json
import stat
import threading
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from umivo import cli, mcp_oauth, session


class FakeServer:
    """The MCP endpoint and its authorization server in one: tokens are tok-1, tok-2... and refresh_token rt-N."""

    def __init__(self) -> None:
        self.issued = 0
        self.valid: set[str] = set()
        self.expires_in = 3600
        self.refresh_ok = True
        self.registered: list[dict] = []
        self.allowed_client_names: set[str] | None = None
        self.token_forms: list[dict] = []
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.url = self.base + "/mcp"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def _handler(self):
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def send(self, status, body=None, extra=None):
                raw = json.dumps(body).encode() if body is not None else b""
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                for k, v in (extra or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                parsed = urllib.parse.urlparse(self.path)
                q = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
                if parsed.path == "/.well-known/oauth-protected-resource/mcp":
                    self.send(200, {"resource": fake.url, "authorization_servers": [fake.base + "/oauth"],
                                    "scopes_supported": ["mcp"]})
                elif parsed.path == "/.well-known/oauth-authorization-server/oauth":
                    self.send(200, {"issuer": fake.base + "/oauth", "authorization_endpoint": fake.base + "/authorize",
                                    "token_endpoint": fake.base + "/token", "registration_endpoint": fake.base + "/reg",
                                    "code_challenge_methods_supported": ["S256"]})
                elif parsed.path == "/authorize":     # the person's browser: approve at once, go back to the redirect
                    back = q["redirect_uri"] + "?" + urllib.parse.urlencode({"code": "code-1", "state": q["state"]})
                    self.send(302, None, {"Location": back})
                else:
                    self.send(404, {})

            def do_POST(self):
                raw = self.rfile.read(int(self.headers["Content-Length"]))
                if self.path == "/reg":
                    body = json.loads(raw)
                    fake.registered.append(body)
                    if fake.allowed_client_names is not None and body.get("client_name") not in fake.allowed_client_names:
                        self.send(403, {"error": "forbidden"})
                        return
                    self.send(201, {"client_id": "client-1"})
                elif self.path == "/token":
                    form = {k: v[0] for k, v in urllib.parse.parse_qs(raw.decode()).items()}
                    fake.token_forms.append(form)
                    if form["grant_type"] == "refresh_token" and not fake.refresh_ok:
                        return self.send(400, {"error": "invalid_grant"})
                    fake.issued += 1
                    fake.valid.add(f"tok-{fake.issued}")
                    self.send(200, {"access_token": f"tok-{fake.issued}", "refresh_token": f"rt-{fake.issued}",
                                    "expires_in": fake.expires_in})
                else:
                    m = json.loads(raw)
                    token = (self.headers.get("Authorization") or "").removeprefix("Bearer ")
                    if token not in fake.valid:
                        return self.send(401, {"error": "invalid_token"}, {
                            "WWW-Authenticate": f'Bearer resource_metadata="{fake.base}/.well-known/'
                                                'oauth-protected-resource/mcp", scope="mcp"'})
                    if m["method"] == "initialize":
                        self.send(200, {"jsonrpc": "2.0", "id": m["id"], "result": {"protocolVersion": "2025-06-18"}})
                    elif "id" not in m:
                        self.send(202)
                    else:
                        self.send(200, {"jsonrpc": "2.0", "id": m["id"], "result": {"tools": [
                            {"name": "search", "description": "Search."}]}})

        return Handler

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def fake(monkeypatch):
    server = FakeServer()
    # The browser: opens the authorization link, which approves and redirects to umivo's loopback listener.
    monkeypatch.setattr(mcp_oauth.webbrowser, "open", lambda link: threading.Thread(
        target=lambda: urllib.request.urlopen(link, timeout=10).read(), daemon=True).start() or True)
    yield server
    server.close()


def test_the_first_call_signs_in_by_itself_and_the_token_is_then_used_and_renewed(fake, capsys):
    assert cli.main(["mcp", "add", "docs", "--url", fake.url]) == 0
    capsys.readouterr()
    assert cli.main(["mcp", "tools", "docs", "--timeout", "20"]) == 0       # no login command: the 401 starts it
    out, err = capsys.readouterr()
    assert out == "search  Search.\n" and "Sign in to docs in your browser" in err   # the link is on stderr
    assert fake.registered[0]["token_endpoint_auth_method"] == "none" and fake.registered[0]["redirect_uris"]
    form = fake.token_forms[0]
    assert form["grant_type"] == "authorization_code" and form["code_verifier"] and form["resource"] == fake.url
    path = mcp_oauth.store_path()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert "tok-1" not in json.dumps(session.load_settings())          # config.json never holds a token

    assert cli.main(["mcp", "tools", "docs"]) == 0 and capsys.readouterr().out == "search  Search.\n"
    assert fake.issued == 1                                            # the saved token was used: no second sign-in
    assert cli.main(["mcp", "list"]) == 0 and "(signed in)" in capsys.readouterr().out

    saved = json.loads(path.read_text())
    saved["docs"]["expires_at"] = 1                                    # about to expire: renewed before the call
    path.write_text(json.dumps(saved))
    assert cli.main(["mcp", "tools", "docs"]) == 0
    assert fake.token_forms[-1] == {"grant_type": "refresh_token", "refresh_token": "rt-1", "client_id": "client-1",
                                    "resource": fake.url}
    assert json.loads(path.read_text())["docs"]["access_token"] == "tok-2"

    fake.valid.discard("tok-2")                                        # revoked early: one refresh and a retry
    assert cli.main(["mcp", "tools", "docs"]) == 0
    assert json.loads(path.read_text())["docs"]["access_token"] == "tok-3"

    fake.valid.clear()
    fake.refresh_ok = False                                            # the refresh token is refused too: sign in again
    assert cli.main(["mcp", "tools", "docs", "--timeout", "20"]) == 0
    assert json.loads(path.read_text())["docs"]["access_token"] == "tok-4"

    assert cli.main(["mcp", "logout", "docs"]) == 0 and "docs" not in json.loads(path.read_text())


def test_autologin_can_be_turned_off_and_login_still_works(fake, capsys, monkeypatch):
    monkeypatch.setenv("UMIVO_MCP_AUTOLOGIN", "0")
    assert cli.main(["mcp", "add", "docs", "--url", fake.url]) == 0
    assert cli.main(["mcp", "tools", "docs"]) == 1
    assert "run `umivo mcp login docs`" in capsys.readouterr().err and not fake.registered
    assert cli.main(["mcp", "login", "docs", "--timeout", "20"]) == 0
    assert "Signed in to docs" in capsys.readouterr().out
    assert cli.main(["mcp", "tools", "docs"]) == 0


def test_a_401_that_is_not_an_oauth_challenge_does_not_open_a_browser(fake, capsys, monkeypatch):
    opened = []
    monkeypatch.setattr(mcp_oauth.webbrowser, "open", lambda link: opened.append(link))
    monkeypatch.setattr(fake.httpd.RequestHandlerClass, "send", lambda self, status, body=None, extra=None: (
        self.send_response(status), self.send_header("Content-Length", "0"), self.end_headers()))
    assert cli.main(["mcp", "add", "docs", "--url", fake.url]) == 0
    assert cli.main(["mcp", "tools", "docs"]) == 1
    assert "HTTP 401" in capsys.readouterr().err and not opened and not fake.registered


def test_a_token_another_call_just_saved_is_used_instead_of_a_second_refresh(fake):
    assert cli.main(["mcp", "add", "docs", "--url", fake.url]) == 0
    assert cli.main(["mcp", "tools", "docs", "--timeout", "20"]) == 0
    spec = {"url": fake.url}
    token = mcp_oauth.renew("docs", fake.url, spec, stale="an-older-token", header="", say=print, signin=False)
    assert token == "tok-1" and len(fake.token_forms) == 1             # no refresh: it was already newer
    saved = json.loads(mcp_oauth.store_path().read_text())
    saved["docs"]["expires_at"] = 1                                    # an expired token is not "newer", whatever it is
    saved["docs"]["refresh_token"] = "refused"
    mcp_oauth.store_path().write_text(json.dumps(saved))
    fake.refresh_ok = False
    assert mcp_oauth.renew("docs", fake.url, spec, stale=None, header="", say=print, signin=False) is None


def test_a_header_of_the_person_s_own_is_used_instead_of_a_sign_in(fake, capsys, monkeypatch):
    fake.valid.add("mine")
    monkeypatch.setenv("DOCS_TOKEN", "mine")
    assert cli.main(["mcp", "add", "docs", "--url", fake.url, "--header", "Authorization=Bearer ${DOCS_TOKEN}"]) == 0
    assert cli.main(["mcp", "tools", "docs"]) == 0
    assert cli.main(["mcp", "login", "docs"]) == 2
    assert "Authorization header" in capsys.readouterr().err
    assert not mcp_oauth.store_path().exists()


def test_removing_a_server_forgets_its_sign_in(fake):
    assert cli.main(["mcp", "add", "docs", "--url", fake.url]) == 0
    assert cli.main(["mcp", "login", "docs", "--timeout", "20"]) == 0
    assert cli.main(["mcp", "remove", "docs"]) == 0
    assert "docs" not in json.loads(mcp_oauth.store_path().read_text())


def test_a_sign_in_made_for_another_url_is_not_used(fake):
    assert cli.main(["mcp", "add", "docs", "--url", fake.url]) == 0
    assert cli.main(["mcp", "login", "docs", "--timeout", "20"]) == 0
    assert mcp_oauth.entry("docs", fake.url) and mcp_oauth.entry("docs", fake.url + "/other") is None


def test_registration_403_retries_with_compatible_client_name(fake):
    fake.allowed_client_names = {"Codex"}
    assert cli.main(["mcp", "add", "figma", "--url", fake.url]) == 0
    assert cli.main(["mcp", "login", "figma", "--timeout", "20"]) == 0
    assert [r["client_name"] for r in fake.registered] == ["umivo", "Codex"]
    assert cli.main(["mcp", "tools", "figma", "--timeout", "20"]) == 0


@pytest.mark.parametrize(
    "bad_url",
    [
        "file:///etc/passwd",
        "javascript:alert(1)",
        "https://evil.example/\r\nX-Injected: 1",
    ],
)
def test_mcp_oauth_blocks_unsafe_endpoint_urls(bad_url):
    with pytest.raises(mcp_oauth.OAuthError):
        mcp_oauth._validate_endpoint_url(bad_url, "authorization_endpoint")
    with pytest.raises(mcp_oauth.OAuthError):
        mcp_oauth._fetch(bad_url)


def test_mcp_oauth_allows_plain_http_and_custom_hosts():
    assert mcp_oauth._validate_endpoint_url("http://intranet.local/authorize", "authorization_endpoint") == "http://intranet.local/authorize"
    assert mcp_oauth._validate_endpoint_url("https://example.com/authorize", "authorization_endpoint") == "https://example.com/authorize"


def test_mcp_oauth_ignores_bool_and_nan_expires():
    assert mcp_oauth._fresh({"expires_at": True}) is True
    assert mcp_oauth._fresh({"expires_at": float("nan")}) is True
    tok = mcp_oauth._tokens({"access_token": "abc", "expires_in": True}, {})
    assert tok["expires_at"] is None


def test_remotehost_rejects_shell_injection_in_env_keys_and_which(monkeypatch):
    from umivo import remotehost

    monkeypatch.setitem(remotehost._login_paths, "box", "/usr/bin:/bin")
    for bad_key in ("", "1BAD", "FOO=1; id #", "A\nid", "BAD-KEY"):
        with pytest.raises(ValueError):
            remotehost.run("box", "/tmp", ["true"], env={bad_key: "val"})

    for bad_prog in ("", "git; id", "$(id)", "1prog", "../bin/sh"):
        with pytest.raises(ValueError):
            remotehost.which("box", bad_prog)
