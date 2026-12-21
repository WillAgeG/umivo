"""Built-in lightweight web search tool backed by Umivo Gateway (`/v1/web/search`, multi-key Tavily pool)
or direct Tavily API (`TAVILY_API_KEY`) for standalone local CLI sessions.
"""
from __future__ import annotations

import http.client
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

try:
    from . import auth as _auth, browser_tool as _browser_tool, image_gen as _image_gen, providers as _providers
except ImportError:
    import auth as _auth  # type: ignore[no-redef]
    import browser_tool as _browser_tool  # type: ignore[no-redef]
    import image_gen as _image_gen  # type: ignore[no-redef]
    import providers as _providers  # type: ignore[no-redef]

MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_SNIPPET_CHARS = 900
MAX_ANSWER_CHARS = 1600
MAX_RESULTS_CAP = 10
DEFAULT_MAX_RESULTS = 5
TIMEOUT_S = 25.0

_is_umivo_api_base = _auth.is_umivo_host


def _resolve_key(env_name: str) -> str:
    return (_providers.api_key(env_name) or "").strip()


def _default_umivo_v1() -> str:
    return _auth.default_umivo_v1(cloud_mode=_browser_tool._is_cloud_mode())


def _normalize_gateway_search_url(base: str) -> str:
    clean = base.strip().rstrip("/")
    return clean if clean.endswith("/web/search") else f"{_auth.normalize_umivo_v1(clean)}/web/search"


def _is_tavily_host(url: str) -> bool:
    try:
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
    except ValueError:
        return False
    return host == "api.tavily.com" or host == "tavily.com" or host.endswith(".tavily.com")


def is_enabled(cfg: dict[str, Any] | None) -> bool:
    """Enable `web_search` automatically on Umivo sessions or when explicitly configured."""
    if not isinstance(cfg, dict) or cfg.get("web_search") is False:
        return False
    return (
        cfg.get("web_search") is True
        or bool(str(cfg.get("web_search_api_base") or "").strip())
        or str(cfg.get("api_key_env") or "").strip() == "UMIVO_API_KEY"
        or _is_umivo_api_base(str(cfg.get("api_base") or "").strip())
        or bool(_resolve_key("TAVILY_API_KEY"))
    )


def tool_spec() -> dict[str, Any]:
    return {
        "type": "function",
        "name": "web_search",
        "description": "Search the web (query up to 600 chars). action=fetch reads a public HTTP(S) URL in query. offset counts characters.",
        "parameters": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["search", "fetch"], "description": "search (default) or fetch to read a public HTTP(S) URL."},
                "offset": {"type": "integer"},
                "query": {"type": "string", "description": "Search query (<=600 chars) or HTTP(S) URL when action=fetch."},
                "max_results": {"type": "integer", "description": "1-10, default 5."},
                "topic": {"type": "string", "enum": ["general", "news"]},
                "search_depth": {"type": "string", "enum": ["basic", "advanced"]},
                "time_range": {"type": "string", "enum": ["day", "week", "month", "year"]},
                "include_domains": {"type": "array", "items": {"type": "string"}},
                "exclude_domains": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    }


def resolve_endpoint(cfg: dict[str, Any]) -> tuple[str, str, str]:
    """Return `(endpoint_url, bearer_key, mode)` where mode is `'gateway'` or `'tavily'`."""
    explicit_base = str(cfg.get("web_search_api_base") or "").strip().rstrip("/")
    api_base = str(cfg.get("api_base") or "").strip().rstrip("/")
    api_key_env = str(cfg.get("api_key_env") or "").strip()
    default_v1 = _default_umivo_v1()

    if explicit_base:
        if _is_tavily_host(explicit_base):
            url = explicit_base if explicit_base.endswith("/search") else f"{explicit_base}/search"
            return url, _resolve_key(str(cfg.get("web_search_api_key_env") or "TAVILY_API_KEY")), "tavily"
        key_env = str(cfg.get("web_search_api_key_env") or api_key_env or "UMIVO_API_KEY")
        return _normalize_gateway_search_url(explicit_base), _resolve_key(key_env), "gateway"

    # Active Umivo session (supports OpenAI /v1, Anthropic root origin without /v1, Gemini /v1beta, and cloud internal URL)
    if api_key_env == "UMIVO_API_KEY" or _is_umivo_api_base(api_base):
        base = api_base or default_v1
        return _normalize_gateway_search_url(base), _resolve_key("UMIVO_API_KEY"), "gateway"

    # Non-Umivo session: prefer explicit local TAVILY_API_KEY before falling back to saved UMIVO_API_KEY
    tavily_key = _resolve_key("TAVILY_API_KEY")
    if tavily_key:
        return "https://api.tavily.com/search", tavily_key, "tavily"

    umivo_key = _resolve_key("UMIVO_API_KEY")
    if umivo_key:
        return f"{default_v1}/web/search", umivo_key, "gateway"

    return f"{default_v1}/web/search", "", "gateway"


def _clip(text: str, limit: int) -> str:
    clean = " ".join(text.split()).strip()
    if len(clean) <= limit:
        return clean
    return clean[: max(0, limit - 1)].rstrip() + "…"


