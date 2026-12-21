"""Out-of-band Prompt Cache Keep-Alive for Umivo (Levels 1 & 2).

Standard library only (Python 3.9+ safe). Never mutates `agent.items` or `transcript.json`.
- Level 1 (`InFlightKeepAlive`): automatic warming during long-running tool calls (e.g. `bash` > 3.5 min
  when context >= 16K tokens), cancelled immediately when the tool finishes or the user hits Stop.
- Level 2 (`IdleKeepAlive`): opt-in presence-gated warming between turns for large contexts (>= 25K),
  with guardrails (2 pings or 8 for DeepSeek, estimated cost budget, presence timeout, <20% quota stop,
  and immediate revocation on new input, model/effort change, rewind, compaction, or close).
- Level 3 integration: sends `X-Umivo-Purpose: cache-keepalive` so `umivo-api` enforces the <20% server-side
  quota guard (`429 keepalive_quota_guard`) and tracks keep-alive traffic separately from anti-fraud alerts.
"""
from __future__ import annotations

import contextlib
import copy
import hashlib
import http.client
import json
import math
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from types import SimpleNamespace
from typing import Any, Callable

try:
    from . import auth as _auth
    from . import osutil as _osutil
    from . import providers as _providers
except ImportError:  # runtime loaded directly via importlib
    import auth as _auth  # type: ignore[no-redef]
    import osutil as _osutil  # type: ignore[no-redef]
    import providers as _providers  # type: ignore[no-redef]

PURPOSE_HEADER = "X-Umivo-Purpose"
PURPOSE_VALUE = "cache-keepalive"

DEFAULT_INFLIGHT_MIN_CONTEXT = 16_000
DEFAULT_IDLE_MIN_CONTEXT = 25_000
DEFAULT_MAX_INFLIGHT_PINGS = 3
DEFAULT_MAX_IDLE_PINGS = 2
DEEPSEEK_MAX_IDLE_PINGS = 8          # 8 x 210s = 28m + final 5m TTL (~33m warm window; 50:1 cache discount -> ~16.5% of 1 miss)
DEFAULT_BUDGET_RATIO = 0.35
DEFAULT_PRESENCE_TIMEOUT_S = 180.0
DEEPSEEK_PRESENCE_TIMEOUT_S = 1800.0  # 30m idle window while tab remains open (still stops immediately on pagehide/switch/quota)
PING_MAX_OUTPUT_TOKENS = 16
PING_TIMEOUT_S = 25.0
LEASE_TTL_S = PING_TIMEOUT_S + 15.0

_MEM_LEASES_LOCK = threading.Lock()
_MEM_LEASES: dict[int, dict[str, dict[str, Any]]] = {}

_SUPPORTED_PROVIDERS = frozenset({_providers.RESPONSES, _providers.CHAT})


def _model_slug(cfg: dict[str, Any]) -> str:
    return str(cfg.get("model") or "").split("/")[-1].lower()


def _is_deepseek_model(cfg: dict[str, Any]) -> bool:
    return _model_slug(cfg).startswith("deepseek-")


def _deepseek_idle_invalidates_thinking(agent: Any) -> bool:
    """True when a Level-2 idle ping on DeepSeek Thinking Mode would append a synthetic user turn `.`
    after an assistant/tool turn, causing DeepSeek's chat template to strip prior `reasoning_content`
    and trigger a 100% cold prefill (0% cache hit).

    Level 1 (`InFlightKeepAlive` during `bash`) is unaffected because it appends `function_call_output`
    rather than a new `user` message. DeepSeek non-thinking mode (`reasoning_effort` in `none`/`off`)
    is also unaffected because there is no `reasoning_content` to strip."""
    cfg = getattr(agent, "cfg", None) or {}
    if not _is_deepseek_model(cfg):
        return False
    effort = str(cfg.get("reasoning_effort") or "medium").strip().lower()
    if effort in ("none", "off"):
        return False
    meta = getattr(agent, "meta", None) or {}
    if int(meta.get("reasoning_tokens") or 0) > 0:
        return True
    items = getattr(agent, "items", None) or ()
    for item in items:
        if not isinstance(item, dict):
            continue
        role = item.get("role")
        kind = item.get("type")
        if role == "assistant" or kind in ("reasoning", "function_call", "function_call_output"):
            return True
    return False


def _budget(cfg: dict[str, Any]) -> float:
    value = cfg.get("cache_keepalive_budget_ratio")
    if value is None:
        return DEFAULT_BUDGET_RATIO
    try:
        ratio = float(value)
    except (ValueError, TypeError, OverflowError):
        return 0.0
    return ratio if math.isfinite(ratio) and ratio > 0 else 0.0


def effective_max_idle_pings(cfg: dict[str, Any]) -> int:
    override = cfg.get("cache_keepalive_max_idle_pings")
    if isinstance(override, int) and not isinstance(override, bool) and override >= 0:
        return override
    return DEEPSEEK_MAX_IDLE_PINGS if _is_deepseek_model(cfg) else DEFAULT_MAX_IDLE_PINGS


def effective_presence_timeout_s(cfg: dict[str, Any], context_tokens: int = 0) -> float:
    override = cfg.get("cache_keepalive_presence_timeout_s")
    if isinstance(override, (int, float)) and not isinstance(override, bool) and override > 0:
        return float(override)
    if _is_deepseek_model(cfg):
        return DEEPSEEK_PRESENCE_TIMEOUT_S
    # Must strictly exceed Ping #1 delay (e.g. 210s MiniMax, 900s GPT-6.3) so reading quietly does not disarm before Ping #1.
    return max(DEFAULT_PRESENCE_TIMEOUT_S, effective_interval_s(cfg, context_tokens) + 120.0)


def allows_hidden_tab(cfg: dict[str, Any]) -> bool:
    """True when idle warming may continue across backgrounded tabs up to the presence timeout (DeepSeek 30m mode)."""
    if not _is_deepseek_model(cfg):
        return False
    return effective_presence_timeout_s(cfg) > DEFAULT_PRESENCE_TIMEOUT_S


def _parse_duration_s(value: Any) -> int | None:
    """Parse a duration like '5m', '30m', '1h', '24h', or numeric seconds into positive int seconds."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return int(value) if value >= 30 else None
    if not isinstance(value, str):
        return None
    s = value.strip().lower()
    if not s or s in ("in_memory", "default", "auto"):
        return None
    if s.isdigit():
        n = int(s)
        return n if n >= 30 else None
    unit = s[-1:]
    num = s[:-1].strip()
    if unit in ("s", "m", "h", "d") and num.isdigit():
        mult = {"s": 1, "m": 60, "h": 3600, "d": 86400}[unit]
        n = int(num) * mult
        return n if n >= 30 else None
    return None


def estimated_ttl_s(cfg: dict[str, Any]) -> int:
    """Estimated sliding cache TTL (seconds) for the session's model/provider."""
    override = cfg.get("cache_keepalive_ttl_s")
    if isinstance(override, (int, float)) and not isinstance(override, bool) and override >= 30:
        return int(override)
    prov = str(cfg.get("provider") or _providers.RESPONSES)
    raw_model = str(cfg.get("model") or "").strip().lower()
    model = raw_model.split("/")[-1]
    is_claude = prov == _providers.ANTHROPIC or model.startswith("claude-") or "anthropic/claude-" in raw_model
    cache_ttl = _parse_duration_s(cfg.get("cache_ttl"))
    if cache_ttl is not None and is_claude:
        return cache_ttl
    extra = cfg.get("request_extra")
    if isinstance(extra, dict):
        retention = _parse_duration_s(extra.get("prompt_cache_retention"))
        if retention is not None:
            return retention
    # GPT-6.2 / GPT-6.3 Responses endpoints expose 30m in-memory cache retention (`ttl_30m_tokens`).
    if prov == _providers.RESPONSES and (model.startswith("gpt-6.2") or model.startswith("gpt-6.3")):
        return 1800
    return 300


ROUTE_STATS_FILE = "cache_route_stats.json"
ROUTE_STATS_MAX_ROUTES = 64
ROUTE_STATS_MAX_OBS = 48
ROUTE_STATS_MIN_OBS = 8
SUBSTANTIAL_HIT_RATIO = 0.80
_ROUTE_STATS_LOCK = threading.Lock()


def context_band(tokens: int) -> str:
    return "small" if tokens <= 32_000 else "medium" if tokens <= 128_000 else "large"


def _route_key(cfg: dict[str, Any], context_tokens: int = 0) -> str:
    base = str(cfg.get("api_base") or "").strip()
    try:
        target = urllib.parse.urlsplit(base)
        host = (target.hostname or "").strip().lower()
        if host and target.port:
            host += f":{target.port}"
    except ValueError:
        return ""
    slug = _model_slug(cfg)
    prov = str(cfg.get("provider") or _providers.RESPONSES).strip().lower()
    if not host or not slug:
        return ""
    # Unpartitioned legacy samples cannot be safely attributed to one size.
    return f"{host}|{slug}|{prov}|{context_band(context_tokens)}"


def _route_stats_path() -> Any:
    return _auth.home() / ROUTE_STATS_FILE


