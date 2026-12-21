"""PACT / RTK-style noisy bash output filter for Umivo (stdlib only, Python 3.9+).

Runs AFTER the untouched verbatim output is written to `log/outputs/tXXX_cY.txt` (PACT disk archive)
and BEFORE the tool result enters `transcript.json`. Because filtering happens once on ingest, the
stored tool result is immutable and never invalidates KV prefix caches (arXiv:2611.22238).

Design invariants:
1. Never alter or rewrite the shell command itself (works identically locally, in cloud sandboxes,
   over SSH remotes, and inside minimal Python-only task containers).
2. Never hide errors, stack traces, compiler diagnostics, assertion diffs, or short outputs.
3. Skip command-specific compression when the command already pipes into a text filter (`grep`,
   `rg`, `jq`, `awk`, `sed`, `head`, `tail`, `wc`, etc.) or produces short output.
4. Always include `full output: <path>` whenever lines are omitted, matching `compaction._FULL_OUTPUT_PATH_RE`.
"""
from __future__ import annotations

import re
import shlex
from collections import Counter
from typing import Any

# ANSI CSI / OSC / 2-byte ESC sequences (only matches real ESC 0x1b control bytes).
_ANSI_OSC_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_ANSI_CSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_ANSI_ESC2_RE = re.compile(r"\x1b[@-Z\\-_]")
_MULTI_BLANK_RE = re.compile(r"\n{4,}")

# Thresholds.
MIN_FILTER_CHARS = 1500
MIN_DEDUP_CHARS = 3500
MIN_FOOTER_SAVED_CHARS = 400
MIN_FOOTER_SAVED_RATIO = 0.15

# Commands that mean the caller already filtered stdout, so skip command-specific compression.
_PIPE_FILTERS = frozenset({
    "grep", "egrep", "fgrep", "rg", "ripgrep", "ag", "ack", "awk", "gawk", "mawk",
    "sed", "gsed", "jq", "yq", "head", "tail", "wc", "cut", "tr", "sort", "uniq",
    "xargs", "python", "python3", "node", "perl", "ruby",
})
_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=.*$")
_WRAPPER_BINS = frozenset({"env", "sudo", "time", "nice", "nohup", "command", "builtin", "exec", "stdbuf", "timeout"})
_WRAPPER_VAL_FLAGS = frozenset({"-u", "--unset", "-C", "--chdir", "-g", "-p", "-n", "-s", "-k", "-i", "-o", "-e"})
_TIMESTAMP_NORM_RE = re.compile(
    r"\b(?:\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?|\d{2}:\d{2}:\d{2}(?:\.\d+)?)\b"
)

# Per-family patterns.
_PYTEST_PASS_RE = re.compile(
    r"^(?:\S+::\S+\s+(?:PASSED|SKIPPED|XFAIL)\b|(?:PASSED|SKIPPED|XFAIL)\s+\S+::\S+|\.{40,}(?:\s*\[\s*\d+%\])?\s*$)"
)
_PYTEST_SECTION_RE = re.compile(r"^={3,}\s*(.+?)\s*={3,}$")

_CARGO_NOISE_RE = re.compile(
    r"^\s*(?:Compiling|Downloading|Downloaded|Updating|Locking|Adding|Fresh|Checking|Packaging|"
    r"Blocking waiting for file lock|Documenting|Scraping)\s+"
)
_CARGO_PASS_RE = re.compile(r"^(?:test\s+\S+\s+\.\.\.\s+(?:ok|ignored)\b|\s*PASS\s+\[\s*[\d.]+s\])")

_JS_PASS_RE = re.compile(
    r"^\s*(?:PASS\s+\S+|(?:✓|✔|√)\s+.+|ok\s+\d+\s+-\s+.+|·\s+.+)"
)
_JS_KEEP_RE = re.compile(
    r"\b(?:FAIL|FAILED|Error|AssertionError|Expected|Received|Test Files|Tests\s+\d|Snapshots|Duration|Time:|Summary)\b"
    r"|[✕✗×]"
)

