"""Granular command risk classification, permission modes, and Plan Mode enforcement.

Modes:
  - `ask`     — every command requires confirmation until granted for the session.
  - `default` — asks on risky actions (network, git push/remote, outside workspace, destructive, privilege).
  - `auto`    — auto-allows routine work in sandbox; asks only on high-risk actions.
  - `turbo`   — allows all commands without confirmation prompts.
Plan Mode (`plan_mode=True`) blocks any non-read-only command regardless of permission mode.
"""
from __future__ import annotations

import os
import re
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

try:
    from umivo.runtime import safety
except ImportError:  # standalone container script mode (python3 src/agent.py)
    import safety  # type: ignore[no-redef]

PERMISSION_MODES = ("ask", "default", "auto", "turbo")
DEFAULT_PERMISSION_MODE = "turbo"

PLAN_MODE_PROMPT = (
    "[harness] [PLAN MODE — READ-ONLY]\n"
    "Explore using read-only commands only; edits, mutating commands, and external pushes/network calls are blocked. "
    "Produce a concrete step-by-step plan naming exact files and changes, then finish so the user can approve "
    "before implementation."
)
PLAN_MODE_EXIT_PROMPT = (
    "[harness] [PLAN MODE ENDED]\n"
    "Read-only Plan Mode is now off; file edits and normal workspace commands are enabled."
)

CATEGORY_LABELS_RU: dict[str, str] = {
    "git_remote": "git push / удалённый репозиторий",
    "network": "Выход в сеть",
    "outside_workspace": "Доступ за пределами проекта",
    "destructive": "Удаление / необратимое изменение",
    "privilege": "Повышение прав / системная команда",
    "write": "Изменение файлов",
    "command": "Выполнение команды",
}

_READONLY_CMDS = frozenset({
    "ls", "ll", "la", "dir", "pwd", "cat", "head", "tail", "nl", "wc", "stat", "file",
    "which", "where", "type", "command", "rg", "grep", "egrep", "fgrep", "ag", "fd",
    "tree", "echo", "printf", "true", "false", "test", "[", "env", "printenv", "id",
    "whoami", "uname", "date", "df", "du", "ps", "readlink", "realpath", "basename",
    "dirname", "cut", "uniq", "tr", "jq", "diff", "cmp", "sha256sum",
    "shasum", "md5", "md5sum", "strings", "nm", "ldd", "otool",
    "get-childitem", "get-content", "get-location", "select-string", "get-item",
    "test-path", "measure-object", "format-table", "select-object",
})
_GIT_READONLY_SUBS = frozenset({
    "status", "diff", "log", "show", "rev-parse", "ls-files", "ls-tree", "blame",
    "shortlog", "describe", "reflog", "cat-file", "grep", "check-ignore",
})
_GIT_REMOTE_SUBS = frozenset({"push", "pull", "fetch", "clone", "ls-remote", "submodule"})
_GIT_WRITE_SUBS = frozenset({
    "add", "commit", "checkout", "switch", "merge", "rebase", "cherry-pick",
    "stash", "apply", "am", "revert", "restore", "mv", "rm", "init", "worktree", "tag",
})
_GIT_GLOBAL_ARG_FLAGS = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--super-prefix", "--config-env"})
_GIT_BRANCH_MUTATE_FLAGS = frozenset({
    "-d", "-D", "-m", "-M", "-c", "-C", "-f", "--force", "--delete", "--move", "--copy",
    "--set-upstream-to", "--unset-upstream", "--edit-description",
})
_DOCKER_GLOBAL_ARG_FLAGS = frozenset({"-H", "--host", "--context", "--config", "-l", "--log-level", "--tlscacert", "--tlscert", "--tlskey"})
_DOCKER_RO_SUBS = frozenset({"ps", "images", "inspect", "logs", "stats", "info", "version", "events", "top", "port", "history", "search"})
_NETWORK_CMDS = frozenset({
    "curl", "wget", "http", "https", "xh", "ssh", "scp", "sftp", "nc", "ncat", "netcat",
    "socat", "telnet", "ftp", "lftp", "dig", "nslookup", "ping", "traceroute",
    "gh", "glab", "aws", "gcloud", "az", "kubectl", "helm", "terraform", "flyctl",
    "railway", "wrangler", "vercel", "netlify", "invoke-webrequest", "invoke-restmethod", "iwr", "irm",
})
_DESTRUCTIVE_CMDS = frozenset({
    "rm", "rmdir", "unlink", "shred", "chmod", "chown", "chgrp",
    "kill", "killall", "pkill", "remove-item", "del", "erase", "rd",
})
_PRIVILEGE_CMDS = frozenset({
    "sudo", "doas", "su", "runas", "launchctl", "systemctl", "service",
    "sc", "sc.exe", "reg", "reg.exe", "net", "netsh", "iptables", "ufw", "pfctl",
})
_WRITE_CMDS = frozenset({
    "mv", "cp", "mkdir", "touch", "ln", "tee", "dd", "patch", "install",
    "truncate", "unzip", "gunzip", "bunzip2", "xz", "set-content", "add-content",
    "out-file", "new-item", "copy-item", "move-item", "rename-item",
})
_INTERPRETERS = frozenset({
    "python", "python3", "node", "deno", "bun", "ruby", "php", "perl", "lua",
    "bash", "bash.exe", "sh", "sh.exe", "zsh", "dash", "ksh", "fish", "eval",
    "pwsh", "pwsh.exe", "powershell", "powershell.exe", "cmd", "cmd.exe",
})
_PKG_RULES: tuple[tuple[frozenset[str], frozenset[str], frozenset[str], frozenset[str]], ...] = (
    (frozenset({"npm", "pnpm", "yarn", "bun"}),
     frozenset({"publish", "unpublish"}),
     frozenset({"install", "i", "ci", "add", "update", "upgrade", "dlx", "create"}),
     frozenset({"list", "ls", "outdated", "why", "view", "--version", "-v"})),
    (frozenset({"pip", "pip3", "uv", "poetry", "cargo", "go"}),
     frozenset({"publish", "yank"}),
     frozenset({"install", "add", "sync", "download", "get", "fetch", "upgrade"}),
     frozenset({"--version", "-v", "version", "list", "show", "tree", "metadata", "check"})),
)
_SAFE_REDIRECT_TARGETS = frozenset({"/dev/null", "/dev/stdout", "/dev/stderr", "NUL", "nul"})
_RF_FLAGS = frozenset({"--recursive", "--force", "-recurse", "-force", "/s", "/q"})
_FIND_EXEC_FLAGS = frozenset({"-exec", "-execdir", "-ok", "-okdir"})
_FIND_WRITE_FLAGS = frozenset({"-fprint", "-fprint0", "-fprintf", "-fls"})

