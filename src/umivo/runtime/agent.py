#!/usr/bin/env python3
"""Umivo runtime: one ReAct loop; the model decides everything else, including what stays in its context.

A run lives in a session directory, $UMIVO_SESSION (default /umivo). Only transcript edits are adopted at run
time:

  prompt.md         system prompt; loaded once at startup
  config.json       runtime settings; loaded once at startup (each key documented in the file)
  task.md           the task statement (first user message)
  transcript.json   the input items sent to the model, rewritten after every turn; an edited file replaces the in-memory
                    transcript before the next call (reverted, with the error shown, if the API rejects it)
  src/              this code when the runtime is copied into a container; edits are not reloaded
  log/              journal.jsonl (every call/tool/note), harness.log, outputs/ (full tool outputs), result.md

The call trace (every request as sent, every outcome, every context edit: calltrace.py) is kept outside this tree, in
calltrace.trace_dir(root), where the model does not look for the context it removed.
  .state/           meta.json (counters, hashes), transcript.last_good.json, last_error.txt

Standard library only, Python 3.9+: the runtime is copied into task containers that only have a system python3.
"""
from __future__ import annotations

import base64
import concurrent.futures
import contextlib
import copy
import errno
import getpass
import hashlib
import http.client
from io import BytesIO
import json
import math
import os
import random
import re
import socket
import ssl
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Callable, Iterator

try:                                   # imported as umivo.runtime.agent
    from . import auth as _auth
    from . import browser_tool as _browser_tool
    from . import providers as _providers
    from . import compaction as _compaction
    from . import diagnostics as _diagnostics
    from . import hashline as _hashline
    from . import image_fit as _image_fit
    from . import image_gen as _image_gen
    from . import keepalive as _keepalive
    from . import osutil as _osutil
    from . import output_filter as _output_filter
    from . import permissions as _permissions
    from . import progress as _progress
    from . import remote as _remote
    from . import safety as _safety
    from . import shellenv as _shellenv
    from . import calltrace as _trace
    from . import web_search as _web_search
except ImportError:                    # run as a script (container mode): its own directory holds the siblings
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import auth as _auth  # noqa: E402
    import browser_tool as _browser_tool  # noqa: E402
    import providers as _providers  # noqa: E402
    import compaction as _compaction  # noqa: E402
    import diagnostics as _diagnostics  # noqa: E402
    import hashline as _hashline  # noqa: E402
    import image_fit as _image_fit  # noqa: E402
    import image_gen as _image_gen  # noqa: E402
    import keepalive as _keepalive  # noqa: E402
    import osutil as _osutil  # noqa: E402
    import output_filter as _output_filter  # noqa: E402
    import permissions as _permissions  # noqa: E402
    import progress as _progress  # noqa: E402
    import remote as _remote  # noqa: E402
    import safety as _safety  # noqa: E402
    import shellenv as _shellenv  # noqa: E402
    import calltrace as _trace  # noqa: E402
    import web_search as _web_search  # noqa: E402
# Re-exported: the stream helpers live with the providers.
StreamFailure, StreamInterrupted = _providers.StreamFailure, _providers.StreamInterrupted
read_stream = _providers.read_stream
image_mime = _providers.image_mime

VERSION = "0.4.10"
H = Path(os.environ.get("UMIVO_SESSION", "/umivo"))
RUNTIME_DIR = Path(__file__).resolve().parent
RETRY_DELAY_S = 0.2
CONNECTION_RETRY_DELAY_S = 5.0
REMOTE_DEADLINE_GRACE_S = 15   # the remote side stops the command this long after this side's own timeout
MAX_STOP_HOOK_RETRIES = 2      # cap forced continuations from stop_check hooks so a failing check cannot loop forever
FLASH_REASONING_CHARS = 16_384
FLASH_SLOW_FAILURE_S = 90
NETWORK_ERRORS = (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException, OSError)
# Error codes that retrying cannot fix (Sign in with ChatGPT errors-and-recovery, plus API quota exhaustion).
NON_RETRYABLE_CODES = {
    "repetition_loop",  # Replaying the same prompt can regenerate the entire loop.
    "subscription_sharing_usage_limit_exceeded", "subscription_sharing_user_not_eligible",
    "subscription_sharing_unsupported_capability", "subscription_sharing_route_not_supported",
    "subscription_sharing_invalid_user", "chatpass_v2_scope_not_authorized",
    "chatpass_v2_invalid_authorization_context", "insufficient_quota",
    "quota_exceeded", "usage_limit_reached", "billing_hard_limit_reached", "invalid_api_key",
    "authentication_error", "permission_error", "invalid_request_error", "context_length_exceeded",
    "model_not_found", "content_policy_violation", "cyber_policy",
    "window_5h_quota_exceeded", "weekly_quota_exceeded", "monthly_quota_exceeded",
}
USAGE_LIMIT_CODE = "subscription_sharing_usage_limit_exceeded"
UMIVO_QUOTA_CODES = ("window_5h_quota_exceeded", "weekly_quota_exceeded", "monthly_quota_exceeded")
# Accept older gateway messages during rolling updates, including envelopes without a string code.
UMIVO_QUOTA_TEXT = re.compile(
    r"^(5-часовой|Недельный|Месячный)(?: \(7д\))? лимит (?:тарифа )?(.+?) исчерпан(?= \(|\.|$)"
)

def _per_million(inp: float, cached: float, write: float, out: float) -> dict[str, float]:
    return {"input": inp / 1e6, "cached_input": cached / 1e6, "cache_write": write / 1e6, "output": out / 1e6}


# USD per token, the prices the model sees in its status line; unknown models show no cost rather than a wrong one.
# Official standard rates (developers.openai.com/api/docs/pricing, read 2026-10-11): input, cached input, cache write,
# output. A request with more than LONG_CONTEXT_ABOVE input tokens is billed entirely at its "long" rates.
# Benchmark runs pin flat gpt-6-astra rates instead (integrations/harbor.py). Prices change: pricing_per_token
# in a session's config.json overrides this table.
LONG_CONTEXT_ABOVE = 272_000
PRICING: dict[str, dict[str, Any]] = {
    "gpt-6.3-astra": {**_per_million(8, 0.40, 10, 40), "long": _per_million(16, 0.80, 20, 60)},
    "gpt-6.2-astra": {**_per_million(8, 0.40, 10, 40), "long": _per_million(16, 0.80, 20, 60)},
    "gpt-6.2-sol": {**_per_million(2, 0.10, 2.50, 10), "long": _per_million(4, 0.20, 5, 15)},
    "gpt-6.1-sol": {**_per_million(2, 0.10, 2.50, 10), "long": _per_million(4, 0.20, 5, 15)},
    "gpt-6.1-terra": {**_per_million(1, 0.05, 1.25, 5), "long": _per_million(2, 0.10, 2.50, 7.50)},
    "gpt-6-astra": {**_per_million(10, 1, 12.50, 50), "long": _per_million(20, 2, 25, 75)},
    "gpt-6-sol": {**_per_million(2, 0.20, 2.50, 10), "long": _per_million(4, 0.40, 5, 15)},
    "gpt-6-luna": {**_per_million(0.10, 0.01, 0.125, 0.50), "long": _per_million(0.20, 0.02, 0.25, 0.75)},
    "gpt-5.6-sol": {**_per_million(4, 0.40, 5, 20), "long": _per_million(8, 0.80, 10, 30)},   # promotional price
    "gpt-5.6-terra": {**_per_million(2, 0.20, 2.50, 12), "long": _per_million(4, 0.40, 5, 18)},
    "gpt-5.6-luna": {**_per_million(0.20, 0.02, 0.25, 1.20), "long": _per_million(0.40, 0.04, 0.50, 1.80)},
    # Anthropic list prices (read 2026-10-06): input, cache read, 5-minute cache write, output.
    "claude-fable-5-2": _per_million(8, 0.20, 10, 40),
    "claude-fable-5-1": _per_million(10, 0.25, 12.50, 50),
    "claude-fable-5": _per_million(10, 1, 12.50, 50),
    "claude-opus-5-5": _per_million(4, 0.20, 5, 20),
    "claude-opus-5": _per_million(5, 0.50, 6.25, 25),
    "claude-opus-4-8": _per_million(5, 0.50, 6.25, 25),
    "claude-opus-4-7": _per_million(5, 0.50, 6.25, 25),
    "claude-opus-4-6": _per_million(5, 0.50, 6.25, 25),
    "claude-sonnet-4-6": _per_million(3, 0.30, 3.75, 15),
    "claude-sonnet-5-5": _per_million(2, 0.20, 2.50, 10),
    "claude-sonnet-5": _per_million(2, 0.20, 2.50, 10),
    "claude-haiku-5-5": {**_per_million(0.10, 0.01, 0.125, 0.50), "long": _per_million(0.50, 0.05, 0.625, 2.50),
                         "long_above": 100_000},
    "claude-haiku-4-5": _per_million(1, 0.10, 1.25, 5),
    "claude-sonnet-4-5": _per_million(3, 0.30, 3.75, 15),
    "claude-opus-4-5": _per_million(5, 0.50, 6.25, 25),
    # Google Gemini, DeepSeek, Moonshot/Kimi, Z.ai/GLM, MiniMax, xAI: input, cache read, cache write, output.
    "gemini-4-neon": _per_million(3.00, 0.15, 3.00, 15.00),
    "gemini-4-hydrogen": _per_million(1.50, 0.075, 1.50, 7.50),
    "gemini-4-carbon": _per_million(2.00, 0.10, 2.00, 10.00),
    "gemini-4-argon": _per_million(2.00, 0.10, 2.00, 10.00),
    "gemini-2.5-pro": {**_per_million(1.25, 0.125, 1.25, 10), "long": _per_million(2.50, 0.25, 2.50, 15),
                       "long_above": 200_000},
    "gemini-2.5-flash": _per_million(0.30, 0.03, 0.30, 2.50),
    "gemini-2.5-flash-lite": _per_million(0.10, 0.01, 0.10, 0.40),
    "deepseek-v4-pro": _per_million(0.66, 0.022, 0.66, 1.98),
    "deepseek-v4.1-flash": _per_million(0.15, 0.003, 0.15, 0.60),
    "deepseek-v4.1-flash-1214": _per_million(0.15, 0.003, 0.15, 0.60),
    "deepseek-flash-1214": _per_million(0.15, 0.003, 0.15, 0.60),
    "deepseek-v4-flash": _per_million(0.15, 0.003, 0.15, 0.60),
    "deepseek-chat": _per_million(0.28, 0.028, 0.28, 0.42),
    "deepseek-reasoner": _per_million(0.28, 0.028, 0.28, 0.42),
    "kimi-k3.1-pro": _per_million(2.00, 0.20, 2.00, 10.00),
    "kimi-k3": _per_million(2.00, 0.20, 3.00, 10.00),
    "kimi-k2.7-code": _per_million(0.60, 0.10, 0.60, 3.50),
    "kimi-k2.6": _per_million(0.60, 0.10, 0.60, 3.00),
    "qwen3.8-max": _per_million(2.00, 0.25, 2.50, 6.00),
    "qwen3.8-flash": _per_million(0.15, 0.016, 0.20, 0.47),
    "glm-5.3": _per_million(1.40, 0.26, 1.40, 4.40),
    "glm-5": _per_million(1.00, 0.20, 1.00, 3.20),
    "glm-4.7": _per_million(0.60, 0.11, 0.60, 2.20),
    "minimax-m4": _per_million(0.80, 0.05, 0.80, 3.10),
    "minimax-m3": {**_per_million(0.30, 0.06, 0.30, 1.20), "long": _per_million(0.60, 0.12, 0.60, 2.40),
                   "long_above": 512_000},
    "minimax-m3.1-flash": _per_million(0.15, 0.015, 0.15, 0.60),
    "mistral-large-4": _per_million(0.70, 0.07, 0.70, 2.10),
    "gpt-oss-120b": _per_million(0.15, 0.075, 0.15, 0.60),
    "grok-4.7": {**_per_million(2.00, 0.50, 2.00, 6.00), "long": _per_million(4.00, 1.00, 4.00, 12.00),
                 "long_above": 200_000},
    "grok-4": _per_million(3.00, 0.75, 3.00, 15.00),
}


_PRICING_CACHE: tuple[str, int, int, dict[str, Any]] | None = None


def cached_pricing(model: str) -> dict[str, Any] | None:
    """Per-token pricing from models.json (populated by `umivo models --sync`), when not in PRICING."""
    global _PRICING_CACHE
    try:
        path = _auth.home() / "models.json"
        st = path.stat()
        key = (str(path), st.st_mtime_ns, st.st_size)
        if _PRICING_CACHE is not None and _PRICING_CACHE[:3] == key:
            models = _PRICING_CACHE[3]
        else:
            data = json.loads(path.read_text(encoding="utf-8"))
            raw_models = data.get("models") if isinstance(data, dict) else None
            models = raw_models if isinstance(raw_models, dict) else {}
            _PRICING_CACHE = (*key, models)
        bm = base_model(model)
        for k in (model, bm, bm.lower()):
            entry = models.get(k)
            if isinstance(entry, dict) and isinstance(entry.get("pricing"), dict):
                return entry["pricing"]
    except (OSError, ValueError):
        pass
    return None


_DATE_SNAPSHOT_RE = re.compile(r"-(?:20\d{2}-?\d{2}-?\d{2}|\d{4})$")


def strip_date_snapshot(model: str) -> str:
    """Drop trailing `-YYYY-MM-DD`, `-YYYYMMDD`, or `-MMDD` snapshot suffix for metadata/pricing fallback."""
    return _DATE_SNAPSHOT_RE.sub("", model)


def lookup_pricing(model: Any) -> dict[str, Any] | None:
    bm = base_model(model)
    direct = PRICING.get(bm)
    if direct is not None:
        return direct
    stripped = strip_date_snapshot(bm)
    if stripped != bm:
        return PRICING.get(stripped)
    return None


def resolve_pricing_rates(cfg: dict[str, Any], input_tokens: int) -> dict[str, float] | None:
    """Resolve effective per-token USD rates for *cfg* at *input_tokens*, honoring `pricing_per_token`,
    built-in `PRICING` (including `long`/`long_above`), `models.json` cached pricing, and Anthropic `1h` TTL."""
    custom_pricing = cfg.get("pricing_per_token")
    pr = custom_pricing if isinstance(custom_pricing, dict) and custom_pricing else None
    if pr is None:
        priced = str(cfg.get("model") or "")
        pr = lookup_pricing(priced) or cached_pricing(priced)
    if not isinstance(pr, dict):
        return None
    rate = pr["long"] if pr.get("long") and input_tokens > int(pr.get("long_above") or LONG_CONTEXT_ABOVE) else pr
    inp_rate = float(rate.get("input") or 0.0)
    cached_rate = float(rate.get("cached_input", 0.0))
    write_rate = float(rate.get("cache_write", inp_rate))
    if not custom_pricing and cfg.get("provider") == "anthropic" and cfg.get("cache_ttl") == "1h":
        write_rate = 2.0 * inp_rate
    out_rate = float(rate.get("output") or 0.0)
    return {
        "input": inp_rate,
        "cached_input": cached_rate,
        "cache_write": write_rate,
        "output": out_rate,
    }


def compute_request_cost(
    cfg: dict[str, Any],
    input_tokens: int,
    cached_tokens: int = 0,
    cache_write_tokens: int = 0,
    output_tokens: int = 0,
) -> float | None:
    """Exact USD cost for a single model call or keep-alive ping using unified pricing rules."""
    rates = resolve_pricing_rates(cfg, input_tokens)
    if rates is None:
        return None
    plain = max(input_tokens - cached_tokens - cache_write_tokens, 0)
    return (
        plain * rates["input"]
        + cached_tokens * rates["cached_input"]
        + cache_write_tokens * rates["cache_write"]
        + output_tokens * rates["output"]
    )


def base_model(model: Any) -> str:
    """The model's own name without a gateway or provider prefix, for the built-in tables: gw-gpt-6-astra ->
    gpt-6-astra, deepseek/deepseek-reasoner -> deepseek-reasoner, my-gateway-claude-opus-5-5 -> claude-opus-5-5."""
    name = str(model or "").split("@", 1)[0]
    slug = name.rsplit("/", 1)[-1].split(":", 1)[0]
    low = slug.lower()
    if low in PRICING:
        return low
    for fam in ("claude-", "gemini-", "deepseek-", "kimi-", "qwen", "glm-", "minimax-", "grok-"):
        i = low.find(fam)
        if i >= 0:
            return low[i:]
    return max((k for k in PRICING if low.endswith("-" + k)), key=len, default=slug)


def _compact_tool_json(cfg: dict[str, Any]) -> bool:
    # Only enable formats that passed paired replay. MiniMax keeps its original JSON.
    return str(cfg.get("model", "")).rsplit("/", 1)[-1].lower() in ("gpt-6.3-astra", "deepseek-v4.1-flash-1214")


def _fast_flash(cfg: dict[str, Any]) -> bool:
    return (str(cfg.get("model") or "").lower() in ("deepseek-v4.1-flash-1214", "deepseek-v4.1-flash", "deepseek-flash-1214")
            and cfg.get("reasoning_effort") in ("low", "none", "off")
            and _auth.is_umivo_host(cfg.get("api_base")))


class _ReasoningLimit(Exception):
    """Local limit on a single attempt before any text or tool arguments have streamed."""


DEFAULT_CONFIG: dict[str, Any] = {
    "model": "gpt-6-astra",
    "api_base": "https://api.openai.com/v1",
    "provider": "openai-responses",
    "api_key_env": "OPENAI_API_KEY",
    "auth": "auto",
    "stream": True,
    "prompt_cache_key": True,
    "cache_instructions_in_input": True,
    "project_cache_prefix": True,
    "cache_keepalive_inflight": True,
    "cache_keepalive_min_context": _keepalive.DEFAULT_INFLIGHT_MIN_CONTEXT,
    "cache_keepalive_idle_min_context": _keepalive.DEFAULT_IDLE_MIN_CONTEXT,
    "cache_keepalive_interval_s": None,
    "cache_keepalive_max_inflight_pings": _keepalive.DEFAULT_MAX_INFLIGHT_PINGS,
    "cache_keepalive_max_idle_pings": None,
    "cache_keepalive_budget_ratio": _keepalive.DEFAULT_BUDGET_RATIO,
    "cache_keepalive_presence_timeout_s": None,
    "cache_ttl": None,
    "reasoning_effort": "high",
    "reasoning_summary": None,
    "service_tier": None,
    "progress_updates": False,
    "max_output_tokens": None,
    "parallel_tool_calls": True,
    "keep_reasoning_items": True,
    "compaction": dict(_compaction.DEFAULTS),
    "observation_masking": False,
    "doom_loop_threshold": 3,
    "workdir": "/app",
    "bash_timeout_s": 120,
    "bash_output_filter": False,
    "post_edit_diagnostics": True,
    "tool_output_max_chars": 40_000,
    "image_max_bytes": 4000000,
    "status_line": True,
    "max_turns": 1000,
    "max_cost_usd": None,
    "pricing_per_token": None,
    "context_window": None,
    "shell_environment_policy": None,
    "send_reasoning": "auto",
    "request_extra": None,
    "accounts": None,
    "retry_budget_s": None,
    "request_max_retries": 4,
    "stream_max_retries": 5,
    "connection_max_retries": 6,
    "unbounded_connection_retries": False,
    "stream_idle_timeout_ms": 120000,
    "_doc": {
        "model": "logical model name sent to the API (the proxy at api_base maps it to deployments)",
        "api_base": "OpenAI-compatible Responses API base URL including the version; POST {api_base}/responses",
        "provider": "openai-responses | anthropic | openai-chat: the API, and the native format of transcript.json",
        "api_key_env": "environment variable holding the API key; unset = no key (e.g. behind a proxy)",
        "auth": "auto | chatgpt | api_key | google | none: auto uses the ChatGPT sign-in (`umivo login`) when there "
                "is one, otherwise the API key from api_key_env, otherwise no Authorization header; google sends an "
                "access token from the Google Cloud sign-in (Vertex AI)",
        "stream": "stream responses as server-sent events; always on with a ChatGPT sign-in, which requires it",
        "prompt_cache_key": "send the session ID as prompt_cache_key (and session_id / X-Session-ID affinity header), "
                            "so the provider routes every turn of the session to the same prompt cache",
        "cache_instructions_in_input": "openai-responses: send fixed instructions as an initial developer message in "
                                       "outgoing input[] with empty top-level instructions so GPT-6.2/6.3/MiniMax "
                                       "prefix caches hit across turns (ChatGPT sign-in and summaries keep top-level)",
        "project_cache_prefix": "openai-responses: split the generated <context> block and user request into two "
                                "outgoing user messages on the wire (without mutating transcript.json) while keeping "
                                "prompt_cache_key pinned to the session UUID from turn 1 onward",
        "cache_keepalive_inflight": "send out-of-band cache keep-alive pings while a long bash command runs "
                                    "(only when context >= cache_keepalive_min_context)",
        "cache_keepalive_min_context": "minimum context tokens before automatic in-flight keep-alive activates (default 16000)",
        "cache_keepalive_idle_min_context": "minimum context tokens before opt-in idle keep-alive is offered (default 25000)",
        "cache_keepalive_interval_s": "override seconds between keep-alive pings; null = 70% of estimated model TTL",
        "cache_keepalive_max_inflight_pings": "max out-of-band keep-alive pings per long-running command (default 3)",
        "cache_keepalive_max_idle_pings": "max out-of-band keep-alive pings per opt-in idle warm window (default 2)",
        "cache_keepalive_budget_ratio": "stop keep-alive once ping cost reaches this share of one cache miss (default 0.35)",
        "cache_keepalive_presence_timeout_s": "stop opt-in idle keep-alive after this many seconds without user activity (default 180)",
        "cache_ttl": "anthropic: prompt cache TTL sent as cache_control.ttl: 5m | 1h; null = omit it (the API default)",
        "reasoning_effort": "low | medium | high: reasoning effort of every model call",
        "reasoning_summary": "auto | concise | detailed: ask for reasoning summaries to show the person; null = none",
        "service_tier": "openai-responses: processing tier sent unchanged, e.g. priority; null = omit the field",
        "progress_updates": "optional progress reminders during long stretches of silent work (default off)",
        "max_output_tokens": "output cap per model call; null uses the provider default (32768 for DeepSeek on Umivo)",
        "parallel_tool_calls": "whether the model may emit several tool calls in one turn (they run in order)",
        "keep_reasoning_items": "keep encrypted reasoning items in the transcript (continuity of reasoning across turns)",
        "observation_masking": "batch-mask bulky earlier tool outputs only when prompt cache is expired/inactive (or imminent overflow with compaction off), preventing hot-cache invalidation (arXiv:2611.22238)",
        "doom_loop_threshold": "log repeated tool results in the local journal only (default 3, null or 0 disables)",
        "workdir": "cwd of bash and the base for relative paths",
        "bash_timeout_s": "default seconds before a bash command is killed (bash may pass timeout_s per call)",
        "bash_output_filter": "opt-in filter to compress noisy bash logs above tool_output_max_chars (default false); complete output always stays in log/outputs/",
        "post_edit_diagnostics": "run deterministic parse-only syntax checks immediately after file_edit(edit/write) and append errors inline (zero extra tokens on clean edits)",
        "tool_output_max_chars": "a tool result longer than this is truncated in the middle in the transcript; "
                                 "the full text is saved under log/outputs/",
        "image_max_bytes": "largest image file attached from the person's message (pasted, dropped or named)",
        "status_line": "append a one-line status (turn, context size, tokens, cost, elapsed) after every turn",
        "max_turns": "maximum loop iterations per run or user message; null = unlimited",
        "max_cost_usd": "the loop stops when the accumulated cost exceeds this; null = unlimited",
        "pricing_per_token": "USD per token used for the cost shown to you: input, cached_input, output and optionally "
                             "cache_write (default: the input rate); null = the built-in price of the model (a gateway "
                             "prefix such as gw- is ignored), or no cost shown when the model is unknown",
        "context_window": "the model's context window in tokens, shown to you in the status line; null = not shown",
        "shell_environment_policy": "Subprocess env filter: inherit (all|core|none), "
                                    "ignore_default_excludes, exclude, include_only, set",
        "send_reasoning": "openai-chat: auto | true | false: send earlier reasoning back where the model expects it",
        "request_extra": "openai-chat & openai-responses: extra native request fields (e.g. {\"prompt_cache_retention\": \"24h\"} or {\"reasoning\": {\"effort\": \"high\"}})",
        "retry_budget_s": "optional cap on accumulated retry waits per model call, excluding request time; "
                          "null = use retry counts and keep waiting for a lost network",
        "request_max_retries": "HTTP request retries (0-100, default 4)",
        "stream_max_retries": "stream reconnection retries per transport (0-100, default 5)",
        "connection_max_retries": "bounded network-offline recovery waits before giving up (0-100, default 6; ignored when unbounded_connection_retries is true)",
        "unbounded_connection_retries": "keep waiting indefinitely on local network/DNS loss until cancelled (default false)",
        "stream_idle_timeout_ms": "milliseconds without response data before reconnecting (default 120000)",
        "accounts": "gateway prefix -> one account behind it, e.g. {\"gw-\": \"team-a\"}: gw-gpt-6-astra is "
                    "requested as gw/gpt-6-astra@team-a (LiteLLM deployment names); null = the gateway picks",
    },
}

def canonicalize_schema(obj: Any) -> Any:
    """Recursively sort dict keys while preserving list ordering so JSON tool schemas are byte-deterministic."""
    if isinstance(obj, dict):
        return {k: canonicalize_schema(obj[k]) for k in sorted(obj)}
    if isinstance(obj, list):
        return [canonicalize_schema(v) for v in obj]
    return obj


def tool_specs(
    user: str = "root",
    *,
    include_image_gen: bool = False,
    include_browser: bool = False,
    include_web_search: bool = False,
    include_file_edit: bool = False,
) -> list[dict[str, Any]]:
    """Built-in tools (`bash`, plus `generate_image`, `browser`, `web_search`, and `file_edit` when enabled)."""
    specs = _tool_specs(user)
    if include_image_gen:
        specs.append(_image_gen.tool_spec())
    if include_browser:
        specs.append(_browser_tool.tool_spec())
    if include_web_search:
        specs.append(_web_search.tool_spec())
    if include_file_edit:
        specs.append(_hashline.tool_spec())
    return [canonicalize_schema(s) for s in specs]


def _tool_specs(user: str = "") -> list[dict[str, Any]]:
    _ = user  # kept in signature for backwards compatibility; never embed per-user identity in static tool schemas
    if _osutil.IS_WINDOWS:
        desc = f"PowerShell ({_osutil.shell_name()}) in the workdir. Start-Process for background jobs."
    else:
        desc = "bash -lc in the workdir. Background: nohup CMD > LOG 2>&1 &"
    desc += " Returns stdout+stderr and exit code."
    return [
    {
        "type": "function",
        "name": "bash",
        "description": desc,
        "parameters": {
            "type": "object",
            "properties": {
                "command": {"type": "string"},
                "timeout_s": {"type": "integer", "description": "Seconds before killing the process tree."},
            },
            "required": ["command"],
            "additionalProperties": False,
        },
    },
    ]


TOOLS: list[dict[str, Any]] = tool_specs("root")


# ----------------------------------------------------------------------------------------------------------------- #
def now() -> float:
    return time.time()


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def common_prefix(a: bytes, b: bytes) -> int:
    """The length of the longest common prefix of *a* and *b*. 64 KiB blocks compare with memcmp, so megabytes
    take milliseconds; only the first block that differs is compared byte by byte."""
    step = 65536
    same = 0
    n = min(len(a), len(b))
    while same + step <= n and a[same:same + step] == b[same:same + step]:
        same += step
    while same < n and a[same] == b[same]:
        same += 1
    return same


def read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(path: Path, data: Any) -> bytes:
    raw = (json.dumps(data, indent=1, ensure_ascii=False) + "\n").encode("utf-8", "backslashreplace")
    return _osutil.atomic_write_bytes(path, raw)


def _parse_transcript_items(raw: bytes) -> list[dict[str, Any]]:
    data = json.loads(raw.decode("utf-8"))
    items = data["items"] if isinstance(data, dict) else data
    if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
        raise ValueError('expected {"items": [ {...}, ... ]}')
    return items


def src_hash(src: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(src.rglob("*")):
        if p.is_file() and "__pycache__" not in p.parts:
            h.update(p.relative_to(src).as_posix().encode())
            h.update(p.read_bytes())
    return h.hexdigest()


def image_part(data: bytes) -> dict[str, Any] | None:
    """An input_image part for *data*, or None when it is not a png/jpeg/gif/webp image."""
    mime = image_mime(data)
    if not mime:
        return None
    return {"type": "input_image", "image_url": f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}",
            "detail": "auto"}