_PKG_NOISE_RE = re.compile(
    r"^\s*(?:Requirement already satisfied:|Collecting\s+|Downloading\s+|Using cached\s+|"
    r"Building wheel for\s+|Created wheel for\s+|Stored in directory:|"
    r"Get:\d+\s+|Hit:\d+\s+|Ign:\d+\s+|Reading (?:package lists|database|state)|"
    r"Preparing to unpack|Unpacking\s+|Selecting previously unselected|Setting up\s+|"
    r"Processing triggers for|Fetching\s+|Resolving\s+|Resolved \d+ packages|"
    r"Packages:\s*\+|Progress:\s*resolved|Reuse cached|Download(?:ing|ed)\s+\S+|"
    r"npm http fetch|added \d+ packages? in|up to date|audited \d+ packages)"
)
_PKG_KEEP_RE = re.compile(
    r"\b(?:ERROR|ERR!|WARN|WARNING|FATAL|conflict|failed|Successfully installed|"
    r"Installed \d+|Upgraded|Removed|vulnerabilit|Done in)\b",
    re.I,
)

_DOCKER_NOISE_RE = re.compile(
    r"^(?:#\d+\s+(?:CACHED|DONE\s+0\.\d+s|transferring\b|sha256:|resolve image config|load metadata|"
    r"load build definition|load \.dockerignore|FROM\s+)|"
    r"[0-9a-f]{6,12}:\s*(?:Pulling fs layer|Waiting|Downloading|Extracting|Verifying Checksum|"
    r"Download complete|Pull complete|Already exists|Preparing|Pushing|Pushed|Mounted from)\b)"
)
_DOCKER_KEEP_RE = re.compile(r"\b(?:ERROR|failed|fatal|naming to|writing image|exporting to image)\b", re.I)

_GIT_NET_NOISE_RE = re.compile(
    r"^(?:remote:\s*)?(?:Enumerating objects:|Counting objects:|Compressing objects:|"
    r"Writing objects:|Receiving objects:|Resolving deltas:|Unpacking objects:|"
    r"Total \d+\s+\(delta \d+\))"
)

_GO_RUN_RE = re.compile(r"^=== RUN\s+(\S+)")
_GO_PASS_RE = re.compile(r"^\s*--- PASS:\s+(\S+)")


def strip_ansi_and_cr(text: str) -> tuple[str, bool]:
    """Collapse terminal `\\r` progress-bar redraw frames and strip ANSI/OSC escape codes."""
    if "\x1b" not in text and "\r" not in text:
        return text, False
    norm = text.replace("\r\n", "\n")
    changed = norm != text
    if "\r" in norm:
        lines: list[str] = []
        for line in norm.split("\n"):
            if "\r" in line:
                frames = [seg for seg in line.split("\r") if seg.strip()]
                lines.append(frames[-1] if frames else "")
                changed = True
            else:
                lines.append(line)
        norm = "\n".join(lines)
    if "\x1b" in norm:
        cleaned = _ANSI_OSC_RE.sub("", norm)
        cleaned = _ANSI_CSI_RE.sub("", cleaned)
        cleaned = _ANSI_ESC2_RE.sub("", cleaned)
        if cleaned != norm:
            changed = True
            norm = cleaned
    return norm, changed


