"""Built-in pre-execution safety guard for catastrophic shell commands.

Runs before every shell command (unless `safe_commands` is explicitly set to `false` in config.json), providing a
cross-platform safety net on macOS, Linux, and Windows. Normal project operations (e.g. `rm -rf ./dist`,
`rm -rf /tmp/foo`, `echo "rm -rf /"`) stay allowed.
"""
from __future__ import annotations

import os
import re
import shlex
from pathlib import Path

_POSIX_SYSTEM_ROOTS = frozenset({
    "/", "/bin", "/boot", "/dev", "/etc", "/home", "/lib", "/lib64", "/opt",
    "/proc", "/root", "/sbin", "/sys", "/usr", "/var",
    "/private/etc", "/private/var", "/usr/bin", "/usr/sbin", "/usr/lib", "/usr/lib64",
    "/applications", "/library", "/system", "/users", "/volumes",
})
_PROTECTED_HOME_SUBDIRS = frozenset({".ssh", ".aws", ".gnupg", ".kube", ".umivo"})
_WIN_SYSTEM_ROOTS = frozenset({
    "windows", "program files", "program files (x86)", "programdata",
    "users", "system volume information", "recovery", "boot", "perflogs",
})
_WIN_ENV_ROOTS = frozenset({
    "%systemroot%", "%windir%", "%programfiles%", "%programfiles(x86)%",
    "%programdata%", "%userprofile%", "%homedrive%", "%systemdrive%",
    "$env:systemroot", "$env:windir", "$env:programfiles",
    "$env:programdata", "$env:userprofile", "$env:homedrive", "$env:systemdrive",
})
_PRIV_WRAPPERS = frozenset({"sudo", "doas", "runas"})
_SHELL_WRAPPERS = _PRIV_WRAPPERS | frozenset({"env", "command", "builtin", "nohup", "nice", "time", "timeout", "stdbuf", "ionice"})
_SHELL_KEYWORDS = frozenset({"if", "then", "elif", "else", "do", "while", "until", "!", "&", "{", "(", "}", ")", "fi", "done", "esac"})
_WRAPPER_ARG_FLAGS: dict[str, frozenset[str]] = {
    "sudo": frozenset({"-u", "-g", "-p", "-h", "-C", "-T", "-r", "-t", "-D", "-R", "-U"}),
    "doas": frozenset({"-u", "-C"}),
    "runas": frozenset({"/user"}),
    "env": frozenset({"-u", "--unset", "-C", "--chdir", "-S", "--split-string", "-a", "--argv0"}),
    "nice": frozenset({"-n", "--adjustment"}),
    "timeout": frozenset({"-s", "--signal", "-k", "--kill-after"}),
    "stdbuf": frozenset({"-i", "-o", "-e"}),
    "ionice": frozenset({"-c", "-n", "-p", "-P", "-u"}),
}
_SUBSHELL_EXECUTABLES = frozenset({
    "sh", "sh.exe", "bash", "bash.exe", "zsh", "dash", "ksh", "fish", "su", "eval",
    "pwsh", "pwsh.exe", "powershell", "powershell.exe", "cmd", "cmd.exe",
})
_DISK_WIPE_TOOLS = frozenset({
    "mkfs", "mke2fs", "newfs", "fdisk", "sfdisk", "cfdisk", "parted", "wipefs", "blkdiscard", "diskpart",
})
_POWER_TOOLS = frozenset({"shutdown", "reboot", "halt", "poweroff", "stop-computer", "restart-computer"})
_DISKUTIL_DANGER = frozenset({
    "erasedisk", "erasevolume", "zerodisk", "randomdisk", "partitiondisk",
    "deletecontainer", "deletevolume", "reformat",
})
_WIN_REG_PREFIXES = ("hklm:", "hkcu:", "hkcr:", "hku:", "hkcc:", "hkey_", "registry::")