_BROWSER_SHOT_PREFIX = "[harness] Browser screenshot(s) "
_FILE_IMAGE_PREFIX = "[harness] File image: "
_IMAGE_PART_TYPES = frozenset({"input_image", "image_url", "image"})
_BASH_FAIL_EXIT_RE = re.compile(r"\[exit ([1-9]\d*), [^\]]+\]\s*$")
_BASH_TIMEOUT_RE = re.compile(r"\[killed after \d+s timeout\]\s*$")
_TOOL_ERR_HINT_RE = re.compile(
    r"\b(?:failed|error|invalid|missing|timed out|refused|not allowed|unknown tool|must be a json|"
    r"mismatch|overlapping|not found|escapes|blocked|denied|binary file|conflicts|too many|unsupported|exceeds|cannot)\b",
    re.I,
)
_ERR_FILTER_FOOTER_RE = re.compile(r"\[output filtered:[^\]]+\]|…\[[^\]]*(?:truncated|omitted)[^\]]*\]…")
_ERR_VOLATILE_TS_RE = re.compile(
    r"\b(?:\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?|\d{2}:\d{2}:\d{2}(?:\.\d+)?)\b"
)
_ERR_VOLATILE_DUR_RE = re.compile(r"\b\d+(?:\.\d+)?\s*(?:ms|s|sec|secs|min)\b", re.I)
_ERR_VOLATILE_HEX_RE = re.compile(r"\b0x[0-9a-f]{6,}\b", re.I)
_ERR_VOLATILE_ID_RE = re.compile(
    r"\b(?:t\d{3}_c\d+\.txt|pytest-\d+|tmp[a-z0-9_]{4,}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\b",
    re.I,
)
_BASH_INSPECT_CMD_RE = re.compile(
    r"^\s*(?:cat|head|tail|less|more|nl|sed\s+-n|grep|egrep|fgrep|rg|ls|ll|find|pwd|stat|wc|file|"
    r"git\s+(?:status|diff|log|show|branch|rev-parse))\b"
)


class _DoomLoopTracker:
    """Non-blocking doom-loop & diff-fingerprinting detector within a turn.

    Catches repeated shell successes and four failure loops without blocking execution:
    1. Repeated identical failing commands or normalized errors (even across intermediate `file_edit` cycles);
    2. File-state oscillation (`A -> B -> A -> B` revisiting earlier content hashes on the same file);
    3. Repeated identical diffs (`diff_sha`) or repeated no-op edits on the same file;
    4. High-churn edit-then-failure thrashing on the same file without a passing verification command.
    """

    def __init__(self, threshold: int | None) -> None:
        self.threshold = int(threshold) if isinstance(threshold, int) and not isinstance(threshold, bool) and threshold >= 2 else 0
        self._window_size = max(10, self.threshold * 3) if self.threshold else 0
        self._failures: list[tuple[str, str]] = []
        self._success_streak = 0
        self._last_success: tuple[str, str] | None = None
        self._same_successes = 0
        # Diff-fingerprinting state (cleared once a verification bash command passes).
        self._file_states: dict[str, list[str]] = {}
        self._file_revisits: dict[str, int] = {}
        self._file_diffs: dict[str, dict[str, int]] = {}
        self._file_noops: dict[str, int] = {}
        self._file_churn: dict[str, int] = {}
        self._dirty_files: set[str] = set()

    def _clear_edit_state(self) -> None:
        self._file_states.clear()
        self._file_revisits.clear()
        self._file_diffs.clear()
        self._file_noops.clear()
        self._file_churn.clear()
        self._dirty_files.clear()

    @staticmethod
    def _is_failure(name: str, result: str) -> tuple[bool, str]:
        text = str(result or "")
        if name == "bash":
            m = _BASH_FAIL_EXIT_RE.search(text)
            if m:
                return True, f"exit:{m.group(1)}"
            if _BASH_TIMEOUT_RE.search(text):
                return True, "timeout"
            if text.startswith("bash: ") and _TOOL_ERR_HINT_RE.search(text[:240]):
                return True, "arg_error"
            return False, ""
        if name == "file_edit" and text.startswith("file_edit: "):
            return True, "hash_mismatch" if "hash mismatch" in text[:160].lower() else "tool_error"
        prefix = f"{name}: "
        if text.startswith(prefix) and _TOOL_ERR_HINT_RE.search(text[:240]):
            return True, "tool_error"
        if text.startswith("unknown tool "):
            return True, "unknown_tool"
        return False, ""

    @staticmethod
    def _cmd_key(name: str, args: dict[str, Any]) -> str:
        # A long script can differ only in its last assertion or in quoted whitespace.
        cleaned = {k: v for k, v in args.items() if k != "description"}
        raw = json.dumps(cleaned, sort_keys=True).encode()
        return f"{name}:{hashlib.sha256(raw).hexdigest()}"

    @staticmethod
    def _err_key(name: str, kind: str, result: str) -> str:
        body = _BASH_FAIL_EXIT_RE.sub(f"[{kind}]", str(result or ""))
        if name == "file_edit" and "\nCurrent lines:\n" in body:
            body = body.split("\nCurrent lines:\n", 1)[0]
        body = _ERR_FILTER_FOOTER_RE.sub("", body)
        body = _ERR_VOLATILE_TS_RE.sub("<ts>", body)
        body = _ERR_VOLATILE_HEX_RE.sub("0x<hex>", body)
        body = _ERR_VOLATILE_ID_RE.sub("<id>", body)
        body = _ERR_VOLATILE_DUR_RE.sub("<dur>", body)
        body = re.sub(r"\s+", " ", body).strip().lower()
        if len(body) > 340:
            body = body[:120] + " ... " + body[-220:]
        if len(body) < 24:
            return ""
        return f"{name}:{kind}:{body}"

    def _observe_edit_meta(self, meta: dict[str, Any]) -> tuple[int, str] | None:
        action = str(meta.get("action") or "")
        if action not in ("edit", "write"):
            return None
        path = str(meta.get("rel_path") or meta.get("path") or "").strip()
        if not path:
            return None
        if meta.get("no_op"):
            cnt = self._file_noops.get(path, 0) + 1
            self._file_noops[path] = cnt
            if cnt >= 2 and cnt % 2 == 0:
                return cnt, f"no_op:{path}"
            return None
        self._file_noops.pop(path, None)

        before_sha = str(meta.get("before_sha") or "")
        after_sha = str(meta.get("after_sha") or "")
        diff_sha = str(meta.get("diff_sha") or "")
        states = self._file_states.setdefault(path, [])
        if before_sha and not states:
            states.append(before_sha)
        if after_sha and after_sha != before_sha:
            if after_sha in states:
                revisits = self._file_revisits.get(path, 0) + 1
                self._file_revisits[path] = revisits
                states.append(after_sha)
                # 1st revisit can be a legitimate single revert; 2nd+ revisit is flip-flop oscillation.
                if revisits >= 2:
                    return revisits + 1, f"oscillation:{path}"
            else:
                states.append(after_sha)
            if len(states) > 20:
                del states[:-20]

        if diff_sha:
            diffs = self._file_diffs.setdefault(path, {})
            dcount = diffs.get(diff_sha, 0) + 1
            diffs[diff_sha] = dcount
            if dcount >= 2:
                return dcount, f"same_diff:{path}"

        self._dirty_files.add(path)
        churn = self._file_churn.get(path, 0) + 1
        self._file_churn[path] = churn
        if self._failures and churn >= self.threshold + 1 and (churn - (self.threshold + 1)) % self.threshold == 0:
            return churn, f"edit_fail_loop:{path}"
        return None

    def observe(
        self,
        name: str,
        args: dict[str, Any],
        result: str,
        *,
        edit_meta: dict[str, Any] | None = None,
    ) -> tuple[int, str] | None:
        # A rejected call may still have raw JSON of any shape for the UI.
        if not self.threshold or not isinstance(args, dict):
            return None
        failed, kind = self._is_failure(name, result)
        # Compare actual results, ignoring only the runtime's elapsed time footer.
        # Any intervening action (including an edit) starts a new sequence.
        previous, self._last_success = self._last_success, None
        if not failed:
            if name == "file_edit":
                # Reading or editing files while debugging does NOT clear prior test/command failures.
                if isinstance(edit_meta, dict):
                    return self._observe_edit_meta(edit_meta)
                return None
            if name == "bash":
                cmd = str(args.get("command") or "")
                ck = self._cmd_key(name, args)
                output, _, footer = result.rpartition("\n")
                if cmd and re.fullmatch(r"\[exit 0, [\d.]+s\]", footer):
                    self._last_success = (ck, output)
                    self._same_successes = self._same_successes + 1 if previous == self._last_success else 1
                # If the previously failing command itself just succeeded, clear all failure & edit-loop state.
                if any(c == ck for c, _ in self._failures):
                    self._failures.clear()
                    self._clear_edit_state()
                    self._success_streak = 0
                    return None
                # Read-only inspection commands during an active edit-fail hunt do not count as a passing fix.
                if self._dirty_files and self._failures and _BASH_INSPECT_CMD_RE.match(cmd):
                    return None
            self._success_streak += 1
            if self._success_streak >= 2:
                self._failures.clear()
                self._clear_edit_state()
            if self._last_success and self._same_successes == self.threshold:
                return self._same_successes, "unchanged_success"
            return None

        self._success_streak = 0
        ck = self._cmd_key(name, args)
        ek = self._err_key(name, kind, result)
        self._failures.append((ck, ek))
        if len(self._failures) > self._window_size:
            self._failures = self._failures[-self._window_size:]
        cmd_count = sum(1 for c, _ in self._failures if c == ck)
        err_count = sum(1 for _, e in self._failures if ek and e == ek)
        repeats = max(cmd_count, err_count)
        if repeats >= self.threshold and (repeats - self.threshold) % self.threshold == 0:
            return repeats, ("command" if cmd_count >= err_count else "error")
        return None


def _prune_old_browser_screenshots(items: list[dict[str, Any]], *, keep_tail: int = 0) -> int:
    """Replace image payloads in earlier harness-injected browser screenshot messages with a short note so
    multi-megabyte base64 PNGs do not accumulate across every turn. User-uploaded images are never touched."""
    pruned = 0
    end = max(0, len(items) - keep_tail) if keep_tail > 0 else len(items)
    for item in items[:end]:
        if not isinstance(item, dict) or item.get("role") != "user":
            continue
        content = item.get("content")
        if not isinstance(content, list) or not content:
            continue
        first_text = next(
            (p for p in content if isinstance(p, dict) and isinstance(p.get("text"), str)),
            None,
        )
        if not first_text or not first_text["text"].startswith((_BROWSER_SHOT_PREFIX, _FILE_IMAGE_PREFIX)):
            continue
        if not any(isinstance(p, dict) and p.get("type") in _IMAGE_PART_TYPES for p in content):
            continue
        text_type = first_text.get("type") or "input_text"
        kept = [p for p in content if not (isinstance(p, dict) and p.get("type") in _IMAGE_PART_TYPES)]
        if kept and isinstance(kept[0], dict) and isinstance(kept[0].get("text"), str):
            kind = "image" if first_text["text"].startswith(_FILE_IMAGE_PREFIX) else "screenshot"
            kept[0] = {**kept[0], "text": kept[0]["text"].rstrip(":") + f" (earlier {kind} omitted; file remains on disk)."}
        else:
            kept = [{"type": text_type, "text": "[harness] Earlier browser screenshot omitted; file remains on disk."}]
        item["content"] = kept
        pruned += 1
    return pruned


REQUIRED_ARGS = {
    "bash": ("command",),
    "generate_image": ("prompt",),
    "browser": ("action",),
    "web_search": ("query",),
    "file_edit": ("action", "path"),
}
NO_RESULT = "[harness] this tool call has no result: the agent process stopped before it returned"
# The APIs' answers to a tool call without a result (Messages, Responses, Chat Completions).
UNPAIRED = re.compile(r"`tool_use` ids were found without `tool_result` blocks|No tool output found for function call|"
                      r"must be followed by tool messages responding to each|number of function response parts|"
                      r"not the same number of function calls and responses", re.I)


_ARG_ALIASES = {
    "bash": {"cmd": "command", "script": "command", "timeout": "timeout_s",
             "timeout_seconds": "timeout_s", "timeoutSeconds": "timeout_s"},
    "file_edit": {"file_path": "path", "filePath": "path", "filename": "path"},
}


def _display_args(name: str | None, args: Any) -> Any:
    """Label actions locally. Keep raw arguments intact for execution and model history."""
    if not isinstance(args, dict) or args.get("description"):
        return args
    if name == "bash":
        label = "Run command"
    elif name == "file_edit":
        label = {"read": "Read file", "write": "Write file", "edit": "Edit file"}.get(str(args.get("action")))
    else:
        label = {"generate_image": "Generate image", "browser": "Use browser",
                 "web_search": "Read web page" if args.get("action") == "fetch" else "Search web"}.get(name)
    return dict(args, description=label) if label else args


def normalize_arguments(name: str | None, args: Any) -> str | None:
    """Canonicalize the parsed copy before permission checks. Keep the provider's raw call intact."""
    if isinstance(args, dict):
        # The wire uses one actions list for both single and batched browser calls. Preserve legacy actions.
        if name == "browser" and "actions" in args and "action" not in args:
            steps = args["actions"]
            if not isinstance(steps, list) or not 1 <= len(steps) <= _browser_tool.MAX_BATCH_ACTIONS:
                return f"browser: expected 1–{_browser_tool.MAX_BATCH_ACTIONS} actions"
            if not all(
                isinstance(step, dict)
                and step.get("action") in _browser_tool.SUPPORTED_ACTIONS
                and step.get("action") != "batch"
                for step in steps
            ):
                return "browser: invalid action in actions"
            if len(steps) == 1:
                args.pop("actions")
                args.update({k: v for k, v in steps[0].items() if v is not None})
            elif any(step["action"] == "close" for step in steps[:-1]):
                return "browser: close must be the last action in actions"
            else:
                args["action"] = "batch"
        for alias, key in _ARG_ALIASES.get(str(name), {}).items():
            if alias in args:
                if key in args and args[key] != args[alias]:
                    return f"{name}: conflicting {key} and {alias}. Supply only {key}. Nothing was run."
                args[key] = args.pop(alias)
    return invalid_arguments(name, args)


def invalid_arguments(name: str | None, args: Any) -> str | None:
    """Why a tool call cannot run as given, or None. Streamed tool inputs can arrive truncated or mistyped."""
    if not isinstance(args, dict):
        return f"{name}: arguments must be a JSON object; nothing was run"
    missing = [k for k in REQUIRED_ARGS.get(str(name), ()) if not isinstance(args.get(k), str)]
    if missing:
        hint = {
            "bash": "command (string), optional timeout_s (seconds)",
            "browser": f"actions (1–{_browser_tool.MAX_BATCH_ACTIONS} browser actions)",
            "file_edit": "action (read/edit/write), path. For edit supply edits, for write supply content",
        }.get(str(name), ", ".join(REQUIRED_ARGS[str(name)]))
        return f"{name}: missing or invalid argument(s) {', '.join(missing)}; nothing was run. Expected: {hint}."
    t = args.get("timeout_s") if name == "bash" else None
    if t is not None:
        if isinstance(t, bool) or (isinstance(t, float) and not math.isfinite(t)):
            return "bash: timeout_s must be a finite number of seconds; nothing was run"
        if not (isinstance(t, (int, float)) or (isinstance(t, str) and t.strip().isdigit())):
            return "bash: timeout_s must be a number of seconds; nothing was run"
    return None


IMAGE_TOKENS_EST = 1500                # a rough per-image figure for the display's estimate (not billed, not sent)


def text_size(value: Any) -> tuple[int, int]:
    """(JSON characters without image data, number of images) of transcript items. An image is hundreds of KB of
    base64 but only a thousand or two tokens, so a context estimate scaled by bytes must leave images out."""
    images = 0

    def strip(v: Any) -> Any:
        nonlocal images
        if isinstance(v, dict):
            if v.get("type") in ("input_image", "image", "image_url") or "timestamp_seconds" in v and "image_url" in v:
                images += 1
                return {"type": v.get("type")}
            if "audio_url" in v:
                return {"type": "audio"}
            return {k: strip(x) for k, x in v.items()}
        if isinstance(v, list):
            return [strip(x) for x in v]
        return v

    return len(json.dumps(strip(value), ensure_ascii=False)), images


def estimate_tokens(t0: int, before: list[Any], after: list[Any]) -> tuple[int | None, int, int]:
    """The context after an edit, from the context before it (*t0* tokens): text scaled by its size, images counted.
    Returns (estimate, images before, images after)."""
    (b, bi), (a, ai) = text_size(before), text_size(after)
    if not t0 or not b:
        return None, bi, ai
    text = max(t0 - bi * IMAGE_TOKENS_EST, 0)
    return round(text * a / b + ai * IMAGE_TOKENS_EST), bi, ai


IMAGE_TYPES = ("input_image", "image", "image_url")     # Responses, Messages, Chat Completions
TEXT_TYPES = (None, "text", "input_text", "output_text")
VIEW_LABEL_CHARS = 400                 # text a model may add beside the images it views ("[screenshot of ...]")
_DEFAULT_LOCAL_IMAGE_MAX_BYTES = 4_000_000
_MAX_LOCAL_IMAGE_DISK_BYTES = 100_000_000


def _is_local_image_ref(ref: str) -> bool:
    """True when *ref* looks like a local filesystem path or file:// URI (not data: or http(s):)."""
    s = ref.strip()
    if not s or s.startswith(("data:", "http://", "https://")):
        return False
    if s.startswith("file://"):
        parsed = urllib.parse.urlparse(s)
        return not parsed.netloc or parsed.netloc == "localhost"
    return "://" not in s


def _local_image_path(
    ref: str,
    workdir: Path | None,
    session_dir: Path | None,
    *,
    confine: bool = False,
    denied_reads: Any = None,
) -> Path | None:
    """Resolve a local path or file:// URI to an existing file, leaving data: and http(s): URLs untouched."""
    s = ref.strip()
    if not _is_local_image_ref(s):
        return None
    cand: Path | None = None
    if s.startswith("file://"):
        parsed = urllib.parse.urlparse(s)
        path_str = urllib.parse.unquote(parsed.path)
        if _osutil.IS_WINDOWS and len(path_str) >= 3 and path_str[0] == "/" and path_str[2] == ":":
            path_str = path_str[1:]
        cand = Path(path_str)
    else:
        raw_p = Path(s).expanduser()
        if raw_p.is_absolute():
            cand = raw_p
        else:
            for base in (workdir, session_dir):
                if base is not None:
                    probe = base / raw_p
                    if probe.is_file():
                        cand = probe
                        break
    if cand is None or not cand.is_file():
        return None
    try:
        resolved = cand.resolve()
    except OSError:
        return None
    if denied_reads and _hashline._path_in_any(resolved, denied_reads):
        return None
    if confine:
        allowed_roots = [r.resolve() for r in (workdir, session_dir) if r is not None]
        if not any(resolved == root or root in resolved.parents for root in allowed_roots):
            return None
    return resolved


def _image_cap(cfg: dict[str, Any]) -> int:
    limit = cfg.get("image_max_bytes")
    return int(limit) if isinstance(limit, (int, float)) and limit > 0 else _DEFAULT_LOCAL_IMAGE_MAX_BYTES


def _encode_local_image_file(path: Path, max_bytes: int, *, verify: bool = False) -> tuple[str | None, str | None, str | None]:
    """Prepare a local raster with the same pixel and quality policy as chat attachments."""
    try:
        st_size = path.stat().st_size
        if st_size <= 0:
            return None, None, "file is empty"
        if st_size > _MAX_LOCAL_IMAGE_DISK_BYTES:
            return None, None, f"file is too large ({st_size // (1024 * 1024)} MB)"
        with path.open("rb") as fh:
            head = fh.read(32)
            mime = image_mime(head)
            if not mime:
                return None, None, "not a supported image (PNG/JPEG/GIF/WebP)"
            rest = fh.read(_MAX_LOCAL_IMAGE_DISK_BYTES - len(head) + 1)
            raw = head + rest
            if len(raw) > _MAX_LOCAL_IMAGE_DISK_BYTES:
                return None, None, f"file is too large ({len(raw) // (1024 * 1024)} MB)"
    except OSError as exc:
        return None, None, f"unreadable ({exc.strerror or exc})"
    try:
        if verify:
            from PIL import Image
            try:
                with Image.open(BytesIO(raw), formats=("PNG", "JPEG", "GIF", "WEBP")) as img:
                    img.verify()
            except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
                return None, None, "invalid or incomplete image"
        raw = _image_fit.fit(BytesIO(raw), raw if len(raw) <= max_bytes else None, max_bytes)
    except (ImportError, ValueError):
        # Standalone task containers may only have the Python standard library.
        if len(raw) > max_bytes:
            return None, None, f"exceeds size limit ({len(raw):,} > {max_bytes:,} bytes)"
    return image_mime(raw), base64.b64encode(raw).decode("ascii"), None


def _fallback_image_note(value: dict[str, Any], kind: str, ref: str, reason: str) -> None:
    """Replace an unloadable local image part with a safe text note so raw paths never trigger API HTTP 400."""
    text_type = "input_text" if kind == "input_image" else "text"
    short_ref = ref.strip()[:200]
    value.clear()
    value["type"] = text_type
    value["text"] = f"[harness] Could not attach local image '{short_ref}': {reason}."


def _normalize_local_image_parts(
    value: Any,
    workdir: Path | None,
    session_dir: Path | None,
    max_bytes: int = _DEFAULT_LOCAL_IMAGE_MAX_BYTES,
    *,
    confine: bool = False,
    denied_reads: Any = None,
    defer_native_paths: bool = False,
) -> int:
    """Convert local path / file:// refs inside transcript image parts into inline base64 data URLs."""
    converted = 0
    if isinstance(value, list):
        for item in value:
            converted += _normalize_local_image_parts(
                item, workdir, session_dir, max_bytes, confine=confine, denied_reads=denied_reads,
                defer_native_paths=defer_native_paths,
            )
        return converted
    if not isinstance(value, dict):
        return 0
    kind = value.get("type")
    if kind in ("input_image", "image_url", "image"):
        if kind == "image":
            src = value.get("source")
            # Anthropic resolves plain path blocks on a copy for each request.
            # Preserve the reference on disk just like a resumed transcript.
            if defer_native_paths and src is None and isinstance(value.get("path"), str) and not value["path"].startswith("file:"):
                return 0
            ref = src.get("url") if isinstance(src, dict) and src.get("type") != "base64" else value.get("path")
        else:
            url_val = value.get("image_url")
            ref = url_val.get("url") if isinstance(url_val, dict) else (url_val or value.get("path"))
        if isinstance(ref, str) and _is_local_image_ref(ref):
            p = _local_image_path(ref, workdir, session_dir, confine=confine, denied_reads=denied_reads)
            if p is None:
                _fallback_image_note(value, kind, ref, "file not found or outside allowed workspace")
                return 1
            mime, b64, err = _encode_local_image_file(p, max_bytes)
            if mime and b64:
                if kind == "input_image":
                    value["image_url"] = f"data:{mime};base64,{b64}"
                elif kind == "image_url":
                    data_url = f"data:{mime};base64,{b64}"
                    url_val = value.get("image_url")
                    if isinstance(url_val, dict):
                        url_val["url"] = data_url
                    else:
                        value["image_url"] = {"url": data_url}
                else:
                    value["source"] = {"type": "base64", "media_type": mime, "data": b64}
                value.pop("path", None)
                return 1
            _fallback_image_note(value, kind, ref, err or "cannot encode image")
            return 1
        return 0
    for child in value.values():
        if isinstance(child, (dict, list)):
            converted += _normalize_local_image_parts(
                child, workdir, session_dir, max_bytes, confine=confine, denied_reads=denied_reads,
                defer_native_paths=defer_native_paths,
            )
    return converted


def image_payload(part: dict[str, Any]) -> str:
    """An image part's data (a data: URL, base64, or a URL), whichever of the three formats it is in."""
    if part.get("type") == "image":
        src = part.get("source") or {}
        return str(src.get("data") or src.get("url") or "")
    url = part.get("image_url")
    return str((url.get("url") if isinstance(url, dict) else url) or "")


def image_size(payload: str) -> dict[str, int]:
    """{"kb": size, "w": width, "h": height} of a base64 image (width and height when the header gives them)."""
    b64 = payload.split("base64,", 1)[1] if payload.startswith("data:") else payload
    out = {"kb": len(b64) * 3 // 4 // 1024}
    try:
        head = base64.b64decode(b64[:87_384] + "=" * (-len(b64[:87_384]) % 4))
    except ValueError:
        return out
    if head[:8] == b"\x89PNG\r\n\x1a\n" and len(head) >= 24:
        out["w"], out["h"] = int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
    elif head[:6] in (b"GIF87a", b"GIF89a"):
        out["w"], out["h"] = int.from_bytes(head[6:8], "little"), int.from_bytes(head[8:10], "little")
    elif head[:3] == b"\xff\xd8\xff":
        i = 2
        while i + 9 < len(head) and head[i] == 0xFF:
            marker, length = head[i + 1], int.from_bytes(head[i + 2:i + 4], "big")
            if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                out["h"], out["w"] = int.from_bytes(head[i + 5:i + 7], "big"), int.from_bytes(head[i + 7:i + 9], "big")
                break
            i += 2 + length
    return out


def _edit_tokens(value: Any, out: list[tuple[str, str]]) -> None:
    """A transcript flattened for comparing two versions of it: ("t", text), ("i", image data), ("u", a user
    message's own fields) and ("o", anything else's own fields). A string content and a list of one text block are
    the same text, so turning one into the other is not a change."""
    if isinstance(value, str):
        out.append(("t", value))
    elif isinstance(value, list):
        for v in value:
            _edit_tokens(v, out)
    elif isinstance(value, dict):
        if value.get("type") in IMAGE_TYPES:
            out.append(("i", image_payload(value)))
        elif value.get("type") in TEXT_TYPES and isinstance(value.get("text"), str) and "content" not in value:
            out.append(("t", value["text"]))
        else:
            own = {k: v for k, v in value.items() if k != "content"}
            out.append(("u" if own.get("role") == "user" and own.get("type") in (None, "message") else "o",
                        json.dumps(own, sort_keys=True, ensure_ascii=False)))
            _edit_tokens(value.get("content"), out)
    elif value is not None:
        out.append(("o", json.dumps(value)))


def viewed_images(before: list[Any], after: list[Any]) -> list[dict[str, int]] | None:
    """When an edit only puts images into the transcript, the way the prompt tells the model to view one, the new
    images' sizes; None when it changed anything else. Short labels beside the images, a user message holding them,
    and images taken out at the same time (swapping a screenshot for a newer one) still count as viewing."""
    a: list[tuple[str, str]] = []
    b: list[tuple[str, str]] = []
    _edit_tokens(before, a)
    _edit_tokens(after, b)
    had = {d for k, d in a if k == "i"}
    added = [d for k, d in b if k == "i" and d not in had]
    if not added:
        return None
    a, b = [t for t in a if t[0] != "i"], [t for t in b if t[0] != "i"]
    i, label = 0, 0
    for t in b:
        if i < len(a) and t == a[i]:
            i += 1
        elif t[0] == "t":
            label += len(t[1])
        elif t[0] != "u":
            return None
    if i < len(a) or label > VIEW_LABEL_CHARS:
        return None
    return [image_size(d) for d in added]


def truncate_middle(text: str, limit: int, full_path: str | None) -> str:
    if limit <= 0 or len(text) <= limit:
        return text
    # Keep both ends of diagnostics. Prefer complete lines and give the final traceback more room.
    head = limit // 3
    tail = limit - head
    left = text.rfind("\n", 0, head) + 1
    right = text.find("\n", len(text) - tail - 1)
    if left >= max(1, head // 2):
        head = left
    if right >= 0 and len(text) - right - 1 >= max(1, tail // 2):
        tail = len(text) - right - 1
    if left == 0 and right < 0:  # single long record
        head, tail = limit // 2, limit - limit // 2
    removed = len(text) - head - tail
    where = f"; full output: {full_path}" if full_path else ""
    return text[:head].removesuffix("\n") + f"\n…[{removed} chars truncated{where}]…\n" + text[-tail:]


class ModelError(Exception):
    """An API call that failed for good. *status* 0: no answer at all (the connection, not the service)."""

    def __init__(self, status: int, body: str):
        super().__init__(f"HTTP {status}: {body[:2000]}" if status else body[:2000])
        self.status = status
        self.body = body
        self.code = _auth.error_code(body)
        self.retried_s = 0.0

    def rejects_transcript_edit(self) -> bool:
        if self.status == 400:
            return True
        if self.status == 422:
            # Only content-schema diagnostics identify the edited history, not tool definitions or model settings.
            message = error_detail(self.body)
            return bool(re.search(r"\b(?:messages|input)(?:\[\d+\]|\.\d+)(?:\.content)?(?=\s|:|$)", message, re.I)
                        and re.search(r"\b(?:missing field|invalid type|unknown variant|unknown field)\b",
                                      message, re.I))
        # A gateway can accept the HTTP request and reject its tool history inside the stream.
        if self.status != 200 or self.code not in ("validation_error", "invalid_request_error"):
            return False
        message = error_detail(self.body)
        return ("no tool call found for function call output" in message.lower()
                or bool(UNPAIRED.search(message)))


def image_input_error(body: str) -> bool:
    """Some gateways report image validation as an HTTP 200 stream with an unknown error code."""
    return bool(re.search(r"input_image image_url normalization error|\binvalid_image(?:_[a-z]+)?\b|"
                          r"\binvalid image\b|\bimage data\b.*\b(?:invalid|valid image|decode)\b", body, re.I))


_OFFLINE_ERRNOS = frozenset(
    e for e in (
        errno.ENETDOWN, errno.ENETUNREACH, errno.EHOSTUNREACH,
        getattr(errno, "EHOSTDOWN", None), getattr(errno, "ENONET", None),
    )
    if e is not None
)
_PROVIDER_DROP_ERRORS = (
    ConnectionResetError, ConnectionRefusedError, ConnectionAbortedError, BrokenPipeError,
)


def _connection_problem(exc: BaseException | None) -> str:
    """What went wrong with a connection, in words rather than an exception's repr."""
    if isinstance(exc, StreamInterrupted):
        return "the connection was cut before the reply was finished"
    if isinstance(exc, _providers.StreamStalled):
        return f"the service did not answer in time ({exc})"
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return "the service did not answer in time"
    cause = exc.reason if isinstance(exc, urllib.error.URLError) else exc
    if isinstance(cause, ConnectionRefusedError):
        return "the connection was refused (is the service running at that address?)"
    if isinstance(cause, (http.client.RemoteDisconnected, ConnectionResetError)):
        return "the provider closed the connection unexpectedly"
    if isinstance(cause, (ConnectionAbortedError, BrokenPipeError)):
        return "the connection to the provider was interrupted"
    if isinstance(cause, socket.gaierror):
        return "the service's address could not be found (DNS); check the network or api_base"
    if getattr(cause, "errno", None) in _OFFLINE_ERRNOS:
        return "the network is unreachable; check your internet connection"
    if isinstance(cause, (TimeoutError, socket.timeout)):
        return "the service did not answer in time"
    if isinstance(exc, urllib.error.URLError):
        return f"could not reach the service: {cause}"
    if isinstance(exc, (ConnectionError, http.client.HTTPException)):
        return f"the connection failed ({type(exc).__name__}: {exc})" if str(exc) else "the connection failed"
    return str(exc) if exc else "no answer"


LOCAL_REFUSED_TRIES = 3          # attempts at an address on this machine that refuses, before the turn says so


def refused_here(exc: BaseException, api_base: Any) -> bool:
    """A connection refused by an address on this machine (localhost, 127.x, ::1): nothing listens there."""
    from urllib.parse import urlparse
    reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
    text = str(exc).lower()
    refused = (isinstance(reason, ConnectionRefusedError) or "connection refused" in text
               or "errno 61" in text or "errno 111" in text
               or "winerror 10061" in text or "actively refused" in text)
    host = (urlparse(str(api_base or "")).hostname or "").lower()
    return refused and (host in ("localhost", "::1", "0.0.0.0") or host.startswith("127."))


def error_detail(body: str) -> str:
    """The message inside a service's error body: {"error": {"message"}} (OpenAI, Anthropic, most gateways), a list
    of those (Google), {"message"} or {"detail"}; an HTML page by its title; anything else as it came, cut short."""
    text = (body or "").strip()
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    if isinstance(data, list) and data:
        data = data[0]
    if isinstance(data, dict):
        inner = data.get("error", data)
        if isinstance(inner, str):
            return _innermost(inner)
        if isinstance(inner, dict):
            for key in ("message", "detail", "error_description"):
                if isinstance(inner.get(key), str) and inner[key].strip():
                    return _innermost(inner[key])
        if isinstance(data.get("detail"), str):
            return _innermost(data["detail"])
    title = re.search(r"<title>(.*?)</title>", text, re.I | re.S)
    if title:
        return title.group(1).strip()[:200]
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text)).strip()
    return text[:400] or "no details"


def _innermost(message: str) -> str:
    """A gateway (LiteLLM, say) puts the service's whole error body inside its own message: "litellm.APIError: …
    {"error": {"message": "You have exceeded your monthly quota"}} … model group failed". The service's message is
    the one that says what is wrong."""
    start = message.find("{")
    if start >= 0:
        try:
            inner, _ = json.JSONDecoder().raw_decode(message[start:])
        except ValueError:
            inner = None
        if isinstance(inner, (dict, list)):
            deeper = error_detail(json.dumps(inner))
            if deeper != "no details" and not deeper.startswith("{"):
                return deeper
    return re.sub(r"\s+", " ", message).strip()[:400]


def retry_delay(attempt: int) -> float:
    return RETRY_DELAY_S * 2 ** min(attempt, 32) * random.uniform(0.9, 1.1)


def network_offline_error(exc: BaseException) -> bool:
    """True when local connectivity or DNS looks down, distinct from a remote provider dropping/refusing TCP."""
    cause = getattr(exc, "reason", exc)
    if isinstance(cause, socket.gaierror):
        return True
    if getattr(cause, "errno", None) in _OFFLINE_ERRNOS:
        return True
    return isinstance(cause, ConnectionError) and not isinstance(cause, _PROVIDER_DROP_ERRORS)


def connection_failure(exc: BaseException) -> bool:
    return network_offline_error(exc)


def network_error(exc: BaseException) -> bool:
    cause = getattr(exc, "reason", exc)
    return network_offline_error(exc) or isinstance(cause, _PROVIDER_DROP_ERRORS) or isinstance(exc, (
        ConnectionError, urllib.error.URLError, TimeoutError, socket.timeout,
        http.client.HTTPException, ssl.SSLError,
    ))


def _short_digest(obj: Any) -> str:
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str).encode("utf-8", "replace")
    return hashlib.sha256(raw).hexdigest()[:16]


