"""The person's workbench: files, Git, terminals and app management. No agent tools or context changes."""
from __future__ import annotations

import csv
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from umivo import __version__, attachments, limits, session, workbench_state
from umivo import remotehost as _remotehost
from umivo.runtime import auth, osutil, shellenv
from umivo.runtime import remote as _remote
from umivo.terminals import Terminal

FILES_CAP = 2000                                    # entries per directory listing, before it says "cut"


class WorkbenchError(ValueError):
    def __init__(self, message: str, status: int = 400, *, code: str = "workbench") -> None:
        super().__init__(message)
        self.status = status
        self.code = code


def require(condition: Any, message: str, status: int = 400) -> None:
    if not condition:
        raise WorkbenchError(message, status)


def read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def inside(root: Path, raw: str = ".", exists: bool = True) -> Path:
    require(isinstance(raw, str) and not any(ord(c) < 32 for c in raw), "Invalid path.")
    if _remotehost.is_remote(root):
        return _remote_inside(root, raw, exists)
    root = root.resolve()
    path = (root / raw).resolve()
    require(path == root or root in path.parents, "That path is outside this working folder.", 403)
    require(not exists or path.exists(), "That path no longer exists.", 404)
    return path


def _remote_inside(root: Path, raw: str, exists: bool) -> Path:
    """inside() for a remote root: one ssh call resolves the physical path (following symlinks) and reports
    existence; the same 403/404 errors, the remote location back. The page sends back what the server gave it,
    so HOST:/abs of this host is accepted like a plain absolute path."""
    loc = _remote.parse(str(root))
    kind, raw = _remotehost.unhost(raw, loc.host)
    require(kind != "foreign", "That path is outside this working folder.", 403)
    try:
        status, path = _remotehost.resolve_path(loc.host, loc.path, raw)
    except _remote.RemoteError as exc:
        raise WorkbenchError(str(exc), 409) from None
    require(status != "outside", "That path is outside this working folder.", 403)
    if status == "missing":
        if exists:
            raise WorkbenchError("That path no longer exists.", 404)
        # exists=False callers (git diff of an untracked file) only need the path string, checked the way the
        # local resolve() checks it: normalised first, so ../../etc/x cannot slip through a lexical prefix
        import posixpath
        text = posixpath.normpath(raw) if raw.startswith("/") else posixpath.normpath(f"{loc.path}/{raw}")
        require(text == loc.path or text.startswith(loc.path + "/"),
                "That path is outside this working folder.", 403)
        return Path(f"{loc.host}:{text}")
    return Path(f"{loc.host}:{path}")


def inventory(root: Path) -> tuple[int, int, bool]:
    size = count = 0
    for folder, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = [d for d in dirs if not (Path(folder) / d).is_symlink()]
        for name in files:
            path = Path(folder) / name
            if path.is_symlink():
                continue
            try:
                size += path.stat().st_size
                count += 1
            except OSError:
                pass
            if count >= 200_000:
                return size, count, True
    return size, count, False


def all_records(trash: bool = False) -> list[dict]:
    root = auth.home() / ("trash" if trash else "sessions")
    return [{**session.info(p), "id": p.name, "trash": trash} for p in root.glob("*")
            if p.is_dir() and not p.is_symlink() and (p / "session.json").is_file()]


def run(cwd: Path, args: list[str], timeout: int = 20) -> str:
    """One command in *cwd*, its output capped as today. A remote cwd runs the command over ssh in that remote
    folder with GIT_LITERAL_PATHSPECS and GIT_TERMINAL_PROMPT exported (the local environment is never
    forwarded); the errors keep today's words, exit 127 names the host."""
    if _remotehost.is_remote(cwd):
        loc = _remote.parse(str(cwd))
        try:
            result = _remotehost.run(loc.host, loc.path, args, timeout=timeout,
                                     env={"GIT_LITERAL_PATHSPECS": "1", "GIT_TERMINAL_PROMPT": "0"})
        except _remote.RemoteError as exc:
            raise WorkbenchError(str(exc), 409) from None
        except subprocess.TimeoutExpired:
            raise WorkbenchError("The operation timed out. Check the terminal before trying it again.", 409) from None
        out = result.stdout.decode("utf-8", errors="replace")
        err = result.stderr.decode("utf-8", errors="replace")
        if result.returncode == 127:
            raise WorkbenchError(f"Could not start {args[0]} on {loc.host}. Is it installed there?", 409)
        require(result.returncode == 0, (err or out or "The operation failed.")[-4000:], 409)
        return out[:1_000_000]
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_LITERAL_PATHSPECS="1", GIT_TERMINAL_PROMPT="0")
    env = shellenv.clean_bundle_env(env)
    try:
        result = subprocess.run(args, cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True,
                                encoding="utf-8", errors="replace", timeout=timeout, env=env,
                                **osutil.no_console_kwargs())
    except subprocess.TimeoutExpired:
        raise WorkbenchError("The operation timed out. Check the terminal before trying it again.", 409) from None
    except OSError:
        raise WorkbenchError(f"Could not start {args[0]}. Is it installed?", 409) from None
    require(result.returncode == 0, (result.stderr or result.stdout or "The operation failed.")[-4000:], 409)
    return result.stdout[:1_000_000]


GIT = [*session.GIT, "-c", "credential.interactive=false"]


def git(cwd: Path, *args: str, timeout: int = 20) -> str:
    return run(cwd, [*GIT, *args], timeout)


def in_related_worktree(cwd: Path, path: Path) -> bool:
    """Allow a resolved reply file only in another live, registered worktree of cwd's repository."""
    def identity(folder: Path) -> tuple[Path, Path] | None:
        lines = git(folder, "rev-parse", "--show-toplevel", "--git-common-dir", timeout=2).splitlines()
        if len(lines) != 2 or not all(lines):
            return None
        return (folder / lines[0]).resolve(), (folder / lines[1]).resolve()

    try:
        listing = git(cwd, "worktree", "list", "--porcelain", "-z", timeout=2)
        # NUL framing preserves spaces, quotes and Unicode; truncated output must not grant access.
        if not listing.endswith("\0\0"):
            return False
        for block in listing.split("\0\0"):
            fields = dict(field.split(" ", 1) if " " in field else (field, "") for field in block.split("\0"))
            raw = fields.get("worktree")
            if not raw or "bare" in fields or "prunable" in fields:
                continue
            root = Path(raw).resolve()
            if root not in path.parents:
                continue
            source = identity(cwd)
            if not source or root == source[0]:
                continue
            # A stale registration or a replaced/symlinked directory is not an authorization.
            return identity(root) == (root, source[1])
    except (WorkbenchError, OSError, ValueError, RuntimeError):
        return False
    return False


def _is_not_git_repo_error(exc: Exception) -> bool:
    low = str(exc).lower()
    return "not a git repository" in low or "git_discovery_across_filesystem" in low


def _default_git_identity() -> tuple[str, str]:
    from umivo import umivo_cloud
    name, email = "Umivo User", "user@umivo.pro"
    prof = umivo_cloud.load_profile() or {}
    if isinstance(prof, dict):
        n = str(prof.get("display_name") or "").strip()
        e = str(prof.get("email") or "").strip()
        if n:
            name = n
        if e and "@" in e:
            email = e
    return name, email