def _clean_domains(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            continue
        s = item.strip().lower()
        for prefix in ("https://", "http://"):
            if s.startswith(prefix):
                s = s[len(prefix):]
                break
        s = s.rstrip("/")
        if s and len(s) <= 128 and not any(ch.isspace() or ord(ch) < 32 for ch in s):
            out.append(s)
        if len(out) >= 20:
            break
    return out


def _extract_error(raw: bytes | str, status: int) -> str:
    return _auth.extract_http_error_message(raw, status, limit=280)


def search(
    cfg: dict[str, Any],
    args: dict[str, Any],
    *,
    set_abort: Callable[[Callable[[], None] | None], None] | None = None,
) -> dict[str, Any]:
    """Execute a web search request and return formatted text plus structured metadata."""
    query = str(args.get("query") or "").strip()
    if not query:
        raise ValueError("query is required")
    action = args.get("action") or "search"
    if action == "fetch":
        if __package__:
            from . import web_fetch
        else:
            import web_fetch
        return web_fetch.fetch(query, args.get("offset", 0), set_abort=set_abort)
    if action != "search":
        raise ValueError("action must be search or fetch")
    if len(query) > 600:
        query = query[:600].rstrip()

    max_results = DEFAULT_MAX_RESULTS
    raw_max = args.get("max_results")
    if raw_max is not None and not isinstance(raw_max, bool):
        try:
            max_results = max(1, min(MAX_RESULTS_CAP, int(raw_max)))
        except (TypeError, ValueError):
            max_results = DEFAULT_MAX_RESULTS

    topic = str(args.get("topic") or "general").strip().lower()
    if topic not in ("general", "news"):
        topic = "general"
    depth = str(args.get("search_depth") or "basic").strip().lower()
    if depth not in ("basic", "advanced"):
        depth = "basic"
    time_range = str(args.get("time_range") or "").strip().lower()
    if time_range not in ("day", "week", "month", "year"):
        time_range = ""

    inc_domains = _clean_domains(args.get("include_domains"))
    exc_domains = _clean_domains(args.get("exclude_domains"))

    url, token, mode = resolve_endpoint(cfg)
    if not token:
        raise RuntimeError(
            "web search API key is not configured (sign in to Umivo or set TAVILY_API_KEY)"
        )
    _auth._check_http_url(url)

    payload: dict[str, Any] = {
        "query": query,
        "max_results": max_results,
        "topic": topic,
        "search_depth": depth,
        "include_answer": bool(args.get("include_answer", False)),
    }
    if mode == "tavily":
        payload["include_raw_content"] = False
        payload["include_images"] = False
    if time_range:
        payload["time_range"] = time_range
    if inc_domains:
        payload["include_domains"] = inc_domains
    if exc_domains:
        payload["exclude_domains"] = exc_domains

    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8", "backslashreplace"),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": _auth.USER_AGENT,
        },
        method="POST",
    )

    t0 = time.monotonic()
    with _image_gen._AbortController(set_abort) as ctrl:
        ctrl.check()
        opener = _providers._abortable_opener(ctrl)
        try:
            with opener.open(req, timeout=TIMEOUT_S) as resp_obj:
                raw = resp_obj.read(MAX_RESPONSE_BYTES + 1)
            if len(raw) > MAX_RESPONSE_BYTES:
                raise RuntimeError("web_search response exceeded size limit")
        except urllib.error.HTTPError as exc:
            err_body = _auth._read_http_error(exc)
            raise RuntimeError(f"HTTP {exc.code}: {_extract_error(err_body, exc.code)}") from None
        except urllib.error.URLError as exc:
            raise RuntimeError(f"network error: {exc.reason}") from None
        except (http.client.HTTPException, OSError) as exc:
            raise RuntimeError(f"network error: {exc}") from None

    duration_s = round(time.monotonic() - t0, 2)
    try:
        data = json.loads(raw.decode("utf-8"))
    except ValueError as exc:
        raise RuntimeError(f"invalid JSON response: {exc}") from None
    if not isinstance(data, dict):
        raise RuntimeError("unexpected non-object response")

    cached = bool(data.get("cached"))
    answer = _clip(str(data.get("answer") or ""), MAX_ANSWER_CHARS)
    raw_items = data.get("results") if isinstance(data.get("results"), list) else []
    items = [it for it in raw_items if isinstance(it, dict)][:MAX_RESULTS_CAP]

    lines: list[str] = []
    meta_tag = f"{len(items)} results, {duration_s:.2f}s" + (", cached" if cached else "")
    lines.append(f"Search: {query!r} ({meta_tag})")
    if answer:
        lines.append(f"\nAnswer:\n{answer}")
    if items:
        lines.append("\nResults:")
        for idx, item in enumerate(items, 1):
            title = _clip(str(item.get("title") or "Untitled"), 160)
            link = str(item.get("url") or "").strip()
            pub = str(item.get("published_date") or "").strip()
            snippet = _clip(str(item.get("content") or ""), MAX_SNIPPET_CHARS)
            head = f"{idx}. {title}" + (f" ({pub})" if pub else "") + (f" — {link}" if link else "")
            lines.append(head)
            if snippet:
                lines.append(f"   {snippet}")
    else:
        lines.append("\nNo results found.")

    return {
        "ok": True,
        "query": query,
        "result_count": len(items),
        "cached": cached,
        "duration_s": duration_s,
        "text": "\n".join(lines),
    }
