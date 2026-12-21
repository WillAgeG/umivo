"""Git actions the person starts from the page's header and composer: the one-click action (commit, push, open a
pull or merge request), the branch, and a worktree for a new conversation. Nothing here runs for the model."""
from __future__ import annotations

import json
import re
import shutil
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

from umivo import remotehost as _remotehost
from umivo.runtime import auth
from umivo.runtime import remote as _remote
from umivo.workbench import WorkbenchError, git, git_root, require, run

_PRS: dict[tuple[str, str], tuple[float, dict[str, Any] | None]] = {}
_PRS_LOCK = threading.Lock()
PR_TTL = 60.0


def web_url(remote: str) -> str | None:
    """The web page of an HTTPS or SSH remote, without credentials or the .git suffix."""
    remote = remote.strip()
    found = (re.fullmatch(r"[\w.-]+@([\w.-]+):([\w./-]+?)(?:\.git)?/?", remote)
             or re.fullmatch(r"(?:https|ssh)://(?:[^@/]+@)?([\w.-]+)(?::\d+)?/([\w./-]+?)(?:\.git)?/?", remote))
    return f"https://{found.group(1)}/{found.group(2)}" if found else None


def is_gitlab_host(web: str | None) -> bool:
    """True for gitlab.com and self-hosted GitLab hosts (e.g. gitlab.company.ru, git.gitlab.internal)."""
    host = (urlsplit(web).hostname or "").lower() if web else ""
    if not host:
        return False
    return host == "gitlab.com" or host.startswith("gitlab.") or ".gitlab." in host


def _try(root: Path, *args: str) -> str:
    try:
        return git(root, *args).strip()
    except WorkbenchError:
        return ""


def default_branch(root: Path, remote: str, *, local_fallback: bool = True) -> str:
    prefix = f"refs/remotes/{remote}/"
    head = _try(root, "symbolic-ref", "--quiet", prefix + "HEAD") if remote else ""
    if head.startswith(prefix):
        return head[len(prefix):]
    if not local_fallback:
        return ""
    branches = set(_try(root, "for-each-ref", "--format=%(refname:short)", "refs/heads").splitlines())
    return next((b for b in ("main", "master", "trunk") if b in branches), "")


def gh_available(root: Path) -> bool:
    """Whether the GitHub CLI can run where the repository is: for a remote folder, what the remote's login
    shell finds (from the probe, or one cached lookup), never the local installation."""
    if _remotehost.is_remote(root):
        return bool(_remotehost.which(_remote.parse(str(root)).host, "gh"))
    return bool(shutil.which("gh"))


def pull_request(root: Path, branch: str) -> dict[str, Any] | None:
    """The open or last pull request of *branch*, through the GitHub CLI when it is installed and signed in. A
    minute's cache: the header asks after every turn, and `gh` asks the network. In a remote repository gh runs
    on the remote, with its own credentials."""
    if not branch or branch.startswith("-") or not gh_available(root):
        return None
    key = (str(root), branch)
    with _PRS_LOCK:
        cached = _PRS.get(key)
        if cached and time.monotonic() - cached[0] < PR_TTL:
            return cached[1]
    found = None
    try:
        out = run(root, ["gh", "pr", "view", branch, "--json", "number,url,state,title"], timeout=8)
        data = json.loads(out)
        if isinstance(data, dict) and data.get("url"):
            found = {k: data.get(k) for k in ("number", "url", "state", "title")}
    except (WorkbenchError, ValueError):
        found = None
    with _PRS_LOCK:
        _PRS[key] = (time.monotonic(), found)
    return found


def forget_pull_request(root: Path, branch: str) -> None:
    with _PRS_LOCK:
        _PRS.pop((str(root), branch), None)


def main_worktree(root: Path) -> Path:
    """The main checkout of the repository *root* is in. A remote repository's paths stay canonical HOST:/abs:
    resolving them locally would compare (and merge into) this machine's files."""
    raw = _try(root, "worktree", "list", "--porcelain", "-z")
    first = raw.split("\0", 1)[0] if raw else _try(root, "worktree", "list", "--porcelain").split("\n", 1)[0]
    if not first.startswith("worktree "):
        return root
    path = first[len("worktree "):]
    if _remotehost.is_remote(root):
        return Path(f"{_remote.parse(str(root)).host}:{path}")
    return Path(path).resolve()