def _safe_int(val: Any, default: int, label: str = "number") -> int:
    if val is None or val == "":
        return default
    if isinstance(val, bool):
        raise WorkbenchError(f"Invalid {label}.")
    try:
        return int(val)
    except (TypeError, ValueError):
        raise WorkbenchError(f"Invalid {label}.") from None


def _matches_local_dir(raw_cwd: Any, target: Path) -> bool:
    if not raw_cwd or _remotehost.is_remote(raw_cwd):
        return False
    try:
        return Path(str(raw_cwd)).resolve() == target
    except OSError:
        return False


def git_root(cwd: Path) -> Path:
    """The repository *cwd* is in: the remote location for a remote cwd, without any local resolve()."""
    try:
        if _remotehost.is_remote(cwd):
            loc = _remote.parse(str(cwd))
            root = git(cwd, "rev-parse", "--show-toplevel").strip()
            return Path(f"{loc.host}:{root}")
        return Path(git(cwd, "rev-parse", "--show-toplevel").strip()).resolve()
    except WorkbenchError as exc:
        if _is_not_git_repo_error(exc):
            raise WorkbenchError("This folder is not a Git repository.", 409) from None
        raise


def git_entry(root: Path, raw: str) -> Path:
    """Git tracks the link at the selected path. Its target may be missing or outside the repository."""
    require(isinstance(raw, str) and not any(ord(c) < 32 for c in raw), "Invalid path.")
    if _remotehost.is_remote(root):
        return inside(root, raw, exists=False)
    path = root / raw
    require(path.is_relative_to(root) and ".." not in path.parts, "That path is outside this working folder.", 403)
    require(path == root or path.parent.resolve() == path.parent, "Git does not traverse symbolic links.", 403)
    return path


def _git_relpath(root: Path, file: Path) -> str:
    if _remotehost.is_remote(root):
        import posixpath
        return posixpath.relpath(_remote.parse(str(file)).path, _remote.parse(str(root)).path)
    return file.relative_to(root).as_posix()


def git_status(cwd: Path) -> dict:
    try:
        root = git_root(cwd)
    except WorkbenchError as exc:
        if _is_not_git_repo_error(exc):
            return {"not_repo": True, "root": str(cwd),
                    **({"ssh": True} if _remotehost.is_remote(cwd) else {})}
        raise
    fields = git(root, "status", "--porcelain=v1", "-z", "--untracked-files=normal").split("\0")
    rows = []
    while fields:
        row = fields.pop(0)
        if not row:
            continue
        old = fields.pop(0) if row[0] in "RC" or row[1] in "RC" else None
        rows.append({"index": row[0], "worktree": row[1], "path": row[3:], "from": old})
    branch = git(root, "branch", "--show-current").strip()
    branches = git(root, "for-each-ref", "--format=%(refname:short)", "refs/heads").splitlines()
    worktrees = []
    try:
        wt_blocks = [b.split("\0") for b in git(root, "worktree", "list", "--porcelain", "-z").split("\0\0")]
    except WorkbenchError:
        wt_blocks = [b.splitlines() for b in git(root, "worktree", "list", "--porcelain").strip().split("\n\n")]
    for lines in wt_blocks:
        entry = dict(line.partition(" ")[::2] for line in lines if line)
        if entry.get("worktree"):
            worktrees.append(entry)
    try:
        log = git(root, "log", "-30", "--format=%h%x09%an%x09%ar%x09%s", "--ignore-missing", "HEAD", "--")
    except WorkbenchError:
        log = ""
    upstream, ahead, behind = "", 0, 0
    try:
        upstream = git(root, "rev-parse", "--abbrev-ref", "@{upstream}").strip()
        ahead, behind = map(int, git(root, "rev-list", "--left-right", "--count", "HEAD...@{upstream}").split())
    except WorkbenchError:
        pass
    return {"root": str(root), "branch": branch, "branches": branches, "files": rows, "log": log,
            "upstream": upstream, "ahead": ahead, "behind": behind, "worktrees": worktrees,
            "remotes": git(root, "remote").splitlines(), "stashes": git(root, "stash", "list").splitlines(),
            **({"ssh": True} if _remotehost.is_remote(root) else {})}


def endpoint(value: Any) -> str:
    require(isinstance(value, str), "An endpoint must be a URL.")
    try:
        parsed = urlsplit(value)
        require(parsed.scheme in ("http", "https") and parsed.hostname and not parsed.username
                and not parsed.password and not parsed.query and not parsed.fragment,
                "Use an http(s) endpoint without credentials, query parameters or fragments.")
        require(parsed.scheme == "https" or parsed.hostname in ("127.0.0.1", "localhost", "::1"),
                "Remote endpoints must use HTTPS. HTTP is allowed only on loopback.")
    except ValueError:
        raise WorkbenchError("Invalid endpoint URL.") from None
    return value.rstrip("/")


def _split_tokens(raw: str) -> list[str]:
    if not osutil.IS_WINDOWS:
        return shlex.split(raw)
    # Split on whitespace while honoring quotes inside tokens (e.g. DATA="C:\My Data") without escaping backslashes.
    tokens: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    in_token = False
    for ch in raw:
        if quote is not None:
            if ch == quote:
                quote = None
            else:
                buf.append(ch)
        elif ch in ("'", '"'):
            quote = ch
            in_token = True
        elif ch.isspace():
            if in_token:
                tokens.append("".join(buf))
                buf = []
                in_token = False
        else:
            buf.append(ch)
            in_token = True
    if quote is not None:
        raise ValueError("No closing quotation")
    if in_token:
        tokens.append("".join(buf))
    return tokens


def parse_mcp(command: str, pairs: str) -> tuple[list[str], dict[str, str]]:
    try:
        argv, entries = _split_tokens(command), _split_tokens(pairs)
    except ValueError as exc:
        raise WorkbenchError(f"Check the quotes: {exc}") from None
    require(all("=" in item and item.split("=", 1)[0] for item in entries), "Use NAME=VALUE for each entry.")
    return argv, dict(item.split("=", 1) for item in entries)


def scripts(project: str | None) -> list[dict]:
    """The person's own commands for a project (Run in the header), from their config.json, never from the
    repository: opening a folder runs nothing from it."""
    saved = session.load_settings().get("project_scripts")
    items = saved.get(project) if project and isinstance(saved, dict) else None
    return [i for i in items if isinstance(i, dict)] if isinstance(items, list) else []


def save_scripts(project: str, items: Any) -> list[dict]:
    require(isinstance(items, list) and len(items) <= 30, "Save up to 30 scripts.")
    clean = []
    for item in items:
        require(isinstance(item, dict), "Invalid script.")
        name, command = str(item.get("name") or "").strip(), str(item.get("command") or "").strip()
        require(name and command and len(name) <= 60 and len(command) <= 4000 and "\n" not in command,
                "Each script needs a name (up to 60 characters) and one command line.")
        clean.append({"name": name, "command": command, "setup": bool(item.get("setup"))})
    saved = session.load_settings().get("project_scripts")
    saved = dict(saved) if isinstance(saved, dict) else {}
    if clean:
        saved[project] = clean
    else:
        saved.pop(project, None)
    session.save_setting("project_scripts", saved)
    return clean


