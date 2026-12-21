"""Built-in Hashline file reader and surgical editor (`file_edit`) for Umivo.

Inspired by Can Bölük's *The Harness Problem* / `oh-my-pi`: every line returned by `read` is tagged with a
2-character hex content hash (`142:a3| def foo():`). Edits reference those `line:hash` anchors instead of
reproducing raw whitespace/indentation or brittle unified diffs. For shell reads, edits can also target a
unique exact block of whole lines with `old`:
  - Eliminates whitespace/escaping retry spirals (especially on DeepSeek, Qwen, Gemini, and Windows).
  - Atomically rejects stale edits when the underlying file changed, returning fresh `line:hash|` context so
    the model can retry immediately without an extra read turn.
  - Preserves original line endings (LF/CRLF), trailing newline state, and POSIX file permissions.

Standard library only, Python 3.9 syntax compatible.
"""
from __future__ import annotations

import contextlib
import difflib
import hashlib
import json
import os
import re
import stat
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Iterator

try:
    from . import browser_tool as _browser_tool, osutil as _osutil
except ImportError:  # standalone runtime loaded via importlib
    import browser_tool as _browser_tool  # type: ignore[no-redef]
    import osutil as _osutil  # type: ignore[no-redef]

SUPPORTED_ACTIONS = ("read", "edit", "write")
SUPPORTED_OPS = ("replace", "insert_after", "insert_before", "delete")
DEFAULT_READ_LINES = 250
MAX_READ_LINES = 500
MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_READ_OUTPUT_CHARS = 36_000
MAX_MISMATCH_CONTEXT_CHARS = 16_000
MAX_MISMATCH_LINE_CHARS = 2_000
MAX_DIFF_CHARS = 3000
MAX_UPDATED_CONTEXT_LINES = 80
MAX_EDITS_PER_CALL = 64

_ANCHOR_RE = re.compile(r"^\s*L?(\d+)\s*[:#]\s*([0-9a-fA-F]{2})(?:\s*(?:\|.*)?)?$")
_ECHOED_PREFIX_RE = re.compile(r"^(\d+)[:#]([0-9a-fA-F]{2})\| ?")
_RELOCATE_RADIUS = 15
_GIT_PROTECTED_RELS = ("hooks", "config", "config.worktree")

_is_umivo_api_base = _browser_tool._is_umivo_api_base
_is_cloud_mode = _browser_tool._is_cloud_mode


class HashlineError(Exception):
    """Expected operational error returned cleanly to the model as a tool message."""


def is_enabled(cfg: dict[str, Any] | None) -> bool:
    """Enable `file_edit` automatically on Umivo sessions or when explicitly configured."""
    if not isinstance(cfg, dict) or cfg.get("file_edit") is False:
        return False
    return (
        cfg.get("file_edit") is True
        or _is_cloud_mode()
        or str(cfg.get("api_key_env") or "").strip() == "UMIVO_API_KEY"
        or _is_umivo_api_base(str(cfg.get("api_base") or "").strip())
    )


def tool_spec() -> dict[str, Any]:
    return {
        "type": "function",
        "name": "file_edit",
        "description": (
            "Read returns PNG/JPEG/GIF/WebP images or line:hash|text (1-based inclusive, default 250, max 500 lines). "
            "Atomic non-overlapping edits: replace (default) or delete unique whole lines via old or start/end "
            "line:hash anchors (inclusive). Insert via anchor. content excludes hashes. Write replaces the whole file."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": list(SUPPORTED_ACTIONS)},
                "path": {"type": "string"},
                "start_line": {"type": "integer"},
                "end_line": {"type": "integer"},
                "edits": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "op": {"type": "string", "enum": list(SUPPORTED_OPS)},
                            "old": {"type": "string", "description": "Exact unique whole lines to replace/delete instead of anchors."},
                            "start": {"type": "string"},
                            "end": {"type": "string"},
                            "anchor": {"type": "string", "description": "line:hash anchor for insert_after/insert_before."},
                            "content": {"type": "string"},
                        },
                        "additionalProperties": False,
                    },
                },
                "content": {"type": "string"},
            },
            "required": ["action", "path"],
            "additionalProperties": False,
        },
    }


def line_hash(line: str) -> str:
    """Deterministic 2-char lowercase hex hash for one line (CRLF/LF-invariant)."""
    normalized = line.rstrip("\r\n")
    return hashlib.blake2b(normalized.encode("utf-8", "surrogateescape"), digest_size=1).hexdigest()


def format_line(line_no: int, line: str) -> str:
    return f"{line_no}:{line_hash(line)}| {line}"


def format_window(lines: list[str], start_line: int, end_line: int) -> str:
    if not lines:
        return "(empty file)"
    lo = max(1, start_line)
    hi = min(len(lines), end_line)
    if lo > hi:
        return ""
    return "\n".join(format_line(n, lines[n - 1]) for n in range(lo, hi + 1))


def _format_mismatch_line(line_no: int, line: str, max_chars: int = MAX_MISMATCH_LINE_CHARS) -> str:
    """Format one line with its exact full-line hash, clipping overly long text for error context."""
    prefix = f"{line_no}:{line_hash(line)}| "
    full = prefix + line
    if len(full) <= max_chars:
        return full
    suffix = f"… [{len(line):,} chars total; line truncated]"
    keep = max(0, max_chars - len(prefix) - len(suffix))
    return prefix + line[:keep] + suffix