_FORK_BOMB_RE = re.compile(
    r":\s*\(\s*\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;?\s*:"
    r"|\b([A-Za-z_][A-Za-z0-9_]*)\s*\(\s*\)\s*\{\s*\1\s*\|\s*\1\s*&\s*\}\s*;\s*\1\b"
)
_RAW_DEV_PATH_PATTERN = (
    r"/+dev/(?:sd[a-z][0-9]*|hd[a-z][0-9]*|nvme[0-9]+n[0-9]+(?:p[0-9]+)?|vd[a-z][0-9]*|xvd[a-z][0-9]*|"
    r"disk[0-9]+(?:s[0-9]+)?|rdisk[0-9]+(?:s[0-9]+)?|mmcblk[0-9]+(?:p[0-9]+)?|loop[0-9]+(?:p[0-9]+)?|"
    r"md[0-9]+(?:p[0-9]+)?|dm-[0-9]+|mapper/[^\s;|&]+)"
)
_RAW_DEV_REDIRECT_RE = re.compile(
    rf"(?:^|[\s;|&])(?:[0-9]*>+|&>>?|>&)\s*{_RAW_DEV_PATH_PATTERN}\b", re.IGNORECASE
)
_WIN_DRIVE_RE = re.compile(r"^([a-z]):([\\/].*)?$", re.IGNORECASE)
_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=.*")
_DURATION_RE = re.compile(r"[0-9]+(?:\.[0-9]+)?[smhd]?")
_WIN_TOKEN_HINT_RE = re.compile(r"[A-Za-z]:\\|\\\\|HK(?:LM|CU|CR|U|CC):|\\\*|%[A-Za-z_]+%|\$env:", re.IGNORECASE)
_CMD_DEL_FLAG_RE = re.compile(r"^/(?:[sqfp]|a(?::[rshail\-]+)?)(?:/[sqfp])*$", re.IGNORECASE)
_CHMOD_NEG_MODE_RE = re.compile(r"^-[rwxXstugo]+$")
_GLOB_TAIL_RE = re.compile(r"/[^/]*[*?\[]+[^/]*$")


def _iter_unquoted(text: str, *, include_double: bool = False):
    """Yield (idx, ch, quote) for unescaped characters outside `'...'` (and outside `\"...\"` unless *include_double*)."""
    quote: str | None = None
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if quote == "'":
            if ch == "'":
                quote = None
        elif quote == '"':
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == '"':
                quote = None
            elif include_double:
                yield i, ch, quote
        else:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch in ("'", '"'):
                quote = ch
            else:
                yield i, ch, None
        i += 1


def _strip_group_delims(seg: str) -> str:
    """Strip outer/unbalanced subshell `(...)` and brace-group `{...}` delimiters outside quotes."""
    s = seg.strip()
    while s and s[0] in "({":
        closer = ")" if s[0] == "(" else "}"
        s = (s[1:-1] if s.endswith(closer) else s[1:]).strip()
    while s and s[-1] in ")}":
        opener = "(" if s[-1] == ")" else "{"
        if sum(1 if c == opener else -1 for _, c, _ in _iter_unquoted(s) if c in (opener, s[-1])) < 0:
            s = s[:-1].strip()
        else:
            break
    return s


def _split_segments(command: str) -> list[str]:
    """Split a shell command into top-level segments on ;, &&, ||, |, |&, &, and newlines (respecting quotes)."""
    segments: list[str] = []
    start = skip_until = 0
    n = len(command)

    def flush(end: int) -> None:
        seg = _strip_group_delims(command[start:end])
        if seg:
            segments.append(seg)

    for i, ch, _ in _iter_unquoted(command):
        if i < skip_until:
            continue
        if ch == "#" and (i == start or command[i - 1].isspace()):
            flush(i)
            nl = command.find("\n", i)
            start = skip_until = n if nl < 0 else nl + 1
        elif ch in (";", "\n"):
            flush(i)
            start = i + 1
        elif ch == "|":
            flush(i)
            start = skip_until = i + (2 if command[i + 1:i + 2] in ("|", "&") else 1)
        elif ch == "&":
            if command[i + 1:i + 2] == "&":
                flush(i)
                start = skip_until = i + 2
            elif (
                i > start
                and command[i - 1] not in (">", "<")
                and command[i + 1:i + 2] != ">"
                and command[start:i].strip()
            ):
                flush(i)
                start = i + 1
    if start < n:
        flush(n)
    return segments


