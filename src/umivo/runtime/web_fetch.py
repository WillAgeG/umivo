"""Public HTTP(S) documents for the fetch action of web_search."""

from __future__ import annotations

import http.client
from concurrent.futures import Future, TimeoutError as FutureTimeout
import ipaddress
import re
import socket
import threading
import time
from html.parser import HTMLParser
from urllib.parse import quote, urljoin, urlsplit

if __package__:
    from . import browser_tool, image_gen
else:
    import browser_tool
    import image_gen

PAGE = 6000
MAX_BYTES = 2 * 1024 * 1024
TIMEOUT = 25.0


class Document(HTMLParser):
    """Render compact readable text, preserving link targets, tables and preformatted examples."""

    hidden = {"script", "style", "noscript", "nav", "footer", "svg", "template"}
    blocks = {"p", "div", "section", "article", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "title", "pre"}

    def __init__(self, url):
        super().__init__()
        self.url = url
        self.skip = []
        self.parts = []
        self.link_budget = MAX_BYTES
        self.href = ""
        self.pre = False

    def handle_starttag(self, tag, attrs):
        if tag in self.hidden:
            self.skip.append(tag)
        if self.skip:
            return
        if tag == "a":
            href = dict(attrs).get("href") or ""
            try:
                self.href = urljoin(self.url, href) if href and not href.startswith("#") else ""
            except ValueError:
                self.href = ""
        if tag in self.blocks:
            self.parts.append("\n")
        if tag == "pre":
            self.pre = True

    def handle_endtag(self, tag):
        if self.skip:
            if self.skip[-1] == tag:
                self.skip.pop()
            return
        if tag == "a":
            if self.href.startswith(("http://", "https://")) and len(self.href) <= self.link_budget:
                self.link_budget -= len(self.href)
                self.parts.append(f" ({self.href})")
            self.href = ""
        if tag in {"td", "th"}:
            self.parts.append(" | ")
        if tag in self.blocks:
            self.parts.append("\n")
        if tag == "pre":
            self.pre = False

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data if self.pre else re.sub(r"\s+", " ", data))

    def text(self):
        return "\n".join(line.rstrip() for line in "".join(self.parts).splitlines() if line.strip())


def _resolve(host, port, ctrl):
    # A running getaddrinfo cannot be interrupted by closing an HTTP socket.
    answer = Future()

    def lookup():
        try:
            answer.set_result(socket.getaddrinfo(host, port, type=socket.SOCK_STREAM))
        except Exception as exc:
            answer.set_exception(exc)

    threading.Thread(target=lookup, daemon=True).start()
    while not answer.done():
        ctrl.check()
        try:
            return answer.result(timeout=0.1)
        except FutureTimeout:
            pass
    return answer.result()


def _connect(parts, ctrl, deadline):
    host = parts.hostname
    if not host or parts.scheme not in ("http", "https") or parts.username is not None or "%" in host:
        raise ValueError("fetch requires a public HTTP(S) URL without credentials")
    host = host.encode("idna").decode("ascii")
    if host.lower().rstrip(".") in browser_tool._CLOUD_META_HOSTS:
        raise ValueError("fetch requires a public address")
    port = parts.port if parts.port is not None else (443 if parts.scheme == "https" else 80)
    if not 1 <= port <= 65535:
        raise ValueError("invalid port")
    addresses = _resolve(host, port, ctrl)
    for *_, addr in addresses:
        ip = ipaddress.ip_address(addr[0])
        if not browser_tool._is_public_ip_obj(ip) or browser_tool._is_meta_or_link_local(ip):
            raise ValueError("fetch requires a public address")

    # Pin the TCP peer to the validated answer, retaining the hostname for TLS and Host.
    def dial(*args, **kwargs):
        error = OSError("no address")
        for family, kind, proto, _, addr in addresses:
            ctrl.check()
            sock = ctrl.track(socket.socket(family, kind, proto))
            try:
                sock.settimeout(max(0.01, deadline - time.monotonic()))
                sock.connect(addr)
                return sock
            except OSError as exc:
                sock.close()
                error = exc
        raise error

    cls = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    conn = cls(host, port, timeout=TIMEOUT)
    conn._create_connection = dial
    return conn


def _download(url, ctrl, deadline):
    for _ in range(6):
        ctrl.check()
        if len(url) > 8192 or "\\" in url or any(ord(c) < 32 for c in url):
            raise ValueError("invalid URL")
        parts = urlsplit(url)
        conn = _connect(parts, ctrl, deadline)
        try:
            target = quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~")
            if parts.query:
                target += "?" + quote(parts.query, safe="/?%:@!$&'()*+,;=-._~")
            conn.connect()
            ctrl.track(conn.sock)
            conn.request("GET", target, headers={"User-Agent": "Umivo-WebFetch/1.0", "Accept-Encoding": "identity"})
            with conn.getresponse() as response:
                if response.status in (301, 302, 303, 307, 308) and response.getheader("Location"):
                    url = urljoin(url, response.getheader("Location"))
                    if parts.scheme == "https" and urlsplit(url).scheme != "https":
                        raise ValueError("insecure redirect")
                    continue
                if not 200 <= response.status < 300:
                    raise ValueError(f"HTTP {response.status}")
                mime = response.headers.get_content_type()
                if not (
                    mime.startswith("text/")
                    or mime in ("application/json", "application/xml", "application/xhtml+xml")
                    or mime.endswith("+json")
                ):
                    raise ValueError(f"unsupported document type {mime}")
                raw = response.read(MAX_BYTES + 1)
                if len(raw) > MAX_BYTES:
                    raise ValueError("document exceeds 2 MiB")
                ctrl.check()
                charset = response.headers.get_content_charset() or "utf-8"
                try:
                    body = raw.decode(charset, errors="replace")
                except (LookupError, ValueError):
                    body = raw.decode("utf-8", errors="replace")
                return url, mime, body
        finally:
            conn.close()
    raise ValueError("too many redirects")


def fetch(url, offset=0, *, set_abort=None):
    if type(offset) is not int or offset < 0:
        raise ValueError("offset must be a non-negative integer")
    start = time.monotonic()
    with image_gen._AbortController(set_abort) as ctrl:
        timer = threading.Timer(TIMEOUT, ctrl.abort)
        timer.daemon = True
        timer.start()
        try:
            final, mime, body = _download(url, ctrl, start + TIMEOUT)
        except (RuntimeError, OSError, http.client.HTTPException) as exc:
            if time.monotonic() - start >= TIMEOUT:
                raise TimeoutError("WebFetch timed out") from exc
            raise
        finally:
            timer.cancel()
    if mime in ("text/html", "application/xhtml+xml"):
        parser = Document(final)
        parser.feed(body)
        parser.close()
        body = parser.text()
    end = offset + PAGE
    text = f"Source: {final} ({mime})\n{body[offset:end]}"
    if end < len(body):
        text += f"\n[Continue with offset={end}]"
    return dict(text=text, query=url, result_count=1, cached=False, duration_s=round(time.monotonic() - start, 3))