def summary(cwd: Path, pr: bool = True) -> dict[str, Any]:
    """What the header and the composer show about the repository *cwd* is in, and the one action offered."""
    try:
        root = git_root(cwd)
    except WorkbenchError:
        return {"repo": False}
    branch = _try(root, "branch", "--show-current")
    files = [line for line in git(root, "status", "--porcelain=v1", "--untracked-files=normal").splitlines() if line]
    remotes = _try(root, "remote").splitlines()
    upstream = _try(root, "rev-parse", "--abbrev-ref", "@{upstream}")
    ahead = behind = 0
    if upstream:
        counts = _try(root, "rev-list", "--left-right", "--count", "HEAD...@{upstream}").split()
        if len(counts) == 2:
            ahead, behind = int(counts[0]), int(counts[1])
    else:
        ahead = int(_try(root, "rev-list", "--count", "HEAD") or 0) if branch else 0
    if upstream:
        remote = _try(root, "config", "--get", f"branch.{branch}.remote") or upstream.split("/", 1)[0]
    else:
        remote = "origin" if "origin" in remotes else (remotes[0] if remotes else "")
    web = web_url(_try(root, "remote", "get-url", remote)) if remote else None
    gitlab = is_gitlab_host(web)
    base = default_branch(root, remote, local_fallback=not gitlab)
    main = main_worktree(root)
    mr_url = None
    if gitlab and branch:
        source = ""
        if upstream and not ahead:
            ref = _try(root, "for-each-ref", "--format=%(upstream:remoteref)", f"refs/heads/{branch}")
            if ref.startswith("refs/heads/"):
                source = ref[len("refs/heads/"):]
        elif not upstream:
            # A push without -u can update the remote-tracking ref without setting an upstream.
            ref = f"refs/remotes/{remote}/{branch}"
            count = _try(root, "rev-list", "--count", f"{ref}..HEAD", "--")
            if count:
                ahead = int(count)
                if not ahead:
                    source = branch
        if source and source != base:
            params = {"merge_request[source_branch]": source}
            # With no cached remote HEAD, let GitLab select the target instead of guessing.
            if base:
                params["merge_request[target_branch]"] = base
            mr_url = f"{web}/-/merge_requests/new?{urlencode(params)}"
    out = {"repo": True, "root": str(root), "branch": branch, "changes": len(files), "upstream": upstream,
           "changed": [line[3:].split(" -> ")[-1].strip('"') for line in files[:20]],
           "ahead": ahead, "behind": behind, "remote": remote, "default": base,
           "web": web, "gitlab": gitlab, "mr_url": mr_url,
           "worktree": main != root, "main": str(main), "gh": not gitlab and gh_available(root),
           **({"ssh": True} if _remotehost.is_remote(root) else {}),
           "branches": _try(root, "for-each-ref", "--sort=-committerdate",
                            "--format=%(refname:short)", "refs/heads").splitlines(),
           "pr": pull_request(root, branch) if pr and not gitlab and remote and branch and branch != base else None}
    out["quick"] = quick_action(out)
    return out


def quick_action(s: dict[str, Any]) -> dict[str, Any]:
    """The header's one button, after the state of the branch: what most people do next with it. The person still
    confirms what it does (a commit asks for its message, a push or a pull request says where it goes)."""
    def hint(label: str, why: str) -> dict[str, Any]:
        return {"label": label, "action": None, "hint": why}

    if not s.get("repo"):
        return hint("Commit", "This folder is not a Git repository.")
    if not s["branch"]:
        return hint("Commit", "Switch to a branch first (the repository is on a detached HEAD).")
    open_pr = bool(s.get("pr") and str(s["pr"].get("state", "")).upper() == "OPEN")
    on_default = s["branch"] == s.get("default")
    gitlab = s.get("gitlab")
    push_only = gitlab or open_pr or on_default
    if s["changes"]:
        if not s["remote"] or s["behind"]:
            return {"label": "Commit", "action": "commit"}
        if push_only:
            return {"label": "Commit & push", "action": "commit-push"}
        return {"label": "Commit, push & PR", "action": "commit-push-pr"}
    if not s["remote"]:
        return hint("Commit", "Nothing to commit, and no remote to push to.")
    if s["behind"] and s["ahead"]:
        return hint("Sync", "The branch and its upstream have diverged: pull or rebase in the terminal.")
    if s["behind"]:
        return {"label": "Pull", "action": "pull"}
    if gitlab and s.get("mr_url"):
        return {"label": "Create MR", "action": "mr"}
    if s["ahead"]:
        if push_only:
            return {"label": "Push", "action": "push"}
        return {"label": "Push & create PR", "action": "push-pr"}
    if open_pr:
        return {"label": "View PR", "action": "view-pr"}
    if not gitlab and not on_default and s.get("upstream"):
        return {"label": "Create PR", "action": "pr"}
    return hint("Up to date", "Nothing to commit or push.")