def _extract_substitutions(command: str) -> list[str]:
    """Extract embedded `$(...)`, `<(...)`, `>(...)`, and backtick command substitutions outside single quotes."""
    out: list[str] = []
    skip_until, n = 0, len(command)
    for i, ch, quote in _iter_unquoted(command, include_double=True):
        if i < skip_until:
            continue
        if ch == "`":
            j = i + 1
            while j < n and command[j] != "`":
                j += 2 if (command[j] == "\\" and j + 1 < n) else 1
            if body := command[i + 1:j].strip():
                out.append(body)
            skip_until = j + 1
        elif ch in ("$", "<", ">") and command[i + 1:i + 2] == "(":
            if ch == "$" and command[i + 2:i + 3] == "(":
                skip_until = i + 3  # Arithmetic expansion $(( ... )), not command execution.
                continue
            if ch in ("<", ">") and quote is not None:
                continue
            depth, end = 1, n
            for rel, c, _ in _iter_unquoted(command[i + 2:]):
                if c == "(":
                    depth += 1
                elif c == ")":
                    depth -= 1
                    if depth == 0:
                        end = i + 2 + rel
                        break
            if body := command[i + 2:end].strip():
                out.append(body)
            skip_until = end + 1
    return out


def _tokenize(segment: str) -> list[str]:
    """Tokenize one shell segment without losing Windows backslashes or failing on unbalanced quotes."""
    posix_mode = not bool(_WIN_TOKEN_HINT_RE.search(segment))
    try:
        tokens = shlex.split(segment, posix=posix_mode)
    except ValueError:
        tokens = segment.split()
    if not posix_mode:
        tokens = [t[1:-1] if len(t) >= 2 and t[0] == t[-1] and t[0] in ("'", '"') else t for t in tokens]
    return tokens


def _base_cmd(token: str) -> str:
    clean = token.strip().strip("\"'")
    if "\\" in clean:
        clean = clean.rsplit("\\", 1)[-1]
    if "/" in clean:
        clean = clean.rsplit("/", 1)[-1]
    return clean.lower()


def _strip_wrappers_ex(tokens: list[str]) -> tuple[list[str], bool]:
    """Strip leading env assignments, shell keywords, and wrappers; return (remaining_tokens, saw_privilege_wrapper)."""
    i, privileged = 0, False
    n = len(tokens)
    while i < n:
        tok = tokens[i]
        if _ENV_ASSIGN_RE.match(tok):
            i += 1
            continue
        head = _base_cmd(tok)
        if head in _SHELL_KEYWORDS:
            i += 1
            continue
        if head in _SHELL_WRAPPERS:
            start_i = i
            is_priv = head in _PRIV_WRAPPERS
            i += 1
            arg_flags = _WRAPPER_ARG_FLAGS.get(head, frozenset())
            while i < n and (tokens[i].startswith("-") or (head == "runas" and tokens[i].startswith("/"))):
                flag = tokens[i]
                i += 1
                if flag == "--":
                    break
                if "=" not in flag and ":" not in flag and (flag in arg_flags or flag.lower() in arg_flags) and i < n:
                    i += 1
            if head == "timeout" and i < n and _DURATION_RE.fullmatch(tokens[i]):
                i += 1
            if is_priv:
                privileged = True
            elif i >= n:
                return tokens[start_i:], privileged  # Standalone `env` / `time` with no inner command.
            continue
        break
    return tokens[i:], privileged


def _strip_wrappers(tokens: list[str]) -> list[str]:
    return _strip_wrappers_ex(tokens)[0]


def _extract_subshell_scripts(tokens: list[str]) -> list[str]:
    """Extract nested command bodies from `sh -c`, `bash -lc`, `su -c`, `eval`, `powershell -Command`, or `cmd /c`."""
    if not tokens:
        return []
    head = _base_cmd(tokens[0])
    if head not in _SUBSHELL_EXECUTABLES:
        return []
    if head == "eval":
        body = " ".join(tokens[1:]).strip()
        return [body] if body else []
    for idx, arg in enumerate(tokens[1:], start=1):
        low = arg.lower()
        if head in ("cmd", "cmd.exe") and low in ("/c", "/k"):
            rest = " ".join(tokens[idx + 1:]).strip()
            return [rest] if rest else []
        if head in ("pwsh", "pwsh.exe", "powershell", "powershell.exe") and low in ("-c", "-command"):
            rest = " ".join(tokens[idx + 1:]).strip()
            return [rest] if rest else []
        if low in ("-c", "-lc", "-ec", "-xc", "--command") or (
            low.startswith("-") and not low.startswith("--") and "c" in low[1:]
        ):
            j = idx + 1
            while j < len(tokens):
                nxt = tokens[j]
                if nxt == "--":
                    j += 1
                    break
                if nxt.startswith("-") and nxt != "-":
                    j += 1
                    continue
                break
            return [tokens[j]] if j < len(tokens) else []
    return []


