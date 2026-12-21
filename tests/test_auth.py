"""Sign in with ChatGPT against a fake OpenAI auth server; the browser is simulated by following the redirect."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import stat
import urllib.parse
import urllib.request

import pytest

from fakes import FakeAuth, signed_in_store
from umivo.runtime import auth


@pytest.fixture()
def fake_auth(monkeypatch):
    srv = FakeAuth()
    monkeypatch.setenv("UMIVO_AUTH_BASE", srv.url)
    yield srv
    srv.close()


def browser(srv, *, client_id="oaiapp_test", state=None, seen=None):
    """Plays the user's browser: records the authorize URL, then lands on the redirect URI."""
    def open_browser(url):
        q = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).items()}
        if seen is not None:
            seen.update(q)
        srv.nonce = q["nonce"]
        params = {"code": "code-1", "state": state or q["state"],
                  "scope": "chatgpt.tokens.use.direct email offline_access openid profile resource.invoke"}
        if client_id:
            params["client_id"] = client_id
        try:
            urllib.request.urlopen(f"{q['redirect_uri']}?{urllib.parse.urlencode(params)}").read()
        except urllib.error.HTTPError:
            pass
    return open_browser


def test_first_sign_in_registers_and_stores_credentials_privately(fake_auth, isolated_home):
    store = auth.Store()
    seen: dict = {}
    acct, first = auth.login(store, port=0, open_browser=browser(fake_auth, seen=seen), notify=lambda s: None)

    assert first and acct["client_id"] == "oaiapp_test" and acct["email"] == "dev@example.com"
    assert acct["plan_usage"] is True and store.has_login()
    assert seen["client_id"] == "dynamic_agent_client" and seen["agent_name_hint"] == "Umivo"
    assert seen["ext_agent_host_id"].startswith("urn:uuid:") and seen["ext_agent_host_id"] == store.host_id()
    assert seen["scope"].split() == ["openid", "profile", "email", "offline_access", "resource.invoke",
                                     "chatgpt.tokens.use.direct"]
    assert seen["resource"] == "https://api.openai.com/v1" and seen["code_challenge_method"] == "S256"
    assert seen["redirect_uri"].startswith("http://127.0.0.1:") and seen["redirect_uri"].endswith("/auth/callback")

    form = fake_auth.forms[0]
    assert form["grant_type"] == "authorization_code" and form["client_id"] == "oaiapp_test"
    assert form["redirect_uri"] == seen["redirect_uri"] and form["resource"] == "https://api.openai.com/v1"
    challenge = base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"].encode()).digest()).rstrip(b"=").decode()
    assert challenge == seen["code_challenge"]

    if os.name != "nt":
        assert stat.S_IMODE(store.path.stat().st_mode) == 0o600
    saved = json.loads(store.path.read_text())
    assert saved["active"] == "user-1" and saved["accounts"]["user-1"]["refresh_token"] == "refresh-1"


@pytest.mark.parametrize("broken", ["{not json", "[]", '"text"'])
def test_an_unreadable_auth_file_is_signed_out_and_kept_as_a_backup(broken):
    store = auth.Store()
    store.root.mkdir(parents=True, exist_ok=True)
    store.path.write_text(broken)
    assert store.load() == {"active": None, "accounts": {}}
    assert not store.has_login() and store.api_keys() == {}
    assert store.set_api_key("OPENAI_API_KEY", "sk-new")
    assert auth.Store().api_keys() == {"OPENAI_API_KEY": "sk-new"}
    backups = list(store.root.glob("auth.json.unreadable-*"))
    assert len(backups) == 1 and backups[0].read_text() == broken      # nothing was thrown away
    if os.name != "nt":
        assert stat.S_IMODE(store.path.stat().st_mode) == 0o600


def test_a_wrongly_shaped_auth_record_is_normalized_and_its_accounts_kept():
    store = auth.Store()
    store.root.mkdir(parents=True, exist_ok=True)
    store.path.write_text(json.dumps({"active": [], "accounts": {"user-1": {"refresh_token": "r"}}}))
    assert store.load() == {"active": None, "accounts": {"user-1": {"refresh_token": "r"}}}
    assert store.set_api_key("OPENAI_API_KEY", "sk-new")
    saved = json.loads(store.path.read_text())
    assert saved["accounts"]["user-1"]["refresh_token"] == "r" and saved["api_keys"] == {"OPENAI_API_KEY": "sk-new"}


def test_wrong_state_is_ignored_and_the_real_callback_still_completes(fake_auth):
    store = auth.Store()
    real = browser(fake_auth)

    def open_browser(url):
        browser(fake_auth, state="forged")(url)     # rejected with 400, sign-in keeps waiting
        real(url)
    acct, _ = auth.login(store, port=0, open_browser=open_browser, notify=lambda s: None)
    assert acct["client_id"] == "oaiapp_test" and len(fake_auth.forms) == 1


def test_registration_without_issued_client_id_is_incomplete(fake_auth):
    with pytest.raises(auth.AuthError, match="registration incomplete"):
        auth.login(auth.Store(), port=0, open_browser=browser(fake_auth, client_id=None), notify=lambda s: None)
    assert not fake_auth.forms