_PY_EXE_RE = re.compile(r"^python[0-9.]*(?:\.exe)?$", re.IGNORECASE)
_INLINE_NETWORK_RE = re.compile(
    r"(?:\b(?:urllib|requests|httpx|aiohttp|http\.client|socket\.connect|websockets|"
    r"axios|curl_exec|WebClient|HttpClient|Invoke-WebRequest|Invoke-RestMethod)\b|\b(?:fetch|got)\s*\()",
    re.IGNORECASE,
)
_INLINE_WRITE_RE = re.compile(
    r"(?:\bopen\s*\([^)]*['\"][wax+]|\.(?:write_text|write_bytes|unlink|rmdir|mkdir|rename|replace)\s*\(|"
    r"\bshutil\.(?:rmtree|move|copy|copy2|copytree)\b|\bos\.(?:remove|unlink|rmdir|makedirs|rename|replace|chmod|chown)\b|"
    r"\bfs\.(?:writeFile|appendFile|rm|unlink|mkdir|rename|copyFile)\w*\s*\()",
    re.IGNORECASE,
)
_AWK_DANGER_RE = re.compile(r"(?:\bsystem\s*\(|\bgetline\b|[>|])")
_SED_DANGER_RE = re.compile(r"(?:^|[;\s])(?:[0-9$,/!]*\s*)?(?:[we](?:\s|$)|s(.)(?:(?!\1).)*\1(?:(?!\1).)*\1[a-z0-9]*[we])")
_SQL_DESTRUCTIVE_RE = re.compile(r"\b(?:DROP\s+(?:TABLE|DATABASE|SCHEMA)|TRUNCATE\s+TABLE)\b", re.IGNORECASE)


def validate_permission_mode(raw: Any) -> str:
    if raw is None:
        return DEFAULT_PERMISSION_MODE
    if not isinstance(raw, str):
        raise ValueError(f"permission_mode must be one of {', '.join(PERMISSION_MODES)}")
    val = raw.strip().lower()
    if val not in PERMISSION_MODES:
        raise ValueError(f"permission_mode must be one of {', '.join(PERMISSION_MODES)}, got {raw!r}")
    return val


