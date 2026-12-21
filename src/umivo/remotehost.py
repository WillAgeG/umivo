from __future__ import annotations

import re
import secrets
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import Any, Optional

from umivo.runtime import osutil
from umivo.runtime.remote import RemoteError, parse, shq, ssh_argv, trimmed, ssh_failed

_cache_lock = threading.Lock()
_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_PROG_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9._-]*$")
_login_paths: dict[str, str] = {}     # login PATH per host, for run() (fetched once, by probe when it ran first)

_probes: dict[str, dict[str, str]] = {}   # the last probe result per host, for git_root and the context block

@dataclass(frozen=True)
class RemoteFile:
    """A file on the remote, as server.linked_file() returns for a remote session: host + absolute path."""
    host: str
    path: str

    @property
    def name(self) -> str:
        return Path(self.path).name

    @property
    def suffix(self) -> str:
        return Path(self.path).suffix

    def __str__(self) -> str:
        return f"{self.host}:{self.path}"

def canonical(host: str, path: str) -> str:
    """HOST:/abs/path, the session's cwd string: no trailing slash, and / itself is refused (Path('host:/') would
    collapse to 'host:')."""
    path = path.rstrip("/")
    if not path:
        raise ValueError("choose a folder below / (a session cannot work in the remote root)")
    return f"{host}:{path}"

def is_remote(cwd: Any) -> bool:
    """Whether *cwd* is a remote location. Local cwds are always absolute, so a cwd that parses as
    HOST:/… is remote."""
    s = str(cwd)
    # On Windows a drive prefix also looks like HOST:PATH; never route a local drive to SSH.
    if s.startswith("/") or (osutil.IS_WINDOWS and PureWindowsPath(s).drive):
        return False
    try:
        parse(s)
    except ValueError:
        return False
    return True

def known_host(host: str) -> dict[str, str]:
    """The last probe result for *host* ({} when it was never probed in this process)."""
    with _cache_lock:
        return dict(_probes.get(host) or {})


def _reap_timed_out(proc: subprocess.Popen[Any], *, graceful: bool = False) -> None:
    if graceful:
        osutil.kill_process_tree(proc, graceful=True)
        try:
            proc.wait(timeout=2)
            return
        except subprocess.TimeoutExpired:
            pass
    osutil.kill_process_tree(proc, graceful=False)
    try:
        proc.wait(timeout=2)
    except (subprocess.TimeoutExpired, OSError):
        pass