def _split_top_level(cmd: str, sep: str) -> list[str]:
    """Split *cmd* by *sep* (`&&`, `||`, `;`, `|`) outside quotes and subshells."""
    parts: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    depth = 0
    i = 0
    n = len(cmd)
    slen = len(sep)
    while i < n:
        ch = cmd[i]
        if quote:
            buf.append(ch)
            if ch == "\\" and quote == '"' and i + 1 < n:
                i += 1
                buf.append(cmd[i])
            elif ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            buf.append(ch)
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            buf.append(ch)
            buf.append(cmd[i + 1])
            i += 2
            continue
        if ch in ("(", "{"):
            depth += 1
            buf.append(ch)
            i += 1
            continue
        if ch in (")", "}") and depth > 0:
            depth -= 1
            buf.append(ch)
            i += 1
            continue
        if depth == 0 and cmd[i:i + slen] == sep:
            # Avoid splitting `||` when looking for `|`.
            if sep == "|" and (cmd[i:i + 2] == "||" or (i > 0 and cmd[i - 1] == "|")):
                buf.append(ch)
                i += 1
                continue
            parts.append("".join(buf).strip())
            buf = []
            i += slen
            continue
        buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _command_tokens(segment: str) -> list[str]:
    try:
        tokens = shlex.split(segment)
    except ValueError:
        tokens = segment.split()
    i, n = 0, len(tokens)
    while i < n:
        tok = tokens[i]
        if _ENV_ASSIGN_RE.match(tok):
            i += 1
            continue
        base = tok.rsplit("/", 1)[-1].lower()
        if base in _WRAPPER_BINS:
            i += 1
            while i < n and (tokens[i].startswith("-") or (base == "timeout" and tokens[i].isdigit())):
                flag = tokens[i]
                i += 2 if (flag in _WRAPPER_VAL_FLAGS and i + 1 < n) else 1
            continue
        break
    return tokens[i:]


def detect_command_family(cmd: str) -> str | None:
    """Identify the primary noisy command family, or None when raw output should be left alone."""
    raw = (cmd or "").strip()
    if not raw:
        return None
    # Walk chained segments (`cd dir && pytest ...`) and pick the last substantive command.
    segments: list[str] = []
    for s1 in _split_top_level(raw, ";"):
        for s2 in _split_top_level(s1, "&&"):
            for s3 in _split_top_level(s2, "||"):
                if s3:
                    segments.append(s3)
    if not segments:
        return None
    chosen = segments[-1]
    for seg in reversed(segments):
        toks = _command_tokens(seg)
        if not toks:
            continue
        b = toks[0].rsplit("/", 1)[-1].lower()
        if b in ("cd", "export", "set", "unset", "true", "echo", "printf", "pwd"):
            continue
        chosen = seg
        break

    # If the command pipes into a text filter (grep/rg/jq/head/tail/wc/etc.), respect the agent's filter.
    pipe_stages = _split_top_level(chosen, "|")
    if len(pipe_stages) > 1:
        for stage in pipe_stages[1:]:
            stoks = _command_tokens(stage)
            if stoks and stoks[0].rsplit("/", 1)[-1].lower() in _PIPE_FILTERS:
                return None
    tokens = _command_tokens(pipe_stages[0])
    if not tokens:
        return None

    # Unwrap common runners: `uv run ...`, `poetry run ...`, `npx ...`, `pnpm exec ...`, `python -m ...`.
    i = 0
    while i < len(tokens):
        base = tokens[i].rsplit("/", 1)[-1].lower()
        if base in ("uv", "poetry") and i + 1 < len(tokens) and tokens[i + 1] == "run":
            i += 2
            continue
        if base in ("npx", "bunx"):
            i += 1
            while i < len(tokens) and tokens[i].startswith("-"):
                i += 1
            continue
        if base in ("pnpm", "yarn") and i + 1 < len(tokens) and tokens[i + 1] == "exec":
            i += 2
            continue
        if base.startswith("python") and i + 2 < len(tokens) and tokens[i + 1] == "-m":
            mod = tokens[i + 2].lower()
            if mod in ("pytest", "unittest"):
                return "pytest"
            if mod == "pip":
                sub = tokens[i + 3].lower() if i + 3 < len(tokens) else ""
                return "pkg_install" if sub in ("install", "download", "wheel") else None
            return None
        break

    if i >= len(tokens):
        return None
    bin_name = tokens[i].rsplit("/", 1)[-1].lower()
    sub = next((t.lower() for t in tokens[i + 1:] if not t.startswith("-")), "")
    sub2 = ""
    found_sub = False
    for t in tokens[i + 1:]:
        if t.startswith("-"):
            continue
        if not found_sub:
            found_sub = True
        else:
            sub2 = t.lower()
            break

    if bin_name in ("pytest", "py.test"):
        return "pytest"
    if bin_name == "cargo":
        if sub == "install":
            return "pkg_install"
        if sub in ("test", "nextest", "build", "check", "clippy", "doc", "run", "bench"):
            return "cargo"
        return None
    if bin_name in ("jest", "vitest", "mocha", "ava"):
        return "js_test"
    if bin_name == "playwright" and sub == "test":
        return "js_test"
    if bin_name in ("npm", "pnpm", "yarn", "bun"):
        if sub in ("test", "t") or (sub == "run" and sub2 in ("test", "test:unit", "test:e2e", "vitest", "jest")):
            return "js_test"
        if sub in ("install", "i", "ci", "add", "update", "up"):
            return "pkg_install"
        return None
    if bin_name in ("pip", "pip3", "pipx"):
        return "pkg_install" if sub in ("install", "download", "wheel") else None
    if bin_name == "uv" and sub in ("pip", "sync", "add"):
        return "pkg_install"
    if bin_name in ("poetry", "brew", "apt", "apt-get", "apk", "dnf", "yum") and sub in ("install", "add", "upgrade", "update"):
        return "pkg_install"
    if bin_name in ("docker", "podman"):
        if sub in ("build", "buildx", "pull", "push", "compose"):
            return "docker"
        return None
    if bin_name == "docker-compose":
        return "docker"
    if bin_name == "git":
        if sub in ("push", "pull", "fetch", "clone", "submodule"):
            return "git_net"
        if sub == "status":
            return "git_status"
        return None
    if bin_name == "go" and sub == "test":
        return "go_test"
    return None