@dataclass(frozen=True)
class CommandAssessment:
    categories: tuple[str, ...]
    reasons: tuple[str, ...]
    is_read_only: bool
    high_impact_destructive: bool
    grant_key: str
    all_grants: tuple[str, ...] = ()
    risky_grants: tuple[str, ...] = ()
    high_risk_grants: tuple[str, ...] = ()


@dataclass(frozen=True)
class CommandDecision:
    action: str  # "allow" | "ask" | "block_plan"
    assessment: CommandAssessment
    message: str = ""


def _first_subcommand(args: list[str], arg_flags: frozenset[str] = frozenset()) -> tuple[str, int]:
    """Return (subcommand_lower, index_after_subcommand), skipping flags and known option-taking global flags."""
    i, n = 0, len(args)
    while i < n:
        a = args[i]
        if a == "--":
            return "", n
        if a.startswith("-"):
            i += 2 if ("=" not in a and a in arg_flags and i + 1 < n) else 1
            continue
        return a.lower(), i + 1
    return "", n


def _extract_redirect_targets(seg: str) -> list[str]:
    """Return file targets of unquoted shell output redirections (`>`, `>>`, `&>`, `&>>`, `>& file`)."""
    targets: list[str] = []
    skip_until, n = 0, len(seg)
    for i, ch, _ in safety._iter_unquoted(seg):
        if i < skip_until:
            continue
        if ch == "&" and seg[i + 1:i + 2] == ">":
            op_end = i + (3 if seg[i + 2:i + 3] == ">" else 2)
        elif ch == ">":
            nxt = seg[i + 1:i + 2]
            if nxt == "(":
                skip_until = i + 2
                continue
            if nxt == "&":
                if seg[i + 2:i + 3].isdigit() or seg[i + 2:i + 3] == "-":
                    skip_until = i + 3
                    continue
                op_end = i + 2
            else:
                op_end = i + (2 if nxt == ">" else 1)
        else:
            continue
        j = op_end
        while j < n and seg[j].isspace():
            j += 1
        if j >= n:
            break
        if seg[j] in ("'", '"'):
            q, k = seg[j], j + 1
            while k < n and seg[k] != q:
                k += 2 if (seg[k] == "\\" and q == '"' and k + 1 < n) else 1
            tok, skip_until = seg[j + 1:k], k + 1
        else:
            k = j
            while k < n and not seg[k].isspace() and seg[k] not in (";", "&", "|", ">", "<"):
                k += 1
            tok, skip_until = seg[j:k], k
        if tok:
            targets.append(tok)
    return targets


def _is_path_outside_workspace(raw_token: str, workdir: Path, *, _resolved_ws: Path | None = None,
                               _tmp_real: Path | None = None) -> bool:
    ws = _resolved_ws if _resolved_ws is not None else workdir.resolve()
    tmp_real = _tmp_real if _tmp_real is not None else Path("/tmp").resolve()
    tok = raw_token.strip().strip("'\"")
    if "=" in tok and not tok.startswith(("/", "~", ".")):
        tok = tok.split("=", 1)[1].strip().strip("'\"")
    if not tok or tok.startswith("-") or "://" in tok or tok in _SAFE_REDIRECT_TARGETS or tok.startswith("/dev/"):
        return False
    expanded = tok
    for prefix in ("$HOME", "${HOME}"):
        if expanded == prefix or expanded.startswith(prefix + "/"):
            expanded = "~" + expanded[len(prefix):]
            break
    try:
        p = Path(os.path.expanduser(expanded))
        resolved = p.resolve() if p.is_absolute() else (ws / p).resolve()
        ws_in_tmp = ws == tmp_real or tmp_real in ws.parents
        if not ws_in_tmp and tok.startswith(("/tmp/", "/private/tmp/")) and (resolved == tmp_real or tmp_real in resolved.parents):
            return False
        return resolved != ws and ws not in resolved.parents
    except OSError:
        return True


def _segment_grant_keys(exe: str, sub: str, seg_cats: set[str], seg_high: bool) -> tuple[list[str], list[str], list[str]]:
    """Return (all_keys, risky_keys, high_risk_keys) for one command segment."""
    name = exe or "shell"
    specs = (
        ("git_remote", f"git:{sub or 'remote'}", True),
        ("privilege", f"priv:{name}", True),
        ("outside_workspace", f"outside:{name}", True),
        ("network", f"net:{name}", False),
        ("destructive", f"dest:{name}", seg_high),
    )
    risky = [key for cat, key, _ in specs if cat in seg_cats and not (cat == "network" and "git_remote" in seg_cats)]
    high = [key for cat, key, is_hi in specs if is_hi and cat in seg_cats]
    return (list(dict.fromkeys(risky)) or [f"cmd:{name}"]), list(dict.fromkeys(risky)), list(dict.fromkeys(high))