def commit_all(root: Path, message: str) -> str:
    require(isinstance(message, str) and message.strip(), "Write a commit message.")
    git(root, "add", "--all")
    return git(root, "commit", "-m", message[:10000], timeout=120)


def _resolve_linked_git_auth(root: Path) -> dict[str, Any] | None:
    """Best-effort resolution of a connected GitHub/GitLab OAuth/PAT token for *root*."""
    if _remotehost.is_remote(root):
        return None
    try:
        from umivo import cloud_tasks as _ct
        link = _ct.lookup_project_env_link(root)
        if not link:
            return None
        api = _ct.CloudApiClient()
        if link.get("environment_id"):
            env_data = api.resolve_environment(str(link["environment_id"]))
            if env_data.get("git_token"):
                return {
                    "provider": str(env_data.get("provider") or link.get("provider") or "git"),
                    "host": str(env_data.get("host") or link.get("host") or ""),
                    "repo_full_name": str(env_data.get("repo_full_name") or link.get("repo_full_name") or ""),
                    "git_token": str(env_data.get("git_token") or ""),
                    "git_username": str(env_data.get("git_username") or "oauth2"),
                    "auth_kind": str(env_data.get("git_auth_kind") or "oauth"),
                }
        if link.get("connection_id"):
            tok_data = api.resolve_connection_token(str(link["connection_id"]))
            if tok_data.get("git_token"):
                return {
                    "provider": str(tok_data.get("provider") or link.get("provider") or "git"),
                    "host": str(tok_data.get("host") or link.get("host") or ""),
                    "repo_full_name": str(link.get("repo_full_name") or ""),
                    "git_token": str(tok_data.get("git_token") or ""),
                    "git_username": str(tok_data.get("git_username") or "oauth2"),
                    "auth_kind": str(tok_data.get("auth_kind") or "oauth"),
                }
    except Exception:  # noqa: BLE001
        return None
    return None


def run_with_linked_auth(root: Path, args: list[str], *, timeout: int = 120) -> str:
    """Run a remote git operation (`fetch`/`pull`/`push`) using linked GitHub/GitLab OAuth/PAT credentials when present."""
    linked = _resolve_linked_git_auth(root)
    if linked and linked.get("git_token"):
        from umivo import cloud_tasks as _ct
        res = _ct._git_with_askpass(
            args,
            cwd=root,
            git_user=str(linked.get("git_username") or ""),
            git_token=str(linked.get("git_token") or ""),
            timeout=timeout,
        )
        out = ((res.stdout or "") + "\n" + (res.stderr or "")).strip()
        out = _ct._mask_secrets(out, [str(linked.get("git_token") or "")])
        if res.returncode != 0:
            raise WorkbenchError(out or f"git {args[0] if args else 'remote'} failed", 409)
        return out
    return git(root, *args, timeout=timeout)


def push(root: Path) -> str:
    branch = _try(root, "branch", "--show-current")
    require(branch, "Switch to a branch before pushing.")
    require(not branch.startswith("-"), "Invalid branch name.")
    has_upstream = bool(_try(root, "rev-parse", "--abbrev-ref", "@{upstream}"))
    if has_upstream:
        args = ["push"]
    else:
        remotes = _try(root, "remote").splitlines()
        require(remotes, "Add a remote in the Git panel before pushing.")
        remote = "origin" if "origin" in remotes else remotes[0]
        require(not remote.startswith("-"), "Invalid remote name.")
        args = ["push", "--set-upstream", "--", remote, branch]
    return run_with_linked_auth(root, args, timeout=120)