def _filter_pytest(text: str, exit_code: int) -> tuple[str, int]:
    lines = text.splitlines()
    out: list[str] = []
    omitted_pass = 0
    omitted_warn = 0
    in_failures = False
    in_warnings = False
    seen_warn_lines = 0

    def flush_pass() -> None:
        nonlocal omitted_pass
        if omitted_pass:
            out.append(f"[pytest: {omitted_pass} passing/skipped test lines omitted]")
            omitted_pass = 0

    for line in lines:
        m = _PYTEST_SECTION_RE.match(line.strip())
        if m:
            flush_pass()
            if in_warnings and omitted_warn:
                out.append(f"[pytest: {omitted_warn} additional warning lines omitted]")
                omitted_warn = 0
            title = m.group(1).lower()
            in_failures = any(k in title for k in ("failure", "error", "short test summary"))
            in_warnings = "warnings summary" in title
            seen_warn_lines = 0
            out.append(line)
            continue
        if in_failures:
            out.append(line)
            continue
        if in_warnings:
            if seen_warn_lines < 6:
                out.append(line)
                seen_warn_lines += 1
            else:
                omitted_warn += 1
            continue
        if _PYTEST_PASS_RE.match(line):
            omitted_pass += 1
            continue
        flush_pass()
        out.append(line)

    flush_pass()
    if omitted_warn:
        out.append(f"[pytest: {omitted_warn} additional warning lines omitted]")
    dropped = max(0, len(lines) - len(out))
    if dropped < 10:
        return text, 0
    return "\n".join(out), dropped