ADVANCED = {"provider", "model", "api_base", "api_key_env", "auth", "reasoning_effort", "gateway",
            "request_extra", "bash_timeout_s", "retry_budget_s", "shell_environment_policy", "request_max_retries",
            "stream_max_retries", "connection_max_retries", "unbounded_connection_retries", "stream_idle_timeout_ms",
            "compaction", "observation_masking", "status_line", "doom_loop_threshold", "tool_output_max_chars",
            "bash_output_filter", "post_edit_diagnostics", "parallel_tool_calls", "max_cost_usd",
            "context_window", "max_output_tokens", "image_max_bytes", "model_options", "service_tier", "cache_ttl",
            "sandbox", "safe_commands", "permission_mode"}


def validate_advanced(values: dict) -> None:
    for key, value in values.items():
        if value is None:
            continue
        if key == "compaction":
            from umivo.runtime.compaction import validate
            validate(value)
        elif key == "sandbox":
            from umivo import sandbox as _sandbox
            try:
                _sandbox.validate(value)
            except ValueError as exc:
                require(False, str(exc))
        elif key == "safe_commands":
            require(type(value) is bool, "safe_commands must be true or false.")
        elif key == "permission_mode":
            from umivo.runtime.permissions import validate_permission_mode
            try:
                validate_permission_mode(value)
            except ValueError as exc:
                require(False, str(exc))
        elif key == "api_base":
            endpoint(value)
        elif key == "gateway":
            require(isinstance(value, dict)
                    and set(value) <= {"api_base", "api_key_env", "accounts", "anthropic_api_base"},
                    "Gateway uses api_base, api_key_env, accounts and optional anthropic_api_base.")
            endpoint(value.get("api_base"))
            if "anthropic_api_base" in value:
                endpoint(value["anthropic_api_base"])
            accounts = value.get("accounts", {})
            require(isinstance(accounts, dict) and len(accounts) <= 100
                    and all(isinstance(k, str) and isinstance(v, str) for k, v in accounts.items()),
                    "Gateway accounts must map model prefixes to account names.")
            key_env = value.get("api_key_env", "OPENAI_API_KEY")
            require(isinstance(key_env, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key_env),
                    "Choose the environment variable containing the gateway key.")
        elif key == "provider":
            from umivo.runtime import providers
            require(value in providers.PROVIDERS, "Unknown provider.")
        elif key == "auth":
            require(value in ("auto", "chatgpt", "api_key", "google", "none"), "Unknown authentication method.")
        elif key == "api_key_env":
            require(isinstance(value, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value),
                    "Choose the environment variable containing the API key.")
        elif key == "service_tier":
            require(isinstance(value, str) and 0 < len(value) <= 100 and not any(c.isspace() for c in value),
                    "Service tier must be a nonempty name, or null to leave it unspecified.")
        elif key == "cache_ttl":
            require(value in ("5m", "1h"), "Cache TTL must be 5m or 1h, or null to use the API default.")
        elif key in ("context_window", "max_output_tokens"):
            require(type(value) is int and 1 <= value <= 100_000_000, f"Invalid {key} token limit.")
        elif key == "image_max_bytes":
            require(type(value) is int and attachments.OUTPUT_MIN <= value <= attachments.OUTPUT_MAX,
                    "Invalid image byte limit.")
        elif key == "model_options":
            require(isinstance(value, dict) and len(value) <= 200, "Model options must be an object of model IDs.")
            allowed = {"context_window", "max_output_tokens", "image_max_bytes", "reasoning_effort",
                       "request_extra", "service_tier"}
            for model, options in value.items():
                require(isinstance(model, str) and 0 < len(model) <= 1000 and isinstance(options, dict)
                        and set(options) <= allowed, "Invalid model options.")
                validate_advanced(options)
        elif key in ("request_extra", "shell_environment_policy"):
            require(isinstance(value, dict), f"{key} must be a JSON object.")
        elif key in ("bash_timeout_s", "retry_budget_s"):
            require(type(value) in (int, float) and 1 <= value <= 86400, f"{key} must be 1–86400 seconds.")
        elif key in ("request_max_retries", "stream_max_retries", "connection_max_retries", "doom_loop_threshold"):
            require(type(value) is int and 0 <= value <= 100, f"{key} must be 0–100.")
        elif key == "tool_output_max_chars":
            require(type(value) is int and 0 <= value <= 4_000_000, f"{key} must be 0–4000000 characters.")
        elif key == "max_cost_usd":
            require(type(value) in (int, float) and value == value and abs(value) != float("inf") and value >= 0,
                    "max_cost_usd must be a non-negative number.")
        elif key == "stream_idle_timeout_ms":
            require(type(value) is int and 1 <= value <= 86400000, f"{key} must be 1–86400000 milliseconds.")
        elif key in ("unbounded_connection_retries", "bash_output_filter", "post_edit_diagnostics",
                     "observation_masking", "status_line", "parallel_tool_calls"):
            require(type(value) is bool, f"{key} must be true or false.")
        else:
            require(isinstance(value, str) and len(value) <= 1000, f"Invalid {key}.")


def locked(path: Path) -> bool:
    return osutil.is_file_locked(osutil.session_lock_path(path))


JOB_LIMIT = 50                # how many recent bash runs the jobs panel lists, newest first
JOB_TAIL_CHARS = 4000         # output tail per run: enough to recognize it, not the whole log
LOG_TAIL_CHARS = 2000
REDIRECT_RE = re.compile(r'(?:^|\s)\d*>>?\s*("[^"]+"|\'[^\']+\'|[^\s;|&>]+)')
BACKGROUND_RE = re.compile(r"(?<![&])&(?![&])")   # a lone &, not the && chain separator


def _tail_text(path: Path, limit: int) -> str | None:
    """The end of a file as text, or None when it cannot be read. Only the last bytes are ever read."""
    try:
        size = path.stat().st_size
        with open(path, "rb") as f:
            keep = min(size, max(8192, limit * 4))     # bytes bound the read; characters bound the reply
            if size > keep:
                f.seek(-keep, os.SEEK_END)
            raw = f.read()
    except OSError:
        return None
    text = raw.decode("utf-8", errors="replace")
    return text[-limit:] if len(text) > limit else text


def _backgrounded(command: str) -> bool:
    """Whether a command asks to outlive its call (`&`, `nohup`, `setsid`, detached `tmux`). A hint, not a
    guarantee: the `&` could be quoted and `tmux` flags vary, so the panel labels these; it never acts on them."""
    stripped = command.strip()
    return (stripped.startswith("nohup ") or stripped.startswith("setsid ")
            or bool(BACKGROUND_RE.search(command))
            or bool(re.search(r"tmux\s+new(-session)?(\s|$|;)", command)))


def _detached_targets(command: str) -> list[str]:
    """Redirect targets (`> LOG`, `2> ERR`) of a command: where its output may outlive its call. Quoted names
    are unquoted; `2>&1`-style duplications are not files. Best effort: exotic redirections may be missed."""
    found = []
    for target in REDIRECT_RE.findall(command):
        if len(target) >= 2 and target[0] == target[-1] and target[0] in ("'", '"'):
            target = target[1:-1]
        if target and target not in found:
            found.append(target)
    return found