def _format_mismatch_windows(
    lines: list[str],
    shown_windows: list[tuple[int, int]],
    max_chars: int = MAX_MISMATCH_CONTEXT_CHARS,
) -> str:
    """Format mismatch context windows within a strict character budget."""
    if not lines or not shown_windows:
        return ""
    out: list[str] = []
    used = 0
    omitted = False
    multi = len(shown_windows) > 1
    for w_idx, (lo, hi) in enumerate(shown_windows):
        if w_idx > 0 and multi:
            sep = "---"
            if used + len(sep) + 1 > max_chars:
                omitted = True
                break
            out.append(sep)
            used += len(sep) + 1
        lo_c = max(1, lo)
        hi_c = min(len(lines), hi)
        for n in range(lo_c, hi_c + 1):
            remaining = max_chars - used - (1 if out else 0)
            if remaining < 80 and out:
                omitted = True
                break
            line_cap = min(MAX_MISMATCH_LINE_CHARS, max(80, remaining))
            entry = _format_mismatch_line(n, lines[n - 1], line_cap)
            added = len(entry) + (1 if out else 0)
            if out and used + added > max_chars:
                omitted = True
                break
            out.append(entry)
            used += added
        if omitted:
            break
    body = "\n".join(out)
    if omitted:
        body += "\n…[remaining mismatch context omitted; read file for fresh anchors]…"
    return body


def _format_bounded_window(
    lines: list[str], start_line: int, end_line: int, max_chars: int = MAX_READ_OUTPUT_CHARS,
) -> tuple[str, int, bool]:
    """Format `start_line..end_line` within *max_chars* without silently dropping lines.

    Returns `(body, actual_end_line, truncated)` where *actual_end_line* is the exact last line included.
    """
    if not lines:
        return "(empty file)", 0, False
    lo = max(1, start_line)
    hi = min(len(lines), end_line)
    if lo > hi:
        return "", lo - 1, False
    out: list[str] = []
    used = 0
    actual_end = lo - 1
    truncated = False
    for n in range(lo, hi + 1):
        entry = format_line(n, lines[n - 1])
        added = len(entry) + (1 if out else 0)
        if out and used + added > max_chars:
            truncated = True
            break
        if not out and len(entry) > max_chars:
            out.append(entry[:max_chars] + "\n…[line truncated; inspect slices with bash]…")
            actual_end = n
            truncated = True
            break
        out.append(entry)
        used += added
        actual_end = n
    body = "\n".join(out)
    if truncated and actual_end < hi and not body.endswith("…"):
        body += f"\n…[output limit reached at line {actual_end}; pass start_line={actual_end + 1} to continue]…"
    return body, actual_end, truncated


def parse_anchor(raw: Any, field: str = "anchor") -> tuple[int, str]:
    """Parse `'142:a3'` (or `'142:a3| ...'`) into `(142, 'a3')`."""
    if not isinstance(raw, str):
        raise HashlineError(f"invalid {field}: expected 'line:hash' string (e.g. '42:a3')")
    m = _ANCHOR_RE.match(raw)
    if not m:
        raise HashlineError(f"invalid {field} {raw!r}: expected 'line:hash' format like '42:a3'")
    line_no = int(m.group(1))
    if line_no < 1:
        raise HashlineError(f"invalid {field} {raw!r}: line numbers are 1-based")
    return line_no, m.group(2).lower()


def _split_content_lines(content: str, *, anchored: bool = True) -> list[str]:
    """Split replacement/inserted text into individual logical lines (without line terminators)."""
    if content == "":
        return []
    text = content.replace("\r\n", "\n").replace("\r", "\n")
    if text.endswith("\n"):
        text = text[:-1]
    raw_lines = text.split("\n")
    return _strip_echoed_prefixes(raw_lines) if anchored else raw_lines


def _strip_echoed_prefixes(lines: list[str]) -> list[str]:
    """Strip accidental echoed `42:a3| ` prefixes ONLY if every non-empty line carries a monotonic anchor prefix."""
    non_empty = [ln for ln in lines if ln != ""]
    if not non_empty:
        return lines
    parsed_nums: list[int] = []
    for ln in non_empty:
        m = _ECHOED_PREFIX_RE.match(ln)
        if not m:
            return lines
        parsed_nums.append(int(m.group(1)))
    if len(parsed_nums) > 1 and any(b < a for a, b in zip(parsed_nums, parsed_nums[1:])):
        return lines
    return [_ECHOED_PREFIX_RE.sub("", ln, count=1) if ln != "" else "" for ln in lines]


def _read_regular_bytes(path: Path) -> bytes:
    """Safely read up to MAX_FILE_BYTES from a regular file without ever blocking on FIFOs/devices."""
    try:
        st = path.stat()
    except FileNotFoundError:
        raise HashlineError(f"file not found: {path}") from None
    except OSError as exc:
        raise HashlineError(f"cannot stat {path}: {exc.strerror or exc}") from None
    if stat.S_ISDIR(st.st_mode):
        raise HashlineError(f"path is a directory, not a file: {path}")
    if not stat.S_ISREG(st.st_mode):
        raise HashlineError(f"path is not a regular file: {path}")
    if st.st_size > MAX_FILE_BYTES:
        raise HashlineError(
            f"file is too large ({st.st_size:,} bytes > {MAX_FILE_BYTES:,} byte limit); inspect slices with bash"
        )
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(str(path), flags)
    except FileNotFoundError:
        raise HashlineError(f"file not found: {path}") from None
    except OSError as exc:
        raise HashlineError(f"cannot read {path}: {exc.strerror or exc}") from None
    try:
        fst = os.fstat(fd)
        if stat.S_ISDIR(fst.st_mode):
            raise HashlineError(f"path is a directory, not a file: {path}")
        if not stat.S_ISREG(fst.st_mode):
            raise HashlineError(f"path is not a regular file: {path}")
        if fst.st_size > MAX_FILE_BYTES:
            raise HashlineError(
                f"file is too large ({fst.st_size:,} bytes > {MAX_FILE_BYTES:,} byte limit); inspect slices with bash"
            )
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, min(65536, MAX_FILE_BYTES + 1 - total))
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_FILE_BYTES:
                raise HashlineError(
                    f"file is too large (> {MAX_FILE_BYTES:,} byte limit); inspect slices with bash"
                )
            chunks.append(chunk)
        return b"".join(chunks)
    except HashlineError:
        raise
    except OSError as exc:
        raise HashlineError(f"cannot read {path}: {exc.strerror or exc}") from None
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def _read_text_file(path: Path) -> tuple[list[str], list[str], str, bool, bytes]:
    """Read UTF-8 text file -> `(lines_without_eol, per_line_eols, default_eol, has_bom, raw_bytes)`."""
    raw = _read_regular_bytes(path)
    if b"\x00" in raw:
        raise HashlineError(f"binary file cannot be read/edited with file_edit: {path}")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise HashlineError(f"file is not valid UTF-8 text: {path}") from None
    has_bom = text.startswith("\ufeff")
    if has_bom:
        text = text[1:]
    if text == "":
        return [], [], "\n", has_bom, raw
    lines: list[str] = []
    line_eols: list[str] = []
    crlf_count = 0
    lf_count = 0
    pos = 0
    n = len(text)
    while pos < n:
        nl = text.find("\n", pos)
        if nl == -1:
            lines.append(text[pos:])
            line_eols.append("")
            break
        if nl > pos and text[nl - 1] == "\r":
            lines.append(text[pos:nl - 1])
            line_eols.append("\r\n")
            crlf_count += 1
        else:
            lines.append(text[pos:nl])
            line_eols.append("\n")
            lf_count += 1
        pos = nl + 1
    default_eol = "\r\n" if crlf_count > lf_count else "\n"
    return lines, line_eols, default_eol, has_bom, raw