def prefix_fingerprint(
    body: dict[str, Any],
    items_key: str,
    *,
    route_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute privacy-preserving SHA-256 digests of the wire request's cacheable prefix sections."""
    items = body.get(items_key) if isinstance(body.get(items_key), list) else []
    if items_key == "input":
        system_obj = body.get("instructions")
    elif items_key == "messages" and "system" in body:
        system_obj = body.get("system")
    elif items_key == "messages" and items and isinstance(items[0], dict) and items[0].get("role") == "system":
        system_obj = items[0]
    else:
        system_obj = None
    settings_obj = {
        "model": body.get("model"),
        "reasoning": body.get("reasoning"),
        "reasoning_effort": body.get("reasoning_effort"),
        "thinking": body.get("thinking"),
        "output_config": body.get("output_config"),
        "tool_choice": body.get("tool_choice"),
        "parallel_tool_calls": body.get("parallel_tool_calls"),
        "response_format": body.get("response_format"),
        "text": body.get("text"),
    }
    fp: dict[str, Any] = {
        "system": _short_digest(system_obj),
        "tools": _short_digest(body.get("tools")),
        "settings": _short_digest(settings_obj),
        "route": _short_digest(body.get("prompt_cache_key")),
        "items": [_short_digest(it) for it in items],
    }
    if isinstance(route_context, dict) and route_context:
        fp["transport_route"] = _short_digest(route_context)
    return fp


def compare_prefix_fingerprints(prev: dict[str, Any] | None, cur: dict[str, Any]) -> dict[str, Any]:
    """Verify whether *cur* strictly extends *prev* without breaking the prompt-cache prefix."""
    cur_items = cur.get("items") or []
    if prev is None:
        return {"status": "first", "diverged_at": None, "prev_items": 0, "cur_items": len(cur_items)}
    prev_items = prev.get("items") or []
    for field in ("system", "tools", "settings", "route"):
        if prev.get(field) != cur.get(field):
            return {"status": field, "diverged_at": None, "prev_items": len(prev_items), "cur_items": len(cur_items)}
    if "transport_route" in prev and "transport_route" in cur and prev["transport_route"] != cur["transport_route"]:
        return {"status": "route", "diverged_at": None, "prev_items": len(prev_items), "cur_items": len(cur_items)}
    if len(cur_items) < len(prev_items):
        return {"status": "history_shrunk", "diverged_at": len(cur_items), "prev_items": len(prev_items), "cur_items": len(cur_items)}
    for idx, old_h in enumerate(prev_items):
        if cur_items[idx] != old_h:
            return {"status": "history_mutated", "diverged_at": idx, "prev_items": len(prev_items), "cur_items": len(cur_items)}
    return {"status": "stable", "diverged_at": None, "prev_items": len(prev_items), "cur_items": len(cur_items)}


CACHE_STATS_VERSION = 2

_KEEPALIVE_INT_COUNTERS = (
    "keepalive_pings", "keepalive_input_tokens", "keepalive_cached_tokens",
    "keepalive_output_tokens", "keepalive_reported_input_tokens",
    "keepalive_hits", "keepalive_misses", "keepalive_unreported",
)

_META_INT_KEYS = (
    "turn", "model_calls", "input_tokens", "cached_tokens", "cache_write_tokens",
    "output_tokens", "reasoning_tokens", "cache_hits", "cache_misses", "cache_unreported",
    "cache_reported_input_tokens", "warm_cache_misses", "last_context_tokens", "last_output_tokens",
    "throttle_waits", "tool_calls", "bash_calls", "patches", "images",
    "restarts", "crashes", "transcript_edits", "config_reloads", "prompt_reloads",
    "context_prefix_len", "cache_stats_version",
) + _KEEPALIVE_INT_COUNTERS

_META_FLOAT_KEYS = (
    "t0", "cost_usd", "keepalive_cost_usd", "model_latency_s", "throttle_wait_s",
    "last_cache_warm_at", "last_turn_end_at", "elapsed_s",
)

_USEFUL_CACHE_CORRUPT_KEYS = frozenset({
    "input_tokens", "cached_tokens", "cache_hits", "cache_misses",
    "cache_unreported", "cache_reported_input_tokens",
})

_KEEPALIVE_CACHE_CORRUPT_KEYS = frozenset({
    "keepalive_input_tokens", "keepalive_cached_tokens", "keepalive_hits",
    "keepalive_misses", "keepalive_unreported", "keepalive_reported_input_tokens",
})


def _safe_nonneg_int(val: Any) -> int | None:
    """Parse a non-negative integer strictly; returns None on booleans, negatives, NaN, or corrupt strings."""
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, int):
        return val if val >= 0 else None
    if isinstance(val, float):
        return int(val) if math.isfinite(val) and val >= 0 and val.is_integer() else None
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return None
        try:
            n = int(s)
        except ValueError:
            return None
        return n if n >= 0 else None
    return None


def _safe_nonneg_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        f = float(val)
        return f if math.isfinite(f) and f >= 0.0 else None
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return None
        try:
            f = float(s)
        except ValueError:
            return None
        return f if math.isfinite(f) and f >= 0.0 else None
    return None


def _meta_int(meta: dict[str, Any], key: str) -> int:
    val = _safe_nonneg_int(meta.get(key))
    return val if val is not None else 0


def _meta_float(meta: dict[str, Any], key: str) -> float:
    val = _safe_nonneg_float(meta.get(key))
    return val if val is not None else 0.0


def sanitize_meta_counters(meta: dict[str, Any]) -> bool:
    """Normalize corrupted numeric counters in *meta* in place so damaged `meta.json` never crashes
    `start()`, `sync()`, `account()`, or `save_meta()` or drops a model reply. Returns True if repaired."""
    if not isinstance(meta, dict):
        return False
    repaired = False
    for key in _META_INT_KEYS:
        if key not in meta:
            continue
        raw = meta[key]
        if type(raw) is int and raw >= 0:
            continue
        parsed = _safe_nonneg_int(raw)
        if parsed is None:
            meta[key] = 0
            if key in _USEFUL_CACHE_CORRUPT_KEYS:
                meta["cache_reported_input_unknown"] = True
            elif key in _KEEPALIVE_CACHE_CORRUPT_KEYS:
                meta["keepalive_reported_input_unknown"] = True
        else:
            meta[key] = parsed
        repaired = True
    for key in _META_FLOAT_KEYS:
        if key not in meta:
            continue
        raw = meta[key]
        if isinstance(raw, (int, float)) and not isinstance(raw, bool) and math.isfinite(float(raw)) and float(raw) >= 0.0:
            continue
        parsed_f = _safe_nonneg_float(raw)
        meta[key] = parsed_f if parsed_f is not None else (now() if key == "t0" else 0.0)
        repaired = True
    if "idle_warming" in meta:
        idle = meta.get("idle_warming")
        if not isinstance(idle, dict):
            meta.pop("idle_warming", None)
            repaired = True
        else:
            if "pings" in idle and not (type(idle["pings"]) is int and idle["pings"] >= 0):
                parsed_p = _safe_nonneg_int(idle["pings"])
                idle["pings"] = parsed_p if parsed_p is not None else 0
                repaired = True
            for fk in ("spent", "last_cost", "miss_cost"):
                if fk in idle and not (
                    isinstance(idle[fk], (int, float)) and not isinstance(idle[fk], bool)
                    and math.isfinite(float(idle[fk])) and float(idle[fk]) >= 0.0
                ):
                    parsed_f = _safe_nonneg_float(idle[fk])
                    idle[fk] = parsed_f if parsed_f is not None else 0.0
                    repaired = True
    if "prefix_breaks" in meta:
        breaks = meta.get("prefix_breaks")
        if not isinstance(breaks, dict):
            meta.pop("prefix_breaks", None)
            repaired = True
        else:
            for bk, bv in list(breaks.items()):
                if type(bv) is int and bv >= 0:
                    continue
                parsed_b = _safe_nonneg_int(bv)
                breaks[bk] = parsed_b if parsed_b is not None else 0
                repaired = True
    if "turn_gaps_s" in meta:
        gaps = meta.get("turn_gaps_s")
        if not isinstance(gaps, list):
            meta.pop("turn_gaps_s", None)
            repaired = True
        else:
            clean_gaps = [
                f for g in gaps
                if (f := _safe_nonneg_float(g)) is not None and f > 0.0
            ]
            if clean_gaps != gaps:
                meta["turn_gaps_s"] = clean_gaps
                repaired = True
    return repaired


def _merge_keepalive_counters(
    target: dict[str, Any],
    disk: dict[str, Any],
    *,
    journal_path: Path | None = None,
) -> None:
    """Merge monotonic keepalive telemetry from *disk* into *target* without clobbering concurrent pings."""
    sanitize_meta_counters(target)
    disk_copy = dict(disk)
    sanitize_meta_counters(disk_copy)
    # Only backfill disk_copy when it actually carries newer keepalive activity than target;
    # otherwise save_meta() during one-shot load_state() migration would re-read journal.jsonl.
    d_pings = _meta_int(disk_copy, "keepalive_pings")
    t_pings = _meta_int(target, "keepalive_pings")
    d_in = _meta_int(disk_copy, "keepalive_input_tokens")
    t_in = _meta_int(target, "keepalive_input_tokens")
    d_kc = _meta_float(disk_copy, "keepalive_cost_usd")
    t_kc = _meta_float(target, "keepalive_cost_usd")
    if d_pings > t_pings or d_in > t_in or d_kc > t_kc:
        backfill_reported_input_tokens(disk_copy, journal_path=journal_path, keepalive_only=True)
        for k_int in _KEEPALIVE_INT_COUNTERS:
            d_val = _meta_int(disk_copy, k_int)
            if d_val > _meta_int(target, k_int):
                target[k_int] = d_val
        if d_kc > t_kc:
            target["keepalive_cost_usd"] = round(d_kc, 6)
        if disk_copy.get("keepalive_reported_input_unknown"):
            target["keepalive_reported_input_unknown"] = True
    ver = max(_meta_int(target, "cache_stats_version"), _meta_int(disk_copy, "cache_stats_version"))
    if ver > 0:
        target["cache_stats_version"] = ver
    if _meta_int(target, "keepalive_unreported") == 0 and not target.get("keepalive_reported_input_unknown"):
        k_in = _meta_int(target, "keepalive_input_tokens")
        if k_in > _meta_int(target, "keepalive_reported_input_tokens"):
            target["keepalive_reported_input_tokens"] = k_in


def _recover_reported_input_from_journal(
    journal_path: Path | None,
    *,
    kind: str,
    expected_count: int,
    expected_input: int,
    expected_cached: int,
    expected_hits: int,
    expected_misses: int,
    expected_unrep: int,
    reads_incomplete: bool = False,
    journal_lines: list[str] | None = None,
) -> int | None:
    """Recover exact reported input tokens from `journal.jsonl` when every event is present, valid, and unambiguous.
    Never raises on malformed or corrupted journal records (returns None so callers fall back safely)."""
    if (journal_lines is None and journal_path is None) or expected_input <= 0 or expected_cached > expected_input:
        return None
    if journal_lines is not None:
        raw_lines = journal_lines
    else:
        assert journal_path is not None
        try:
            raw_lines = journal_path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return None
    rows: list[tuple[int, int, bool | None]] = []
    for line in raw_lines:
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if not isinstance(rec, dict) or rec.get("kind") != kind:
            continue
        if kind == "keepalive_ping" and rec.get("ok") is not True:
            continue
        raw_in = rec.get("input_tokens")
        if raw_in is None:
            in_tok = 0
        else:
            parsed_in = _safe_nonneg_int(raw_in)
            if parsed_in is None:
                return None
            in_tok = parsed_in
        raw_cached = rec.get("cached_tokens")
        if raw_cached is None:
            cached_tok = 0
        else:
            parsed_cached = _safe_nonneg_int(raw_cached)
            if parsed_cached is None:
                return None
            cached_tok = parsed_cached
        # Per-record physical invariant: cached tokens cannot exceed that request's input tokens.
        if cached_tok > in_tok:
            return None
        reported: bool | None
        if kind == "model_call":
            if isinstance(rec.get("cache_reads_reported"), bool):
                reported = rec["cache_reads_reported"]
            elif rec.get("cache_status") in ("hit", "miss"):
                reported = True
            elif rec.get("cache_status") == "unreported":
                reported = False
            elif cached_tok > 0:
                reported = True
            else:
                reported = None
        else:
            if isinstance(rec.get("cache_reported"), bool):
                reported = rec["cache_reported"]
            elif cached_tok > 0:
                reported = True
            else:
                reported = None
        if reported is False and cached_tok > 0:
            return None
        rows.append((in_tok, cached_tok, reported))
    if not rows:
        return None
    if expected_count > 0 and len(rows) != expected_count:
        return None
    if sum(r[0] for r in rows) != expected_input or sum(r[1] for r in rows) != expected_cached:
        return None
    ambig = [idx for idx, (_, _, rep) in enumerate(rows) if rep is None]
    if ambig:
        explicit_unrep = sum(1 for _, _, rep in rows if rep is False)
        if expected_misses == 0 and expected_unrep > 0 and explicit_unrep + len(ambig) == expected_unrep:
            for idx in ambig:
                rows[idx] = (rows[idx][0], rows[idx][1], False)
        elif expected_unrep == 0 and not reads_incomplete:
            for idx in ambig:
                rows[idx] = (rows[idx][0], rows[idx][1], True)
        else:
            return None
    rep_hits = sum(1 for _, c, rep in rows if rep is True and c > 0)
    rep_misses = sum(1 for _, c, rep in rows if rep is True and c == 0)
    rep_unrep = sum(1 for _, _, rep in rows if rep is False)
    if expected_hits > 0 and rep_hits != expected_hits:
        return None
    if expected_misses > 0 and rep_misses != expected_misses:
        return None
    if expected_unrep > 0 and rep_unrep != expected_unrep:
        return None
    return sum(i for i, _, rep in rows if rep is True)


def _effective_reported_input(
    inp: int,
    cached: int,
    unrep: int,
    rep_in: int,
    *,
    hits: int = 0,
    misses: int = 0,
    reads_incomplete: bool = False,
    unknown: bool = False,
) -> int | None:
    """Resolve exact reported input-token denominator, or None when historical data is insufficient."""
    if unknown:
        return None
    if inp <= 0:
        return None if cached > 0 else 0
    if cached > inp:
        return None
    # Complete history (no unreported calls/pings): every input token was reported, even if a partial
    # counter from an older version only captured a subset of turns.
    if unrep == 0 and not reads_incomplete:
        return inp
    has_reported = hits > 0 or misses > 0 or cached > 0
    if not has_reported:
        return 0
    # Mixed history with reported calls/pings: never fabricate a denominator when missing or inconsistent.
    if rep_in <= 0 or rep_in < cached or rep_in > inp:
        return None
    return rep_in


def backfill_reported_input_tokens(
    meta: dict[str, Any],
    *,
    journal_path: Path | None = None,
    keepalive_only: bool = False,
) -> bool:
    """Migrate legacy session metadata to `cache_stats_version == 2`. Returns True if *meta* was updated.

    - Normalizes corrupted numeric counters first (`sanitize_meta_counters`).
    - Complete history (`unreported == 0` and not incomplete): exact denominator equals total `input_tokens`,
      including repair of partial counters left by intermediate versions.
    - Mixed history (`unreported > 0` or incomplete) with reported calls/pings: on pre-v2 sessions
      (`cache_stats_version < 2`), unconditionally verify against `journal.jsonl` even if a superficially
      plausible pre-v2 denominator was stored; if exact journal recovery succeeds (with per-record
      `0 <= cached <= input` invariant), replace with the exact value, else mark `*_reported_input_unknown = True`.
    """
    if not isinstance(meta, dict):
        return False
    changed = sanitize_meta_counters(meta)
    needs_v2_migration = _meta_int(meta, "cache_stats_version") < CACHE_STATS_VERSION
    cached_journal_lines: list[list[str] | None] = []

    def _read_journal_once() -> list[str] | None:
        if cached_journal_lines:
            return cached_journal_lines[0]
        if journal_path is None:
            cached_journal_lines.append(None)
            return None
        try:
            lines = journal_path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            lines = None
        cached_journal_lines.append(lines)
        return lines

    u_calls = _meta_int(meta, "model_calls")
    u_in = _meta_int(meta, "input_tokens")
    if not keepalive_only:
        u_cached = _meta_int(meta, "cached_tokens")
        u_hits = _meta_int(meta, "cache_hits")
        u_misses = _meta_int(meta, "cache_misses")
        u_unrep = _meta_int(meta, "cache_unreported")
        u_rep = _meta_int(meta, "cache_reported_input_tokens")
        u_inc = bool(meta.get("cache_reads_incomplete"))
        if u_in > 0 and not meta.get("cache_reported_input_unknown"):
            if u_cached > u_in:
                meta["cache_reported_input_unknown"] = True
                changed = True
            elif u_unrep == 0 and not u_inc:
                if u_rep != u_in:
                    meta["cache_reported_input_tokens"] = u_in
                    changed = True
            elif u_hits > 0 or u_misses > 0 or u_cached > 0:
                rep_invalid = u_rep <= 0 or u_rep < u_cached or u_rep > u_in
                if needs_v2_migration or rep_invalid:
                    lines = _read_journal_once()
                    recovered = (
                        _recover_reported_input_from_journal(
                            journal_path,
                            kind="model_call",
                            expected_count=u_calls,
                            expected_input=u_in,
                            expected_cached=u_cached,
                            expected_hits=u_hits,
                            expected_misses=u_misses,
                            expected_unrep=u_unrep,
                            reads_incomplete=u_inc,
                            journal_lines=lines,
                        )
                        if lines is not None
                        else None
                    )
                    if recovered is not None and recovered >= u_cached:
                        if u_rep != recovered:
                            meta["cache_reported_input_tokens"] = recovered
                            changed = True
                        if meta.pop("cache_reported_input_unknown", None) is not None:
                            changed = True
                    else:
                        meta["cache_reported_input_unknown"] = True
                        changed = True

    k_pings = _meta_int(meta, "keepalive_pings")
    k_in = _meta_int(meta, "keepalive_input_tokens")
    k_cached = _meta_int(meta, "keepalive_cached_tokens")
    k_hits = _meta_int(meta, "keepalive_hits")
    k_misses = _meta_int(meta, "keepalive_misses")
    k_unrep = _meta_int(meta, "keepalive_unreported")
    k_rep = _meta_int(meta, "keepalive_reported_input_tokens")
    if k_in > 0 and not meta.get("keepalive_reported_input_unknown"):
        if k_cached > k_in:
            meta["keepalive_reported_input_unknown"] = True
            changed = True
        elif k_unrep == 0:
            if k_rep != k_in:
                meta["keepalive_reported_input_tokens"] = k_in
                changed = True
        elif k_hits > 0 or k_misses > 0 or k_cached > 0:
            rep_invalid = k_rep <= 0 or k_rep < k_cached or k_rep > k_in
            if needs_v2_migration or rep_invalid:
                lines = _read_journal_once()
                recovered = (
                    _recover_reported_input_from_journal(
                        journal_path,
                        kind="keepalive_ping",
                        expected_count=k_pings,
                        expected_input=k_in,
                        expected_cached=k_cached,
                        expected_hits=k_hits,
                        expected_misses=k_misses,
                        expected_unrep=k_unrep,
                        journal_lines=lines,
                    )
                    if lines is not None
                    else None
                )
                if recovered is not None and recovered >= k_cached:
                    if k_rep != recovered:
                        meta["keepalive_reported_input_tokens"] = recovered
                        changed = True
                    if meta.pop("keepalive_reported_input_unknown", None) is not None:
                        changed = True
                else:
                    meta["keepalive_reported_input_unknown"] = True
                    changed = True

    if not keepalive_only and needs_v2_migration and (u_in > 0 or k_in > 0 or u_calls > 0 or k_pings > 0):
        meta["cache_stats_version"] = CACHE_STATS_VERSION
        changed = True
    return changed


def cache_economics_summary(meta: dict[str, Any]) -> dict[str, Any]:
    """Separate cache & cost telemetry for useful conversation calls vs out-of-band keep-alive warming."""
    u_calls = _meta_int(meta, "model_calls")
    u_in = _meta_int(meta, "input_tokens")
    u_cached = _meta_int(meta, "cached_tokens")
    u_out = _meta_int(meta, "output_tokens")
    try:
        u_cost = round(float(meta.get("cost_usd") or 0.0), 6)
    except (TypeError, ValueError):
        u_cost = 0.0
    u_hits = _meta_int(meta, "cache_hits")
    u_misses = _meta_int(meta, "cache_misses")
    u_unrep = _meta_int(meta, "cache_unreported")
    u_rep_in = _effective_reported_input(
        u_in, u_cached, u_unrep, _meta_int(meta, "cache_reported_input_tokens"),
        hits=u_hits, misses=u_misses,
        reads_incomplete=bool(meta.get("cache_reads_incomplete")),
        unknown=bool(meta.get("cache_reported_input_unknown")),
    )
    u_hit_rate = round(min(1.0, u_cached / u_rep_in), 4) if (u_rep_in is not None and u_rep_in > 0) else None

    k_pings = _meta_int(meta, "keepalive_pings")
    k_in = _meta_int(meta, "keepalive_input_tokens")
    k_cached = _meta_int(meta, "keepalive_cached_tokens")
    k_out = _meta_int(meta, "keepalive_output_tokens")
    try:
        k_cost = round(float(meta.get("keepalive_cost_usd") or 0.0), 6)
    except (TypeError, ValueError):
        k_cost = 0.0
    k_hits = _meta_int(meta, "keepalive_hits")
    k_misses = _meta_int(meta, "keepalive_misses")
    k_unrep = _meta_int(meta, "keepalive_unreported")
    k_rep_in = _effective_reported_input(
        k_in, k_cached, k_unrep, _meta_int(meta, "keepalive_reported_input_tokens"),
        hits=k_hits, misses=k_misses,
        unknown=bool(meta.get("keepalive_reported_input_unknown")),
    )
    k_hit_rate = (
        round(min(1.0, k_cached / k_rep_in), 4)
        if k_rep_in is not None and k_rep_in > 0 and (k_hits > 0 or k_misses > 0 or k_cached > 0)
        else None
    )

    total_cost = round(u_cost + k_cost, 6)
    ka_share = round(k_cost / total_cost, 4) if total_cost > 0 else 0.0
    breaks = meta.get("prefix_breaks")
    return {
        "useful": {
            "calls": u_calls,
            "input_tokens": u_in,
            "cached_tokens": u_cached,
            "output_tokens": u_out,
            "hit_rate": u_hit_rate,
            "hit_rate_unknown": u_rep_in is None,
            "hits": u_hits,
            "misses": u_misses,
            "unreported": u_unrep,
            "cost_usd": u_cost,
        },
        "keepalive": {
            "pings": k_pings,
            "input_tokens": k_in,
            "cached_tokens": k_cached,
            "output_tokens": k_out,
            "hit_rate": k_hit_rate,
            "hit_rate_unknown": k_rep_in is None,
            "hits": k_hits,
            "misses": k_misses,
            "unreported": k_unrep,
            "cost_usd": k_cost,
        },
        "total_cost_usd": total_cost,
        "keepalive_cost_share": ka_share,
        "prefix_breaks": dict(breaks) if isinstance(breaks, dict) else {},
    }


def classify_cache_status(cached_reported: int | None) -> str:
    """Explicit three-state cache classification: hit, confirmed miss, or unreported by provider."""
    if cached_reported is None:
        return "unreported"
    return "hit" if cached_reported > 0 else "miss"


def format_cache_summary(meta: dict[str, Any], *, for_status_line: bool = False) -> str:
    """Render session cache telemetry distinguishing hit, confirmed miss, unreported, and insufficient data."""
    cached = _meta_int(meta, "cached_tokens")
    inp = _meta_int(meta, "input_tokens")
    hits = _meta_int(meta, "cache_hits")
    misses = _meta_int(meta, "cache_misses")
    unrep = _meta_int(meta, "cache_unreported")
    incomplete = bool(meta.get("usage_incomplete"))
    reads_incomplete = bool(meta.get("cache_reads_incomplete")) or unrep > 0
    rep_in = _effective_reported_input(
        inp, cached, unrep, _meta_int(meta, "cache_reported_input_tokens"),
        hits=hits, misses=misses,
        reads_incomplete=bool(meta.get("cache_reads_incomplete")),
        unknown=bool(meta.get("cache_reported_input_unknown")),
    )

    if cached > 0 or hits > 0:
        pct = f"{100 * min(1.0, cached / rep_in):.0f}%" if (rep_in is not None and rep_in > 0) else None
        if for_status_line:
            if pct and unrep > 0:
                return f"cached {cached:,} ({pct} on reported; {unrep} unreported)"
            if pct and incomplete:
                return f"cached {cached:,} ({pct}, usage incomplete)"
            if pct:
                return f"cached {cached:,} ({pct})"
            if rep_in is None:
                return f"cached {cached:,} (insufficient data)"
            return f"cached {cached:,}" + (f" ({unrep} unreported)" if unrep > 0 else "")
        if pct and unrep > 0:
            return f"{pct} cached ({unrep} unreported)"
        if pct:
            return f"{pct} cached"
        if rep_in is None:
            return f"cached {cached:,} (insufficient data)"
        return f"cached {cached:,}"

    if misses > 0:
        if rep_in is None:
            return (f"cached 0 ({misses} miss, {unrep} unreported, insufficient data)" if for_status_line
                    else "insufficient data")
        if unrep > 0:
            return (f"cached 0 ({misses} miss, {unrep} unreported)" if for_status_line
                    else f"0% cached ({misses} miss, {unrep} unreported)")
        if for_status_line:
            return "cached 0 (miss, usage incomplete)" if incomplete else "cached 0 (miss)"
        return "0% cached (miss)"

    if reads_incomplete or (incomplete and (inp > 0 or int(meta.get("model_calls") or 0) > 0)):
        return "cache unreported"

    if for_status_line:
        return "cached 0"
    return "0% cached" if inp > 0 else ""