def _home_context() -> tuple[Path, tuple[Path, ...]]:
    home = Path.home().resolve()
    return home, tuple((home / sub).resolve() for sub in _PROTECTED_HOME_SUBDIRS)


def _is_dangerous_posix_path(raw: str, cwd: Path | None, home: Path | None = None,
                             protected_paths: tuple[Path, ...] | None = None) -> str | None:
    s = raw.strip().strip("\"'")
    if not s or s.startswith("-"):
        return None
    collapsed = re.sub(r"/+", "/", s) if s.startswith("/") else s
    low = collapsed.lower()
    if low in ("/", "/*", "/.", "/..") or (low.startswith("/") and _GLOB_TAIL_RE.fullmatch(low)):
        return f"root filesystem target {raw!r}"
    if s in ("~", "~/", "~/*", "$HOME", "${HOME}", "$HOME/", "$HOME/*", "${HOME}/", "${HOME}/*"):
        return f"home directory target {raw!r}"
    bare = _GLOB_TAIL_RE.sub("", low).rstrip("/") or ("/" if low.startswith("/") else "")
    if bare in _POSIX_SYSTEM_ROOTS:
        return f"system directory target {raw!r}"
    for protected in _PROTECTED_HOME_SUBDIRS:
        if any(s == f"{p}{protected}" or s.startswith(f"{p}{protected}/") for p in ("~/", "$HOME/", "${HOME}/")):
            return f"protected credential directory {raw!r}"

    if home is None or protected_paths is None:
        home, protected_paths = _home_context()
    expanded = collapsed
    for prefix in ("~/", "$HOME/", "${HOME}/"):
        if expanded.startswith(prefix):
            expanded = str(home / expanded[len(prefix):])
            break
    cleaned = _GLOB_TAIL_RE.sub("", expanded).rstrip("/*?") or ("/" if expanded.startswith("/") else "")
    if cleaned == "/":
        return f"root filesystem target {raw!r}"
    resolved: Path | None = None
    try:
        if cleaned.startswith("/"):
            resolved = Path(cleaned).resolve()
        elif cwd is not None and cleaned:
            resolved = (cwd / cleaned).resolve()
    except OSError:
        return None
    if resolved is not None:
        if resolved == Path("/"):
            return f"root filesystem target {raw!r}"
        if resolved == home:
            return f"home directory target {raw!r}"
        if (str(resolved).lower().rstrip("/") or "/") in _POSIX_SYSTEM_ROOTS:
            return f"system directory target {raw!r}"
        if any(resolved == p or p in resolved.parents for p in protected_paths):
            return f"protected credential directory {raw!r}"
    return None


def _collapse_win_parts(rest: str) -> list[str]:
    parts: list[str] = []
    for p in rest.split("\\"):
        if not p or p == ".":
            continue
        if p == "..":
            if parts:
                parts.pop()
        else:
            parts.append(p)
    return parts