def classify_command(command: str, *, cwd: Path | str | None = None) -> CommandAssessment:
    """Classify shell command risk categories for approval modes and Plan Mode."""
    workdir = Path(cwd).resolve() if cwd else Path.cwd().resolve()
    tmp_real = Path("/tmp").resolve()
    cats: dict[str, None] = {}
    high_impact = False
    all_keys: dict[str, None] = {}
    risky_keys: dict[str, None] = {}
    high_keys: dict[str, None] = {}
    saw_segment = False
    all_readonly = True

    def record_keys(exe: str, sub: str, seg_cats: set[str], seg_high: bool) -> None:
        ak, rk, hk = _segment_grant_keys(exe, sub, seg_cats, seg_high)
        for k in ak:
            all_keys[k] = None
        for k in rk:
            risky_keys[k] = None
        for k in hk:
            high_keys[k] = None

    def inspect_command(cmd_text: str, depth: int = 0) -> None:
        nonlocal all_readonly, saw_segment
        if depth > 6:
            all_readonly = False
            cats["write"] = None
            record_keys("shell", "", {"write"}, False)
            return
        for embedded in safety._extract_substitutions(cmd_text):
            inspect_command(embedded, depth + 1)
        for seg in safety._split_segments(cmd_text):
            saw_segment = True
            seg_cats: set[str] = set()
            seg_high = False

            def mark(*names: str, high: bool = False) -> None:
                nonlocal all_readonly, high_impact, seg_high
                all_readonly = False
                if high:
                    high_impact = seg_high = True
                for name in names:
                    cats[name] = None
                    seg_cats.add(name)

            def check_outside(tokens_iter: Iterable[str]) -> None:
                if any(_is_path_outside_workspace(t, workdir, _resolved_ws=workdir, _tmp_real=tmp_real) for t in tokens_iter):
                    mark("outside_workspace")

            for target in _extract_redirect_targets(seg):
                if target not in _SAFE_REDIRECT_TARGETS:
                    mark("write")
                    check_outside((target,))
            if _SQL_DESTRUCTIVE_RE.search(seg):
                mark("destructive", high=True)

            raw_tokens = safety._tokenize(seg)
            tokens, is_priv = safety._strip_wrappers_ex(raw_tokens)
            priv_exe = safety._base_cmd(raw_tokens[0]) if (is_priv and raw_tokens) else ""
            if is_priv:
                mark("privilege")
                record_keys(priv_exe or "sudo", "", {"privilege"}, False)
            if not tokens:
                if seg_cats:
                    record_keys(priv_exe or "shell", "", seg_cats, seg_high)
                continue

            exe, args = safety._base_cmd(tokens[0]), tokens[1:]
            sub = ""

            if exe in _PRIVILEGE_CMDS:
                mark("privilege")

            # Unwrap subshell commands (`bash -c`, `sh -c`, `su -c`, `eval`, `pwsh -Command`, `cmd /c`)
            nested_scripts = safety._extract_subshell_scripts(tokens)
            if nested_scripts:
                all_readonly = False
                for body in nested_scripts:
                    inspect_command(body, depth + 1)
                if not seg_cats and not cats:
                    mark("write")
                if seg_cats:
                    record_keys(exe, "", seg_cats, seg_high)
                continue

            if exe == "git":
                sub, rest_idx = _first_subcommand(args, _GIT_GLOBAL_ARG_FLAGS)
                sub_args = args[rest_idx:]
                if sub in _GIT_REMOTE_SUBS:
                    mark("git_remote", "network") if sub == "push" else mark("network")
                elif sub == "remote" and any(a in ("add", "set-url", "remove", "rm") for a in sub_args):
                    mark("git_remote", "write")
                elif (sub == "reset" and "--hard" in sub_args) or (
                    sub == "clean" and any("f" in a.lstrip("-") for a in sub_args if a.startswith("-"))
                ):
                    mark("destructive", "write", high=True)
                elif sub == "branch":
                    has_pos = any(not a.startswith("-") for a in sub_args)
                    if any(a in ("-D", "--delete", "-d") for a in sub_args):
                        mark("destructive", "write", high=("-D" in sub_args))
                    elif has_pos or any(a in _GIT_BRANCH_MUTATE_FLAGS for a in sub_args):
                        mark("write", *(("destructive",) if any(a in ("-f", "--force") for a in sub_args) else ()))
                elif sub == "checkout" and "--" in sub_args:
                    mark("destructive", "write")
                elif sub in _GIT_WRITE_SUBS or (sub and sub not in _GIT_READONLY_SUBS):
                    mark("write")
                if seg_cats and "-C" in args:
                    check_outside(args)

            elif exe in _NETWORK_CMDS:
                extra = ("git_remote",) if exe in ("gh", "glab") and any(a in ("create", "merge", "close", "delete", "edit") for a in args) else ()
                mark("network", *extra)

            elif exe == "rsync":
                is_net = any(":" in a and not a.startswith("-") and not safety._WIN_DRIVE_RE.match(a) for a in args)
                mark("write", *(("network",) if is_net else ()))
                check_outside(args)

            elif any(exe in exes for exes, *_ in _PKG_RULES):
                for exes, pub_subs, net_subs, ro_subs in _PKG_RULES:
                    if exe in exes:
                        sub, _ = _first_subcommand(args)
                        if sub in pub_subs:
                            mark("network", "destructive", high=True)
                        elif sub in net_subs:
                            mark("network", "write")
                        elif sub not in ro_subs:
                            mark("write")
                        break

            elif exe in ("docker", "podman"):
                sub, _ = _first_subcommand(args, _DOCKER_GLOBAL_ARG_FLAGS)
                if sub and sub not in _DOCKER_RO_SUBS:
                    net_cat = ("network",) if sub in ("push", "pull", "login") else ()
                    act_cat = "destructive" if sub in ("rm", "rmi", "prune", "system", "kill") else "write"
                    mark(*net_cat, act_cat)

            elif exe in _DESTRUCTIVE_CMDS:
                has_rf = any(
                    (a.startswith("-") and not a.startswith("--") and ("r" in a.lower() or "f" in a.lower()))
                    or a.lower() in _RF_FLAGS for a in args
                )
                mark("destructive", "write", high=(exe in ("rm", "remove-item", "rd", "del") and has_rf))
                check_outside(args)

            elif exe == "sed":
                if any(a == "-i" or a.startswith("-i") or a in ("--in-place", "-f", "--file") for a in args) or any(
                    _SED_DANGER_RE.search(a) for a in args if not a.startswith("-")
                ):
                    mark("write")
                    check_outside(args)

            elif exe in ("awk", "gawk", "mawk", "nawk"):
                if any(_AWK_DANGER_RE.search(a) for a in args):
                    mark("write")
                    check_outside(args)

            elif exe == "sort":
                if any(a == "-o" or a.startswith("-o") or a == "--output" or a.startswith("--output=") for a in args):
                    mark("write")
                    check_outside(args)

            elif exe == "find":
                if "-delete" in args:
                    mark("destructive", "write", high=True)
                    check_outside(args)
                if any(a in _FIND_WRITE_FLAGS for a in args):
                    mark("write")
                    check_outside(args)
                for idx, a in enumerate(args):
                    if a in _FIND_EXEC_FLAGS:
                        end = next((j for j in range(idx + 1, len(args)) if args[j] in (";", "+")), len(args))
                        inner = shlex.join(args[idx + 1:end]).strip()
                        mark("write")
                        check_outside(args[:idx])
                        if inner:
                            inspect_command(inner, depth + 1)

            elif exe in _WRITE_CMDS:
                mark("write")
                check_outside(args)

            elif exe in _INTERPRETERS or _PY_EXE_RE.match(exe):
                if _INLINE_NETWORK_RE.search(seg):
                    mark("network")
                if _INLINE_WRITE_RE.search(seg):
                    mark("write")
                if not (len(args) == 1 and args[0] in ("-V", "--version", "-v")):
                    all_readonly = False
                    if not seg_cats:
                        mark("write")
                    check_outside(args)

            elif exe not in _READONLY_CMDS:
                mark("write")

            # Do not double-record `priv:<wrapper>` on the inner command when already recorded above.
            inner_cats = seg_cats - ({"privilege"} if (is_priv and exe not in _PRIVILEGE_CMDS) else set())
            record_keys(exe, sub, inner_cats, seg_high)

    inspect_command(command, 0)
    cat_tuple = tuple(cats)
    reasons = tuple(CATEGORY_LABELS_RU.get(c, c) for c in cat_tuple) if cat_tuple else (CATEGORY_LABELS_RU["command"],)
    all_g = tuple(all_keys) or ("cmd:shell",)
    risky_g = tuple(risky_keys)
    high_g = tuple(high_keys)
    grant_key = "+".join(risky_g) if risky_g else "+".join(all_g)
    return CommandAssessment(
        categories=cat_tuple, reasons=reasons, is_read_only=(saw_segment and all_readonly and not cats),
        high_impact_destructive=high_impact, grant_key=grant_key,
        all_grants=all_g, risky_grants=risky_g, high_risk_grants=high_g,
    )


