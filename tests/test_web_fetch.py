import http.server
import socket
import threading
import pytest

from umivo.runtime import web_fetch, web_search


@pytest.fixture
def public_page(monkeypatch):
    requests = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append((self.path, self.headers))
            if self.path.startswith("/redirect"):
                self.send_response(302)
                self.send_header("Location", "http://localhost/private" if self.path.endswith("private") else "/page")
                self.end_headers()
                return
            self.send_response(200)
            mime = {"/bin": "image/png", "/json": "application/json", "/large": "text/plain"}.get(
                self.path, "text/html"
            )
            self.send_header("Content-Type", mime)
            self.end_headers()
            self.wfile.write(
                {"/json": b'{"a":1}', "/large": b"x" * 8000}.get(
                    self.path,
                    b'<h1>Title</h1><nav>menu</nav><script>hidden</script><p>A &amp; B <a href="/abc">Link</a></p><pre>  code</pre>',
                )
            )

        def log_message(self, *args):
            pass

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()

        def resolve(host, port, **kwargs):
            assert host in {"test.invalid", "localhost"}
            ip = "127.0.0.1" if host == "test.invalid" else "127.0.0.2"
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, server.server_port))]

        monkeypatch.setattr(socket, "getaddrinfo", resolve)
        monkeypatch.setattr(web_fetch.browser_tool, "_is_public_ip_obj", lambda ip: str(ip) == "127.0.0.1")
        monkeypatch.setattr(web_search, "resolve_endpoint", lambda *a: pytest.fail("search credentials accessed"))
        try:
            yield requests
        finally:
            server.shutdown()


def test_fetch_html_redirect_credentials_and_offset(public_page):
    cfg = {"api_key_env": "TEST_KEY"}
    args = {"query": "http://test.invalid/redirect", "action": "fetch"}
    abort = []
    info = web_search.search(cfg, args, set_abort=abort.append)
    assert callable(abort[0]) and abort[-1] is None
    assert info["query"] == args["query"]
    assert "Title\nA & B Link (http://test.invalid/abc)\n  code" in info["text"]
    assert "hidden" not in info["text"] and "menu" not in info["text"]
    assert [p for p, h in public_page] == ["/redirect", "/page"]
    for _, h in public_page:
        assert h["Host"] == "test.invalid" and not h.get("Authorization") and not h.get("Cookie")
    assert web_fetch.fetch("http://test.invalid/json")["text"].endswith('{"a":1}')
    assert "offset=6000" in web_fetch.fetch("http://test.invalid/large")["text"]
    assert web_fetch.fetch("http://test.invalid/large", 6000)["text"].endswith("\n" + "x" * 2000)


def test_fetch_rejects_bad_redirect_binary_and_overflow(public_page, monkeypatch):
    with pytest.raises(ValueError, match="public"):
        web_fetch.fetch("http://test.invalid/redirect-private")
    assert len(public_page) == 1
    with pytest.raises(ValueError, match="unsupported"):
        web_fetch.fetch("http://test.invalid/bin")
    monkeypatch.setattr(web_fetch, "MAX_BYTES", 200)
    with pytest.raises(ValueError, match="exceeds"):
        web_fetch.fetch("http://test.invalid/large")


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1",
        "http://[::1]",
        "http://169.254.169.254",
        "file:///tmp/x",
        "http://user:pw@example.org",
        "http://[::ffff:127.0.0.1]",
    ],
)
def test_fetch_rejects_nonpublic(url):
    with pytest.raises(ValueError, match="public"):
        web_fetch.fetch(url)


def test_fetch_can_cancel_during_dns(monkeypatch):
    release = threading.Event()
    started = threading.Event()
    abort = []
    errors = []

    def stuck(*args, **kwargs):
        started.set()
        release.wait(5)
        return []

    def run():
        try:
            web_fetch.fetch("https://test.invalid", set_abort=abort.append)
        except RuntimeError as exc:
            errors.append(str(exc))

    monkeypatch.setattr(socket, "getaddrinfo", stuck)
    worker = threading.Thread(target=run)
    worker.start()
    try:
        assert started.wait(2)
        abort[0]()
        worker.join(timeout=1)
        assert not worker.is_alive()
        assert errors == ["cancelled"]
        assert abort[-1] is None
    finally:
        release.set()
        worker.join(timeout=2)


def test_fetch_rejects_bad_options():
    for offset in (-1, 0.3, False, "0"):
        with pytest.raises(ValueError, match="offset"):
            web_search.search({}, {"action": "fetch", "query": "http://test.invalid", "offset": offset})
    with pytest.raises(ValueError, match="action"):
        web_search.search({}, {"action": "unknown", "query": "test"})
