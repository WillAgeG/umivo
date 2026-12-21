"""Deterministic, zero-token post-edit syntax diagnostics for Umivo (stdlib only, Python 3.9+).

Runs immediately after `file_edit(edit/write)` on supported source/config extensions so syntax mistakes
surface inside the same tool result (<50 ms, $0 LLM cost) rather than turns later.

Safety invariants:
1. Strictly parse-only — NEVER executes user or repository code.
2. In-process stdlib parsers (`.py`/`.pyi`, `.json`, `.toml`, `.xml`/`.svg`) always work locally, in cloud
   sandboxes, and in minimal containers.
3. Optional external parse-only CLIs (`node --check` for `.js`/`.mjs`/`.cjs`, `bash -n` for `.sh`/`.bash`)
   run ONLY when `allow_subprocess=True` (disabled in cloud multi-tenant `bash_runner` sandboxes so host
   processes never touch sandboxed user files outside the tenant UID boundary), with a strict 1.5s timeout.
4. Returns `None` on valid files or unsupported extensions (zero extra tokens on clean edits).
"""
from __future__ import annotations

import ast
import json
import os
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

try:
    import tomllib as _tomllib  # Python 3.11+
except ImportError:
    _tomllib = None  # type: ignore[assignment]

try:
    from . import osutil as _osutil, shellenv as _shellenv
except ImportError:  # container mode
    import osutil as _osutil  # type: ignore[no-redef]
    import shellenv as _shellenv  # type: ignore[no-redef]

MAX_DIAGNOSTIC_BYTES = 2 * 1024 * 1024
SUBPROCESS_TIMEOUT_S = 1.5
MAX_DIAGNOSTIC_CHARS = 600

_PY_EXTS = frozenset({".py", ".pyi"})
_JSON_EXTS = frozenset({".json", ".jsonc"})
_JSONC_DIRS = frozenset({".vscode", ".devcontainer", ".zed"})
_JSONC_NAMES = frozenset({"tsconfig.json", "jsconfig.json", "devcontainer.json", "biome.json", "deno.json", "turbo.json"})
_TOML_EXTS = frozenset({".toml"})
_XML_EXTS = frozenset({".xml", ".svg"})
_JS_EXTS = frozenset({".js", ".mjs", ".cjs"})
_SH_EXTS = frozenset({".sh", ".bash"})


def _trim(msg: str) -> str:
    cleaned = msg.strip()
    if len(cleaned) > MAX_DIAGNOSTIC_CHARS:
        return cleaned[:MAX_DIAGNOSTIC_CHARS].rstrip() + "…"
    return cleaned


def _check_python(display: str, text: str) -> str | None:
    try:
        ast.parse(text, filename=display)
        return None
    except SyntaxError as exc:
        loc = f"{display}:{exc.lineno}" if exc.lineno else display
        if exc.lineno and exc.offset:
            loc = f"{loc}:{exc.offset}"
        detail = exc.msg or "invalid syntax"
        src = (exc.text or "").strip()
        extra = f" | {src[:120]}" if src else ""
        return _trim(f"{loc} — {type(exc).__name__}: {detail}{extra}")
    except ValueError as exc:
        return _trim(f"{display} — {type(exc).__name__}: {exc}")


def _is_known_jsonc_path(path: Path) -> bool:
    name = path.name.lower()
    if path.suffix.lower() == ".jsonc" or name in _JSONC_NAMES or name.startswith(("tsconfig.", "jsconfig.")):
        return True
    return any(part.lower() in _JSONC_DIRS for part in path.parts[:-1])