def test_later_sign_in_reuses_the_issued_client_id(fake_auth):
    store = auth.Store()
    auth.login(store, port=0, open_browser=browser(fake_auth), notify=lambda s: None)
    auth.logout(store)
    seen: dict = {}
    acct, first = auth.login(store, port=0, open_browser=browser(fake_auth, client_id=None, seen=seen),
                             notify=lambda s: None)
    assert not first and acct["client_id"] == "oaiapp_test"
    assert seen["client_id"] == "oaiapp_test" and "agent_name_hint" not in seen
    assert seen["login_hint"] == "dev@example.com" and seen["ext_agent_host_id"] == store.host_id()


def test_nonce_mismatch_is_rejected(fake_auth, monkeypatch):
    real_post = auth.post_form

    def post_form(url, fields, timeout=60):
        fake_auth.nonce = "another-sign-in"             # the ID token now answers a different sign-in
        return real_post(url, fields, timeout)
    monkeypatch.setattr(auth, "post_form", post_form)
    with pytest.raises(auth.AuthError, match="nonce"):
        auth.login(auth.Store(), port=0, open_browser=browser(fake_auth), notify=lambda s: None)
    assert not auth.Store().active()


def test_grant_without_plan_scope_disables_plan_usage(monkeypatch):
    srv = FakeAuth(scope="openid profile email offline_access")
    monkeypatch.setenv("UMIVO_AUTH_BASE", srv.url)
    try:
        acct, _ = auth.login(auth.Store(), port=0, open_browser=browser(srv), notify=lambda s: None)
    finally:
        srv.close()
    assert acct["plan_usage"] is False and not auth.Store().has_login()


def test_refresh_rotates_tokens_without_sending_scope(fake_auth, isolated_home):
    signed_in_store(isolated_home, expires_in=10)       # inside the refresh margin
    store = auth.Store()
    assert store.access_token() == "access-1"
    form = fake_auth.forms[0]
    assert form == {"grant_type": "refresh_token", "client_id": "oaiapp_test", "refresh_token": "refresh-0",
                    "resource": "https://api.openai.com/v1"}
    assert store.active()["refresh_token"] == "refresh-1"
    assert store.access_token() == "access-1" and len(fake_auth.forms) == 1      # still valid: no second refresh


def test_terminal_refresh_error_clears_tokens_but_keeps_the_registration(fake_auth, isolated_home):
    signed_in_store(isolated_home, expires_in=10)
    fake_auth.refresh_error = "refresh_token_reused"
    store = auth.Store()
    with pytest.raises(auth.NeedLogin):
        store.access_token()
    acct = store.active()
    assert "refresh_token" not in acct and "access_token" not in acct and acct["client_id"] == "oaiapp_test"


def test_logout_revokes_the_refresh_token(fake_auth, isolated_home):
    signed_in_store(isolated_home)
    store = auth.Store()
    host = store.host_id()
    assert auth.logout(store) is True
    assert fake_auth.revoked == [{"token": "refresh-0", "token_type_hint": "refresh_token", "client_id": "oaiapp_test"}]
    acct = store.active()
    assert "refresh_token" not in acct and acct["client_id"] == "oaiapp_test" and store.host_id() == host


def test_list_models_shows_only_listed_plan_models_and_reads_api_key_lists(fake_auth, monkeypatch):
    assert auth.list_models("t", fake_auth.url + "/v1") == [{"slug": "gpt-6.1-sol", "name": "GPT-6.1 Sol"}]
    monkeypatch.setattr(auth, "get_json",
                        lambda url, token=None, timeout=5: {"data": [{"id": "gpt-x"}, {"object": "model"}]})
    assert auth.list_models("sk-test") == [{"slug": "gpt-x", "name": "gpt-x"}]


def test_a_chatgpt_sign_in_is_never_sent_to_another_address_or_over_a_named_key(monkeypatch):
    from umivo.runtime import agent as agent_mod
    monkeypatch.setattr(auth.Store, "has_login", lambda self: True)
    monkeypatch.setenv("FAKEKEY", "k")
    resp = {"provider": "openai-responses", "auth": "auto"}
    assert agent_mod.plan_signs(resp)                                               # OpenAI's own address
    assert agent_mod.plan_signs({**resp, "api_base": "https://api.openai.com/v1/"})
    assert not agent_mod.plan_signs({**resp, "api_base": "http://127.0.0.1:18990/v1"})   # a gateway, a local server
    assert not agent_mod.plan_signs({**resp, "api_key_env": "FAKEKEY"})                # a key of its own, named
    assert not agent_mod.plan_signs({**resp, "auth": "api_key"})
    assert agent_mod.plan_signs({**resp, "auth": "chatgpt", "api_base": "http://127.0.0.1:1/v1"})   # asked for
    assert not agent_mod.plan_signs({"provider": "anthropic", "auth": "auto"})


