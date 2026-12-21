"""A lossless record of what the model was sent and what came back, cheap enough to keep for every call.

The trace lives outside every directory the model reads or edits (trace_dir()): it holds the context the model
removed, so the model must not be able to look it up there. Two files:

    blobs.jsonl      every distinct JSON value once, keyed by the sha256 of its JSON: {"h": ..., "v": ...}
    requests.jsonl   per attempt to call the model, a request line and then its outcome:
        {"n": 7, "kind": "request", "ts": ..., "turn": 5, "frame": h, "key": "input", "keep": 41, "add": [h, ...],
         "items": 43, "sha": ..., "bytes": ...}
        {"n": 7, "kind": "response", "ts": ..., "ok": true, "latency_s": ..., "output": [h, ...], "usage": {...}}
        {"n": 8, "kind": "response", "ts": ..., "ok": false, "status": 429, "error": "<the whole error body>"}
                     per context edit, the hashes it removed, added (what the model wrote) and the list after it:
        {"kind": "edit", "ts": ..., "turn": 9, "when": "mid-turn", "removed": [h, ...], "added": [h, ...], "after": [...]}
                     and notes about a request, such as a streamed reasoning summary:
        {"n": 7, "kind": "summary", "ts": ..., "text": "**Checking the tests** ..."}
    A Claude request line may also carry "cache_points": [i, ...]: the items that were sent with a
    prompt-cache breakpoint on their last block. The items are stored unmarked, so a breakpoint that moves from call
    to call does not make an unchanged item look edited; body() puts the breakpoints back.

A request is its frame (everything but the item list: model, instructions, tools, settings) with the item list put
back under `key`; the list is the first `keep` items of the previous request's list followed by `add`. Retries and
the usual append-only growth therefore cost a few hashes per call, and the transcript's items are stored once however
often they are sent. `sha` is the sha256 of json.dumps(request), the bytes sent over HTTP, so rebuild() can be checked.

Nothing here is shown to the model; the record only grows (resumed sessions continue it).
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from collections import Counter
from pathlib import Path
from typing import Any, Iterable, Iterator

HOLE = "<items>"                                       # where the item list sits in a stored frame


def trace_dir(root: Path) -> Path:
    """Where the trace of a run rooted at *root* goes: beside it, never inside. A Umivo session
    ($UMIVO_HOME/sessions/<id>) uses $UMIVO_HOME/trace/<id>; anything else a hidden sibling, .<name>.trace."""
    root = Path(root)
    if not root.name:
        root = root.resolve()
    if root.parent.name == "sessions":
        return root.parent.parent / "trace" / root.name
    return root.parent / f".{root.name}.trace"


def _json(v: Any) -> str:
    return json.dumps(v, ensure_ascii=False, separators=(",", ":"))   # key order kept: a rebuilt request is exact


def _sha(text: str | bytes) -> str:
    return hashlib.sha256(text.encode("utf-8", "backslashreplace") if isinstance(text, str) else text).hexdigest()


def mark_cache_points(items: list[Any], points: list[int] | None,
                      cache_control: dict[str, Any] | None = None) -> list[Any]:
    """*items* with a prompt-cache breakpoint on the last content block of each item in *points*; the items passed in
    are not changed."""
    if not points:
        return items
    control = cache_control or {"type": "ephemeral"}
    out = list(items)
    for i in points:
        if not isinstance(i, int) or isinstance(i, bool) or not (0 <= i < len(out)):
            continue
        item = out[i]
        if not isinstance(item, dict):
            continue
        raw_content = item.get("content")
        if not isinstance(raw_content, list) or not raw_content or not isinstance(raw_content[-1], dict):
            continue
        content = list(raw_content)
        content[-1] = {**content[-1], "cache_control": control}
        out[i] = {**item, "content": content}
    return out


class Trace:
    def __init__(self, directory: Path) -> None:
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.blobs, self.requests = self.dir / "blobs.jsonl", self.dir / "requests.jsonl"
        self.seen: set[str] = set()
        self.n, self.last = 0, []                       # the highest request number and latest item hashes
        self.ended: set[Path] = set()                   # the files whose last line this Trace has checked (_append)
        self._offsets = {self.blobs: 0, self.requests: 0}
        self.sync()

    def sync(self) -> None:
        """Take up trace records appended by another writer before recording under the session lock."""
        for rec in _records(self._tail(self.blobs)):
            h = rec.get("h")
            if isinstance(h, str) and len(h) == 64 and "v" in rec:
                self.seen.add(h)
        for rec in _records(self._tail(self.requests)):
            if rec.get("kind") == "request" and isinstance(rec.get("n"), int) and isinstance(rec.get("keep"), int):
                add = rec.get("add")
                if isinstance(add, list):
                    self.n = max(self.n, rec["n"])
                    self.last[rec["keep"]:] = add

    def _tail(self, path: Path) -> Iterator[bytes]:
        try:
            f = path.open("rb")
        except FileNotFoundError:
            return
        with f:
            f.seek(self._offsets[path])
            for line in f:
                if not line.endswith(b"\n"):          # an active writer may finish this line after we open the trace
                    self._offsets[path] = f.tell() - len(line)
                    return
                yield line
            self._offsets[path] = f.tell()

    def put(self, value: Any) -> str:
        text = _json(value)
        h = _sha(text)
        if h not in self.seen:
            self._append(self.blobs, f'{{"h":"{h}","v":{text}}}\n')
            self.seen.add(h)
        return h

    def _put_many(self, values: list[Any]) -> list[str]:
        hashes: list[str] = []
        pending: list[str] = []
        for value in values:
            text = _json(value)
            h = _sha(text)
            if h not in self.seen:
                pending.append(f'{{"h":"{h}","v":{text}}}\n')
                self.seen.add(h)
            hashes.append(h)
        if pending:
            self._append(self.blobs, "".join(pending))
        return hashes

    def request(self, body: dict[str, Any], key: str, turn: int, cache_points: list[int] | None = None,
                cache_control: dict[str, Any] | None = None) -> int:
        """Record a request about to be sent (its items unmarked, *cache_points* beside them); returns its number for
        response()."""
        items_list = body.get(key) or []
        frame = {k: HOLE if k == key else v for k, v in body.items()}
        all_hs = self._put_many([*items_list, frame])
        hs, frame_h = all_hs[:-1], all_hs[-1]
        keep = 0
        while keep < min(len(hs), len(self.last)) and hs[keep] == self.last[keep]:
            keep += 1
        sent = ({**body, key: mark_cache_points(items_list, cache_points, cache_control)}
                if cache_points else body)
        raw = json.dumps(sent, ensure_ascii=False).encode("utf-8", "backslashreplace")
        self.n += 1
        cache = {}
        if cache_points:
            cache["cache_points"] = list(cache_points)
            if cache_control:
                cache["cache_control"] = cache_control
        self._write({"n": self.n, "kind": "request", "ts": round(time.time(), 3), "turn": turn,
                     "frame": frame_h, "key": key,
                     "keep": keep, "add": hs[keep:], "items": len(hs), "sha": _sha(raw), "bytes": len(raw), **cache})
        self.last = hs
        return self.n

    def response(self, n: int, ok: bool, **fields: Any) -> None:
        if isinstance(fields.get("output"), list):
            fields["output"] = self._put_many(fields["output"])
        self._write({"n": n, "kind": "response", "ts": round(time.time(), 3), "ok": ok, **fields})

    def note(self, n: int | None, kind: str, **fields: Any) -> None:
        """Something else about request n, e.g. a streamed reasoning summary ("summary", text=...)."""
        self._write({"n": n, "kind": kind, "ts": round(time.time(), 3), **fields})

    def edit(self, turn: int, when: str, old: list[dict[str, Any]], new: list[dict[str, Any]]) -> None:
        """A context edit: the items before it (`old`, without this turn's tail) and after it (`new`)."""
        def unmatched(hashes: list[str], other: list[str]) -> list[str]:
            remaining = Counter(other)
            result = []
            for h in hashes:
                if remaining[h]:
                    remaining[h] -= 1
                else:
                    result.append(h)
            return result

        combined = self._put_many([*old, *new])
        before, after = combined[:len(old)], combined[len(old):]
        self._write({"kind": "edit", "ts": round(time.time(), 3), "turn": turn, "when": when,
                     "removed": unmatched(before, after), "added": unmatched(after, before),
                     "after": after})

    def _write(self, rec: dict[str, Any]) -> None:
        self._append(self.requests, _json(rec) + "\n")

    def _append(self, path: Path, line: str) -> None:
        data = line.encode("utf-8", "backslashreplace")
        with open(path, "ab+") as f:                 # appending: every write lands at the end, whatever was read
            fixed = False
            if path not in self.ended:
                # A crash can leave the last line cut short: end it, or this record would join it and be skipped
                # with it. Checked on this Trace's first write, so a process that only opens a session writes nothing.
                end = f.seek(0, os.SEEK_END)
                if end:
                    f.seek(end - 1)
                    if f.read(1) != b"\n":
                        f.seek(0, os.SEEK_END)
                        f.write(b"\n")
                        fixed = True
                self.ended.add(path)
            start = f.seek(0, os.SEEK_END)
            written = f.write(data)
            f.flush()                                # tell() must see where the append actually landed
            end = f.tell()
            if not fixed and start == self._offsets[path] and end - written == start:
                self._offsets[path] = end


# ---- reading ---------------------------------------------------------------------------------------------------- #
def _records(lines: Iterable[bytes]) -> Iterator[dict[str, Any]]:
    for line in lines:
        try:
            rec = json.loads(line)
        except ValueError:                            # a line cut by a crash mid-write
            continue
        if isinstance(rec, dict):
            yield rec


def _lines(path: Path) -> Iterator[dict[str, Any]]:
    try:
        f = open(path, "rb")                          # bytes: a cut can also fall inside a multi-byte character
    except FileNotFoundError:
        return
    with f:
        yield from _records(f)


class Reader:
    """Rebuilds what a run's model calls sent and received, and what its context edits did, from its trace dir."""

    def __init__(self, directory: Path) -> None:
        d = Path(directory)
        self.blobs = {rec["h"]: rec["v"] for rec in _lines(d / "blobs.jsonl")
                      if isinstance(rec.get("h"), str) and "v" in rec}
        self.requests: dict[int, dict[str, Any]] = {}
        self.responses: dict[int, list[dict[str, Any]]] = {}
        self.edits: list[dict[str, Any]] = []
        self.notes: list[dict[str, Any]] = []             # e.g. reasoning summaries
        last: list[str] = []
        for rec in _lines(d / "requests.jsonl"):
            kind = rec.get("kind")
            if kind == "request" and isinstance(rec.get("n"), int) and isinstance(rec.get("keep"), int) and isinstance(rec.get("add"), list):
                rec["list"] = last = last[:rec["keep"]] + rec["add"]
                self.requests[rec["n"]] = rec
            elif kind == "edit":
                self.edits.append(rec)
            elif kind == "response" and isinstance(rec.get("n"), int):
                self.responses.setdefault(rec["n"], []).append(rec)
            else:
                self.notes.append(rec)

    def body(self, n: int) -> dict[str, Any]:
        """Request n exactly as it was sent."""
        rec = self.requests[n]
        frame = dict(self.blobs[rec["frame"]])
        frame[rec["key"]] = mark_cache_points([self.blobs[h] for h in rec["list"]], rec.get("cache_points"),
                                              rec.get("cache_control"))
        return frame

    def check(self, n: int) -> bool:
        return _sha(json.dumps(self.body(n), ensure_ascii=False).encode("utf-8", "backslashreplace")) == self.requests[n]["sha"]

    def output(self, n: int) -> list[Any] | None:
        for rec in self.responses.get(n, []):
            if rec.get("ok") and isinstance(rec.get("output"), list):
                return [self.blobs[h] for h in rec["output"]]
        return None