def _strip_jsonc(text: str) -> tuple[str, bool]:
    """Strip JSONC `//` / `/* */` comments and trailing commas while preserving line/column offsets."""
    buf = list(text)
    i = 0
    last = ""
    comma = None
    has_comments = False
    while i < len(text):
        ch = text[i]
        if ch in " \t\r\n":
            i += 1
            continue
        if text.startswith(("//", "/*"), i):
            end = i + 2
            if text[i + 1] == "/":
                while end < len(text) and text[end] not in "\r\n":
                    end += 1
            else:
                end = text.find("*/", end)
                if end < 0:
                    break  # Keep invalid input for json.loads.
                end += 2
            has_comments = True
            while i < end:
                if text[i] not in "\r\n":
                    buf[i] = " "
                i += 1
            continue
        if ch in "]}" and comma is not None:
            buf[comma] = " "
        # A comma needs a preceding value. Do not accept [,] or {,}.
        comma = i if ch == "," and last and last not in "[{,:" else None
        last = ch
        i += 1
        if ch == '"':
            while i < len(text) and text[i] != '"':
                i += 2 if text[i] == "\\" else 1
            i += 1
    return "".join(buf), has_comments


def _check_json(path: Path, display: str, text: str) -> str | None:
    try:
        json.loads(text)
        return None
    except json.JSONDecodeError as exc:
        known_jsonc = _is_known_jsonc_path(path)
        stripped, has_comments = _strip_jsonc(text)
        if known_jsonc or has_comments:
            try:
                json.loads(stripped)
                return None
            except json.JSONDecodeError as jsonc_exc:
                return _trim(f"{display}:{jsonc_exc.lineno}:{jsonc_exc.colno} — JSONDecodeError: {jsonc_exc.msg}")
        return _trim(f"{display}:{exc.lineno}:{exc.colno} — JSONDecodeError: {exc.msg}")


def _check_toml(display: str, text: str) -> str | None:
    if _tomllib is None:
        return None
    try:
        _tomllib.loads(text)
        return None
    except Exception as exc:  # noqa: BLE001 (tomllib.TOMLDecodeError)
        return _trim(f"{display} — TOMLDecodeError: {exc}")


def _check_xml(display: str, text: str) -> str | None:
    try:
        ET.fromstring(text)
        return None
    except ET.ParseError as exc:
        return _trim(f"{display} — XML ParseError: {exc}")


def _run_parse_cli(argv: list[str], display: str, label: str) -> str | None:
    env = _shellenv.clean_bundle_env(dict(os.environ))
    try:
        proc = subprocess.run(
            argv,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=SUBPROCESS_TIMEOUT_S,
            env=env,
            **_osutil.no_console_kwargs(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode == 0:
        return None
    raw = (proc.stderr or proc.stdout or "").strip()
    if not raw:
        return f"{display} — {label} syntax check failed (exit {proc.returncode})"
    # Keep only the first few high-signal lines (skip huge Node stack traces).
    lines = [ln.rstrip() for ln in raw.splitlines() if ln.strip() and not ln.strip().startswith("at ")]
    snippet = " | ".join(lines[:4]) if lines else raw
    return _trim(f"{display} — {label}: {snippet}")


def check_file(
    path: Path,
    *,
    display: str | None = None,
    allow_subprocess: bool = True,
) -> str | None:
    """Return a concise syntax diagnostic string for *path*, or `None` if valid/unsupported."""
    ext = path.suffix.lower()
    if ext not in (_PY_EXTS | _JSON_EXTS | _TOML_EXTS | _XML_EXTS | _JS_EXTS | _SH_EXTS):
        return None
    try:
        st = path.stat()
        if st.st_size <= 0 or st.st_size > MAX_DIAGNOSTIC_BYTES:
            return None
    except OSError:
        return None
    shown = display or path.name

    if ext in (_PY_EXTS | _JSON_EXTS | _TOML_EXTS | _XML_EXTS):
        try:
            text = path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError):
            return None
        if ext in _PY_EXTS:
            return _check_python(shown, text)
        if ext in _JSON_EXTS:
            return _check_json(path, shown, text)
        if ext in _TOML_EXTS:
            return _check_toml(shown, text)
        return _check_xml(shown, text)

    if not allow_subprocess:
        return None
    if ext in _JS_EXTS:
        node = shutil.which("node")
        if node:
            return _run_parse_cli([node, "--check", str(path)], shown, "node --check")
        return None
    if ext in _SH_EXTS and not _osutil.IS_WINDOWS:
        bash = shutil.which("bash")
        if bash:
            return _run_parse_cli([bash, "-n", str(path)], shown, "bash -n")
        return None
    return None