def _render_bytes(lines: list[str], eol: str, trailing_newline: bool, has_bom: bool = False) -> bytes:
    prefix = b"\xef\xbb\xbf" if has_bom else b""
    if not lines:
        return prefix
    body = eol.join(lines)
    if trailing_newline:
        body += eol
    return prefix + body.encode("utf-8")


def _render_exact_bytes(lines: list[str], line_eols: list[str], has_bom: bool = False) -> bytes:
    prefix = b"\xef\xbb\xbf" if has_bom else b""
    if not lines:
        return prefix
    body = "".join(ln + eol for ln, eol in zip(lines, line_eols))
    return prefix + body.encode("utf-8")


def _short_sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:16]


def resolve_target_path(raw_path: str, workdir: Path, *, confine_to_workdir: bool) -> tuple[Path, str]:
    """Resolve *raw_path* against *workdir*. Enforces workspace containment when *confine_to_workdir* is True."""
    cleaned = str(raw_path or "").strip()
    if not cleaned:
        raise HashlineError("path must be a non-empty string")
    if "\x00" in cleaned:
        raise HashlineError("path contains a null byte")
    ws = workdir.resolve()
    cand = Path(os.path.expanduser(cleaned))
    if not cand.is_absolute():
        cand = ws / cand
    try:
        resolved = cand.resolve()
    except OSError as exc:
        raise HashlineError(f"invalid path {cleaned!r}: {exc.strerror or exc}") from None
    if confine_to_workdir and resolved != ws and ws not in resolved.parents:
        raise HashlineError(f"path {cleaned!r} escapes the workspace directory ({ws})")
    try:
        display = resolved.relative_to(ws).as_posix()
    except ValueError:
        display = str(resolved)
    return resolved, display