def _is_granted(required: tuple[str, ...], compound_key: str, grants: set[str]) -> bool:
    return compound_key in grants or (bool(required) and all(k in grants for k in required))


def evaluate_command(
    command: str, *, cwd: Path | str | None = None, permission_mode: str = DEFAULT_PERMISSION_MODE,
    plan_mode: bool = False, session_grants: set[str] | None = None,
) -> CommandDecision:
    """Decide whether *command* should run immediately, ask user confirmation, or be blocked in Plan Mode."""
    mode = validate_permission_mode(permission_mode)
    grants = session_grants or set()
    assessment = classify_command(command, cwd=cwd)

    if plan_mode:
        if not assessment.is_read_only:
            return CommandDecision(
                action="block_plan", assessment=assessment,
                message=(
                    f"Plan Mode (read-only): команда заблокирована ({', '.join(assessment.reasons)}). "
                    "В режиме плана разрешены только команды чтения/поиска. "
                    "Завершите план и дождитесь утверждения пользователя."
                ),
            )
        ok = mode != "ask" or _is_granted(assessment.all_grants, assessment.grant_key, grants)
        return CommandDecision(action="allow" if ok else "ask", assessment=assessment)

    if mode == "turbo":
        return CommandDecision(action="allow", assessment=assessment)
    required = {"ask": assessment.all_grants, "default": assessment.risky_grants, "auto": assessment.high_risk_grants}[mode]
    ok = (not required) or _is_granted(required, assessment.grant_key, grants)
    return CommandDecision(action="allow" if ok else "ask", assessment=assessment)