class Cancelled(Exception):
    """The person stopped the turn (Agent.cancel from another thread)."""


class SessionBusy(RuntimeError):
    """Another Umivo process is currently running a turn in this session directory."""


# ----------------------------------------------------------------------------------------------------------------- #
def plan_signs(cfg: dict[str, Any]) -> bool:
    """Whether the ChatGPT sign-in signs this config's calls. Only OpenAI's own address gets it, and not when the
    config names a key of its own (`--api-key-env`): a gateway or a local server set as api_base must never be sent
    the person's ChatGPT token. auth "chatgpt" asks for it outright."""
    if str(cfg.get("provider") or _providers.RESPONSES) != _providers.RESPONSES:
        return False
    mode = str(cfg.get("auth") or "auto")
    if mode != "auto":
        return mode == "chatgpt"
    default = _providers.get(_providers.RESPONSES)
    if str(cfg.get("api_base") or default.api_base).rstrip("/") != default.api_base.rstrip("/"):
        return False
    env = cfg.get("api_key_env")
    if env and env != default.api_key_env and _providers.api_key(str(env)):
        return False
    return _auth.Store().has_login()


class Agent:
    # Session metadata can retain an older version after an upgrade.
    user_agent = f"umivo/{VERSION}"

    def __init__(self, root: Path = H) -> None:
        self.h = root
        self.log_dir = root / "log"
        self.state_dir = root / ".state"
        self.out_dir = self.log_dir / "outputs"
        for d in (self.log_dir, self.state_dir, self.out_dir):
            d.mkdir(parents=True, exist_ok=True)
        self.cfg: dict[str, Any] = copy.deepcopy(DEFAULT_CONFIG)
        self.prompt: str = ""
        self.items: list[dict[str, Any]] = []
        self.transcript_sha: str = ""
        self.saved_len: int = 0             # number of items in the transcript.json we last wrote
        self.saved_bytes: int = 0           # its size
        self.edited_pending: bool = False   # an edited transcript has not yet been accepted by the API
        self.edited_base_len: int | None = None  # length of the edited prefix; items after it are kept on revert
        self._compaction_pending: bool = False  # True when edited_pending came from compact_context()
        self.context_est: int | None = None # the estimated context after an edit, until a request reports usage
        self.notes: list[str] = []          # harness notes queued for the next turn
        self.state_loaded = False           # start() has read the session's transcript and metadata
        self._owns_lock: int = 0            # nesting count while this Agent holds the advisory session lock
        self._adopted_inflight: bool = False  # True while inflight.json items await durable commit to transcript.json
        self._config_sha: str = ""          # sha of config.json last loaded or saved by this Agent
        self._config_routing: tuple[Any, ...] | None = None  # cache-relevant routing fields from last loaded/saved config.json
        self.meta: dict[str, Any] = {
            "turn": 0, "t0": now(), "status": "running", "finish_summary": None, "model_calls": 0,
            "input_tokens": 0, "cached_tokens": 0, "cache_write_tokens": 0, "output_tokens": 0, "reasoning_tokens": 0,
            "cache_hits": 0, "cache_misses": 0, "cache_unreported": 0, "cache_reported_input_tokens": 0,
            "last_cache_status": None, "cache_reads_incomplete": False,
            "cost_usd": 0.0,
            "last_context_tokens": 0, "model_latency_s": 0.0, "throttle_waits": 0, "throttle_wait_s": 0.0,
            "tool_calls": 0, "bash_calls": 0, "patches": 0, "images": 0,
            "restarts": 0, "crashes": 0, "transcript_edits": 0, "config_reloads": 0, "prompt_reloads": 0,
            "src_hash": "", "transcript_sha": "", "version": VERSION, "cost_known": True,
            "session_id": uuid.uuid4().hex, "auth": None,
        }
        self.stream_listener: Callable[[str, dict[str, Any]], Any] | None = None   # sees every streamed event
        self._pending_summaries: list[str] = []
        self._cancel = threading.Event()     # set by cancel() from another thread; checked at every step
        self._cancel_lock = threading.Lock() # synchronizes cancel() with _proc / _abort registration
        self._proc: Any = None                        # the running bash command, so cancel() can kill it
        self._job: int | None = None                  # Windows Job Object grouping _proc and its descendants
        self._resp: Any = None                         # the open model response, so cancel() can cut it
        self._abort: Callable[[], None] | None = None  # cuts the active network socket even before headers arrive
        self._steer: Any = None                        # while a steerable call runs: sends a message into it
        self.tools_gate: Any = None                    # an Event set once the files' snapshot is taken (see ui)
        self.steerable = False                         # set by an interface someone types into (see Responses)
        self._ws_off = False                           # the service refused WebSocket mode: HTTP for the session
        self._inbox: list[tuple[str, list[dict[str, Any]]]] = []  # keep each message paired with its images
        self._inbox_lock = threading.Lock()
        self._mirror_sha: str | None = None      # sha of the transcript.json last uploaded to the remote mirror
        self._mirror_sum: str | None = None      # its remote cksum, from the upload (write_file returns it)
        self._mirror_raw: bytes | None = None   # the bytes last uploaded to the mirror, or adopted from it
        self._output_paths: dict[str, str] = {}  # call_id -> local output file path for observation masking
        self._remote_uploaded_outputs: dict[str, str] = {}  # call_id -> confirmed remote spillover path
        self._last_bash_remote_uploaded: bool = False
        self._last_file_edit_info: dict[str, Any] | None = None
        self.trace = _trace.Trace(_trace.trace_dir(root))   # what each call sent and got back; out of the model's view
        self._req: int | None = None                    # the request being sent in this attempt (trace number)
        self._summary = ""                              # the reasoning summary/text part being streamed
        self._reasoning_left: int | None = None
        self._flash_retry = False
        self._saw_reasoning_summary = False             # suppress raw reasoning_text if provider already streams summaries
        self._compacting = False
        self._summary_request: Any = None
        self._last_prefix_fp: dict[str, Any] | None = None
        self._pending_prefix_fp: dict[str, Any] | None = None
        self._last_prefix_check: dict[str, Any] | None = None
        self._last_request_sent_at: float | None = None
        self.request_ends: list[int] = []               # message counts of the last requests (Claude cache points)
        self.observer: Callable[[str, dict[str, Any]], Any] | None = None   # a display: model calls, tools, edits, logs
        self.pre_bash_hook: Callable[[str], str | None] | None = None
        self.post_bash_hook: Callable[[str, int, float], Any] | None = None
        self.post_edit_hook: Callable[[dict[str, Any]], str | None] | None = None
        self.stop_check_hook: Callable[[dict[str, Any]], str | None] | None = None
        self.approval_hook: Callable[[dict[str, Any]], dict[str, Any]] | None = None
        self.bash_runner: Callable[[str, str, dict[str, str], Any], Any] | None = None
        self.sandbox_policy: Any = None
        self.extra_env: dict[str, str] = {}
        self.masked_values: list[str] = []
        self.log_to_stderr = True
        self.login_hint = "`umivo login`"          # how the person signs in again where they are (ui: /login)
        try:
            self.user = getpass.getuser()
        except Exception:  # noqa: BLE001
            self.user = "the current user"
        self.provider: Any = _providers.get(None)
        self._browser: Any = None

    def image_generation_enabled(self) -> bool:
        return _image_gen.is_enabled(self.cfg)

    def browser_enabled(self) -> bool:
        return self.remote is None and _browser_tool.is_enabled(self.cfg)

    def web_search_enabled(self) -> bool:
        return _web_search.is_enabled(self.cfg)

    def file_edit_enabled(self) -> bool:
        return self.remote is None and _hashline.is_enabled(self.cfg)

    def close_browser(self) -> None:
        if self._browser is not None:
            try:
                self._browser.close()
            except Exception:  # noqa: BLE001
                pass
            self._browser = None

    def close(self) -> None:
        """Release browser and provider resources cleanly."""
        self.close_browser()
        prov = getattr(self, "provider", None)
        if prov is not None and hasattr(prov, "close"):
            try:
                prov.close()
            except Exception:  # noqa: BLE001
                pass

    @property
    def tools(self) -> list[dict[str, Any]]:
        return tool_specs(
            self.user,
            include_image_gen=self.image_generation_enabled(),
            include_browser=self.browser_enabled(),
            include_web_search=self.web_search_enabled(),
            include_file_edit=self.file_edit_enabled(),
        )

    @property
    def remote(self) -> dict[str, Any] | None:
        """The session's `remote` config (host, path, user, home, …), or None in a local session."""
        r = self.cfg.get("remote")
        return r if isinstance(r, dict) and r.get("host") and r.get("path") else None

    def remote_session(self) -> str:
        """The session's mirror directory on the remote: $HOME/.cache/umivo/sessions/<id>."""
        r = self.remote
        if r is None:
            raise ValueError("remote_session() called without a remote config")
        if not re.fullmatch(r"[0-9A-Za-z._-]+", self.h.name):
            raise ValueError(f"unsafe session directory name for remote mirror: {self.h.name!r}")
        return f"{r['home']}/.cache/umivo/sessions/{self.h.name}"

    # ---- files -------------------------------------------------------------------------------------------------- #
    def log(self, msg: str) -> None:
        line = f"{time.strftime('%H:%M:%S')} {msg}"
        with open(self.log_dir / "harness.log", "a", encoding="utf-8", errors="backslashreplace", newline="\n") as f:
            f.write(line + "\n")
        if self.log_to_stderr:
            print(line.encode("utf-8", "backslashreplace").decode("utf-8"), file=sys.stderr, flush=True)
        self.observe("log", message=msg)

    def observe(self, kind: str, **data: Any) -> None:
        if self.observer:
            try:
                self.observer(kind, data)
            except Exception:  # noqa: BLE001  (a display problem must never stop the agent)
                pass

    # ---- control from another thread (interactive UI) ------------------------------------------------------------ #
    def reset_cancel(self) -> None:
        with self._cancel_lock:
            self._cancel.clear()

    def _set_abort(self, fn: Callable[[], None] | None) -> None:
        with self._cancel_lock:
            self._abort = fn
            cancelled = self._cancel.is_set()
        if fn is not None and cancelled:
            try:
                fn()
            except Exception:  # noqa: BLE001
                pass

    def _kill_proc(self, proc: Any, job: int | None = None, *, graceful: bool = False) -> None:
        if isinstance(proc, _remote.Command):
            proc.kill()                        # closes stdin (the remote watchdog kills the group) and ssh
            return
        kill_group = getattr(proc, "kill_group", None)
        if kill_group is not None:
            try:
                kill_group()
            except Exception:  # noqa: BLE001
                pass
            return
        _osutil.kill_process_tree(proc, job, graceful=graceful)

    def cancel(self) -> None:
        """Stop the running turn: cut the model response, kill the running command; submit() raises Cancelled."""
        with self._cancel_lock:
            self._cancel.set()
            proc, job, resp, abort = self._proc, self._job, self._resp, self._abort
        if proc is not None or job is not None:
            self._kill_proc(proc, job)
        if abort is not None:
            try:
                abort()
            except Exception:  # noqa: BLE001
                pass
        elif resp is not None:
            raw_sock = getattr(getattr(getattr(resp, "fp", None), "raw", None), "_sock", None)
            if raw_sock is not None:
                _providers._abort_socket(raw_sock)
            else:
                try:
                    resp.close()
                except Exception:  # noqa: BLE001
                    pass

    def _check_cancel(self) -> None:
        if self._cancel.is_set():
            raise Cancelled()

    def _sleep(self, seconds: float) -> None:
        if self._cancel.wait(seconds):
            raise Cancelled()

    def queue_message(self, text: str, images: list[dict[str, Any]] | None = None) -> None:
        """Keep a whole message for the next call. Only text-only messages use the live steering transport."""
        with self._inbox_lock:
            self._inbox.append((text, list(images or [])))
            # Do not let a later text steer overtake an image waiting for the next call.
            steer = self._steer if not any(parts for _, parts in self._inbox) else None
        if steer is not None:
            steer(text)

    def steered(self, texts: list[str]) -> None:
        """Messages the running response took in mid-turn: out of the inbox, into the journal where they went in."""
        with self._inbox_lock:
            for text in texts:
                if (text, []) in self._inbox:
                    self._inbox.remove((text, []))
        for text in texts:
            self.journal("user", text=text, queued=True, steered=True)
            self.observe("delivered", text=text, steered=True)

    def unqueue(self, text: str) -> bool:
        """Take back the latest matching message, unless the live transport may already have it."""
        with self._inbox_lock:
            for i in range(len(self._inbox) - 1, -1, -1):
                queued, images = self._inbox[i]
                if queued == text:
                    if self._steer is not None and not images:
                        return False
                    del self._inbox[i]
                    return True
            return False

    def take_pending(self, limit: int | None = None) -> list[tuple[str, list[dict[str, Any]]]]:
        """Take queued messages with their image parts, in delivery order."""
        with self._inbox_lock:
            taken = self._inbox[:limit]
            del self._inbox[:limit]
            return taken

    def take_inbox(self) -> list[str]:
        """The terminal interface's text-only inbox."""
        return [text for text, _ in self.take_pending()]

    def _flush_summary(self) -> None:
        if not self._summary:
            return
        self.trace.note(self._req, "summary", text=self._summary)
        # A failed attempt's thoughts must not reappear after reloading the conversation.
        self._pending_summaries.append(self._summary[:20000])
        self._summary = ""

    def _on_stream(self, kind: str, data: dict[str, Any]) -> None:
        self._check_cancel()
        if self._compacting:
            return
        if kind == "response.reasoning_text.delta" and self._saw_reasoning_summary:
            return  # The same reasoning may also be streamed as a summary.
        # Some Flash routes generate much more than max_output_tokens, even with effort=none.
        # Only count pre-output reasoning. Never interrupt a large file write or a visible reply.
        if self._reasoning_left is not None and data.get("delta"):
            if kind in ("response.output_text.delta", "response.function_call_arguments.delta"):
                self._reasoning_left = None
            elif kind in ("response.reasoning_summary_text.delta", "response.reasoning_text.delta"):
                self._reasoning_left -= len(str(data["delta"]))
                if self._reasoning_left < 0:
                    raise _ReasoningLimit("DeepSeek Flash exceeded the reasoning budget before producing output")
        if kind == "response.reasoning_summary_text.delta":
            self._saw_reasoning_summary = True
            self._summary += str(data.get("delta") or "")
        elif kind == "response.reasoning_text.delta":
            self._summary += str(data.get("delta") or "")
        elif kind == "response.reasoning_summary_part.done":
            self._flush_summary()
        elif kind == "response.reasoning_text.done":
            if self._saw_reasoning_summary:
                return
            self._flush_summary()
        elif kind in ("response.output_item.done", "response.completed") and self._summary:
            self._flush_summary()
        if self.stream_listener:
            self.stream_listener(kind, data)
        self.observe("stream", event=kind, data=data)

    def journal(self, kind: str, **fields: Any) -> None:
        rec = {"ts": round(now(), 3), "turn": self.meta["turn"], "kind": kind, **fields}
        with open(self.log_dir / "journal.jsonl", "a", encoding="utf-8", errors="backslashreplace", newline="\n") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    @staticmethod
    def _config_routing_key(cfg: dict[str, Any]) -> tuple[Any, ...]:
        return (
            str(cfg.get("model") or ""),
            str(cfg.get("provider") or _providers.RESPONSES),
            str(cfg.get("reasoning_effort") or ""),
            str(cfg.get("api_base") or "").rstrip("/"),
            str(cfg.get("connection_id") or ""),
            bool(cfg.get("prompt_cache_key", True)),
        )

    def note_config_saved(self) -> None:
        """Record the on-disk config.json hash after this process intentionally updated it."""
        try:
            self._config_sha = sha((self.h / "config.json").read_bytes())
        except OSError:
            self._config_sha = ""
        self._config_routing = self._config_routing_key(self.cfg)

    def disk_config_if_changed(self) -> dict[str, Any] | None:
        """Return the effective on-disk config dict when config.json changed since this Agent last loaded/saved it."""
        if not self._config_sha:
            return None
        try:
            raw = (self.h / "config.json").read_bytes()
        except OSError:
            return None
        if sha(raw) == self._config_sha:
            return None
        try:
            data = json.loads(raw.decode("utf-8"))
        except ValueError:
            return None
        if not isinstance(data, dict):
            return None
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        cfg.update(data)
        if not data.get("api_key_env"):
            cfg["api_key_env"] = None
        return cfg

    def config_routing_changed_on_disk(self) -> bool:
        """True when config.json on disk changed cache-relevant routing fields since this Agent last loaded/saved it."""
        if self._config_routing is None:
            return False
        disk_cfg = self.disk_config_if_changed()
        if disk_cfg is None:
            return False
        return self._config_routing_key(disk_cfg) != self._config_routing

    def load_config(self) -> None:
        p = self.h / "config.json"
        try:
            raw = p.read_bytes()
        except FileNotFoundError:
            raw = write_json(p, DEFAULT_CONFIG)
        try:
            data = json.loads(raw.decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError("config.json must be a JSON object")
            data.pop("tool_profile", None)  # Legacy chat setting. Capabilities now follow the connection.
            _compaction.validate(data.get("compaction"))
            if "progress_updates" in data and type(data["progress_updates"]) is not bool:
                raise ValueError("progress_updates must be true or false")
            if "observation_masking" in data and type(data["observation_masking"]) is not bool:
                raise ValueError("observation_masking must be true or false")
            if "bash_output_filter" in data and type(data["bash_output_filter"]) is not bool:
                raise ValueError("bash_output_filter must be true or false")
            if "post_edit_diagnostics" in data and type(data["post_edit_diagnostics"]) is not bool:
                raise ValueError("post_edit_diagnostics must be true or false")
            if "doom_loop_threshold" in data and data["doom_loop_threshold"] is not None:
                dlt = data["doom_loop_threshold"]
                if type(dlt) is not int or dlt < 0:
                    raise ValueError("doom_loop_threshold must be a non-negative integer or null")
            if data.get("cache_ttl") not in (None, "5m", "1h"):
                raise ValueError("cache_ttl must be 5m, 1h or null")
        except Exception as exc:  # noqa: BLE001
            self.notes.append(f"[harness] config.json is not valid JSON ({exc}); the previous settings stay in effect.")
            return
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        cfg.update(data)
        if not data.get("api_key_env"):
            # Not DEFAULT_CONFIG's OPENAI_API_KEY for a config that names none: key_env() decides, by the address.
            cfg["api_key_env"] = None
        self.cfg = cfg
        self._config_sha = sha(raw)
        self._config_routing = self._config_routing_key(cfg)
        r = cfg.get("remote")
        if isinstance(r, dict) and r.get("user"):
            self.user = str(r["user"])            # the bash tool description says commands run as {user}

    @staticmethod
    def _uses_strict_prefix_binding(cfg: dict[str, Any]) -> bool:
        """Issue #232: GPT-6.2 / GPT-6.3 Responses models bind both prompt cache and encrypted reasoning to an
        unchanged input prefix (editing earlier transcript items triggers `prefix_mismatch` and drops the cache)."""
        if str(cfg.get("provider") or _providers.RESPONSES) != _providers.RESPONSES:
            return False
        slug = base_model(str(cfg.get("model") or "")).lower()
        if ":" in slug:
            slug = slug.split(":", 1)[0]
        return slug.startswith("gpt-6.2") or slug.startswith("gpt-6.3")

    def load_prompt(self) -> None:
        p = self.h / "prompt.md"
        try:
            raw = p.read_bytes()
        except FileNotFoundError:
            raw = b"You are a coding agent.\n"
            p.write_bytes(raw)
        # Keep the system text independent of model, effort and API. Remote sessions use their mirror.
        if self.remote is not None:
            transcript_ref = f"{self.remote_session()}/transcript.json"
        else:
            transcript_ref = (r"$env:UMIVO_SESSION\transcript.json" if _osutil.IS_WINDOWS
                              else "$UMIVO_SESSION/transcript.json")
        text = raw.decode("utf-8").replace("\r\n", "\n")
        # Older sessions keep their own prompt.md. Remove only the built-in, unconditional example.
        text = text.replace(" (e.g. `web_search` + `generate_image`, multiple `file_edit` calls, or one "
                            "`browser` `batch` with actions + `screenshot`)", "")
        # Tool descriptions already travel with the API schemas.
        names = [spec["name"] for spec in self.tools]
        if len(names) > 1 and "\nTool: bash.\n" in text:
            listing = "\n".join(f"Tool: {name}." for name in names)
            text = text.replace("\nTool: bash.\n", f"\n{listing}\n", 1)
        if "file_edit" in names:
            text = text.replace("To view an image, add it in the transcript's native format. "
                                "You will see it on the next turn.", "Local images are available through file_edit read.")
        # Older templates have an image placeholder. Keep the same wording across API switches.
        self.prompt = (text.replace("{transcript_path}", transcript_ref)
                       .replace("{image_part}", "an image in the transcript's native format"))

    def switch_api(self, model: str, provider: str, *, drop_reasoning: bool = False, **settings: Any) -> None:
        """Interactive, between turns: move the session to another API or saved connection. transcript.json is
        converted to that API's format, earlier reasoning is left out (it only verifies for the model/endpoint that
        wrote it), and the model is told."""
        self.load_transcript_if_edited(when="between turns")
        old = self.provider.name
        items = _providers.convert(self.items, old, provider, strip_reasoning=drop_reasoning)
        if items is None:
            raise ValueError(f"a session cannot move from {old} to {provider}; start a new one with /new")
        before, previous = len(self.items), self.cfg.get("model")
        old_connection = self.cfg.get("connection_id")
        self.items = items
        self.cfg.update(model=model, provider=provider, **settings)
        auth_cleared = self.meta.pop("auth", None) is not None
        if hasattr(self.provider, "close"):
            self.provider.close()
        self.provider = _providers.get(provider)
        self.load_prompt()
        self.request_ends = []
        self._last_prefix_fp = None
        self.meta["last_cache_warm_at"] = 0.0
        self.edited_pending = False
        self.edited_base_len = None
        self._compaction_pending = False
        self.meta.pop("compaction_pending", None)
        self.meta.pop("cache_change_pending", None)
        if before:
            if old != provider:
                note = (f"[harness] the person switched the model from {previous} to {model}. "
                        f"{self.h / 'transcript.json'} was converted to the "
                        f"{_providers.FORMAT_NAMES.get(provider, provider)} API format; earlier reasoning could "
                        "not be carried over.")
            else:
                note = (f"[harness] the person switched the connection from {previous} to {model}; "
                        "earlier reasoning could not be carried over.")
            self.notes.append(note)
            self.journal("api_switch", model=model, before=old, after=provider, items_before=before,
                         items_after=len(items),
                         **({"connection_before": old_connection} if old_connection else {}),
                         **({"connection_after": settings["connection_id"]}
                            if settings.get("connection_id") else {}))
            self.save_transcript()
            self.save_meta()
        elif auth_cleared:
            self.save_meta()

    def strip_stale_reasoning_for_model_switch(self, old_model: str | None, new_model: str | None) -> int:
        """Between turns: drop opaque reasoning / encrypted_content when switching to another model within the same
        API provider so the next turn doesn't fail with a 400/422/500 verifying the previous model's reasoning."""
        if not self.items or str(old_model or "").strip() == str(new_model or "").strip():
            return 0
        strip_fn = getattr(self.provider, "strip_reasoning", None)
        if not callable(strip_fn):
            return 0
        self.load_transcript_if_edited(when="between turns")
        removed = int(strip_fn(self.items) or 0)
        if removed:
            self.journal("reasoning_stripped", reason="model_switch",
                         before=old_model, after=new_model, removed=removed)
            self.save_transcript()
            self.save_meta()
        return removed

    def append_note(self, text: str) -> None:
        """A harness note to the model: a developer message, on Claude a mid-conversation system message where the
        model takes one (else user text), on Chat Completions user text."""
        self.provider.add_note(self, text)

    def sync_plan_mode(self) -> None:
        """Announce mode changes once, keeping the cached prompt stable."""
        plan_now = self.cfg.get("plan_mode") is True
        if plan_now != bool(self.meta.get("plan_mode_announced", False)):
            self.append_note(_permissions.PLAN_MODE_PROMPT if plan_now else _permissions.PLAN_MODE_EXIT_PROMPT)
            self.meta["plan_mode_announced"] = plan_now
            self.save_transcript()
            self.save_meta()

    def flush_notes(self) -> None:
        if self.notes:
            self.append_note("\n".join(self.notes))
            self.notes = []
        self.meta.pop("pending_notes", None)

    def repair_tool_pairs(self) -> int:
        """Give tool calls left without a result (a crash mid-turn) an error result, so the next request is valid."""
        added = self.provider.pair_calls(self.items, NO_RESULT)
        if added:
            self.notes.append(f"[harness] {added} tool call(s) had no result because the agent process stopped "
                              "before they returned; each got an error result. Re-run them if still needed.")
            self.journal("tool_result_repair", added=added)
            self.save_transcript()
            self.save_meta()
        return added

    # ---- classifier refusals ------------------------------------------------------------------------------------- #
    def handle_refusal(self, resp: dict[str, Any]) -> str | None:
        """A response that a safety classifier stopped ends the turn: none of it is
        kept in the transcript or run, and the request is not retried or sent to another model. Returns what the
        person is told, or None when the response is not a refusal."""
        details = resp.get("refusal")
        output = resp.get("output")
        if details is None and isinstance(output, list):
            for item in output:
                if not isinstance(item, dict) or item.get("type") != "message":
                    continue
                content = item.get("content")
                if isinstance(content, list) and any(
                        isinstance(part, dict) and part.get("type") == "refusal" for part in content):
                    details = {"type": "refusal"}
                    break
        if details is None:
            return None
        category = details.get("category") if isinstance(details, dict) else None
        self.journal("refusal", details=details, discarded_blocks=len(resp.get("output") or []))
        self.trace.note(self._req, "refusal", category=category, discarded_blocks=len(resp.get("output") or []))
        self.log(f"classifier refusal [{category or 'unknown'}] on {self.cfg['model']}: stopped")
        return ("the model's safety classifier declined this turn" + (f" ({category})" if category else "")
                + "; nothing from that response was kept or run")

    def save_transcript(self, good: bool = True) -> None:
        self.meta["transcript_edit_pending"] = self.edited_pending
        if self.edited_pending and self._compaction_pending:
            self.meta["compaction_pending"] = True
        else:
            self.meta.pop("compaction_pending", None)
        if self.edited_pending and self.edited_base_len is not None:
            self.meta["transcript_edit_base_len"] = self.edited_base_len
        else:
            self.meta.pop("transcript_edit_base_len", None)
        raw = write_json(self.h / "transcript.json", {"items": self.items})
        self.saved_bytes = len(raw)
        self.transcript_sha = sha(raw)
        self.saved_len = len(self.items)
        self.meta["transcript_sha"] = self.transcript_sha
        # An edited transcript becomes "last good" only once the API has accepted it; a crashed turn never does.
        if good and not self.edited_pending:
            _osutil.atomic_write_bytes(self.state_dir / "transcript.last_good.json", raw)
        with contextlib.suppress(OSError):
            (self.state_dir / "inflight.json").unlink(missing_ok=True)
        self._adopted_inflight = False

    def load_transcript_if_edited(self, when: str = "before the call") -> None:
        """Adopt an edited transcript.json and keep the current turn's unsaved output. An append-only image edit
        follows that output so it preserves the conversation prefix of reasoning already generated."""
        p = self.h / "transcript.json"
        try:
            raw = p.read_bytes()
        except FileNotFoundError:
            return
        if sha(raw) == self.transcript_sha:
            return
        tail = self.items[self.saved_len:]
        try:
            items = _parse_transcript_items(raw)
        except Exception as exc:  # noqa: BLE001
            self.notes.append(f"[harness] transcript.json was edited but could not be loaded ({exc}); the previous transcript is used.")
            self.transcript_sha = sha(raw)
            return
        if self.remote is None:
            cap = _image_cap(self.cfg)
            wd = Path(str(self.cfg["workdir"])) if self.cfg.get("workdir") else None
            policy = getattr(self.bash_runner, "policy", None)
            confine = _browser_tool._is_cloud_mode() or policy is not None
            denied = getattr(policy, "denied_read_paths", None) if policy is not None else None
            _normalize_local_image_parts(
                items, wd, self.h, max_bytes=cap, confine=confine, denied_reads=denied,
                defer_native_paths=self.cfg.get("provider") == "anthropic" and not confine,
            )
        before = self.saved_len
        bytes_before = self.saved_bytes
        old = self.items[:before]
        viewed = viewed_images(old, items) if when != "between turns" else None
        # The journal only counts new image payloads, but an appended screenshot may repeat an earlier one.
        append_view = (
            when != "between turns" and items[:before] == old
            and (viewed is not None or viewed_images([], items[before:]) is not None)
        )
        self.trace.edit(self.meta["turn"], when, old, items)
        self.items = self.items + items[before:] if append_view else items + tail
        if not append_view:
            self.meta["cache_change_pending"] = "model_edit" if when == "mid-turn" else "history"
            self.saved_len = len(items)
            self.request_ends = []
            self.meta["last_cache_warm_at"] = 0.0
        self.saved_bytes = len(raw)
        self.transcript_sha = sha(raw)
        self.edited_pending = True
        self.edited_base_len = len(self.items) if append_view else len(items)
        self._compaction_pending = False
        self.meta.pop("compaction_pending", None)
        self.meta["transcript_edits"] += 1
        kept = f"; the {len(tail)} items of the current turn were appended after them" if tail and not append_view else ""
        self.notes.append(f"[harness] loaded your edited transcript.json ({before} -> {len(items)} items{kept}).")
        # tokens: the context before the edit (the last request's real input, or the previous edit's estimate when
        # two edits come before the next request), and an estimate of the edited context until the next request
        t0 = self.context_est or int(self.meta.get("last_context_tokens") or 0)
        t1, i0, i1 = estimate_tokens(t0, old, items)
        self.context_est = t1
        self.journal("transcript_edit", when=when, items_before=before, items_after=len(items), tail=len(tail),
                     bytes_before=bytes_before, bytes_after=len(raw), tokens_before=t0 or None, tokens_after_est=t1,
                     images_before=i0, images_after=i1, viewed=viewed)
        self.observe("transcript_edit", when=when, before=before, after=len(items), bytes_before=bytes_before,
                     bytes_after=len(raw), tokens_before=t0 or None, tokens_after_est=t1, images_before=i0,
                     images_after=i1, viewed=viewed)

    def _sync_config_from_disk(self, disk_meta: dict[str, Any] | None) -> bool:
        """Reload config.json when another window switched model/provider/effort/connection."""
        if not self._config_sha:
            return False
        try:
            disk_cfg_sha = sha((self.h / "config.json").read_bytes())
        except OSError:
            return False
        if disk_cfg_sha == self._config_sha:
            return False
        prev_routing = self._config_routing
        prev_provider = getattr(self.provider, "name", None)
        self.load_config()
        if self._config_routing != prev_routing:
            new_provider = self.cfg.get("provider")
            if new_provider != prev_provider:
                if hasattr(self.provider, "close"):
                    self.provider.close()
                self.provider = _providers.get(new_provider)
            self.load_prompt()
            self.request_ends = []
            self.meta["last_cache_warm_at"] = (
                float(disk_meta.get("last_cache_warm_at") or 0.0) if isinstance(disk_meta, dict) else 0.0
            )
            if isinstance(disk_meta, dict) and isinstance(disk_meta.get("idle_warming"), dict):
                self.meta["idle_warming"] = dict(disk_meta["idle_warming"])
            else:
                self.meta.pop("idle_warming", None)
        return True

    def _finalize_inflight_recovery(self) -> int:
        repaired = self.repair_tool_pairs()
        if self._adopted_inflight:
            self._adopted_inflight = False
            if not repaired:
                self.save_transcript(good=False)
                self.save_meta()
        return repaired

    def sync(self) -> bool:
        """Between turns: take up what another Umivo process did with this session since this one last saved it
        (the terminal and the browser both open on it). That process saved its transcript and, with it, its hash in
        meta.json; a person's edit of transcript.json leaves meta.json as it was, and is taken up as an edit."""
        disk = read_json(self.state_dir / "meta.json", None)
        config_changed = self._sync_config_from_disk(disk if isinstance(disk, dict) else None)
        theirs = disk.get("transcript_sha") if isinstance(disk, dict) else None
        inflight_exists = (self.state_dir / "inflight.json").is_file()
        meta_advanced = (
            isinstance(disk, dict) and (
                _meta_int(disk, "model_calls") > _meta_int(self.meta, "model_calls")
                or _meta_int(disk, "turn") > _meta_int(self.meta, "turn")
                or (not self.transcript_sha and bool(disk.get("session_id"))
                    and disk.get("session_id") != self.meta.get("session_id"))
            )
        )
        if not theirs or theirs == self.transcript_sha:
            has_unpaired = bool(self.items and not self.edited_pending and self.provider.open_calls(self.items))
            if inflight_exists or has_unpaired or meta_advanced:
                with self._try_recovery_lock() as can_recover:
                    if can_recover:
                        had_inflight = (self.state_dir / "inflight.json").is_file()
                        if had_inflight or meta_advanced:
                            self.load_state(recover=True)
                        repaired = self._finalize_inflight_recovery()
                        if had_inflight or repaired or meta_advanced:
                            self.context_est = None
                            return True
            if isinstance(disk, dict):
                # Merge out-of-band keepalive counters written by another window without triggering a transcript reload.
                _merge_keepalive_counters(self.meta, disk, journal_path=self.log_dir / "journal.jsonl")
                d_warm = _meta_float(disk, "last_cache_warm_at")
                if not config_changed and d_warm > _meta_float(self.meta, "last_cache_warm_at"):
                    self.meta["last_cache_warm_at"] = d_warm
                if not config_changed and isinstance(disk.get("idle_warming"), dict):
                    d_idle = disk["idle_warming"]
                    cur_idle = self.meta.get("idle_warming")
                    if not isinstance(cur_idle, dict) or int(d_idle.get("pings") or 0) > int(cur_idle.get("pings") or 0):
                        self.meta["idle_warming"] = dict(d_idle)
            return config_changed
        try:
            if sha((self.h / "transcript.json").read_bytes()) != theirs:
                return config_changed
        except FileNotFoundError:
            return config_changed
        with self._try_recovery_lock() as can_recover:
            self.load_state(recover=can_recover)
            if can_recover:
                self._finalize_inflight_recovery()
        self.context_est = None
        return True

    def has_initial_context(self) -> bool:
        """True once initial session context (environment + long-term memory) is present in this session."""
        if not self.items:
            return False
        if self.meta.get("context_injected") is True:
            return True
        if int(self.meta.get("context_prefix_len") or 0) > 0:
            return True
        for it in self.items:
            if isinstance(it, dict) and it.get("role") == "user":
                txt = _compaction.text(it.get("content"))
                if txt.startswith("<context>\n") and "\n</context>\n" in txt:
                    return True
        if self.meta.get("context_injected") is False:
            return False
        if int(self.meta.get("model_calls") or 0) > 0:
            return True
        return False

    def save_meta(self) -> None:
        sanitize_meta_counters(self.meta)
        self.meta["elapsed_s"] = round(now() - _meta_float(self.meta, "t0"), 1)
        if self.notes:
            self.meta["pending_notes"] = list(self.notes)
        else:
            self.meta.pop("pending_notes", None)
        clean_ends = [
            int(n) for n in self.request_ends
            if isinstance(n, int) and not isinstance(n, bool) and n > 0
        ][-32:]
        if clean_ends:
            self.meta["request_ends"] = clean_ends
        else:
            self.meta.pop("request_ends", None)
        with contextlib.ExitStack() as stack:
            if not getattr(self, "_skip_keepalive_lock", False):
                try:
                    stack.enter_context(
                        _osutil.file_lock(self.state_dir / "keepalive.lock", exclusive=True, blocking=True)
                    )
                except OSError:
                    pass
            disk = read_json(self.state_dir / "meta.json", None)
            if isinstance(disk, dict):
                _merge_keepalive_counters(self.meta, disk, journal_path=self.log_dir / "journal.jsonl")
            write_json(self.state_dir / "meta.json", self.meta)

    @staticmethod
    def plan_mode_announced_in(items: list[dict[str, Any]]) -> bool:
        """True when the retained transcript *items* currently leave the model in Plan Mode."""
        for item in reversed(items):
            if not isinstance(item, dict):
                continue
            txt = _compaction.text(item.get("content"))
            if _permissions.PLAN_MODE_EXIT_PROMPT in txt:
                return False
            if _permissions.PLAN_MODE_PROMPT in txt:
                return True
        return False

    def rewind_to(self, cut: int) -> None:
        """Rewind transcript to *cut* items and resynchronize context, cache, and plan-mode metadata."""
        cut = max(0, min(int(cut), len(self.items)))
        self.items = self.items[:cut]
        self.request_ends = []
        self._last_prefix_fp = None
        self.edited_pending = False
        self.edited_base_len = None
        self._compaction_pending = False
        self.notes = []
        self.meta.pop("compaction_pending", None)
        self.meta.pop("cache_change_pending", None)
        self.meta.pop("last_output_tokens", None)
        self.meta.pop("pending_notes", None)
        self.meta.pop("request_ends", None)
        self.meta.pop("compaction_usage", None)
        self.meta.pop("idle_warming", None)
        self.meta["last_cache_warm_at"] = 0.0
        if cut == 0:
            self.meta["last_context_tokens"] = 0
            self.context_est = None
            self.meta.pop("context_prefix_len", None)
            self.meta.pop("context_prefix_item", None)
            self.meta["context_injected"] = False
            self.meta["plan_mode_announced"] = False
        else:
            raw_ctx_item = self.meta.get("context_prefix_item")
            ctx_item = (
                raw_ctx_item if isinstance(raw_ctx_item, int) and not isinstance(raw_ctx_item, bool) and raw_ctx_item >= 0
                else 0
            )
            if ctx_item >= cut:
                self.meta.pop("context_prefix_len", None)
                self.meta.pop("context_prefix_item", None)
                self.meta["context_injected"] = False
            est = _compaction.context_tokens(self)
            self.context_est = est
            self.meta["last_context_tokens"] = est
            self.meta["plan_mode_announced"] = self.plan_mode_announced_in(self.items)

    def load_state(self, *, recover: bool = True) -> bool:
        """Resume after a restart. Returns True when a previous state existed.

        The transcript is the conversation, so a missing meta.json (a crash before its first save, a lost file) still
        resumes from it instead of starting over and replacing it. Pass `recover=False` while another live process
        holds the session lock so in-flight crash-recovery files are never modified."""
        meta = read_json(self.state_dir / "meta.json", None)
        if not isinstance(meta, dict):
            meta = {}
        p = self.h / "transcript.json"
        good = self.state_dir / "transcript.last_good.json"
        good_raw = good.read_bytes() if good.is_file() else b""
        items: list[dict[str, Any]] | None = None
        loaded_sha = ""
        loaded_bytes = 0
        from_last_good = False
        if p.exists():
            raw = p.read_bytes()
            raw_sha = sha(raw)
            saved_sha = str(meta.get("transcript_sha") or "")
            # An edit made while stopped leaves meta["transcript_sha"] behind; load last_good so the edit stays
            # provisional until the API accepts it, unless transcript.json already matches last_good.
            edited_offline = bool(saved_sha and raw_sha != saved_sha and (not good_raw or raw_sha != sha(good_raw)))
            if edited_offline and good_raw:
                try:
                    items = _parse_transcript_items(good_raw)
                    loaded_bytes = len(good_raw)
                    loaded_sha = saved_sha
                    from_last_good = True
                except Exception:  # noqa: BLE001
                    items = None
            if items is None:
                try:
                    items = _parse_transcript_items(raw)
                    loaded_sha = saved_sha if edited_offline else raw_sha
                    loaded_bytes = len(raw)
                except Exception:  # noqa: BLE001
                    try:
                        if not good_raw:
                            raise ValueError("missing last_good")
                        items = _parse_transcript_items(good_raw)
                        loaded_bytes = len(good_raw)
                        from_last_good = True
                    except Exception:  # noqa: BLE001
                        if meta:
                            items = []
                            loaded_bytes = 0
                            from_last_good = True
                        else:
                            raise ValueError(f"{p} and {good} are not a readable transcript") from None
        elif good_raw:
            try:
                items = _parse_transcript_items(good_raw)
                loaded_bytes = len(good_raw)
                loaded_sha = sha(good_raw)
                from_last_good = True
                if recover:
                    with contextlib.suppress(OSError):
                        _osutil.atomic_write_bytes(p, good_raw)
            except Exception:  # noqa: BLE001
                if meta:
                    items = []
                    loaded_bytes = 0
                    from_last_good = True
                else:
                    raise ValueError(f"{good} is not a readable transcript") from None
        self._adopted_inflight = False
        inflight_path = self.state_dir / "inflight.json"
        if recover and inflight_path.is_file():
            inflight_data = read_json(inflight_path, None)
            adopted = False
            if isinstance(inflight_data, dict):
                pending_items = inflight_data.get("items")
                base_sha = str(inflight_data.get("base_sha") or "")
                if (isinstance(pending_items, list) and pending_items
                        and all(isinstance(it, dict) for it in pending_items)
                        and (not base_sha or base_sha == loaded_sha)):
                    items = list(items or []) + pending_items
                    adopted = True
            if adopted:
                # Keep inflight.json on disk until repair_tool_pairs()/save_transcript() durably commits
                # recovered items to transcript.json (idempotent WAL across repeated startup crashes).
                self._adopted_inflight = True
            else:
                with contextlib.suppress(OSError):
                    inflight_path.unlink(missing_ok=True)
        if not meta and not items:
            return False
        if meta:
            for transient in ("idle_warming", "compaction_usage", "context_prefix_len",
                              "context_prefix_item", "context_injected", "pending_notes",
                              "compaction_pending", "cache_change_pending", "request_ends"):
                if transient not in meta:
                    self.meta.pop(transient, None)
            self.meta.update(meta)
            migrated = backfill_reported_input_tokens(self.meta, journal_path=self.log_dir / "journal.jsonl")
            self.edited_pending = bool(self.meta.get("transcript_edit_pending"))
            self._compaction_pending = bool(self.edited_pending and self.meta.get("compaction_pending"))
            base_len = self.meta.get("transcript_edit_base_len")
            self.edited_base_len = (
                base_len if self.edited_pending and isinstance(base_len, int) and not isinstance(base_len, bool)
                and base_len >= 0 else None
            )
            raw_notes = self.meta.get("pending_notes")
            self.notes = [n for n in raw_notes if isinstance(n, str) and n] if isinstance(raw_notes, list) else []
            raw_ends = self.meta.get("request_ends")
            self.request_ends = (
                [int(n) for n in raw_ends if isinstance(n, int) and not isinstance(n, bool) and n > 0][-32:]
                if isinstance(raw_ends, list) else []
            )
            if recover and migrated:
                with contextlib.suppress(OSError):
                    self.save_meta()
        if items is not None:
            self.items = items
            self.transcript_sha = loaded_sha
            self.saved_bytes = loaded_bytes
            self.saved_len = len(items)
            if not items:
                self.request_ends = []
            if from_last_good:
                self.edited_base_len = None
        return True

    # ---- model ------------------------------------------------------------------------------------------------------ #
    def credentials(self, force_refresh: bool = False) -> tuple[str | None, str]:
        """The secret for the next call and which credential it is: "chatgpt", "google", "api_key" or "none"."""
        if self.provider.name == _providers.COPILOT:
            return None, "copilot"
        mode = str(self.cfg.get("auth") or "auto")
        if mode == "google":
            return _auth.google_token(force_refresh), "google"
        if plan_signs(self.cfg):
            return _auth.Store().access_token(force_refresh), "chatgpt"
        if mode in ("auto", "api_key"):
            key = _providers.api_key(_providers.key_env(self.cfg, self.provider))
            if key:
                return key, "api_key"
        return None, "none"

    def _retry_limit(self, key: str) -> int:
        value = self.cfg.get(key)
        default = DEFAULT_CONFIG[key]
        return min(100, max(0, int(default if value is None else value)))

    def _backoff(self, wait: float, reason: str, attempt: int, status: int | None = None, detail: str = "",
                 *, layer: str = "stream", max_retries: int | None = None) -> bool:
        # An explicitly configured legacy budget remains an additional cap on waits, not a request deadline.
        budget = self.cfg.get("retry_budget_s")
        if budget is not None and self._retry_waited + wait > float(budget):
            return False
        self.log(f"model call failed ({reason}); retrying in {wait:g}s ({layer} retry {attempt + 1})")
        self.observe("retry", reason=reason, status=status, wait_s=wait, attempt=attempt + 1,
                     detail=detail[:2000], layer=layer, max_retries=max_retries,
                     retry_at=time.time() + wait, waiting_for_network=layer == "connection")
        self._sleep(wait)
        self._retry_waited += wait
        if status == 429 or (status is not None and status >= 500):
            self.meta["throttle_waits"] += 1
            self.meta["throttle_wait_s"] += wait
        return True

    def fallback_http(self, detail: str) -> None:
        self._ws_off = True
        message = "Falling back from WebSockets to HTTPS transport."
        self.log(f"{message} {detail}")
        self.observe("transport_fallback", message=message, detail=detail[:2000])

    def _flash_eligible(self) -> bool:
        # Responses-specific overrides must not be forwarded to a different API schema.
        src = self._summary_request or self
        cfg = src.cfg
        return (self.provider.name == _providers.RESPONSES and _fast_flash(cfg)
                and not cfg.get("request_extra")
                and not cfg.get("service_tier") and not cfg.get("accounts")
                and cfg.get("mid_turn_steering") not in (True, "on"))

    def flash_chat_request(self) -> Any:
        """Isolate a non-thinking Flash request while retaining the Responses transcript and abort handles."""
        src = self._summary_request or self
        if not self._flash_eligible() or (not self._flash_retry and src.cfg["reasoning_effort"] == "low"):
            return None
        request = _compaction.SummaryRequest(self)
        request.cfg = {**src.cfg, "provider": _providers.CHAT, "reasoning_effort": "none", "send_reasoning": False}
        request.prompt = src.prompt
        request.tools = list(src.tools)
        request.request_ends = list(getattr(src, "request_ends", ()))
        request._cache_fork = bool(getattr(src, "_cache_fork", True))
        request._disable_cache_control = bool(getattr(src, "_disable_cache_control", False))
        if src.cfg.get("parallel_tool_calls") is False:
            request.cfg["request_extra"] = {"parallel_tool_calls": False}
        request.items = _providers.responses_to_chat(src.items)
        return request

    def _send_once(self, token: str | None, kind: str) -> dict[str, Any]:
        t1 = now()
        self._req, self._summary = None, ""
        self._saw_reasoning_summary = False
        self._pending_summaries = []
        self._response_started = False
        direct = self.flash_chat_request() if kind == "api_key" else None
        self._reasoning_left = (FLASH_REASONING_CHARS if kind == "api_key" and not direct
                                and self._flash_eligible() and self._retry_limit("stream_max_retries") else None)
        self._last_transport = "http"
        try:
            if direct:
                # The Responses gateway can ignore effort=none and the output cap. The
                # same model's Chat endpoint accepts the native thinking.type toggle.
                out = _providers.Chat().send(direct, token, kind)
                out["output"] = _providers.chat_to_responses([out["output"]])
            else:
                out = self.provider.send(self._summary_request or self, token, kind)
        except BaseException as exc:
            self._outcome(False, latency_s=round(now() - t1, 3), error_type=type(exc).__name__,
                          status=getattr(exc, "status", None), code=getattr(exc, "code", None),
                          error=str(getattr(exc, "body", None) or exc))
            raise
        out["_latency_s"] = now() - t1
        self._outcome(True, latency_s=round(out["_latency_s"], 3), status=out.get("status"),
                      output=out.get("output"), usage=out.get("usage"),
                      **{k: out[k] for k in ("incomplete_details", "refusal", "stop_reason", "missing_done")
                         if out.get(k)})
        for summary in self._pending_summaries:
            self.journal("reasoning", text=summary)
        self._pending_summaries = []
        return out

    def _send_request(self, token: str | None, kind: str, *, allow_retries: bool = True) -> dict[str, Any]:
        self._request_retries_exhausted = False
        limit = self._retry_limit("request_max_retries") if allow_retries else 0
        for attempt in range(limit + 1):
            self._check_cancel()
            try:
                return self._send_once(token, kind)
            except _providers.HTTPStatusError as exc:
                err = ModelError(exc.status, exc.body)
                # Some servers (Apple's `fm serve`) report an overflow as a 5xx; resending cannot make it fit.
                if exc.status < 500 or err.code in NON_RETRYABLE_CODES or _compaction.overflow(err) or attempt == limit:
                    raise
                wait = exc.retry_after if exc.retry_after is not None else retry_delay(attempt)
                if not self._backoff(wait, f"HTTP {exc.status}", attempt, exc.status, error_detail(exc.body),
                                     layer="request", max_retries=limit):
                    raise self._gave_up(err) from None
            except NETWORK_ERRORS as exc:
                self._check_cancel()
                if not network_error(exc):
                    raise
                cause = getattr(exc, "reason", exc)
                if isinstance(cause, ssl.SSLCertVerificationError):
                    raise ModelError(0, _connection_problem(exc)) from None
                if self._response_started:
                    raise StreamInterrupted(_connection_problem(exc)) from None
                local = refused_here(exc, self.cfg.get("api_base"))
                if local and attempt >= LOCAL_REFUSED_TRIES - 1:
                    raise self._gave_up(exc, local=True) from None
                # Route true local/DNS outages straight to the connection-recovery layer without burning fast retries.
                if (not local and network_offline_error(exc)
                        and (bool(self.cfg.get("unbounded_connection_retries", False))
                             or self._retry_limit("connection_max_retries") > 0)):
                    raise
                if attempt == limit:
                    if limit > 0:
                        self._request_retries_exhausted = True
                    raise
                problem = _connection_problem(exc)
                if not self._backoff(retry_delay(attempt), problem, attempt, detail=problem,
                                     layer="request", max_retries=min(limit, 2) if local else limit):
                    raise self._gave_up(exc) from None
        raise AssertionError("request retry loop exhausted")

    def _gave_up(self, last: Exception | None, local: bool = False) -> ModelError:
        waited = f"after retrying for {self._retry_waited:.0f}s"
        if isinstance(last, ModelError):
            err = ModelError(last.status, last.body)
        elif local:
            from urllib.parse import urlparse
            where = urlparse(str(self.cfg.get("api_base") or ""))
            err = ModelError(0, f"nothing is listening at {where.netloc or where.path} (the connection was refused). "
                                "That address is on this machine: start the server there (a gateway such as LiteLLM, "
                                "or Ollama), or point api_base at the right port. Not retried for longer, because "
                                "waiting does not start a server")
        else:
            err = ModelError(0, _connection_problem(last))
        err.retried_s = self._retry_waited
        self.log(f"model call failed {waited}: {err}")
        return err

    def umivo_quota_message(self, exc: ModelError) -> str | None:
        """Clean Russian quota-exhaustion message when Umivo Gateway returns HTTP 429 quota exceeded."""
        if exc.status != 429:
            return None
        from urllib.parse import urlparse
        host = urlparse(str(self.cfg.get("api_base") or "")).hostname or ""
        detail = error_detail(exc.body)
        quota = UMIVO_QUOTA_TEXT.match(detail)
        known_code = exc.code in UMIVO_QUOTA_CODES
        # Native gateway envelopes may omit the application code. Do not rewrite ordinary upstream 429s.
        if known_code or (quota and _auth.is_umivo_host(host)):
            headline = f"{quota[1]} лимит {quota[2]} исчерпан." if quota else "Лимит Umivo исчерпан."
            return f"{headline} Попробуйте снова, когда лимит обновится."
        return None

    def failure_text(self, exc: ModelError) -> str:
        """A failed model call in words the person can act on: who answered, what it means, the service's own
        message, and what to do; the raw body stays in the call trace."""
        from urllib.parse import urlparse
        if exc.code == "repetition_loop":
            return "Генерация остановлена из-за зацикливания модели. Запрос не будет повторён автоматически."
        umivo_quota = self.umivo_quota_message(exc)
        if umivo_quota is not None:
            return umivo_quota
        host = urlparse(str(self.cfg.get("api_base") or "")).hostname or "the service"
        detail = error_detail(exc.body) if exc.status else exc.body
        # a sentence ends with a full stop, unless it ends with a link, which the stop would break when clicked
        detail = detail if detail.endswith((".", "!", "?")) or re.search(r"https?://\S+$", detail) else detail + "."
        chatgpt = self.meta.get("auth") == "chatgpt"
        env = _providers.key_env(self.cfg, self.provider)
        retried = f", still after retrying for {exc.retried_s:.0f}s" if exc.retried_s else ""
        status = exc.status
        if status == 0:
            return f"No answer from {host}{retried}: {detail}"
        if exc.code == "cyber_policy":
            return f"{host} declined the request under its safety policy: {detail}"
        if status == 401 and self.provider.name == _providers.COPILOT:
            return "GitHub Copilot sign-in was not accepted. Run `umivo login copilot` to sign in again."
        if status == 401:
            if not chatgpt and not env:
                # nothing was sent to refuse: the provider's own key stays with the provider's own address
                return (f"{host} asked for an API key and none was sent (HTTP 401): {detail} Name the variable that "
                        'holds the key for this address with --api-key-env (or "api_key_env" in config.json).')
            fix = (f"Run {self.login_hint} to sign in again." if chatgpt else
                   f"Check the key in ${env}, or save a new one with {self.login_hint}.")
            return f"{host} did not accept the {'ChatGPT sign-in' if chatgpt else 'API key'} (HTTP 401): {detail} {fix}"
        if status == 402 or exc.code == "insufficient_quota":
            return f"{host} says the account has no credit or quota left (HTTP {status}): {detail}"
        if status == 403:
            return f"{host} refused the request (HTTP 403): {detail}"
        if status == 404:
            return (f"{host} does not know the model {self.cfg.get('model')!s} or the address (HTTP 404): {detail} "
                    "Pick another model with /model, or check api_base.")
        if status == 413:
            return f"The request is too large for {host} (HTTP 413): {detail}"
        if status == 429:
            return f"{host} is limiting requests from this account (HTTP 429){retried}: {detail}"
        if status >= 500:
            return f"{host} is failing (HTTP {status}){retried}: {detail}"
        if status == 200:
            return f"{host} sent a reply that could not be read{retried}: {detail}"
        return f"{host} answered HTTP {status}: {detail}"

    def call_model(self) -> dict[str, Any]:
        force_refresh = refreshed = False
        unreadable = retries = connection_retries = 0
        limit = self._retry_limit("stream_max_retries")
        conn_limit = self._retry_limit("connection_max_retries")
        unbounded_conn = bool(self.cfg.get("unbounded_connection_retries", False))
        self._retry_waited = 0.0
        self._request_retries_exhausted = False
        last: Exception | None = None
        direct_retry = False
        retry_as_json = False
        while True:
            self._check_cancel()
            retry_after, status, detail = None, None, ""
            try:
                token, kind = self.credentials(force_refresh)
            except _auth.NeedLogin:
                raise
            except _auth.AuthError as exc:
                self._check_cancel()
                if retries >= limit or not self._backoff(retry_delay(retries), f"sign-in refresh: {exc}", retries,
                                                         max_retries=limit):
                    raise self._gave_up(exc) from None
                retries += 1
                continue
            force_refresh = False
            self.meta["auth"] = kind
            attempt_started = time.monotonic()
            try:
                self._flash_retry = direct_retry
                self._retry_as_json = retry_as_json
                retry_as_json = False
                try:
                    return self._send_request(token, kind, allow_retries=(retries == 0 and connection_retries == 0))
                finally:
                    self._flash_retry = False
                    self._retry_as_json = False
            except _ReasoningLimit as exc:
                self._check_cancel()
                if direct_retry or retries >= limit:
                    raise ModelError(200, str(exc)) from None
                self.journal("reasoning_limit", limit_chars=FLASH_REASONING_CHARS)
                if not self._backoff(0, str(exc), 0, layer="reasoning", max_retries=1):
                    raise ModelError(200, str(exc)) from None
                direct_retry = True
                retries += 1
                continue
            except json.JSONDecodeError as exc:
                self._check_cancel()
                unreadable += 1
                last = ModelError(200, f"the API returned a response that could not be parsed ({exc})")
                if unreadable > 1:
                    raise last from None
                reason, status = "the response could not be read", 200
            except _providers.HTTPStatusError as exc:
                self._check_cancel()
                last = ModelError(exc.status, exc.body)
                if exc.status == 401 and kind in ("chatgpt", "google") and not refreshed:
                    refreshed = force_refresh = True
                    continue
                if last.code in NON_RETRYABLE_CODES:
                    raise last from None
                # HTTP 5xx has already used its request retries. Only server advice permits another batch.
                rate_limit = last.code in ("rate_limit_exceeded", "rate_limit_error")
                if not (exc.status in (408, 409) or (exc.status == 429 and rate_limit)
                        or (exc.status == 429 or exc.status >= 500) and exc.retry_after is not None):
                    raise self._gave_up(last) from None
                retry_after, status = exc.retry_after, exc.status
                reason, detail = f"HTTP {status}", error_detail(exc.body)
            except StreamFailure as exc:
                self._check_cancel()
                last = ModelError(429 if exc.code == USAGE_LIMIT_CODE else 200, exc.body)
                if (exc.code in NON_RETRYABLE_CODES or image_input_error(exc.body) or _compaction.overflow(last)
                        or (self.edited_pending and last.rejects_transcript_edit())):
                    raise last from None
                # A gateway timeout after minutes of generation must not replay
                # the same expensive request through the entire retry budget.
                if (exc.code == "service_unavailable" and kind == "api_key" and self._flash_eligible()
                        and time.monotonic() - attempt_started >= FLASH_SLOW_FAILURE_S):
                    src_cfg = (self._summary_request or self).cfg
                    if direct_retry or src_cfg["reasoning_effort"] != "low":
                        raise last from None
                    direct_retry = True
                retry_after = exc.retry_after
                if exc.code in ("server_overloaded", "policy_capacity_unavailable") and retry_after is None:
                    raise last from None
                status, reason, detail = last.status, f"the stream failed ({exc.code})", error_detail(exc.body)
                retry_as_json = retries == 0 and exc.code == "empty_response"
            except StreamInterrupted as exc:
                self._check_cancel()
                retry_as_json = retries == 0
                last, reason = exc, _connection_problem(exc)
                detail = str(exc)
            except Cancelled:
                raise
            except NETWORK_ERRORS as exc:
                self._check_cancel()
                last, reason = exc, _connection_problem(exc)
                detail = reason
                if refused_here(exc, self.cfg.get("api_base")):
                    raise self._gave_up(exc, local=True) from None
                if not network_error(exc):
                    raise
                # True local/DNS outages wait on a dedicated (bounded by default) schedule;
                # provider TCP resets/timeouts stay strictly bounded and never multiply request × stream retries.
                if network_offline_error(exc) and (unbounded_conn or conn_limit > 0):
                    if not unbounded_conn and connection_retries >= conn_limit:
                        break
                    wait = min(CONNECTION_RETRY_DELAY_S * 2 ** min(connection_retries, 4), 60.0)
                    max_r = None if unbounded_conn else conn_limit
                    if not self._backoff(wait, reason, connection_retries, detail=reason,
                                         layer="connection", max_retries=max_r):
                        break
                    connection_retries += 1
                    continue
                if self._request_retries_exhausted:
                    break
            except Exception:
                self._check_cancel()
                raise
            self._check_cancel()
            if retries >= limit:
                if getattr(self, "_last_transport", None) == "websocket" and not getattr(self, "_ws_off", False):
                    if retry_after is not None:
                        if not self._backoff(retry_after, reason, retries, status, detail, max_retries=limit):
                            break
                    self.fallback_http(detail or reason)
                    retries = 0
                    continue
                break
            wait = retry_after if retry_after is not None else retry_delay(retries)
            if not self._backoff(wait, reason, retries, status, detail, max_retries=limit):
                break
            retries += 1
        raise self._gave_up(last)

    def sending(self, body: dict[str, Any], key: str, cache_points: list[int] | None = None,
                cache_control: dict[str, Any] | None = None) -> None:
        """Called by the provider with the request exactly as it is about to go out; `key` names its item list, and
        `cache_points` the items sent with a prompt-cache breakpoint on their last block (Claude)."""
        self._last_request_sent_at = now()
        self._pending_prefix_fp = None
        if not self._compacting and self._summary_request is None:
            route_ctx = {
                "api_base": str(self.cfg.get("api_base") or "").rstrip("/"),
                "provider": getattr(self.provider, "name", None) or self.cfg.get("provider"),
                "connection_id": self.cfg.get("connection_id"),
                "session_id": self.meta.get("session_id"),
            }
            fp = prefix_fingerprint(body, key, route_context=route_ctx)
            chk = compare_prefix_fingerprints(self._last_prefix_fp, fp)
            if self.meta.get("cache_change_pending"):
                chk["origin"] = self.meta["cache_change_pending"]
            self._pending_prefix_fp = fp
            self._last_prefix_check = chk
            if chk["status"] not in ("first", "stable"):
                breaks = self.meta.get("prefix_breaks")
                if not isinstance(breaks, dict):
                    breaks = {}
                    self.meta["prefix_breaks"] = breaks
                st = str(chk["status"])
                breaks[st] = _meta_int(breaks, st) + 1
        self._req = self.trace.request(body, key, self.meta["turn"], cache_points, cache_control)

    def _outcome(self, ok: bool, **fields: Any) -> None:
        # Retrying a failed change of prefix does not make it a stable prefix.
        if ok and self._pending_prefix_fp is not None:
            self._last_prefix_fp = self._pending_prefix_fp
        self._pending_prefix_fp = None
        if self._req is not None:
            self.trace.response(self._req, ok, **fields)

    def account(self, resp: dict[str, Any]) -> None:
        u = resp.get("usage") or {}
        inp = int(u.get("input_tokens") or 0)
        cached_reported = _providers.cache_read_tokens(u)
        cached = cached_reported or 0
        written_reported = _providers.cache_write_tokens(u)
        written = written_reported or 0
        out = int(u.get("output_tokens") or 0)
        reasoning = int(((u.get("output_tokens_details") or {}).get("reasoning_tokens")) or 0)
        priced = str(self.cfg.get("model"))
        m = self.meta
        # Sanitize corrupted counters and backfill legacy reported denominators BEFORE mutating state for this call.
        backfill_reported_input_tokens(m, journal_path=self.log_dir / "journal.jsonl")
        cache_status = classify_cache_status(cached_reported)
        token_usage_incomplete = u.get("input_tokens") is None or u.get("output_tokens") is None
        cache_reads_incomplete = cached_reported is None
        if cache_reads_incomplete:
            m["cache_reads_incomplete"] = True
        if token_usage_incomplete or cache_reads_incomplete:
            # The session total is permanently incomplete if any provider omits token or cache-read counters.
            m["usage_incomplete"] = True
        reported_cost = u.get("cost_usd")
        computed = compute_request_cost(self.cfg, inp, cached, written, out)
        if computed is not None:
            cost = computed
            has_cost = True
        elif isinstance(reported_cost, (int, float)):
            cost = float(reported_cost)
            has_cost = True
        else:
            cost = 0.0
            has_cost = False
            m["cost_known"] = False
        prev_warm_at = float(m.get("last_cache_warm_at") or 0.0)
        prev_ctx = int(m.get("last_context_tokens") or 0)
        call_at = now()
        req_sent_at = self._last_request_sent_at
        self._last_request_sent_at = None
        if req_sent_at is None:
            req_sent_at = max(0.0, call_at - max(0.0, float(resp.get("_latency_s") or 0.0)))
        idle_gap_s = max(0.0, req_sent_at - prev_warm_at) if prev_warm_at > 0.0 else 0.0
        m["model_calls"] += 1
        m["cache_stats_version"] = CACHE_STATS_VERSION
        m["input_tokens"] += inp
        m["cached_tokens"] += cached
        m["cache_write_tokens"] = m.get("cache_write_tokens", 0) + written
        m["last_cache_status"] = cache_status
        if cache_status == "hit":
            m["cache_hits"] = int(m.get("cache_hits") or 0) + 1
            m["cache_reported_input_tokens"] = int(m.get("cache_reported_input_tokens") or 0) + inp
            m["warm_cache_misses"] = 0
        elif cache_status == "miss":
            m["cache_misses"] = int(m.get("cache_misses") or 0) + 1
            m["cache_reported_input_tokens"] = int(m.get("cache_reported_input_tokens") or 0) + inp
            if written > 0:
                m["warm_cache_misses"] = 0
            elif (
                prev_warm_at > 0.0
                and 0.0 <= idle_gap_s < _keepalive.effective_ttl_s(self.cfg, prev_ctx)[0]
                and prev_ctx >= 1000
            ):
                m["warm_cache_misses"] = int(m.get("warm_cache_misses") or 0) + 1
            else:
                # Cold first turn, expired TTL gap, or sub-threshold prior prompt: this call just warmed a fresh prefix.
                m["warm_cache_misses"] = 0
        else:
            m["cache_unreported"] = int(m.get("cache_unreported") or 0) + 1
        m["output_tokens"] += out
        m["reasoning_tokens"] += reasoning
        m["cost_usd"] = round(m["cost_usd"] + cost, 6)
        m["last_context_tokens"] = inp
        if not self._compacting:
            m["last_output_tokens"] = out
        m["last_cache_warm_at"] = call_at
        repeatable = min(prev_ctx, inp)
        if (
            not self._compacting
            and prev_warm_at > 0.0
            and repeatable >= 1000
            and cache_status in ("hit", "miss")
            and not written and not token_usage_incomplete and 0 <= cached <= inp
            and (self._last_prefix_check or {}).get("status") == "stable"
        ):
            if cache_status == "miss":
                _keepalive.record_cache_observation(
                    self.cfg, gap_s=idle_gap_s, hit=False, context_tokens=prev_ctx,
                )
            elif cached >= repeatable * _keepalive.SUBSTANTIAL_HIT_RATIO:
                # Only substantial prefix retention (>=80% of repeatable prefix) counts as proof that the cache survived.
                _keepalive.record_cache_observation(
                    self.cfg, gap_s=idle_gap_s, hit=True, context_tokens=prev_ctx,
                )
        # A real model call, not a reconnect / tab change, opens a new idle budget.
        m.pop("idle_warming", None)
        self.context_est = None
        m["model_latency_s"] = round(m["model_latency_s"] + float(resp.get("_latency_s") or 0), 1)
        self.journal("model_call", request=self._req, model=resp.get("model"), request_model=priced,
                     **({"connection_id": self.cfg["connection_id"]} if self.cfg.get("connection_id") else {}),
                     **({"provider": self.provider.name} if self.provider else {}),
                     **({"purpose": "compaction"} if self._compacting else {}),
                     **({"prefix_check": self._last_prefix_check} if not self._compacting and self._last_prefix_check else {}),
                     **({"usage_incomplete": True} if token_usage_incomplete else {}),
                     status=resp.get("status"), input_tokens=inp, cached_tokens=cached,
                     cache_status=cache_status,
                     cache_reads_reported=cached_reported is not None,
                     cache_writes_reported=written_reported is not None,
                     cache_write_tokens=written,
                     output_tokens=out, reasoning_tokens=reasoning, cost_usd=round(cost, 6) if has_cost else None,
                     latency_s=round(float(resp.get("_latency_s") or 0), 1), incomplete=resp.get("incomplete_details"))

    def compaction_event(self, kind: str, **fields: Any) -> None:
        self.journal(kind, **fields)
        self.observe(kind, **fields)

    def _compaction_modified_files(self, limit: int = 40) -> list[str]:
        """Collect deterministic read-only workspace file changes (from git status and/or snapshot commits).
        Never writes, never locks, and never fails compaction."""
        if self.remote is not None:
            return []
        raw_wd = self.cfg.get("workdir")
        if not raw_wd:
            return []
        workdir = Path(str(raw_wd))
        if not workdir.is_dir():
            return []
        found: dict[str, str] = {}
        git_env = _shellenv.clean_bundle_env({k: v for k, v in os.environ.items() if not k.startswith("GIT_")})
        # 1. Read-only diff across already-committed session snapshots (works even in non-git folders).
        snaps_index = self.h / "snapshots.json"
        if snaps_index.is_file():
            try:
                entries = json.loads(snaps_index.read_text(encoding="utf-8"))
                if isinstance(entries, list) and entries:
                    first_commit = next((e.get("commit") for e in entries
                                         if isinstance(e, dict) and isinstance(e.get("commit"), str)), None)
                    last_end = next((e.get("end") for e in reversed(entries)
                                     if isinstance(e, dict) and isinstance(e.get("end"), str)), None)
                    if first_commit and last_end and first_commit != last_end:
                        own_git = self.h / "snapshots.git"
                        if (own_git / "HEAD").is_file():
                            snap_git = own_git
                        else:
                            key = hashlib.sha256(str(workdir.resolve()).encode("utf-8")).hexdigest()[:16]
                            snap_git = _auth.home() / "snapshots" / f"{workdir.resolve().name or 'root'}-{key}"
                        if (snap_git / "HEAD").is_file():
                            out = subprocess.run(
                                ["git", "-c", "core.fsmonitor=false", "-c", "core.quotePath=false",
                                 f"--git-dir={snap_git}", "diff", "--name-status", "--no-renames", "-z",
                                 first_commit, last_end],
                                capture_output=True, encoding="utf-8", errors="replace", timeout=1.5,
                                env=git_env, **_osutil.no_console_kwargs(),
                            )
                            if out.returncode == 0 and out.stdout:
                                parts = [p for p in out.stdout.split("\0") if p]
                                for i in range(0, len(parts) - 1, 2):
                                    found[parts[i + 1]] = parts[i]
            except Exception:  # noqa: BLE001
                pass
        # 2. Read-only git status for live working-tree changes in git repositories.
        if (workdir / ".git").exists():
            try:
                out = subprocess.run(
                    ["git", "-c", "core.fsmonitor=false", "-c", "core.quotePath=false",
                     "status", "--porcelain", "-uall"],
                    cwd=workdir, capture_output=True, encoding="utf-8", errors="replace", timeout=1.5,
                    env=git_env, **_osutil.no_console_kwargs(),
                )
                if out.returncode == 0 and out.stdout:
                    for line in out.stdout.splitlines():
                        if len(line) < 4:
                            continue
                        status = line[:2].strip() or "M"
                        if status == "??":
                            status = "A"
                        path_str = line[3:].strip()
                        if " -> " in path_str:
                            path_str = path_str.split(" -> ", 1)[1].strip()
                        if path_str:
                            found[path_str] = status
            except Exception:  # noqa: BLE001
                pass
        if not found:
            return []
        ordered = [f"{status} {path}" for path, status in sorted(found.items())]
        if len(ordered) > limit:
            extra = len(ordered) - limit
            return ordered[:limit] + [f"... (+{extra} more)"]
        return ordered

    def _prefix_cache_active(self) -> bool:
        """Whether this session's endpoint/config benefits from prompt prefix caching.

        Defaults to True (conservative: protect the cache) unless caching is explicitly disabled or
        the endpoint has returned zero cached/cache-write tokens across >=2 real model calls."""
        prov_name = getattr(self.provider, "name", "")
        if self.cfg.get("prompt_cache_key", True) is False and prov_name != _providers.ANTHROPIC:
            return False
        calls = int(self.meta.get("model_calls") or 0)
        if calls >= 2:
            cached = int(self.meta.get("cached_tokens") or 0)
            written = int(self.meta.get("cache_write_tokens") or 0)
            if cached == 0 and written == 0:
                misses = int(self.meta.get("cache_misses") or 0)
                unrep = int(self.meta.get("cache_unreported") or 0)
                warm_misses = self.meta.get("warm_cache_misses")
                # Only treat caching as inactive on consecutive warm-prefix misses (never on cold starts,
                # post-idle TTL expirations, sub-threshold prompts, or unreported cache counters).
                if isinstance(warm_misses, int) and not isinstance(warm_misses, bool):
                    if warm_misses >= 2:
                        return False
                elif misses >= 2:
                    return False
                if misses == 0 and unrep == 0 and not self.meta.get("cache_reads_incomplete") and not self.meta.get("usage_incomplete"):
                    return False
        return True

    def mask_old_observations(self) -> bool:
        """Cache-safe batch observation masking aligned with *Context Has a Price* (arXiv:2611.22238).

        Under a 10x–50x prefix cache discount, mutating earlier tool outputs while the KV cache is warm
        increases total cost by 38%–116% (cache-write rebuild + behavioral re-reads). Therefore:
        1. Never mutates earlier items when strict-prefix models (GPT-6.2/6.3) have any encrypted reasoning;
        2. When the prompt cache TTL (+grace) has already expired (`cache_expired`), masking is free as long
           as the session is large enough (`>= OBS_MASK_MIN_CONTEXT_TOKENS`) that pruning won't trigger
           wasteful re-reads on a tiny context;
        3. When prefix caching is genuinely inactive (`not cache_active`, e.g. local uncached LLM or
           `prompt_cache_key: false`), masking saves 19%–36% and activates under pressure (`>= 70%` limit);
        4. While prefix caching IS active and WARM:
           - With rolling Cache-Safe Fork compaction enabled, NEVER bust the hot cache — ride cheap cached
             reads straight to `compact_context()`, which summarizes from the hot prefix in one fork;
           - With rolling compaction disabled, only act as an imminent-overflow cliff guard (`>= 92%` of
             window limit) and only when reclaiming >= 50% of the active context (`min_reclaim >= 2 * before`).
        """
        if not self.cfg.get("observation_masking", False) or not self.items:
            return False
        opts = _compaction.settings(self.cfg)
        limit = _compaction.threshold(self.cfg, opts if opts["enabled"] else {**opts, "threshold_tokens": None})
        before = _compaction.context_tokens(self)
        strict = self._uses_strict_prefix_binding(self.cfg)
        if strict and any(
            isinstance(it, dict) and it.get("type") == "reasoning" and it.get("encrypted_content")
            for it in self.items
        ):
            return False

        cache_active = self._prefix_cache_active()
        warm_at = float(self.meta.get("last_cache_warm_at") or 0.0)
        expiry_s = _keepalive.cache_expiry_threshold_s(self.cfg, _meta_int(self.meta, "last_context_tokens"))
        cache_expired = warm_at > 0.0 and (now() - warm_at) >= expiry_s

        reason: str | None = None
        min_reclaim = _compaction.OBS_MASK_MIN_RECLAIM_CHARS
        if cache_expired:
            if before < _compaction.OBS_MASK_MIN_CONTEXT_TOKENS:
                return False
            reason = "cache_expired"
        elif not cache_active:
            if (limit is not None and before >= int(limit * 0.70)) or (
                limit is None and before >= _compaction.OBS_MASK_MIN_CONTEXT_TOKENS * 2
            ):
                reason = "uncached_pressure"
        elif not opts["enabled"] and limit is not None and before >= int(limit * 0.92):
            # Hot cache with compaction disabled: last-resort cliff guard only when reclaiming >= 50% of context.
            reason = "context_cliff"
            min_reclaim = max(min_reclaim, before * 2)
        if reason is None:
            return False

        turn = int(self.meta.get("turn") or 0)

        def _resolve_path(call_id: str | None, idx: int, raw_text: str) -> str | None:
            if self.remote is not None:
                if call_id and call_id in self._remote_uploaded_outputs:
                    return self._remote_uploaded_outputs[call_id]
                local_src: Path | None = None
                if call_id and call_id in self._output_paths:
                    cand = Path(self._output_paths[call_id])
                    if cand.is_file():
                        local_src = cand
                if local_src is None:
                    dest = self.out_dir / f"obs-t{turn:04d}-i{idx:04d}.txt"
                    try:
                        _osutil.atomic_write_bytes(dest, raw_text.encode("utf-8", "backslashreplace"))
                        local_src = dest
                    except OSError:
                        return None
                try:
                    src_size = local_src.stat().st_size
                    _remote.upload_file(
                        self.remote["host"],
                        f".cache/umivo/sessions/{self.h.name}/outputs/{local_src.name}",
                        local_src,
                        src_size,
                    )
                except Exception as exc:  # noqa: BLE001
                    self.log(f"uploading observation spillover failed ({exc})")
                    return None
                remote_ref = f"{self.remote_session()}/outputs/{local_src.name}"
                if call_id:
                    self._remote_uploaded_outputs[call_id] = remote_ref
                return remote_ref
            if call_id and call_id in self._output_paths:
                known = self._output_paths[call_id]
                if Path(known).is_file():
                    return known
            dest = self.out_dir / f"obs-t{turn:04d}-i{idx:04d}.txt"
            try:
                _osutil.atomic_write_bytes(dest, raw_text.encode("utf-8", "backslashreplace"))
                return str(dest)
            except OSError:
                return None

        original = self.items
        masked_items, masked_count, chars_saved = _compaction.mask_observations(
            original, min_reclaim_chars=min_reclaim, resolve_path=_resolve_path,
        )
        # Prune earlier harness-injected screenshots during the same pass, but never bust a warm cache for them alone.
        shots = 0
        if masked_count > 0:
            shots = _prune_old_browser_screenshots(masked_items, keep_tail=6)
        elif reason == "cache_expired":
            cand = copy.deepcopy(original)
            shots = _prune_old_browser_screenshots(cand, keep_tail=6)
            if shots > 0:
                masked_items = cand
        if masked_count == 0 and shots == 0:
            return False

        self.trace.edit(turn, "observation_mask", original, masked_items)
        self.meta["cache_change_pending"] = "masking"
        self.items = masked_items
        self.request_ends = []
        self._last_prefix_fp = None
        self.meta.pop("compaction_usage", None)
        self.meta["last_cache_warm_at"] = 0.0
        self.context_est = _compaction.context_tokens(self)
        self.save_transcript()
        self.save_meta()
        self.journal("observation_mask", reason=reason, masked=masked_count, screenshots_pruned=shots,
                     chars_saved=chars_saved, tokens_before=before, estimated_tokens_after=self.context_est)
        return True

    def compact_context(self, *, force: bool = False) -> bool:
        opts = _compaction.settings(self.cfg)
        # A user-selected threshold only applies to opt-in rolling summaries.
        limit = _compaction.threshold(self.cfg, opts if opts["enabled"] else {**opts, "threshold_tokens": None})
        if not force and limit is None:
            return False
        before = _compaction.context_tokens(self)
        if not force and before <= limit:
            return False
        ctx_prefix_len = self.meta.get("context_prefix_len")
        raw_ctx_item = self.meta.get("context_prefix_item")
        ctx_prefix_item = (
            raw_ctx_item if isinstance(raw_ctx_item, int) and not isinstance(raw_ctx_item, bool) and raw_ctx_item >= 0
            else 0
        )
        first_ctx_len = ctx_prefix_len if ctx_prefix_item == 0 else None
        keep = opts["keep_recent_tokens"]
        if not opts["enabled"]:
            # Leave room for the summary, tools and whole-message rounding on small windows.
            budget = min(before, limit) if limit is not None else before
            keep = min(keep, budget // 2)
        prepared = _compaction.prepare(self.items, keep, prefix_len=first_ctx_len)
        if prepared is None:
            return False
        self._check_cancel()
        original, original_cfg = self.items, self.cfg
        last_context, context_est = self.meta["last_context_tokens"], self.context_est
        original_sha = self.transcript_sha
        reason = "overflow" if force else "threshold" if opts["enabled"] else "fallback"
        self.observe("compaction_start", tokens_before=before, reason=reason)
        modified_files = self._compaction_modified_files()
        start = int(prepared.get("start") or 0)
        prev_pinned = (
            _compaction.extract_pinned_constraints_from_summary(
                _compaction.text(original[0].get("content")),
                prefix_len=first_ctx_len,
            )
            if start and original else []
        )
        resolved_auto_pinned = _compaction.resolve_pinned_constraints(
            prev_pinned,
            original[start:prepared["cut"]],
            first_prefix_len=(ctx_prefix_len if ctx_prefix_item >= start else None),
            prefix_item=(ctx_prefix_item - start if ctx_prefix_item >= start else 0),
        )
        pinned_constraints = _compaction.merge_pinned_constraints(
            list(opts.get("pinned_constraints") or []),
            resolved_auto_pinned,
        )
        summary = ""
        try:
            self._compacting = True
            request = self._summary_request = _compaction.SummaryRequest(self)
            prefix = original[:prepared["cut"]]
            fork_msg = self.provider.user([{"type": "input_text", "text": _compaction.fork_prompt(
                split=bool(prepared["prefix"]),
                workspace_files=modified_files,
                pinned_constraints=pinned_constraints,
            )}])
            extra = dict(original_cfg.get("request_extra") or {})
            for key in ("tools", "tool_choice", "messages", "input", "system",
                        "instructions", "max_tokens", "max_completion_tokens", "max_output_tokens",
                        "response_format", "text"):
                extra.pop(key, None)
            base_cap = int(original_cfg.get("max_output_tokens") or 16384)
            window = original_cfg.get("context_window")
            # Cache-safe fork first (exact native prefix); on overflow, shrink bulky items while keeping native roles;
            # on extreme length where even Tier 2 does not fit, trim oldest middle items at a clean boundary.
            tiers: list[tuple[int, int, int] | str | None] = [None, (2000, 2000, 4000), (300, 300, 600), "trim"]
            resp: dict[str, Any] | None = None
            last_cand: list[dict[str, Any]] = prefix
            last_cap = base_cap
            for idx, limits in enumerate(tiers):
                if limits is None:
                    cand = prefix
                elif limits == "trim":
                    shrunk = _compaction.shrink_items(prefix, max_output=300, max_args=300, max_text=600)
                    overhead = (_compaction.estimate(request.prompt) + _compaction.estimate(request.tools)
                                + _compaction.estimate(fork_msg))
                    trim_budget = max(512, int(window) - overhead - 1024 - 512) if window else 16384
                    cand = _compaction.trim_oldest_items(shrunk, trim_budget, prefix_len=first_ctx_len)
                else:
                    cand = _compaction.shrink_items(
                        prefix, max_output=limits[0], max_args=limits[1], max_text=limits[2],
                        prefix_len=ctx_prefix_len if idx == 1 else None,
                        prefix_item=ctx_prefix_item,
                    )
                request.items = [*cand, fork_msg]
                request.request_ends = list(self.request_ends) if limits is None else []
                cap = base_cap
                if window:
                    est = (_compaction.estimate(request.prompt) + _compaction.estimate(request.tools)
                           + _compaction.estimate(request.items))
                    cap = min(cap, int(window) - est - 1024)
                if cap < 256:
                    continue
                if self.provider.name == _providers.COPILOT:
                    request.cfg = {**original_cfg, "max_output_tokens": None, "mid_turn_steering": "off",
                                   "request_extra": None}
                else:
                    request.cfg = {**original_cfg, "max_output_tokens": cap, "mid_turn_steering": "off",
                                   "request_extra": extra}
                last_cand, last_cap = cand, cap
                try:
                    resp = self.call_model()
                    break
                except ModelError as exc:
                    if _compaction.overflow(exc) and idx + 1 < len(tiers):
                        continue
                    raise
            if resp is None:
                raise ValueError("not enough context space to generate a summary")
            self.account(resp)
            self.meta["last_context_tokens"], self.context_est = last_context, context_est

            def _is_refusal(r: dict[str, Any]) -> bool:
                return (
                    bool(r.get("refusal")) or r.get("stop_reason") == "refusal"
                    or any(p.get("type") == "refusal" for item in r.get("output") or []
                           if isinstance(item, dict) for p in item.get("content") or []
                           if isinstance(p, dict))
                )

            def _bad_summary(r: dict[str, Any], cs: list[dict[str, Any]], txt: str) -> bool:
                return r.get("status") != "completed" or bool(cs) or not txt.strip() or _is_refusal(r)

            _, calls, reply = self.provider.digest(resp, False)
            cur_eff = str(original_cfg.get("reasoning_effort") or "").strip().lower()
            can_lower_effort = cur_eff in ("high", "xhigh", "max")
            if _bad_summary(resp, calls, reply) and not _is_refusal(resp) and (
                request.tools or can_lower_effort or resp.get("status") == "incomplete"
            ):
                # Tool-eager models or high-effort reasoning models can call a tool or exhaust max_output_tokens
                # thinking (`status == "incomplete"`) in a cache-safe fork; retry once without tools and with
                # reduced reasoning effort.
                request.tools = []
                request._cache_fork = False
                request.request_ends = []
                request.items = [*last_cand, fork_msg]
                if self.provider.name != _providers.COPILOT:
                    retry_cfg: dict[str, Any] = {
                        **original_cfg,
                        "max_output_tokens": last_cap,
                        "mid_turn_steering": "off",
                        "request_extra": extra,
                    }
                    if can_lower_effort:
                        retry_cfg["reasoning_effort"] = "low"
                    request.cfg = retry_cfg
                try:
                    resp = self.call_model()
                except ModelError as exc:
                    # Binary-effort models (e.g. only ["none", "high"]) may reject "low": fall back to original effort without tools.
                    if can_lower_effort and exc.status in (400, 422) and self.provider.name != _providers.COPILOT:
                        request.cfg = {
                            **original_cfg,
                            "max_output_tokens": last_cap,
                            "mid_turn_steering": "off",
                            "request_extra": extra,
                        }
                        resp = self.call_model()
                    else:
                        raise
                self.account(resp)
                self.meta["last_context_tokens"], self.context_est = last_context, context_est
                _, calls, reply = self.provider.digest(resp, False)
            if _bad_summary(resp, calls, reply):
                raise ValueError("the summary was empty, incomplete, refused, or contained tool calls")
            summary = _compaction.strip_metadata(reply.strip())
        except Cancelled:
            raise
        except (ModelError, _auth.NeedLogin, ValueError, OSError) as exc:
            # Keep the error out of model context; the person's original history remains authoritative.
            error = self.failure_text(exc) if isinstance(exc, ModelError) else str(exc)
            self.compaction_event("compaction_failed", error=error)
            return False
        finally:
            self._compacting = False
            self._summary_request = None
            self.meta["last_context_tokens"], self.context_est = last_context, context_est
            self.save_meta()
        self._check_cancel()
        archive = self.out_dir / f"compaction-{self.meta['turn']:04d}-{uuid.uuid4().hex[:8]}.json"
        archive_ref = (f"{self.remote_session()}/outputs/{archive.name}"
                       if self.remote is not None else str(archive))
        ctx_prefix = ""
        cut = prepared["cut"]
        if 0 <= ctx_prefix_item < cut and ctx_prefix_item < len(original):
            item_c = original[ctx_prefix_item]
            if isinstance(item_c, dict) and item_c.get("role") == "user":
                ctx_prefix, _ = _compaction.split_context_prefix(
                    _compaction.text(item_c.get("content")), ctx_prefix_len,
                )
        if not ctx_prefix:
            for item_c in original[:cut]:
                if isinstance(item_c, dict) and item_c.get("role") == "user":
                    head, _ = _compaction.split_context_prefix(_compaction.text(item_c.get("content")))
                    if head:
                        ctx_prefix = head
                        break
        summary_with_meta = (
            summary + _compaction.format_metadata(
                archive_path=archive_ref,
                modified_files=modified_files,
                pinned_constraints=pinned_constraints,
            )
            if summary else ""
        )
        kept_tail = list(prepared["kept"])
        if self._uses_strict_prefix_binding(self.cfg):
            # Strict-prefix models (GPT-6.2/6.3) bind encrypted reasoning to the pre-compaction prefix; keeping
            # those reasoning items after replacing original[:cut] triggers HTTP 400 prefix_mismatch on the next call.
            kept_tail = [it for it in kept_tail if not (isinstance(it, dict) and it.get("type") == "reasoning")]
        replacement = [self.provider.user([{"type": "input_text", "text":
                                           ctx_prefix + _compaction.PREFIX + summary_with_meta + _compaction.SUFFIX}]),
                       *kept_tail]
        dropped_encrypted = any(
            isinstance(it, dict) and it.get("type") == "reasoning" and it.get("encrypted_content")
            for it in original[:prepared["cut"]]
        )
        reduces = (
            _compaction.estimate(replacement) < _compaction.estimate(original)
            or (force and dropped_encrypted and len(replacement) < len(original))
        )
        if not summary or not reduces:
            self.compaction_event("compaction_failed", error="the summary would not reduce the context")
            return False
        # A concurrent transcript edit must win over the summary of the old version.
        self.load_transcript_if_edited()
        if self.transcript_sha != original_sha:
            self.compaction_event("compaction_failed", error="the transcript changed while summarizing; kept the edit")
            return False
        archive_bytes = write_json(archive, {"items": original})
        if self.remote is not None:
            try:
                _remote.upload_file(self.remote["host"],
                                    f".cache/umivo/sessions/{self.h.name}/outputs/{archive.name}",
                                    archive, len(archive_bytes))
            except Exception as exc:  # noqa: BLE001
                self.log(f"uploading compaction archive failed ({exc})")
        self.trace.edit(self.meta["turn"], "compaction", original, replacement)
        self.items = replacement
        if ctx_prefix:
            self.meta["context_prefix_len"] = len(ctx_prefix)
            self.meta["context_prefix_item"] = 0
        elif ctx_prefix_len and ctx_prefix_item >= cut:
            self.meta["context_prefix_item"] = 1 + (ctx_prefix_item - cut)
        self.request_ends = []
        self._last_prefix_fp = None
        self.meta.pop("compaction_usage", None)
        self.meta["last_cache_warm_at"] = 0.0
        if self.cfg.get("plan_mode") is True:
            self.meta["plan_mode_announced"] = False
        self.context_est = _compaction.context_tokens(self)
        self.edited_pending = True
        self.edited_base_len = len(replacement)
        self._compaction_pending = True
        self.meta["cache_change_pending"] = "auto_compaction"
        self.save_transcript()
        self.save_meta()
        self.compaction_event("compaction", tokens_before=before, estimated_tokens_after=self.context_est,
                              old_items=len(original), new_items=len(replacement), archive=str(archive),
                              reason=reason, fallback=not opts["enabled"],
                              **({"pinned_constraints": len(pinned_constraints)} if pinned_constraints else {}))
        return True

    # ---- tools ------------------------------------------------------------------------------------------------------ #
    def out_path(self, k: int) -> Path:
        return self.out_dir / f"t{self.meta['turn']:03d}_c{k}.txt"

    def _run_generate_image_core(
        self,
        args: dict[str, Any],
        *,
        set_abort: Callable[[Callable[[], None] | None], None],
    ) -> tuple[str, dict[str, Any]]:
        if self.cfg.get("plan_mode"):
            err = "generate_image: Plan Mode is active: image generation is blocked."
            return err, {"tool": "generate_image", "ok": False, "error": err}
        policy = getattr(self.bash_runner, "policy", None)
        if policy is not None and self.remote is None:
            try:
                wd_str = str(self.cfg.get("workdir") or _osutil.default_workdir())
                ws_path = Path(wd_str).expanduser().resolve()
                out_opt = args.get("output_path")
                out_str = out_opt.strip() if isinstance(out_opt, str) and out_opt.strip() else None
                pre_t, pre_rel = _image_gen._resolve_target_path(
                    wd_str, out_str, str(args.get("prompt") or "image"), ".png", create_dirs=False,
                )
                _hashline._enforce_sandbox(self.cfg, "write", pre_t, pre_rel, ws_path, sandbox_policy=policy)
            except Exception as exc:  # noqa: BLE001
                err = f"generate_image: {exc}"
                return err, {"tool": "generate_image", "ok": False, "error": err[:1000]}
        try:
            info = _image_gen.generate(
                self.cfg,
                args,
                remote=self.remote,
                set_abort=set_abort,
            )
        except Exception as exc:  # noqa: BLE001
            self._check_cancel()
            err = self._mask_text(f"generate_image: {exc}")
            return err, {"tool": "generate_image", "ok": False, "error": err[:1000]}
        self._check_cancel()
        return self._mask_text(str(info["text"])), {
            "tool": "generate_image",
            "ok": True,
            "path": self._mask_text(str(info["path"])),
            "rel_path": self._mask_text(str(info["rel_path"])),
            "mime": info["mime"],
            "width": info["width"],
            "height": info["height"],
            "model": info["model"],
            "size_bytes": info["size_bytes"],
            "duration_s": info["duration_s"],
        }

    def tool_generate_image(self, args: dict[str, Any], k: int) -> str:
        gate = self.tools_gate
        while gate is not None and not gate.wait(0.2):
            self._check_cancel()
        text, jfields = self._run_generate_image_core(args, set_abort=self._set_abort)
        self.journal("tool_result", **jfields)
        return text

    def _run_parallel_tool_batch(
        self,
        batch: list[tuple[str, dict[str, Any], dict[str, Any]]],
        runners: dict[str, tuple[Callable[..., tuple[str, dict[str, Any]]], int]],
    ) -> list[tuple[str, dict[str, Any]]]:
        """Run 2+ contiguous parallelizable tool calls concurrently while supporting unified cancellation."""
        gate = self.tools_gate
        while gate is not None and not gate.wait(0.2):
            self._check_cancel()
        aborts_lock = threading.Lock()
        active_aborts: dict[int, Callable[[], None]] = {}
        aborted = False

        def abort_all() -> None:
            nonlocal aborted
            with aborts_lock:
                aborted = True
                fns = list(active_aborts.values())
            for fn in fns:
                try:
                    fn()
                except Exception:  # noqa: BLE001
                    pass

        def make_set_abort(slot: int) -> Callable[[Callable[[], None] | None], None]:
            def _set(fn: Callable[[], None] | None) -> None:
                fire_now = False
                with aborts_lock:
                    if fn is None:
                        active_aborts.pop(slot, None)
                    else:
                        active_aborts[slot] = fn
                        fire_now = aborted or self._cancel.is_set()
                if fn is not None and fire_now:
                    try:
                        fn()
                    except Exception:  # noqa: BLE001
                        pass
            return _set

        self._set_abort(abort_all)
        # A long image request must not block searches, even when submitted first. Keep
        # independent concurrency limits and consume results in the original call order.
        pools: dict[str, concurrent.futures.ThreadPoolExecutor] = {}
        wait_on_close = True
        try:
            futs = []
            for slot, (name, _call, args) in enumerate(batch):
                runner, workers = runners[name]
                if name not in pools:
                    pools[name] = concurrent.futures.ThreadPoolExecutor(max_workers=workers)
                futs.append(pools[name].submit(runner, args, set_abort=make_set_abort(slot)))
            out: list[tuple[str, dict[str, Any]]] = []
            for (tool_name, _, _), fut in zip(batch, futs):
                self._check_cancel()
                try:
                    out.append(fut.result())
                except Cancelled:
                    wait_on_close = False
                    abort_all()
                    raise
                except Exception as exc:  # noqa: BLE001
                    err = self._mask_text(f"{tool_name}: the tool call failed ({exc.__class__.__name__}: {exc})")
                    out.append((err, {"tool": tool_name, "ok": False, "error": err[:1000]}))
            return out
        except Cancelled:
            wait_on_close = False
            abort_all()
            raise
        finally:
            self._set_abort(None)
            for pool in pools.values():
                pool.shutdown(wait=wait_on_close, cancel_futures=not wait_on_close)

    def _run_web_search_core(
        self,
        args: dict[str, Any],
        *,
        set_abort: Callable[[Callable[[], None] | None], None],
    ) -> tuple[str, dict[str, Any]]:
        try:
            info = _web_search.search(self.cfg, args, set_abort=set_abort)
        except Exception as exc:  # noqa: BLE001
            self._check_cancel()
            err = self._mask_text(f"web_search: {exc}")
            q = self._mask_text(str(args.get("query") or ""))[:200]
            return err, {"tool": "web_search", "ok": False, "query": q, "error": err[:1000]}
        self._check_cancel()
        jfields = {
            "tool": "web_search",
            "ok": True,
            "query": self._mask_text(str(info.get("query") or "")),
            "result_count": info.get("result_count"),
            "cached": info.get("cached"),
            "duration_s": info.get("duration_s"),
        }
        return self._mask_text(str(info.get("text") or "")), jfields

    def tool_web_search(self, args: dict[str, Any], k: int) -> str:
        gate = self.tools_gate
        while gate is not None and not gate.wait(0.2):
            self._check_cancel()
        text, jfields = self._run_web_search_core(args, set_abort=self._set_abort)
        self.journal("tool_result", **jfields)
        return text

    def tool_file_edit(self, args: dict[str, Any], k: int, images: list[dict[str, Any]] | None = None) -> str:
        gate = self.tools_gate
        while gate is not None and not gate.wait(0.2):
            self._check_cancel()
        if self.remote is not None:
            err = "file_edit: not available in SSH remote sessions; use bash instead."
            self.journal("tool_result", tool="file_edit", ok=False, error=err)
            return err
        action = str(args.get("action") or "").strip().lower()
        raw_path = str(args.get("path") or "").strip()
        cwd = str(self.cfg.get("workdir") or _osutil.default_workdir())
        if self.approval_hook:
            decision = self.approval_hook({
                "tool": "file_edit",
                "action": action,
                "path": raw_path,
                "command": f"file_edit {action} {raw_path}".strip(),
                "cwd": cwd,
            })
            self._check_cancel()
            if not (isinstance(decision, dict) and decision.get("approved")):
                reason = str((decision or {}).get("reason") or "file action was denied by user")
                err = self._mask_text(f"file_edit: {reason}")
                self.journal("tool_result", tool="file_edit", ok=False, action=action,
                             rel_path=self._mask_text(raw_path)[:300], error=err[:1000])
                return err
        self._last_file_edit_info = None
        confine = _hashline._is_cloud_mode() or self.bash_runner is not None
        try:
            info = _hashline.execute(
                self.cfg,
                args,
                confine_to_workdir=confine,
                sandbox_policy=self.sandbox_policy,
                allow_images=images is not None,
            )
            if info.get("image") and images is not None:
                mime, b64, error = _encode_local_image_file(Path(info["path"]), _image_cap(self.cfg), verify=True)
                if not mime or not b64:
                    raise _hashline.HashlineError(error or "cannot encode image")
                images.append(self.provider.user([
                    {"type": "input_text", "text": _FILE_IMAGE_PREFIX + self._mask_text(info["rel_path"])},
                    {"type": "input_image", "image_url": f"data:{mime};base64,{b64}", "detail": "auto"},
                ]))
        except _hashline.HashlineError as exc:
            err = self._mask_text(f"file_edit: {exc}")
            self.journal("tool_result", tool="file_edit", ok=False, action=action,
                         rel_path=self._mask_text(raw_path)[:300], error=err[:1000])
            return err
        self._last_file_edit_info = info
        text = self._mask_text(str(info.get("text") or ""))
        effective_action = str(info.get("action") or action)
        jfields: dict[str, Any] = {
            "tool": "file_edit",
            "ok": True,
            "action": effective_action,
            "path": self._mask_text(str(info.get("path") or "")),
            "rel_path": self._mask_text(str(info.get("rel_path") or raw_path)),
            "total_lines": info.get("total_lines"),
            "duration_s": info.get("duration_s"),
        }
        if info.get("added") is not None:
            jfields["added"] = info["added"]
            jfields["removed"] = info.get("removed", 0)
        if info.get("shown_lines") is not None:
            jfields["shown_lines"] = info["shown_lines"]
        if effective_action in ("edit", "write") and not info.get("no_op"):
            edited_path = str(info.get("path") or "")
            if self.cfg.get("post_edit_diagnostics", True) and edited_path:
                diag = _diagnostics.check_file(
                    Path(edited_path),
                    display=str(info.get("rel_path") or raw_path or ""),
                    allow_subprocess=not confine,
                )
                if diag:
                    diag_masked = self._mask_text(diag)
                    text = f"{text}\n[syntax diagnostic: {diag_masked}]"
                    jfields["diagnostic"] = diag_masked[:500]
            if self.post_edit_hook is not None:
                is_cfg = getattr(self.post_edit_hook, "_is_configured", None)
                if is_cfg is None or is_cfg():
                    try:
                        hook_msg = self.post_edit_hook(dict(info))
                    except Cancelled:
                        raise
                    except Exception as exc:  # noqa: BLE001
                        self.log(f"post_edit hook failed ({exc})")
                        hook_msg = None
                    self._check_cancel()
                    if isinstance(hook_msg, str) and hook_msg.strip():
                        hook_masked = self._mask_text(hook_msg.strip())
                        text = f"{text}\n[post_edit hook: {hook_masked}]"
                        jfields["post_edit_hook"] = hook_masked[:500]
        self.journal("tool_result", **jfields)
        return text

    def tool_browser(self, args: dict[str, Any], k: int) -> tuple[str, list[tuple[str, bytes]]]:
        gate = self.tools_gate
        while gate is not None and not gate.wait(0.2):
            self._check_cancel()
        if self.remote is not None:
            err = "browser: not available in SSH remote sessions."
            self.journal("tool_result", tool="browser", ok=False, error=err)
            return err, []
        if self._browser is None:
            self._browser = _browser_tool.BrowserSession()
        try:
            browser_cfg = {**self.cfg, "_compact_tool_json": _compact_tool_json(self.cfg)}
            info = self._browser.execute(browser_cfg, args, set_abort=self._set_abort)
        except Exception as exc:  # noqa: BLE001
            self._check_cancel()
            err = self._mask_text(f"browser: {exc}")
            self.journal(
                "tool_result",
                tool="browser",
                ok=False,
                action=str(args.get("action") or ""),
                error=err[:1000],
            )
            return err, []
        self._check_cancel()
        batch_error = self._mask_text(str(info["batch_error"])) if info.get("batch_error") else ""
        self.journal(
            "tool_result",
            tool="browser",
            ok=not batch_error,
            **({"error": batch_error[:1000]} if batch_error else {}),
            action=info.get("action") or "",
            url=self._mask_text(str(info.get("url") or ""))[:500],
            title=self._mask_text(str(info.get("title") or ""))[:200],
            path=self._mask_text(str(info.get("screenshot_path") or "")),
            rel_path=self._mask_text(str(info.get("screenshot_rel") or "")),
            width=int(info.get("width") or 0),
            height=int(info.get("height") or 0),
            duration_s=info.get("duration_s", 0.0),
        )
        # A batch already includes its final screenshot. Preserve the earlier viewports too.
        shots = info.get("screenshots") or []
        if not shots and info.get("screenshot_bytes"):
            shots = [(info.get("screenshot_rel") or "screenshot", info["screenshot_bytes"])]
        return self._mask_text(str(info.get("text") or "")), shots

    def _active_masks(self) -> list[str]:
        return sorted({s for s in self.masked_values if isinstance(s, str) and len(s) >= 4}, key=len, reverse=True)

    def _mask_text(self, text: str) -> str:
        for secret in self._active_masks():
            text = text.replace(secret, "***")
        return text

    def _scrub_file(self, path: Path) -> int:
        """Mask configured secrets in *path* on disk so log/outputs/ and remote uploads never retain them."""
        masks = [s.encode("utf-8") for s in self._active_masks()]
        if not masks:
            return path.stat().st_size
        size = path.stat().st_size
        if size <= 4_000_000:
            raw = path.read_bytes()
            masked = raw
            for secret in masks:
                masked = masked.replace(secret, b"***")
            if masked != raw:
                _osutil.atomic_write_bytes(path, masked)
            return len(masked)
        # Stream-scrub huge files (>4 MB) with an overlap window so secrets split across chunk boundaries are caught.
        overlap = max(len(m) for m in masks) - 1
        tmp = path.with_name(f".{path.name}.mask.{os.getpid()}.tmp")
        written = 0
        try:
            with open(path, "rb") as src, open(tmp, "wb") as dst:
                carry = b""
                while True:
                    chunk = src.read(1_048_576)
                    if not chunk:
                        break
                    buf = carry + chunk
                    for secret in masks:
                        buf = buf.replace(secret, b"***")
                    if overlap > 0 and len(buf) > overlap:
                        dst.write(buf[:-overlap])
                        written += len(buf) - overlap
                        carry = buf[-overlap:]
                    else:
                        carry = buf
                if carry:
                    for secret in masks:
                        carry = carry.replace(secret, b"***")
                    dst.write(carry)
                    written += len(carry)
            _osutil.replace_file(tmp, path)
            return written
        except BaseException:
            try:
                tmp.unlink()
            except OSError:
                pass
            raise

    def tool_bash(self, args: dict[str, Any], k: int) -> str:
        gate = self.tools_gate
        while gate is not None and not gate.wait(0.2):   # no command before the snapshot it could be undone to
            self._check_cancel()
        cmd = str(args.get("command") or "")
        raw_timeout = args.get("timeout_s") if args.get("timeout_s") is not None else (
            self.cfg.get("bash_timeout_s") or 120)
        try:
            if isinstance(raw_timeout, bool):
                raise ValueError("bool")
            t_float = float(raw_timeout)
            if not math.isfinite(t_float):
                raise ValueError("non-finite")
            timeout = int(t_float)
        except (TypeError, ValueError, OverflowError):
            return f"bash: timeout_s must be a number of seconds, got {json.dumps(raw_timeout)[:200]}; the command was not run"
        if timeout < 1 or timeout > 86400:
            return f"bash: timeout_s must be between 1 and 86400 seconds, got {timeout}; the command was not run"
        cwd = self.cfg.get("workdir") or _osutil.default_workdir()
        r = self.remote
        if r is None:
            Path(cwd).mkdir(parents=True, exist_ok=True)
        outfile = self.out_path(k)
        env = _osutil.prepare_shell_env(
            _shellenv.filter_env(dict(os.environ), self.cfg.get("shell_environment_policy"))
        )
        if self.extra_env:
            env.update(self.extra_env)
        for k_env, v_env in (
            ("PYTHONUNBUFFERED", "1"),
            ("GIT_TERMINAL_PROMPT", "0"),
            ("PAGER", "cat"),
            ("GIT_PAGER", "cat"),
            ("MANPAGER", "cat"),
            ("DEBIAN_FRONTEND", "noninteractive"),
            ("PIP_NO_INPUT", "1"),
            ("PIP_DISABLE_PIP_VERSION_CHECK", "1"),
            ("UMIVO_MCP_AUTOLOGIN", "0"),
        ):
            env.setdefault(k_env, v_env)
        if not getattr(sys, "frozen", False) and sys.executable:
            env.setdefault("UMIVO_PYTHON", sys.executable)
            if r is None and not self.cfg.get("shell_environment_policy"):
                _osutil.add_source_checkout(env)
        env["UMIVO_SESSION"] = str(self.h)
        env["UMIVO_COMPACT_TOOL_JSON"] = "1" if _compact_tool_json(self.cfg) else "0"
        if self.cfg.get("safe_commands", True):
            unsafe = _safety.check_command(cmd, cwd=cwd)
            if unsafe:
                return f"bash: blocked by safety guard: {unsafe}"
        if self.approval_hook:
            decision = self.approval_hook({"command": cmd, "cwd": cwd, "tool": "bash"})
            self._check_cancel()
            if not (isinstance(decision, dict) and decision.get("approved")):
                reason = str((decision or {}).get("reason") or "command was denied by user")
                return f"bash: {reason}"
        if self.pre_bash_hook:
            blocked = self.pre_bash_hook(cmd)
            self._check_cancel()
            if blocked:
                return f"bash: blocked by hook: {blocked}"
        t1 = now()
        tmp_script: Path | None = None
        job: int | None = None
        lost = False
        header_line = f"$ {self._mask_text(cmd)}\n"
        try:
            with open(outfile, "wb") as f:
                f.write(header_line.encode("utf-8", "backslashreplace"))
                f.flush()
                if r is not None:
                    mask_bytes = [s.encode("utf-8") for s in self._active_masks()]

                    def sink(data: bytes) -> None:
                        for secret in mask_bytes:
                            data = data.replace(secret, b"***")
                        f.write(data)
                        f.flush()
                    with _keepalive.inflight(self):
                        rc, killed, lost = self._bash_remote(r, cmd, sink, timeout)
                else:
                    if self.bash_runner is not None:
                        p = self.bash_runner(cmd, cwd, env, f)
                    else:
                        argv, tmp_script = _osutil.prepare_shell_command(cmd)
                        job = _osutil.create_process_job()
                        p = subprocess.Popen(argv, cwd=cwd, stdout=f, stderr=subprocess.STDOUT,
                                             stdin=subprocess.DEVNULL, env=env, **_osutil.popen_group_kwargs())
                        _osutil.assign_process_job(job, p)
                    with self._cancel_lock:
                        self._proc = p
                        self._job = job
                        cancelled = self._cancel.is_set()
                    if cancelled:
                        self._kill_proc(p, job)
                    killed = False
                    try:
                        with _keepalive.inflight(self):
                            rc = p.wait(timeout=timeout)
                    except KeyboardInterrupt:          # the person interrupted: the command's own session never sees Ctrl-C
                        self._kill_proc(p, job)
                        p.wait()
                        raise
                    except subprocess.TimeoutExpired:
                        killed = True
                        if not _osutil.IS_WINDOWS and getattr(p, "kill_group", None) is None:
                            self._kill_proc(p, job, graceful=True)
                            try:
                                rc = p.wait(timeout=1.5)
                            except subprocess.TimeoutExpired:
                                self._kill_proc(p, job)
                                rc = p.wait()
                        else:
                            self._kill_proc(p, job)
                            rc = p.wait()
                    finally:
                        with self._cancel_lock:
                            self._proc = None
                            self._job = None
                        close = getattr(p, "close", None)
                        if close is not None:
                            try:
                                close()
                            except Exception:  # noqa: BLE001
                                pass
        finally:
            _osutil.close_process_job(job)
            if tmp_script is not None:
                try:
                    tmp_script.unlink()
                except OSError:
                    pass
        self._check_cancel()                   # cancel() killed it: the turn ends, the output is not shown to the model
        dur = now() - t1
        if self.post_bash_hook:
            try:
                self.post_bash_hook(cmd, rc, dur)
            except Exception:  # noqa: BLE001
                pass
        size = self._scrub_file(outfile)
        raw_max_chars = self.cfg.get("tool_output_max_chars")
        max_chars = int(DEFAULT_CONFIG["tool_output_max_chars"] if raw_max_chars is None else raw_max_chars)
        remote_note = f"{self.remote_session()}/outputs/{outfile.name}" if r is not None else None
        self._last_bash_remote_uploaded = False
        remote_upload_attempted = False
        remote_upload_failed = False

        def _ensure_remote_output_uploaded() -> bool:
            nonlocal remote_upload_attempted, remote_upload_failed
            if r is None:
                return False
            if remote_upload_attempted:
                return self._last_bash_remote_uploaded
            remote_upload_attempted = True
            # the model cannot read this machine's paths: copy full output to the remote session directory
            # before mentioning any remote path (streamed as ssh's stdin, never held in memory)
            try:
                _remote.upload_file(r["host"], f".cache/umivo/sessions/{self.h.name}/outputs/{outfile.name}",
                                    outfile, size)
                self._last_bash_remote_uploaded = True
            except Exception as exc:  # noqa: BLE001  (the next command's ssh call will show the error)
                remote_upload_failed = True
                self.log(f"uploading the full command output failed ({exc})")
            return self._last_bash_remote_uploaded

        with open(outfile, "rb") as f:
            if size <= 4_000_000:
                raw = f.read()
            else:
                # the note is decided before reading and written straight into the omission line, never by a
                # replace over the command's own text (a command printing {note} must keep it)
                if r is not None:
                    where = (f"; full output: {remote_note}" if _ensure_remote_output_uploaded()
                             else "; full output unavailable on remote host (upload failed)")
                else:
                    where = f"; full output: {outfile}"
                raw = (f.read(2_000_000)
                       + f"\n…[{size - 4_000_000} bytes omitted here{where}]…\n".encode())
                f.seek(size - 2_000_000)
                raw += f.read()
        text = _osutil.normalize_output(raw.decode("utf-8", errors="replace"))
        if text.startswith(header_line):
            text = text[len(header_line):]
        elif text.startswith(f"$ {cmd}\n"):
            text = text[len(cmd) + 3:]
        text = self._mask_text(text)
        self.meta["bash_calls"] += 1
        # Preserve fitting results. A lossy preview only cites a remote file after upload succeeds.
        overflow = 0 < max_chars < len(text)
        if r is not None and overflow:
            _ensure_remote_output_uploaded()
        note = (remote_note if self._last_bash_remote_uploaded else None) if r is not None else str(outfile)
        preview = text
        jextra: dict[str, Any] = {}
        if remote_upload_failed:
            jextra["remote_output_upload_failed"] = True
        if overflow and self.cfg.get("bash_output_filter", False):
            filtered, stats = _output_filter.filter_bash_output(cmd, text, exit_code=rc, full_path=note)
            if stats["applied"]:
                preview = filtered
                saved = stats["saved_chars"]
                self.meta["output_filter_saved_chars"] = self.meta.get("output_filter_saved_chars", 0) + saved
                jextra.update(filtered_saved=saved, filter_family=stats["family"])
        shown = truncate_middle(preview, max_chars, note)
        if remote_upload_failed and "upload failed" not in shown:
            shown = (shown.rstrip("\n") + "\n" if shown.strip() else "") + "[full output was not uploaded to remote host]"
        self.journal("tool_result", tool="bash", exit_code=rc, killed=killed, duration_s=round(dur, 1),
                     chars=len(text), shown_chars=len(shown), output=str(outfile), **jextra)
        if r is not None and lost:
            # the command began but its marker never arrived: the connection went away (a command that exits 255
            # prints its marker, and a connection that failed before the start reads ssh's own message instead)
            tail = f"[ssh connection lost after {dur:.1f}s: the output may be incomplete, and the command may still be running on the remote]"
        else:
            tail = (f"[killed after {timeout}s timeout]"
                    if killed else f"[exit {rc}, {dur:.1f}s]")
        return (shown.rstrip("\n") + "\n" if shown.strip() else "") + tail

    def _bash_remote(self, r: dict[str, Any], cmd: str, write: Callable[[bytes], Any],
                     timeout: int) -> tuple[int, bool, bool]:
        """One command on the remote, the way the local path runs one: the output goes to *outfile* as it comes,
        timeout and cancel stop the whole remote process group. Before the command the local transcript.json is
        uploaded to the remote mirror when it changed — only the appended part, when the remote already has the
        prefix — and when the model rewrote the mirror, the local transcript.json is replaced from it
        (load_transcript_if_edited then adopts the edit mid-turn). Returns (exit code, killed by the timeout,
        whether the connection was lost): the command began (the start token came), the end marker did not, the
        timeout did not kill it, and ssh exited 255."""
        loc = _remote.parse(str(self.cfg.get("workdir") or ""))
        rdir = self.remote_session()
        rel = f".cache/umivo/sessions/{self.h.name}/transcript.json"
        try:
            raw = (self.h / "transcript.json").read_bytes()
        except OSError:
            raw = b""
        digest = sha(raw)
        if digest != self._mirror_sha:
            def upload_started(proc: subprocess.Popen) -> None:
                with self._cancel_lock:
                    self._proc = proc
                    cancelled = self._cancel.is_set()
                if cancelled:
                    self._kill_proc(proc)

            tailed = False
            try:
                if self._mirror_raw is not None and self._mirror_sum is not None:
                    keep = common_prefix(self._mirror_raw, raw)
                    if keep >= 4096:
                        new_sum = _remote.write_tail(loc.host, rel, keep, raw[keep:], self._mirror_sum,
                                                     started=upload_started)
                        if new_sum is not None:
                            self._mirror_sum, self._mirror_sha, self._mirror_raw = new_sum, digest, raw
                            tailed = True
            except Exception as exc:  # noqa: BLE001  (the command's own ssh call will show the error)
                self.log(f"uploading the transcript mirror failed ({exc})")
            finally:
                with self._cancel_lock:
                    self._proc = None
            if not tailed:
                self._check_cancel()          # a cancelled tail must not start a second, full upload
                try:
                    self._mirror_sum = _remote.write_file(loc.host, rel, raw, started=upload_started)
                    self._mirror_sha = digest
                    self._mirror_raw = raw
                except Exception as exc:  # noqa: BLE001  (the command's own ssh call will show the error)
                    self.log(f"uploading the transcript mirror failed ({exc})")
                finally:
                    with self._cancel_lock:
                        self._proc = None
        self._check_cancel()
        # the remote stops the command by itself this long after this side's own timeout: on a working
        # connection the local timeout always comes first, and a silent one is not left running for hours
        proc = _remote.Command(loc.host, loc.path, cmd, sink=write, shell=r.get("bash") or "sh",
                               env={"UMIVO_SESSION": rdir}, mirror=f"{rdir}/transcript.json",
                               deadline=timeout + REMOTE_DEADLINE_GRACE_S)
        with self._cancel_lock:
            self._proc = proc
            cancelled = self._cancel.is_set()
        if cancelled:
            proc.kill()
        killed = False
        try:
            rc = proc.wait(timeout=timeout)
        except KeyboardInterrupt:                  # the person interrupted
            proc.kill()
            proc.wait()
            raise
        except subprocess.TimeoutExpired:
            killed = True
            proc.kill()
            rc = proc.wait()
        finally:
            with self._cancel_lock:
                self._proc = None
        if proc.ended:
            if proc.remote_sum is None:        # the model deleted the mirror: upload again before the next command
                self._mirror_sha = None
                self._mirror_raw = None
            elif self._mirror_sum is None:
                # a fresh process whose first upload failed: the remote file is an earlier process's state, and
                # adopting it would rewind the transcript; the next command uploads again
                self.log("the remote mirror's state is unknown (its upload failed), so it is not adopted")
            elif proc.remote_sum != self._mirror_sum:
                try:
                    data = _remote.read_file(loc.host, rel, 50_000_000)
                except Exception as exc:  # noqa: BLE001
                    self.log(f"downloading the transcript mirror failed ({exc})")
                    data = None
                if data is not None:
                    self._mirror_sum = proc.remote_sum
                    self._mirror_sha = sha(data)
                    self._mirror_raw = data
                    _osutil.atomic_write_bytes(self.h / "transcript.json", data)
        lost = proc.started and not proc.ended and not killed and rc == 255
        return rc, killed, lost

    @contextlib.contextmanager
    def _session_lock(self) -> Iterator[None]:
        """Advisory lock per session directory so two processes (e.g. CLI and Web) cannot corrupt one session."""
        lock_path = _osutil.session_lock_path(self.h)
        with contextlib.ExitStack() as stack:
            try:
                stack.enter_context(_osutil.file_lock(lock_path, exclusive=True, blocking=False))
            except BlockingIOError:
                raise SessionBusy(f"session {self.h.name} is already running in another Umivo process") from None
            self._owns_lock += 1
            try:
                self.trace.sync()
                yield
            finally:
                self._owns_lock -= 1

    @contextlib.contextmanager
    def _try_recovery_lock(self) -> Iterator[bool]:
        """Yield True only when this Agent owns the session lock so crash recovery never races a live turn."""
        if self._owns_lock > 0:
            yield True
            return
        lock_path = _osutil.session_lock_path(self.h)
        with contextlib.ExitStack() as stack:
            acquired = False
            try:
                stack.enter_context(_osutil.file_lock(lock_path, exclusive=True, blocking=False))
                acquired = True
            except (BlockingIOError, OSError):
                acquired = False
            if acquired:
                self._owns_lock += 1
            try:
                yield acquired
            finally:
                if acquired:
                    self._owns_lock -= 1

    # ---- loop ----------------------------------------------------------------------------------------------------------- #
    def status_line(self) -> str:
        m = self.meta
        cost = ""
        if m.get("cost_known", True):
            digits = 6 if 0 < m["cost_usd"] < 0.01 else 2
            cost = f" | ${m['cost_usd']:.{digits}f}"
        cache = format_cache_summary(m, for_status_line=True)
        window = f" / {int(self.cfg['context_window']):,}" if self.cfg.get("context_window") else ""
        context = f"~{self.context_est:,}" if self.context_est is not None else f"{m['last_context_tokens']:,}"
        return (f"[harness] turn {m['turn']} | context {context}{window} tokens | total in {m['input_tokens']:,} "
                f"({cache}) out {m['output_tokens']:,}{cost} | "
                f"{(now() - m['t0']) / 60:.1f} min elapsed")

    def finish(self, status: str, summary: str) -> None:
        self.meta["status"] = status
        self.meta["finish_summary"] = summary
        _osutil.atomic_write_bytes(self.log_dir / "result.md",
                                   f"# {status}\n\n{summary}\n".encode("utf-8", "backslashreplace"))
        self.journal("finish", status=status, summary=summary[:2000])
        self.save_transcript()
        self.save_meta()
        cost = f"${self.meta['cost_usd']:.2f}" if self.meta.get("cost_known", True) else "cost unknown"
        self.log(f"finished: {status} after {self.meta['turn']} turns, {cost}")

    def start(self) -> bool:
        """Load state, config and prompt. Returns whether an earlier run of this session was resumed."""
        with self._try_recovery_lock() as can_recover:
            resumed = self.load_state(recover=can_recover)
            self.state_loaded = True
            self.load_config()
            previous = getattr(self, "provider", None)
            if hasattr(previous, "close"):
                previous.close()
            self.provider = _providers.get(self.cfg.get("provider"))
            self.load_prompt()
            self.meta["src_hash"] = src_hash(RUNTIME_DIR)   # the code running now is what is on disk
            if resumed and can_recover:
                self._finalize_inflight_recovery()
            return resumed

    def run(self) -> int:
        """Headless: work on task.md until the model replies without a tool call or a stop condition is reached."""
        with self._session_lock():
            try:
                resumed = self.start()
                if not resumed:
                    tf = self.h / "task.md"
                    task = tf.read_text(encoding="utf-8") if tf.exists() else "No task given."
                    pending_ctx_len = getattr(self, "_pending_context_prefix_len", None)
                    self._pending_context_prefix_len = None
                    if isinstance(pending_ctx_len, int) and pending_ctx_len > 0:
                        self.meta["context_prefix_len"] = pending_ctx_len
                        self.meta["context_prefix_item"] = 0
                    else:
                        head, _ = _compaction.split_context_prefix(task)
                        if head:
                            self.meta["context_prefix_len"] = len(head)
                            self.meta["context_prefix_item"] = 0
                    self.items = [self.provider.user([{"type": "input_text", "text": task}])]
                    self.journal("user", text=task)
                    self.save_transcript()
                    self.save_meta()
                    self.log(f"start: model={self.cfg['model']} effort={self.cfg['reasoning_effort']} "
                             f"api={self.cfg['api_base']}")
                else:
                    self.log(f"resumed at turn {self.meta['turn']} ({len(self.items)} items)")
                status, summary = self.run_turn(interactive=False)
                self.finish(status, summary)
                return 1 if status in ("error", "stopped_usage_limit") else 0
            finally:
                self.close()

    def add_user_context(self, text: str) -> None:
        """Interactive, between turns: something the person shares without asking for a turn (e.g. `!command`).
        Raises SessionBusy while another Umivo process runs a turn of this session."""
        # Unlocked, this save could land inside another process's turn and replace what that turn had written.
        with self._session_lock():
            self.sync()
            self.load_transcript_if_edited(when="between turns")
            self.items.append(self.provider.user([{"type": "input_text", "text": text}]))
            self.journal("user", text=text, context_only=True)
            self.save_transcript()
            self.save_meta()

    def submit(self, text: str, images: list[dict[str, Any]] | None = None, clear_cancel: bool = True,
               on_cancel: Callable[[], None] | None = None) -> tuple[str, str]:
        """Interactive: add the person's message (and any images) and run one turn. Returns (status, summary or reply
        text). A turn the person stops is tidied here (*on_cancel*, by default interrupted()) before Cancelled or
        KeyboardInterrupt goes on to the caller."""
        with self._session_lock():
            try:
                self.sync()                 # first, so that a stop before the turn began tidies the session as it is
                if clear_cancel:
                    self.reset_cancel()
                self._check_cancel()
                self.load_transcript_if_edited(when="between turns")    # e.g. edited by the person with /context
                self.flush_notes()
                pending_ctx_len = getattr(self, "_pending_context_prefix_len", None)
                self._pending_context_prefix_len = None
                if isinstance(pending_ctx_len, int) and pending_ctx_len > 0:
                    self.meta["context_injected"] = True
                    self.meta["context_prefix_len"] = pending_ctx_len
                    self.meta["context_prefix_item"] = len(self.items)
                if self.cfg.get("cache_keepalive_adaptive_ev") is True:
                    prev_turn_end = float(self.meta.get("last_turn_end_at") or 0.0)
                    if prev_turn_end > 0.0:
                        turn_gap = now() - prev_turn_end
                        if 1.0 <= turn_gap <= 7200.0:
                            gaps = list(self.meta.get("turn_gaps_s") or [])
                            gaps.append(round(turn_gap, 1))
                            self.meta["turn_gaps_s"] = gaps[-10:]
                self.items.append(self.provider.user([{"type": "input_text", "text": text}, *(images or [])]))
                self.journal("user", text=text, images=sum(p.get("type") == "input_image" for p in images or []))
                self.meta["status"] = "running"
                self.save_transcript()
                self.save_meta()
                status, summary = self.run_turn(interactive=True)
            except (Cancelled, KeyboardInterrupt):
                # Saved while the lock is still held: once it is free another process may start a turn, and a save
                # from here after that would put this process's older transcript over that turn's.
                (on_cancel or self.interrupted)()
                raise
            self.meta["status"] = "idle" if status in ("replied", "done") else status
            self.meta["finish_summary"] = None if status in ("replied", "done") else summary
            if status in ("replied", "done") and self.cfg.get("cache_keepalive_adaptive_ev") is True:
                self.meta["last_turn_end_at"] = now()
            if status == "error":
                self.journal("turn_end", status=status, summary=summary)
            self.save_meta()
            return status, summary

    def interrupted(self) -> None:
        """The person stopped the turn. Close tool calls left without a result so the transcript stays valid.
        submit() calls this itself, under the session lock; call it only for a turn that did not go through it."""
        self.load_transcript_if_edited(when="mid-turn")
        self.journal("interrupt")
        self.meta["status"] = "idle"
        self.reset_cancel()
        if self.items:
            self.provider.pair_calls(self.items, "[interrupted by the user before this finished]")
            self.notes.append("[harness] the user interrupted your previous turn.")
            self.save_transcript()
            self.save_meta()

    def _cost_limit(self) -> tuple[str, str] | None:
        """The max_cost_usd stop, or None. An unknown price stops too: a limit that cannot be enforced must not
        quietly spend without it."""
        limit = self.cfg.get("max_cost_usd")
        if limit is None:
            return None
        if not self.meta.get("cost_known", True):
            return "stopped_max_cost", (f"max_cost_usd={limit} cannot be enforced: the price of "
                                        f"{self.cfg.get('model')!r} is unknown; set pricing_per_token")
        spent = float(self.meta.get("cost_usd") or 0.0) + float(self.meta.get("keepalive_cost_usd") or 0.0)
        if spent >= float(limit):
            return "stopped_max_cost", f"max_cost_usd={limit} reached"
        return None

    def run_turn(self, interactive: bool = False) -> tuple[str, str]:
        """Call the model and run its tools until the turn ends; returns (status, summary). A turn ends when the model
        replies without a tool call (summary = the reply; status "done" headless, "replied" interactive) or a stop
        condition is reached."""
        # Keep session-wide turn numbers while giving each run its own loop budget.
        start_turn = self.meta["turn"]
        empty_replies = 0
        stop_hook_retries = 0
        turn_edited_files: list[str] = []
        progress = _progress.Reminder() if self.cfg.get("progress_updates") is True else None
        doom_tracker = _DoomLoopTracker(self.cfg.get("doom_loop_threshold", 3))
        overflow_compacted = False
        compaction_reverted = False
        while True:
            m = self.meta
            max_turns = self.cfg.get("max_turns")
            if max_turns is not None and m["turn"] - start_turn >= int(max_turns):
                return "stopped_max_turns", f"max_turns={max_turns} reached"
            stop = self._cost_limit()
            if stop:
                return stop
            self._check_cancel()
            self.load_transcript_if_edited()
            self.flush_notes()
            pending = self.take_pending()
            if pending:
                for text, images in pending:
                    self.items.append(self.provider.user([{"type": "input_text", "text": text}, *images]))
                    self.journal("user", text=text, queued=True, images=len(images))
                    self.observe("delivered", text=text, images=images)
                self.save_transcript()
                self.save_meta()
            m["turn"] += 1
            if not overflow_compacted and not compaction_reverted and not self.compact_context():
                self.mask_old_observations()
            self.sync_plan_mode()
            stop = self._cost_limit()
            if stop:
                return stop
            if progress is not None:
                note = progress.note()
                if note:
                    self.append_note(note)
                    self.journal("progress_reminder", count=progress.sent)
                    self.save_transcript()
            self.observe("model_call", turn=m["turn"])
            # The overflow guard also needs measured input usage when a window is known.
            track_usage = self.cfg.get("context_window") or _compaction.settings(self.cfg)["enabled"]
            checkpoint = _compaction.usage_checkpoint(self) if track_usage else None
            try:
                resp = self.call_model()
            except ModelError as exc:
                # An effort validation error cannot be repaired by rewriting the conversation or dropping thinking.
                if exc.status == 400 and re.search(r"\beffort\b|\breasoning_effort\b", exc.body, re.I):
                    return "error", self.failure_text(exc)
                # HTTP 413 without token/context wording is a request-body byte cap (e.g. large base64 images
                # or a proxy limit), not a model context-window overflow. Strip attached images first so the
                # turn recovers automatically; never report a false token-window overflow if it still fails.
                payload_413 = (exc.status == 413
                               and exc.code != "context_length_exceeded"
                               and not re.search(r"context[_ ](?:length|window)|token", exc.body, re.I))
                if payload_413 and (_prune_old_browser_screenshots(self.items) or self.provider.strip_images(self.items)):
                    self.append_note("[harness] the API rejected the request as too large (HTTP 413), so "
                                     "previously attached images were removed from your transcript to reduce "
                                     "payload size. Resize or compress images before viewing them again. "
                                     "Error: " + exc.body[:1000])
                    self.journal("image_strip", error=exc.body[:1000])
                    self.save_transcript()
                    self.save_meta()
                    continue
                if _compaction.overflow(exc):
                    if not overflow_compacted and self.compact_context(force=True):
                        overflow_compacted = True
                        continue
                    if payload_413:
                        return "error", self.failure_text(exc)
                    window = f" of {int(self.cfg['context_window']):,}" if self.cfg.get("context_window") else ""
                    return "context_full", (f"the context no longer fits the model's window{window} tokens "
                                            f"(last request: {m['last_context_tokens']:,} tokens before this turn)")
                if (self._compaction_pending and exc.status == 400
                        and re.search(r"reasoning|encrypted|thinking|signature|thought|prefix_mismatch", exc.body, re.I)
                        and self.provider.strip_reasoning(self.items)):
                    # Try dropping stale reasoning from the kept compaction tail before discarding the summary.
                    self.append_note("[harness] the API rejected earlier reasoning items after compaction (HTTP 400), "
                                     "so they were removed from your transcript. Error: " + exc.body[:1000])
                    self.journal("reasoning_strip", error=exc.body[:1000])
                    self.save_transcript()
                    self.save_meta()
                    continue
                last_good = self.state_dir / "transcript.last_good.json"
                if self.edited_pending and exc.rejects_transcript_edit() and last_good.is_file():
                    try:
                        restored = _parse_transcript_items(last_good.read_bytes())
                    except Exception:  # noqa: BLE001
                        restored = None
                    if restored is not None:
                        tail = (self.items[self.edited_base_len:]
                                if self.edited_base_len is not None and self.edited_base_len <= len(self.items) else [])
                        self.items = restored + tail
                        was_compaction = self._compaction_pending
                        reason = f"HTTP {exc.status}" if exc.status in (400, 422) else "stream validation"
                        subject = "the compacted transcript" if was_compaction else "your edited transcript"
                        self.append_note(f"[harness] the API rejected {subject} ({reason}); "
                                         f"the last accepted transcript was restored. Error: {exc.body[:1500]}")
                        self.journal("transcript_revert", error=exc.body[:1500],
                                     **({"compaction": True} if was_compaction else {}))
                        self.edited_pending = False
                        self.edited_base_len = None
                        self._compaction_pending = False
                        self.meta.pop("cache_change_pending", None)
                        if was_compaction:
                            # Prevent an infinite threshold-compaction -> HTTP 400 -> revert -> compaction loop.
                            compaction_reverted = True
                        self.save_transcript()
                        self.save_meta()
                        continue
                if exc.status == 400 and UNPAIRED.search(exc.body) and self.repair_tool_pairs():
                    continue
                image_rejected = ((exc.status in (400, 422)
                                   and (re.search(r"\b(?:image|vision|multimodal)\b", exc.body, re.I)
                                        or image_input_error(exc.body)))
                                  or (exc.status == 200 and image_input_error(exc.body)))
                if image_rejected and self.provider.strip_images(self.items):
                    # A rejected image part poisons every later request, including crash resumes: drop the attachments
                    # and keep going rather than losing the run.
                    # strip_images already leaves the existing rejection marker in place of each image.
                    if exc.status in (400, 422):
                        self.append_note(f"[harness] the API rejected an attached image (HTTP {exc.status}), "
                                         "so every image attached so far was removed from your transcript. "
                                         "Inspect such files with bash before viewing them. Error: " + exc.body[:1000])
                    self.journal("image_strip", error=exc.body[:1000])
                    self.save_transcript()
                    self.save_meta()
                    continue
                if (exc.status == 400
                        and re.search(r"reasoning|encrypted|thinking|signature|thought|prefix_mismatch", exc.body, re.I)
                        and self.provider.strip_reasoning(self.items)):
                    # Encrypted reasoning only verifies for the model that produced it, e.g. after /model.
                    self.append_note("[harness] the API rejected earlier reasoning items (HTTP 400), so "
                                     "they were removed from your transcript. Error: " + exc.body[:1000])
                    self.journal("reasoning_strip", error=exc.body[:1000])
                    self.save_transcript()
                    self.save_meta()
                    continue
                if exc.code == USAGE_LIMIT_CODE:
                    return "stopped_usage_limit", ("Usage limit reached on your ChatGPT plan (or on Umivo's share "
                                                   f"of it). Manage usage: {_auth.USAGE_URL}")
                umivo_quota = self.umivo_quota_message(exc)
                if umivo_quota is not None:
                    return "stopped_usage_limit", umivo_quota
                return "error", self.failure_text(exc)
            except _auth.NeedLogin as exc:
                return "error", f"{exc}"
            self.edited_pending = False      # the API accepted what we sent
            self.edited_base_len = None
            self._compaction_pending = False
            self.meta.pop("compaction_pending", None)
            self.meta.pop("cache_change_pending", None)
            if resp.get("_steered"):
                self.steered(list(resp["_steered"]))
            self.account(resp)
            overflow_compacted = False
            compaction_reverted = False
            if checkpoint is not None:
                self.meta["compaction_usage"] = {**checkpoint, "tokens": m["last_context_tokens"]}
            self.save_meta()
            refused = self.handle_refusal(resp)
            if refused:
                self.save_transcript()
                self.save_meta()
                return "stopped_refusal", refused
            new_items, calls, reply = self.provider.digest(resp, bool(self.cfg.get("keep_reasoning_items", True)))
            finished = not calls and resp.get("status") != "incomplete"
            answer = reply
            if finished and self.provider.name == _providers.RESPONSES:
                answer = self.provider.final_reply(resp, reply)
            empty = finished and not answer.strip()
            # Keep activity visible even when the marked answer is blank and this request must be retried.
            if not empty or reply.strip():
                if progress is not None:
                    progress.observe(reply)
                if reply:
                    self.journal("assistant", text=reply)
            if empty:
                # A completed API request can still contain no answer. Retry without adding empty assistant turns
                # or extra harness notes to the context; the trace and usage keep every attempt.
                empty_replies += 1
                self.items.extend(item for item in new_items if item.get("role") == "user")
                self.save_transcript()
                self.save_meta()
                if empty_replies >= 3:
                    return "error", "the model returned no final answer in 3 consecutive responses without a tool call"
                self.log(f"model returned no final answer or tool calls; retrying in {RETRY_DELAY_S:g}s "
                         f"({empty_replies}/2)")
                self.observe("retry", reason="the model sent an empty reply", status=None, wait_s=RETRY_DELAY_S,
                             attempt=empty_replies, max_retries=2, layer="empty")
                self._sleep(RETRY_DELAY_S)
                continue
            empty_replies = 0
            self.items.extend(new_items)
            if calls:
                # Persist newly issued tool calls in a write-ahead file before running any tool so a hard crash
                # during even a single tool call still lets the restarted agent see and pair the call, while
                # leaving transcript.json untouched for tools that self-edit transcript.json mid-turn.
                write_json(self.state_dir / "inflight.json", {
                    "base_sha": self.transcript_sha,
                    "items": list(new_items),
                })
            if resp.get("status") == "incomplete":
                self.notes.append(f"[harness] the model response was cut off: {json.dumps(resp.get('incomplete_details'))}")
            if resp.get("input_transformations"):        # Anthropic: thinking blocks the API dropped (e.g. after edits)
                self.journal("input_transformations", entries=resp["input_transformations"])
            turn_images: list[tuple[str, bytes]] = []
            file_images: list[dict[str, Any]] = []
            parsed_calls: list[tuple[int, dict[str, Any], str | None, dict[str, Any], str | None]] = []
            enabled = {spec["name"] for spec in self.tools} if calls else set()
            for k, call in enumerate(calls, 1):
                name = call.get("name")
                if "native_video" in call:
                    parsed_calls.append((k, call, name, {}, None))
                    continue
                raw_args = call.get("arguments")
                try:
                    args = json.loads("{}" if raw_args is None or raw_args == "" else raw_args)
                except (json.JSONDecodeError, TypeError) as exc:
                    args, pre_err = {}, f"{name}: arguments are not valid JSON ({exc})"
                else:
                    pre_err = call.get("invalid") or normalize_arguments(name, args)
                    if not pre_err and name in REQUIRED_ARGS and name not in enabled:
                        pre_err = f"{name}: tool disabled or unavailable in this session; nothing was run"
                parsed_calls.append((k, call, name, args, pre_err))

            parallel_tools = {
                "generate_image": (self._run_generate_image_core, 4),
                "web_search": (self._run_web_search_core, 5),
            }
            idx = 0
            failed_edit = False
            while idx < len(parsed_calls):
                self._check_cancel()
                end = idx
                while (end < len(parsed_calls) and parsed_calls[end][2] in parallel_tools
                       and parsed_calls[end][4] is None):
                    end += 1
                if end - idx >= 2:
                    batch = [(str(name), call, args) for _, call, name, args, _ in parsed_calls[idx:end]]
                    for p_name, _call, b_args in batch:
                        m["tool_calls"] += 1
                        shown = _display_args(p_name, b_args)
                        self.journal("tool_call", tool=p_name, args=json.dumps(shown, ensure_ascii=False))
                        self.observe("tool_start", name=p_name, args=shown, output=None)
                    batch_results = self._run_parallel_tool_batch(batch, parallel_tools)
                    for (p_name, b_call, b_args), (result, jfields) in zip(batch, batch_results):
                        if isinstance(result, str):
                            result = self._mask_text(result)
                        self.journal("tool_result", **jfields)
                        self.items.append(self.provider.tool_result(b_call.get("call_id"), result))
                        self.observe("tool_end", name=p_name, args=_display_args(p_name, b_args), result=result)
                        loop_hit = doom_tracker.observe(p_name, b_args, result)
                        if loop_hit is not None:
                            repeats, loop_reason = loop_hit
                            self.journal("tool_repetition", tool=p_name, repeats=repeats, reason=loop_reason)
                    idx = end
                    if idx < len(parsed_calls):
                        self.load_transcript_if_edited(when="mid-turn")
                        self.save_transcript(good=False)
                        self.save_meta()
                    continue

                k, call, name, args, result = parsed_calls[idx]
                idx += 1
                if "native_video" in call:
                    read = call["native_video"]
                    reply_item = _providers.media.result(self.h, self.items, read, self._check_cancel)
                    self.items.append(reply_item)
                    self.journal("video_read", operation=name, start=read.get("start_seconds"),
                                 end=read.get("end_seconds"), ok=isinstance(reply_item["output"], dict))
                    if idx < len(parsed_calls):
                        self.load_transcript_if_edited(when="mid-turn")
                        self.save_transcript(good=False)
                        self.save_meta()
                    continue
                m["tool_calls"] += 1
                output_path = str(self.out_path(k)) if name == "bash" and result is None else None
                shown = _display_args(name, args)
                self.journal("tool_call", tool=name, args=json.dumps(shown, ensure_ascii=False),
                             **({"output": output_path} if output_path else {}))
                # output: where a bash command's output is being written, for a display to show it as it comes
                self.observe("tool_start", name=name, args=shown, output=output_path)
                self._last_file_edit_info = None
                if result is None:
                    try:
                        if name == "bash":
                            result = self.tool_bash(args, k)
                        elif name == "generate_image":
                            result = self.tool_generate_image(args, k)
                        elif name == "web_search":
                            result = self.tool_web_search(args, k)
                        elif name == "file_edit":
                            result = self.tool_file_edit(args, k, file_images)
                        elif name == "browser":
                            result, shots = self.tool_browser(args, k)
                            turn_images.extend(shots)
                        else:
                            result = f"unknown tool {name}"
                    except Cancelled:
                        raise
                    except Exception as exc:  # noqa: BLE001  -- a tool error is the model's to see, not a crash
                        result = self._mask_text(f"{name}: the tool call failed ({exc.__class__.__name__}: {exc})")
                        self.journal("tool_error", tool=name, error=result[:3000])
                if isinstance(result, str):
                    result = self._mask_text(result)
                call_id = call.get("call_id")
                if name == "bash" and output_path and isinstance(call_id, str) and call_id:
                    self._output_paths[call_id] = output_path
                    if self.remote is not None and self._last_bash_remote_uploaded:
                        self._remote_uploaded_outputs[call_id] = (
                            f"{self.remote_session()}/outputs/{Path(output_path).name}"
                        )
                self.items.append(self.provider.tool_result(call_id, result))
                self.observe("tool_end", name=name, args=shown, result=result)
                edit_meta = self._last_file_edit_info if name == "file_edit" else None
                self._last_file_edit_info = None
                # Shell calls can be independent. Keep their results, but flag a stale verification.
                if (name == "file_edit" and not edit_meta and isinstance(args, dict)
                        and str(args.get("action")).strip().lower() in ("edit", "write")):
                    failed_edit = True
                elif name == "bash" and failed_edit:
                    self.notes.append(
                        "[harness] An earlier edit failed. The shell command ran without that change."
                    )
                    failed_edit = False
                if (isinstance(edit_meta, dict)
                        and edit_meta.get("action") in ("edit", "write")
                        and not edit_meta.get("no_op")):
                    rel_edited = str(edit_meta.get("rel_path") or edit_meta.get("path") or "").strip()
                    if rel_edited and rel_edited not in turn_edited_files:
                        turn_edited_files.append(rel_edited)
                loop_hit = doom_tracker.observe(str(name or ""), args, result, edit_meta=edit_meta)
                if loop_hit is not None:
                    repeats, loop_reason = loop_hit
                    self.journal("tool_repetition", tool=str(name or ""), repeats=repeats, reason=loop_reason)
                if idx < len(parsed_calls):
                    self.load_transcript_if_edited(when="mid-turn")
                    self.save_transcript(good=False)
                    self.save_meta()
            # All tool results must precede any user image parts on every wire protocol.
            if file_images:
                self.items.extend(file_images)
                m["images"] = int(m.get("images") or 0) + len(file_images)
            if turn_images:
                # Screenshots are already compressed compactly on ingest, so append without mutating earlier
                # messages (which preserves the prefix KV cache; HTTP 413 fallback still prunes if needed).
                img_parts: list[dict[str, Any]] = []
                labels: list[str] = []
                for lbl, raw_img in turn_images:
                    part = image_part(raw_img)
                    if part is not None:
                        img_parts.append(part)
                        labels.append(lbl)
                if img_parts:
                    note_txt = f"[harness] Browser screenshot(s) ({', '.join(labels)}):"
                    self.items.append(self.provider.user([{"type": "input_text", "text": note_txt}, *img_parts]))
                    m["images"] = int(m.get("images") or 0) + len(img_parts)
            self.load_transcript_if_edited(when="mid-turn")   # edited through bash during this turn: keep the edit
            self.flush_notes()                                 # so transcript.json is exactly what the next call sends
            if self.cfg.get("status_line", True):
                self.append_note(self.status_line())
            self.save_transcript()
            self.save_meta()
            self.log(self.status_line()[10:] + f" | {len(calls)} tool calls | {len(self.items)} items")
            # A reply cut off by the output limit is not the model's decision to stop: it gets another call.
            if finished:
                if self.stop_check_hook is not None and stop_hook_retries < MAX_STOP_HOOK_RETRIES:
                    is_cfg = getattr(self.stop_check_hook, "_is_configured", None)
                    if is_cfg is None or is_cfg():
                        payload = {
                            "turn": m["turn"],
                            "reply": answer[:2000],
                            "modified_files": self._compaction_modified_files(),
                            "edited_files": list(turn_edited_files),
                            "attempt": stop_hook_retries + 1,
                        }
                        try:
                            stop_err = self.stop_check_hook(payload)
                        except Cancelled:
                            raise
                        except Exception as exc:  # noqa: BLE001
                            self.log(f"stop_check hook failed ({exc})")
                            stop_err = None
                        self._check_cancel()
                        if isinstance(stop_err, str) and stop_err.strip():
                            stop_hook_retries += 1
                            detail = self._mask_text(stop_err.strip())[:1000]
                            self.append_note(
                                f"[harness] Stop verification hook failed "
                                f"(attempt {stop_hook_retries}/{MAX_STOP_HOOK_RETRIES}): {detail}\n"
                                "Fix the reported issue before giving your final reply."
                            )
                            self.journal("stop_check_failed", attempt=stop_hook_retries, detail=detail)
                            self.observe("stop_check_failed", attempt=stop_hook_retries, detail=detail)
                            self.save_transcript()
                            self.save_meta()
                            continue
                return ("replied" if interactive else "done"), answer


def main() -> int:
    agent = Agent()
    try:
        return agent.run()
    except SystemExit:
        raise
    except SessionBusy as exc:
        # Another process owns the session. Its files are current; this process loaded nothing to save.
        agent.log(f"not started: {exc}")
        return 2
    except BaseException:  # noqa: BLE001
        tb = traceback.format_exc()
        agent.log("crash:\n" + tb)
        agent.meta["status"] = "error"
        agent.meta["crashes"] += 1
        agent.meta["finish_summary"] = "harness process crashed; see .state/last_error.txt"
        if agent.state_loaded:
            try:
                agent.save_transcript(good=False)
                agent.save_meta()
            except Exception:  # noqa: BLE001
                pass
        _osutil.atomic_write_bytes(agent.state_dir / "last_error.txt", tb.encode("utf-8", "backslashreplace"))
        return 1
    finally:
        agent.close()


if __name__ == "__main__":
    sys.exit(main())
