"""Model providers: how the transcript is sent to an API and how the reply is added back to it.

Each provider keeps the transcript in its own API's native format, so what the model edits in transcript.json is what
is sent. The agent loop only uses this interface:

  user(parts)                 a user message from Responses-style parts (input_text / input_image)
  note(text)                  a harness note or status line; add_note(agent, text) appends one where the API allows
  tool_result(call_id, text)  the result of one tool call
  digest(resp)                (items to append, tool calls, reply text) from a normalized response
  open_calls(items)           call IDs that have no result yet (after an interrupt)
  pair_calls(items, text)     give every call without a result an error result in place (after a crash); returns count
  strip_images / strip_reasoning(items)   recoveries after the API rejects an image or a reasoning item
  send(agent, token, kind)    one model call; returns the normalized response or raises

A normalized response is a dict with "output" (provider-native output), "usage" in the Responses shape
(input_tokens incl. cached, input_tokens_details.cached_tokens / cache_write_tokens, output_tokens), "status"
("completed" or "incomplete"), "incomplete_details" and "model".

Standard library only, except the Anthropic provider, which imports the official `anthropic` SDK when it is used.
"""
from __future__ import annotations

import base64
import datetime as _dt
import gzip
import hashlib
import http.client
import json
import math
import os
import re
import select
import socket
import ssl
import stat
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Callable, Iterator

_ORIG_PATH_OPEN = Path.open
MAX_MATERIALIZED_IMAGE_BYTES = 20 * 1024 * 1024
MAX_HTTP_ERROR_BYTES = 65536
MAX_JSON_RESPONSE_BYTES = 64 * 1024 * 1024

try:                                   # imported as umivo.runtime.providers
    from . import media
    from . import auth as _auth
    from . import osutil as _osutil
    from .calltrace import mark_cache_points
except ImportError:                    # run as a script (container mode)
    import media  # noqa: E402
    import auth as _auth  # noqa: E402
    import osutil as _osutil  # noqa: E402
    from calltrace import mark_cache_points  # noqa: E402

COPILOT = "copilot"
RESPONSES, ANTHROPIC, CHAT = "openai-responses", "anthropic", "openai-chat"


def _anthropic_cache_control(ttl: str | None) -> dict[str, str]:
    control = {"type": "ephemeral"}
    if ttl:
        control["ttl"] = ttl
    return control


class StreamFailure(Exception):
    """The stream reported a failure (`response.failed` or an `error` event) after the HTTP 200."""

    def __init__(self, code: str | None, body: str, retry_after: float | None = None):
        super().__init__(f"{code or 'error'}: {body[:2000]}")
        self.code = code
        self.body = body
        self.retry_after = retry_after
        if retry_after is None:
            try:
                data = json.loads(body)
                if isinstance(data, dict):
                    err = data.get("error")
                    error = err if isinstance(err, dict) else data
                    self.retry_after = _retry_after({"Retry-After": float(error["retry_after_ms"]) / 1000})
            except (ValueError, TypeError, KeyError, AttributeError):
                pass


class StreamInterrupted(Exception):
    """The stream ended before its final event; the request did not succeed."""


class StreamStalled(TimeoutError):
    """The connection stayed alive on keep-alives, but no part of the reply came within the idle limit."""


def iter_sse(lines: Any) -> Iterator[tuple[str | None, str]]:
    """(event, data) pairs from a server-sent-events byte stream."""
    event: str | None = None
    data: list[str] = []
    for raw in lines:
        line = raw.decode("utf-8", "replace").rstrip("\r\n")
        if not line:
            if data:
                yield event, "\n".join(data)
            event, data = None, []
            continue
        if line.startswith(":"):
            continue
        field, _, value = line.partition(":")
        value = value[1:] if value.startswith(" ") else value
        if field == "event":
            event = value
        elif field == "data":
            data.append(value)
    if data:
        yield event, "\n".join(data)


class _ResponseItems:
    """A replayed done event replaces the item at that index, within one response only."""

    def __init__(self) -> None:
        self.items: dict[tuple[int, bool], dict[str, Any]] = {}

    def add(self, event: dict[str, Any]) -> None:
        raw = event.get("output_index")
        idx: int | None = None
        if raw is not None and not isinstance(raw, bool):
            try:
                idx = int(raw)
            except (TypeError, ValueError):
                idx = None
        # A missing index gives arrival order, not an identity that can replace an indexed item.
        position = len(self.items) if idx is None else idx
        self.items[position, idx is not None] = event["item"]

    def finish(self, event: dict[str, Any]) -> dict[str, Any]:
        raw_resp = event.get("response")
        final = dict(raw_resp) if isinstance(raw_resp, dict) else {}
        if self.items:
            final["output"] = [self.items[key] for key in sorted(self.items, key=lambda k: k[0])]
        return final


class _RepetitionDetector:
    """Detect exact periodic tails without imposing a length limit on useful output."""

    _MAX_PERIOD = 2048
    _WINDOW = 8 * _MAX_PERIOD
    _STEP = 256

    def __init__(self) -> None:
        self._tails: dict[Any, str] = {}

    def feed(self, piece: Any, channel: Any = "text") -> bool:
        if not isinstance(piece, str) or not piece:
            return False
        buf = self._tails.get(channel, "")
        # Check at fixed character boundaries, including inside large SSE frames.
        offset = 0
        while offset < len(piece):
            take = self._STEP - len(buf) % self._STEP
            buf = (buf + piece[offset:offset + take])[-self._WINDOW:]
            offset += take
            if len(buf) >= 2048 and len(buf) % self._STEP == 0 and self._loops(buf):
                return True
        self._tails[channel] = buf
        return False

    def _loops(self, buf: str) -> bool:
        # Allow overlapping anchors (even a single repeated token). Check the
        # entire run, not just common line endings in otherwise distinct code.
        anchor = buf[-64:]
        end = len(buf) - 1
        for _ in range(8):
            pos = buf.rfind(anchor, max(0, len(buf) - 64 - self._MAX_PERIOD), end)
            if pos < 0:
                break
            period = len(buf) - 64 - pos
            # Padding, separators and runs of zeros are common in valid files.
            span = max(8192 if len(set(anchor)) < 4 else 2048, 8 * period)
            if len(buf) >= span and buf[-span:-period] == buf[period - span:]:
                return True
            end = pos + 63
        return False

    def response_event(self, kind: str, data: dict[str, Any]) -> None:
        if kind == "response.created":
            self._tails.clear()
        elif kind in ("response.output_text.delta", "response.reasoning_text.delta",
                      "response.reasoning_summary_text.delta", "response.function_call_arguments.delta",
                      "response.custom_tool_call_input.delta", "response.refusal.delta"):
            key = (kind, str(data.get("output_index", data.get("item_id", 0))))
            if self.feed(data.get("delta"), key):
                raise _repetition_error()


def _repetition_error() -> StreamFailure:
    return StreamFailure(
        "repetition_loop",
        json.dumps({"error": {"code": "repetition_loop", "message": "model entered a streaming repetition loop"}}),
    )


def read_stream(lines: Any, listener: Callable[[str, dict[str, Any]], Any] | None = None) -> dict[str, Any]:
    """Assemble a streamed Responses API call into the response object a non-streamed call returns.
    Output items come from `response.output_item.done` (complete items, including encrypted reasoning); the final
    `response.completed` (or `response.incomplete`) supplies status and usage. Anything else is a failure."""
    items = _ResponseItems()
    rep = _RepetitionDetector()
    for event, data in iter_sse(lines):
        if data.strip() == "[DONE]":
            break
        try:
            d = json.loads(data)
        except json.JSONDecodeError:
            continue
        if not isinstance(d, dict):
            continue
        kind = str(d.get("type") or event or "")
        rep.response_event(kind, d)
        if listener:
            listener(kind, d)
        if kind == "response.output_item.done" and isinstance(d.get("item"), dict):
            items.add(d)
        elif kind in ("response.completed", "response.incomplete"):
            return items.finish(d)
        elif kind == "response.failed":
            raw_resp = d.get("response")
            err = raw_resp.get("error") if isinstance(raw_resp, dict) and isinstance(raw_resp.get("error"), dict) else {}
            raise StreamFailure(err.get("code"), json.dumps({"error": err}))
        elif kind == "error":
            err = d.get("error") if isinstance(d.get("error"), dict) else {}
            raise StreamFailure(d.get("code") or err.get("code"), data)
    raise StreamInterrupted("the stream ended before response.completed")


def check_json_reply(data: Any, complete: Callable[[dict[str, Any]], bool]) -> dict[str, Any]:
    """A non-streamed reply that came with HTTP 200. Some services (gateways, compatible APIs) report failures in a
    200 body, or a connection cut short leaves a body that parses but is not a finished response: an "error" body is
    a StreamFailure, anything *complete* does not accept a StreamInterrupted, so the call is retried rather than a
    partial reply kept in the transcript."""
    if not isinstance(data, dict):
        raise StreamInterrupted(f"the API returned {type(data).__name__} instead of a response object")
    if data.get("error"):
        err = data["error"] if isinstance(data["error"], dict) else {"message": str(data["error"])}
        raise StreamFailure(err.get("code") or err.get("type"), json.dumps({"error": err}))
    if not complete(data):
        raise StreamInterrupted("the API returned an unfinished response: " + json.dumps(data)[:500])
    return data


class HTTPStatusError(Exception):
    """An API answered with an error status. call_model turns it into a ModelError and decides on retries."""

    def __init__(self, status: int, body: str, retry_after: float | None = None) -> None:
        super().__init__(f"HTTP {status}")
        self.status, self.body, self.retry_after = status, body, retry_after


def _retry_after(headers: Any) -> float | None:
    raw = headers.get("Retry-After") if headers else None
    if raw is None and headers:
        raw = headers.get("retry-after")
    if raw is None:
        return None
    try:
        seconds = float(raw)
    except (TypeError, ValueError):
        try:
            dt = parsedate_to_datetime(str(raw))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=_dt.timezone.utc)
            seconds = dt.timestamp() - time.time()
        except (TypeError, ValueError, OverflowError):
            return None
    return max(0.0, seconds) if math.isfinite(seconds) else None


def response_timeout(agent: Any) -> float:
    value = agent.cfg.get("stream_idle_timeout_ms")
    ms = _auth._as_finite_float(120000 if value is None else value, default=120000.0) if not isinstance(value, bool) else 120000.0
    return max(0.001, ms / 1000.0)


# A model can be quiet for minutes while the service shows it is alive: Claude thinking with the thinking text omitted
# sends nothing but pings until the block is signed, and a long tool argument is held back until it is whole. So a
# connection with keep-alives gets several times the silent one's limit, enough for any reply, but not forever.
KEEPALIVE_GRACE = 4


def stall_timeout(agent: Any) -> float:
    """Seconds a stream may carry keep-alives without any part of the reply."""
    return response_timeout(agent) * KEEPALIVE_GRACE


def image_mime(data: bytes) -> str:
    """Supported image MIME sniffed from the leading bytes, or "" when the payload is not one.

    The extension is not evidence: a .png that is an HTML error page, a truncated download or a placeholder will be
    rejected by the API for the whole request, and because the part stays in the transcript every later turn (and every
    crash resume) fails the same way. Sniffing keeps a bad file a tool error the model can see and work around."""
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return ""


def _data_url(url: str) -> tuple[str, str] | None:
    """(media type, base64 data) from a data: URL."""
    if not url.startswith("data:") or ";base64," not in url:
        return None
    head, data = url[5:].split(";base64,", 1)
    return head, data


def _text(parts: Any) -> str:
    if isinstance(parts, str):
        return parts
    if not isinstance(parts, list):
        return ""
    return "".join(t for p in parts if isinstance(p, dict)
                   and p.get("type") in ("text", "output_text") and isinstance((t := p.get("text")), str))


def _string_arguments(value: Any) -> str:
    """Tool arguments as the JSON string the rest of the harness expects: some OpenAI-compatible
    servers (llama.cpp, Ollama) send them already parsed."""
    if isinstance(value, str):
        return value
    if isinstance(value, (dict, list)):
        return json.dumps(value)
    return "" if value is None else str(value)


IMAGE_REMOVED = "[harness] an attached image was removed because the API rejected it as invalid image data]"


def cache_read_tokens(usage: dict[str, Any]) -> int | None:
    """Return the greatest reported cache-read alias without counting duplicate aliases twice."""
    counts = [usage.get(key) for key in
              ("prompt_cache_hit_tokens", "cache_read_input_tokens", "cache_read_tokens", "cached_tokens")]
    for key in ("input_tokens_details", "prompt_tokens_details"):
        details = usage.get(key)
        if isinstance(details, dict):
            counts.extend(details.get(alias) for alias in ("cached_tokens", "cache_read_tokens",
                                                            "cache_read_input_tokens"))
    return max((n for n in counts if type(n) is int and n >= 0), default=None)


def cache_write_tokens(usage: dict[str, Any]) -> int | None:
    """Normalize cache-write aliases from OpenAI-compatible gateways and Anthropic-style relays."""
    counts = [usage.get(key) for key in ("cache_write_tokens", "cache_creation_input_tokens")]
    for key in ("input_tokens_details", "prompt_tokens_details"):
        details = usage.get(key)
        if isinstance(details, dict):
            counts.extend(details.get(alias) for alias in ("cache_write_tokens", "cache_creation_tokens",
                                                            "cache_creation_input_tokens"))
    return max((n for n in counts if type(n) is int and n >= 0), default=None)


def _session_uuid(session_id: Any) -> str:
    """Canonical hyphenated UUID for session affinity headers and prompt_cache_key."""
    s = str(session_id or "")
    try:
        return str(uuid.UUID(s))
    except ValueError:
        return s


_CONTEXT_END_RE = re.compile(
    r"\n</(?:environment|user_instructions|project_instructions|skills|mcp_servers|mcp|current_date)>\n</context>\n\n"
)


# ----------------------------------------------------------------------------------------------------------------- #
def _canonical_schema(obj: Any) -> Any:
    """Recursively sort dict keys while preserving list ordering for deterministic tool JSON prefixes."""
    if isinstance(obj, dict):
        return {k: _canonical_schema(obj[k]) for k in sorted(obj)}
    if isinstance(obj, list):
        return [_canonical_schema(v) for v in obj]
    return obj