def _is_dangerous_windows_path(raw: str) -> str | None:
    s = raw.strip().strip("\"'")
    if not s:
        return None
    low = re.sub(r"\\+", r"\\", s.lower().replace("/", "\\"))
    if low in ("\\", "\\*", "\\.", "\\..", "~", "~\\", "~\\*", "$home", "$home\\*", "$home\\"):
        return f"Windows root/home target {raw!r}"
    for env_root in _WIN_ENV_ROOTS:
        if low in (env_root, f"{env_root}\\", f"{env_root}\\*"):
            return f"Windows system/profile target {raw!r}"
        for protected in _PROTECTED_HOME_SUBDIRS:
            if low == f"{env_root}\\{protected}" or low.startswith(f"{env_root}\\{protected}\\"):
                return f"protected directory {raw!r}"
    if low.startswith(_WIN_REG_PREFIXES):
        return f"Windows registry target {raw!r}"
    m = _WIN_DRIVE_RE.match(low)
    if m:
        rest = (m.group(2) or "").strip("\\")
        parts = _collapse_win_parts(rest)
        if not parts or (len(parts) == 1 and parts[0] in ("*", "?", "*.*")):
            return f"Windows drive root target {raw!r}"
        if len(parts) == 1 and parts[0] in _WIN_SYSTEM_ROOTS:
            return f"Windows system folder {raw!r}"
        if len(parts) == 2 and parts[0] in _WIN_SYSTEM_ROOTS and any(c in parts[1] for c in ("*", "?")):
            return f"Windows system folder wildcard {raw!r}"
        if parts[0] == "users":
            if len(parts) == 2 or (len(parts) == 3 and any(c in parts[2] for c in ("*", "?"))):
                return f"Windows user profile root {raw!r}"
            if len(parts) >= 3 and parts[2] in _PROTECTED_HOME_SUBDIRS:
                return f"protected credential directory {raw!r}"
    return None