def _log_info(target: str, cwd: Path, allowed: list[Path]) -> dict[str, Any]:
    """What a detached command's log target looks like. Files outside the allowed roots are never read."""
    info: dict[str, Any] = {"target": target, "exists": False}
    if _remotehost.is_remote(cwd):
        return info
    raw = Path(target)
    path = raw if raw.is_absolute() else cwd / raw
    try:
        resolved = path.resolve()
    except OSError:
        return info
    if not any(resolved == root or root in resolved.parents for root in allowed):
        return info
    try:
        stat = resolved.stat()
    except OSError:
        return info
    if not resolved.is_file():
        return info
    info.update(exists=True, bytes=stat.st_size, mtime=stat.st_mtime, path=str(resolved),
                tail=_tail_text(resolved, LOG_TAIL_CHARS))
    return info


def _journal_tail_lines(session_dir: Path, limit: int) -> tuple[list[str], int, bool]:
    """The journal's last lines, newest first, holding at least `limit` bash runs when they exist.

    Reads from the end in growing windows so long sessions pay for recent history, not the whole file.
    Returns (lines, journal_bytes, reached_start)."""
    path = session_dir / "log" / "journal.jsonl"
    try:
        size = path.stat().st_size
    except OSError:
        return [], 0, True
    chunk, data, reached = 65536, b"", False
    while True:
        take = min(chunk, size)
        try:
            with path.open("rb") as f:
                f.seek(size - take)
                data = f.read()
        except OSError:
            return [], size, False
        if take >= size:
            reached = True
            break
        head, sep, _ = data.partition(b"\n")
        if not sep:
            chunk *= 2
            continue
        data = data[len(head) + 1:]       # drop the partial first line
        calls = sum(1 for ln in data.split(b"\n") if b'"tool_call"' in ln and b'"bash"' in ln)
        if calls >= limit + 1:
            break
        chunk *= 2
    raw_lines = [ln for ln in (s.rstrip("\r") for s in data.decode("utf-8", errors="replace").split("\n")) if ln]
    while raw_lines:                      # a result at the cut edge lost its call below the cut: drop it
        try:
            oldest = json.loads(raw_lines[0])
        except ValueError:
            break
        if not (isinstance(oldest, dict) and oldest.get("kind") == "tool_result"
                and oldest.get("tool") == "bash"):
            break
        del raw_lines[0]
    return list(reversed(raw_lines)), size, reached


def _recent_bash_runs(session_dir: Path, limit: int) -> tuple[list[tuple[dict, dict | None, bool]], int]:
    """Newest-first (args, result-or-None, stopped) bash pairs from the journal's tail.

    A reverse scan without building the whole timeline: the timeline reads the transcript to expand old
    truncated calls, but the panel only needs recent calls, whose args are complete. A trailing call with no
    result yet belongs to the live turn and is reported through `running`, not here."""
    lines, size, _ = _journal_tail_lines(session_dir, limit)
    runs: list[tuple[dict, dict | None, bool]] = []
    results: list[dict] = []          # newest-first results still waiting for their call
    breaker: str | None = None        # the newest event that would flush a pending call in the timeline
    trailing = True                   # the journal's last line: a call there is still running
    for line in lines:
        if len(runs) >= limit and not results:
            break
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if not isinstance(ev, dict):
            continue
        kind = ev.get("kind")
        if kind == "tool_result" and ev.get("tool") == "bash" and len(runs) + len(results) < limit:
            results.append(ev)
        elif kind in ("user", "interrupt", "assistant", "rewind"):
            breaker = kind if breaker is None else breaker
        elif kind == "tool_call" and ev.get("tool") == "bash":
            if trailing and not results:
                trailing = False      # the live turn's call: liveness comes from `running`
                continue
            trailing = False
            if len(runs) >= limit:
                breaker = None
                continue
            args = ev.get("args")
            try:
                args = json.loads(args) if isinstance(args, str) else {}
            except ValueError:
                args = {}
            if not isinstance(args, dict):
                args = {}
            if "_truncated" in args:  # an old journal kept only the call's start: read it as far as it goes
                args = {"command": args.get("_truncated")}
            if results:
                runs.append((args, results.pop(), False))
            else:                     # superseded by a later event, as the timeline shows it
                runs.append((args, None, breaker == "interrupt"))
            breaker = None
    return runs, size


def jobs_summary(c: Any, cwd: Path, version: str = "") -> dict[str, Any]:
    """A session's bash runs for the Background-jobs panel: the live command plus recent finished ones.

    Derived from the journal, the same source the conversation renders, so the panel can never disagree with
    it. Nothing here is sent to the model; the model learns of no new tool and its context is untouched."""
    try:
        allowed = [cwd.resolve(), c.dir.resolve(), Path(tempfile.gettempdir()).resolve()]
    except OSError:
        allowed = [cwd, Path(tempfile.gettempdir())]
    busy = bool(c.busy)
    doing = c.doing if busy and isinstance(c.doing, dict) else None
    running = None
    if doing:                         # what the turn is at now, as Activity shows it
        running = {"kind": doing.get("kind"), "text": str(doing.get("text") or "")[:300],
                   "since": (c.asked_at if busy else c.elsewhere_since) or None}
    runs, size = _recent_bash_runs(c.dir, JOB_LIMIT)
    current = f"{size}:{int(busy)}:{(doing or {}).get('kind')}:{((doing or {}).get('text') or '')[:80]}"
    if version and version == current:
        return {"unchanged": True, "running": running, "v": current}
    items: list[dict[str, Any]] = []
    for args, r, stopped in runs:
        command = str(args.get("command") or "")
        r = r or {}
        if r:
            took = float(r.get("duration_s") or 0)
            ok = r.get("exit_code") == 0 and not r.get("killed")
            status = (f"killed after {took:.1f}s" if r.get("killed") else f"{took:.1f}s" if ok
                      else f"exit {r.get('exit_code')} · {took:.1f}s")
        else:
            ok, status = False, "stopped" if stopped else "no result"
        first = next((line.strip() for line in command.splitlines() if line.strip()), "")
        item: dict[str, Any] = {
            "command": first[:300], "full": command[:4000], "chars": len(command), "at": r.get("ts"),
            "done": bool(r), "ok": ok, "status": status,
            "duration_s": r.get("duration_s"), "exit_code": r.get("exit_code"),
            "killed": bool(r.get("killed")), "reported_chars": r.get("chars"),
        }
        if r.get("output"):
            try:
                item["output_bytes"] = Path(str(r["output"])).stat().st_size
            except OSError:
                item["output_bytes"] = None
            # the output file's first line is the "$ command" echo, not command output
            tail = _tail_text(Path(str(r["output"])), JOB_TAIL_CHARS)
            item["tail"] = tail.split("\n", 1)[1] if tail and tail.startswith("$ ") else tail
        item["detached"] = _backgrounded(command)
        targets = _detached_targets(command) if item["detached"] else []
        if targets:
            item["logs"] = [_log_info(target, cwd, allowed) for target in targets]
            item["log"] = item["logs"][0]
        items.append(item)
    return {"running": running, "items": items, "v": current}