def create_pr(root: Path, title: str = "", body: str = "") -> dict[str, Any]:
    """A pull/merge request of the current branch into the default one: uses a connected GitHub/GitLab OAuth/PAT
    account via REST API when linked, falls back to GitHub CLI (gh), or opens the web compare/MR page."""
    s = summary(root, pr=False)
    linked = _resolve_linked_git_auth(root)
    if linked and linked.get("git_token") and linked.get("repo_full_name") and s.get("branch"):
        require(s["branch"] != s.get("default"),
                f"Create a branch for this work first: pull requests go into {s['default'] or 'the default branch'}.")
        if not s.get("upstream") or s.get("ahead"):
            push(root)
        forget_pull_request(root, s["branch"])
        from umivo import cloud_tasks as _ct
        try:
            url = _ct.create_remote_pr_or_mr(
                provider=str(linked["provider"]),
                host=str(linked.get("host") or ""),
                repo_full_name=str(linked["repo_full_name"]),
                head_branch=s["branch"],
                base_branch=s.get("default") or "main",
                title=title or s["branch"],
                body=body,
                token=str(linked["git_token"]),
                auth_kind=str(linked.get("auth_kind") or "oauth"),
            )
            return {"url": url, "created": True}
        except Exception as exc:  # noqa: BLE001
            raise WorkbenchError(str(exc), 409) from None
    if s.get("gitlab"):
        require(s["mr_url"], "Switch to a pushed feature branch to open a merge request.")
        return {"url": s["mr_url"], "created": False}
    require(s["branch"] and s["branch"] != s["default"],
            f"Create a branch for this work first: pull requests go into {s['default'] or 'the default branch'}.")
    require(not s["branch"].startswith("-"), "Invalid branch name.")
    if not s["upstream"] or s["ahead"]:
        push(root)
    forget_pull_request(root, s["branch"])
    if s["gh"]:
        args = ["gh", "pr", "create", "--head", s["branch"]]
        args += ["--base", s["default"]] if s["default"] else []
        args += ["--title", title[:300], "--body", body[:20000]] if title.strip() else ["--fill"]
        out = run(root, args, timeout=120)
        url = next((w for w in reversed(out.split()) if w.startswith("https://")), "")
        return {"url": url, "output": out, "created": True}
    require(s["web"], "Install the GitHub CLI (gh), or add a GitHub remote, to open a pull request from here.")
    base, head = quote(s["default"] or "main", safe=""), quote(s["branch"], safe="")
    return {"url": f"{s['web']}/compare/{base}...{head}?expand=1", "created": False}


def branch_name(raw: Any) -> str:
    require(isinstance(raw, str) and raw.strip(), "Name the branch.")
    name = raw.strip()
    require(not name.startswith("-") and len(name) <= 200, "Invalid branch name.")
    return name


def new_worktree(project: Path, branch: str, base: str = "") -> Path:
    """A worktree of *project*'s repository on a new *branch* (from *base*, else from what is checked out), in
    ~/.umivo/worktrees/<repository>/: its own files and index, the same history. Worktrees live on the local
    disk, so a remote project cannot have one (Hub.create refuses first; this is the second line of defence)."""
    if _remotehost.is_remote(project):
        raise WorkbenchError("Not available in SSH workspaces.", 409)
    root = git_root(project)
    branch = branch_name(branch)
    git(root, "check-ref-format", "--branch", branch)
    require(branch not in _try(root, "for-each-ref", "--format=%(refname:short)", "refs/heads").splitlines(),
            f"A branch named {branch} already exists. Choose another name.", 409)
    if base:
        require(not base.startswith("-"), "Invalid base branch.")
        git(root, "rev-parse", "--verify", "--quiet", base + "^{commit}")
    parent = auth.home() / "worktrees" / (re.sub(r"[^A-Za-z0-9_.-]", "-", root.name) or "repository")
    parent.mkdir(parents=True, exist_ok=True)
    target = parent / (re.sub(r"[^A-Za-z0-9_.-]", "-", branch)[:60] + "-" + format(time.time_ns() % 16**6, "06x"))
    git(root, "worktree", "add", "-b", branch, str(target), *([base] if base else []), timeout=120)
    return target.resolve()


def merge_back(worktree: Path) -> dict[str, Any]:
    """Merge the branch of a linked worktree into the branch checked out in the repository's main folder. Refused,
    not half done, when the main folder has changes of its own; a merge that conflicts is aborted."""
    root = git_root(worktree)
    main = main_worktree(root)
    require(main != root, "This conversation is not in a linked worktree.")
    branch = _try(root, "branch", "--show-current")
    require(branch, "The worktree is not on a branch.")
    require(not branch.startswith("-"), "Invalid branch name.")
    require(not git(root, "status", "--porcelain=v1", "--untracked-files=no").strip(),
            "Commit the worktree's changes first: only commits are merged.", 409)
    target = _try(main, "branch", "--show-current")
    require(target, "The main folder is not on a branch.", 409)
    require(target != branch, "The main folder has this branch checked out already.", 409)
    require(not git(main, "status", "--porcelain=v1", "--untracked-files=no").strip(),
            f"The main folder ({main}) has uncommitted changes. Commit or stash them, then merge again.", 409)
    try:
        out = git(main, "merge", "--no-ff", "--no-edit", branch, timeout=120)
    except WorkbenchError as exc:
        _try(main, "merge", "--abort")
        raise WorkbenchError(f"The merge into {target} conflicts, so it was undone; nothing changed in {main}. "
                             f"Merge in a terminal to resolve it.\n\n{exc}", 409) from None
    return {"output": out, "into": target, "main": str(main), "branch": branch}