def evaluate_file_edit(
    action: str, path: str, *, cwd: Path | str | None = None, permission_mode: str = DEFAULT_PERMISSION_MODE,
    plan_mode: bool = False, session_grants: set[str] | None = None,
) -> CommandDecision:
    """Decide whether a `file_edit` (`read`/`edit`/`write`) call should run, ask, or be blocked in Plan Mode."""
    mode = validate_permission_mode(permission_mode)
    grants = session_grants or set()
    act = str(action or "read").strip().lower()
    is_read = act == "read"
    workdir = Path(cwd).resolve() if cwd else Path.cwd().resolve()
    outside = _is_path_outside_workspace(str(path or ""), workdir, _resolved_ws=workdir)
    cats: list[str] = []
    if not is_read:
        cats.append("write")
    if outside:
        cats.append("outside_workspace")
    reasons = tuple(CATEGORY_LABELS_RU.get(c, c) for c in cats) if cats else (CATEGORY_LABELS_RU["command"],)
    risky = ("outside:file_edit",) if outside else ()
    all_g = risky if risky else (f"file:{act}",)
    grant_key = "+".join(risky) if risky else all_g[0]
    assessment = CommandAssessment(
        categories=tuple(cats),
        reasons=reasons,
        is_read_only=(is_read and not outside),
        high_impact_destructive=False,
        grant_key=grant_key,
        all_grants=all_g,
        risky_grants=risky,
        high_risk_grants=risky,
    )
    if plan_mode:
        if not is_read:
            return CommandDecision(
                action="block_plan",
                assessment=assessment,
                message=(
                    f"Plan Mode (read-only): file_edit ({act}) заблокирован ({', '.join(assessment.reasons)}). "
                    "В режиме плана разрешено только чтение файлов (`read`). "
                    "Завершите план и дождитесь утверждения пользователя."
                ),
            )
        ok = (mode != "ask" and not outside) or _is_granted(assessment.all_grants, assessment.grant_key, grants)
        return CommandDecision(action="allow" if ok else "ask", assessment=assessment)
    if mode == "turbo":
        return CommandDecision(action="allow", assessment=assessment)
    required = {"ask": assessment.all_grants, "default": assessment.risky_grants, "auto": assessment.high_risk_grants}[mode]
    ok = (not required) or _is_granted(required, assessment.grant_key, grants)
    return CommandDecision(action="allow" if ok else "ask", assessment=assessment)