class Responses:
    """OpenAI Responses API (also the ChatGPT sign-in route). The transcript is the `input` item list."""

    name = RESPONSES
    api_base = "https://api.openai.com/v1"
    api_key_env = "OPENAI_API_KEY"

    def user(self, parts: list[dict[str, Any]]) -> dict[str, Any]:
        return {"type": "message", "role": "user", "content": parts}

    def note(self, text: str) -> dict[str, Any]:
        return {"type": "message", "role": "developer", "content": [{"type": "input_text", "text": text}]}

    def add_note(self, agent: Any, text: str) -> None:
        agent.items.append(self.note(text))

    @staticmethod
    def _unpaired_calls(items: list[dict[str, Any]]) -> dict[int, list[tuple[str, Any]]]:
        """Map each insertion point in *items* to unanswered `(call_type, call_id)` pairs in call order."""
        kinds = ("function_call", *media.CALLS)
        outputs = ("function_call_output", *media.OUTPUTS)
        active: list[tuple[str, Any]] = []
        seen_output = False
        missing: dict[int, list[tuple[str, Any]]] = {}

        def flush(pos: int) -> None:
            nonlocal seen_output
            if active:
                missing.setdefault(pos, []).extend(active)
                active.clear()
            seen_output = False

        for idx, it in enumerate(items):
            t = it.get("type") if isinstance(it, dict) else None
            if t in kinds:
                if seen_output and active:
                    flush(idx)
                seen_output = False
                active.append((t, it.get("call_id")))
            elif t in outputs:
                seen_output = True
                cid = it.get("call_id")
                for pos, (c_type, c_id) in enumerate(active):
                    if c_id == cid and c_type + "_output" == t:
                        active.pop(pos)
                        break
            elif t == "reasoning" and not seen_output:
                continue
            else:
                flush(idx)
        flush(len(items))
        return missing

    def pair_calls(self, items: list[dict[str, Any]], text: str) -> int:
        """Each output goes after the run of calls and outputs its call belongs to."""
        missing = self._unpaired_calls(items)
        if not missing:
            return 0
        out: list[dict[str, Any]] = []
        added = 0
        for idx in range(len(items) + 1):
            for c_type, cid in missing.get(idx, ()):
                item: dict[str, Any] = {"type": c_type + "_output", "call_id": cid, "output": text}
                if c_type in media.CALLS:
                    item.update(execution="client", status="completed")
                out.append(item)
                added += 1
            if idx < len(items):
                out.append(items[idx])
        items[:] = out
        return added

    def tool_result(self, call_id: str, output: str) -> dict[str, Any]:
        return {"type": "function_call_output", "call_id": call_id, "output": output}

    def digest(self, resp: dict[str, Any], keep_reasoning: bool = True) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str]:
        kept: list[dict[str, Any]] = []
        calls: list[dict[str, Any]] = []
        text_parts: list[str] = []
        for it in resp.get("output") or []:
            if not isinstance(it, dict):
                continue
            t = it.get("type")
            if t == "reasoning":
                if keep_reasoning and it.get("encrypted_content"):
                    kept.append({k: it[k] for k in ("type", "id", "summary", "encrypted_content", "content") if k in it})
            elif t == "message" and it.get("role") == "user":     # steered in mid-turn: the person's words
                kept.append(it)
            elif t == "message":
                msg = {"type": "message", "role": it.get("role", "assistant"), "id": it.get("id"),
                       "content": it.get("content", [])}
                if isinstance(it.get("phase"), str) and it["phase"]:
                    msg["phase"] = it["phase"]
                kept.append(msg)
                text_parts.append(_text(it.get("content")))
            elif t in media.CALLS and it.get("execution") == "client" and it.get("call_id"):
                kept.append(it)
                calls.append({"name": t, "call_id": it["call_id"], "native_video": it})
            elif t == "function_call":
                fc = {k: it[k] for k in ("type", "id", "call_id", "name", "arguments") if k in it}
                if "arguments" in fc and not isinstance(fc["arguments"], str):
                    fc["arguments"] = _string_arguments(fc["arguments"]) or "{}"
                kept.append(fc)
                calls.append({"call_id": it.get("call_id"), "name": it.get("name"),
                              "arguments": _string_arguments(it.get("arguments")) or "{}"})
            else:
                kept.append(it)
        return kept, calls, "".join(text_parts)

    @staticmethod
    def final_reply(resp: dict[str, Any], fallback: str) -> str:
        # A steered turn can contain several responses separated by a user message.
        if resp.get("status") != "completed" or resp.get("_steered"):
            return fallback
        parts = [_text(item.get("content")) for item in resp.get("output") or []
                 if isinstance(item, dict) and item.get("type") == "message"
                 and item.get("role", "assistant") == "assistant"
                 and item.get("phase") == "final_answer"]
        return "".join(parts) if parts else fallback

    def open_calls(self, items: list[dict[str, Any]]) -> list[str]:
        return [cid for group in self._unpaired_calls(items).values() for _, cid in group]

    def strip_images(self, items: list[dict[str, Any]]) -> int:
        removed = 0
        for it in items:
            content = it.get("content")
            if not isinstance(content, list):
                continue
            kept: list[dict[str, Any]] = []
            for part in content:
                if isinstance(part, dict) and part.get("type") == "input_image":
                    removed += 1
                    kept.append({"type": "input_text", "text": IMAGE_REMOVED})
                else:
                    kept.append(part)
            it["content"] = kept
        return removed

    def strip_reasoning(self, items: list[dict[str, Any]]) -> int:
        kept = [it for it in items if it.get("type") != "reasoning"]
        removed = len(items) - len(kept)
        items[:] = kept
        return removed

    # Output items go back without their IDs: with store=false nothing refers to them, and an
    # upstream that pools connections rejects an ID minted on another connection
    # ("input item ID does not belong to this connection", 2 of 6 replays of one request, 0 of 6 without IDs).
    UNSENT_ID = ("message", "reasoning", "function_call")

    @staticmethod
    def sendable(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """What of the transcript can go out. With store=false a reasoning item verifies only by its encrypted content,
        so one without it (cut off, or written by hand) would fail every later request; it stays in the transcript."""
        return [it for it in items if not (isinstance(it, dict) and it.get("type") == "reasoning"
                                           and not it.get("encrypted_content"))]

    # Core wire fields that request_extra may never overwrite in Responses.body().
    _PROTECTED_EXTRA_KEYS = frozenset({"model", "instructions", "input", "tools", "functions", "store", "stream",
                                       "parallel_tool_calls", "service_tier"})

    @staticmethod
    def _sends_session_id_header(api_base: str, kind: str) -> bool:
        """Issue #478 / PR #487: underscore header names (`session_id`) are rejected with HTTP 400 by strict proxies
        such as Envoy Gateway by default. Send `session_id` to OpenAI/ChatGPT, Umivo/TeamoRouter gateways, and local
        loopback servers; other third-party gateways receive RFC-safe hyphenated `X-Session-ID` plus `prompt_cache_key`."""
        if kind == "chatgpt":
            return True
        host = (urllib.parse.urlparse(str(api_base or "")).hostname or "").lower()
        return (
            _auth.is_umivo_host(host)
            or host in ("api.openai.com", "127.0.0.1", "localhost", "::1", "teamorouter.com")
            or host.endswith(".teamorouter.com")
        )

    @staticmethod
    def _split_project_context(items: list[dict[str, Any]],
                               prefix_len: Any = None) -> tuple[str | None, list[dict[str, Any]]]:
        """Issue #627: split the generated `<context>...</context>` block and the user's question into two
        consecutive outgoing user messages without mutating `transcript.json`. Returns `(fixed_context, wire_items)`
        on a clean boundary match, or `(None, items)` when no safe boundary is present."""
        if not items or not isinstance(items[0], dict):
            return None, items
        first = items[0]
        if first.get("type") != "message" or first.get("role") != "user":
            return None, items
        content = first.get("content")
        if not isinstance(content, list) or not content or not isinstance(content[0], dict):
            return None, items
        part0 = content[0]
        if part0.get("type") != "input_text" or not isinstance(part0.get("text"), str):
            return None, items
        raw = part0["text"]
        cut: int | None = None
        if isinstance(prefix_len, int) and not isinstance(prefix_len, bool) and 0 < prefix_len <= len(raw):
            head = raw[:prefix_len]
            if head.startswith("<context>\n") and head.endswith("\n</context>\n\n"):
                cut = prefix_len
        elif raw.startswith("<context>\n<environment>\n"):
            m = _CONTEXT_END_RE.search(raw)
            if m:
                cut = m.end()
        if cut is None:
            return None, items
        fixed_context = raw[:cut].rstrip("\n")
        question = raw[cut:]
        extra_parts = list(content[1:])
        if not question and not extra_parts:
            return None, items
        ctx_msg = {"type": "message", "role": "user", "content": [{"type": "input_text", "text": fixed_context}]}
        q_content: list[dict[str, Any]] = []
        if question:
            q_content.append({"type": "input_text", "text": question})
        q_content.extend(extra_parts)
        q_msg = {"type": "message", "role": "user", "content": q_content}
        return fixed_context, [ctx_msg, q_msg, *items[1:]]

    def body(self, agent: Any, plan: bool) -> dict[str, Any]:
        cfg = agent.cfg
        raw_items = self.sendable(agent.items)
        full_items = getattr(agent, "_full_items", None)
        has_video = media.supported(cfg) and (
            bool(media.video_ids(raw_items))
            or (bool(getattr(agent, "_cache_fork", False)) and bool(full_items) and bool(media.video_ids(full_items)))
        )
        if not media.supported(cfg):
            raw_items = media.without_recordings(raw_items)
        elif not has_video:
            raw_items = [it for it in raw_items if it.get("type") not in media.CALLS + media.OUTPUTS]
        items = [{k: v for k, v in it.items() if k != "id"} if it.get("type") in self.UNSENT_ID and "id" in it else it
                 for it in raw_items]
        # Non-fork compaction summaries keep top-level `instructions`; cache-safe forks reuse the exact live wire prefix.
        standalone_compact = bool(getattr(agent, "_compacting", False)) and not bool(getattr(agent, "_cache_fork", False))
        # Issue #627: on stateless non-ChatGPT Responses endpoints, split the fixed `<context>` block from the
        # user's question on the wire so prefix-addressed caches (e.g. DeepSeek) can share `<context>` cleanly
        # across chats without mutating `transcript.json`. Always keep `prompt_cache_key` pinned to the session's
        # own UUID from Turn 1 onward: GPT-6.3 Astra / OpenAI Responses shard cache strictly by `prompt_cache_key`,
        # so switching `project_uuid -> session_uuid` between Turn 1 and Turn 2 caused a guaranteed 0% miss on Turn 2
        # (whereas constant `session_uuid` hits 97.3-99.2% immediately on Turn 2 and keeps parallel chats isolated).
        if not plan and not standalone_compact and bool(cfg.get("prompt_cache_key", True)) and bool(cfg.get("project_cache_prefix", True)):
            _, items = self._split_project_context(items, agent.meta.get("context_prefix_len"))
        # Issue #582: on GPT-6.2/6.3 Responses endpoints, top-level `instructions` sits outside cacheable prefix
        # breakpoints (0% cached on follow-up turns). Sending fixed instructions as the initial `developer` message
        # in outgoing `input[]` with `instructions: ""` caches 84-99.8% across GPT-6.3 Astra, GPT-6.2 Sol, and MiniMax
        # while keeping `agent.items` / `transcript.json` untouched. ChatGPT sign-in (`plan=True`) and standalone
        # compaction summaries keep top-level `instructions`.
        use_dev_instructions = (
            not plan
            and not standalone_compact
            and bool(cfg.get("cache_instructions_in_input", True))
            and bool(agent.prompt)
        )
        wire_instructions = "" if use_dev_instructions else agent.prompt
        wire_input = [self.note(agent.prompt), *items] if use_dev_instructions else items
        effort = str(cfg.get("reasoning_effort") or "medium").strip().lower()
        reasoning_off = effort in ("none", "off")
        body: dict[str, Any] = {
            "model": deployment(cfg["model"], cfg.get("accounts")), "instructions": wire_instructions, "input": wire_input,
            "tools": [_canonical_schema(t) for t in agent.tools],
            "parallel_tool_calls": bool(cfg.get("parallel_tool_calls", True)),
            "reasoning": {"effort": "none" if reasoning_off else effort},
            "store": False,
            "stream": bool(cfg.get("stream", True)) or plan,       # a ChatGPT sign-in requires streaming
        }
        if has_video:
            body["tools"] = [*body["tools"], {"type": "video_read", "execution": "client"}]
        if not reasoning_off or has_video:
            body["include"] = ["reasoning.encrypted_content"]
        if cfg.get("service_tier") is not None:
            body["service_tier"] = cfg["service_tier"]
        if cfg.get("reasoning_summary") and not reasoning_off:
            body["reasoning"]["summary"] = cfg["reasoning_summary"]
        if cfg.get("prompt_cache_key", True):
            body["prompt_cache_key"] = _session_uuid(agent.meta["session_id"])
        if not plan:                                             # rejected with a ChatGPT sign-in
            raw_cap = cfg.get("max_output_tokens")
            if raw_cap:
                body["max_output_tokens"] = int(raw_cap)
            elif str(cfg.get("model") or "").strip().lower().startswith("deepseek"):
                # Cap unset DeepSeek output tokens so runaway reasoning/generation finishes cleanly
                # instead of hitting upstream gateway timeouts (~200s / 70k+ tokens).
                body["max_output_tokens"] = 32768
        extra = cfg.get("request_extra")
        if isinstance(extra, dict):
            # PR #611: forward native Responses fields (e.g. prompt_cache_retention) and merge `include` safely.
            for k, v in extra.items():
                if k in self._PROTECTED_EXTRA_KEYS:
                    continue
                if k == "include" and isinstance(v, list):
                    inc_list = body.setdefault("include", [])
                    for inc in v:
                        if inc not in inc_list:
                            inc_list.append(inc)
                else:
                    body[k] = v
        return body

    def send(self, agent: Any, token: str | None, kind: str) -> dict[str, Any]:
        cfg = agent.cfg
        body = self.body(agent, kind == "chatgpt")
        # One existing retry can bypass the M4 SSE relay. Leave the next turn and cache key untouched.
        if (getattr(agent, "_retry_as_json", False) and kind == "api_key"
                and body.get("model") == "minimax-m4" and _auth.is_umivo_host(cfg.get("api_base"))):
            body["stream"] = False
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if cfg.get("prompt_cache_key", True):
            # Session affinity. Always send RFC-safe hyphenated `X-Session-ID` and `Session-Id` so
            # upstream Nginx proxies (`underscores_in_headers off`, e.g. TeamoRouter) and Envoy
            # gateways keep the session pinned to a single backend org/cache. Also send underscore
            # `session_id` on hosts that expect it (PR #487 / Issue #478).
            sid = _session_uuid(agent.meta["session_id"])
            headers["X-Session-ID"] = sid
            headers["Session-Id"] = sid
            if self._sends_session_id_header(str(cfg.get("api_base") or ""), kind):
                headers["session_id"] = sid
        url = str(cfg["api_base"]).rstrip("/") + "/responses"
        agent.sending(body, "input")
        if self.steerable(agent):
            ws = _wsclient()
            try:
                return self.send_ws(agent, url, headers, body)
            except ws.HandshakeError as exc:
                if exc.status in (401, 429) or exc.status >= 500:
                    raise HTTPStatusError(exc.status, exc.body, _retry_after(exc.headers)) from None
                agent.fallback_http(f"WebSocket mode refused (HTTP {exc.status}).")
            except (ws.Closed, OSError, TimeoutError) as exc:
                agent._check_cancel()
                # Corporate proxies or firewalls often block WebSocket upgrades or direct TCP; fall back to HTTP SSE.
                agent.fallback_http(f"WebSocket connection failed ({exc}).")
        agent._last_transport = "http"
        agent._response_started = False
        out = _post(agent, url, headers, body, lambda resp: read_stream(resp, agent._on_stream))
        # read_stream returns only a completed or incomplete response; a service that ignored "stream" (or a JSON
        # route) answers with one object, which must be one too.
        return check_json_reply(out, lambda d: d.get("status") in ("completed", "incomplete")
                                and isinstance(d.get("output", []), list))


    def steerable(self, agent: Any) -> bool:
        """Whether this call goes over the WebSocket mode, where a message typed while the model works steers the
        running response (`response.steer`) instead of waiting for the next call. Only for an interface someone types
        into, and by default only where it exists: the GPT-6 family at OpenAI itself. `mid_turn_steering`: "auto",
        true or false."""
        cfg = agent.cfg
        setting = cfg.get("mid_turn_steering", "auto")
        if setting in (False, "off") or not getattr(agent, "steerable", False) or getattr(agent, "_ws_off", False):
            return False
        if setting in (True, "on"):
            return True
        host = urllib.parse.urlparse(str(cfg.get("api_base") or "")).hostname
        slug = str(cfg.get("model") or "").split("/")[-1].lower()
        return host == "api.openai.com" and bool(re.match(r"gpt-(?:[6-9]|\d{2,})(?:[.\-]|$)", slug))

    def send_ws(self, agent: Any, url: str, headers: dict[str, str], body: dict[str, Any]) -> dict[str, Any]:
        """One model call over a WebSocket, steerable while it runs. A message the person sends meanwhile goes out as
        `response.steer`; once accepted, the service ends the response at its current item and continues in a new
        one that has the message. The responses of such a chain come back as one: their output items in order, with
        each steered message as a user message where it went in (`_steered` lists them, so the agent takes them out
        of its inbox), and the last one's status and usage (the earlier ones are counted here). A response that ends
        in a tool call is not continued by the service: what was steered at it stays in the inbox for the next call."""
        ws_mod = _wsclient()
        with _SocketTracker(agent) as tracker:
            agent._last_transport = "websocket"
            ws = ws_mod.WebSocket("ws" + url[len("http"):] if url.startswith("http") else url, headers,
                                  timeout=response_timeout(agent), on_socket=tracker.track)
            agent._response_started = True
            request = {k: v for k, v in body.items() if k not in ("stream", "background")}
            request["type"] = "response.create"
            lock = threading.Lock()
            state: dict[str, Any] = {"current": None, "pending": [], "accepted": [], "early": [], "open": True}

            def send_steer(text: str) -> bool:        # with the lock held
                try:
                    ws.send_json({"type": "response.steer", "previous_response_id": state["current"], "input": text})
                except Exception:  # noqa: BLE001  -- not steered: it waits in the inbox for the next call
                    return False
                state["pending"].append(text)
                return True

            def steer(text: str) -> bool:
                with lock:
                    if not state["open"]:
                        return False
                    if state["current"] is None:      # before the response has an id: sent as soon as it has one
                        state["early"].append(text)
                        return True
                    return send_steer(text)

            output: list[dict[str, Any]] = []
            consumed: list[str] = []
            items = _ResponseItems()
            last: dict[str, Any] | None = None
            streaming = True                                  # a response of the chain is under way
            agent._resp = ws
            watch = _StallWatch(tracker, stall_timeout(agent))     # recv_json answers pings without returning
            try:
                agent._steer = steer                          # before the request: a message typed at once is not lost
                rep = _RepetitionDetector()
                ws.send_json(request)
                watch.start()
                while True:
                    try:
                        d = ws.recv_json()
                    except (ws_mod.Closed, OSError) as exc:
                        if watch.fired:       # like a silent socket: a retry here, not the fallback to HTTP
                            raise StreamInterrupted(f"the WebSocket stalled: {watch.error()}") from None
                        raise StreamInterrupted(f"the WebSocket closed before the response finished ({exc})") from None
                    watch.data()
                    if not isinstance(d, dict):
                        continue
                    kind = str(d.get("type") or "")
                    ended = False
                    if kind == "response.steer.accepted":
                        with lock:
                            if state["pending"]:
                                state["accepted"].append(state["pending"].pop(0))
                    elif kind == "response.steer.failed":
                        with lock:
                            if state["pending"]:
                                state["pending"].pop(0)
                    else:
                        if kind == "response.created":
                            with lock:
                                if state["current"] is not None:      # a continuation: it carries what was steered in
                                    output.extend(self.user([{"type": "input_text", "text": t}])
                                                  for t in state["accepted"])
                                    consumed.extend(state["accepted"])
                                    state["accepted"] = []
                                state["current"] = (d.get("response") or {}).get("id")
                                early, state["early"] = state["early"], []
                                for text in early:
                                    send_steer(text)
                            items, streaming = _ResponseItems(), True
                        rep.response_event(kind, d)
                        agent._on_stream(kind, d)
                        if kind == "response.output_item.done" and isinstance(d.get("item"), dict):
                            items.add(d)
                        elif kind in ("response.completed", "response.incomplete"):
                            final = items.finish(d)
                            output.extend(final.get("output") or [])
                            if last is not None:
                                agent.account(last)               # an earlier response of the chain
                            last, streaming = final, False
                            ended = True
                        elif kind == "response.failed":
                            raw_resp = d.get("response")
                            err = raw_resp.get("error") if isinstance(raw_resp, dict) and isinstance(raw_resp.get("error"), dict) else {}
                            raise StreamFailure(err.get("code"), json.dumps({"error": err}))
                        elif kind == "error":
                            err = d.get("error") if isinstance(d.get("error"), dict) else {}
                            raise StreamFailure(d.get("code") or err.get("code"), json.dumps(d))
                    if not streaming and (ended or kind.startswith("response.steer.")):
                        with lock:
                            calls = any(isinstance(it, dict) and it.get("type") == "function_call"
                                        for it in (last or {}).get("output") or [])
                            if calls or not (state["pending"] or state["accepted"]):
                                state["current"], state["open"] = None, False   # what is left waits in the inbox
                                break
                            # else a steer is still to be answered, or its continuation is still to come
            finally:
                watch.stop()
                with lock:
                    state["open"] = False
                agent._steer = None
                agent._resp = None
                ws.close()
        result = dict(last or {})
        result["output"] = output
        result["_steered"] = consumed
        return result


def _wsclient() -> Any:
    try:
        from . import wsclient
    except ImportError:                  # the runtime run as a script: its own directory holds the siblings
        import wsclient  # type: ignore[no-redef]
    return wsclient


def _abort_socket(sock: Any) -> None:
    """Wake a thread blocked in connect/handshake/recv without waiting for a socket timeout."""
    if sock is None:
        return
    closed = False
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        closed = True
    # On Windows, shutdown() does not wake a blocking recv(), and sock.close() defers while makefile() holds _io_refs.
    if _osutil.IS_WINDOWS:
        real_close = getattr(sock, "_real_close", None)
        if callable(real_close):
            try:
                real_close()
                return
            except OSError:
                pass
    if closed or _osutil.IS_WINDOWS:
        try:
            sock.close()
        except OSError:
            pass


class _SocketTracker:
    """Tracks live sockets of one in-flight call so cancel() cuts it even before response headers arrive."""

    def __init__(self, agent: Any) -> None:
        self.agent = agent
        self._lock = threading.Lock()
        self._socks: list[Any] = []
        self._callbacks: list[Callable[[], None]] = []
        self._aborted = False

    def is_cancelled(self) -> bool:
        return self._aborted or (hasattr(self.agent, "_cancel") and self.agent._cancel.is_set())

    def add_on_abort(self, fn: Callable[[], None]) -> None:
        with self._lock:
            if self._aborted:
                run_now = True
            else:
                self._callbacks.append(fn)
                run_now = False
        if run_now:
            try:
                fn()
            except Exception:  # noqa: BLE001
                pass

    def track(self, sock: Any) -> Any:
        if sock is None:
            return sock
        with self._lock:
            if self.is_cancelled():
                _abort_socket(sock)
                raise OSError("cancelled")
            self._socks.append(sock)
        return sock

    def untrack(self, sock: Any) -> bool:
        """Detach *sock* before returning it to the keep-alive pool; returns False if already cancelled."""
        if sock is None:
            return False
        with self._lock:
            if self.is_cancelled():
                return False
            self._socks = [s for s in self._socks if s is not sock]
            return True

    def abort(self) -> None:
        with self._lock:
            self._aborted = True
            live = list(self._socks)
            callbacks = list(self._callbacks)
        for sock in live:
            _abort_socket(sock)
        for fn in callbacks:
            try:
                fn()
            except Exception:  # noqa: BLE001
                pass

    def __enter__(self) -> _SocketTracker:
        setter = getattr(self.agent, "_set_abort", None)
        if setter is not None:
            setter(self.abort)
        return self

    def __exit__(self, *_: Any) -> None:
        setter = getattr(self.agent, "_set_abort", None)
        if setter is not None:
            setter(None)


_KEEPALIVE_DATA = re.compile(rb'data:\s*\{\s*"type"\s*:\s*"(?:ping|keepalive)"')


class _StallWatch:
    """The idle limit of a stream, counted in reply data rather than in bytes.

    The socket timeout is reset by anything that arrives, and a service (or a proxy in front of it) that has stopped
    producing a reply can go on sending keep-alives for hours: SSE comments, ping events, WebSocket pings. The call
    then neither fails nor is retried, and the session waits until the person stops it. data() is called for what
    belongs to the reply; once none has come for *limit* seconds (stall_timeout) the call's sockets are cut, and
    what the blocked read then reports becomes the timeout a silent connection would have raised."""

    def __init__(self, tracker: _SocketTracker, limit: float) -> None:
        self._tracker, self._limit = tracker, limit
        self._seen = time.monotonic()
        self._lock = threading.Lock()
        self._done = threading.Event()
        self.fired = False

    def data(self) -> None:
        self._seen = time.monotonic()

    def lines(self, lines: Any) -> Iterator[bytes]:
        """The lines of an SSE body, counting as data the `data:` lines of everything but a ping or keepalive event."""
        for raw in lines:
            if raw.startswith(b"data:") and not _KEEPALIVE_DATA.match(raw):
                self.data()
            yield raw
        self.ended()

    def ended(self) -> None:
        """The stream ended without an error: a socket cut here can read as a clean end of the body."""
        if self.fired:
            raise self.error()

    def error(self) -> StreamStalled:
        return StreamStalled(f"only keep-alives and no reply data for {self._limit:g} s")

    def _run(self) -> None:
        while True:
            left = self._seen + self._limit - time.monotonic()
            if left > 0:
                if self._done.wait(left):
                    return
                continue
            with self._lock:                     # not after the call is over: its sockets are no longer ours to cut
                if self._done.is_set():
                    return
                self.fired = True
            self._tracker.abort()
            return

    def start(self) -> _StallWatch:
        self.data()
        threading.Thread(target=self._run, name="stream-stall-watch", daemon=True).start()
        return self

    def stop(self) -> None:
        with self._lock:
            self._done.set()

    def __enter__(self) -> _StallWatch:
        return self.start()

    def __exit__(self, _kind: Any, exc: Any, _tb: Any) -> None:
        self.stop()
        # A failure the service reported is kept; anything else after the cut is the cut itself.
        if self.fired and isinstance(exc, Exception) and not isinstance(exc, (StreamFailure, HTTPStatusError)):
            raise self.error() from None


def _configure_tcp_socket(sock: Any) -> None:
    """Disable Nagle and enable OS TCP keepalive so NAT/VPN/ISP drops surface quickly instead of hanging 120s."""
    if sock is None:
        return
    try:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except OSError:
        pass
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        if _osutil.IS_WINDOWS and hasattr(socket, "SIO_KEEPALIVE_VALS"):
            # Enable TCP keepalive on Windows: 15s idle before first probe, 5s interval between probes.
            sock.ioctl(socket.SIO_KEEPALIVE_VALS, (1, 15000, 5000))
        else:
            for opt_name, val in (
                ("TCP_KEEPIDLE", 15),
                ("TCP_KEEPALIVE", 15),   # macOS equivalent of TCP_KEEPIDLE
                ("TCP_KEEPINTVL", 5),
                ("TCP_KEEPCNT", 4),
            ):
                opt = getattr(socket, opt_name, None)
                if opt is not None:
                    try:
                        sock.setsockopt(socket.IPPROTO_TCP, opt, val)
                    except OSError:
                        pass
    except OSError:
        pass


_CONNECT_TIMEOUT_CAP_S = 30.0


def _tracked_conn_classes(tracker: _SocketTracker) -> tuple[type[http.client.HTTPConnection], type[http.client.HTTPSConnection]]:
    def wrap_create(orig: Any) -> Any:
        def create(*args: Any, **kwargs: Any) -> Any:
            sock = orig(*args, **kwargs)
            _configure_tcp_socket(sock)
            return tracker.track(sock)
        return create

    def _connect_with_cap(conn: http.client.HTTPConnection, super_connect: Callable[[], None]) -> None:
        orig_timeout = conn.timeout
        capped = (
            isinstance(orig_timeout, (int, float))
            and not isinstance(orig_timeout, bool)
            and orig_timeout > _CONNECT_TIMEOUT_CAP_S
        )
        if capped:
            conn.timeout = _CONNECT_TIMEOUT_CAP_S
        try:
            super_connect()
        finally:
            if capped:
                conn.timeout = orig_timeout
                if conn.sock is not None:
                    try:
                        conn.sock.settimeout(orig_timeout)
                    except OSError:
                        pass

    class _HTTPConn(http.client.HTTPConnection):
        def connect(self) -> None:
            self._create_connection = wrap_create(self._create_connection)
            _connect_with_cap(self, super().connect)

    class _HTTPSConn(http.client.HTTPSConnection):
        def connect(self) -> None:
            self._create_connection = wrap_create(self._create_connection)
            _connect_with_cap(self, super().connect)
            tracker.track(self.sock)

    return _HTTPConn, _HTTPSConn


def _abortable_opener(
    tracker: _SocketTracker | None,
    redirect_handler: urllib.request.HTTPRedirectHandler | None = None,
) -> urllib.request.OpenerDirector:
    redir = redirect_handler if redirect_handler is not None else _auth._SafeRedirectHandler()
    ssl_ctx = _auth.ssl_context()
    if tracker is None:
        return urllib.request.build_opener(redir, urllib.request.HTTPSHandler(context=ssl_ctx))
    http_conn, https_conn = _tracked_conn_classes(tracker)

    class _HTTPHandler(urllib.request.HTTPHandler):
        def http_open(self, req: urllib.request.Request) -> Any:
            return self.do_open(http_conn, req)

    class _HTTPSHandler(urllib.request.HTTPSHandler):
        def https_open(self, req: urllib.request.Request) -> Any:
            # Only the context: Python 3.12 dropped HTTPSHandler._check_hostname and HTTPSConnection's
            # check_hostname argument (the context carries it), and passing either fails every HTTPS call there.
            return self.do_open(https_conn, req, context=self._context)

    return urllib.request.build_opener(redir, _HTTPHandler(), _HTTPSHandler(context=ssl_ctx))


class _TrackedNetStream:
    """Wraps an httpcore NetworkStream so raw and TLS-upgraded sockets are registered for cancel()."""

    def __init__(self, inner: Any, track: Callable[[Any], Any]) -> None:
        self._inner = inner
        self._track = track
        sock = getattr(inner, "_sock", None)
        if sock is None and hasattr(inner, "get_extra_info"):
            sock = inner.get_extra_info("socket")
        track(sock)

    def start_tls(self, *args: Any, **kwargs: Any) -> Any:
        return _TrackedNetStream(self._inner.start_tls(*args, **kwargs), self._track)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


def _httpx_transports(client: Any) -> list[Any]:
    http_client = getattr(client, "_client", None)
    if http_client is None:
        return []
    transports = [getattr(http_client, "_transport", None)]
    mounts = getattr(http_client, "_mounts", None)
    if isinstance(mounts, dict):
        transports.extend(mounts.values())
    return [t for t in transports if t is not None]


def _hook_httpx_sockets(client: Any, tracker_ref: list[_SocketTracker | None]) -> None:
    """Hook httpcore's TCP backend once per httpx client, routing sockets to whichever turn's tracker is active."""
    seen: set[int] = set()
    for transport in _httpx_transports(client):
        backend = getattr(getattr(transport, "_pool", None), "_network_backend", None)
        if backend is None or id(backend) in seen or not hasattr(backend, "connect_tcp"):
            continue
        seen.add(id(backend))
        if getattr(backend, "_umivo_hooked", False):
            continue
        orig = backend.connect_tcp

        def track_current(sock: Any) -> Any:
            active = tracker_ref[0]
            return active.track(sock) if active is not None else sock

        def connect_tcp(*args: Any, _orig: Any = orig, _track: Any = track_current, **kwargs: Any) -> Any:
            return _TrackedNetStream(_orig(*args, **kwargs), _track)

        backend.connect_tcp = connect_tcp
        backend._umivo_hooked = True


def _abort_httpx_pool(client: Any) -> None:
    """Abort any active pooled httpcore sockets so cancel() interrupts reused HTTP/1.1 or HTTP/2 connections."""
    for transport in _httpx_transports(client):
        conns = getattr(getattr(transport, "_pool", None), "_connections", None)
        if not conns:
            continue
        for conn in list(conns):
            stream = getattr(conn, "_network_stream", None)
            inner = getattr(stream, "_inner", stream)
            sock = getattr(inner, "_sock", None)
            if sock is None and hasattr(inner, "get_extra_info"):
                sock = inner.get_extra_info("socket")
            if sock is not None:
                _abort_socket(sock)


_PROVIDER_POOL_LOCK = threading.Lock()
_PROVIDER_POOL: dict[tuple[str, str, int], list[tuple[float, http.client.HTTPConnection]]] = {}
_PROVIDER_POOL_MAX_IDLE = 4
_PROVIDER_POOL_MAX_BUCKETS = 16
_PROVIDER_POOL_MAX_AGE_S = 90.0
_PREWARM_INFLIGHT: set[tuple[str, str, int]] = set()
_PREWARM_LAST: dict[tuple[str, str, int], float] = {}
_PREWARM_MIN_INTERVAL_S = 30.0
_PREWARM_TIMEOUT_S = 8.0

_GZIP_REQUEST_MIN_BYTES = 4096
_GZIP_REQUEST_LEVEL = 5


def _should_gzip_request(agent: Any, host: str, headers: dict[str, str], data: bytes) -> bool:
    if len(data) < _GZIP_REQUEST_MIN_BYTES:
        return False
    if any(k.lower() == "content-encoding" for k in headers):
        return False
    cfg = getattr(agent, "cfg", None) if agent is not None else None
    mode = cfg.get("compress_requests", "auto") if isinstance(cfg, dict) else "auto"
    if mode in (False, "off", "false", "0", 0):
        return False
    if mode in (True, "on", "true", "1", 1, "always"):
        return True
    return _auth.is_umivo_host(host)


def _prepare_post_payload(
    agent: Any, host: str, headers: dict[str, str], data: bytes,
) -> tuple[bytes, dict[str, str]]:
    """Return `(wire_bytes, headers_copy)`, gzipping JSON bodies >= 4 KiB for Umivo Gateway hosts."""
    req_headers = dict(headers)
    if _should_gzip_request(agent, host, req_headers, data):
        compressed = gzip.compress(data, compresslevel=_GZIP_REQUEST_LEVEL, mtime=0)
        if len(compressed) < len(data):
            req_headers["Content-Encoding"] = "gzip"
            return compressed, req_headers
    return data, req_headers


def _is_pooled_socket_stale(sock: Any) -> bool:
    """True if an idle pooled socket is already closed, errored, or has unread EOF/TLS close_notify.
    Consumes benign TLS 1.3 post-handshake control records (e.g. NewSessionTicket) via non-blocking read."""
    if sock is None:
        return True
    try:
        if sock.fileno() < 0:
            return True
        pending = getattr(sock, "pending", None)
        if callable(pending) and pending() > 0:
            return True
        readable, _, errored = select.select([sock], [], [sock], 0.0)
        if errored:
            return True
        if not readable:
            return False
        if isinstance(sock, ssl.SSLSocket):
            old_timeout = sock.gettimeout()
            try:
                sock.settimeout(0.0)
                try:
                    sock.recv(1)
                except (ssl.SSLWantReadError, BlockingIOError):
                    return False
                return True
            finally:
                try:
                    sock.settimeout(old_timeout)
                except OSError:
                    pass
        return True
    except (OSError, ValueError):
        return True


def _uses_proxy(scheme: str, host: str) -> bool:
    """True when an env or OS system proxy applies to *(scheme, host)* and is not bypassed by NO_PROXY."""
    host_l = host.lower()
    if not host_l or host_l in ("127.0.0.1", "localhost", "::1") or urllib.request.proxy_bypass(host):
        return False
    proxies = urllib.request.getproxies()
    return bool(proxies.get(scheme) or proxies.get("all") or (scheme == "https" and proxies.get("http")))


def _close_quietly(obj: Any) -> None:
    try:
        obj.close()
    except Exception:  # noqa: BLE001
        pass


def _pool_sweep_locked(now: float) -> None:
    for k in list(_PROVIDER_POOL):
        bucket = _PROVIDER_POOL[k]
        fresh: list[tuple[float, http.client.HTTPConnection]] = []
        for ts, conn in bucket:
            if (now - ts) < _PROVIDER_POOL_MAX_AGE_S and conn.sock is not None:
                fresh.append((ts, conn))
            else:
                _close_quietly(conn)
        if fresh:
            _PROVIDER_POOL[k] = fresh
        else:
            _PROVIDER_POOL.pop(k, None)
    while len(_PROVIDER_POOL) > _PROVIDER_POOL_MAX_BUCKETS:
        _, evicted = _PROVIDER_POOL.popitem()
        for _, conn in evicted:
            _close_quietly(conn)


def _pool_acquire(
    scheme: str,
    host: str,
    port: int,
    timeout: float,
    tracker: _SocketTracker,
) -> tuple[http.client.HTTPConnection, bool]:
    if tracker.is_cancelled():
        raise OSError("cancelled")
    now = time.monotonic()
    key = (scheme, host, port)
    with _PROVIDER_POOL_LOCK:
        _pool_sweep_locked(now)
        bucket = _PROVIDER_POOL.get(key)
        while bucket:
            ts, conn = bucket.pop()
            if (now - ts) < _PROVIDER_POOL_MAX_AGE_S and not _is_pooled_socket_stale(conn.sock):
                conn.timeout = timeout
                try:
                    conn.sock.settimeout(timeout)
                except OSError:
                    _close_quietly(conn)
                    continue
                if tracker.is_cancelled():
                    _close_quietly(conn)
                    raise OSError("cancelled")
                tracker.track(conn.sock)
                return conn, True
            _close_quietly(conn)

    http_conn, https_conn = _tracked_conn_classes(tracker)
    if scheme == "https":
        return https_conn(host, port, timeout=timeout, context=_auth.ssl_context()), False
    return http_conn(host, port, timeout=timeout), False


def _pool_release(
    scheme: str, host: str, port: int, conn: http.client.HTTPConnection, tracker: _SocketTracker,
) -> bool:
    if conn.sock is None or not tracker.untrack(conn.sock):
        return False
    key = (scheme, host, port)
    now = time.monotonic()
    with _PROVIDER_POOL_LOCK:
        _pool_sweep_locked(now)
        bucket = _PROVIDER_POOL.setdefault(key, [])
        if len(bucket) >= _PROVIDER_POOL_MAX_IDLE:
            _close_quietly(conn)
            return True
        bucket.append((now, conn))
    return True


def prewarm_connection(api_base: str | None, *, allow_loopback: bool = False) -> bool:
    """Open one idle TCP+TLS socket to *api_base* in the background (0 HTTP requests) so the first turn after
    opening a chat or pausing skips cold DNS/TCP/TLS latency. Safe no-op when a warm socket already exists."""
    raw = str(api_base or "").strip()
    if not raw:
        return False
    try:
        parsed = urllib.parse.urlsplit(raw)
        scheme = parsed.scheme.lower()
        host = parsed.hostname or ""
        port = parsed.port or (443 if scheme == "https" else 80)
        if scheme not in ("http", "https") or not host:
            return False
        if not allow_loopback and host.lower() in ("127.0.0.1", "localhost", "::1"):
            return False
        if _uses_proxy(scheme, host):
            return False
    except (ValueError, OSError):
        # Optional warming must never prevent opening settings to correct an invalid URL.
        return False
    key = (scheme, host, port)
    now = time.monotonic()
    with _PROVIDER_POOL_LOCK:
        _pool_sweep_locked(now)
        bucket = _PROVIDER_POOL.get(key)
        if bucket and any(not _is_pooled_socket_stale(conn.sock) for _, conn in bucket):
            return False
        if key in _PREWARM_INFLIGHT:
            return False
        last = _PREWARM_LAST.get(key)
        if last is not None and (now - last) < _PREWARM_MIN_INTERVAL_S:
            return False
        if len(_PREWARM_LAST) >= 32:
            _PREWARM_LAST.clear()
        _PREWARM_LAST[key] = now
        _PREWARM_INFLIGHT.add(key)

    def _worker() -> None:
        conn: http.client.HTTPConnection | None = None
        pooled = False
        try:
            def _wrap_create(orig: Any) -> Any:
                def _create(*args: Any, **kwargs: Any) -> Any:
                    sock = orig(*args, **kwargs)
                    _configure_tcp_socket(sock)
                    return sock
                return _create

            if scheme == "https":
                conn = http.client.HTTPSConnection(host, port, timeout=_PREWARM_TIMEOUT_S, context=_auth.ssl_context())
            else:
                conn = http.client.HTTPConnection(host, port, timeout=_PREWARM_TIMEOUT_S)
            conn._create_connection = _wrap_create(conn._create_connection)  # type: ignore[method-assign]
            conn.connect()
            if conn.sock is not None:
                _configure_tcp_socket(conn.sock)
                done_at = time.monotonic()
                with _PROVIDER_POOL_LOCK:
                    _pool_sweep_locked(done_at)
                    bucket = _PROVIDER_POOL.setdefault(key, [])
                    if len(bucket) < _PROVIDER_POOL_MAX_IDLE and not _is_pooled_socket_stale(conn.sock):
                        bucket.append((done_at, conn))
                        pooled = True
        except Exception:  # noqa: BLE001
            pass
        finally:
            if conn is not None and not pooled:
                _close_quietly(conn)
            with _PROVIDER_POOL_LOCK:
                _PREWARM_INFLIGHT.discard(key)

    try:
        threading.Thread(target=_worker, name="umivo-prewarm", daemon=True).start()
    except RuntimeError:
        with _PROVIDER_POOL_LOCK:
            _PREWARM_INFLIGHT.discard(key)
            _PREWARM_LAST.pop(key, None)
        return False
    return True


def _drain_for_keepalive(resp: http.client.HTTPResponse, conn: http.client.HTTPConnection) -> bool:
    """Drain trailing SSE `[DONE]` / chunked `0\\r\\n\\r\\n` EOF bytes so the keep-alive socket can be reused."""
    if resp.will_close:
        return False
    if resp.isclosed():
        return True
    sock = conn.sock
    if sock is None:
        return False
    old_timeout = sock.gettimeout()
    try:
        sock.settimeout(0.25)
        rem = 4096
        while not resp.isclosed() and rem > 0:
            chunk = resp.read(min(1024, rem))
            if not chunk:
                break
            rem -= len(chunk)
        return bool(resp.isclosed())
    except (OSError, http.client.HTTPException):
        return False
    finally:
        if conn.sock is sock:
            try:
                sock.settimeout(old_timeout)
            except OSError:
                pass


def _read_http_response(
    agent: Any, resp: Any, body: dict[str, Any], read_stream: Any, tracker: _SocketTracker,
) -> dict[str, Any]:
    agent._response_started = True
    agent._resp = resp
    try:
        ctype = resp.headers.get("Content-Type") or ""
        if "event-stream" in ctype or (body.get("stream") and "json" not in ctype):
            try:
                with _StallWatch(tracker, stall_timeout(agent)) as watch:
                    return read_stream(watch.lines(resp))
            except StreamFailure as exc:
                if exc.code == "repetition_loop":
                    # Connection.close() alone can leave the response reader alive
                    # through the exception traceback while the server keeps writing.
                    tracker.abort()
                    _close_quietly(resp)
                if exc.retry_after is None:
                    exc.retry_after = _retry_after(resp.headers)
                raise
        raw = resp.read(MAX_JSON_RESPONSE_BYTES + 1)
        if len(raw) > MAX_JSON_RESPONSE_BYTES:
            raise StreamInterrupted("the API JSON response exceeded the size limit")
        return json.loads(raw.decode("utf-8", "replace"))
    finally:
        agent._resp = None


def _post_keepalive(
    agent: Any,
    url: str,
    headers: dict[str, str],
    body: dict[str, Any],
    data: bytes,
    read_stream: Any,
) -> dict[str, Any]:
    parsed = urllib.parse.urlsplit(url)
    scheme = parsed.scheme.lower()
    host = parsed.hostname or ""
    port = parsed.port or (443 if scheme == "https" else 80)
    target = (parsed.path or "/") + (f"?{parsed.query}" if parsed.query else "")
    req_headers = dict(headers)
    if not any(k.lower() == "user-agent" for k in req_headers):
        req_headers["User-Agent"] = agent.user_agent
    req_headers["Connection"] = "keep-alive"
    req_headers["Content-Length"] = str(len(data))
    timeout = response_timeout(agent)

    with _SocketTracker(agent) as tracker:
        conn: http.client.HTTPConnection | None = None
        reusable = False
        try:
            resp = None
            for attempt in range(2):
                conn, reused = _pool_acquire(scheme, host, port, timeout, tracker)
                try:
                    conn.request("POST", target, body=data, headers=req_headers)
                    resp = conn.getresponse()
                    break
                except (
                    http.client.RemoteDisconnected,
                    http.client.BadStatusLine,
                    BrokenPipeError,
                    ConnectionResetError,
                    ssl.SSLEOFError,
                    ssl.SSLZeroReturnError,
                ):
                    _close_quietly(conn)
                    conn = None
                    if reused and attempt == 0 and not tracker.is_cancelled():
                        continue
                    raise
            assert conn is not None and resp is not None

            if resp.status in (301, 302, 303, 307, 308):
                err_body = resp.read(MAX_HTTP_ERROR_BYTES).decode("utf-8", "replace")
                loc = resp.headers.get("Location")
                retry_after = _retry_after(resp.headers)
                _close_quietly(conn)
                conn = None
                if loc and resp.status in (307, 308):
                    new_url = urllib.parse.urljoin(url, loc)
                    old_o, new_o = _auth._url_origin(url), _auth._url_origin(new_url)
                    same_host = new_o[1] == old_o[1] and (new_o == old_o or (old_o[0] == "http" and new_o[0] == "https"))
                    if new_o[0] in ("http", "https") and same_host:
                        return _post_urllib(agent, new_url, headers, body, data, read_stream)
                raise HTTPStatusError(resp.status, err_body or f"refused redirect ({resp.status})", retry_after)
            if resp.status >= 400:
                err_body = resp.read(MAX_HTTP_ERROR_BYTES).decode("utf-8", "replace")
                retry_after = _retry_after(resp.headers)
                if _drain_for_keepalive(resp, conn):
                    reusable = _pool_release(scheme, host, port, conn, tracker)
                raise HTTPStatusError(resp.status, err_body, retry_after)

            out = _read_http_response(agent, resp, body, read_stream, tracker)
            if _drain_for_keepalive(resp, conn):
                reusable = _pool_release(scheme, host, port, conn, tracker)
            return out
        finally:
            if conn is not None and not reusable:
                _close_quietly(conn)


def _post_urllib(
    agent: Any,
    url: str,
    headers: dict[str, str],
    body: dict[str, Any],
    data: bytes,
    read_stream: Any,
) -> dict[str, Any]:
    _auth._check_http_url(url)
    req = urllib.request.Request(url, data=data, method="POST", headers=headers)
    if not req.has_header("User-agent"):
        req.add_header("User-Agent", agent.user_agent)
    try:
        with _SocketTracker(agent) as tracker:
            with _abortable_opener(tracker).open(req, timeout=response_timeout(agent)) as resp:
                return _read_http_response(agent, resp, body, read_stream, tracker)
    except urllib.error.HTTPError as exc:
        raise HTTPStatusError(exc.code, _auth._read_http_error(exc), _retry_after(exc.headers)) from None


def _post(agent: Any, url: str, headers: dict[str, str], body: dict[str, Any], read_stream: Any) -> dict[str, Any]:
    """POST a JSON body; read a stream when one was asked for (the ChatGPT route sends no Content-Type), else JSON."""
    raw_data = json.dumps(body, ensure_ascii=False).encode("utf-8", "backslashreplace")
    parsed = urllib.parse.urlsplit(url)
    scheme = parsed.scheme.lower()
    host = parsed.hostname or ""
    if _auth.is_umivo_host(host) and not any(k.lower() == "x-umivo-purpose" for k in headers):
        change = (getattr(agent, "meta", None) or {}).get("cache_change_pending")
        if getattr(agent, "_compacting", False) or getattr(agent, "_summary_request", None) is not None:
            # This fork must not replace the baseline of the main conversation.
            headers = {**headers, "X-Umivo-Purpose": "context-summary"}
        elif change in ("model_edit", "auto_compaction", "masking", "history"):
            headers = {**headers, "X-Umivo-Cache-Change": change}
    wire_data, wire_headers = _prepare_post_payload(agent, host, headers, raw_data)
    if scheme in ("http", "https") and host and not _uses_proxy(scheme, host):
        return _post_keepalive(agent, url, wire_headers, body, wire_data, read_stream)
    return _post_urllib(agent, url, wire_headers, body, wire_data, read_stream)


# ----------------------------------------------------------------------------------------------------------------- #
_INTERLEAVED_HOSTS = ("deepseek.com", "moonshot.ai", "moonshot.cn", "kimi.ai", "kimi.com", "bigmodel.cn", "z.ai",
                      "minimax.io", "minimax.cn", "minimaxi.com", "aliyuncs.com", "qwencloud.com")
_INTERLEAVED_RE = re.compile(
    r"^(?:deepseek-(?:reasoner|r\d|v3\.2|v[4-9]|flash)|kimi-k[2-9]|glm-(?:4\.[5-9]|[5-9])|"
    r"minimax-m[2-9]|qwen[3-9]|qwq)", re.I)
_MISTRAL_MODELS = ("mistral", "codestral", "devstral", "ministral", "pixtral")


def _chat_target(api_base: Any, model: Any) -> tuple[str, str, str]:
    host = (urllib.parse.urlparse(str(api_base or "")).hostname or "").lower()
    raw = str(model or "").lower()
    slug = raw.rsplit("/", 1)[-1].split("@", 1)[0]
    return host, raw, slug


def _chat_sends_reasoning(setting: Any, host: str, slug: str, items: list[dict[str, Any]]) -> tuple[bool, bool]:
    """(send_reasoning, fill_empty_on_tool_calls). DeepSeek, Moonshot/Kimi, Z.ai/GLM, MiniMax and Qwen expect earlier
    `reasoning_content` back during tool-call turns (DeepSeek and Kimi reject a missing field with HTTP 400); OpenRouter
    verifies `reasoning_details`. Generic compatible servers often reject unknown fields on assistant messages."""
    interleaved = (any(host.endswith(h) for h in _INTERLEAVED_HOSTS)
                   or bool(_INTERLEAVED_RE.match(slug))
                   or any(isinstance(i, dict) and i.get("reasoning_details") for i in items))
    fill_empty = (any(host.endswith(h) for h in ("deepseek.com", "moonshot.ai", "moonshot.cn", "kimi.ai", "kimi.com",
                                                 "bigmodel.cn", "z.ai"))
                  or bool(re.match(r"^(?:deepseek-(?:reasoner|r\d|v[4-9])|kimi-k[2-9]|glm-)", slug)))
    if setting in (True, "on", "true", "always"):
        return True, fill_empty
    if setting in (False, "off", "false", "never"):
        return False, False
    return interleaved or "openrouter.ai" in host, fill_empty


def _chat_effort(effort: Any, host: str, slug: str) -> dict[str, Any]:
    """Use the provider's field names without changing effort levels. `request_extra` overrides these fields."""
    if not effort:
        return {}
    eff = str(effort)
    off = eff in ("none", "off")
    if "openrouter.ai" in host:
        return {"reasoning": {"effort": "none" if off else eff}}
    if host.endswith(".mistral.ai") and slug.startswith("deepseek-v4"):
        # Hosted DeepSeek takes Mistral's effort field, not the native DeepSeek thinking toggle.
        return {"reasoning_effort": "none" if off else eff}
    if host.endswith("deepseek.com") or slug.startswith(("deepseek-reasoner", "deepseek-v3.2", "deepseek-v4", "deepseek-flash")):
        if off:
            return {"thinking": {"type": "disabled"}}
        out: dict[str, Any] = {"thinking": {"type": "enabled"}}
        if slug.startswith(("deepseek-v4", "deepseek-flash")):
            out["reasoning_effort"] = eff
        return out
    if host.endswith(("moonshot.ai", "moonshot.cn", "kimi.ai", "kimi.com")) or slug.startswith(("kimi-k2", "kimi-k3")):
        if slug.startswith("kimi-k3"):
            return {} if off else {"reasoning_effort": eff}
        if slug.startswith("kimi-k2.7"):
            return {"thinking": {"type": "enabled"}}
        if slug.startswith(("kimi-k2.5", "kimi-k2.6")):
            return {"thinking": {"type": "disabled" if off else "enabled"}}
        return {}
    if host.endswith(("bigmodel.cn", "z.ai")) or slug.startswith(("glm-4.5", "glm-4.6", "glm-4.7", "glm-5")):
        if re.match(r"glm-(?:5\.[3-9]|[6-9])", slug):     # GLM-5.3 and later always think; disabled -> error
            return {"thinking": {"type": "enabled"}} if off else {"thinking": {"type": "enabled"},
                                                                  "reasoning_effort": eff}
        if slug.startswith("glm-5.2") and not off:
            return {"thinking": {"type": "enabled"}, "reasoning_effort": eff}
        return {"thinking": {"type": "disabled" if off else "enabled"}}
    if slug == "minimax-m4" and (
        _auth.is_umivo_host(host)
        or host in ("api.minimax.io", "api.minimax.cn", "api.minimaxi.com", "api.teamorouter.com", "teamorouter.com")
    ):
        # M4 always reasons adaptively; off/none are not valid effort values.
        return {"reasoning_effort": eff} if eff in ("low", "medium", "high", "xhigh", "max") else {}
    if host.endswith(("minimax.io", "minimax.cn", "minimaxi.com")) or slug.startswith(("minimax-m2", "minimax-m3")):
        if slug.startswith("minimax-m3.1"):                # always thinks, low to max; disabled/none -> 400
            return {} if off else {"reasoning_effort": eff}
        if slug.startswith("minimax-m3"):
            return {"thinking": {"type": "disabled" if off else "adaptive"}}
        return {}                                              # MiniMax-M2.x always thinks
    if host.endswith(("aliyuncs.com", "qwencloud.com")):
        if off:
            return {"enable_thinking": False}
        qwen_out: dict[str, Any] = {"enable_thinking": True}
        if slug.startswith(("qwen3.8", "qwen4")):
            qwen_out["reasoning_effort"] = eff
        return qwen_out
    if host.endswith("mistral.ai") or slug.startswith(("mistral-large-4", "mistral-medium-26", "mistral-medium-3")):
        if slug.startswith("mistral-large-4"):
            return {} if off else {"reasoning_effort": eff}
        if slug.startswith(("mistral-medium-26", "mistral-medium-3")):
            return {"reasoning_effort": "none" if off else eff}
        return {}
    if host.endswith("groq.com") and slug.startswith(("gpt-oss", "qwen3")):
        if off:
            return {"reasoning_effort": "none"} if slug.startswith("qwen3") else {}
        return {"reasoning_effort": eff}
    if ("generativelanguage.googleapis.com" in host or slug.startswith(("gemini-2.5", "gemini-3", "gemini-4",
                                                                         "o1", "o3", "o4", "gpt-5", "gpt-6",
                                                                         "grok-3-mini", "grok-4", "qwen3", "qwen4"))):
        if off and "generativelanguage.googleapis.com" in host:
            return {}
        return {"reasoning_effort": eff}
    return {}


def _mistral_id(raw: Any, mapping: dict[str, str]) -> str:
    s = str(raw or "")
    if s in mapping:
        return mapping[s]
    clean = "".join(ch for ch in s if ch.isalnum())
    digest = hashlib.sha256(s.encode("utf-8")).hexdigest()
    cand = (clean[:9] if len(clean) >= 9 else (clean + digest)[:9]) or "call00001"
    used = set(mapping.values())
    while cand in used:
        cand = hashlib.sha256((cand + "x").encode("utf-8")).hexdigest()[:9]
    mapping[s] = cand
    return cand


_STREAM_APPEND_KEYS = ("text", "summary", "data", "signature")


def _merge_stream_list(acc: list[dict[str, Any]], incoming: Any) -> None:
    """Accumulate streamed indexed dicts (such as OpenRouter `reasoning_details`) in O(N) using list buffers."""
    if not isinstance(incoming, list):
        return
    for item in incoming:
        if not isinstance(item, dict):
            continue
        idx = item.get("index")
        if isinstance(idx, int) and not isinstance(idx, bool) and 0 <= idx < len(acc) and acc[idx].get("type") == item.get("type"):
            cur = acc[idx]
            for k, v in item.items():
                if k in _STREAM_APPEND_KEYS and isinstance(v, str):
                    prev = cur.get(k)
                    if isinstance(prev, list):
                        prev.append(v)
                    else:
                        cur[k] = ([str(prev)] if prev else []) + [v]
                elif v is not None:
                    cur[k] = v
        else:
            entry = dict(item)
            for k in _STREAM_APPEND_KEYS:
                if isinstance(entry.get(k), str):
                    entry[k] = [entry[k]]
            acc.append(entry)


def _finalize_stream_list(acc: list[dict[str, Any]]) -> list[dict[str, Any]]:
    for cur in acc:
        for k in _STREAM_APPEND_KEYS:
            if isinstance(cur.get(k), list):
                cur[k] = "".join(cur[k])
    return acc


def _chat_used_call_ids(agent: Any) -> set[str]:
    """Tool-call IDs already in the transcript, so synthetic fallback IDs never collide across turns."""
    return {
        c["id"]
        for it in (getattr(agent, "items", None) or ())
        if isinstance(it, dict) and it.get("role") == "assistant"
        for c in (it.get("tool_calls") or ())
        if isinstance(c, dict) and isinstance(c.get("id"), str) and c["id"]
    }


def _fill_chat_call_ids(tool_calls: list[dict[str, Any]], used: set[str] | None = None) -> list[dict[str, Any]]:
    """Assign unique fallback IDs (`call_N`) to Chat tool calls whose ID was omitted or empty."""
    seen = set(used or ()) | {c["id"] for c in tool_calls if isinstance(c, dict) and isinstance(c.get("id"), str) and c["id"]}
    out: list[dict[str, Any]] = []
    for n, raw in enumerate(tool_calls):
        if not isinstance(raw, dict):
            continue
        tc = dict(raw)
        if not (isinstance(tc.get("id"), str) and tc["id"]):
            k = n
            while f"call_{k}" in seen:
                k += 1
            tc["id"] = f"call_{k}"
            seen.add(tc["id"])
        out.append(tc)
    return out


class _ChatCallAssembler:
    """Assemble streamed Chat Completions tool_calls deltas when `index` is omitted, null, or reused."""

    def __init__(self) -> None:
        self._slots: list[tuple[tuple[int, int], dict[str, Any]]] = []
        self._by_index: dict[int, dict[str, Any]] = {}
        self._by_id: dict[str, dict[str, Any]] = {}
        self._last: dict[str, Any] | None = None

    @staticmethod
    def _parse_index(raw: Any) -> int | None:
        if raw is None or isinstance(raw, bool):
            return None
        try:
            return int(raw)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _complete_json(text: str) -> bool:
        if not text or not text.strip():
            return False
        try:
            json.loads(text)
            return True
        except ValueError:
            return False

    def _new_slot(self, idx: int | None, tc_id: str | None) -> dict[str, Any]:
        next_idx = max((k[0] for k, _ in self._slots), default=-1) + 1 if idx is None else idx
        slot: dict[str, Any] = {"id": None, "type": "function", "function": {"name": "", "arguments": ""}}
        self._slots.append(((next_idx, len(self._slots)), slot))
        if idx is not None:
            self._by_index[idx] = slot
        if tc_id:
            self._by_id[tc_id] = slot
        return slot

    def _pick_slot(self, idx: int | None, tc_id: str | None, fn_name: str) -> dict[str, Any]:
        if idx is not None:
            existing = self._by_index.get(idx)
            if existing is not None:
                if tc_id and existing["id"] and tc_id != existing["id"]:
                    # Reused index with a new id (e.g. Ollama legacy path): start a separate call unless seen.
                    slot = self._by_id.get(tc_id) or self._new_slot(idx, tc_id)
                    self._by_index[idx] = slot
                    return slot
                if tc_id:
                    self._by_id[tc_id] = existing
                return existing
            if tc_id and tc_id in self._by_id:
                slot = self._by_id[tc_id]
                self._by_index[idx] = slot
                return slot
            # Continuation carrying an explicit index after an initial chunk whose index was omitted/null.
            if not tc_id and not fn_name and self._last is not None and not any(
                v is self._last for v in self._by_index.values()
            ):
                self._by_index[idx] = self._last
                return self._last
            return self._new_slot(idx, tc_id)
        if tc_id:
            if tc_id in self._by_id:
                return self._by_id[tc_id]
            if self._last is not None and self._last["id"] is None and not fn_name:
                self._by_id[tc_id] = self._last
                return self._last
            return self._new_slot(None, tc_id)
        if self._last is not None:
            # Start a new slot only when an unindexed, un-ID'd delta starts a new call after complete JSON args.
            if fn_name and self._last["function"]["name"] and self._complete_json(self._last["function"]["arguments"]):
                return self._new_slot(None, None)
            return self._last
        return self._new_slot(None, None)

    def add(self, tc: Any) -> int | None:
        if not isinstance(tc, dict):
            return
        idx = self._parse_index(tc.get("index"))
        raw_id = tc.get("id")
        tc_id = raw_id if isinstance(raw_id, str) and raw_id else None
        fn = tc.get("function")
        if not isinstance(fn, dict):
            fn = {}
        raw_name = fn.get("name")
        fn_name = raw_name if isinstance(raw_name, str) else ""
        slot = self._pick_slot(idx, tc_id, fn_name)
        self._last = slot
        slot["id"] = tc_id or slot["id"]
        slot["function"]["name"] += fn_name
        slot["function"]["arguments"] += _string_arguments(fn.get("arguments"))
        # Keep vendor tool-call fields (e.g. Gemini 2.5/3 `extra_content.google.thought_signature`).
        for k, v in tc.items():
            if k not in ("index", "id", "type", "function") and v is not None:
                if isinstance(v, dict) and isinstance(slot.get(k), dict):
                    slot[k] = {**slot[k], **v}
                else:
                    slot[k] = v
        return id(slot)  # Stable even when the provider omits or reuses indices.

    def finish(self, used_ids: set[str] | None = None) -> list[dict[str, Any]]:
        ordered = [slot for _, slot in sorted(self._slots, key=lambda pair: pair[0])]
        return _fill_chat_call_ids(ordered, used_ids)


def _chat_diag(err: Any) -> str:
    """The string error_detail shows: message, then detail, then error_description, or the string itself."""
    if isinstance(err, str):
        return err.strip()
    if not isinstance(err, dict):
        return ""
    for key in ("message", "detail", "error_description"):
        value = err.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _chat_choice_failure(choice: Any) -> dict[str, Any] | None:
    """An "error" finish or choice-level error fails the turn; code, type and retry_after_ms stay."""
    if not isinstance(choice, dict):
        return None
    raw, finish = choice.get("error"), choice.get("finish_reason")
    if finish != "error" and not raw:
        return None
    err = dict(raw) if isinstance(raw, dict) else ({"message": str(raw)} if raw else {})
    code = err.get("code") if err.get("code") not in (None, "") else err.get("type")
    err["code"] = (code.strip() if isinstance(code, str) else code) or "error"
    native = choice.get("native_finish_reason")
    native = native.strip() if isinstance(native, str) else ""
    note = ", ".join(part for part in ("finish_reason: error" if finish == "error" else "",
                                       f"native_finish_reason: {native}" if native else "") if part)
    text = _chat_diag(err)
    if note:
        err["message"] = f"{text} ({note})" if text else note
    elif not text:
        err["message"] = "error"
    return err


def _chat_json_finished(data: dict[str, Any]) -> bool:
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        return False
    choice = choices[0] or {}
    return bool(_chat_choice_failure(choice) or (
        isinstance(choice, dict) and isinstance(choice.get("message"), dict) and choice.get("finish_reason") is not None))


def _raise_chat_top(err: Any, choices: Any) -> None:
    """Code, type and retry_after_ms stay on this error; choice diagnostics are appended."""
    body = dict(err) if isinstance(err, dict) else {"message": str(err)}
    choice = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
    notes: list[str] = []
    if choice.get("finish_reason") == "error" or choice.get("error"):
        choice_text = _chat_diag(choice.get("error"))
        if choice_text:
            notes.append(choice_text)
        raw = choice.get("native_finish_reason")
        if isinstance(raw, str) and raw.strip():
            notes.append("native_finish_reason: " + raw.strip())
    if notes:
        text = _chat_diag(body)
        extra = ", ".join(notes)
        body["message"] = f"{text} ({extra})" if text else extra
    raise StreamFailure(body.get("code") or body.get("type"), json.dumps({"error": body}))


def _chat_mark_anthropic_cache(
    messages: list[dict[str, Any]],
    *,
    cache_control: dict[str, str] | None = None,
    request_ends: list[int] | None = None,
) -> list[dict[str, Any]]:
    """OpenRouter/gateway Anthropic `cache_control` breakpoints on `anthropic/*` / `claude-*` models.
    Never converts `role: "tool"` string content into a list, walks back from the tail if the last message
    has no cacheable text content, honors `cache_ttl`, and keeps a prior-turn boundary breakpoint so turns
    with >20 tool/content blocks stay inside Anthropic's 20-block cache lookback window."""
    control = dict(cache_control) if cache_control else {"type": "ephemeral"}
    out = [dict(m) for m in messages]

    def _cacheable(idx: int) -> bool:
        if idx < 0 or idx >= len(out):
            return False
        m = out[idx]
        if idx > 0 and m.get("role") not in ("user", "assistant"):
            return False
        c = m.get("content")
        return bool((isinstance(c, str) and c) or (isinstance(c, list) and c and isinstance(c[-1], dict)))

    targets: list[int] = [0] if _cacheable(0) else []
    tail_idx: int | None = None
    for idx in range(len(out) - 1, 0, -1):
        if _cacheable(idx):
            tail_idx = idx
            targets.append(idx)
            break
    if request_ends:
        # Reserve 1 breakpoint for the most recent prior turn end inside this message list (so compaction forks
        # reuse real prior breakpoints in original[:cut] rather than collapsing out-of-range ends onto cut - 1).
        unique_ends = sorted(set(request_ends), reverse=True)
        ordered_ends = [e for e in unique_ends if 0 < e < len(out)] + [e for e in unique_ends if e >= len(out)]
        for end in ordered_ends:
            if len(targets) >= 3:
                break
            idx = min(end - 1, (tail_idx - 1) if tail_idx is not None else len(out) - 2)
            while idx > 0 and not _cacheable(idx):
                idx -= 1
            if idx > 0 and idx not in targets:
                targets.append(idx)
    for idx in sorted(set(targets)):
        c = out[idx].get("content")
        if isinstance(c, str) and c:
            out[idx] = {**out[idx], "content": [{"type": "text", "text": c, "cache_control": dict(control)}]}
        elif isinstance(c, list) and c and isinstance(c[-1], dict) and "cache_control" not in c[-1]:
            blocks = list(c)
            blocks[-1] = {**blocks[-1], "cache_control": dict(control)}
            out[idx] = {**out[idx], "content": blocks}
    return out


class Chat:
    """OpenAI-compatible Chat Completions (OpenRouter, Gemini, DeepSeek, Kimi, Qwen, vLLM, Ollama, ...). The transcript
    is the `messages` list without the system message, which comes from prompt.md."""

    name = CHAT
    api_base = ""                 # no default: set api_base for the service you use
    api_key_env = "OPENAI_API_KEY"

    def user(self, parts: list[dict[str, Any]]) -> dict[str, Any]:
        if all(p.get("type") == "input_text" for p in parts):
            return {"role": "user", "content": "".join(p.get("text", "") for p in parts)}
        content = []
        for p in parts:
            if p.get("type") == "input_image":
                content.append({"type": "image_url", "image_url": {"url": p.get("image_url")}})
            elif p.get("type") in ("input_audio", "input_video_reference"):
                content.append(dict(p))
            else:
                content.append({"type": "text", "text": p.get("text", "")})
        return {"role": "user", "content": content}

    def note(self, text: str) -> dict[str, Any]:
        return {"role": "user", "content": text}

    def add_note(self, agent: Any, text: str) -> None:
        agent.items.append(self.note(text))

    def tool_result(self, call_id: str, output: str) -> dict[str, Any]:
        return {"role": "tool", "tool_call_id": call_id, "content": output}

    @staticmethod
    def _unpaired_for_assistant(items: list[dict[str, Any]], idx: int) -> list[Any]:
        item = items[idx]
        if not isinstance(item, dict) or item.get("role") != "assistant":
            return []
        calls = item.get("tool_calls") or []
        if not calls:
            return []
        counts: dict[Any, int] = {}
        j = idx + 1
        while j < len(items) and isinstance(items[j], dict) and items[j].get("role") == "tool":
            tid = items[j].get("tool_call_id")
            counts[tid] = counts.get(tid, 0) + 1
            j += 1
        missing: list[Any] = []
        for c in calls:
            if not isinstance(c, dict):
                continue
            cid = c.get("id")
            if counts.get(cid, 0) > 0:
                counts[cid] -= 1
            else:
                missing.append(cid)
        return missing

    def pair_calls(self, items: list[dict[str, Any]], text: str) -> int:
        """Missing tool messages go right after their assistant message, which must be followed by tool messages."""
        added = 0
        i = 0
        while i < len(items):
            missing = self._unpaired_for_assistant(items, i)
            if missing:
                new = [{"role": "tool", "tool_call_id": c, "content": text} for c in missing]
                items[i + 1:i + 1] = new
                added += len(new)
                i += 1 + len(new)
            else:
                i += 1
        return added

    def digest(self, resp: dict[str, Any], keep_reasoning: bool = True) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str]:
        msg = dict(resp.get("output") or {"role": "assistant", "content": ""})
        if not keep_reasoning:
            for k in ("reasoning_content", "reasoning", "reasoning_details"):
                msg.pop(k, None)
        if msg.get("tool_calls"):
            msg["tool_calls"] = [
                {**c, "function": {**c["function"],
                                   "arguments": _string_arguments(c["function"].get("arguments")) or "{}"}}
                if isinstance(c, dict) and isinstance(c.get("function"), dict)
                and not isinstance(c["function"].get("arguments"), str)
                else c
                for c in msg["tool_calls"]
            ]
        calls = [{"call_id": c.get("id"), "name": (c.get("function") or {}).get("name"),
                  "arguments": _string_arguments((c.get("function") or {}).get("arguments")) or "{}"}
                 for c in msg.get("tool_calls") or []]
        return [msg], calls, _text(msg.get("content"))

    def open_calls(self, items: list[dict[str, Any]]) -> list[str]:
        out: list[Any] = []
        for i in range(len(items)):
            out.extend(self._unpaired_for_assistant(items, i))
        return out

    def strip_images(self, items: list[dict[str, Any]]) -> int:
        removed = 0
        for it in items:
            if isinstance(it.get("content"), list):
                new = []
                for part in it["content"]:
                    if isinstance(part, dict) and part.get("type") in ("image_url", "input_image", "image"):
                        removed += 1
                        new.append({"type": "text", "text": IMAGE_REMOVED})
                    else:
                        new.append(part)
                it["content"] = new
        return removed

    def strip_reasoning(self, items: list[dict[str, Any]]) -> int:
        removed = 0
        for it in items:
            if not isinstance(it, dict):
                continue
            for key in ("reasoning_content", "reasoning", "reasoning_details"):
                if key in it:
                    del it[key]
                    removed += 1
            if isinstance(it.get("tool_calls"), list):
                for tc in it["tool_calls"]:
                    if isinstance(tc, dict):
                        for key in ("thought_signature", "extra_content"):
                            if key in tc:
                                del tc[key]
                                removed += 1
        return removed

    def tools(self, specs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                                  "parameters": _canonical_schema(t["parameters"])}} for t in specs]

    @staticmethod
    def normalize_parts(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Repair known content-part wrappers on send; the editable transcript keeps the original attachments
        and block names."""
        def part(block: Any) -> Any:
            if not isinstance(block, dict):
                return block
            kind = block.get("type")
            cache = {"cache_control": block["cache_control"]} if "cache_control" in block else {}
            if kind in ("input_text", "output_text") and isinstance(block.get("text"), str):
                return {"type": "text", "text": block["text"], **cache}
            if kind in ("input_audio", "input_video_reference"):
                return {"type": "text", "text": "[recording omitted for this model]", **cache}
            if kind not in ("image_url", "input_image", "image"):
                return block
            raw = block.get("image_url")
            if (kind == "image_url" and isinstance(raw, dict)
                    and isinstance(raw.get("url"), str) and raw["url"]):
                return block
            detail = block.get("detail")
            if kind == "image":
                source = block.get("source")
                raw = None
                if Anthropic.valid_image_source(source):
                    raw = (source["url"] if source["type"] == "url" else
                           f"data:{source['media_type']};base64,{source['data']}")
            # Models sometimes paste an entire image block into its own image_url field.
            while isinstance(raw, dict):
                detail = raw.get("detail", detail)
                if isinstance(raw.get("url"), str) and raw["url"]:
                    raw = raw["url"]
                    break
                raw = raw.get("image_url")
            if isinstance(raw, str) and raw:
                url = {"url": raw}
                if detail in ("auto", "low", "high"):
                    url["detail"] = detail
                return {"type": "image_url", "image_url": url, **cache}
            return {"type": "text", "text": "[harness] image not sent: missing or invalid image URL or source.",
                    **cache}

        return [{**m, "content": [part(b) for b in m["content"]]} if isinstance(m.get("content"), list) else m
                for m in items]

    def body(self, agent: Any) -> dict[str, Any]:
        cfg = agent.cfg
        host, raw, slug = _chat_target(cfg.get("api_base"), cfg.get("model"))
        send_reasoning, fill_empty = _chat_sends_reasoning(cfg.get("send_reasoning", "auto"), host, slug, agent.items)
        mistral = host.endswith("mistral.ai") or slug.startswith(_MISTRAL_MODELS)
        # Strict Chat gateways (Mistral, Gemini OpenAI-compat, Vertex, Bedrock) reject `role: "user"`
        # directly after `role: "tool"` without an intervening assistant message. For non-strict gateways
        # during mid-turn compaction forks, bridge ONLY before the final fork prompt so the earlier cached
        # prefix stays byte-for-byte identical to the live conversation.
        compacting = bool(getattr(agent, "_compacting", False))
        strict_tool_bridge = (
            mistral
            or "googleapis.com" in host
            or "bedrock-runtime" in host
            or slug.startswith("gemini-")
        )
        id_map: dict[str, str] = {}
        messages: list[dict[str, Any]] = [{"role": "system", "content": agent.prompt}]
        norm_items = self.normalize_parts(agent.items)
        last_idx = len(norm_items) - 1
        for idx, it in enumerate(norm_items):
            role = it.get("role")
            if role == "assistant":
                m = dict(it) if send_reasoning else {
                    k: v for k, v in it.items() if k not in ("reasoning_content", "reasoning", "reasoning_details")}
                has_reasoning = bool(m.get("reasoning_content") or m.get("reasoning") or m.get("reasoning_details"))
                if not m.get("content") and not m.get("tool_calls") and not (send_reasoning and has_reasoning):
                    continue                # nothing to send (a cut-off reply); most APIs reject it
                if m.get("content") is None:
                    m["content"] = ""       # several OpenAI-compatible gateways reject null assistant content
                if send_reasoning and fill_empty and m.get("tool_calls") and "reasoning_content" not in m:
                    m["reasoning_content"] = str(m.get("reasoning") or "")
                if mistral and m.get("tool_calls"):
                    m["tool_calls"] = [{**tc, "id": _mistral_id(tc.get("id"), id_map)} for tc in m["tool_calls"]]
                messages.append(m)
            elif role == "tool" and mistral:
                messages.append({**it, "tool_call_id": _mistral_id(it.get("tool_call_id"), id_map)})
            else:
                need_bridge = strict_tool_bridge or (compacting and idx == last_idx)
                if need_bridge and role == "user" and messages and messages[-1].get("role") == "tool":
                    messages.append({"role": "assistant", "content": "Done."})
                # A tool result the model wrote as content parts is refused by a gateway that wants a
                # string there; the transcript keeps what the model wrote.
                messages.append({**it, "content": _plain(it.get("content"))} if role == "tool" else it)
        is_umivo_host = _auth.is_umivo_host(host)
        if (
            not getattr(agent, "_disable_cache_control", False)
            and ("openrouter.ai" in host or is_umivo_host)
            and ("anthropic/" in raw or slug.startswith("claude-"))
        ):
            messages = _chat_mark_anthropic_cache(
                messages,
                cache_control=_anthropic_cache_control(cfg.get("cache_ttl")),
                request_ends=getattr(agent, "request_ends", None),
            )
        stream = bool(cfg.get("stream", True))
        body: dict[str, Any] = {"model": deployment(cfg["model"], cfg.get("accounts")), "messages": messages,
                                "tools": self.tools(agent.tools), "stream": stream}
        if cfg.get("prompt_cache_key", True) and (host == "api.openai.com" or is_umivo_host):
            body["prompt_cache_key"] = _session_uuid(agent.meta["session_id"])
        if stream and not getattr(agent, "_no_stream_options", False):
            body["stream_options"] = {"include_usage": True}
        if cfg.get("max_output_tokens"):
            key = "max_completion_tokens" if slug.startswith(("o1", "o3", "o4", "gpt-5", "gpt-6")) else "max_tokens"
            body[key] = int(cfg["max_output_tokens"])
        elif is_umivo_host and slug.startswith(("deepseek-v4", "deepseek-flash")):
            body["max_tokens"] = 32768
        body.update(_chat_effort(cfg.get("reasoning_effort"), host, slug))
        # Tool schemas must match the enabled handlers, including the legacy functions field.
        extra = cfg.get("request_extra")
        if isinstance(extra, dict):
            body.update({k: v for k, v in extra.items() if k not in ("tools", "functions")})
        return body

    def send(self, agent: Any, token: str | None, kind: str) -> dict[str, Any]:
        if not agent.cfg.get("api_base"):
            raise HTTPStatusError(400, json.dumps({"error": {"message": "openai-chat needs api_base, e.g. "
                                                             "https://openrouter.ai/api/v1"}}))
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if agent.cfg.get("prompt_cache_key", True):
            sid = _session_uuid(agent.meta["session_id"])
            headers["X-Session-ID"] = sid
            headers["Session-Id"] = sid
        url = str(agent.cfg["api_base"]).rstrip("/") + "/chat/completions"
        body = self.body(agent)
        agent.sending(body, "messages")
        try:
            out = _post(agent, url, headers, body, lambda resp: self.read_stream(resp, agent))
        except HTTPStatusError as exc:
            if exc.status == 400 and "stream_options" in exc.body and body.get("stream_options"):
                agent._no_stream_options = True
                body = self.body(agent)
                agent.sending(body, "messages")
                out = _post(agent, url, headers, body, lambda resp: self.read_stream(resp, agent))
            else:
                raise
        if isinstance(out, dict) and "output" in out and "usage" in out:   # assembled by read_stream
            self._record_request_end(agent, body)
            return out
        # A service that ignored "stream" answers with one JSON response, which must be a finished one.
        # A choice-local error is a finished failure, so a missing message is not an interrupt.
        if isinstance(out, dict) and out.get("error"):
            _raise_chat_top(out["error"], out.get("choices"))
        reply = check_json_reply(out, _chat_json_finished)
        res = self.from_json(reply, used_ids=_chat_used_call_ids(agent))
        self._record_request_end(agent, body)
        return res

    @staticmethod
    def _record_request_end(agent: Any, body: dict[str, Any]) -> None:
        host, raw, slug = _chat_target(agent.cfg.get("api_base"), agent.cfg.get("model"))
        if ("openrouter.ai" in host or _auth.is_umivo_host(host)) and ("anthropic/" in raw or slug.startswith("claude-")):
            ends = getattr(agent, "request_ends", None)
            if isinstance(ends, list):
                agent.request_ends = (ends + [len(body.get("messages") or [])])[-32:]

    def _build_result(self, out: dict[str, Any], usage: dict[str, Any], model: Any,
                      finish: Any, refused: bool, *, missing_done: bool = False) -> dict[str, Any]:
        res: dict[str, Any] = {
            "output": out, "usage": self.usage(usage), "model": model,
            "status": "incomplete" if finish == "length" else "completed",
            "refusal": {"type": "refusal"} if refused or finish == "content_filter" else None,
            "incomplete_details": {"reason": "length"} if finish == "length" else None,
        }
        if missing_done:
            res["missing_done"] = True
        return res

    def from_json(self, data: dict[str, Any], used_ids: set[str] | None = None) -> dict[str, Any]:
        choice = (data.get("choices") or [{}])[0]
        if not isinstance(choice, dict):
            choice = {}
        failure = _chat_choice_failure(choice)
        if failure is not None:                       # partial text here is not a completed turn
            raise StreamFailure(failure["code"], json.dumps({"error": failure}))
        msg = choice.get("message") if isinstance(choice.get("message"), dict) else {}
        out: dict[str, Any] = {"role": "assistant", "content": msg.get("content") or ""}
        if msg.get("tool_calls"):
            out["tool_calls"] = _fill_chat_call_ids(msg["tool_calls"], used_ids)
        if msg.get("reasoning_content") or msg.get("reasoning"):
            out["reasoning_content"] = msg.get("reasoning_content") or msg.get("reasoning")
        if msg.get("reasoning_details"):
            out["reasoning_details"] = msg["reasoning_details"]
        raw_usage = data.get("usage")
        return self._build_result(out, raw_usage if isinstance(raw_usage, dict) else {},
                                  data.get("model"), choice.get("finish_reason"), bool(msg.get("refusal")))

    @staticmethod
    def usage(u: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(u, dict):
            u = {}
        comp_details = u.get("completion_tokens_details") if isinstance(u.get("completion_tokens_details"), dict) else {}
        cached_reported = cache_read_tokens(u)
        written_reported = cache_write_tokens(u)
        # A gateway can finish the answer without reporting usage. Keep missing counts distinct from zero.
        prompt, completion = u.get("prompt_tokens"), u.get("completion_tokens")
        out: dict[str, Any] = {
            "input_tokens": int(prompt) if prompt not in (None, "") else None,
            "input_tokens_details": {"cached_tokens": cached_reported, "cache_write_tokens": written_reported},
            "output_tokens": int(completion) if completion not in (None, "") else None,
            "output_tokens_details": {"reasoning_tokens": int(comp_details.get("reasoning_tokens") or 0)},
        }
        if isinstance(u.get("cost"), (int, float)) and not isinstance(u.get("cost"), bool):
            out["cost_usd"] = float(u["cost"])
        return out

    @staticmethod
    def delta_text(delta: dict[str, Any]) -> str:
        # Some models (e.g. Mistral) stream `delta.content` as typed parts instead of a string.
        # Only text parts are the reply; other kinds (thinking) are not answer text.
        content = delta.get("content")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            return "".join(t for p in content if isinstance(p, dict) and p.get("type") == "text"
                           and isinstance((t := p.get("text")), str))
        return ""

    def read_stream(self, lines: Any, agent: Any) -> dict[str, Any]:
        content_parts: list[str] = []
        reasoning_parts: list[str] = []
        model, finish = None, None
        reasoning_details: list[dict[str, Any]] = []
        calls = _ChatCallAssembler()
        usage: dict[str, Any] = {}
        done = False
        started_reasoning = False
        refused = False
        rep = _RepetitionDetector()
        for _event, data in iter_sse(lines):
            if data.strip() == "[DONE]":
                done = True
                break
            try:
                chunk = json.loads(data)
            except json.JSONDecodeError:
                continue
            if not isinstance(chunk, dict):
                continue
            if chunk.get("error"):
                _raise_chat_top(chunk["error"], chunk.get("choices"))
            model = chunk.get("model") or model
            if isinstance(chunk.get("usage"), dict):
                usage = chunk["usage"]
            raw_choices = chunk.get("choices")
            for pos, choice in enumerate(raw_choices if isinstance(raw_choices, list) else ()):
                if not isinstance(choice, dict):
                    continue
                idx = choice.get("index")
                if (pos if idx is None else idx) != 0:
                    continue
                failure = _chat_choice_failure(choice)
                if failure is not None:               # before this delta can become a turn
                    raise StreamFailure(failure["code"], json.dumps({"error": failure}))
                delta = choice.get("delta") if isinstance(choice.get("delta"), dict) else {}
                refused = refused or bool(delta.get("refusal"))
                if delta.get("reasoning_details"):
                    _merge_stream_list(reasoning_details, delta["reasoning_details"])
                r_piece = delta.get("reasoning_content") or delta.get("reasoning")
                if isinstance(r_piece, str) and r_piece:
                    if not started_reasoning:
                        started_reasoning = True
                        agent._on_stream("response.reasoning_summary_part.added", {})
                    reasoning_parts.append(r_piece)
                    agent._on_stream("response.reasoning_summary_text.delta", {"delta": r_piece})
                    if rep.feed(r_piece, "reasoning"):
                        raise _repetition_error()
                piece = self.delta_text(delta)
                if piece:
                    content_parts.append(piece)
                    agent._on_stream("response.output_text.delta", {"delta": piece})
                    if rep.feed(piece):
                        raise _repetition_error()
                raw_tcs = delta.get("tool_calls")
                for tc in raw_tcs if isinstance(raw_tcs, list) else ():
                    slot = calls.add(tc)
                    if isinstance(tc, dict):
                        fn = tc.get("function")
                        if isinstance(fn, dict) and isinstance(fn.get("arguments"), str) and fn["arguments"]:
                            agent._on_stream("response.function_call_arguments.delta",
                                             {"delta": fn["arguments"], "output_index": tc.get("index", 0)})
                            if rep.feed(fn["arguments"], slot):
                                raise _repetition_error()
                finish = choice.get("finish_reason") or finish
        if not done and finish is None:
            raise StreamInterrupted("the stream ended before its final chunk")
        if started_reasoning:
            agent._on_stream("response.reasoning_summary_part.done", {})
        agent._on_stream("response.output_item.done", {})
        agent._on_stream("response.completed", {})
        content = "".join(content_parts)
        reasoning = "".join(reasoning_parts)
        tool_calls = calls.finish(_chat_used_call_ids(agent))
        msg: dict[str, Any] = {"role": "assistant", "content": content or ("" if tool_calls else None)}
        if tool_calls:
            msg["tool_calls"] = tool_calls
        if reasoning:
            msg["reasoning_content"] = reasoning
        if reasoning_details:
            msg["reasoning_details"] = _finalize_stream_list(reasoning_details)
        return self._build_result(msg, usage, model, finish, refused, missing_done=not done)

# ----------------------------------------------------------------------------------------------------------------- #
# Claude: adaptive thinking without block_binding (thinking blocks are kept with their signatures, and an edited
# transcript keeps them as it keeps reasoning items on GPT), the model's maximum output, harness notes as
# mid-conversation system messages, and prompt-cache breakpoints where the last requests ended. A response that a
# safety classifier stops ends the turn (agent.handle_refusal); it is never retried on another model.
MAX_TOKENS = 128000                    # max_output_tokens null = the model's maximum
CACHE_BREAKPOINTS = 4                  # the API's limit per request, the top-level automatic breakpoint included
# Models that take mid-conversation system messages; the others get harness notes as user text.
SYSTEM_MESSAGES = ("claude-opus-5-5", "claude-opus-5", "claude-opus-4-8", "claude-sonnet-5-5", "claude-haiku-5-5",
                   "claude-fable-5-2", "claude-fable-5-1", "claude-fable-5", "claude-mythos")


def claude_name(model: Any) -> str:
    """The Claude model name inside a gateway's (my-gateway-claude-opus-5-5 -> claude-opus-5-5)."""
    name = str(model or "")
    i = name.find("claude-")
    return name[i:] if i >= 0 else name


def deployment(model: Any, accounts: Any) -> str:
    """The name a request carries for *model*. *accounts* (config "accounts") maps a gateway prefix to one account
    behind it; LiteLLM names that deployment <prefix without its dash>/<model>@<account>:
    {"gw-": "team-a"} sends gw-gpt-6-astra as gw/gpt-6-astra@team-a. Everything else (display, price,
    context window) keeps the configured name; a model under no listed prefix goes as it is."""
    name = str(model or "")
    for prefix, account in (accounts or {}).items() if isinstance(accounts, dict) else ():
        if prefix and account and name.startswith(prefix) and len(name) > len(prefix):
            return f"{prefix.rstrip('-')}/{name[len(prefix):]}@{account}"
    return name


def _official_anthropic(cfg: dict[str, Any]) -> bool:
    base = str(cfg.get("api_base") or Anthropic.api_base).strip()
    host = (urllib.parse.urlparse(base).hostname or "").lower()
    return host == "api.anthropic.com"


def takes_system(model: str) -> bool:
    name = claude_name(model).lower()
    return name.startswith(SYSTEM_MESSAGES) or bool(
        re.match(r"^claude-(?:opus|sonnet|haiku|fable)-(?:[6-9]|\d{2,})", name)
    )


NO_ADAPTIVE_THINKING = ("claude-haiku-4-5", "claude-sonnet-4-5", "claude-opus-4-5", "claude-opus-4-1", "claude-opus-4-0",
                        "claude-sonnet-4-0", "claude-3")


VERTEX = re.compile(r"(?P<root>https?://[^/]+/v1)/projects/(?P<project>[^/]+)/locations/(?P<location>[^/]+)/?")


def anthropic_client(api_key: str, base_url: str, max_retries: int = 0, timeout: float = 300,
                     google: bool = False) -> Any:
    """An SDK client. Loopback addresses (a local gateway, a test double) never go through a proxy: the SDK mounts the
    system proxy for every host, and unlike urllib it ignores the macOS proxy exception list, so 127.0.0.1 would be
    sent to the proxy. A mount of None is httpx's own "no proxy" rule (the same one NO_PROXY produces).

    *google*: *api_key* is a Google access token and *base_url* a Vertex AI location
    (https://aiplatform.googleapis.com/v1/projects/<project>/locations/<location>); the SDK's Vertex client puts
    the model in the path and the API version in the body."""
    import anthropic
    kwargs: dict[str, Any] = {"base_url": base_url, "max_retries": max_retries, "timeout": timeout}
    if (urllib.parse.urlsplit(base_url).hostname or "").lower() in ("127.0.0.1", "localhost", "::1"):
        kwargs["http_client"] = anthropic.DefaultHttpxClient(
            mounts={"all://127.0.0.1": None, "all://localhost": None, "all://[::1]": None})
    vertex = VERTEX.fullmatch(base_url) if google else None
    if google and not vertex:
        raise ValueError(f"{base_url} is not a Vertex AI address like "
                         "https://aiplatform.googleapis.com/v1/projects/<project>/locations/global")
    if vertex:
        return anthropic.AnthropicVertex(access_token=api_key, project_id=vertex["project"],
                                         region=vertex["location"], **{**kwargs, "base_url": vertex["root"]})
    return anthropic.Anthropic(api_key=api_key, **kwargs)


class Anthropic:
    """Claude through the Messages API, using the official `anthropic` SDK. The transcript is the `messages` list
    (assistant turns are kept exactly as returned, thinking blocks and signatures included)."""

    name = ANTHROPIC
    api_base = "https://api.anthropic.com"
    api_key_env = "ANTHROPIC_API_KEY"

    def __init__(self) -> None:
        self._client: Any = None
        self._client_key: Any = None
        self._tracker_ref: list[_SocketTracker | None] = [None]

    def close(self) -> None:
        client, self._client, self._client_key = self._client, None, None
        self._tracker_ref[0] = None
        if client is not None:
            _close_quietly(client)

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:  # noqa: BLE001
            pass

    def _get_client(self, token: str, base_url: str, timeout: float, google: bool) -> Any:
        key = (token, base_url, timeout, google, anthropic_client)
        if self._client is not None and self._client_key == key:
            return self._client
        self.close()
        client = anthropic_client(token, base_url, timeout=timeout, google=google)
        _hook_httpx_sockets(client, self._tracker_ref)
        self._client, self._client_key = client, key
        return client

    def user(self, parts: list[dict[str, Any]]) -> dict[str, Any]:
        content = []
        for p in parts:
            parsed = _data_url(str(p.get("image_url", ""))) if p.get("type") == "input_image" else None
            if parsed:
                media, data = parsed
                content.append({"type": "image", "source": {"type": "base64", "media_type": media, "data": data}})
            else:
                content.append({"type": "text", "text": p.get("text", "")})
        return {"role": "user", "content": content}

    def note(self, text: str) -> dict[str, Any]:
        # A text block after the tool results, earlier copies left in place: append-only, so later thinking stays valid.
        return {"role": "user", "content": [{"type": "text", "text": text}]}

    def add_note(self, agent: Any, text: str) -> None:
        """A mid-conversation system message where the model takes one (on direct api.anthropic.com): only after a
        user message (one right after a system message is merged into it). Anywhere else the note is user text."""
        items = agent.items
        last = items[-1] if items else {}
        system = _official_anthropic(agent.cfg) and takes_system(agent.cfg["model"])
        if system and last.get("role") == "system" and isinstance(last.get("content"), str):
            last["content"] += "\n" + text
        elif system and last.get("role") == "user":
            items.append({"role": "system", "content": text})
        else:
            items.append(self.note(text))

    @staticmethod
    def _unpaired_for_assistant(items: list[dict[str, Any]], idx: int) -> list[Any]:
        item = items[idx]
        if not isinstance(item, dict) or item.get("role") != "assistant":
            return []
        content = item.get("content")
        if not isinstance(content, list):
            return []
        ids = [b.get("id") for b in content if isinstance(b, dict) and b.get("type") == "tool_use"]
        if not ids:
            return []
        counts: dict[Any, int] = {}
        j = idx + 1
        while j < len(items) and isinstance(items[j], dict) and items[j].get("role") == "user":
            uc = items[j].get("content")
            if not isinstance(uc, list):
                break
            found = False
            for b in uc:
                if isinstance(b, dict) and b.get("type") == "tool_result":
                    tid = b.get("tool_use_id")
                    counts[tid] = counts.get(tid, 0) + 1
                    found = True
            if not found:
                break
            j += 1
        missing: list[Any] = []
        for tid in ids:
            if counts.get(tid, 0) > 0:
                counts[tid] -= 1
            else:
                missing.append(tid)
        return missing

    def pair_calls(self, items: list[dict[str, Any]], text: str) -> int:
        """Missing results go in a user message right after their assistant message. On the wire it is joined with
        the results that follow (joined_results), and the API merges it with a user message after it, so the
        tool_result blocks come first, as they must."""
        added = 0
        i = 0
        while i < len(items):
            missing = self._unpaired_for_assistant(items, i)
            if missing:
                blocks = [{"type": "tool_result", "tool_use_id": t, "content": text, "is_error": True} for t in missing]
                items.insert(i + 1, {"role": "user", "content": blocks})
                added += len(blocks)
                i += 2
            else:
                i += 1
        return added

    @staticmethod
    def breakpoints(messages: list[dict[str, Any]]) -> int:
        """The `cache_control` blocks already in *messages*; together with static/top-level ones they count against the limit."""
        return sum(1 for m in messages if isinstance(m.get("content"), list)
                   for b in m["content"] if isinstance(b, dict) and "cache_control" in b)

    @staticmethod
    def cache_points(ends: list[int], messages: list[dict[str, Any]], budget: int = CACHE_BREAKPOINTS - 1,
                     include_last: bool = False) -> list[int]:
        """Messages that get an explicit prompt-cache breakpoint.

        On api.anthropic.com, top-level automatic caching covers the final message so up to three earlier request ends
        keep breakpoints (useful when the model edits transcript.json). On non-official gateways that drop top-level
        cache_control, `include_last` places a breakpoint on the final cacheable message within the remaining *budget*
        alongside prior turn ends. Breakpoints already in the transcript count against the limit."""
        def cacheable(m: dict[str, Any]) -> bool:
            c = m.get("content")
            if m.get("role") not in ("user", "assistant") or not isinstance(c, list) or not c:
                return False
            last = c[-1]
            return (isinstance(last, dict) and last.get("type") not in ("thinking", "redacted_thinking")
                    and not (last.get("type") == "text" and not last.get("text")) and "cache_control" not in last)
        used = Anthropic.breakpoints(messages)
        limit = budget - used
        if limit <= 0:
            return []
        points: list[int] = []
        if include_last:
            i = len(messages) - 1
            while i >= 0 and not cacheable(messages[i]):
                i -= 1
            if i >= 0:
                points.append(i)
        unique_ends = sorted(set(ends), reverse=True)
        # Prefer prior turn boundaries strictly inside *messages* so compaction SummaryRequest forks hit real
        # cached breakpoints inside original[:cut] instead of clamping newer tail ends onto len(messages) - 2.
        ordered_ends = [e for e in unique_ends if 0 < e < len(messages)] + [e for e in unique_ends if e >= len(messages)]
        for end in ordered_ends:
            if len(points) >= limit:
                break
            i = min(end - 1, len(messages) - 2)       # the final message has the automatic or tail breakpoint
            while i >= 0 and not cacheable(messages[i]):
                i -= 1
            if i >= 0 and i not in points:
                points.append(i)
        return sorted(points)

    def tool_result(self, call_id: str, output: str) -> dict[str, Any]:
        return {"role": "user", "content": [{"type": "tool_result", "tool_use_id": call_id, "content": output}]}

    @staticmethod
    def clean_block(block: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in block.items() if v is not None}

    def digest(self, resp: dict[str, Any], keep_reasoning: bool = True) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str]:
        blocks = [self.clean_block(b) for b in resp.get("output") or []
                  if isinstance(b, dict) and (keep_reasoning or b.get("type") not in ("thinking", "redacted_thinking"))]
        text = "".join(t for b in blocks if b.get("type") == "text" and isinstance((t := b.get("text")), str))
        calls = []
        cut = resp.get("stop_reason") in ("max_tokens", "refusal")
        for b in blocks:
            if b.get("type") == "tool_use":
                calls.append({"call_id": b.get("id"), "name": b.get("name"), "arguments": json.dumps(b.get("input")),
                              "invalid": "the response was cut off before this call was complete; it was not run"
                              if cut else None})
        return ([{"role": "assistant", "content": blocks}] if blocks else []), calls, text

    def open_calls(self, items: list[dict[str, Any]]) -> list[str]:
        out: list[Any] = []
        for i in range(len(items)):
            out.extend(self._unpaired_for_assistant(items, i))
        return out

    def strip_images(self, items: list[dict[str, Any]]) -> int:
        removed = 0

        def clean(content: list[Any]) -> list[Any]:
            nonlocal removed
            out = []
            for b in content:
                if isinstance(b, dict) and b.get("type") == "image":
                    removed += 1
                    out.append({"type": "text", "text": IMAGE_REMOVED})
                elif isinstance(b, dict) and b.get("type") == "tool_result" and isinstance(b.get("content"), list):
                    out.append({**b, "content": clean(b["content"])})
                else:
                    out.append(b)
            return out

        for it in items:
            if isinstance(it.get("content"), list):
                it["content"] = clean(it["content"])
        return removed

    def strip_reasoning(self, items: list[dict[str, Any]]) -> int:
        removed = 0
        for it in items:
            if it.get("role") == "assistant" and isinstance(it.get("content"), list):
                kept = [b for b in it["content"] if not (isinstance(b, dict) and b.get("type") in ("thinking", "redacted_thinking"))]
                removed += len(it["content"]) - len(kept)
                it["content"] = kept
        return removed

    @staticmethod
    def sendable(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """What of the transcript can go out; the transcript itself keeps everything. The API rejects a thinking block
        without its signature (a reply cut off mid-thinking), redacted thinking without data and an empty text block,
        and a message left with no content; any of them would fail every later request of the session."""
        def ok(b: Any) -> bool:
            if not isinstance(b, dict):
                return True
            kind = b.get("type")
            if kind == "thinking":
                return bool(b.get("signature"))
            if kind == "redacted_thinking":
                return bool(b.get("data"))
            if kind == "text":
                return bool(b.get("text"))
            return True
        def wire_block(b: Any) -> Any:
            if isinstance(b, dict) and b.get("type") in ("input_audio", "input_video_reference"):
                cache = {"cache_control": b["cache_control"]} if "cache_control" in b else {}
                return {"type": "text", "text": "[recording omitted for this model]", **cache}
            return b

        out = []
        for m in items:
            c = m.get("content")
            if isinstance(c, list):
                kept = [wire_block(b) for b in c if ok(b)]
                if not kept:
                    continue
                m = m if len(kept) == len(c) and all(a is b for a, b in zip(kept, c)) else {**m, "content": kept}
            elif not c:
                continue
            out.append(m)
        return out

    @staticmethod
    def joined_results(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Consecutive user messages made only of tool results go out as one; the transcript keeps one per result.
        Anthropic's API joins them itself. An Anthropic-compatible endpoint that does not finds the later results of
        parallel calls missing from the message after the calls and refuses every request of the session."""
        def results(m: dict[str, Any]) -> bool:
            c = m.get("content")
            return (m.get("role") == "user" and isinstance(c, list) and bool(c)
                    and all(isinstance(b, dict) and b.get("type") == "tool_result" for b in c))
        out: list[dict[str, Any]] = []
        for m in messages:
            if out and results(m) and results(out[-1]):
                out[-1] = {**out[-1], "content": out[-1]["content"] + m["content"]}
            else:
                out.append(m)
        return out

    def tools(self, specs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        # Streamed requests: tool inputs (patches can be long) stream as generated; they are validated before running.
        return [{"name": t["name"], "description": t["description"], "input_schema": _canonical_schema(t["parameters"]),
                 "eager_input_streaming": True} for t in specs]

    @staticmethod
    def valid_image_source(source: Any) -> bool:
        """Check the source schema, not the payload: existing API-native images must keep their bytes and URLs."""
        if not isinstance(source, dict):
            return False
        if source.get("type") == "url":
            return isinstance(source.get("url"), str) and bool(source["url"])
        return (source.get("type") == "base64"
                and source.get("media_type") in ("image/png", "image/jpeg", "image/gif", "image/webp")
                and isinstance(source.get("data"), str) and bool(source["data"]))

    def materialize_images(self, items: list[dict[str, Any]], workdir: str, max_bytes: Any = None) -> list[dict[str, Any]]:
        """Resolve local image blocks only on the wire, so a bad attachment cannot poison later turns."""
        limit = MAX_MATERIALIZED_IMAGE_BYTES
        if isinstance(max_bytes, (int, float)) and 0 < max_bytes < limit:
            limit = int(max_bytes)

        def image(block: dict[str, Any]) -> dict[str, Any]:
            if self.valid_image_source(block.get("source")):
                return block
            cache = {"cache_control": block["cache_control"]} if "cache_control" in block else {}

            def unavailable(reason: str) -> dict[str, Any]:
                return {"type": "text", "text": "[harness] image not sent: " + reason, **cache}

            raw = block.get("path")
            if not isinstance(raw, str) or not raw:
                return unavailable("missing or invalid source and no local image path.")
            if "\x00" in raw:
                return unavailable("local image path contains a NUL byte.")
            try:
                path = Path(raw).expanduser()
                if not path.is_absolute():
                    path = Path(workdir) / path
                if os.environ.get("UMIVO_WEB_CLOUD") == "1":
                    ws = Path(workdir).expanduser().resolve()
                    resolved = path.resolve()
                    if resolved != ws and ws not in resolved.parents:
                        return unavailable("local image path must stay inside workspace.")
                # Pipes and devices can block a model call indefinitely; only regular files are attachments.
                if not path.is_file():
                    return unavailable(f"{raw!r} does not exist or is not a regular file.")
                if Path.open is _ORIG_PATH_OPEN and hasattr(os, "O_NONBLOCK"):
                    fd = os.open(str(path), os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0))
                    try:
                        st = os.fstat(fd)
                        if not stat.S_ISREG(st.st_mode):
                            os.close(fd)
                            return unavailable(f"{raw!r} does not exist or is not a regular file.")
                        if st.st_size > limit:
                            os.close(fd)
                            return unavailable(f"{raw!r} exceeds the {limit:,} byte image limit.")
                        f_cm = os.fdopen(fd, "rb")
                    except BaseException:
                        os.close(fd)
                        raise
                else:
                    f_cm = path.open("rb")
                with f_cm as f:
                    try:
                        st = os.fstat(f.fileno())
                        if not stat.S_ISREG(st.st_mode):
                            return unavailable(f"{raw!r} does not exist or is not a regular file.")
                        if st.st_size > limit:
                            return unavailable(f"{raw!r} exceeds the {limit:,} byte image limit.")
                    except (AttributeError, OSError):
                        pass
                    head = f.read(min(12, limit + 1))
                    mime = image_mime(head)
                    if not mime:
                        return unavailable(f"{raw!r} is not a supported PNG, JPEG, GIF or WEBP image.")
                    rest = f.read(limit - len(head) + 1)
                    if len(head) + len(rest) > limit:
                        return unavailable(f"{raw!r} exceeds the {limit:,} byte image limit.")
                    data = head + rest
            except (OSError, ValueError, RuntimeError) as exc:
                return unavailable(f"could not read {raw!r}: {exc}")
            return {"type": "image", "source": {"type": "base64", "media_type": mime,
                                               "data": base64.b64encode(data).decode("ascii")}, **cache}

        def content(blocks: list[Any]) -> list[Any]:
            out = []
            for b in blocks:
                if isinstance(b, dict) and b.get("type") == "image":
                    out.append(image(b))
                elif isinstance(b, dict) and b.get("type") == "tool_result" and isinstance(b.get("content"), list):
                    out.append({**b, "content": content(b["content"])})
                else:
                    out.append(b)
            return out

        return [{**m, "content": content(m["content"])} if isinstance(m.get("content"), list) else m for m in items]

    def params(self, agent: Any) -> dict[str, Any]:
        cfg = agent.cfg
        model = cfg["model"]
        official = _official_anthropic(cfg)
        old = claude_name(model).startswith(NO_ADAPTIVE_THINKING)
        max_tokens = int(cfg.get("max_output_tokens") or (64000 if old else MAX_TOKENS))
        messages = self.materialize_images(self.joined_results(self.sendable(agent.items)),
                                           cfg.get("workdir") or _osutil.default_workdir(), cfg.get("image_max_bytes"))
        system = official and takes_system(model)
        # A system message must precede an assistant message or end the list. One that does not (the person's next
        # message, or an item the model appended to its transcript, follows it), and every one on a model that takes
        # none or goes through a non-official gateway, goes as user text on the wire; the transcript keeps it as it is.
        messages = [dict(m, role="user") if m.get("role") == "system" and not (
            system and (i + 1 == len(messages) or messages[i + 1].get("role") == "assistant")) else m
            for i, m in enumerate(messages)]
        # On mid-turn compaction, the summary fork prompt (role="user") immediately follows a tool_result user
        # message; merge them into one user message so strict Bedrock/Vertex/Anthropic gateways never 400 on
        # consecutive user roles (tool_result blocks remain first, followed by the fork prompt text).
        if (getattr(agent, "_compacting", False) and len(messages) >= 2
                and messages[-1].get("role") == "user" and messages[-2].get("role") == "user"):
            prev_c = messages[-2].get("content")
            last_c = messages[-1].get("content")
            prev_blocks = list(prev_c) if isinstance(prev_c, list) else [{"type": "text", "text": str(prev_c or "")}]
            last_blocks = list(last_c) if isinstance(last_c, list) else [{"type": "text", "text": str(last_c or "")}]
            messages = [*messages[:-2], {**messages[-2], "content": prev_blocks + last_blocks}]
        tools = self.tools(agent.tools)
        prompt: Any = agent.prompt
        use_cache_control = not getattr(agent, "_disable_cache_control", False)
        control = _anthropic_cache_control(cfg.get("cache_ttl")) if use_cache_control else None
        if not official and control is not None:
            # Gateways and translators often drop top-level cache_control, so mark system[0] and tools[-1] explicitly.
            if prompt:
                prompt = [{"type": "text", "text": prompt, "cache_control": dict(control)}]
            if tools:
                tools[-1] = {**tools[-1], "cache_control": dict(control)}
        params: dict[str, Any] = {
            "model": deployment(model, cfg.get("accounts")), "max_tokens": max_tokens, "system": prompt,
            "messages": messages, "tools": tools,
        }
        if official and control is not None:
            params["cache_control"] = dict(control)
        effort = str(cfg.get("reasoning_effort") or "medium")
        if not old and effort in ("none", "off"):    # Claude has no "none" effort: thinking is turned off instead
            params["thinking"] = {"type": "disabled"}
        elif not old:
            thinking: dict[str, Any] = {"type": "adaptive"}
            if cfg.get("reasoning_summary"):
                thinking["display"] = "summarized"
            params["thinking"] = thinking
            params["output_config"] = {"effort": effort}
        if not cfg.get("parallel_tool_calls", True):
            params["tool_choice"] = {"type": "auto", "disable_parallel_tool_use": True}
        return params

    @staticmethod
    def _may_be_cache_limit_error(exc: Any) -> bool:
        """True if an Anthropic 400/422 refusal is explicitly about cache_control/breakpoints, or is an opaque
        gateway error without a known unrelated cause (effort, thinking signature, context overflow, images, tools)."""
        body = json.dumps(exc.body) if isinstance(exc.body, (dict, list)) else str(getattr(exc, "body", "") or exc)
        low = body.lower()
        if any(k in low for k in ("cache_control", "cache breakpoint", "cache_breakpoint", "blocks with cache")):
            return True
        if any(k in low for k in (
            "effort", "thinking", "signature", "tool_use", "tool_result", "image",
            "prompt is too long", "context_length", "max_tokens", "token", "model",
        )):
            return False
        return True

    def send(self, agent: Any, token: str | None, kind: str) -> dict[str, Any]:
        try:
            import anthropic
        except ImportError:
            raise HTTPStatusError(400, json.dumps({"error": {"message": "the Anthropic provider needs the anthropic "
                                                             "package: pip install anthropic"}})) from None
        if not token:
            env = key_env(agent.cfg, self)
            need = f"set {env}" if env else 'name the variable that holds the key for this address ("api_key_env")'
            raise HTTPStatusError(401, json.dumps({"error": {"type": "authentication_error", "message": need}}))
        client = self._get_client(token, str(agent.cfg.get("api_base") or self.api_base),
                                  response_timeout(agent), agent.cfg.get("auth") == "google")
        official = _official_anthropic(agent.cfg)
        params = self.params(agent)
        use_cache_control = not getattr(agent, "_disable_cache_control", False)
        control = _anthropic_cache_control(agent.cfg.get("cache_ttl")) if use_cache_control else None
        static_used = (0 if official else
                       int(isinstance(params.get("system"), list)
                           and any(isinstance(b, dict) and "cache_control" in b for b in params["system"]))
                       + int(any(isinstance(t, dict) and "cache_control" in t for t in params.get("tools") or [])))
        max_budget = CACHE_BREAKPOINTS - 1 if official else CACHE_BREAKPOINTS - static_used
        budget = min(int(getattr(agent, "_cache_budget", max_budget)), max_budget)
        try:
            for retried in (False, True):      # a second refusal is reported like any other
                points = (
                    self.cache_points(agent.request_ends, params["messages"], budget=budget,
                                      include_last=not official)
                    if use_cache_control and control is not None
                    else []
                )
                # the SDK's own serialization may differ from json.dumps(params)
                agent.sending(params, "messages", points, control)
                wire = (
                    {**params, "messages": mark_cache_points(params["messages"], points, control)}
                    if points and control is not None
                    else params
                )
                stream_kwargs = dict(wire)
                if agent.cfg.get("prompt_cache_key", True):
                    stream_kwargs["extra_headers"] = {"x-session-id": _session_uuid(agent.meta["session_id"])}
                try:
                    with _SocketTracker(agent) as tracker:
                        self._tracker_ref[0] = tracker
                        tracker.add_on_abort(lambda: _abort_httpx_pool(client))
                        try:
                            with client.beta.messages.stream(**stream_kwargs) as stream:
                                agent._response_started = True
                                agent._resp = stream
                                try:
                                    kinds: dict[int, str] = {}
                                    # The SDK drops ping events and SSE comments, so only reply events reach this loop.
                                    with _StallWatch(tracker, stall_timeout(agent)) as watch:
                                        rep = _RepetitionDetector()
                                        for event in stream:
                                            watch.data()
                                            delta = getattr(event, "delta", None)
                                            if delta is not None:
                                                part = (getattr(delta, "text", None) or getattr(delta, "thinking", None)
                                                        or getattr(delta, "partial_json", None))
                                                if rep.feed(part, getattr(event, "index", 0)):
                                                    raise _repetition_error()
                                            self.relay(agent, event, kinds)
                                        watch.ended()
                                    try:
                                        msg = stream.get_final_message()
                                    except AssertionError:
                                        # The SDK asserts a non-None snapshot, which is only created on message_start;
                                        # an empty stream (0 events before EOF) is retried like a cut stream.
                                        agent._check_cancel()
                                        raise StreamInterrupted("the stream ended before message_stop (no message)") from None
                                finally:
                                    agent._resp = None
                        finally:
                            self._tracker_ref[0] = None
                    break
                except anthropic.APIStatusError as exc:
                    # A gateway can put a breakpoint of its own on the request, so one that carries the whole limit is
                    # refused for as long as it stays there; one fewer breakpoint keeps the session going.
                    if retried or not (exc.status_code in (400, 422) and budget > 0 and len(points) > 0
                                       and self.breakpoints(params["messages"]) + len(points) >= budget
                                       and self._may_be_cache_limit_error(exc)):
                        raise
                    budget -= 1
                    agent._cache_budget = budget
                    agent.journal("cache_points_reduced", breakpoints=budget)
        except anthropic.APIStatusError as exc:
            status = exc.status_code
            if status == 200 and isinstance(exc.body, dict):
                # Errors like overloaded_error can arrive inside a 200 stream after message_start;
                # the stream's 200 is not a reply status.
                err = exc.body.get("error")
                err_type = err.get("type") if isinstance(err, dict) else None
                if isinstance(err_type, str):
                    status = {
                        "overloaded_error": 529, "api_error": 500, "server_error": 500,
                        "rate_limit_error": 429, "rate_limit_exceeded": 429, "timeout_error": 408,
                    }.get(err_type, status)
            body = json.dumps(exc.body) if isinstance(exc.body, (dict, list)) else str(exc.body or exc.message)
            raise HTTPStatusError(status, body, _retry_after(getattr(exc.response, "headers", None))) from None
        except anthropic.APITimeoutError:
            self.close()
            agent._check_cancel()
            raise TimeoutError("the Anthropic API timed out") from None
        except anthropic.APIConnectionError as exc:
            self.close()
            agent._check_cancel()
            cause = f" ({exc.__cause__})" if exc.__cause__ else ""     # "Connection refused" is said only there
            raise ConnectionError(f"Anthropic API connection failed: {exc}{cause}") from None
        except BaseException as exc:
            self.close()
            agent._check_cancel()                 # a stream closed by cancel() surfaces as some transport error
            # The SDK translates httpx transport errors when sending a request, not while reading an open stream.
            for cls in type(exc).__mro__:
                if (cls.__module__ or "").startswith("httpx"):
                    if cls.__name__ in ("ReadTimeout", "TimeoutException", "ConnectTimeout", "PoolTimeout"):
                        raise TimeoutError("the Anthropic API stream timed out") from None
                    if cls.__name__ in ("ConnectError", "ReadError", "WriteError", "RemoteProtocolError"):
                        raise ConnectionError(f"the Anthropic API stream failed: {exc}") from None
            raise
        data = msg.to_dict()
        if not data.get("stop_reason"):
            # The SDK assembles whatever arrived: a stream cut before message_delta/message_stop (a dropped connection,
            # a proxy that closes cleanly on an upstream failure) yields a message with no stop reason, often a thinking
            # block without its signature. It is not a reply; retry rather than keep it.
            agent._check_cancel()
            raise StreamInterrupted("the stream ended before message_stop (no stop_reason)")
        agent.request_ends = (agent.request_ends + [len(params["messages"])])[-32:]
        u = data.get("usage") or {}
        read_reported = cache_read_tokens(u)
        written_reported = cache_write_tokens(u)
        read, written = read_reported or 0, written_reported or 0
        raw_inp = u.get("input_tokens")
        raw_out = u.get("output_tokens")
        inp = (int(raw_inp) + read + written) if raw_inp not in (None, "") else None
        out = int(raw_out) if raw_out not in (None, "") else None
        stop = data.get("stop_reason")
        details = {"reason": stop, **({"stop_details": data["stop_details"]} if data.get("stop_details") else {})}
        return {"output": data.get("content") or [], "model": data.get("model"), "stop_reason": stop,
                "status": "incomplete" if stop in ("max_tokens", "model_context_window_exceeded") else "completed",
                "incomplete_details": details if stop in ("max_tokens", "refusal", "model_context_window_exceeded")
                else None,
                "refusal": (data.get("stop_details") or {"type": "refusal"}) if stop == "refusal" else None,
                "input_transformations": data.get("input_transformations"),
                "usage": {"input_tokens": inp,
                          "input_tokens_details": {"cached_tokens": read_reported,
                                                   "cache_write_tokens": written_reported},
                          "output_tokens": out,
                          "output_tokens_details": {"reasoning_tokens": 0}}}

    @staticmethod
    def relay(agent: Any, event: Any, kinds: dict[int, str]) -> None:
        """Pass streamed events on in the Responses event names the display understands."""
        t = getattr(event, "type", "")
        if t == "content_block_start":
            kinds[event.index] = event.content_block.type
            if event.content_block.type == "thinking":
                agent._on_stream("response.reasoning_summary_part.added", {})
        elif t == "content_block_delta":
            d = event.delta
            if d.type == "text_delta":
                agent._on_stream("response.output_text.delta", {"delta": d.text})
            elif d.type == "thinking_delta":
                agent._on_stream("response.reasoning_summary_text.delta", {"delta": d.thinking})
            else:
                agent._check_cancel()
        elif t == "content_block_stop":
            kind = kinds.get(event.index)
            agent._on_stream("response.reasoning_summary_part.done" if kind == "thinking"
                             else "response.output_item.done", {})
        elif t == "message_stop":
            agent._on_stream("response.completed", {})
        else:
            agent._check_cancel()


class Copilot(Chat):
    """Official SDK inference, using Chat-shaped editable history and Umivo-owned tool execution."""

    name = COPILOT
    api_base = "https://api.githubcopilot.com"
    api_key_env = "COPILOT_GITHUB_TOKEN"

    def __init__(self) -> None:
        self.bridge = None

    def close(self) -> None:
        if self.bridge is not None:
            self.bridge.close()

    def send(self, agent: Any, token: str | None, kind: str) -> dict[str, Any]:
        try:
            from . import copilot
        except ImportError:
            import copilot
        cfg = agent.cfg
        if (cfg.get("gateway") or (cfg.get("api_base") or self.api_base).rstrip("/") != self.api_base
                or cfg.get("auth") not in (None, "auto") or cfg.get("request_extra")
                or cfg.get("max_output_tokens")):
            raise HTTPStatusError(400, "Copilot uses the official SDK sign-in; custom endpoints, authentication "
                                  "modes, request_extra and max_output_tokens are not supported.")
        if self.bridge is None:
            self.bridge = copilot.Bridge()
        body = {"model": cfg["model"], "prompt": agent.prompt, "items": agent.items, "tools": agent.tools,
                "effort": cfg.get("reasoning_effort")}
        agent.sending(body, "items")
        agent._last_transport = "copilot-sdk"
        agent._resp = self.bridge

        rep = _RepetitionDetector()

        def notify(message: dict[str, Any]) -> None:
            if message.get("event"):
                rep.response_event(message["event"], message.get("data") or {})
                agent._response_started = True
                agent._on_stream(message["event"], message.get("data") or {})
        try:
            return self.bridge.request("call", body, timeout=response_timeout(agent), notify=notify,
                                       check=agent._check_cancel)
        except copilot.CopilotError as exc:
            agent._check_cancel()
            raise HTTPStatusError(exc.status, str(exc)) from None
        finally:
            agent._resp = None


PROVIDERS = {RESPONSES: Responses, CHAT: Chat, ANTHROPIC: Anthropic, COPILOT: Copilot}


# ---- switching APIs mid-session (/model across Responses, Anthropic Messages and Chat Completions) ----------------- #
FORMAT_NAMES = {RESPONSES: "OpenAI Responses", ANTHROPIC: "Anthropic Messages", CHAT: "Chat Completions"}
_OTHER_URL_IMAGE = "[harness] an image that was not inline data was left out when the transcript changed format"
_ANTHROPIC_TOOL_ID = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")


def _anthropic_id(raw: Any, mapping: dict[str, str]) -> str:
    """Anthropic rejects tool_use IDs outside `^[a-zA-Z0-9_-]{1,64}$` (Responses IDs may have `|` or >64 chars)."""
    s = str(raw or "")
    if s in mapping:
        return mapping[s]
    if _ANTHROPIC_TOOL_ID.match(s) and s not in mapping.values():
        mapping[s] = s
        return s
    stem = re.sub(r"[^a-zA-Z0-9_-]", "_", s)[:48].strip("_") or "call"
    cand = f"{stem}_{hashlib.sha256(s.encode('utf-8')).hexdigest()[:12]}"[:64]
    mapping[s] = cand
    return cand


def _plain(content: Any) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "".join(t for p in content if isinstance(p, dict)
                   and p.get("type") in ("text", "input_text", "output_text") and isinstance((t := p.get("text")), str))


def _anthropic_parts(content: Any) -> list[dict[str, Any]]:
    if isinstance(content, str):
        return [{"type": "text", "text": content}] if content else []
    out: list[dict[str, Any]] = []
    for p in content or []:
        t = p.get("type") if isinstance(p, dict) else None
        if t in ("input_text", "output_text", "text") and p.get("text"):
            out.append({"type": "text", "text": p["text"]})
        elif t == "refusal" and p.get("refusal"):
            out.append({"type": "text", "text": p["refusal"]})
        elif t in ("input_image", "image_url"):
            raw_url = p.get("image_url")
            url = raw_url.get("url") if isinstance(raw_url, dict) else raw_url
            data = _data_url(str(url or ""))
            out.append({"type": "image", "source": {"type": "base64", "media_type": data[0], "data": data[1]}}
                       if data else {"type": "text", "text": _OTHER_URL_IMAGE})
        elif t in ("input_audio", "input_video_reference"):
            out.append(dict(p))
    return out


def to_anthropic(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A Responses transcript as Messages API messages. Encrypted reasoning only works for the model that wrote it,
    so it is left out; calls and their outputs become tool_use / tool_result blocks with valid IDs."""
    out: list[dict[str, Any]] = []
    id_map: dict[str, str] = {}

    def push(role: str, blocks: list[dict[str, Any]]) -> None:
        if not blocks:
            return
        if role == "assistant" and out and out[-1]["role"] == "assistant":
            out[-1]["content"].extend(blocks)
        else:
            out.append({"role": role, "content": list(blocks)})

    for it in items:
        t, role = it.get("type"), it.get("role")
        if t == "function_call":
            try:
                inp = json.loads(it.get("arguments") or "{}")
            except ValueError:
                inp = {}
            push("assistant", [{"type": "tool_use", "id": _anthropic_id(it.get("call_id"), id_map),
                                "name": it.get("name"), "input": inp if isinstance(inp, dict) else {}}])
        elif t == "function_call_output":
            o = it.get("output")
            push("user", [{"type": "tool_result", "tool_use_id": _anthropic_id(it.get("call_id"), id_map),
                           "content": o if isinstance(o, str) else (_anthropic_parts(o) or "")}])
        elif t == "reasoning":
            continue
        elif role in ("developer", "system"):
            out.append({"role": "system", "content": _plain(it.get("content"))})
        elif role in ("user", "assistant"):
            push(role, _anthropic_parts(it.get("content")))
    return out


def _responses_parts(blocks: list[Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for b in blocks:
        t = b.get("type") if isinstance(b, dict) else None
        if t in ("text", "input_text", "output_text") and b.get("text"):
            out.append({"type": "input_text", "text": b["text"]})
        elif t == "image":
            src = b.get("source") or {}
            out.append({"type": "input_image", "image_url": f"data:{src.get('media_type')};base64,{src.get('data')}"}
                       if src.get("type") == "base64" else {"type": "input_text", "text": _OTHER_URL_IMAGE})
        elif t == "image_url":
            raw_url = b.get("image_url")
            url = raw_url.get("url") if isinstance(raw_url, dict) else raw_url
            if url:
                out.append({"type": "input_image", "image_url": str(url)})
        elif t == "input_image" and b.get("image_url"):
            out.append({"type": "input_image", "image_url": str(b["image_url"])})
        elif t in ("input_audio", "input_video_reference"):
            out.append(dict(b))
    return out


def to_responses(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A Messages API transcript as Responses items. Thinking blocks only verify for the model that wrote them, so
    they are left out; images inside tool results follow all adjacent tool outputs as a user message."""
    out: list[dict[str, Any]] = []
    pending_images: list[dict[str, Any]] = []

    def flush_images() -> None:
        if pending_images:
            out.append({"type": "message", "role": "user", "content": list(pending_images)})
            pending_images.clear()

    for it in items:
        role, c = it.get("role"), it.get("content")
        if role == "system":
            flush_images()
            out.append({"type": "message", "role": "developer", "content": [{"type": "input_text", "text": _plain(c)}]})
            continue
        blocks = [{"type": "text", "text": c}] if isinstance(c, str) else [b for b in c or [] if isinstance(b, dict)]
        if role == "assistant":
            flush_images()
            texts: list[dict[str, Any]] = []
            for b in blocks:
                if b.get("type") == "text" and b.get("text"):
                    texts.append({"type": "output_text", "text": b["text"]})
                elif b.get("type") == "tool_use":
                    if texts:
                        out.append({"type": "message", "role": "assistant", "content": texts})
                        texts = []
                    out.append({"type": "function_call", "call_id": b.get("id"), "name": b.get("name"),
                                "arguments": json.dumps(b.get("input") or {})})
            if texts:
                out.append({"type": "message", "role": "assistant", "content": texts})
        elif role == "user":
            parts: list[dict[str, Any]] = []
            for b in blocks:
                if b.get("type") == "tool_result":
                    rc = b.get("content")
                    sub = _responses_parts(rc) if isinstance(rc, list) else []
                    text = _plain(rc) if isinstance(rc, list) else str(rc or "")
                    out.append({"type": "function_call_output", "call_id": b.get("tool_use_id"), "output": text})
                    # Defer images so parallel tool_result outputs stay contiguous in Responses and Chat transcripts.
                    pending_images.extend(p for p in sub if p["type"] == "input_image")
                else:
                    parts += _responses_parts([b])
            if parts:
                out.append({"type": "message", "role": "user", "content": [*pending_images, *parts]})
                pending_images.clear()
        else:
            flush_images()
    flush_images()
    return out


def responses_to_chat(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A Responses transcript as Chat Completions messages. Encrypted reasoning is dropped."""
    out: list[dict[str, Any]] = []
    chat = Chat()
    for it in items:
        t, role = it.get("type"), it.get("role")
        if t == "reasoning":
            continue
        if t == "function_call":
            call = {"id": it.get("call_id"), "type": "function",
                    "function": {"name": it.get("name") or "", "arguments": it.get("arguments") or "{}"}}
            if out and out[-1].get("role") == "assistant":
                out[-1].setdefault("tool_calls", []).append(call)
            else:
                out.append({"role": "assistant", "content": "", "tool_calls": [call]})
        elif t == "function_call_output":
            o = it.get("output")
            out.append({"role": "tool", "tool_call_id": it.get("call_id"),
                        "content": o if isinstance(o, str) else _plain(o)})
        elif role in ("developer", "system"):
            out.append(chat.note(_plain(it.get("content"))))
        elif role == "user":
            c = it.get("content")
            out.append({"role": "user", "content": c} if isinstance(c, str) else chat.user(_responses_parts(c or [])))
        elif role == "assistant":
            text = _plain(it.get("content"))
            if text:
                if out and out[-1].get("role") == "assistant" and not out[-1].get("tool_calls"):
                    out[-1]["content"] = (out[-1].get("content") or "") + text
                else:
                    out.append({"role": "assistant", "content": text})
    return out


def chat_to_responses(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A Chat Completions transcript as Responses items. Vendor-specific reasoning fields are left out."""
    out: list[dict[str, Any]] = []
    for it in items:
        role, c = it.get("role"), it.get("content")
        if role in ("system", "developer"):
            out.append({"type": "message", "role": "developer", "content": [{"type": "input_text", "text": _plain(c)}]})
        elif role == "user":
            parts = [{"type": "input_text", "text": c}] if isinstance(c, str) else _responses_parts(c or [])
            if parts:
                out.append({"type": "message", "role": "user", "content": parts})
        elif role == "assistant":
            text = _plain(c)
            if text:
                out.append({"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text}]})
            for tc in it.get("tool_calls") or []:
                fn = tc.get("function") or {}
                out.append({"type": "function_call", "call_id": tc.get("id"), "name": fn.get("name"),
                            "arguments": fn.get("arguments") or "{}"})
        elif role == "tool":
            out.append({"type": "function_call_output", "call_id": it.get("tool_call_id"),
                        "output": c if isinstance(c, str) else _plain(c)})
    return out


def _strip_reasoning(items: list[dict[str, Any]], provider: str) -> list[dict[str, Any]]:
    """Drop vendor/endpoint-specific reasoning items or blocks when moving between connections on one API."""
    if provider == RESPONSES:
        return [it for it in items if not (isinstance(it, dict) and it.get("type") == "reasoning")]
    if provider == ANTHROPIC:
        out: list[dict[str, Any]] = []
        for it in items:
            if isinstance(it, dict) and it.get("role") == "assistant" and isinstance(it.get("content"), list):
                blocks = [b for b in it["content"]
                          if not (isinstance(b, dict) and b.get("type") in ("thinking", "redacted_thinking"))]
                if not blocks:
                    continue
                out.append({**it, "content": blocks})
            else:
                out.append(it)
        return out
    out = []
    for it in items:
        if isinstance(it, dict) and it.get("role") == "assistant":
            cleaned = {k: v for k, v in it.items()
                       if k not in ("reasoning_content", "reasoning", "reasoning_details")}
            if isinstance(cleaned.get("tool_calls"), list):
                cleaned["tool_calls"] = [
                    {k: v for k, v in tc.items() if k not in ("thought_signature", "extra_content")}
                    if isinstance(tc, dict) else tc
                    for tc in cleaned["tool_calls"]
                ]
            if not cleaned.get("content") and not cleaned.get("tool_calls"):
                continue
            out.append(cleaned)
        else:
            out.append(it)
    return out


def convert(items: list[dict[str, Any]], src: str, dst: str, *,
            strip_reasoning: bool = False) -> list[dict[str, Any]] | None:
    """*items* in the transcript format of *dst*, or None when *src* or *dst* is unknown."""
    if src == dst and src in PROVIDERS:
        return _strip_reasoning(items, src) if strip_reasoning else items
    to_resp = {RESPONSES: lambda x: x, ANTHROPIC: to_responses,
               CHAT: chat_to_responses, COPILOT: chat_to_responses}.get(src)
    from_resp = {RESPONSES: lambda x: x, ANTHROPIC: to_anthropic,
                 CHAT: responses_to_chat, COPILOT: responses_to_chat}.get(dst)
    return from_resp(to_resp(items)) if to_resp and from_resp else None

def get(name: str | None) -> Any:
    try:
        return PROVIDERS[name or RESPONSES]()
    except KeyError:
        raise ValueError(f"unknown provider {name!r}; choose one of {', '.join(PROVIDERS)}") from None


def key_env(cfg: dict[str, Any], provider: Any) -> str | None:
    """The variable that holds the API key of a session with this config. One the config names is used as named. The
    provider's own (OPENAI_API_KEY, ANTHROPIC_API_KEY) stands in only at the provider's own address: that key is
    that service's, and an address set for another service must name the key it is to be sent."""
    named = cfg.get("api_key_env")
    if named:
        return str(named)
    own = str(provider.api_base or "").rstrip("/")
    return provider.api_key_env if own and str(cfg.get("api_base") or own).rstrip("/") == own else None


def api_key(env_name: str | None) -> str | None:
    """The key named *env_name*: from the environment, else the one saved under that name with `umivo login
    <provider>` (auth.json)."""
    if not env_name:
        return None
    env_val = (os.environ.get(env_name) or "").strip()
    if env_val:
        return env_val
    try:
        saved = (_auth.Store().api_keys().get(env_name) or "").strip()
        return saved or None
    except Exception:  # noqa: BLE001  (a task container without a home directory: there is nothing saved to find)
        return None