def _normalize_edits(lines: list[str], raw_edits: Any) -> list[dict[str, Any]]:
    """Validate all edit objects and anchors atomically before modifying any line."""
    if not isinstance(raw_edits, list) or not raw_edits:
        raise HashlineError("`edits` must be a non-empty list of edit objects")
    if len(raw_edits) > MAX_EDITS_PER_CALL:
        raise HashlineError(f"too many edits in one call ({len(raw_edits)} > {MAX_EDITS_PER_CALL})")
    total = len(lines)
    parsed: list[dict[str, Any]] = []
    mismatches: list[tuple[int, str, str]] = []

    source = None

    def verify(line_no: int, expected_hash: str) -> None:
        if line_no > total:
            mismatches.append((line_no, expected_hash, "<out of range>"))
            return
        actual = line_hash(lines[line_no - 1])
        if actual != expected_hash:
            mismatches.append((line_no, expected_hash, actual))

    for idx, entry in enumerate(raw_edits):
        if not isinstance(entry, dict):
            raise HashlineError(f"edits[{idx}] must be an object")
        op = str(entry.get("op") or "replace").strip().lower()
        if op not in SUPPORTED_OPS:
            raise HashlineError(f"edits[{idx}].op must be one of {', '.join(SUPPORTED_OPS)}, got {op!r}")
        if "old" in entry and op not in ("replace", "delete"):
            raise HashlineError(f"edits[{idx}]: old requires replace or delete")
        if op in ("replace", "delete"):
            if "old" in entry:
                if any(entry.get(k) is not None for k in ("start", "end", "anchor")):
                    raise HashlineError(f"edits[{idx}]: use old for replace/delete without anchors")
                old = entry["old"]
                if not isinstance(old, str) or not old.strip():
                    raise HashlineError(f"edits[{idx}]: old must contain nonblank lines")
                if "\x00" in old:
                    raise HashlineError(
                        f"edits[{idx}]: old contains a null byte; binary files cannot be edited with file_edit"
                    )
                # Delimit both ends, including the first and last lines. Detect overlapping matches too.
                if source is None:
                    source = "\n" + "\n".join(lines) + "\n"
                block = old.replace("\r\n", "\n").removesuffix("\n")
                needle = "\n" + block + "\n"
                pos = source.find(needle)
                if pos < 0 or source.find(needle, pos + 1) >= 0:
                    raise HashlineError(f"edits[{idx}]: old must match exactly once. Read for current line:hash anchors.")
                s_line = source.count("\n", 0, pos) + 1
                e_line = s_line + block.count("\n")
            else:
                s_raw = entry.get("start") if entry.get("start") is not None else entry.get("anchor")
                s_line, s_hash = parse_anchor(s_raw, f"edits[{idx}].start")
                if entry.get("end") is not None:
                    e_line, e_hash = parse_anchor(entry.get("end"), f"edits[{idx}].end")
                else:
                    e_line, e_hash = s_line, s_hash
                if e_line < s_line:
                    raise HashlineError(f"edits[{idx}]: end line ({e_line}) < start line ({s_line})")
                verify(s_line, s_hash)
                if e_line != s_line or e_hash != s_hash:
                    verify(e_line, e_hash)
            if op == "delete":
                new_lines: list[str] = []
            else:
                if "content" not in entry or not isinstance(entry.get("content"), str):
                    raise HashlineError(f"edits[{idx}]: `replace` requires string `content`")
                if "\x00" in entry["content"]:
                    raise HashlineError(
                        f"edits[{idx}]: content contains a null byte; binary files cannot be edited with file_edit"
                    )
                new_lines = _split_content_lines(entry["content"], anchored="old" not in entry)
            parsed.append({
                "idx": idx, "op": op, "start": s_line, "end": e_line,
                "new_lines": new_lines, "sort_key": (s_line, 1, idx),
            })
        else:
            a_raw = entry.get("anchor") if entry.get("anchor") is not None else entry.get("start")
            a_line, a_hash = parse_anchor(a_raw, f"edits[{idx}].anchor")
            verify(a_line, a_hash)
            if "content" not in entry or not isinstance(entry.get("content"), str):
                raise HashlineError(f"edits[{idx}]: `{op}` requires string `content`")
            if "\x00" in entry["content"]:
                raise HashlineError(
                    f"edits[{idx}]: content contains a null byte; binary files cannot be edited with file_edit"
                )
            new_lines = _split_content_lines(entry["content"])
            if not new_lines:
                raise HashlineError(f"edits[{idx}]: `{op}` requires non-empty `content`")
            # Insert order at same line: insert_before (0) < replace/delete (1) < insert_after (2).
            order = 0 if op == "insert_before" else 2
            parsed.append({
                "idx": idx, "op": op, "start": a_line, "end": a_line,
                "new_lines": new_lines, "sort_key": (a_line, order, idx),
            })

    if mismatches:
        # Build concise fresh context around each mismatched line (with nearby relocation hints for shifted lines).
        header_lines = [f"hash mismatch on {len(mismatches)} anchor(s) — no changes were written (file has {total} lines):"]
        raw_windows: list[tuple[int, int]] = []
        for line_no, expected, actual in mismatches:
            if actual == "<out of range>":
                header_lines.append(f"  - line {line_no}:{expected} is out of range (file has {total} lines)")
                lo, hi = max(1, total - 3), total
            else:
                hint = ""
                lo, hi = max(1, line_no - 3), min(total, line_no + 3)
                scan_lo = max(1, line_no - _RELOCATE_RADIUS)
                scan_hi = min(total, line_no + _RELOCATE_RADIUS)
                nearby = [
                    n for n in range(scan_lo, scan_hi + 1)
                    if n != line_no and line_hash(lines[n - 1]) == expected
                ]
                if 1 <= len(nearby) <= 3:
                    nearest = min(nearby, key=lambda n: abs(n - line_no))
                    locs = ", ".join(f"{n}:{expected}" for n in sorted(nearby))
                    hint = f" (hint: hash `{expected}` now at line {locs})"
                    lo = min(lo, max(1, nearest - 2))
                    hi = max(hi, min(total, nearest + 2))
                header_lines.append(f"  - line {line_no}: expected hash `{expected}`, actual `{actual}`{hint}")
            if total > 0:
                raw_windows.append((lo, hi))
        shown_windows: list[tuple[int, int]] = []
        for lo, hi in sorted(raw_windows):
            if shown_windows and lo <= shown_windows[-1][1] + 1:
                shown_windows[-1] = (shown_windows[-1][0], max(shown_windows[-1][1], hi))
            else:
                shown_windows.append((lo, hi))
        if shown_windows:
            header_text = "\n".join(header_lines)
            budget = max(512, min(MAX_MISMATCH_CONTEXT_CHARS, MAX_READ_OUTPUT_CHARS - len(header_text) - 256))
            window_text = _format_mismatch_windows(lines, shown_windows, max_chars=budget)
            if window_text:
                header_lines.append("\nCurrent lines:")
                header_lines.append(window_text)
        msg = "\n".join(header_lines).rstrip("-\n")
        if len(msg) > MAX_READ_OUTPUT_CHARS:
            msg = (
                msg[:MAX_READ_OUTPUT_CHARS - 80].rstrip()
                + "\n…[mismatch details truncated; read file for fresh anchors]…"
            )
        raise HashlineError(msg)

    # Reject overlapping line-mutating ranges (`replace` / `delete`).
    spans = sorted(
        [(e["start"], e["end"], e["idx"]) for e in parsed if e["op"] in ("replace", "delete")],
        key=lambda t: (t[0], t[1]),
    )
    for (s1, e1, i1), (s2, e2, i2) in zip(spans, spans[1:]):
        if s2 <= e1:
            raise HashlineError(
                f"overlapping edits: edits[{i1}] ({s1}..{e1}) overlaps edits[{i2}] ({s2}..{e2}); "
                "combine them into one edit"
            )
    # Reject inserts anchored inside a replaced/deleted span.
    for e in parsed:
        if e["op"] in ("insert_before", "insert_after"):
            line_no = e["start"]
            for s1, e1, i1 in spans:
                if s1 <= line_no <= e1:
                    raise HashlineError(
                        f"edits[{e['idx']}] ({e['op']} line {line_no}) conflicts with edits[{i1}] ({s1}..{e1})"
                    )
    return parsed