def test_safe_redirect_strips_bearer_cross_origin_and_refuses_downgrade_and_cross_post():
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading
    seen_b: list[dict[str, str]] = []

    class HandlerB(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            seen_b.append({k.lower(): v for k, v in self.headers.items()})
            body = b'{"ok": true}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_POST = do_GET

    srv_b = ThreadingHTTPServer(("127.0.0.1", 0), HandlerB)
    port_b = srv_b.server_address[1]

    class HandlerA(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{port_b}/target")
            self.end_headers()

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self.send_response(307)
            self.send_header("Location", f"http://127.0.0.1:{port_b}/target")
            self.end_headers()

    srv_a = ThreadingHTTPServer(("127.0.0.1", 0), HandlerA)
    port_a = srv_a.server_address[1]
    threading.Thread(target=srv_b.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    threading.Thread(target=srv_a.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    try:
        assert auth.get_json(f"http://127.0.0.1:{port_a}/start", token="secret-tok") == {"ok": True}
        assert len(seen_b) == 1 and "authorization" not in seen_b[0]
        with pytest.raises(urllib.error.HTTPError, match="cross-origin POST"):
            auth.post_form(f"http://127.0.0.1:{port_a}/token", {"refresh_token": "r-secret"})
        assert len(seen_b) == 1
    finally:
        srv_a.shutdown()
        srv_a.server_close()
        srv_b.shutdown()
        srv_b.server_close()

    req = urllib.request.Request("https://auth.example.com/v1/models", headers={"Authorization": "Bearer secret"})
    with pytest.raises(urllib.error.HTTPError, match="HTTPS to HTTP"):
        auth._SafeRedirectHandler().redirect_request(req, None, 302, "Found", {}, "http://auth.example.com/v1/models")
    with pytest.raises(ValueError, match="unsupported URL scheme"):
        auth.get_json("file:///etc/passwd")


def test_logout_rejects_untrusted_revocation_endpoint_and_preserves_api_keys(monkeypatch, isolated_home):
    signed_in_store(isolated_home)
    store = auth.Store()
    store.set_api_key("OPENAI_API_KEY", "sk-keep")
    posted = []
    monkeypatch.setenv("UMIVO_AUTH_BASE", "https://auth.openai.com")
    monkeypatch.setattr(auth, "get_json", lambda url, **kw: {"revocation_endpoint": "https://evil.example/steal"})
    monkeypatch.setattr(auth, "post_form", lambda *a, **kw: posted.append(a))
    assert auth.logout(store) is False
    assert posted == []
    assert "refresh_token" not in store.active()
    assert store.api_keys()["OPENAI_API_KEY"] == "sk-keep"


def test_callback_handles_non_ascii_state_sets_security_headers_and_claims_once():
    cb = auth._Callback("ascii-state-123", 0)
    try:
        # Non-ASCII forged state must return 400 without raising TypeError in compare_digest
        bad_url = f"{cb.redirect_uri}?state=%D0%BF%D1%80%D0%B8%D0%B2%D0%B5%D1%82&code=bad"
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(bad_url)
        assert exc.value.code == 400 and not cb.done.is_set()

        ok_url = f"{cb.redirect_uri}?state=ascii-state-123&code=good-code&client_id=oaiapp_1"
        with urllib.request.urlopen(ok_url) as resp:
            assert resp.status == 200
            assert resp.headers.get("Cache-Control") == "no-store"
            assert resp.headers.get("Referrer-Policy") == "no-referrer"
        assert cb.done.wait(2) and cb.result["code"] == "good-code"

        # Second callback with same state must be rejected and must not overwrite result
        with pytest.raises(urllib.error.HTTPError) as exc2:
            urllib.request.urlopen(f"{cb.redirect_uri}?state=ascii-state-123&code=second-code")
        assert exc2.value.code == 400 and cb.result["code"] == "good-code"
    finally:
        cb.close()


def test_store_recovers_from_corrupt_json_and_login_wraps_network_errors(fake_auth, isolated_home, monkeypatch):
    store = auth.Store()
    store.root.mkdir(parents=True, exist_ok=True)
    for bad in ("", "{broken", "[]", '{"active": ["bad"], "accounts": null}'):
        store.path.write_text(bad, encoding="utf-8")
        assert store.load() == {"active": None, "accounts": {}}
        assert store.active() is None

    monkeypatch.setattr(auth, "post_form",
                        lambda *a, **kw: (_ for _ in ()).throw(urllib.error.URLError("offline")))
    with pytest.raises(auth.AuthError, match="code exchange failed"):
        auth.login(store, port=0, open_browser=browser(fake_auth), notify=lambda s: None)


@pytest.mark.skipif(not hasattr(os, "getuid"), reason="POSIX directory mode test")
def test_the_home_is_private_to_its_owner_even_if_an_older_version_left_it_open(tmp_path, monkeypatch):
    fresh = tmp_path / "fresh"
    monkeypatch.setenv("UMIVO_HOME", str(fresh))
    assert auth.home() == fresh
    assert stat.S_IMODE(fresh.stat().st_mode) == 0o700
    old = tmp_path / "old"
    old.mkdir(mode=0o755)
    old.chmod(0o755)
    monkeypatch.setenv("UMIVO_HOME", str(old))
    auth.home()
    assert stat.S_IMODE(old.stat().st_mode) == 0o700