def _filter_cargo(text: str, exit_code: int) -> tuple[str, int]:
    lines = text.splitlines()
    out: list[str] = []
    noise_buf: list[str] = []
    pass_buf: list[str] = []

    def flush_noise() -> None:
        if len(noise_buf) >= 5:
            out.append(f"[cargo: {len(noise_buf)} compile/fetch progress lines omitted]")
        else:
            out.extend(noise_buf)
        noise_buf.clear()

    def flush_pass() -> None:
        if len(pass_buf) > 12:
            out.append(f"[cargo test: {len(pass_buf)} passing tests omitted]")
        else:
            out.extend(pass_buf)
        pass_buf.clear()

    for line in lines:
        if _CARGO_NOISE_RE.match(line):
            flush_pass()
            noise_buf.append(line)
            continue
        if _CARGO_PASS_RE.match(line):
            flush_noise()
            pass_buf.append(line)
            continue
        flush_noise()
        flush_pass()
        out.append(line)
    flush_noise()
    flush_pass()
    dropped = max(0, len(lines) - len(out))
    return ("\n".join(out), dropped) if dropped >= 5 else (text, 0)


def _filter_js_test(text: str, exit_code: int) -> tuple[str, int]:
    lines = text.splitlines()
    out: list[str] = []
    pass_buf: list[str] = []

    def flush_pass() -> None:
        if len(pass_buf) > 12:
            out.append(f"[test: {len(pass_buf)} passing test lines omitted]")
        else:
            out.extend(pass_buf)
        pass_buf.clear()

    for line in lines:
        if _JS_PASS_RE.match(line) and not _JS_KEEP_RE.search(line):
            pass_buf.append(line)
            continue
        flush_pass()
        out.append(line)
    flush_pass()
    dropped = max(0, len(lines) - len(out))
    return ("\n".join(out), dropped) if dropped >= 8 else (text, 0)


def _filter_pkg_install(text: str, exit_code: int) -> tuple[str, int]:
    lines = text.splitlines()
    if len(lines) <= 20:
        return text, 0
    keep_tail_from = max(0, len(lines) - 8)
    out: list[str] = []
    noise_buf: list[str] = []

    def flush_noise() -> None:
        if len(noise_buf) >= 6:
            out.append(f"[install: {len(noise_buf)} package progress lines omitted]")
        else:
            out.extend(noise_buf)
        noise_buf.clear()

    for idx, line in enumerate(lines):
        if idx < keep_tail_from and _PKG_NOISE_RE.match(line) and not _PKG_KEEP_RE.search(line):
            noise_buf.append(line)
            continue
        flush_noise()
        out.append(line)
    flush_noise()
    dropped = max(0, len(lines) - len(out))
    return ("\n".join(out), dropped) if dropped >= 6 else (text, 0)


_DOCKER_STEP_RE = re.compile(r"^(#\d+)\s+")


def _filter_docker(text: str, exit_code: int) -> tuple[str, int]:
    lines = text.splitlines()
    # BuildKit interleaves `#N [stage] ...` with `#N sha256:...`, `#N CACHED`, `#N DONE 0.0s`:
    # identify step IDs that completed strictly from cache (and had no error lines).
    cached_steps: set[str] = set()
    errored_steps: set[str] = set()
    for line in lines:
        m = _DOCKER_STEP_RE.match(line)
        if not m:
            continue
        sid = m.group(1)
        if _DOCKER_KEEP_RE.search(line):
            errored_steps.add(sid)
        elif re.match(r"^#\d+\s+CACHED\b", line):
            cached_steps.add(sid)
    cached_steps -= errored_steps
    drop_cached_steps = cached_steps if len(cached_steps) >= 4 else set()

    out: list[str] = []
    noise_buf: list[str] = []

    def flush_noise() -> None:
        if len(noise_buf) >= 3:
            out.append(f"[docker: {len(noise_buf)} cached/layer transfer lines omitted]")
        else:
            out.extend(noise_buf)
        noise_buf.clear()

    for line in lines:
        m = _DOCKER_STEP_RE.match(line)
        is_cached_step = bool(m and m.group(1) in drop_cached_steps)
        if (is_cached_step or _DOCKER_NOISE_RE.match(line)) and not _DOCKER_KEEP_RE.search(line):
            noise_buf.append(line)
            continue
        flush_noise()
        out.append(line)
    flush_noise()
    dropped = max(0, len(lines) - len(out))
    return ("\n".join(out), dropped) if dropped >= 6 else (text, 0)