def _apply_edits_core(
    lines: list[str],
    raw_edits: Any,
    line_eols: list[str] | None = None,
    default_eol: str = "\n",
) -> tuple[list[str], list[str], list[tuple[int, int]]]:
    """Validate and apply *raw_edits* atomically to *lines*, preserving untouched per-line EOLs."""
    parsed = _normalize_edits(lines, raw_edits)
    out = list(lines)
    eols = list(line_eols) if line_eols is not None else [default_eol] * len(lines)
    # Track shift per edit in forward order to report accurate 1-based updated anchor windows.
    forward = sorted(parsed, key=lambda e: e["sort_key"])
    changed_ranges: list[tuple[int, int]] = []
    delta = 0
    for e in forward:
        op = e["op"]
        new_lines = e["new_lines"]
        if op in ("replace", "delete"):
            old_count = e["end"] - e["start"] + 1
            new_start = e["start"] + delta
            new_end = new_start + max(0, len(new_lines) - 1)
            changed_ranges.append((max(1, new_start - 2), new_end + 2))
            delta += len(new_lines) - old_count
        elif op == "insert_before":
            new_start = e["start"] + delta
            new_end = new_start + len(new_lines) - 1
            changed_ranges.append((max(1, new_start - 2), new_end + 2))
            delta += len(new_lines)
        else:  # insert_after
            new_start = e["start"] + delta + 1
            new_end = new_start + len(new_lines) - 1
            changed_ranges.append((max(1, new_start - 2), new_end + 2))
            delta += len(new_lines)

    # Apply in reverse order so earlier indices stay valid.
    for e in reversed(forward):
        op = e["op"]
        new_lines = e["new_lines"]
        if op in ("replace", "delete"):
            s_idx = e["start"] - 1
            e_idx = e["end"]
            old_eols = eols[s_idx:e_idx]
            at_eof = e_idx == len(eols)
            out[s_idx:e_idx] = new_lines
            if not new_lines:
                eols[s_idx:e_idx] = []
                if at_eof and old_eols and old_eols[-1] == "" and eols:
                    eols[-1] = ""
            else:
                local_eol = next((x for x in old_eols if x), default_eol)
                new_eols: list[str] = []
                last_idx = len(new_lines) - 1
                for i in range(len(new_lines)):
                    if i == last_idx:
                        new_eols.append(old_eols[-1] if old_eols else default_eol)
                    elif i < len(old_eols) and old_eols[i]:
                        new_eols.append(old_eols[i])
                    else:
                        new_eols.append(local_eol)
                eols[s_idx:e_idx] = new_eols
        elif op == "insert_before":
            s_idx = e["start"] - 1
            ins_eol = (eols[s_idx] if s_idx < len(eols) and eols[s_idx] else default_eol)
            out[s_idx:s_idx] = new_lines
            eols[s_idx:s_idx] = [ins_eol] * len(new_lines)
        else:  # insert_after
            anchor_idx = e["start"] - 1
            out[e["start"]:e["start"]] = new_lines
            if anchor_idx < len(eols) and eols[anchor_idx] == "":
                eols[anchor_idx] = default_eol
                new_eols = [default_eol] * (len(new_lines) - 1) + [""]
            else:
                ins_eol = (eols[anchor_idx] if anchor_idx < len(eols) and eols[anchor_idx] else default_eol)
                new_eols = [ins_eol] * len(new_lines)
            eols[e["start"]:e["start"]] = new_eols

    # Clamp & merge changed ranges against final line count.
    final_n = len(out)
    merged: list[tuple[int, int]] = []
    if final_n > 0:
        for lo, hi in sorted(changed_ranges):
            lo_c = max(1, min(lo, final_n))
            hi_c = max(lo_c, min(hi, final_n))
            if merged and lo_c <= merged[-1][1] + 1:
                merged[-1] = (merged[-1][0], max(merged[-1][1], hi_c))
            else:
                merged.append((lo_c, hi_c))
    return out, eols, merged


def apply_edits(lines: list[str], raw_edits: Any) -> tuple[list[str], list[tuple[int, int]]]:
    """Validate and apply *raw_edits* atomically to *lines*.

    Returns `(new_lines, changed_ranges)` where each `(lo, hi)` is a 1-based inclusive range in *new_lines*.
    """
    out, _eols, merged = _apply_edits_core(lines, raw_edits)
    return out, merged


_TARGET_LOCKS = tuple(threading.Lock() for _ in range(64))


@contextlib.contextmanager
def _target_edit_lock(target: Path) -> Iterator[None]:
    """Serialize concurrent edits to *target* across threads and processes without creating files in workdir."""
    key = _norm_path_str(target)
    stripe = hashlib.sha256(key.encode("utf-8", "surrogateescape")).digest()[0] & 63
    uid_part = f"-{os.getuid()}" if hasattr(os, "getuid") else ""
    lock_path = Path(tempfile.gettempdir()) / f"umivo-file-edit{uid_part}" / f"stripe-{stripe:02d}.lock"
    with _TARGET_LOCKS[stripe]:
        with contextlib.ExitStack() as stack:
            try:
                stack.enter_context(_osutil.file_lock(lock_path, exclusive=True, blocking=True, dir_mode=0o700))
            except OSError:
                # Fall back to in-process lock if temp dir is unavailable in a restrictive sandbox.
                pass
            yield


def _write_preserving_mode(path: Path, data: bytes) -> None:
    mode: int | None = None
    if not _osutil.IS_WINDOWS:
        try:
            mode = stat.S_IMODE(path.stat().st_mode)
        except OSError:
            mode = None
    _osutil.atomic_write_bytes(path, data, mode=mode)


def _norm_path_str(p: Path) -> str:
    try:
        resolved = p.resolve()
    except OSError:
        resolved = p
    return os.path.normcase(str(resolved))


def _path_in_any(target: Path, roots: Any) -> bool:
    """Case-aware path containment check (handles macOS/Windows case-insensitive filesystems)."""
    if not roots:
        return False
    t_str = _norm_path_str(target)
    sep = os.sep
    for root in roots:
        if not root:
            continue
        r_str = _norm_path_str(Path(root))
        if t_str == r_str:
            return True
        prefix = r_str if r_str.endswith(sep) else r_str + sep
        if t_str.startswith(prefix):
            return True
    return False