class Workbench:
    def __init__(self, hub: Any) -> None:
        self.hub = hub
        auth.home().mkdir(parents=True, exist_ok=True, mode=0o700)
        self.started = time.time()
        self.terminals: dict[str, Terminal] = {}
        self.lock = threading.RLock()

    def context(self, data: dict) -> tuple[Any, Path]:
        sid = data.get("session")
        require(isinstance(sid, str) and sid, "Open or create a conversation first.", 409)
        c = self.hub.controller(sid)
        cwd = Path(c.agent.cfg.get("workdir") or c.cwd)
        if _remotehost.is_remote(cwd):
            return c, cwd                       # canonical strings for remote folders: no local is_dir()
        cwd = cwd.resolve()
        require(cwd.is_dir(),
          "The working folder is missing. Restore it or start a conversation in another folder.", 409)
        return c, cwd

    def place(self, data: dict) -> tuple[Any, Path, str | None]:
        """A conversation's folder and project, or, before there is a conversation, a project of the sidebar."""
        if data.get("session"):
            c, cwd = self.context(data)
            return c, cwd, session.project_path(session.info(c.dir))
        raw = data.get("folder")
        require(isinstance(raw, str) and raw, "Choose a project first.", 409)
        if _remotehost.is_remote(raw):
            listed = {p["path"] for p in self.hub.projects(self.hub.cwd, limit=10**6)}
            require(raw in listed, "That folder is not a project of the sidebar.", 404)
            return None, Path(raw), raw
        folder = Path(raw).expanduser().resolve()
        listed = {str(Path(p["path"]).resolve()) for p in self.hub.projects(self.hub.cwd, limit=10**6)
                  if not _remotehost.is_remote(p["path"])}
        require(str(folder) in listed and folder.is_dir(), "That folder is not a project of the sidebar.", 404)
        return None, folder, str(folder)

    def idle_folder(self, cwd: Path, terminals: bool = False) -> None:
        key = str(cwd) if _remotehost.is_remote(cwd) else str(cwd.resolve())   # canonical strings for remote folders
        if terminals:
            require(not any(t.cwd == key and t.process.poll() is None for t in list(self.terminals.values())),
                    "Close terminals in this working folder before moving or removing it.", 409)
        for c in list(self.hub.controllers.values()):
            w = Path(c.agent.cfg.get("workdir") or c.cwd)
            other = str(w) if _remotehost.is_remote(w) else str(w.resolve())
            if other == key:
                c.idle()
        for record in all_records():
            w = Path(record.get("cwd") or "/")
            other = str(w) if _remotehost.is_remote(w) else str(w.resolve())
            if other == key:
                require(not locked(record["path"]), "A session is working in this folder.", 409)

    def get(self, action: str, data: dict) -> dict:
        if action == "connections":
            from umivo import connections
            return connections.overview()
        if action == "state":
            return workbench_state.read()
        if action == "health":
            return {"version": __version__, "pid": os.getpid(), "started": self.started,
                    "busy": self.hub.busy(), "build": self.hub.build, "home": str(auth.home()),
                    "git": bool(shutil.which("git")), "disk_free": shutil.disk_usage(auth.home()).free,
                    "ui_bytes": workbench_state.size(), "terminals": len(self.terminals),
                    "config_ok": self.config_problem() is None, "config_error": self.config_problem()}
        if action == "trash":
            return {"items": [{"id": s["id"], "title": s.get("title"), "cwd": s.get("cwd"),
                               "updated": s.get("updated")} for s in all_records(True)]}
        if action == "workspaces":
            records = all_records() + all_records(True)
            rows = []
            for path in sorted((auth.home() / "workspaces").glob("*")):
                if not path.is_dir() or path.is_symlink():
                    continue
                size, count, cut = inventory(path)
                path_res = path.resolve()
                owners = [{"id": s["id"], "title": s.get("title"), "trash": s["trash"]} for s in records
                          if _matches_local_dir(s.get("cwd"), path_res)]
                rows.append({"id": path.name, "path": str(path), "bytes": size, "files": count,
                             "partial": cut, "owners": owners})
            return {"items": rows, "free": shutil.disk_usage(auth.home()).free}
        if action in ("usage", "tasks"):
            from umivo import ui                 # here, not at the top: ui is heavy and imports half the package
            rows = []
            try:
                parsed_seen = json.loads(workbench_state.read().get("umivo.seen", "{}"))
                seen = parsed_seen if isinstance(parsed_seen, dict) else {}
            except (TypeError, ValueError):
                seen = {}
            for s in self.hub.listed_sessions():
                row = self.hub.row(s)
                meta = s.get("meta") or {}
                row["busy"] = row["busy"] or locked(s["path"])
                ended = read_json(s["path"] / ".state" / "workbench.json")
                outcome = ended.get("outcome")
                state = outcome or meta.get("status", "")
                if not row["busy"] and meta.get("status") == "running":
                    state = "interrupted"
                config = read_json(s["path"] / "config.json")
                service = ui.service_text(config, str(meta.get("auth") or ""))
                row.update({"updated": s["updated"], "cost": meta.get("cost_usd", 0),
                            "cost_known": meta.get("cost_known", True), "model": config.get("model", ""),
                            # a plan is not billed by the token: its cost is what the same use would cost by key
                            "service": service, "plan": service in ui.PLAN_SERVICES,
                            "input": meta.get("input_tokens", 0), "output": meta.get("output_tokens", 0),
                            "status": state, "seen": seen.get(s["id"], 0),
                            "summary": str(ended.get("summary") or "") if outcome == state else ""})
                c = self.hub.controllers.get(s["id"])
                if row["busy"]:                         # for Activity: since when, and what it is at now
                    live = (c.agent.meta if c else None) or meta
                    row.update({"since": (c and (c.asked_at or c.elsewhere_since)) or s.get("asked") or s["updated"],
                                "doing": c.doing if c and c.busy else None,
                                "steps": live.get("model_calls", 0), "commands": live.get("bash_calls", 0)})
                rows.append(row)
            return {"items": rows,
              "note": "Local session estimates, not a provider bill or remaining subscription quota."}
        if action == "limits":
            rows = []
            for cred in self.hub.credentials():      # a service nothing can report on has no row: none is made up
                found = limits.read(cred["id"], data.get("fresh") == "1") if cred["present"] else None
                if found:
                    rows.append({"id": cred["id"], "name": cred["name"], **found})
            return {"items": rows}
        if action == "model-metadata":
            model = data.get("model", "")
            require(isinstance(model, str) and len(model) <= 500, "Invalid model ID.")
            return {"model": model, "metadata": session.model_metadata(model)}
        if action == "advanced":
            import sys
            from umivo import sandbox as _sandbox
            settings = session.read_settings()
            probed = _sandbox.detect_backends()
            resolved_sandbox = _sandbox.parse_config(settings.get("sandbox")).to_dict()
            # Arbitrary request bodies may contain credentials. Only the routing/knob allowlist is returned.
            return {"values": {k: v for k, v in settings.items() if k in ADVANCED},
                    "defaults": {"models": session.DEFAULT_MODELS,
                                 "reasoning_effort": session.DEFAULT_CONFIG["reasoning_effort"]},
                    "providers": ["openai-responses", "openai-chat", "anthropic", "copilot"],
                    "sandbox_resolved": resolved_sandbox,
                    "sandbox_host": {
                        "supported": any(ok for _, ok, _ in probed),
                        "platform": sys.platform,
                        "backends": [{"name": name, "ok": ok, "detail": detail} for name, ok, detail in probed],
                    }}
        if action == "skills":
            root = auth.home() / "skills"
            rows = []
            for path in sorted(root.glob("*/SKILL.md")):
                if path.is_symlink() or path.parent.is_symlink() or path.stat().st_size > 1_000_000:
                    continue
                rows.append({"name": path.parent.name, "text": path.read_text(encoding="utf-8"), "path": str(path)})
            return {"items": rows}
        if action in ("git-summary", "scripts"):
            _, cwd, project = self.place(data)
            if action == "scripts":
                return {"items": scripts(project), "project": project}
            from umivo import gitflow
            return gitflow.summary(cwd, pr=data.get("pr") != "0")
        c, cwd = self.context(data)
        if action == "files":
            base = c.dir if data.get("root") == "session" else cwd
            if _remotehost.is_remote(base):
                loc = _remote.parse(str(base))
                folder = inside(base, data.get("path") or ".")
                info = (c.agent.cfg.get("remote") or {})
                listing = _remotehost.list_dir(loc.host, loc.path, _remote.parse(str(folder)).path,
                                               info.get("os") or "", FILES_CAP)
                return {"root": str(base), "folder": str(folder), "ssh": True, **listing}
            base = base.resolve()
            folder = inside(base, data.get("path") or ".")
            require(folder.is_dir(), "Select a directory.")
            rows = []
            for path in sorted(folder.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
                if len(rows) >= FILES_CAP:
                    break
                if path.name == ".git" or not (path.resolve() == base or base in path.resolve().parents):
                    continue
                try:
                    stat = path.stat()
                    rows.append({"name": path.name, "path": str(path), "directory": path.is_dir(),
                                 "bytes": stat.st_size, "modified": stat.st_mtime, "symlink": path.is_symlink()})
                except OSError:
                    pass
            return {"root": str(base), "folder": str(folder), "items": rows, "cut": len(rows) == FILES_CAP}
        if action == "git":
            return git_status(cwd)
        if action == "git-commit":
            revision = data.get("commit", "")
            require(isinstance(revision, str) and re.fullmatch(r"[a-fA-F0-9]{4,64}", revision), "Invalid commit ID.")
            patch = git(git_root(cwd), "show", "--no-ext-diff", "--no-textconv", "--no-color", revision, "--")
            return {"patch": patch[:400_000], "cut": len(patch) > 400_000}
        if action == "git-diff":
            root = git_root(cwd)
            file = git_entry(root, data.get("path") or ".")
            path = _git_relpath(root, file)
            staged = data.get("staged") == "1"
            if data.get("untracked") == "1" and _remotehost.is_remote(root):
                file = inside(root, data.get("path") or ".")
                loc = _remote.parse(str(file))
                try:
                    raw = _remotehost.read_path(loc.host, loc.path, 1_000_000)
                except _remote.RemoteError as exc:
                    if "too large" in str(exc):
                        raise WorkbenchError("This file is too large to show as a diff.") from None
                    raise WorkbenchError("That path no longer exists.", 404) from None
                try:
                    text = raw.decode("utf-8")
                except UnicodeDecodeError:
                    patch = "Binary file. Open the file preview instead."
                else:
                    patch = "\n".join("+" + line for line in text.splitlines())
            elif data.get("untracked") == "1" and file.is_symlink():
                patch = "+" + os.readlink(file)
            elif data.get("untracked") == "1":
                require(file.exists(), "That path no longer exists.", 404)
                require(file.is_file() and file.stat().st_size <= 1_000_000,
                  "This file is too large to show as a diff.")
                try:
                    patch = "\n".join("+" + line for line in file.read_text(encoding="utf-8").splitlines())
                except UnicodeError:
                    patch = "Binary file. Open the file preview instead."
            else:
                patch = git(root, "diff", "--no-ext-diff", "--no-textconv", "--no-color",
                            *(["--cached"] if staged else []), "--", path)
            return {"patch": patch[:400_000], "cut": len(patch) > 400_000, "path": path}
        if action == "terminals":
            # A start or close can land while the poll reads, so snapshot first, as the other readers do.
            after = _safe_int(data.get("after"), 0, "cursor")
            return {"items": [t.read(after) for t in list(self.terminals.values())
                              if t.owner == c.dir.name and (not data.get("id") or data["id"] == t.id)]}
        if action == "jobs":
            return jobs_summary(c, cwd, str(data.get("v") or ""))
        if action == "csv":
            path = inside(cwd, data.get("path", ""))
            if _remotehost.is_remote(path):
                loc = _remote.parse(str(path))
                try:
                    raw = _remotehost.read_path(loc.host, loc.path, 2_000_000)
                except _remote.RemoteError as exc:
                    if "too large" in str(exc):
                        raise WorkbenchError("CSV preview is limited to 2 MB.") from None
                    raise WorkbenchError("That path no longer exists.", 404) from None
                try:
                    text = raw.decode("utf-8-sig")
                except UnicodeDecodeError:
                    raise WorkbenchError("CSV must be UTF-8 encoded.") from None
            else:
                require(path.is_file() and path.stat().st_size <= 2_000_000, "CSV preview is limited to 2 MB.")
                try:
                    text = path.read_text(encoding="utf-8-sig")
                except UnicodeError:
                    raise WorkbenchError("CSV must be UTF-8 encoded.") from None
            delimiter = "\t" if Path(str(path)).suffix.lower() == ".tsv" else ","
            rows = []
            try:
                for row in csv.reader(io.StringIO(text, newline=""), delimiter=delimiter):
                    rows.append(row[:100])
                    if len(rows) > 1000:
                        break
            except csv.Error as exc:
                raise WorkbenchError(f"Could not parse CSV: {exc}") from None
            return {"rows": rows[:1000], "cut": len(rows) > 1000, "path": str(path)}
        raise WorkbenchError("Not found.", 404)

    @staticmethod
    def config_problem() -> str | None:
        try:
            session.read_settings()
        except session.SettingsError as exc:
            return str(exc)
        return None

    def post(self, action: str, data: dict) -> dict:
        if action in ("state", "advanced", "connection", "connection-models", "limits-install"):
            return self._post(action, data)
        with self.lock:
            return self._post(action, data)

    def _post(self, action: str, data: dict) -> dict:
        if action in ("connection", "connection-models"):
            from umivo import connections, ui
            if action == "connection-models":
                return connections.models(data, self.hub.cwd)
            result = connections.mutate(data)
            ui.invalidate_models_cache()
            return result
        if action == "limits-install":           # minutes of npm: not under the lock the other actions share
            require(data.get("confirm") is True, "Confirm the installation first.")
            return limits.install(str(data.get("service") or ""))
        if action == "state":
            return workbench_state.patch(data.get("changes"), data.get("client", ""), data.get("seq", 0))
        if action == "restore":
            name = data.get("id")
            require(isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_.-]+", name), "Invalid trash entry.")
            source = inside(auth.home() / "trash", name)
            require(source.is_dir() and (source / "session.json").is_file(), "Not a session.")
            target = session.sessions_dir() / name
            require(not target.exists(), "A session already has this name; nothing was overwritten.", 409)
            shutil.move(str(source), str(target))
            return {"id": name}
        if action == "cleanup":
            root = auth.home() / "workspaces"
            path = inside(root, data.get("id", ""))
            require(path.parent == root.resolve() and path.is_dir(), "Select a workspace.")
            require(data.get("confirm") == path.name, "Type the workspace ID to confirm removal.")
            path_res = path.resolve()
            refs = [s for s in all_records() + all_records(True)
                    if _matches_local_dir(s.get("cwd"), path_res)]
            require(not refs,
              "This workspace is still owned by sessions (including Trash). Restore or remove them first.",
                    409)
            self.idle_folder(path, terminals=True)
            shutil.rmtree(path)
            return {"ok": True}
        if action == "purge":
            name = data.get("id")
            require(isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_.-]+", name), "Invalid trash entry.")
            require(data.get("confirm") == name, "Type the session ID to permanently delete it.")
            path = inside(auth.home() / "trash", name)
            require((path / "session.json").is_file(), "Not a session.")
            shutil.rmtree(path)
            return {"ok": True}
        if action == "umivo-renewal":
            from umivo import umivo_cloud as _umivo
            cancel_flag = data.get("cancel_at_period_end")
            require(isinstance(cancel_flag, bool), "cancel_at_period_end must be a boolean.")
            try:
                return _umivo.set_auto_renewal(cancel_flag)
            except _umivo.UmivoError as exc:
                raise WorkbenchError(str(exc), exc.status or 502) from None
        if action == "advanced":
            values = data.get("values")
            require(isinstance(values, dict) and not (set(values) - ADVANCED), "Unknown advanced setting.")
            require(len(json.dumps(values)) <= 100_000, "Settings are too large.")
            validate_advanced(values)
            with session._settings_lock():
                settings = session.read_settings()
                for key, value in values.items():
                    if value is None:
                        settings.pop(key, None)
                    else:
                        settings[key] = value
                session.sync_connection(settings)
                session.write_settings(settings)
            return {"ok": True}
        if action == "skill":
            name = data.get("name", "")
            require(isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,80}", name),
                    "Use letters, numbers, dots, underscores or dashes for the skill name.")
            root = auth.home() / "skills"
            path = inside(root, name, exists=False)
            require(path.parent == root.resolve() and not path.is_symlink(), "Invalid skill folder.")
            target = path / "SKILL.md"
            require(not target.is_symlink(), "A linked skill cannot be edited here.")
            if data.get("remove"):
                require(data.get("confirm") is True, "Confirm removal.")
                try:
                    target.unlink()
                except FileNotFoundError:
                    raise WorkbenchError("Skill not found.", 404) from None
            else:
                text = data.get("text")
                require(isinstance(text, str) and 0 < len(text.encode()) <= 1_000_000,
                  "Skill text is empty or too large.")
                require(not target.exists() or data.get("replace") is True,
                  "This skill exists. Confirm replacement.", 409)
                osutil.atomic_write_text(target, text)
            return {"ok": True}
        if action == "repair-config":
            require(data.get("confirm") is True and self.config_problem(), "Only an invalid config can be reset here.")
            path = session.settings_path()
            backup = path.with_name(f"config.recovery-{time.time_ns()}.json")
            path.rename(backup)
            session.write_settings({})
            return {"backup": str(backup)}
        if action == "scripts":
            _, _, project = self.place(data)
            require(project, "Project scripts belong to a project; this conversation has none.", 409)
            return {"items": save_scripts(project, data.get("items"))}
        c, cwd = self.context(data)
        remote_cwd = _remotehost.is_remote(cwd)
        if action == "terminal":
            operation = data.get("action")
            if operation == "start":
                require(len(self.terminals) < 12,
                        "Close a terminal before opening another (maximum 12).", 409)
                command, name = data.get("command"), data.get("name")
                require(command is None or (isinstance(command, str) and len(command) <= 4000),
                        "A script is one command line of up to 4000 characters.")
                try:
                    term = Terminal(cwd, c.dir.name)
                except ValueError as exc:
                    raise WorkbenchError(str(exc), 409) from None
                term.name = str(name)[:60] if isinstance(name, str) else ""
                self.terminals[term.id] = term
                if command:
                    term.write(command.strip() + "\r")
                return term.read()
            term = self.terminals.get(data.get("id"))
            require(term and term.owner == c.dir.name, "No such terminal in this session.", 404)
            if operation == "input":
                require(isinstance(data.get("text"), str), "Terminal input must be text.")
                term.write(data["text"])
            elif operation == "resize":
                term.resize(_safe_int(data.get("rows"), 30, "rows"), _safe_int(data.get("cols"), 100, "cols"))
            elif operation == "close":
                term.close()
                self.terminals.pop(term.id)
            else:
                raise WorkbenchError("Unknown terminal operation.")
            return {"ok": True}
        if action == "open-folder":
            from umivo import server as _server
            if _server._cloud_mode():
                raise WorkbenchError("Not available in cloud mode.", 403)
            if remote_cwd:
                raise WorkbenchError("Not available in SSH workspaces.", 409)
            if sys.platform == "win32":
                try:
                    os.startfile(str(cwd))
                except OSError:
                    raise WorkbenchError("Could not open this folder.", 409) from None
            else:
                run(cwd, ["/usr/bin/open", str(cwd)] if sys.platform == "darwin" else ["xdg-open", str(cwd)])
            return {"ok": True}
        if action == "editor":
            from umivo import server as _server
            if _server._cloud_mode():
                raise WorkbenchError("Not available in cloud mode.", 403)
            if remote_cwd:
                raise WorkbenchError("Not available in SSH workspaces.", 409)
            editor = data.get("editor") or "code"
            require(editor in ("code", "cursor", "windsurf", "zed"), "Choose a supported editor.")
            target = inside(cwd, data.get("path") or ".")
            line = _safe_int(data.get("line"), 1, "line")
            exe = osutil.resolve_executable(editor)
            args = [exe, str(target)]
            if target.is_file() and editor != "zed":
                args = [exe, "--goto", f"{target}:{max(1, line)}"]
            run(cwd, args)
            return {"ok": True}
        if action in ("save-as", "promote"):
            from umivo import server as _server
            if remote_cwd:
                raise WorkbenchError("Not available in SSH workspaces.", 409)
            self.idle_folder(cwd)
            source = inside(cwd, data.get("path") or ".")
            raw = data.get("destination")
            is_abs = isinstance(raw, str) and (raw.startswith(("~", "/")) or Path(raw).is_absolute())
            require(is_abs, "Choose an absolute destination path.")
            target = Path(raw).expanduser().resolve()
            sandbox_root = _server._cloud_sandbox_root()
            if sandbox_root is not None and (
                not (target == sandbox_root or sandbox_root in target.parents)
                or _server._is_cloud_reserved_folder(target, sandbox_root)
            ):
                raise WorkbenchError("That destination is outside your cloud workspace.", 403)
            require(not target.exists(),
              "The destination already exists. Choose a new name; nothing was overwritten.", 409)
            require(target.parent.is_dir(), "The destination's parent folder does not exist.")
            require(target != source and source not in target.parents, "Choose a destination outside the source.")
            if action == "promote":
                require(session.project_path(session.info(c.dir)) is None,
                  "Only No project workspaces can be moved here.")
                require(source == cwd, "Move the whole workspace, not a subdirectory.")
            if action == "promote" and data.get("move"):
                self.idle_folder(cwd, terminals=True)
                require(data.get("confirm") is True, "Confirm moving the files; the old conversation stays in place.")
                refs = [s for s in all_records() + all_records(True)
                        if _matches_local_dir(s.get("cwd"), cwd)]
                require(len(refs) == 1, "This workspace is shared with another conversation or Trash entry. "
                        "Copy it instead, so the other conversation keeps its files.", 409)
                require(not (cwd / ".git").is_file(), "This is a linked worktree. Manage its location in Git instead.")
                shutil.move(str(cwd), str(target))
                cwd.mkdir(parents=True, exist_ok=True)
                self.hub.list_project(str(target), True)
                return {"path": str(target), "needs_trust": True, "original_kept": False}
            # Never follow links out of the selected tree while exporting an artifact.
            if source.is_dir():
                shutil.copytree(source, target, symlinks=True, ignore=shutil.ignore_patterns(".git"))
            else:
                shutil.copy2(source, target)
            if action == "promote":
                # Preserve the old working directory/context. The new project gets a fresh conversation.
                self.hub.list_project(str(target), True)
                return {"path": str(target), "needs_trust": True, "original_kept": True}
            return {"path": str(target)}
        if action == "git":
            self.idle_folder(cwd)
            operation = data.get("action")
            if operation == "init":
                try:
                    out = git(cwd, "init", "-b", "main")
                except WorkbenchError:
                    out = git(cwd, "init")
                default_name, default_email = _default_git_identity()
                for key, fallback in (("user.name", default_name), ("user.email", default_email)):
                    try:
                        val = git(cwd, "config", "--get", key).strip()
                    except WorkbenchError:
                        val = ""
                    if not val:
                        try:
                            git(cwd, "config", key, fallback)
                        except WorkbenchError:
                            pass
                return {"output": out or "Initialized Git repository."}
            root = git_root(cwd)
            paths = data.get("paths") or []
            require(isinstance(paths, list) and all(isinstance(p, str) for p in paths), "Invalid paths.")
            paths = [_git_relpath(root, git_entry(root, p)) for p in paths]
            ref = str(data.get("branch") or "")
            if operation in ("stage", "unstage", "discard"):
                require(paths, "Select at least one file.")
                if operation == "stage":
                    out = git(root, "add", "--", *paths)
                elif operation == "unstage":
                    try:
                        git(root, "rev-parse", "--verify", "HEAD")
                        out = git(root, "restore", "--staged", "--", *paths)
                    except WorkbenchError:
                        out = git(root, "rm", "--cached", "--", *paths)
                else:
                    require(data.get("confirm") is True, "Confirm discarding these unstaged changes.")
                    out = git(root, "restore", "--worktree", "--", *paths)
            elif operation in ("commit-all", "commit-push", "push-auto", "create-pr", "merge-back"):
                from umivo import gitflow
                out = ""
                require(operation == "commit-all" or data.get("confirm") is True, "Confirm the push.")
                if operation in ("commit-all", "commit-push"):
                    out = gitflow.commit_all(root, data.get("message"))
                if operation in ("commit-push", "push-auto"):
                    out += gitflow.push(root)
                if operation == "create-pr":
                    if isinstance(data.get("message"), str) and data["message"].strip():
                        out = gitflow.commit_all(root, data["message"])
                    return {**gitflow.create_pr(root, str(data.get("title") or ""), str(data.get("body") or "")),
                            "commit": out}
                if operation == "merge-back":
                    return gitflow.merge_back(root)
                return {"output": out}
            elif operation == "commit":
                message = data.get("message")
                require(isinstance(message, str) and message.strip(), "Write a commit message.")
                out = git(root, "commit", "-m", message[:10000], timeout=120)
            elif operation in ("remote-add", "remote-remove"):
                name = data.get("name", "")
                require(isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", name),
                        "Choose a valid remote name.")
                require(data.get("confirm") is True, "Confirm the remote configuration change.")
                if operation == "remote-add":
                    url = data.get("url", "")
                    require(isinstance(url, str) and (url.startswith("https://")
                            or re.fullmatch(r"[A-Za-z0-9_.-]+@[A-Za-z0-9_.-]+:[A-Za-z0-9_./-]+", url)),
                            "Use an HTTPS or user@host:repository Git URL.")
                    if url.startswith("https://"):
                        endpoint(url)
                    out = git(root, "remote", "add", name, url)
                else:
                    out = git(root, "remote", "remove", name)
            elif operation == "branch-delete":
                git(root, "check-ref-format", "--branch", ref)
                require(data.get("confirm") is True and not ref.startswith("-"), "Confirm deleting the merged branch.")
                out = git(root, "branch", "--delete", "--", ref)
            elif operation in ("fetch", "pull", "push"):
                from umivo import gitflow
                require(data.get("confirm") is True, "Confirm the remote operation.")
                extra = ["--ff-only"] if operation == "pull" else []
                if operation == "push" and data.get("upstream"):
                    remote = str(data["upstream"])
                    require(remote in git(root, "remote").splitlines() and not remote.startswith("-"),
                            "Choose a configured remote.")
                    branch = git(root, "branch", "--show-current").strip()
                    require(branch, "Switch to a branch before setting its upstream.")
                    require(not branch.startswith("-"), "Invalid branch name.")
                    extra = ["--set-upstream", "--", remote, branch]
                out = gitflow.run_with_linked_auth(root, [operation, *extra], timeout=120)
            elif operation in ("switch", "branch", "merge", "worktree-add"):
                git(root, "check-ref-format", "--branch", ref)
                require(not ref.startswith("-"), "Invalid branch.")
                if operation == "worktree-add":
                    if remote_cwd:              # a worktree lives on the local disk: not for a remote folder
                        raise WorkbenchError("Not available in SSH workspaces.", 409)
                    parent = auth.home() / "worktrees"
                    parent.mkdir(parents=True, exist_ok=True)
                    target = parent / (re.sub(r"[^A-Za-z0-9_.-]", "-", ref)[:60] + "-" + str(time.time_ns()))
                    out = git(root, "worktree", "add", "-b", ref, str(target))
                    self.hub.list_project(str(target), True)
                    return {"output": out, "path": str(target)}
                out = git(root, *({"switch": ["switch", ref], "branch": ["switch", "-c", ref],
                                  "merge": ["merge", "--no-edit", ref]}[operation]), timeout=120)
            elif operation == "worktree-remove":
                if remote_cwd:
                    raise WorkbenchError("Not available in SSH workspaces.", 409)
                raw = data.get("path")
                require(isinstance(raw, str), "Select a worktree.")
                target = Path(raw).resolve()
                worktrees = git_status(root)["worktrees"]
                require(any(Path(w["worktree"]).resolve() == target for w in worktrees), "Unknown worktree.")
                require(target != root, "Cannot remove the current worktree.")
                require(data.get("confirm") is True, "Confirm removing the clean worktree.")
                self.idle_folder(target, terminals=True)
                require(not any(_matches_local_dir(s.get("cwd"), target) for s in all_records()),
                        "Move active conversations to Trash before removing their worktree.", 409)
                out = git(root, "worktree", "remove", "--", str(target))
            elif operation in ("stash", "stash-pop"):
                out = git(root, "stash", *(["push", "-u"] if operation == "stash" else ["pop"]))
            else:
                raise WorkbenchError("Unknown Git operation.")
            return {"output": out}
        raise WorkbenchError("Not found.", 404)

    def terminals_running(self) -> bool:
        return any(t.process.poll() is None for t in list(self.terminals.values()))

    def close(self) -> None:
        for term in list(self.terminals.values()):
            term.close()