def _filter_git_net(text: str, exit_code: int) -> tuple[str, int]:
    lines = text.splitlines()
    out: list[str] = []
    noise_buf: list[str] = []

    def flush_noise() -> None:
        if len(noise_buf) >= 3:
            out.append(f"[git: {len(noise_buf)} object transfer progress lines omitted]")
        else:
            out.extend(noise_buf)
        noise_buf.clear()

    for line in lines:
        if _GIT_NET_NOISE_RE.match(line):
            noise_buf.append(line)
            continue
        flush_noise()
        out.append(line)
    flush_noise()
    dropped = max(0, len(lines) - len(out))
    return ("\n".join(out), dropped) if dropped >= 3 else (text, 0)


def _filter_git_status(text: str, exit_code: int) -> tuple[str, int]:
    lines = text.splitlines()
    if len(lines) <= 50:
        return text, 0
    # Handle porcelain / short (`-s`) and long status by grouping overflow entries by top-level dir.
    head_keep = 35
    overflow = [ln for ln in lines[head_keep:] if ln.strip()]
    if len(overflow) < 15:
        return text, 0
    dirs: Counter[str] = Counter()
    for ln in overflow:
        s = ln.strip()
        # Strip status prefixes like `modified:   `, `new file:   `, `?? `, ` M `.
        if ":" in s and s.split(":", 1)[0] in ("modified", "new file", "deleted", "renamed", "copied", "both modified"):
            s = s.split(":", 1)[1].strip()
        elif len(s) >= 3 and s[2] == " " and s[:2].strip():
            s = s[3:].strip()
        top = s.split("/", 1)[0] + ("/" if "/" in s else "")
        dirs[top] += 1
    summary = ", ".join(f"{k} ({v})" for k, v in dirs.most_common(12))
    out = lines[:head_keep] + [f"[git status: {len(overflow)} more entries omitted — top groups: {summary}]"]
    return "\n".join(out), len(overflow)


def _filter_go_test(text: str, exit_code: int) -> tuple[str, int]:
    lines = text.splitlines()
    out: list[str] = []
    pending_run: dict[str, int] = {}
    pass_count = 0
    dropped_indices: set[int] = set()

    for idx, line in enumerate(lines):
        m_run = _GO_RUN_RE.match(line)
        if m_run:
            pending_run[m_run.group(1)] = idx
            continue
        m_pass = _GO_PASS_RE.match(line)
        if m_pass:
            name = m_pass.group(1)
            run_idx = pending_run.pop(name, None)
            if run_idx is not None:
                dropped_indices.add(run_idx)
            dropped_indices.add(idx)
            pass_count += 1

    if pass_count <= 12:
        return text, 0
    emitted_marker = False
    for idx, line in enumerate(lines):
        if idx in dropped_indices:
            if not emitted_marker:
                out.append(f"[go test: {pass_count} passing subtests omitted]")
                emitted_marker = True
            continue
        out.append(line)
    return "\n".join(out), max(0, len(lines) - len(out))


_FAMILY_FILTERS = {
    "pytest": _filter_pytest,
    "cargo": _filter_cargo,
    "js_test": _filter_js_test,
    "pkg_install": _filter_pkg_install,
    "docker": _filter_docker,
    "git_net": _filter_git_net,
    "git_status": _filter_git_status,
    "go_test": _filter_go_test,
}


def _collapse_repeated_lines(text: str) -> tuple[str, int]:
    """Collapse runs of >= 5 consecutive identical (or timestamp-only-differing) lines."""
    lines = text.splitlines()
    if len(lines) < 10:
        return text, 0
    out: list[str] = []
    dropped = 0
    prev_norm: str | None = None
    run_lines: list[str] = []

    def flush_run() -> None:
        nonlocal dropped
        if not run_lines:
            return
        if len(run_lines) >= 5:
            out.append(run_lines[0])
            out.append(f"…[repeated {len(run_lines) - 1} more times]…")
            dropped += len(run_lines) - 2
        else:
            out.extend(run_lines)
        run_lines.clear()

    for line in lines:
        norm = _TIMESTAMP_NORM_RE.sub("<TS>", line.strip())
        if prev_norm is not None and norm == prev_norm and norm != "":
            run_lines.append(line)
        else:
            flush_run()
            prev_norm = norm
            run_lines = [line]
    flush_run()
    return ("\n".join(out), dropped) if dropped > 0 else (text, 0)