def _git_protected_paths(workdir: Path) -> list[Path]:
    """Protected Git metadata/hooks inside the repository containing *workdir* (mirrors sandbox/policy.py)."""
    out: list[Path] = []
    try:
        ws = workdir.resolve()
    except OSError:
        ws = workdir
    repo_root: Path | None = None
    for base in (ws, *ws.parents):
        dotgit = base / ".git"
        if dotgit.is_dir():
            repo_root = base
            for rel in _GIT_PROTECTED_RELS:
                out.append((dotgit / rel).resolve())
            break
        if dotgit.is_file():
            repo_root = base
            out.append(dotgit.resolve())
            try:
                first = dotgit.read_text(encoding="utf-8", errors="replace").splitlines()[0]
            except (OSError, IndexError):
                first = ""
            if first.startswith("gitdir:"):
                raw_dir = Path(first.split(":", 1)[1].strip())
                gdir = (raw_dir if raw_dir.is_absolute() else base / raw_dir).resolve()
                for rel in _GIT_PROTECTED_RELS:
                    out.append((gdir / rel).resolve())
            break
    for gm_base in (repo_root, ws):
        if gm_base is not None:
            gitmodules = gm_base / ".gitmodules"
            if repo_root is not None or gitmodules.exists():
                resolved_gm = gitmodules.resolve()
                if resolved_gm not in out:
                    out.append(resolved_gm)
    return out


def _enforce_sandbox(
    cfg: dict[str, Any],
    action: str,
    target: Path,
    display: str,
    workdir: Path,
    sandbox_policy: Any = None,
) -> None:
    """Enforce sandbox mode (`read-only`), `protect_git`, `readonly_paths`, and `denied_read_paths`
    for direct Python-side `file_edit` calls so they cannot bypass OS-level bash sandboxing."""
    is_write = action in ("edit", "write")

    # 1. Active OS SandboxPolicy (authoritative when attached by sandbox.attach()).
    if sandbox_policy is not None and str(getattr(sandbox_policy, "mode", "off")) != "off":
        p_mode = str(getattr(sandbox_policy, "mode", "workspace")).strip().lower()
        denied_reads = getattr(sandbox_policy, "denied_read_paths", ()) or ()
        writable = getattr(sandbox_policy, "writable_paths", ()) or ()
        readonly = getattr(sandbox_policy, "readonly_paths", ()) or ()
        if _path_in_any(target, denied_reads):
            raise HashlineError(f"Sandbox: accessing `{display}` is blocked by sandbox denied_read_paths.")
        if is_write:
            if p_mode == "read-only" and not _path_in_any(target, writable):
                raise HashlineError(
                    "Sandbox (read-only): `file_edit` edit/write is blocked while sandbox mode is 'read-only'; "
                    "use `read` to inspect files."
                )
            if _path_in_any(target, readonly):
                raise HashlineError(
                    f"Sandbox: `{display}` is protected / read-only and cannot be modified by file_edit."
                )
            if p_mode == "workspace" and writable and not _path_in_any(target, writable):
                raise HashlineError(f"Sandbox: `{display}` is outside sandbox writable_paths.")

    # 2. Raw cfg['sandbox'] + default protect_git guard (covers headless/standalone Agent and turbo mode).
    raw_sbx = cfg.get("sandbox")
    if raw_sbx is False:
        sbx_mode = "off"
        protect_git = False
        cfg_writable: tuple[Path, ...] = ()
        cfg_denied: tuple[Path, ...] = ()
    elif raw_sbx is None or raw_sbx is True:
        sbx_mode = "workspace"
        protect_git = True
        cfg_writable = ()
        cfg_denied = ()
    elif isinstance(raw_sbx, str):
        sbx_mode = raw_sbx.strip().lower()
        protect_git = sbx_mode != "off"
        cfg_writable = ()
        cfg_denied = ()
    elif isinstance(raw_sbx, dict):
        sbx_mode = str(raw_sbx.get("mode", "workspace")).strip().lower()
        protect_git = sbx_mode != "off" and raw_sbx.get("protect_git", True) is not False
        raw_w = raw_sbx.get("writable_paths") or ()
        raw_d = raw_sbx.get("denied_read_paths") or ()
        ws = workdir.resolve()
        cfg_writable = tuple(
            (Path(os.path.expanduser(str(p))) if Path(os.path.expanduser(str(p))).is_absolute()
             else ws / os.path.expanduser(str(p))).resolve()
            for p in raw_w if isinstance(p, str) and p.strip()
        )
        cfg_denied = tuple(
            (Path(os.path.expanduser(str(p))) if Path(os.path.expanduser(str(p))).is_absolute()
             else ws / os.path.expanduser(str(p))).resolve()
            for p in raw_d if isinstance(p, str) and p.strip()
        )
    else:
        sbx_mode = "workspace"
        protect_git = True
        cfg_writable = ()
        cfg_denied = ()

    if cfg_denied and _path_in_any(target, cfg_denied):
        raise HashlineError(f"Sandbox: accessing `{display}` is blocked by sandbox denied_read_paths.")
    if is_write:
        if sbx_mode == "read-only" and not _path_in_any(target, cfg_writable):
            raise HashlineError(
                "Sandbox (read-only): `file_edit` edit/write is blocked while sandbox mode is 'read-only'; "
                "use `read` to inspect files."
            )
        if protect_git and _path_in_any(target, _git_protected_paths(workdir)):
            raise HashlineError(
                f"Sandbox (protect_git): refusing to modify protected Git file `{display}`."
            )