def _check_segment(segment: str, cwd: Path | None, home: Path, protected_paths: tuple[Path, ...],
                   depth: int = 0) -> str | None:
    if depth > 6:
        return "command nesting too deep to verify safely"
    if _RAW_DEV_REDIRECT_RE.search(segment):
        return "raw block device overwrite via shell redirection"

    tokens = _strip_wrappers(_tokenize(segment))
    if not tokens:
        return None
    head, args = _base_cmd(tokens[0]), tokens[1:]

    for nested in _extract_subshell_scripts(tokens):
        hit = _check_command_tree(nested, cwd, home, protected_paths, depth + 1)
        if hit:
            return hit

    # 1. POSIX rm & PowerShell Remove-Item / ri
    if head in ("rm", "remove-item", "ri"):
        is_ps = head in ("remove-item", "ri")
        recursive = no_preserve = end_opts = False
        targets: list[str] = []
        for a in args:
            low = a.lower()
            if a == "--" and not end_opts:
                end_opts = True
                continue
            if not end_opts and low.startswith("-"):
                if is_ps and (low.startswith(("-path:", "-path=", "-literalpath:", "-literalpath="))):
                    val = a.split(":", 1)[1] if ":" in a else a.split("=", 1)[1]
                    if val:
                        targets.append(val)
                    continue
                if low in ("--recursive", "-recurse", "-rec", "-r"):
                    recursive = True
                elif low == "--no-preserve-root":
                    no_preserve = True
                elif not is_ps and not low.startswith("--") and "r" in low[1:]:
                    recursive = True
                continue
            targets.append(a)
        if no_preserve:
            return "rm --no-preserve-root is not allowed"
        if recursive or is_ps:
            for target in targets:
                if recursive:
                    hit = _is_dangerous_posix_path(target, cwd, home, protected_paths) or _is_dangerous_windows_path(target)
                    if hit:
                        return f"recursive deletion of {hit}"
                else:
                    hit = _is_dangerous_windows_path(target)
                    if hit and ("registry" in hit or "drive root" in hit or "system folder" in hit):
                        return f"destructive Remove-Item on {hit}"

    # 2. Windows cmd.exe del / erase / rd / rmdir
    if head in ("del", "erase", "rd", "rmdir"):
        recursive = any(a.lower() in ("/s", "/q", "-r", "-rf", "/s/q", "/q/s") for a in args)
        for a in args:
            if _CMD_DEL_FLAG_RE.match(a):
                continue
            hit = _is_dangerous_windows_path(a) or (recursive and _is_dangerous_posix_path(a, cwd, home, protected_paths))
            if hit:
                return f"destructive Windows deletion ({head}) of {hit}"

    # 3. find <dangerous-root> -delete
    if head == "find" and "-delete" in args:
        saw_path = False
        for a in args:
            if not saw_path and (a in ("-H", "-L", "-P", "-E", "-X", "-d", "-s", "-x") or a.startswith("-O")):
                continue
            if a.startswith("-") or a in ("(", ")", "!", ","):
                break
            saw_path = True
            hit = _is_dangerous_posix_path(a, cwd, home, protected_paths) or _is_dangerous_windows_path(a)
            if hit:
                return f"find -delete on {hit}"

    # 4. Disk / filesystem / partition formatters & raw device writes
    if head in _DISK_WIPE_TOOLS or head.startswith("mkfs.") or head in ("format-volume", "clear-disk", "initialize-disk"):
        return f"disk/filesystem formatting tool {head!r} is blocked"
    if head == "format" and any(_WIN_DRIVE_RE.match(a.strip("\"'")) for a in args):
        return "Windows drive formatting (`format <drive>:`) is blocked"
    if head == "dd":
        for a in args:
            low = a.lower()
            if low.startswith("of="):
                dest = re.sub(r"^/+", "/", low[3:].strip("\"'"))
                if dest.startswith("/dev/") and dest not in ("/dev/null", "/dev/stdout", "/dev/stderr"):
                    return f"raw device write with dd ({a!r}) is blocked"
    if head == "shred" and any(re.sub(r"^/+", "/", a.lower().strip("\"'")).startswith("/dev/") for a in args):
        return "shred on raw device under /dev/ is blocked"
    if head == "diskutil" and ({a.lower() for a in args} & _DISKUTIL_DANGER):
        return "destructive macOS diskutil operation is blocked"

    # 5. System shutdown / reboot / halt
    if head in _POWER_TOOLS:
        return f"system power command {head!r} is blocked"
    if head in ("init", "telinit") and any(a in ("0", "6") for a in args):
        return f"system power state change (`{head} {' '.join(args)}`) is blocked"

    # 6. Catastrophic recursive chmod / chown on root/system/home
    if head in ("chmod", "chown") and any(
        a in ("-R", "--recursive") or (a.startswith("-") and not a.startswith("--") and "R" in a[1:]) for a in args
    ):
        all_pos, positional, idx = False, [], 0
        while idx < len(args):
            a = args[idx]
            if a == "--":
                positional.extend(args[idx + 1:])
                break
            if a in ("--reference", "--from"):
                all_pos = all_pos or a == "--reference"
                idx += 2
            elif a.startswith(("--reference=", "--from=")):
                all_pos = all_pos or a.startswith("--reference=")
                idx += 1
            elif head == "chmod" and _CHMOD_NEG_MODE_RE.match(a):
                all_pos = True
                idx += 1
            elif not a.startswith("-"):
                positional.append(a)
                idx += 1
            else:
                idx += 1
        for target in (positional if all_pos else positional[1:]):
            if hit := _is_dangerous_posix_path(target, cwd, home, protected_paths):
                return f"recursive {head} on {hit}"

    # 7. Windows Registry destructive delete (`reg delete HKLM\...`)
    if head in ("reg", "reg.exe") and args and args[0].lower() == "delete":
        for a in args[1:]:
            if a.strip("\"'").lower().startswith(("hklm", "hkcu", "hkcr", "hku", "hkcc", "hkey_")):
                return f"Windows registry deletion (`reg delete {a}`) is blocked"

    return None


def _check_command_tree(command: str, cwd: Path | None, home: Path, protected_paths: tuple[Path, ...],
                        depth: int = 0) -> str | None:
    if depth > 6:
        return "command nesting too deep to verify safely"
    if not command or not command.strip():
        return None
    if _FORK_BOMB_RE.search(command):
        return "fork bomb detected"
    for embedded in _extract_substitutions(command):
        hit = _check_command_tree(embedded, cwd, home, protected_paths, depth + 1)
        if hit:
            return hit
    for seg in _split_segments(command):
        reason = _check_segment(seg, cwd, home, protected_paths, depth)
        if reason:
            return reason
    return None


def check_command(command: str, cwd: str | Path | None = None) -> str | None:
    """Return a refusal reason if *command* is catastrophic, or None when safe to execute."""
    if not isinstance(command, str) or not command.strip():
        return None
    resolved_cwd: Path | None = None
    if cwd:
        try:
            resolved_cwd = Path(os.path.expanduser(str(cwd))).resolve()
        except OSError:
            resolved_cwd = None
    home, protected_paths = _home_context()
    return _check_command_tree(command, resolved_cwd, home, protected_paths, depth=0)