def filter_bash_output(
    cmd: str,
    text: str,
    *,
    exit_code: int = 0,
    full_path: str | None = None,
) -> tuple[str, dict[str, Any]]:
    """Filter noisy bash output before it enters the transcript.

    Returns `(shown_text, stats)` where `stats` contains:
      - `applied`: True when semantic lines were compressed (and a PACT `full output:` footer was attached)
      - `cleaned`: True when any hygiene/compression changed *text*
      - `family`: detected command family or None
      - `raw_chars`: original char count
      - `filtered_chars`: output char count (excluding footer)
      - `saved_chars`: `raw_chars - len(shown_text)` (clamped >= 0)
    """
    raw_chars = len(text)
    if raw_chars == 0:
        return text, {"applied": False, "cleaned": False, "family": None, "raw_chars": 0, "filtered_chars": 0, "saved_chars": 0}

    cleaned, hygiene_changed = strip_ansi_and_cr(text)
    if len(cleaned) > MIN_FILTER_CHARS:
        collapsed_blanks = _MULTI_BLANK_RE.sub("\n\n", cleaned)
        if collapsed_blanks != cleaned:
            cleaned = collapsed_blanks
            hygiene_changed = True

    family = detect_command_family(cmd) if len(cleaned) >= MIN_FILTER_CHARS else None
    lines_dropped = 0
    working = cleaned

    if family is not None:
        fn = _FAMILY_FILTERS.get(family)
        if fn is not None:
            cand, dropped = fn(working, exit_code)
            if dropped > 0 and len(cand) < len(working):
                working = cand
                lines_dropped += dropped

    if len(working) >= MIN_DEDUP_CHARS:
        cand, dup_dropped = _collapse_repeated_lines(working)
        if dup_dropped > 0 and len(cand) < len(working):
            working = cand
            lines_dropped += dup_dropped

    filtered_chars = len(working)
    saved_before_footer = max(0, raw_chars - filtered_chars)
    meaningful = (
        lines_dropped > 0
        and saved_before_footer >= MIN_FOOTER_SAVED_CHARS
        and (saved_before_footer / max(raw_chars, 1)) >= MIN_FOOTER_SAVED_RATIO
    )
    if meaningful:
        pct = round(100.0 * saved_before_footer / max(raw_chars, 1))
        where = f"; full output: {full_path}" if full_path else ""
        footer = f"[output filtered: {raw_chars:,} -> {filtered_chars:,} chars (-{pct}%){where}]"
        final = (working.rstrip("\n") + "\n" + footer) if working.strip() else footer
        return final, {
            "applied": True,
            "cleaned": True,
            "family": family,
            "raw_chars": raw_chars,
            "filtered_chars": filtered_chars,
            "saved_chars": max(0, raw_chars - len(final)),
        }

    # If only terminal hygiene (ANSI / progress-bar \r) stripped noise without omitting real lines,
    # return the cleaned output directly with no extra footer noise.
    if hygiene_changed or lines_dropped > 0:
        return working, {
            "applied": False,
            "cleaned": True,
            "family": family,
            "raw_chars": raw_chars,
            "filtered_chars": filtered_chars,
            "saved_chars": max(0, raw_chars - len(working)),
        }

    return text, {
        "applied": False,
        "cleaned": False,
        "family": family,
        "raw_chars": raw_chars,
        "filtered_chars": raw_chars,
        "saved_chars": 0,
    }