def execute(
    cfg: dict[str, Any],
    args: dict[str, Any],
    *,
    confine_to_workdir: bool = False,
    sandbox_policy: Any = None,
    allow_images: bool = False,
) -> dict[str, Any]:
    """Execute one `file_edit` call (`read`, `edit`, or `write`). Raises `HashlineError` on validation/IO errors."""
    t0 = time.monotonic()
    action = str(args.get("action") or "").strip().lower()
    if action not in SUPPORTED_ACTIONS:
        raise HashlineError(f"unsupported action {action!r}; use one of {', '.join(SUPPORTED_ACTIONS)}")
    if cfg.get("plan_mode") is True and action in ("edit", "write"):
        raise HashlineError(
            "Plan Mode (read-only): `file_edit` edit/write is blocked while Plan Mode is active; "
            "use `read` to inspect files and finish your plan first."
        )
    workdir = Path(str(cfg.get("workdir") or _osutil.default_workdir()))
    target, display = resolve_target_path(str(args.get("path") or ""), workdir, confine_to_workdir=confine_to_workdir)
    _enforce_sandbox(cfg, action, target, display, workdir, sandbox_policy=sandbox_policy)

    if action == "read":
        # Only the agent has an image channel. Resolve and authorize exactly as for a text read.
        if allow_images and _browser_tool._is_raster_image_path(target):
            if not target.is_file():
                raise HashlineError(f"image is not a regular file: {display}")
            return {"action": action, "path": str(target), "rel_path": display, "image": True,
                    "text": f"Image: {display}", "duration_s": round(time.monotonic() - t0, 3)}
        lines, _line_eols, _eol, _bom, _raw = _read_text_file(target)
        total = len(lines)
        raw_start = args.get("start_line")
        raw_end = args.get("end_line")
        if raw_start is not None and (isinstance(raw_start, bool) or not isinstance(raw_start, int) or raw_start < 1):
            raise HashlineError("start_line must be an integer >= 1")
        if raw_end is not None and (isinstance(raw_end, bool) or not isinstance(raw_end, int) or raw_end < 1):
            raise HashlineError("end_line must be an integer >= 1")
        start_line = raw_start if raw_start is not None else 1
        end_line = raw_end if raw_end is not None else (start_line + DEFAULT_READ_LINES - 1)
        if end_line < start_line:
            raise HashlineError(f"end_line ({end_line}) must be >= start_line ({start_line})")
        if end_line - start_line + 1 > MAX_READ_LINES:
            end_line = start_line + MAX_READ_LINES - 1
        clamped_end = min(total, end_line)
        if total > 0 and start_line <= total:
            body, actual_end, truncated = _format_bounded_window(lines, start_line, clamped_end)
            shown_lines = max(0, actual_end - start_line + 1)
            more = (
                f" (more lines remain: pass start_line={actual_end + 1})"
                if actual_end < total else ""
            )
            header = f"{display} (lines {start_line}-{actual_end} of {total}){more}"
        elif total == 0:
            body, shown_lines, truncated = "(empty file)", 0, False
            header = f"{display} (0 lines)"
        else:
            body = f"(start_line {start_line} exceeds file length {total})"
            shown_lines, truncated = 0, False
            header = f"{display} (lines {total}-{clamped_end} of {total})"
        return {
            "action": "read",
            "path": str(target),
            "rel_path": display,
            "total_lines": total,
            "shown_lines": shown_lines,
            "truncated": truncated,
            "duration_s": round(time.monotonic() - t0, 3),
            "text": f"{header}\n{body}",
        }

    if action == "write":
        content = args.get("content")
        if not isinstance(content, str):
            raise HashlineError("`write` requires string `content`")
        if "\x00" in content:
            raise HashlineError("content contains a null byte; binary files cannot be written with file_edit")
        raw_bytes = content.encode("utf-8")
        if len(raw_bytes) > MAX_FILE_BYTES:
            raise HashlineError(f"content is too large ({len(raw_bytes):,} bytes > {MAX_FILE_BYTES:,} byte limit)")
        existed = False
        before_sha = ""
        before_bytes: bytes | None = None
        try:
            st = target.stat()
            existed = True
        except FileNotFoundError:
            st = None
        except OSError as exc:
            raise HashlineError(f"cannot stat {display}: {exc.strerror or exc}") from None
        if st is not None:
            if stat.S_ISDIR(st.st_mode):
                raise HashlineError(f"path is a directory, not a file: {display}")
            if not stat.S_ISREG(st.st_mode):
                raise HashlineError(f"path is not a regular file: {display}")
            try:
                if st.st_size <= MAX_FILE_BYTES:
                    before_bytes = _read_regular_bytes(target)
                    before_sha = _short_sha(before_bytes)
            except (OSError, HashlineError):
                before_bytes = None
                before_sha = ""
        after_sha = _short_sha(raw_bytes)
        no_op = bool(existed and before_sha and before_sha == after_sha)
        if not no_op:
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                _write_preserving_mode(target, raw_bytes)
            except OSError as exc:
                raise HashlineError(f"cannot write {display}: {exc.strerror or exc}") from None
        # The call already includes the full text. Match _read_text_file's BOM/newline semantics.
        text = content.removeprefix("\ufeff")
        new_lines = text.replace("\r\n", "\n").split("\n") if text else []
        if new_lines and text.endswith("\n"):
            new_lines.pop()
        line_count = len(new_lines)
        if no_op:
            added, removed = 0, 0
        elif not existed or before_bytes is None or b"\x00" in before_bytes:
            added, removed = line_count, 0
        else:
            try:
                old_text = before_bytes.decode("utf-8").removeprefix("\ufeff")
                old_lines = old_text.replace("\r\n", "\n").split("\n") if old_text else []
                if old_lines and old_text.endswith("\n"):
                    old_lines.pop()
                diff_lines = list(difflib.unified_diff(
                    old_lines, new_lines, fromfile=f"a/{display}", tofile=f"b/{display}", lineterm="", n=0,
                ))
                hunk_lines = [ln for ln in diff_lines[2:] if ln.startswith(("+", "-"))]
                removed = sum(1 for ln in hunk_lines if ln.startswith("-"))
                added = len(hunk_lines) - removed
            except UnicodeDecodeError:
                added, removed = line_count, 0
        verb = "Unchanged" if no_op else ("Overwrote" if existed else "Created")
        return {
            "action": "write",
            "path": str(target),
            "rel_path": display,
            "total_lines": line_count,
            "added": added,
            "removed": removed,
            "before_sha": before_sha,
            "after_sha": after_sha,
            "diff_sha": "" if no_op else after_sha,
            "no_op": no_op,
            "duration_s": round(time.monotonic() - t0, 3),
            "text": f"{verb} {display} ({line_count} lines, {len(raw_bytes):,} bytes)",
        }

    # action == "edit"
    old_lines, old_eols, default_eol, has_bom, before_bytes = _read_text_file(target)
    new_lines, new_eols, changed_ranges = _apply_edits_core(old_lines, args.get("edits"), old_eols, default_eol)
    raw_out = _render_exact_bytes(new_lines, new_eols, has_bom)
    if b"\x00" in raw_out:
        raise HashlineError("resulting file contains a null byte; binary files cannot be edited with file_edit")
    if len(raw_out) > MAX_FILE_BYTES:
        raise HashlineError(f"resulting file exceeds {MAX_FILE_BYTES:,} byte limit")
    before_sha = _short_sha(before_bytes)
    after_sha = _short_sha(raw_out)
    no_op = raw_out == before_bytes
    if not no_op:
        with _target_edit_lock(target):
            try:
                current_bytes = _read_regular_bytes(target)
            except HashlineError as exc:
                raise HashlineError(
                    f"file changed on disk during edit — no changes were written: {display} ({exc})"
                ) from None
            if current_bytes != before_bytes:
                raise HashlineError(
                    f"file changed on disk during edit — no changes were written: {display}; "
                    "read again for fresh anchors"
                )
            try:
                _write_preserving_mode(target, raw_out)
            except OSError as exc:
                raise HashlineError(f"cannot write {display}: {exc.strerror or exc}") from None

    diff_lines = list(difflib.unified_diff(
        old_lines, new_lines, fromfile=f"a/{display}", tofile=f"b/{display}", lineterm="", n=2,
    ))
    # Skip exactly the two diff headers. Lines of code can themselves start with ++ or --.
    hunk_lines = [ln for ln in diff_lines[2:] if ln.startswith(("+", "-"))]
    removed_lines = [ln for ln in hunk_lines if ln.startswith("-")]
    removed = len(removed_lines)
    added = len(hunk_lines) - removed
    diff_sha = _short_sha("\n".join(hunk_lines).encode("utf-8", "replace")) if hunk_lines else ""

    # Provide updated `line:hash|` anchors around every changed region for follow-up edits.
    anchor_blocks: list[str] = []
    emitted = 0
    for lo, hi in changed_ranges:
        if emitted >= MAX_UPDATED_CONTEXT_LINES:
            break
        cap_hi = min(hi, lo + (MAX_UPDATED_CONTEXT_LINES - emitted) - 1)
        block = format_window(new_lines, lo, cap_hi)
        if block:
            anchor_blocks.append(block)
            emitted += cap_hi - lo + 1
    anchors_text = ("\n\nUpdated anchors:\n" + "\n---\n".join(anchor_blocks)) if anchor_blocks else ""
    summary = f"Edited {display} (+{added}/-{removed} lines, total {len(new_lines)} lines)"
    # The fresh anchors already show the new text. Show deleted text just once, even for long lines.
    if not hunk_lines:
        body = f"{summary} (no net diff)"
    else:
        removed_text = "\n".join(removed_lines)
        # Prioritize reusable anchors over old text. Never present a clipped line as a valid anchor.
        if len(removed_text) > MAX_DIFF_CHARS // 3:
            removed_text = "[deleted text omitted]"
        changes = (removed_text + anchors_text).lstrip()
        if len(changes) > MAX_DIFF_CHARS or emitted < sum(hi - lo + 1 for lo, hi in changed_ranges):
            if len(changes) > MAX_DIFF_CHARS:
                changes = changes[:MAX_DIFF_CHARS].rpartition("\n")[0]
            changes += "\n…[more changes omitted, read for fresh anchors]…"
        body = f"{summary}\n{changes}"
    return {
        "action": "edit",
        "path": str(target),
        "rel_path": display,
        "total_lines": len(new_lines),
        "added": added,
        "removed": removed,
        "edits": len(args.get("edits") or []),
        "before_sha": before_sha,
        "after_sha": after_sha,
        "diff_sha": diff_sha,
        "no_op": no_op,
        "duration_s": round(time.monotonic() - t0, 3),
        "text": body,
    }


def main(argv: list[str] | None = None) -> int:
    """Minimal standalone CLI helper: `python -m umivo.runtime.hashline <read|edit|write> <path> [json]`."""
    args_list = list(sys.argv[1:] if argv is None else argv)
    if len(args_list) < 2 or args_list[0] not in SUPPORTED_ACTIONS:
        print("Usage: python -m umivo.runtime.hashline <read|edit|write> <path> [json_or_-]", file=sys.stderr)
        return 2
    action, path_str = args_list[0], args_list[1]
    extra: dict[str, Any] = {}
    if len(args_list) >= 3:
        raw = sys.stdin.read() if args_list[2] == "-" else args_list[2]
        try:
            loaded = json.loads(raw or "{}")
            if not isinstance(loaded, dict):
                raise ValueError("expected JSON object")
            extra = loaded
        except ValueError as exc:
            print(f"hashline: invalid JSON arguments ({exc})", file=sys.stderr)
            return 2
    try:
        info = execute({"workdir": os.getcwd()}, {"action": action, "path": path_str, **extra})
    except HashlineError as exc:
        print(f"file_edit: {exc}", file=sys.stderr)
        return 1
    print(info["text"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