def _load_route_stats() -> dict[str, Any]:
    try:
        data = json.loads(_route_stats_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _route_record(cfg: dict[str, Any], tokens: int) -> dict[str, Any]:
    key = _route_key(cfg, tokens)
    routes = _load_route_stats().get("routes") if key else None
    rec = routes.get(key) if isinstance(routes, dict) else None
    return rec if isinstance(rec, dict) else {}


def _number(v: Any) -> float:
    return float(v) if type(v) in (int, float) and 0 <= v < 1e12 else 0.0


def _samples(rec: dict[str, Any], name: str = "obs") -> list[list[Any]]:
    now_ts = time.time()
    raw = rec.get(name)
    return [row for row in raw[-ROUTE_STATS_MAX_OBS:]
            if isinstance(row, list) and len(row) == 3 and 0 <= now_ts - _number(row[2]) < 86400
            and type(row[0]) in (float, int) and 0 <= row[0] <= 7200 and type(row[1]) is int and row[1] in (0, 1)] if isinstance(raw, list) else []


def record_cache_observation(
    cfg: dict[str, Any],
    *,
    gap_s: float,
    hit: bool | None,
    context_tokens: int,
    ping: bool = False,
) -> None:
    """Only stable foreground prefixes teach TTL. Pings can differ in effort and tail.
    A cancelled HTTP exchange is uncertain spend, never a measured cache miss."""
    if not (math.isfinite(gap_s) and 0 <= gap_s <= 7200) or context_tokens < 1000:
        return
    if not ping and (hit is None or (hit and gap_s < 5)):
        return
    key = _route_key(cfg, context_tokens)
    if not key:
        return
    path = _route_stats_path()
    with _ROUTE_STATS_LOCK, contextlib.suppress(OSError), _osutil.file_lock(
        path.with_suffix(".lock"), exclusive=True, blocking=True
    ):
        now_ts = time.time()
        routes = _load_route_stats().get("routes")
        routes = {k: v for k, v in routes.items() if isinstance(v, dict)} if isinstance(routes, dict) else {}
        rec = routes.setdefault(key, {})
        rec["updated_at"] = now_ts
        if hit is not None:
            name = "pings" if ping else "obs"
            rows = _samples(rec, name)
            rows.append([round(gap_s, 1), int(hit), now_ts])
            rec[name] = rows[-ROUTE_STATS_MAX_OBS:]
        # Short gaps are not evidence of a short TTL, but repeated full misses
        # on unchanged prefixes make a speculative read expensive.
        if hit is None:
            rec["uncertain_until"] = now_ts + 300
        elif not hit and (ping or gap_s < estimated_ttl_s(cfg)):
            previous = _number(rec.get("last_miss"))
            if ping or (previous and 0 <= now_ts - previous <= 600):
                rec["pause_until"] = now_ts + 1800
            rec["last_miss"] = now_ts
        if len(routes) > ROUTE_STATS_MAX_ROUTES:
            oldest = sorted(routes, key=lambda k: _number(routes[k].get("updated_at")))
            for old in oldest[:-ROUTE_STATS_MAX_ROUTES]:
                routes.pop(old)
        _osutil.atomic_write_text(
            path, json.dumps({"routes": routes}, separators=(",", ":")) + "\n", private=True,
        )


def learned_ttl_s(
    cfg: dict[str, Any],
    *,
    observations: list[list[Any]] | None = None,
    context_tokens: int = 0,
) -> int | None:
    """Infer an empirical cache TTL (seconds) from recent `(gap_s, hit)` observations on this route.

    - Shrinks below the static baseline when >=2 confirmed misses happen earlier than `estimated_ttl_s(cfg)`
      without conflicting later hits (avoids paying cold misses due to aggressive provider eviction).
    - Extends conservatively when >=2 confirmed hits survive >1.15x baseline without earlier misses
      (reduces unnecessary keep-alive pings on generous routes).
    """
    obs = observations
    if obs is None:
        obs = [row[:2] for row in _samples(_route_record(cfg, context_tokens))]
    cleaned: list[tuple[float, bool]] = []
    for item in obs:
        if isinstance(item, (list, tuple)) and len(item) == 2:
            try:
                g = float(item[0])
            except (ValueError, TypeError):
                continue
            if math.isfinite(g) and 5.0 <= g <= 7200.0:
                cleaned.append((g, bool(item[1])))
    raw_min_obs = cfg.get("cache_keepalive_ttl_min_obs")
    min_obs = raw_min_obs if type(raw_min_obs) is int and raw_min_obs >= 3 else ROUTE_STATS_MIN_OBS
    if len(cleaned) < min_obs:
        return None
    base_ttl = estimated_ttl_s(cfg)
    hits = sorted(g for g, h in cleaned if h)
    misses = sorted(g for g, h in cleaned if not h)
    early_misses = [g for g in misses if g < float(base_ttl)]
    if len(early_misses) >= 2:
        min_miss = early_misses[0]
        if not any(h >= min_miss * 1.1 for h in hits):
            return max(60, min(base_ttl, int(min_miss * 0.90)))
    late_hits = [g for g in hits if g > float(base_ttl) * 1.15]
    if len(late_hits) >= 2:
        p75 = late_hits[int((len(late_hits) - 1) * 0.75)]
        if not any(m <= p75 for m in misses):
            return min(3600, int(base_ttl * 2.5), int(p75))
    return None


def effective_ttl_s(cfg: dict[str, Any], context_tokens: int = 0) -> tuple[int, str]:
    """Return `(ttl_s, source)` where `source` is `'config'`, `'learned'`, or `'default'`."""
    override = cfg.get("cache_keepalive_ttl_s")
    if isinstance(override, (int, float)) and not isinstance(override, bool) and override >= 30:
        return int(override), "config"
    prov = str(cfg.get("provider") or _providers.RESPONSES)
    raw_model = str(cfg.get("model") or "").strip().lower()
    model = raw_model.split("/")[-1]
    is_claude = prov == _providers.ANTHROPIC or model.startswith("claude-") or "anthropic/claude-" in raw_model
    cache_ttl = _parse_duration_s(cfg.get("cache_ttl"))
    if cache_ttl is not None and is_claude:
        return cache_ttl, "config"
    extra = cfg.get("request_extra")
    if isinstance(extra, dict):
        retention = _parse_duration_s(extra.get("prompt_cache_retention"))
        if retention is not None:
            return retention, "config"
    learned = learned_ttl_s(cfg, context_tokens=context_tokens)
    if learned is not None:
        return learned, "learned"
    return estimated_ttl_s(cfg), "default"


def adaptive_idle_delay_s(
    cfg: dict[str, Any],
    pings: int,
    *,
    turn_gaps: list[float] | None = None,
    ttl_s: int | None = None,
) -> float:
    """Delay before the next idle keep-alive ping, respecting explicit overrides and effective route TTL.

    User turn-gap cadence deferral is opt-in (`cache_keepalive_adaptive_ev: true`) until validated by live A/B runs.
    """
    override = cfg.get("cache_keepalive_interval_s")
    if isinstance(override, (int, float)) and not isinstance(override, bool) and override > 0:
        return float(override)
    ttl = int(ttl_s) if ttl_s is not None else effective_ttl_s(cfg)[0]
    base_interval = float(max(30, min(900, int(ttl * 0.70))))
    late_delay = max(base_interval, min(ttl * 0.85, ttl - PING_TIMEOUT_S - 5))
    if pings > 0:
        return late_delay
    if cfg.get("cache_keepalive_adaptive_ev") is True and isinstance(turn_gaps, list):
        valid = sorted(
            float(g) for g in turn_gaps
            if isinstance(g, (int, float)) and not isinstance(g, bool) and math.isfinite(float(g)) and float(g) > 0.0
        )
        if len(valid) >= 3:
            median_gap = valid[len(valid) // 2]
            if median_gap < base_interval * 0.5:
                return late_delay
    return base_interval


def should_skip_low_ev_ping(
    ping_cost: float,
    miss_cost: float,
    *,
    elapsed_idle_s: float,
    extension_s: float,
    turn_gaps: list[float] | None = None,
    current_expiry_s: float | None = None,
) -> bool:
    """Return True when a paid ping extending cache expiry from *current_expiry_s* to `elapsed_idle_s + extension_s`
    has non-positive expected saving:
    `E[saving] = P(user returns in (current_expiry, elapsed + extension] | G >= elapsed) * miss_cost - ping_cost <= 0`.

    Replies before `current_expiry` would already hit the existing cache without paying for a ping; replies after
    `elapsed + extension` would still miss even with this ping. Requires >=4 observed turn gaps; opt-in via
    `cache_keepalive_adaptive_ev: true`.
    """
    if miss_cost <= 0.0 or ping_cost <= 0.0 or extension_s <= 0.0 or not isinstance(turn_gaps, list):
        return False
    valid = [
        float(g) for g in turn_gaps
        if isinstance(g, (int, float)) and not isinstance(g, bool) and math.isfinite(float(g)) and float(g) > 0.0
    ]
    if len(valid) < 4:
        return False
    window_start = float(current_expiry_s) if current_expiry_s is not None else max(float(elapsed_idle_s), float(extension_s))
    window_end = float(elapsed_idle_s) + float(extension_s)
    if window_end <= window_start:
        return True
    surviving = [g for g in valid if g >= elapsed_idle_s]
    if surviving:
        in_window = sum(1 for g in surviving if window_start < g <= window_end)
        p_useful = in_window / float(len(surviving))
    else:
        p_useful = 1.0 / float(len(valid) + 2)
    return (p_useful * miss_cost - ping_cost) <= 0.0


CACHE_EXPIRY_GRACE_S = 60.0


def cache_expiry_threshold_s(cfg: dict[str, Any], context_tokens: int = 0) -> float:
    """Conservative TTL + grace window (seconds) before destructive prefix mutations (e.g. observation masking)
    may assume the provider's prompt cache has genuinely expired."""
    return float(effective_ttl_s(cfg, context_tokens)[0]) + CACHE_EXPIRY_GRACE_S


def effective_interval_s(cfg: dict[str, Any], context_tokens: int = 0) -> float:
    """Seconds between keep-alive pings: explicit config override, else 70% of effective TTL (clamped 30..900s)."""
    override = cfg.get("cache_keepalive_interval_s")
    if isinstance(override, (int, float)) and not isinstance(override, bool) and override > 0:
        return float(override)
    ttl, _ = effective_ttl_s(cfg, context_tokens)
    return float(max(30, min(900, int(ttl * 0.70))))


def is_supported(agent: Any) -> bool:
    """True when this session can safely send stateless out-of-band keep-alive pings."""
    cfg = getattr(agent, "cfg", None) or {}
    meta = getattr(agent, "meta", None) or {}
    prov = getattr(agent, "provider", None)
    if prov is None or getattr(prov, "name", "") not in _SUPPORTED_PROVIDERS:
        return False
    if not cfg.get("prompt_cache_key", True):
        return False
    if cfg.get("auth") == "chatgpt" or meta.get("auth") == "chatgpt":
        return False
    if not str(cfg.get("api_base") or "").strip():
        return False
    return bool(getattr(agent, "items", None))


def _resolve_token(agent: Any) -> str | None:
    cfg = agent.cfg
    auth_mode = str(cfg.get("auth") or "auto")
    if auth_mode == "none":
        return None
    if auth_mode == "google":
        try:
            return _auth.google_token(False)
        except Exception:  # noqa: BLE001
            return None
    env_name = _providers.key_env(cfg, agent.provider)
    return _providers.api_key(env_name) if env_name else None


def build_ping_request(agent: Any) -> tuple[str, dict[str, str], dict[str, Any]] | None:
    """Build `(url, headers, body)` for a minimal out-of-band keep-alive ping preserving the exact wire prefix.
    Never mutates `agent.items` or `transcript.json`."""
    if not is_supported(agent):
        return None
    cfg = agent.cfg
    prov = agent.provider
    base = str(cfg["api_base"]).rstrip("/")
    token = _resolve_token(agent)
    sid = _providers._session_uuid(agent.meta.get("session_id"))
    if token and prov.name == _providers.RESPONSES and hasattr(agent, "flash_chat_request"):
        direct = agent.flash_chat_request()
        if direct:
            agent, prov = direct, _providers.Chat()

    headers: dict[str, str] = {
        "Content-Type": "application/json",
        "User-Agent": str(getattr(agent, "user_agent", "") or _auth.USER_AGENT),
        PURPOSE_HEADER: PURPOSE_VALUE,
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"

    if prov.name == _providers.RESPONSES:
        body = copy.deepcopy(prov.body(agent, plan=False))
        wire_items: list[dict[str, Any]] = list(body.get("input") or [])
        # While a tool call (e.g. bash) is in-flight, close open function_calls on the wire copy so the
        # Responses API accepts the request and keeps the full prefix warm.
        open_ids = prov.open_calls(wire_items)
        for cid in open_ids:
            wire_items.append(prov.tool_result(cid, "[running]"))
        if not open_ids:
            last = wire_items[-1] if wire_items else {}
            if not (isinstance(last, dict) and last.get("type") == "message" and last.get("role") == "user"):
                wire_items.append({"type": "message", "role": "user", "content": [{"type": "input_text", "text": "."}]})
        body["input"] = wire_items
        body["stream"] = False
        body["max_output_tokens"] = PING_MAX_OUTPUT_TOKENS
        # MiniMax and GPT-5/6 ignore max_output_tokens during high/max internal reasoning: lowering
        # ping reasoning.effort to "low" keeps 98.8-99.9% cache hit (including with encrypted_content)
        # while cutting ping output/reasoning tokens by ~55-90% and keeping follow-up max/xhigh turns
        # 98.2-99.5% cached. DeepSeek strictly honors max_output_tokens=16 and partitions KV cache by
        # reasoning.effort (live tests: max->low pings get 0% cache hit), so DeepSeek MUST preserve exact effort.
        ping_slug = str(body.get("model") or cfg.get("model") or "").split("/")[-1].lower()
        if isinstance(body.get("reasoning"), dict):
            eff_now = str(body["reasoning"].get("effort") or "").strip().lower()
            if ("minimax" in ping_slug or ping_slug.startswith(("gpt-6.", "gpt-5."))) and eff_now not in (
                "", "none", "off", "low",
            ):
                body["reasoning"] = {"effort": "low"}
        headers["X-Session-ID"] = sid
        headers["Session-Id"] = sid
        if prov._sends_session_id_header(base, str(agent.meta.get("auth") or "api_key")):
            headers["session_id"] = sid
        return base + "/responses", headers, body

    if prov.name == _providers.CHAT:
        body = copy.deepcopy(prov.body(agent))
        msgs: list[dict[str, Any]] = list(body.get("messages") or [])
        open_ids = prov.open_calls(msgs)
        for cid in open_ids:
            msgs.append(prov.tool_result(cid, "[running]"))
        if not open_ids:
            last = msgs[-1] if msgs else {}
            if not (isinstance(last, dict) and last.get("role") == "user"):
                host = urllib.parse.urlsplit(base).hostname or ""
                slug = _model_slug(cfg)
                if (
                    host.endswith("mistral.ai")
                    or slug.startswith(_providers._MISTRAL_MODELS)
                    or "googleapis.com" in host
                    or "bedrock-runtime" in host
                    or slug.startswith("gemini-")
                ) and last.get("role") == "tool":
                    msgs.append({"role": "assistant", "content": "Done."})
                msgs.append({"role": "user", "content": "."})
        body["messages"] = msgs
        body["stream"] = False
        body.pop("stream_options", None)
        body.pop("max_tokens", None)
        body.pop("max_completion_tokens", None)
        tok_key = "max_completion_tokens" if _model_slug(cfg).startswith(("o1", "o3", "o4", "gpt-5", "gpt-6")) else "max_tokens"
        # No answer is consumed. Keep thinking models' existing minimum and effort.
        one_token = _is_deepseek_model(cfg) and body.get("thinking") == {"type": "disabled"}
        body[tok_key] = 1 if one_token else PING_MAX_OUTPUT_TOKENS
        headers["X-Session-ID"] = sid
        headers["Session-Id"] = sid
        return base + "/chat/completions", headers, body

    return None


def _agent_module() -> Any:
    try:
        from . import agent as _agent_mod
    except ImportError:
        import sys as _sys
        _agent_mod = _sys.modules.get("agent")
    return _agent_mod


def _backfill_reported_tokens(meta: dict[str, Any], agent: Any = None, *, keepalive_only: bool = False) -> None:
    journal_path = None
    if agent is not None:
        log_dir = getattr(agent, "log_dir", None)
        if log_dir is not None:
            journal_path = log_dir / "journal.jsonl"
        else:
            session_dir = getattr(agent, "h", None)
            if session_dir is not None:
                journal_path = session_dir / "log" / "journal.jsonl"
    _agent_mod = _agent_module()
    if _agent_mod is not None:
        fn = getattr(_agent_mod, "backfill_reported_input_tokens", None)
        if callable(fn):
            fn(meta, journal_path=journal_path, keepalive_only=keepalive_only)
            return
    try:
        k_in = int(meta.get("keepalive_input_tokens") or 0)
        k_cached = int(meta.get("keepalive_cached_tokens") or 0)
        k_hits = int(meta.get("keepalive_hits") or 0)
        k_misses = int(meta.get("keepalive_misses") or 0)
        k_unrep = int(meta.get("keepalive_unreported") or 0)
        k_rep = int(meta.get("keepalive_reported_input_tokens") or 0)
        ver = int(meta.get("cache_stats_version") or 0)
    except (TypeError, ValueError):
        meta["keepalive_reported_input_unknown"] = True
        meta["cache_stats_version"] = 2
        return
    if k_in > 0 and not meta.get("keepalive_reported_input_unknown"):
        if k_cached > k_in:
            meta["keepalive_reported_input_unknown"] = True
        elif k_unrep == 0:
            if k_rep != k_in:
                meta["keepalive_reported_input_tokens"] = k_in
        elif (k_hits > 0 or k_misses > 0 or k_cached > 0) and (ver < 2 or k_rep <= 0 or k_rep < k_cached or k_rep > k_in):
            meta["keepalive_reported_input_unknown"] = True
        if not keepalive_only:
            meta["cache_stats_version"] = max(ver, 2)


def _resolve_rates(cfg: dict[str, Any], input_tokens: int) -> dict[str, float] | None:
    _agent_mod = _agent_module()
    if _agent_mod is not None:
        fn = getattr(_agent_mod, "resolve_pricing_rates", None)
        if callable(fn):
            rates = fn(cfg, input_tokens)
            if isinstance(rates, dict) and rates.get("input", 0.0) >= 0.0:
                return rates
    pr = cfg.get("pricing_per_token")
    if isinstance(pr, dict) and pr.get("input") is not None:
        inp_rate = float(pr.get("input") or 0.0)
        return {
            "input": inp_rate,
            "cached_input": float(pr.get("cached_input", inp_rate * 0.1)),
            "cache_write": float(pr.get("cache_write", inp_rate)),
            "output": float(pr.get("output", inp_rate * 5.0)),
        }
    return None


def _estimate_costs(
    agent: Any,
    in_tok: int,
    cached_tok: int,
    out_tok: int,
    write_tok: int = 0,
    *, cfg: dict[str, Any] | None = None,
) -> tuple[float, float]:
    """Return `(ping_cost_usd, single_miss_cost_usd)` using the same pricing resolver as `Agent.account()`
    (including long-context `long`/`long_above` tiers, `models.json` cached pricing, and Anthropic `1h` write rates)."""
    cfg = cfg if cfg is not None else (getattr(agent, "cfg", None) or {})
    ping_rates = _resolve_rates(cfg, in_tok)
    if ping_rates is not None:
        inp_rate = float(ping_rates["input"])
        cached_rate = float(ping_rates["cached_input"])
        write_rate = float(ping_rates["cache_write"])
        out_rate = float(ping_rates["output"])
    else:
        # Relative cost units when no explicit price table is attached (10% cached read vs 100% uncached miss).
        inp_rate = 1e-6
        cached_rate = 1e-7
        write_rate = 1e-6
        out_rate = 5e-6
    plain = max(in_tok - cached_tok - write_tok, 0)
    ping_cost = plain * inp_rate + cached_tok * cached_rate + write_tok * write_rate + out_tok * out_rate
    ctx = max(int((getattr(agent, "meta", None) or {}).get("last_context_tokens") or 0), in_tok)
    miss_rates = _resolve_rates(cfg, ctx) if ctx != in_tok else ping_rates
    if miss_rates is not None:
        miss_inp = float(miss_rates["input"])
        miss_cached = float(miss_rates["cached_input"])
    else:
        miss_inp, miss_cached = inp_rate, cached_rate
    miss_cost = max(ctx * max(miss_inp - miss_cached, 0.0), 1e-9)
    return ping_cost, miss_cost


def _extract_usage(data: dict[str, Any]) -> tuple[int, int, int]:
    u = data.get("usage") if isinstance(data, dict) else None
    if not isinstance(u, dict):
        return 0, 0, 0
    in_tok = int(u.get("input_tokens") if u.get("input_tokens") is not None else (u.get("prompt_tokens") or 0))
    out_tok = int(u.get("output_tokens") if u.get("output_tokens") is not None else (u.get("completion_tokens") or 0))
    return in_tok, _providers.cache_read_tokens(u) or 0, out_tok


def _effective_cfg(agent: Any) -> dict[str, Any]:
    """Return updated on-disk config.json when modified externally, else `agent.cfg`."""
    fn = getattr(agent, "disk_config_if_changed", None)
    if callable(fn):
        disk_cfg = fn()
        if isinstance(disk_cfg, dict):
            return disk_cfg
    cfg = getattr(agent, "cfg", None)
    return cfg if isinstance(cfg, dict) else {}


def _cost_limit_reached(agent: Any, *, disk_meta: dict[str, Any] | None = None,
                        extra_reserved: float = 0.0, cfg: dict[str, Any] | None = None) -> bool:
    """True when the session has already reached/exceeded `max_cost_usd` (including keepalive spend)."""
    eff_cfg = cfg if isinstance(cfg, dict) else _effective_cfg(agent)
    limit = eff_cfg.get("max_cost_usd") if isinstance(eff_cfg, dict) else None
    if limit is not None:
        if disk_meta is None:
            disk_meta = _read_disk_meta(agent)
        if isinstance(disk_meta, dict):
            meta = getattr(agent, "meta", None) or {}
            cost = max(float(meta.get("cost_usd") or 0.0), float(disk_meta.get("cost_usd") or 0.0))
            ka = max(float(meta.get("keepalive_cost_usd") or 0.0), float(disk_meta.get("keepalive_cost_usd") or 0.0))
            if cost + ka + extra_reserved >= float(limit):
                return True
        elif extra_reserved > 0.0:
            meta = getattr(agent, "meta", None) or {}
            spent = float(meta.get("cost_usd") or 0.0) + float(meta.get("keepalive_cost_usd") or 0.0)
            if spent + extra_reserved >= float(limit):
                return True
    fn = getattr(agent, "_cost_limit", None)
    if callable(fn):
        return bool(fn())
    if limit is None:
        return False
    meta = getattr(agent, "meta", None) or {}
    if not meta.get("cost_known", True):
        return True
    spent = float(meta.get("cost_usd") or 0.0) + float(meta.get("keepalive_cost_usd") or 0.0)
    return spent + extra_reserved >= float(limit)


def _session_deleted(agent: Any) -> bool:
    """True when the session directory was removed or moved to trash (must never be pinged or recreated)."""
    session_dir = getattr(agent, "h", None)
    if session_dir is None:
        return False
    try:
        if (
            not session_dir.is_dir()
            or (session_dir / ".trashed-at").exists()
            or (session_dir / ".trashed").exists()
            or session_dir.parent.name == "trash"
        ):
            return True
    except OSError:
        return True
    return False


def _read_disk_meta(agent: Any) -> dict[str, Any] | None:
    if _session_deleted(agent):
        return None
    state_dir = getattr(agent, "state_dir", None)
    if state_dir is None:
        return None
    try:
        data = json.loads((state_dir / "meta.json").read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None
        _agent_mod = _agent_module()
        if _agent_mod is not None:
            fn = getattr(_agent_mod, "sanitize_meta_counters", None)
            if callable(fn):
                fn(data)
        return data
    except (OSError, ValueError):
        return None


def _expected_state(agent: Any) -> tuple[str, int, int, Any]:
    meta = getattr(agent, "meta", None) or {}
    return (
        str(meta.get("transcript_sha") or getattr(agent, "transcript_sha", "") or ""),
        int(meta.get("model_calls") or 0),
        int(meta.get("turn") or 0),
        meta.get("status"),
    )


def _transcript_sha_on_disk(agent: Any) -> str | None:
    session_dir = getattr(agent, "h", None)
    if session_dir is None:
        return None
    try:
        raw = (session_dir / "transcript.json").read_bytes()
    except OSError:
        return None
    return hashlib.sha256(raw).hexdigest()


def _is_disk_stale(agent: Any, *, mode: str, expected: tuple[str, int, int, Any] | None = None,
                   disk_meta: dict[str, Any] | None = None, check_transcript_file: bool = True) -> bool:
    """True when another window or edit advanced/rewound this session on disk past *agent*'s in-memory state."""
    expected_sha, expected_calls, expected_turn, expected_status = expected or _expected_state(agent)
    if disk_meta is None:
        disk_meta = _read_disk_meta(agent)
    if isinstance(disk_meta, dict):
        disk_sha = str(disk_meta.get("transcript_sha") or "")
        if (expected_sha and disk_sha and disk_sha != expected_sha) or (not expected_sha and bool(disk_sha)):
            return True
        if int(disk_meta.get("model_calls") or 0) > expected_calls:
            return True
        if int(disk_meta.get("turn") or 0) > expected_turn:
            return True
        if mode == "idle" and expected_status != "running" and disk_meta.get("status") == "running":
            return True
    if check_transcript_file and expected_sha:
        file_sha = _transcript_sha_on_disk(agent)
        if file_sha is not None and file_sha != expected_sha:
            return True
    if mode == "idle":
        cfg_changed = getattr(agent, "config_routing_changed_on_disk", None)
        if callable(cfg_changed) and cfg_changed():
            return True
    return False


def _state_key(expected: tuple[str, int, int, Any]) -> str:
    return f"{expected[0]}:{expected[2]}:{expected[1]}"


def _prune_leases(raw: Any, now_ts: float) -> dict[str, dict[str, Any]]:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for k, v in raw.items():
        if not isinstance(k, str) or not isinstance(v, dict):
            continue
        try:
            ts = float(v.get("ts") or 0.0)
        except (ValueError, TypeError):
            continue
        if math.isfinite(ts) and -5.0 <= now_ts - ts < LEASE_TTL_S:
            out[k] = v
    return out


def _read_leases_file(state_dir: Any, now_ts: float) -> dict[str, dict[str, Any]]:
    try:
        data = json.loads((state_dir / "keepalive_leases.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return _prune_leases(data, now_ts)


def _write_leases_file(state_dir: Any, leases: dict[str, dict[str, Any]]) -> None:
    path = state_dir / "keepalive_leases.json"
    if leases:
        with contextlib.suppress(OSError):
            _osutil.atomic_write_text(path, json.dumps(leases, ensure_ascii=False) + "\n", private=True)
    else:
        with contextlib.suppress(OSError):
            path.unlink(missing_ok=True)


def _matching_leases(leases: dict[str, dict[str, Any]], state_key: str) -> tuple[int, float]:
    count = 0
    est = 0.0
    for v in leases.values():
        if v.get("state") == state_key:
            count += 1
            est += float(v.get("est_cost") or 0.0)
    return count, est


def _active_lease_stats(agent: Any, expected: tuple[str, int, int, Any]) -> tuple[int, float]:
    now_ts = time.time()
    skey = _state_key(expected)
    state_dir = getattr(agent, "state_dir", None)
    if state_dir is not None:
        return _matching_leases(_read_leases_file(state_dir, now_ts), skey)
    with _MEM_LEASES_LOCK:
        pruned = _prune_leases(_MEM_LEASES.get(id(agent)), now_ts)
        if pruned:
            _MEM_LEASES[id(agent)] = pruned
        else:
            _MEM_LEASES.pop(id(agent), None)
        return _matching_leases(pruned, skey)


def _remove_lease_unlocked(agent: Any, lease_id: str) -> None:
    now_ts = time.time()
    state_dir = getattr(agent, "state_dir", None)
    if state_dir is not None:
        leases = _read_leases_file(state_dir, now_ts)
        if lease_id in leases:
            leases.pop(lease_id, None)
            _write_leases_file(state_dir, leases)
        return
    with _MEM_LEASES_LOCK:
        cur = _prune_leases(_MEM_LEASES.get(id(agent)), now_ts)
        cur.pop(lease_id, None)
        if cur:
            _MEM_LEASES[id(agent)] = cur
        else:
            _MEM_LEASES.pop(id(agent), None)


def _release_idle_slot(agent: Any, lease_id: str) -> None:
    if _session_deleted(agent):
        return
    state_dir = getattr(agent, "state_dir", None)
    if state_dir is not None:
        if not state_dir.is_dir():
            return
        with contextlib.ExitStack() as stack:
            try:
                stack.enter_context(_osutil.file_lock(state_dir / "keepalive.lock", exclusive=True, blocking=True))
            except OSError:
                pass
            _remove_lease_unlocked(agent, lease_id)
        return
    _remove_lease_unlocked(agent, lease_id)


def _reserve_idle_slot(agent: Any, expected: tuple[str, int, int, Any]) -> tuple[str | None, str | None]:
    """Atomically verify liveness/freshness/budget/limit and reserve one in-flight idle ping slot before sending."""
    if _session_deleted(agent):
        return None, "deleted"
    session_dir = getattr(agent, "h", None)
    state_dir = getattr(agent, "state_dir", None)
    with contextlib.ExitStack() as stack:
        if session_dir is not None:
            if not session_dir.is_dir():
                return None, "deleted"
            try:
                stack.enter_context(
                    _osutil.file_lock(_osutil.session_lock_path(session_dir), exclusive=True, blocking=False)
                )
            except BlockingIOError:
                return None, "stale"
            except OSError:
                pass
        if _session_deleted(agent):
            return None, "deleted"
        if state_dir is not None:
            if not state_dir.is_dir():
                return None, "deleted"
            try:
                stack.enter_context(_osutil.file_lock(state_dir / "keepalive.lock", exclusive=True, blocking=True))
            except OSError:
                pass
        else:
            stack.enter_context(_MEM_LEASES_LOCK)

        if _session_deleted(agent):
            return None, "deleted"
        disk_meta = _read_disk_meta(agent)
        if _is_disk_stale(agent, mode="idle", expected=expected, disk_meta=disk_meta):
            return None, "stale"

        eff_cfg = _effective_cfg(agent)
        now_ts = time.time()
        skey = _state_key(expected)
        leases = (
            _read_leases_file(state_dir, now_ts)
            if state_dir is not None else _prune_leases(_MEM_LEASES.get(id(agent)), now_ts)
        )
        active_count, active_est = _matching_leases(leases, skey)

        if _cost_limit_reached(agent, disk_meta=disk_meta, extra_reserved=active_est if active_count else 0.0, cfg=eff_cfg):
            return None, "cost_limit"

        max_idle = effective_max_idle_pings(eff_cfg)
        shared_idle = _effective_idle_warming(agent, disk_meta=disk_meta)
        if max_idle <= 0 or int(shared_idle.get("pings") or 0) + active_count >= max_idle:
            return None, "max_pings"

        # Never run two competing keep-alive pings simultaneously on the same session state.
        if active_count > 0:
            return None, "concurrent_ping"

        est_ping, block = _ping_budget(agent, eff_cfg, spent=float(shared_idle.get("spent") or 0.0),
                                       disk_meta=disk_meta)
        if block:
            return None, block

        lease_id = uuid.uuid4().hex
        leases[lease_id] = {"state": skey, "ts": now_ts, "est_cost": est_ping, "pid": os.getpid()}
        if state_dir is not None:
            _write_leases_file(state_dir, leases)
        else:
            _MEM_LEASES[id(agent)] = leases
        return lease_id, None


def _effective_idle_warming(agent: Any, *, disk_meta: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return the freshest idle-warming budget for the agent's current transcript state across open windows."""
    meta = getattr(agent, "meta", None) or {}
    mem_idle = meta.get("idle_warming") if isinstance(meta.get("idle_warming"), dict) else {}
    disk = disk_meta if disk_meta is not None else _read_disk_meta(agent)
    if not isinstance(disk, dict):
        return mem_idle
    mem_sha = str(meta.get("transcript_sha") or getattr(agent, "transcript_sha", "") or "")
    disk_sha = str(disk.get("transcript_sha") or "")
    same_state = (
        (not mem_sha or not disk_sha or mem_sha == disk_sha)
        and int(disk.get("model_calls") or 0) == int(meta.get("model_calls") or 0)
        and int(disk.get("turn") or 0) == int(meta.get("turn") or 0)
    )
    if not same_state:
        return mem_idle
    disk_idle = disk.get("idle_warming") if isinstance(disk.get("idle_warming"), dict) else {}
    if (int(disk_idle.get("pings") or 0) > int(mem_idle.get("pings") or 0)
            or float(disk_idle.get("spent") or 0.0) > float(mem_idle.get("spent") or 0.0)):
        return disk_idle
    return mem_idle


def _context(agent: Any) -> int:
    return int(agent.meta.get("last_context_tokens") or 0)


def _ping_budget(agent: Any, cfg: dict[str, Any], *, spent: float = 0.0,
                 disk_meta: dict[str, Any] | None = None) -> tuple[float, str | None]:
    """Reserve the full cold input against a hard spend cap. For the relative
    warming budget use expected cost, including the risk of a cold request."""
    ctx = _context(agent)
    rec = _route_record(cfg, ctx)
    now_ts = time.time()
    if _number(rec.get("pause_until")) > now_ts:
        return 0.0, "route_paused"
    if _number(rec.get("uncertain_until")) > now_ts:
        return 0.0, "pending_charge"
    if not _budget(cfg):
        return 0.0, "budget"
    # The last response is now part of the next input. Even a cache hit can
    # pay for that new tail or cross a pricing tier.
    prompt = ctx + int(_number(agent.meta.get("last_output_tokens")))
    if cfg.get("max_cost_usd") is not None and (ctx <= 0 or _resolve_rates(cfg, prompt) is None):
        return 0.0, "cost_limit"
    if ctx <= 0:
        return 0.0, None
    hot, miss = _estimate_costs(agent, prompt, ctx, PING_MAX_OUTPUT_TOKENS, cfg=cfg)
    cold, _ = _estimate_costs(agent, prompt, 0, PING_MAX_OUTPUT_TOKENS, cfg=cfg)
    if _cost_limit_reached(agent, disk_meta=disk_meta, extra_reserved=cold, cfg=cfg):
        return cold, "cost_limit"
    # Compare like idle gaps. Rapid hits during code generation are poor
    # predictors for a ping after 15 minutes. One prior cold read guards against
    # small samples, particularly for very large contexts.
    elapsed = max(0.0, now_ts - float(agent.meta.get("last_cache_warm_at") or now_ts))
    gap = max(elapsed, effective_interval_s(cfg, ctx))
    evidence = [h for g, h, _ in _samples(rec) + _samples(rec, "pings")
                if (h and g >= gap * 0.8) or (not h and g <= gap * 1.2)]
    # With no observations assume 50% cold above 128k, 5% otherwise.
    prior = 2 if prompt > 128_000 else 20
    risk = (1 + evidence.count(0)) / (prior + len(evidence))
    expected = hot + max(0.0, cold - hot) * risk
    return expected, None if spent + expected <= miss * _budget(cfg) else "budget"


def _can_afford_ping(agent: Any, *, cfg: dict[str, Any] | None = None) -> bool:
    eff_cfg = cfg if cfg is not None else _effective_cfg(agent)
    return not _cost_limit_reached(agent, cfg=eff_cfg) and _ping_budget(agent, eff_cfg)[1] is None


def _stop_after_ping(result: dict[str, Any], spent: float, ratio: float) -> str | None:
    if result.get("cache_reported") is False:
        return "cache_unreported"
    if not result.get("cached_tokens"):
        return "cache_miss"
    budget = float(result.get("miss_cost_usd") or 0) * ratio
    # The next ping should be similar in size. Avoid crossing the budget by one full request.
    if spent + float(result.get("ping_cost_usd") or 0) > budget:
        return "budget"
    return None


class _MergedEvent:
    """Waitable stop signal triggered when either the keepalive stop event or agent cancel event fires."""

    def __init__(self, primary: threading.Event, *others: threading.Event) -> None:
        self._events = (primary, *others)

    def is_set(self) -> bool:
        return any(ev.is_set() for ev in self._events)

    def wait(self, timeout: float | None = None) -> bool:
        if self.is_set():
            return True
        self._events[0].wait(min(0.05, timeout) if timeout is not None else 0.05)
        return self.is_set()


def _http_post_json(url: str, headers: dict[str, str], body: dict[str, Any],
                    stop_event: Any, timeout_s: float = PING_TIMEOUT_S,
                    agent: Any = None) -> tuple[int, bytes]:
    """Minimal interruptible HTTP/HTTPS JSON POST using `_auth.ssl_context()`, system proxy support,
    and session compression policy (`compress_requests`)."""
    parsed = urllib.parse.urlsplit(url)
    host = parsed.hostname or ""
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    path = f"{parsed.path or '/'}?{parsed.query}" if parsed.query else (parsed.path or "/")
    raw_payload = json.dumps(body, ensure_ascii=False).encode("utf-8", "backslashreplace")
    payload, prepared_headers = _providers._prepare_post_payload(agent, host, headers, raw_payload)
    req_headers = {**prepared_headers, "Content-Length": str(len(payload)), "Connection": "close"}
    if not any(k.lower() == "user-agent" for k in req_headers):
        req_headers["User-Agent"] = str(getattr(agent, "user_agent", "") or _auth.USER_AGENT)

    dummy = SimpleNamespace(_set_abort=lambda _fn: None, _cancel=stop_event)
    done = threading.Event()
    with _providers._SocketTracker(dummy) as tracker:
        def _watch_cancel() -> None:
            while not done.is_set():
                if stop_event.wait(0.05):
                    if not done.is_set():
                        tracker.abort()
                    return

        threading.Thread(target=_watch_cancel, name="umivo-keepalive-abort", daemon=True).start()
        try:
            if _providers._uses_proxy(parsed.scheme, host):
                opener = _providers._abortable_opener(tracker)
                req = urllib.request.Request(url, data=payload, headers=req_headers, method="POST")
                try:
                    with opener.open(req, timeout=timeout_s) as resp:
                        return int(getattr(resp, "status", 200)), resp.read(256_000)
                except urllib.error.HTTPError as exc:
                    return int(exc.code), (exc.read(256_000) if hasattr(exc, "read") else b"")
            http_conn, https_conn = _providers._tracked_conn_classes(tracker)
            conn: http.client.HTTPConnection = (
                https_conn(host, port, timeout=timeout_s, context=_auth.ssl_context())
                if parsed.scheme == "https" else http_conn(host, port, timeout=timeout_s)
            )
            try:
                conn.request("POST", path, body=payload, headers=req_headers)
                resp = conn.getresponse()
                return resp.status, resp.read(256_000)
            finally:
                _providers._close_quietly(conn)
        finally:
            done.set()


def _record_journal(agent: Any, journal_wrapper: Callable[[Callable[[], None]], None] | None,
                    **fields: Any) -> None:
    if _session_deleted(agent):
        return

    def _write() -> None:
        if _session_deleted(agent):
            return
        with contextlib.suppress(Exception):
            agent.journal("keepalive_ping", **fields)
    if journal_wrapper is not None:
        with contextlib.suppress(Exception):
            journal_wrapper(_write)
    else:
        _write()


def send_keepalive_ping(agent: Any, stop_event: threading.Event, *, mode: str = "inflight",
                        transport: Callable[[str, dict[str, str], dict[str, Any], threading.Event], tuple[int, bytes]] | None = None,
                        journal_wrapper: Callable[[Callable[[], None]], None] | None = None,
                        ) -> dict[str, Any]:
    """Send one out-of-band keep-alive ping and return metrics without touching conversation transcript/cost."""
    if stop_event.is_set():
        return {"ok": False, "stop_reason": "cancelled"}
    if _session_deleted(agent):
        return {"ok": False, "stop_reason": "deleted"}
    expected = _expected_state(agent)
    lease_id: str | None = None
    lease_released = [False]
    if mode == "idle":
        lease_id, block_reason = _reserve_idle_slot(agent, expected)
        if block_reason is not None:
            return {"ok": False, "stop_reason": block_reason}
    else:
        _, block = _ping_budget(agent, _effective_cfg(agent))
        if block or _cost_limit_reached(agent):
            return {"ok": False, "stop_reason": block or "cost_limit"}
    try:
        try:
            built = build_ping_request(agent)
        except Exception:  # Provider configuration may change while a background timer is waiting.
            if stop_event.is_set():
                return {"ok": False, "stop_reason": "cancelled"}
            _record_journal(agent, journal_wrapper, ok=False, mode=mode, status=0,
                            stop_reason="request_error", latency_s=0.0)
            return {"ok": False, "stop_reason": "request_error"}
        if built is None:
            return {"ok": False, "stop_reason": "unsupported"}
        if stop_event.is_set():
            return {"ok": False, "stop_reason": "cancelled"}
        if _session_deleted(agent):
            return {"ok": False, "stop_reason": "deleted"}
        url, headers, body = built
        route = dict(getattr(agent, "cfg", None) or {})
        prev_warm_ts = _number(agent.meta.get("last_cache_warm_at"))
        prev_ctx = _context(agent)
        req_sent_at = time.time()
        obs_gap = max(0.0, req_sent_at - prev_warm_ts) if prev_warm_ts else 0.0
        t0 = time.monotonic()
        try:
            if transport is not None:
                status, raw = transport(url, headers, body, stop_event)
            else:
                status, raw = _http_post_json(url, headers, body, stop_event, agent=agent)
        except Exception:  # noqa: BLE001
            reason = "cancelled" if stop_event.is_set() else "network_error"
            record_cache_observation(route, gap_s=obs_gap, hit=None, context_tokens=prev_ctx, ping=True)
            _record_journal(agent, journal_wrapper, ok=False, mode=mode, status=0,
                            stop_reason=reason, usage_pending=True, latency_s=round(time.monotonic() - t0, 2))
            return {"ok": False, "stop_reason": reason, "usage_pending": True}

        latency_s = round(time.monotonic() - t0, 2)
        text = raw.decode("utf-8", "replace")
        if status == 429 and "keepalive_quota_guard" in text:
            _record_journal(agent, journal_wrapper, ok=False, mode=mode, status=status,
                            stop_reason="quota_guard", error=text[:200], latency_s=latency_s)
            return {"ok": False, "status": status, "stop_reason": "quota_guard", "latency_s": latency_s}
        if status in (400, 401, 402, 403, 404, 422, 429):
            reason = "quota_guard" if status in (402, 429) else "http_error"
            _record_journal(agent, journal_wrapper, ok=False, mode=mode, status=status,
                            stop_reason=reason, error=text[:200], latency_s=latency_s)
            return {"ok": False, "status": status, "stop_reason": reason, "latency_s": latency_s}
        if status < 200 or status >= 300:
            _record_journal(agent, journal_wrapper, ok=False, mode=mode, status=status,
                            stop_reason="server_error", error=text[:200], latency_s=latency_s)
            return {"ok": False, "status": status, "stop_reason": "server_error", "latency_s": latency_s}

        try:
            data = json.loads(text)
            if (not isinstance(data, dict) or data.get("error")
                    or data.get("status") in ("failed", "cancelled", "canceled")):
                raise ValueError("unsuccessful warm-up")
            in_tok, cached_tok, out_tok = _extract_usage(data)
            u_raw = data.get("usage") if isinstance(data, dict) else None
            cached_reported = _providers.cache_read_tokens(u_raw) if isinstance(u_raw, dict) else None
            write_tok = (_providers.cache_write_tokens(u_raw) or 0) if isinstance(u_raw, dict) else 0
            if in_tok <= 0 or not 0 <= cached_tok <= in_tok or out_tok < 0:
                raise ValueError("invalid warm-up usage")
        except (ValueError, TypeError, OverflowError):
            # A proxy can return an HTTP 200 error page. Do not extend the TTL or
            # run more chargeable pings without evidence of processed input.
            _record_journal(agent, journal_wrapper, ok=False, mode=mode, status=status,
                            stop_reason="invalid_response", latency_s=latency_s)
            return {"ok": False, "status": status, "stop_reason": "invalid_response", "latency_s": latency_s}
        ping_cost, miss_cost = _estimate_costs(agent, in_tok, cached_tok, out_tok, write_tok=write_tok, cfg=route)
        now_ts = time.time()
        repeatable = min(prev_ctx, in_tok)
        if cached_reported is not None and not write_tok and repeatable >= 1000:
            if cached_reported == 0 or cached_reported >= repeatable * SUBSTANTIAL_HIT_RATIO:
                record_cache_observation(route, gap_s=obs_gap, hit=cached_reported > 0,
                                         context_tokens=prev_ctx, ping=True)
        cancelled_in_commit = [False]
        deleted_in_commit = [False]
        stale_in_commit = [False]

        def _commit_success() -> None:
            # The controller lock serializes stop-on-submit with this check. A late
            # response may update spend on disk, never the new turn in memory.
            cancelled_in_commit[0] = stop_event.is_set()
            if _session_deleted(agent):
                deleted_in_commit[0] = True
                return
            with contextlib.ExitStack() as stack:
                session_dir = getattr(agent, "h", None)
                state_dir = getattr(agent, "state_dir", None)
                session_locked_elsewhere = False
                if mode == "idle" and session_dir is not None:
                    if not session_dir.is_dir():
                        deleted_in_commit[0] = True
                        return
                    try:
                        stack.enter_context(
                            _osutil.file_lock(_osutil.session_lock_path(session_dir), exclusive=True, blocking=False)
                        )
                    except BlockingIOError:
                        session_locked_elsewhere = True
                    except OSError:
                        pass
                if _session_deleted(agent):
                    deleted_in_commit[0] = True
                    return
                if (mode == "idle" or cancelled_in_commit[0]) and state_dir is not None:
                    if not state_dir.is_dir():
                        deleted_in_commit[0] = True
                        return
                    try:
                        stack.enter_context(
                            _osutil.file_lock(state_dir / "keepalive.lock", exclusive=True, blocking=True)
                        )
                    except OSError:
                        pass
                if _session_deleted(agent):
                    deleted_in_commit[0] = True
                    return
                disk_meta = _read_disk_meta(agent)
                if (cancelled_in_commit[0] or session_locked_elsewhere
                        or _is_disk_stale(agent, mode=mode, expected=expected, disk_meta=disk_meta)):
                    # Another window or terminal is running a turn or advanced/rewound/reconfigured this session
                    # while our ping was in flight. Never overwrite meta.json with stale counters; preserve the
                    # newer state and record only this billable ping's spend.
                    if isinstance(disk_meta, dict) and state_dir is not None:
                        _backfill_reported_tokens(disk_meta, agent, keepalive_only=True)
                        disk_meta["keepalive_pings"] = int(disk_meta.get("keepalive_pings") or 0) + 1
                        disk_meta["keepalive_cost_usd"] = round(
                            float(disk_meta.get("keepalive_cost_usd") or 0.0) + ping_cost, 6
                        )
                        disk_meta["keepalive_input_tokens"] = int(disk_meta.get("keepalive_input_tokens") or 0) + in_tok
                        disk_meta["keepalive_cached_tokens"] = int(disk_meta.get("keepalive_cached_tokens") or 0) + cached_tok
                        disk_meta["keepalive_output_tokens"] = int(disk_meta.get("keepalive_output_tokens") or 0) + out_tok
                        if cached_reported is None:
                            disk_meta["keepalive_unreported"] = int(disk_meta.get("keepalive_unreported") or 0) + 1
                        else:
                            disk_meta["keepalive_reported_input_tokens"] = (
                                int(disk_meta.get("keepalive_reported_input_tokens") or 0) + in_tok
                            )
                            if cached_reported > 0:
                                disk_meta["keepalive_hits"] = int(disk_meta.get("keepalive_hits") or 0) + 1
                            else:
                                disk_meta["keepalive_misses"] = int(disk_meta.get("keepalive_misses") or 0) + 1
                        disk_meta["cache_stats_version"] = 2
                        with contextlib.suppress(Exception):
                            _osutil.atomic_write_text(
                                state_dir / "meta.json",
                                json.dumps(disk_meta, ensure_ascii=False, indent=2) + "\n",
                                private=True,
                            )
                    if lease_id is not None:
                        _remove_lease_unlocked(agent, lease_id)
                        lease_released[0] = True
                    with contextlib.suppress(Exception):
                        agent.journal("keepalive_ping", ok=True, mode=mode, status=status, input_tokens=in_tok,
                                      cached_tokens=cached_tok, cache_reported=cached_reported is not None,
                                      output_tokens=out_tok, cost_usd=round(ping_cost, 6), latency_s=latency_s,
                                      cancelled=cancelled_in_commit[0], stale=True)
                    stale_in_commit[0] = True
                    return
                if isinstance(disk_meta, dict):
                    _backfill_reported_tokens(agent.meta, agent)
                    d_pings = int(disk_meta.get("keepalive_pings") or 0)
                    a_pings = int(agent.meta.get("keepalive_pings") or 0)
                    d_in_m = int(disk_meta.get("keepalive_input_tokens") or 0)
                    a_in_m = int(agent.meta.get("keepalive_input_tokens") or 0)
                    d_kc_m = float(disk_meta.get("keepalive_cost_usd") or 0.0)
                    a_kc_m = float(agent.meta.get("keepalive_cost_usd") or 0.0)
                    if d_pings > a_pings or d_in_m > a_in_m or d_kc_m > a_kc_m:
                        _backfill_reported_tokens(disk_meta, agent, keepalive_only=True)
                        # Same transcript state, but another window may have recorded earlier keepalive pings:
                        # merge monotonic keepalive counters before adding this ping's cost.
                        for k_int in (
                            "keepalive_pings", "keepalive_input_tokens", "keepalive_cached_tokens",
                            "keepalive_output_tokens", "keepalive_reported_input_tokens",
                            "keepalive_hits", "keepalive_misses", "keepalive_unreported",
                        ):
                            agent.meta[k_int] = max(
                                int(agent.meta.get(k_int) or 0),
                                int(disk_meta.get(k_int) or 0),
                            )
                        agent.meta["keepalive_cost_usd"] = max(a_kc_m, d_kc_m)
                        if disk_meta.get("keepalive_reported_input_unknown"):
                            agent.meta["keepalive_reported_input_unknown"] = True
                    ver = max(int(agent.meta.get("cache_stats_version") or 0), int(disk_meta.get("cache_stats_version") or 0))
                    if ver > 0:
                        agent.meta["cache_stats_version"] = ver
                    if int(agent.meta.get("keepalive_unreported") or 0) == 0 and not agent.meta.get("keepalive_reported_input_unknown"):
                        k_in_m = int(agent.meta.get("keepalive_input_tokens") or 0)
                        if k_in_m > int(agent.meta.get("keepalive_reported_input_tokens") or 0):
                            agent.meta["keepalive_reported_input_tokens"] = k_in_m
                    if mode == "idle" and isinstance(disk_meta.get("idle_warming"), dict):
                        d_idle = disk_meta["idle_warming"]
                        a_idle = agent.meta.get("idle_warming")
                        if not isinstance(a_idle, dict):
                            a_idle = {}
                            agent.meta["idle_warming"] = a_idle
                        a_idle["pings"] = max(int(a_idle.get("pings") or 0), int(d_idle.get("pings") or 0))
                        a_idle["spent"] = max(float(a_idle.get("spent") or 0.0), float(d_idle.get("spent") or 0.0))
                # A paid cold read is still usage, but must not re-arm warming after a reconnect.
                agent.meta["last_cache_warm_at"] = now_ts if cached_tok else 0.0
                if mode == "idle":
                    # Share the allowance across tab switches, reconnects and app restarts.
                    idle = agent.meta.get("idle_warming")
                    if not isinstance(idle, dict):
                        idle = {}
                        agent.meta["idle_warming"] = idle
                    idle["pings"] = int(idle.get("pings") or 0) + 1
                    idle["spent"] = float(idle.get("spent") or 0.0) + ping_cost
                    idle["last_cost"] = ping_cost
                    idle["miss_cost"] = miss_cost
                _backfill_reported_tokens(agent.meta, agent)
                agent.meta["keepalive_pings"] = int(agent.meta.get("keepalive_pings") or 0) + 1
                agent.meta["keepalive_cost_usd"] = round(float(agent.meta.get("keepalive_cost_usd") or 0.0) + ping_cost, 6)
                agent.meta["keepalive_input_tokens"] = int(agent.meta.get("keepalive_input_tokens") or 0) + in_tok
                agent.meta["keepalive_cached_tokens"] = int(agent.meta.get("keepalive_cached_tokens") or 0) + cached_tok
                agent.meta["keepalive_output_tokens"] = int(agent.meta.get("keepalive_output_tokens") or 0) + out_tok
                if cached_reported is None:
                    agent.meta["keepalive_unreported"] = int(agent.meta.get("keepalive_unreported") or 0) + 1
                else:
                    agent.meta["keepalive_reported_input_tokens"] = (
                        int(agent.meta.get("keepalive_reported_input_tokens") or 0) + in_tok
                    )
                    if cached_reported > 0:
                        agent.meta["keepalive_hits"] = int(agent.meta.get("keepalive_hits") or 0) + 1
                    else:
                        agent.meta["keepalive_misses"] = int(agent.meta.get("keepalive_misses") or 0) + 1
                agent.meta["cache_stats_version"] = 2
                prev_skip = getattr(agent, "_skip_keepalive_lock", False)
                try:
                    agent._skip_keepalive_lock = True
                    with contextlib.suppress(Exception):
                        agent.save_meta()
                finally:
                    agent._skip_keepalive_lock = prev_skip
                if lease_id is not None:
                    _remove_lease_unlocked(agent, lease_id)
                    lease_released[0] = True
                with contextlib.suppress(Exception):
                    agent.journal(
                        "keepalive_ping",
                        ok=True, mode=mode, status=status, input_tokens=in_tok, cached_tokens=cached_tok,
                        cache_reported=(cached_reported is not None),
                        output_tokens=out_tok, cost_usd=round(ping_cost, 6), latency_s=latency_s,
                    )

        if journal_wrapper is not None:
            with contextlib.suppress(Exception):
                journal_wrapper(_commit_success)
        else:
            _commit_success()

        cancelled = cancelled_in_commit[0] or stop_event.is_set()
        if deleted_in_commit[0]:
            return {"ok": False, "stop_reason": "deleted"}
        if stale_in_commit[0] or cancelled:
            return {
                "ok": False, "status": status, "stop_reason": "cancelled" if cancelled else "stale",
                "input_tokens": in_tok, "cached_tokens": cached_tok, "output_tokens": out_tok,
                "cache_reported": cached_reported is not None,
                "ping_cost_usd": ping_cost, "miss_cost_usd": miss_cost, "latency_s": latency_s,
            }
        return {
            "ok": True, "status": status, "input_tokens": in_tok, "cached_tokens": cached_tok,
            "output_tokens": out_tok, "cache_reported": cached_reported is not None,
            "ping_cost_usd": ping_cost, "miss_cost_usd": miss_cost,
            "latency_s": latency_s, "warm_at": now_ts if cached_tok else 0.0,
        }
    finally:
        if lease_id is not None and not lease_released[0]:
            _release_idle_slot(agent, lease_id)


class InFlightKeepAlive:
    """Level 1: context manager that warms the prompt cache during long tool executions (default bash > 3.5m
    when context >= 16K). Zero threads spawned on short/small-context turns."""

    def __init__(self, agent: Any) -> None:
        self.agent = agent
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.pings_sent = 0
        self.stop_reason: str | None = None

    def _should_start(self) -> bool:
        cfg = _effective_cfg(self.agent)
        if cfg.get("cache_keepalive_inflight", True) is False:
            return False
        if not is_supported(self.agent):
            return False
        min_ctx = cfg.get("cache_keepalive_min_context", DEFAULT_INFLIGHT_MIN_CONTEXT)
        return (type(min_ctx) is int and 0 <= min_ctx <= int(self.agent.meta.get("last_context_tokens") or 0)
                and _can_afford_ping(self.agent, cfg=cfg))

    def __enter__(self) -> "InFlightKeepAlive":
        if not self._should_start():
            return self
        cfg = _effective_cfg(self.agent)
        limit = cfg.get("cache_keepalive_max_inflight_pings")
        max_pings = DEFAULT_MAX_INFLIGHT_PINGS if limit is None else limit
        budget_ratio = _budget(cfg)
        if type(max_pings) is not int or max_pings <= 0 or budget_ratio == 0:
            return self

        def _loop() -> None:
            spent = 0.0
            ping_stop: Any = _MergedEvent(self._stop, self.agent._cancel) if hasattr(self.agent, "_cancel") else self._stop
            for ping_idx in range(max_pings):
                ttl_s = float(effective_ttl_s(self.agent.cfg, _context(self.agent))[0])
                cur_interval = effective_interval_s(self.agent.cfg, _context(self.agent))
                wait_s = cur_interval
                if ping_idx == 0:
                    warm_at = float(self.agent.meta.get("last_cache_warm_at") or 0.0)
                    if warm_at > 0.0:
                        age = time.time() - warm_at
                        if not 0.0 <= age < ttl_s:
                            self.stop_reason = "expired"
                            return
                        wait_s = max(0.0, cur_interval - age)
                if wait_s > 0.0 and self._wait_or_cancel(wait_s):
                    return
                # A laptop can sleep past the TTL while a command is running.
                warm_at = self.agent.meta.get("last_cache_warm_at")
                if warm_at is not None and not 0 <= time.time() - warm_at < float(effective_ttl_s(self.agent.cfg, _context(self.agent))[0]):
                    self.stop_reason = "expired"
                    return
                _, block = _ping_budget(self.agent, _effective_cfg(self.agent), spent=spent)
                if block:
                    self.stop_reason = block
                    return
                res = send_keepalive_ping(self.agent, ping_stop, mode="inflight")
                if not res.get("ok"):
                    self.stop_reason = str(res.get("stop_reason") or "error")
                    return
                self.pings_sent += 1
                spent += float(res.get("ping_cost_usd") or 0.0)
                self.stop_reason = ("cost_limit" if _cost_limit_reached(self.agent)
                                    else _stop_after_ping(res, spent, budget_ratio))
                if self.stop_reason:
                    return
            self.stop_reason = "max_pings"

        self._thread = threading.Thread(target=_loop, name="umivo-keepalive-inflight", daemon=True)
        self._thread.start()
        return self

    def _wait_or_cancel(self, seconds: float) -> bool:
        deadline = time.monotonic() + seconds
        while True:
            if self._stop.is_set() or self.agent._cancel.is_set():
                return True
            rem = deadline - time.monotonic()
            if rem <= 0:
                return False
            self._stop.wait(min(0.25, rem))

    def __exit__(self, *_exc: Any) -> None:
        self._stop.set()
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=1.0)


def inflight(agent: Any) -> InFlightKeepAlive:
    return InFlightKeepAlive(agent)


def _idle_delay(cfg: dict[str, Any], pings: int, context_tokens: int = 0) -> float:
    # Back off on subsequent warm-ups. Respect explicit intervals and leave
    # room for the HTTP deadline before the estimated expiry.
    interval = effective_interval_s(cfg, context_tokens)
    if not pings or cfg.get("cache_keepalive_interval_s"):
        return interval
    ttl = effective_ttl_s(cfg, context_tokens)[0]
    return max(interval, min(ttl * 0.85, ttl - PING_TIMEOUT_S - 5))


class IdleKeepAlive:
    """Level 2: presence-gated opt-in idle cache warming between turns for a single session.

    Guardrails:
    - Eligible only when `last_context_tokens >= cache_keepalive_idle_min_context` (default 25K) and supported.
    - At most 2 idle pings (8 for DeepSeek) by default. Forecast the next ping before spending.
    - Stops immediately if browser presence is stale, quota <20%,
      or on any session mutation (new message, model/effort change, rewind, compaction, close).
    """

    def __init__(self, agent: Any, *, on_change: Callable[[dict[str, Any]], None] | None = None,
                 journal_wrapper: Callable[[Callable[[], None]], None] | None = None) -> None:
        self.agent = agent
        self._on_change = on_change
        self._journal_wrapper = journal_wrapper
        self._lock = threading.Lock()
        self._active = False
        self._warming = False
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._pings = 0
        self._spent_usd = 0.0
        self._last_presence_at = 0.0
        self._quota_low = False
        self._stop_reason: str | None = None

    def eligible(self) -> bool:
        if _session_deleted(self.agent):
            return False
        cfg = _effective_cfg(self.agent)
        if not is_supported(self.agent) or not effective_max_idle_pings(cfg) or not _budget(cfg):
            return False
        session_dir = getattr(self.agent, "h", None)
        if session_dir is not None and _osutil.is_file_locked(_osutil.session_lock_path(session_dir)):
            return False
        expected = _expected_state(self.agent)
        disk_meta = _read_disk_meta(self.agent)
        if _is_disk_stale(self.agent, mode="idle", expected=expected, disk_meta=disk_meta):
            return False
        idle = _effective_idle_warming(self.agent, disk_meta=disk_meta)
        active_count, active_est = _active_lease_stats(self.agent, expected)
        if int(idle.get("pings") or 0) + active_count >= effective_max_idle_pings(cfg):
            return False
        budget_ratio = _budget(cfg)
        if idle and float(idle.get("spent") or 0.0) + active_est + float(idle.get("last_cost") or 0.0) > float(idle.get("miss_cost") or 0.0) * budget_ratio:
            return False
        if _deepseek_idle_invalidates_thinking(self.agent):
            return False
        min_ctx = cfg.get("cache_keepalive_idle_min_context", DEFAULT_IDLE_MIN_CONTEXT)
        if type(min_ctx) is not int or not 0 <= min_ctx <= int(self.agent.meta.get("last_context_tokens") or 0):
            return False
        # Never fire a full-price cold prefill ping on an old/historical chat whose cache has already expired.
        warm_at = float(self.agent.meta.get("last_cache_warm_at") or 0.0)
        if warm_at <= 0.0:
            return False
        ttl_s, _ttl_src = effective_ttl_s(cfg, _context(self.agent))
        age = time.time() - warm_at
        if not 0.0 <= age < float(ttl_s):
            return False
        if active_count > 0 and _cost_limit_reached(self.agent, disk_meta=disk_meta, extra_reserved=active_est, cfg=cfg):
            return False
        return (not _cost_limit_reached(self.agent, disk_meta=disk_meta, cfg=cfg)
                and _ping_budget(self.agent, cfg, spent=float(idle.get("spent") or 0.0), disk_meta=disk_meta)[1] is None)

    def is_warming(self) -> bool:
        with self._lock:
            return self._active or self._warming

    def status(self) -> dict[str, Any]:
        cfg = _effective_cfg(self.agent)
        m = self.agent.meta
        max_pings = effective_max_idle_pings(cfg)
        ttl_s, ttl_source = effective_ttl_s(cfg, _context(self.agent))
        warm_at = float(m.get("last_cache_warm_at") or 0.0)
        remaining_ttl_s = (
            round(max(0.0, float(ttl_s) - max(0.0, time.time() - warm_at)), 1)
            if warm_at > 0.0 else 0.0
        )
        idle_now = _effective_idle_warming(self.agent)
        raw_min_ctx = cfg.get("cache_keepalive_idle_min_context")
        min_ctx_val = raw_min_ctx if type(raw_min_ctx) is int and raw_min_ctx >= 0 else DEFAULT_IDLE_MIN_CONTEXT
        interval_val = int(adaptive_idle_delay_s(
            cfg, int(idle_now.get("pings") or 0), turn_gaps=m.get("turn_gaps_s"), ttl_s=ttl_s,
        ))
        with self._lock:
            return {
                "eligible": self.eligible(),
                "active": self._active,
                "warming": self._warming,
                "warm_at": m.get("last_cache_warm_at"),
                "ttl_s": ttl_s,
                "ttl_source": ttl_source,
                "context_band": context_band(_context(self.agent)),
                "remaining_ttl_s": remaining_ttl_s,
                "interval_s": interval_val,
                "pings": int(idle_now.get("pings") or 0),
                "max_pings": max_pings,
                "presence_timeout_s": int(effective_presence_timeout_s(cfg, _context(self.agent))),
                "allow_hidden": allows_hidden_tab(cfg),
                "quota_low": self._quota_low,
                "stop_reason": self._stop_reason,
                "min_context": min_ctx_val,
            }

    def _notify(self) -> None:
        cb = self._on_change
        if cb is not None:
            with contextlib.suppress(Exception):
                cb(self.status())

    def stop(self, reason: str | None = None, *, notify: bool = True, clear_reason: bool = False) -> dict[str, Any]:
        with self._lock:
            was_active = self._active or self._warming
            self._active = False
            self._warming = False
            if clear_reason:
                self._stop_reason = None
            elif reason is not None:
                self._stop_reason = reason
            self._stop.set()
            t = self._thread
            self._thread = None
        # A controller may be holding the same lock its worker needs to finish accounting.
        if self._journal_wrapper is None and t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=1.0)
        st = self.status()
        if notify and (was_active or reason is not None):
            self._notify()
        return st

    def update(self, *, enabled: bool | None = None, presence: bool = False,
               quota_low: bool | None = None, reason: str | None = None, busy: bool = False) -> dict[str, Any]:
        now_ts = time.time()
        with self._lock:
            if presence:
                self._last_presence_at = now_ts
            if quota_low is not None:
                self._quota_low = bool(quota_low)
        if self._quota_low:
            return self.stop("quota_guard")
        if enabled is False:
            return self.stop(reason or "disabled")
        if busy:
            return self.stop(None, notify=False)
        if enabled is True:
            if not self.eligible():
                return self.stop("not_eligible")
            self._start(now_ts)
            return self.status()
        return self.status()

    def _start(self, now_ts: float) -> None:
        with self._lock:
            if self._active:
                self._last_presence_at = now_ts
                return
            self._active = True
            self._warming = False
            raw_idle = self.agent.meta.get("idle_warming")
            idle = raw_idle if isinstance(raw_idle, dict) else {}
            self._pings = idle.get("pings", 0)
            self._spent_usd = idle.get("spent", 0.0)
            self._stop_reason = None
            self._last_presence_at = now_ts
            self._stop = threading.Event()
            stop_ev = self._stop
            t = threading.Thread(target=self._run, args=(stop_ev,), name="umivo-keepalive-idle", daemon=True)
            self._thread = t
            t.start()
        self._notify()

    def _run(self, stop_ev: threading.Event) -> None:
        cfg = _effective_cfg(self.agent)
        max_pings = effective_max_idle_pings(cfg)
        budget_ratio = _budget(cfg)
        presence_timeout_s = effective_presence_timeout_s(cfg, _context(self.agent))
        idle_started_at = float(self.agent.meta.get("last_cache_warm_at") or time.time())
        collisions = 0

        while self._pings < max_pings:
            cfg = _effective_cfg(self.agent)
            max_pings = effective_max_idle_pings(cfg)
            if self._pings >= max_pings:
                break
            ttl_i, _ = effective_ttl_s(cfg, _context(self.agent))
            ttl_s = float(ttl_i)
            # Sleep until the next scheduled ping (respecting how recently the cache was already warmed).
            warm_at = float(self.agent.meta.get("last_cache_warm_at") or 0.0)
            elapsed_since_warm = max(0.0, time.time() - warm_at) if warm_at else ttl_s
            if elapsed_since_warm >= ttl_s:
                with self._lock:
                    if stop_ev.is_set() or stop_ev is not self._stop:
                        return
                    self._active = False
                    self._stop_reason = "expired"
                self._notify()
                return
            delay_s = adaptive_idle_delay_s(
                cfg, self._pings, turn_gaps=self.agent.meta.get("turn_gaps_s"), ttl_s=ttl_i,
            )
            wait_s = max(1.0, delay_s - elapsed_since_warm)
            deadline = time.monotonic() + wait_s
            auto_stopped = False
            while True:
                if stop_ev.is_set():
                    return
                with self._lock:
                    if not self._active or stop_ev.is_set() or stop_ev is not self._stop:
                        return
                    if self._quota_low:
                        self._active = False
                        self._stop_reason = "quota_guard"
                        auto_stopped = True
                        break
                    if time.time() - self._last_presence_at > presence_timeout_s:
                        self._active = False
                        self._stop_reason = "idle_away"
                        auto_stopped = True
                        break
                rem = deadline - time.monotonic()
                if rem <= 0:
                    break
                stop_ev.wait(min(1.0, rem))

            if auto_stopped:
                self._notify()
                return

            # Sync peer window's warm timestamp & ping count before firing so two windows don't back-to-back double-ping.
            disk_meta = _read_disk_meta(self.agent)
            if isinstance(disk_meta, dict) and not _is_disk_stale(self.agent, mode="idle", disk_meta=disk_meta):
                d_warm = float(disk_meta.get("last_cache_warm_at") or 0.0)
                if d_warm > warm_at:
                    self.agent.meta["last_cache_warm_at"] = d_warm
                    if isinstance(disk_meta.get("idle_warming"), dict):
                        self.agent.meta["idle_warming"] = dict(disk_meta["idle_warming"])
                        self._pings = max(self._pings, int(disk_meta["idle_warming"].get("pings") or 0))
                        self._spent_usd = max(self._spent_usd, float(disk_meta["idle_warming"].get("spent") or 0.0))
                    if self._pings < max_pings and max(0.0, time.time() - d_warm) < delay_s * 0.5:
                        continue

            # Opt-in expected-value guard: disabled by default until paired live A/B benchmarks prove savings.
            if cfg.get("cache_keepalive_adaptive_ev") is True:
                ctx_now = int(self.agent.meta.get("last_context_tokens") or 0)
                est_ping, _ = _ping_budget(self.agent, cfg)
                _, est_miss = _estimate_costs(self.agent, ctx_now, ctx_now, 1)
                cur_warm = float(self.agent.meta.get("last_cache_warm_at") or idle_started_at)
                cur_expiry = max(0.0, (cur_warm + ttl_s) - idle_started_at)
                if should_skip_low_ev_ping(
                    est_ping, est_miss,
                    elapsed_idle_s=max(0.0, time.time() - idle_started_at),
                    extension_s=ttl_s,
                    current_expiry_s=cur_expiry,
                    turn_gaps=self.agent.meta.get("turn_gaps_s"),
                ):
                    with self._lock:
                        if stop_ev.is_set() or stop_ev is not self._stop:
                            return
                        self._active = False
                        self._stop_reason = "low_ev"
                    self._notify()
                    return

            stopped_now = False
            with self._lock:
                if not self._active or stop_ev.is_set() or stop_ev is not self._stop:
                    return
                if not self.eligible():
                    self._active = False
                    self._stop_reason = "deleted" if _session_deleted(self.agent) else "not_eligible"
                    stopped_now = True
                else:
                    self._warming = True
            self._notify()
            if stopped_now:
                return

            res = send_keepalive_ping(
                self.agent, stop_ev, mode="idle", journal_wrapper=self._journal_wrapper,
            )

            retry_wait = 0.0
            with self._lock:
                if stop_ev.is_set() or stop_ev is not self._stop:
                    return
                self._warming = False
                if not self._active:
                    return
                if not res.get("ok"):
                    reason = str(res.get("stop_reason") or "error")
                    if reason == "concurrent_ping" and collisions < 3:
                        collisions += 1
                        retry_wait = min(5.0, max(1.0, delay_s * 0.25))
                    else:
                        self._active = False
                        self._stop_reason = reason
                        stopped_now = True
                else:
                    collisions = 0
                    self._pings += 1
                    self._spent_usd += float(res.get("ping_cost_usd") or 0.0)
                    self._stop_reason = ("cost_limit" if _cost_limit_reached(self.agent)
                                         else _stop_after_ping(res, self._spent_usd, budget_ratio))
                    if self._stop_reason:
                        self._active = False
                        stopped_now = True
            self._notify()
            if stopped_now:
                return
            if retry_wait > 0.0:
                stop_ev.wait(retry_wait)
        with self._lock:
            if stop_ev.is_set() or stop_ev is not self._stop:
                return
            self._active = False
            self._stop_reason = "max_pings"
        self._notify()