def call(host: str, script: str, *, timeout: float = 30) -> subprocess.CompletedProcess:
    """One `ssh HOST sh -s` with *script* on stdin; stdout and stderr kept separate. Data always travels through
    the script itself (never after it: `sh -s` reads its whole stdin as commands, so trailing data is the dash
    read-ahead trap). Raises RemoteError when ssh cannot reach the host (exit 255) or does not answer in time."""
    try:
        proc = subprocess.Popen(ssh_argv(host) + ["sh -s"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, **osutil.popen_group_kwargs())
    except FileNotFoundError:
        raise RemoteError("ssh is not installed or not on PATH") from None
    try:
        out, err = proc.communicate(script.encode("utf-8"), timeout=timeout)
    except subprocess.TimeoutExpired:
        _reap_timed_out(proc, graceful=False)
        raise RemoteError(f"no answer from {host} within {timeout:g}s") from None
    if proc.returncode == 255:
        raise ssh_failed(err, host)
    return subprocess.CompletedProcess([host], proc.returncode, stdout=out, stderr=err)

def _probe_script(token: str, raw_path: str) -> str:
    return (
        f"t={token}\n"
        "p() { printf '%s %s %s\\n' \"$t\" \"$1\" \"$2\"; }\n"
        f"r={shq(raw_path)}\n"
        "case \"$r\" in\n"
        "  ''|\"~\") d=$HOME ;;\n"
        "  \"~\"/*) d=$HOME/${r#\\~/} ;;\n"
        "  /*) d=$r ;;\n"
        "  *) d=$HOME/$r ;;\n"
        "esac\n"
        "if ! cd -P \"$d\" 2>/dev/null; then printf '%s missing\\n' \"$t\"; exit 0; fi\n"
        "p path \"$(pwd -P)\"\n"
        "p user \"$(id -un 2>/dev/null || whoami)\"\n"
        "p home \"$HOME\"\n"
        "p os \"$(uname -s)\"\n"
        "p release \"$(uname -r)\"\n"
        "p machine \"$(uname -m)\"\n"
        "p macos \"$(sw_vers -productVersion 2>/dev/null)\"\n"
        "p shell \"$SHELL\"\n"
        # PATH inside the remote's own login shell, so it matches what bash -lc commands will see
        "if command -v bash >/dev/null 2>&1; then L=bash; else L=sh; fi\n"
        f"\"$L\" -lc 't={token}; p() {{ printf \"%s %s %s\\n\" \"$t\" \"$1\" \"$2\"; }}; "
        "p bash \"$(command -v bash)\"; p git \"$(command -v git)\"; p gh \"$(command -v gh)\"; "
        "p login_path \"$PATH\"'\n"
        "p root \"$(git -c core.fsmonitor=false rev-parse --show-toplevel 2>/dev/null)\"\n"
    )

def probe(host: str, raw_path: str, timeout: float = 30) -> dict[str, str]:
    """What the remote can do, in one ssh call: the physical path of *raw_path* (must already exist), the user,
    system, shell, the paths of bash/git/gh as a login shell finds them, the login PATH and the git root.
    The last result per host is cached; the login PATH cache feeds run(). Raises RemoteError (with ssh's own
    stderr) when it fails."""
    token = secrets.token_hex(16)
    done = call(host, _probe_script(token, raw_path), timeout=timeout)
    data: dict[str, str] = {}
    for line in done.stdout.decode("utf-8", "replace").splitlines():
        if not line.startswith(token + " "):
            continue                            # noise printed by login files is not data
        key, _, value = line[len(token) + 1:].partition(" ")
        if key == "missing":
            raise RemoteError(f"no folder {raw_path} on {host}")
        data[key] = value
    if "path" not in data:
        if done.returncode != 0:
            raise RemoteError(trimmed(done.stderr) or f"probe of {host} failed")
        raise RemoteError(f"probe of {host} got no answer")
    result = {"host": host, **{k: data.get(k, "") for k in
                               ("path", "user", "home", "os", "release", "machine", "macos", "shell", "bash", "git",
                                "gh", "login_path", "root")}}
    with _cache_lock:
        _login_paths[host] = result["login_path"]
        _probes[host] = result
    return result

def run(host: str, cwd: str, argv: list[str], *, timeout: float = 20,
        env: Optional[dict[str, str]] = None) -> subprocess.CompletedProcess:
    """One remote command as a completed process, stdout and stderr kept separate: `cd "$1" || exit 125; shift;
    exec "$@"` with the host's login PATH (fetched once when probe did not run first) and *env* exported."""
    with _cache_lock:
        path = _login_paths.get(host)
    if path is None:
        path = _fetch_login_path(host, timeout)
        with _cache_lock:
            _login_paths[host] = path
    env_parts: list[str] = []
    for k, v in (env or {}).items():
        if not isinstance(k, str) or not _ENV_KEY_RE.fullmatch(k):
            raise ValueError(f"Invalid environment variable name: {k!r}")
        env_parts.append(f"{k}={shq(v)}; export {k}\n")
    env_lines = "".join(env_parts)
    args = " ".join(shq(a) for a in argv)
    token = secrets.token_hex(16)
    script = (f"f() {{\n  cd \"$1\" || exit 125\n  shift\n  PATH={shq(path)}; export PATH\n"
              f"  {env_lines}  exec \"$@\"\n}}\n"
              # a start token: anything the login files print lands in stdout before it and is dropped
              f"printf '%s\\n' {token}\n"
              f"f {shq(cwd)} {args}\n")
    try:
        proc = subprocess.Popen(ssh_argv(host) + ["sh -s"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, **osutil.popen_group_kwargs())
    except FileNotFoundError:
        raise RemoteError("ssh is not installed or not on PATH") from None
    try:
        out, err = proc.communicate(script.encode("utf-8"), timeout=timeout)
    except subprocess.TimeoutExpired:
        _reap_timed_out(proc, graceful=True)
        raise
    if proc.returncode == 255:
        raise ssh_failed(err, host)
    mark = (token + "\n").encode()
    at = out.find(mark)
    if at >= 0:                                    # drop the login files' noise up to and including the token
        out = out[at + len(mark):]
    return subprocess.CompletedProcess(argv, proc.returncode, stdout=out, stderr=err)

def _fetch_login_path(host: str, timeout: float = 20) -> str:
    token = secrets.token_hex(16)
    script = (f"if command -v bash >/dev/null 2>&1; then L=bash; else L=sh; fi\n"
              f"\"$L\" -lc 'printf \"%s %s\\n\" \"{token}\" \"$PATH\"'\n")
    done = call(host, script, timeout=timeout)
    for line in done.stdout.decode("utf-8", "replace").splitlines():
        if line.startswith(token + " "):
            return line[len(token) + 1:]
    raise RemoteError(f"could not read the login PATH on {host}" + (trimmed(done.stderr) and
                                                                    f": {trimmed(done.stderr)}"))

def unhost(text: str, host: str) -> tuple[str, str]:
    """A path as the page sends it back: ("local", "/abs") when it is the canonical HOST:/abs of this host,
    ("foreign", …) when it names another location in that same form, ("plain", …) otherwise. Only the canonical
    form is recognised (no / before the first :, exactly one / after it, and file is never a host), so file://
    URLs and relative names with a colon pass through untouched. One helper so every endpoint accepts the same
    forms: the server hands the page only canonical HOST:/abs paths for a remote session, and takes them back."""
    if ":" in text and not text.startswith("/"):
        head, _, rest = text.partition(":")
        if "/" not in head and head != "file" and rest.startswith("/") and not rest.startswith("//"):
            if head == host:
                return "local", rest
            return "foreign", text
    return "plain", text

def list_dir(host: str, base: str, folder: str, os_name: str, cap: int = 2000, timeout: float = 20) -> dict[str, Any]:
    """One ssh call: the entries of *folder* (a directory under the physical *base*), as the workbench's file
    panel shows them. Same semantics as the local listing: the type follows symlinks, symlink entries whose
    physical target leaves *base* are left out, .git is skipped, names with |, tab or newline are skipped rather
    than mis-parsed. One batched stat covers every entry (find -exec stat {} +); only symlinks pay a second stat
    of their target, for the size and mtime path.stat() would give."""
    flag, fmt, fmt2 = ("-f", "%N|%HT|%z|%m", "%z:%m") if os_name != "Linux" else ("-c", "%n|%F|%s|%Y", "%s:%Y")
    t = secrets.token_hex(16)
    script = (
        f"t={t}\n"
        "p() { printf '%s %s\\n' \"$t\" \"$1\"; }\n"
        f"b={shq(base)}\n"
        f"f={shq(folder)}\n"
        "cd -P \"$b\" 2>/dev/null || exit 0\n"
        f"[ -d \"$f\" ] || exit 0\n"
        f"cd -P \"$f\" 2>/dev/null || exit 0\n"
        f"find . -mindepth 1 -maxdepth 1 ! -name .git -exec env LC_ALL=C stat {flag} {shq(fmt)} {{}} + | "
        "while IFS= read -r line; do\n"
        "  case \"$line\" in *'|'*'|'*'|'*'|'*) continue ;; esac\n"
        "  name=${line%%|*}; rest=${line#*|}\n"
        "  case \"$name\" in ./*) ;; *) continue ;; esac\n"   # a name with a newline: the split is not an entry
        "  typ=${rest%%|*}; rest=${rest#*|}\n"
        "  sz=${rest%%|*}; mt=${rest#*|}\n"
        "  n=${name#./}\n"
        "  case \"$n\" in *'|'*|*'\t'*) continue ;; esac\n"
        "  case \"$typ\" in *[Ll]ink*) li=1 ;; *) li=0 ;; esac\n"
        "  if [ \"$li\" = 1 ]; then\n"
        "    rf=$(readlink -f \"$n\" 2>/dev/null) || continue\n"
        "    case \"$rf\" in \"$b\"|\"$b\"/*) ;; *) continue ;; esac\n"
        f"    szmt=$(stat {flag} {shq(fmt2)} \"$rf\" 2>/dev/null) || continue\n"
        "    sz=${szmt%%:*}; mt=${szmt#*:}\n"
        "  fi\n"
        "  case \"$sz\" in ''|*[!0-9]*) continue ;; esac\n"
        "  [ -d \"$n\" ] && ty=d || ty=f\n"
        "  p \"$n|$ty|$sz|$mt|$li\"\n"
        "done\n")
    done = call(host, script, timeout=timeout)
    rows = []
    for line in done.stdout.decode("utf-8", "replace").splitlines():
        if not line.startswith(t + " "):
            continue
        fields = line[len(t) + 1:].split("|")
        if len(fields) != 5:
            continue                            # a name with a newline: skipped, not mis-parsed
        name, ty, sz, mt, li = fields
        if not sz.isdigit():
            continue
        rows.append({"name": name, "path": f"{host}:{folder}/{name}", "directory": ty == "d",
                     "bytes": int(sz), "modified": float(mt), "symlink": li == "1"})
    rows.sort(key=lambda r: (not r["directory"], r["name"].lower()))
    return {"items": rows[:cap], "cut": len(rows) >= cap}

FILE_CAP = 20000                          # the @ completion listing's cap, as the local walks have

def list_files(host: str, path: str, timeout: float = 10, cap: Optional[int] = None) -> list[str]:
    """The files of a remote folder for @ completion: git's own list where there is one, else one find call
    (token-prefixed lines, so login-file noise never comes back as a file name; capped at *cap* + 1 names)."""
    cap = max(0, int(FILE_CAP if cap is None else cap))
    try:
        # NUL delimiters preserve names that Git otherwise quotes (tabs, quotes, backslashes), as the local
        # FileIndex does since f483cc0.
        result = run(host, path, ["git", "-c", "core.fsmonitor=false",
                                  "ls-files", "-z", "--cached", "--others", "--exclude-standard"], timeout=timeout)
        if result.returncode == 0:
            return [f for f in result.stdout.decode("utf-8", errors="replace").split("\0") if f][:cap]
    except (RemoteError, subprocess.TimeoutExpired):
        pass
    t = secrets.token_hex(16)
    script = (f"t={t}\n"
              "p() { printf '%s %s\\n' \"$t\" \"$1\"; }\n"
              f"cd -P {shq(path)} 2>/dev/null || exit 0\n"
              f"find . -type f -not -path '*/.*' -not -path '*/node_modules/*' -not -path '*/__pycache__/*' | "
              f"head -n {cap + 1} | "
              "while IFS= read -r n; do p \"${n#./}\"; done\n")
    done = call(host, script, timeout=timeout + 5)
    return [line[len(t) + 1:] for line in done.stdout.decode("utf-8", errors="replace").splitlines()
            if line.startswith(t + " ")][:cap]

def list_folders(host: str, raw: str, timeout: float = 20) -> tuple[list[str], str]:
    """The folder names inside *raw* on the remote (the probe's ~ rules: empty or ~ is $HOME, ~/x is $HOME/x,
    a relative path is under $HOME), and the physical folder listed. One ssh call; the names are NUL-separated,
    so every name comes back exactly. Raises RemoteError with the add path's messages when it cannot."""
    token = secrets.token_hex(16)
    script = (f"t={token}\n"
              f"r={shq(raw)}\n"
              "case \"$r\" in\n"
              "  ''|\"~\") d=$HOME ;;\n"
              "  \"~\"/*) d=$HOME/${r#\\~/} ;;\n"
              "  /*) d=$r ;;\n"
              "  *) d=$HOME/$r ;;\n"
              "esac\n"
              "if [ ! -d \"$d\" ]; then printf '%s missing %s\\n' \"$t\" \"$d\"; exit 0; fi\n"
              "if ! ls \"$d\" >/dev/null 2>&1; then printf '%s unreadable\\n' \"$t\"; exit 0; fi\n"
              "printf '%s ok %s\\n' \"$t\" \"$(cd -P \"$d\" && pwd -P)\"\n"
              "for e in \"$d\"/* \"$d\"/.[!.]* \"$d\"/..?*; do\n"
              "  [ -d \"$e\" ] || continue\n"
              "  printf '%s\\0' \"${e##*/}\"\n"
              "done\n"
              "printf '%s end\\n' \"$t\"\n")
    done = call(host, script, timeout=timeout)
    out = done.stdout
    ok_line = (token + " ok ").encode()
    missing_line = (token + " missing ").encode()
    end_mark = (token + " end\n").encode()   # the names before it are NUL-terminated: no leading newline
    ok_at = out.find(ok_line)
    if ok_at >= 0:
        line_end = out.find(b"\n", ok_at)
        if line_end < 0:
            raise RemoteError(f"listing folders on {host} returned truncated output")
        shown = out[ok_at + len(ok_line):line_end].decode("utf-8", "replace")
        end_at = out.rfind(end_mark)
        body = out[line_end + 1:end_at] if end_at > line_end else b""
        names = [n for n in body.decode("utf-8", "replace").split("\0") if n]
        names.sort(key=str.casefold)
        return names, shown
    if missing_line in out:
        raise RemoteError(f"no folder {raw} on {host}")   # the add path's message: what the person wrote
    if (token + " unreadable").encode() in out:
        raise RemoteError(f"folder {raw} on {host} cannot be read")
    raise RemoteError(trimmed(done.stderr) or f"listing folders on {host} failed")

def read_path(host: str, path: str, limit: int, timeout: Optional[float] = None, head: bool = False) -> bytes:
    """The contents of *path* (absolute, on the remote), checked for size before anything is transferred: at most
    *limit* bytes, and only a regular file. Raises RemoteError with a person-readable reason otherwise. With *head*,
    the first *limit* bytes of a regular file of any size."""
    limit = max(0, int(limit))
    t = secrets.token_hex(16)
    script = (f"t={t}\n"
              "p() { printf '%s %s %s\\n' \"$t\" \"$1\" \"$2\"; }\n"
              f"f={shq(path)}\n"
              "[ -f \"$f\" ] || { p missing; exit 0; }\n"
              + ("" if head else
                 "s=$(wc -c < \"$f\" | tr -d ' ')\n"
                 f"[ \"$s\" -le {limit} ] 2>/dev/null || {{ p big \"$s\"; exit 0; }}\n") +
              "p data\n"
              + (f"head -c {limit} \"$f\"\n" if head else "cat \"$f\"\n") +
              "printf '\\n%s end\\n' \"$t\"\n")
    if timeout is None:
        timeout = 30 + limit // 1_000_000
    done = call(host, script, timeout=timeout)
    out = done.stdout
    start_mark = (t + " data \n").encode()        # the status line carries a trailing space from the printf
    end_mark = ("\n" + t + " end\n").encode()
    start = out.find(start_mark)
    end = out.rfind(end_mark)
    if start < 0 or end < 0:
        if (t + " missing").encode() in out:
            raise RemoteError(f"no such file on {host}: {path}")
        if (t + " big ").encode() in out:
            raise RemoteError(f"file too large on {host}: {path}")
        raise RemoteError(trimmed(done.stderr) or f"reading {path} on {host} failed")
    return out[start + len(start_mark):end]

def resolve_path(host: str, root: str, raw: str, timeout: float = 20) -> tuple[str, str]:
    """The physical absolute path of *raw* (absolute, or relative to the physical *root*) on the remote:
    ("ok", path), ("missing", "") or ("outside", resolved). Symlinks are followed (readlink -f, falling back to
    cd -P for directories)."""
    t = secrets.token_hex(16)
    script = (f"t={t}\n"
              "p() { printf '%s %s %s\\n' \"$t\" \"$1\" \"$2\"; }\n"
              f"b={shq(root)}\n"
              f"r={shq(raw)}\n"
              "case \"$r\" in /*) x=$r ;; *) x=$b/$r ;; esac\n"
              "[ -e \"$x\" ] || [ -L \"$x\" ] || { p missing; exit 0; }\n"
              "rf=$(readlink -f \"$x\" 2>/dev/null)\n"
              "if [ -z \"$rf\" ]; then\n"
              "  if [ -L \"$x\" ]; then p missing; exit 0; fi\n"   # no readlink -f: a final symlink is refused
              "  if [ -d \"$x\" ]; then rf=$(cd -P \"$x\" 2>/dev/null && pwd -P); "   # directories resolve physically
              "    [ -n \"$rf\" ] || { p missing; exit 0; };\n"
              "  else d=$(dirname \"$x\"); pd=$(cd -P \"$d\" 2>/dev/null && pwd -P) || { p missing; exit 0; };\n"
              "    rf=\"$pd/$(basename \"$x\")\";\n"
              "  fi\n"
              "fi\n"
              "[ -n \"$rf\" ] || { p missing; exit 0; }\n"
              "case \"$rf\" in \"$b\"|\"$b\"/*) p ok \"$rf\" ;; *) p outside \"$rf\" ;; esac\n")
    done = call(host, script, timeout=timeout)
    for line in done.stdout.decode("utf-8", "replace").splitlines():
        if line.startswith(t + " "):
            key, _, value = line[len(t) + 1:].partition(" ")
            return key, value
    raise RemoteError(f"resolving {raw} on {host} failed")

_remote_which: dict[str, str] = {}   # host:program -> absolute path as the login shell finds it

def which(host: str, name: str) -> str:
    """The absolute path of *name* as the remote's login shell finds it ("" when missing); cached per host. Only
    answers from a command that ran are cached: a RemoteError is a transient failure, asked again next time. The
    answer is token-prefixed, so login-file noise is never mistaken for a path."""
    if not isinstance(name, str) or not _PROG_NAME_RE.fullmatch(name):
        raise ValueError(f"Invalid program name: {name!r}")
    key = f"{host}:{name}"
    with _cache_lock:
        if key in _remote_which:
            return _remote_which[key]
    info = known_host(host)
    result = info.get(name) if info else None
    if result is None:
        token = secrets.token_hex(16)
        script = ("if command -v bash >/dev/null 2>&1; then L=bash; else L=sh; fi\n"
                  f"\"$L\" -lc 'printf \"%s %s\\n\" \"{token}\" \"$(command -v {name})\"'\n")
        try:
            done = call(host, script, timeout=10)
        except RemoteError:
            return ""                             # not cached: the next caller asks again
        result = ""
        if done.returncode == 0:
            for line in done.stdout.decode("utf-8", "replace").splitlines():
                if line.startswith(token + " "):
                    result = line[len(token) + 1:]
                    break
        else:
            return ""                             # the login shell failed: ask again next time
    with _cache_lock:
        _remote_which[key] = result
    return result

def resolve_roots(host: str, workdir: str, raw: str, roots: list[str], timeout: float = 20) -> tuple[str, str]:
    """resolve_path against several allowed roots: *raw* relative to *workdir* (or absolute), resolved physically
    and checked against every root (the remote workdir, the remote session directory, /tmp — what reply links may
    point at). Each root is resolved with cd -P first, so /tmp matches /private/tmp and a $HOME behind a symlink
    matches its physical self; roots that do not exist are left as written. ("ok", path) / ("missing", "") /
    ("outside", "")."""
    t = secrets.token_hex(16)
    resolved = ""
    for i, r in enumerate(roots):
        resolved += (f"b{i}=$(cd -P {shq(r)} 2>/dev/null && pwd -P); [ -n \"$b{i}\" ] || b{i}={shq(r)}\n")
    allowed = "|".join(f"\"$b{i}\"|\"$b{i}\"/*" for i in range(len(roots)))
    script = (f"t={t}\n"
              "p() { printf '%s %s %s\\n' \"$t\" \"$1\" \"$2\"; }\n"
              f"w={shq(workdir)}\n"
              f"r={shq(raw)}\n"
              "case \"$r\" in /*) x=$r ;; *) x=$w/$r ;; esac\n"
              + resolved +
              "[ -e \"$x\" ] || [ -L \"$x\" ] || { p missing; exit 0; }\n"
              "rf=$(readlink -f \"$x\" 2>/dev/null) || rf=$(cd -P \"$x\" 2>/dev/null && pwd -P)\n"
              "[ -n \"$rf\" ] || { p missing; exit 0; }\n"
              "[ -f \"$rf\" ] || { p missing; exit 0; }\n"
              f"case \"$rf\" in {allowed}) p ok \"$rf\" ;; *) p outside ;; esac\n")
    done = call(host, script, timeout=timeout)
    for line in done.stdout.decode("utf-8", "replace").splitlines():
        if line.startswith(t + " "):
            key, _, value = line[len(t) + 1:].partition(" ")
            return key, value
    raise RemoteError(f"resolving {raw} on {host} failed")

def file_size(host: str, path: str, timeout: float = 20) -> int:
    """The size in bytes of a regular file on the remote (checked there, before anything is transferred);
    raises RemoteError when it is not one."""
    t = secrets.token_hex(16)
    script = (f"t={t}\n"
              "p() { printf '%s %s %s\\n' \"$t\" \"$1\" \"$2\"; }\n"
              f"f={shq(path)}\n"
              "[ -f \"$f\" ] || { p missing; exit 0; }\n"
              "p size \"$(wc -c < \"$f\" | tr -d ' ')\"\n")
    done = call(host, script, timeout=timeout)
    for line in done.stdout.decode("utf-8", "replace").splitlines():
        if line.startswith(t + " size "):
            parts = line.split()
            if len(parts) >= 3 and parts[2].isdigit():
                return int(parts[2])
            break
        if line.startswith(t + " missing"):
            break
    raise RemoteError(f"no such file on {host}: {path}")

def _framed(host: str, script: str, timeout: float = 20) -> list[tuple[str, bytes]]:
    """Run *script* (which prints `TOKEN F <path>` / content / `TOKEN E` frames) and parse its frames."""
    token = secrets.token_hex(16)
    done = call(host, f"t={token}\n" + script, timeout=timeout)
    entries: list[tuple[str, bytes]] = []
    current: Optional[str] = None
    buf: list[bytes] = []
    for line in done.stdout.split(b"\n"):
        if line.startswith((token + " F ").encode()):
            if current is not None:
                entries.append((current, b"\n".join(buf)))
            current = line[len(token) + 3:].decode("utf-8", "replace")
            buf = []
        elif line == (token + " E").encode():
            if current is not None:
                entries.append((current, b"\n".join(buf)))
                current, buf = None, []
        elif current is not None:
            buf.append(line)
    if current is not None:
        entries.append((current, b"\n".join(buf)))
    return entries

def read_first_of(host: str, dirs: list[str], names: tuple[str, ...], timeout: float = 20,
                  limit: int = 160_001) -> list[tuple[str, bytes]]:
    """In each of *dirs*, the first of *names* that exists, with its contents, in one ssh call. Missing files are
    left out. Each file is read capped at *limit* bytes (4 × the context block's default max_chars + 1): the
    block truncates long files anyway, so no call transfers more than it can show."""
    limit = max(0, int(limit))
    script = ("p() { printf '%s F %s\\n' \"$t\" \"$1\"; }\n"
              "one() { d=$1; shift; for n in \"$@\"; do if [ -f \"$d/$n\" ]; then p \"$d/$n\"; "
              f"head -c {limit} \"$d/$n\"; "
              "printf '\\n%s E\\n' \"$t\"; return; fi; done; }\n")
    for d in dirs:
        script += f"one {shq(d)} {' '.join(shq(n) for n in names)}\n"
    return _framed(host, script, timeout)

FOLDER_SKIP = ("node_modules", "venv", "env", "virtualenv", "dist", "build", "target", "out",
                "coverage", "vendor", "__pycache__")

def folder_index(host: str, budget: int = 20000, timeout: float = 30) -> list[str]:
    """The host's folder index: every folder under $HOME, breadth-first by depth. One find per depth, each capped
    by what is left of the budget, so one huge branch cannot starve the shallow ones. The prune rules (hidden
    names, Paseo's skip names, any name with a newline) apply at every level: with -mindepth alone, find never
    tests the levels above the requested one, so their prunes would not apply. Symlinks are never followed
    (find's -type d does not traverse them). Depth <= 8. Paths come back relative to $HOME (the caller joins
    them)."""
    budget = max(0, int(budget))
    prune = " -o ".join(f"-name {shq(n)}" for n in FOLDER_SKIP)
    script = (
        f"left={budget}\n"
        "cd \"$HOME\" || exit 0\n"
        "d=1\n"
        "nl='\n'\n"
        "while [ $d -le 8 ] && [ $left -gt 0 ]; do\n"
        f"  out=$(find . -maxdepth $d \\( -name '.?*' -o {prune} -o -name \"*$nl*\" \\) -prune "
        "-o -type d -print 2>/dev/null | awk -F/ -v d=$d 'NF-1 == d' | head -n $left)\n"
        "  if [ -n \"$out\" ]; then printf '%s\\n' \"$out\"; fi\n"
        "  [ -n \"$out\" ] && left=$((left - $(printf '%s\\n' \"$out\" | wc -l | tr -d ' ')))\n"
        "  d=$((d + 1))\n"
        "done\n")
    done = call(host, script, timeout=timeout)
    return [line[2:] for line in done.stdout.decode("utf-8", "replace").splitlines()
            if line.startswith("./")]

def create_folder(host: str, parent: str, name: str, timeout: float = 20) -> str:
    """Create *name* inside *parent* on the remote (the probe's ~ rules) and return its absolute path.
    Raises RemoteError with the create path's messages."""
    token = secrets.token_hex(16)
    script = (f"t={token}\n"
              f"p={shq(parent)}\n"
              f"n={shq(name)}\n"
              "case \"$p\" in\n"
              "  ''|\"~\") d=$HOME ;;\n"
              "  \"~\"/*) d=$HOME/${p#\\~/} ;;\n"
              "  /*) d=$p ;;\n"
              "  *) d=$HOME/$p ;;\n"
              "esac\n"
              "if [ ! -d \"$d\" ]; then printf '%s missing-parent %s\\n' \"$t\" \"$d\"; exit 0; fi\n"
              "if [ -e \"$d/$n\" ]; then printf '%s exists %s\\n' \"$t\" \"$d/$n\"; exit 0; fi\n"
              "if ! mkdir \"$d/$n\" 2>/dev/null; then err=$(mkdir \"$d/$n\" 2>&1 | head -c 200); "
              "printf '%s failed %s\\n' \"$t\" \"$err\"; exit 0; fi\n"
              "printf '%s ok %s\\n' \"$t\" \"$(cd -P \"$d/$n\" && pwd -P)\"\n")
    done = call(host, script, timeout=timeout)
    out = done.stdout.decode("utf-8", "replace")
    for line in out.splitlines():
        if line.startswith(token + " ok "):
            return line[len(token) + 4:]
        if line.startswith(token + " missing-parent "):
            raise RemoteError(f"{parent} does not exist.")
        if line.startswith(token + " exists "):
            raise RemoteError(f"{line[len(token) + 8:]} already exists.")
        if line.startswith(token + " failed "):
            raise RemoteError(f"{parent}/{name} cannot be created: {line[len(token) + 8:].strip() or 'mkdir failed'}.")
    raise RemoteError(trimmed(done.stderr) or f"creating {parent}/{name} on {host} failed")

def list_skills(host: str, dirs: list[str], limit: int = 8000, timeout: float = 20) -> list[tuple[str, bytes]]:
    """Every SKILL.md one level under each of *dirs*, its first *limit* bytes: the project's skills, one ssh call."""
    limit = max(0, int(limit))
    script = ("p() { printf '%s F %s\\n' \"$t\" \"$1\"; }\n"
              "s1() { for f in \"$1\"/*/SKILL.md; do [ -f \"$f\" ] || continue; p \"$f\"; "
              f"head -c {limit} \"$f\"; printf '\\n%s E\\n' \"$t\"; done; }}\n")
    for d in dirs:
        script += f"s1 {shq(d)}\n"
    return _framed(host, script, timeout)
