"""Cloud repository environment setup, GitHub/GitLab API PR/MR creation, and asynchronous
background task execution for Umivo Cloud.

Invariants:
  - Raw Git tokens and env secrets are never written to `.git/config`, project files, or transcripts;
    they are fetched on demand from `umivo-api`, passed via ephemeral `GIT_ASKPASS` or in-memory env,
    and masked in logs/errors.
  - Background tasks run in linked git worktrees on dedicated feature branches while `active_count() > 0`
    keeps `web_gateway.py` from reaping or LRU-evicting the user's container.
"""
from __future__ import annotations

import http.client
import ipaddress
import json
import os
import re
import secrets
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from umivo import docker_runtime, gitflow, session, umivo_cloud
from umivo.runtime import auth

SETUP_TIMEOUT_S = 300
PUSH_TIMEOUT_S = 120
_API_MAX_BYTES = 4 * 1024 * 1024
_ERR_MAX_BYTES = 65536
BRANCH_SLUG_RE = re.compile(r"[^a-z0-9]+")
_BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,119}$")
_GH_SEG_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
_BLOCKED_API_HOSTS = frozenset({
    "localhost", "localhost.localdomain", "ip6-localhost", "metadata.google.internal",
    "umivo-api", "umivo-web", "umivo-admin", "umivo-postgres", "umivo-redis",
    "new-api", "umivo-caddy", "umivo-gitlab", "umivo-api.internal",
})
_LINKS_LOCK = threading.Lock()
try:
    _TASK_MAX_WAIT_S = max(300, int(os.environ.get("UMIVO_TASK_MAX_RUNTIME_S") or "14400"))
except ValueError:
    _TASK_MAX_WAIT_S = 14400
_ASKPASS_SH = (
    "#!/bin/sh\n"
    'case "$1" in\n'
    "  *Username*|*username*) printf '%s\\n' \"$UMIVO_GIT_USER\" ;;\n"
    "  *) printf '%s\\n' \"$UMIVO_GIT_TOKEN\" ;;\n"
    "esac\n"
)


class _GitApiRedirectHandler(auth._SafeRedirectHandler):
    """Strip GitLab PRIVATE-TOKEN in addition to standard credentials on cross-origin redirects."""

    def redirect_request(self, req: urllib.request.Request, fp: Any, code: int, msg: str,
                         headers: Any, newurl: str) -> urllib.request.Request | None:
        old_origin = auth._url_origin(req.full_url)
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is not None and old_origin != auth._url_origin(newurl):
            for hdr_map in (new_req.headers, new_req.unredirected_hdrs):
                for key in list(hdr_map):
                    if key.lower() == "private-token":
                        hdr_map.pop(key, None)
        return new_req


def _safe_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(_GitApiRedirectHandler(), urllib.request.HTTPSHandler(context=auth.ssl_context()))


def _validate_branch_name(branch: str, *, label: str = "ветки") -> str:
    clean = str(branch or "").strip()
    if (
        not clean
        or not _BRANCH_RE.fullmatch(clean)
        or ".." in clean
        or "//" in clean
        or clean.endswith(("/", ".lock"))
    ):
        raise ValueError(f"Недопустимое имя {label} Git: {clean!r}")
    return clean


def _validate_git_api_host(host: str) -> str:
    raw = (host or "gitlab.com").strip()
    if raw.lower().startswith("https://"):
        raw = raw[8:]
    raw = raw.rstrip("/")
    if not raw or any(ch.isspace() or ord(ch) < 32 for ch in raw) or any(ch in raw for ch in "/?#@\\"):
        raise RuntimeError("Недопустимый хост GitLab API.")
    try:
        parsed = urllib.parse.urlsplit(f"https://{raw}")
        port = parsed.port
    except ValueError as exc:
        raise RuntimeError("Недопустимый хост GitLab API.") from exc
    hostname = (parsed.hostname or "").strip().lower().rstrip(".")
    if (
        not hostname
        or "." not in hostname
        or parsed.username
        or parsed.password
        or parsed.path
        or parsed.query
        or parsed.fragment
        or hostname in _BLOCKED_API_HOSTS
        or hostname.endswith((".internal", ".local"))
    ):
        raise RuntimeError("Этот хост запрещён для GitLab API.")
    try:
        ip = ipaddress.ip_address(hostname)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
            raise RuntimeError("Внутренние IP-адреса запрещены для GitLab API.")
    except ValueError:
        pass
    return f"{hostname}:{port}" if port else hostname


def _mask_secrets(text: str, secrets_list: list[str]) -> str:
    for sec in secrets_list:
        if sec and len(sec) >= 4:
            text = text.replace(sec, "***")
    return text


def _env_links_path() -> Path:
    return auth.home() / "project-envs.json"


def load_project_env_links() -> dict[str, dict[str, Any]]:
    try:
        data = json.loads(_env_links_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_project_env_link(project_path: Path, meta: dict[str, Any]) -> None:
    with _LINKS_LOCK:
        links = load_project_env_links()
        links[str(project_path.resolve())] = {
            "environment_id": str(meta.get("environment_id") or ""),
            "connection_id": str(meta.get("connection_id") or ""),
            "provider": str(meta.get("provider") or "git"),
            "host": str(meta.get("host") or ""),
            "repo_full_name": str(meta.get("repo_full_name") or ""),
            "repo_url": str(meta.get("repo_url") or ""),
            "default_branch": str(meta.get("default_branch") or "main"),
            "cache_enabled": bool(meta.get("cache_enabled", True)),
            "auto_pr": bool(meta.get("auto_pr", False)),
            "notify_telegram": bool(meta.get("notify_telegram", True)),
            "updated_at": time.time(),
        }
        session._atomic_write_json(_env_links_path(), links)


def _save_env_link_from_data(repo_path: Path, env_data: dict[str, Any], *, auto_pr: bool | None = None) -> None:
    save_project_env_link(repo_path, {
        "environment_id": env_data.get("id") or "",
        "connection_id": env_data.get("connection_id") or "",
        "provider": env_data.get("provider") or "git",
        "host": env_data.get("host") or "",
        "repo_full_name": env_data.get("repo_full_name") or "",
        "repo_url": env_data.get("repo_url") or "",
        "default_branch": env_data.get("default_branch") or "main",
        "cache_enabled": env_data.get("cache_enabled", True),
        "auto_pr": env_data.get("auto_pr", False) if auto_pr is None else auto_pr,
        "notify_telegram": env_data.get("notify_telegram", True),
    })


def lookup_project_env_link(cwd: Path) -> dict[str, Any] | None:
    links = load_project_env_links()
    resolved = cwd.resolve()
    candidates = [resolved]
    try:
        main = gitflow.main_worktree(resolved)
        if main != resolved:
            candidates.append(main)
    except Exception:  # noqa: BLE001
        pass
    for base in candidates:
        for p in (base, *base.parents):
            hit = links.get(str(p))
            if isinstance(hit, dict):
                return hit
    return None


def _build_env_and_masks(
    env_vars: dict[str, str] | None,
    secret_vars: dict[str, str] | None,
    cache_enabled: bool,
    *,
    include_base: bool = False,
    create_cache_dir: bool = False,
) -> tuple[dict[str, str], list[str]]:
    env: dict[str, str] = {}
    if include_base:
        env.update({
            "PATH": os.environ.get("PATH") or "/usr/local/bin:/usr/bin:/bin",
            "HOME": os.environ.get("HOME") or str(Path.home()),
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "TMPDIR": os.environ.get("TMPDIR") or "/tmp",
        })
    if cache_enabled:
        cache_dir = os.environ.get("UMIVO_CACHE_DIR") or str(Path.home() / ".cache" / "umivo")
        if create_cache_dir:
            Path(cache_dir).mkdir(parents=True, exist_ok=True)
        env.update(docker_runtime.cache_env_vars(cache_dir))
    for k, v in (env_vars or {}).items():
        env[str(k)] = str(v)
    masked: list[str] = []
    for k, v in (secret_vars or {}).items():
        sv = str(v)
        env[str(k)] = sv
        if len(sv) >= 4:
            masked.append(sv)
    return env, masked


class CloudApiClient:
    """Scoped HTTP client from isolated worker container -> `umivo-api`."""

    def __init__(self, api_origin: str | None = None, api_key: str | None = None) -> None:
        self.api_origin = (api_origin or umivo_cloud.origin()).rstrip("/")
        self._explicit_key = api_key

    def _api_key(self) -> str:
        if self._explicit_key:
            return self._explicit_key
        key = str(auth.Store().api_keys().get("UMIVO_API_KEY") or os.environ.get("UMIVO_API_KEY") or "").strip()
        if not key:
            raise RuntimeError("Отсутствует ключ авторизации Umivo (UMIVO_API_KEY).")
        return key

    def _request(self, method: str, path: str, body: dict[str, Any] | None = None, timeout: float = 20.0) -> dict[str, Any]:
        api_key = self._api_key()
        headers = {"Authorization": f"Bearer {api_key}", "Accept": "application/json", "X-Umivo-Harness": "umivo-web"}
        raw: bytes | None = None
        if body is not None:
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(f"{self.api_origin}{path}", data=raw, headers=headers, method=method)
        try:
            with _safe_opener().open(req, timeout=timeout) as resp:
                data = auth.read_bounded(resp, _API_MAX_BYTES)
                parsed = json.loads(data.decode("utf-8", "replace")) if data else {}
                return parsed if isinstance(parsed, dict) else {}
        except urllib.error.HTTPError as exc:
            err_body = (exc.read(_ERR_MAX_BYTES) if exc.fp is not None else b"").decode("utf-8", "replace")
            msg = f"HTTP {exc.code}"
            try:
                j = json.loads(err_body)
                if isinstance(j, dict):
                    err_obj = j.get("error")
                    if isinstance(err_obj, dict) and err_obj.get("message"):
                        msg = str(err_obj["message"])
                    elif isinstance(err_obj, str):
                        msg = err_obj
            except ValueError:
                pass
            raise RuntimeError(_mask_secrets(msg, [api_key])) from exc
        except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError, ValueError) as exc:
            raise RuntimeError(_mask_secrets(f"Ошибка связи с Umivo API: {exc}", [api_key])) from exc

    def resolve_connection_token(self, connection_id: str) -> dict[str, Any]:
        return self._request("POST", f"/api/v1/integrations/git/connections/{urllib.parse.quote(connection_id.strip(), safe='')}/token", {})

    def resolve_environment(self, environment_id: str) -> dict[str, Any]:
        return self._request("POST", f"/api/v1/cloud/environments/{urllib.parse.quote(environment_id.strip(), safe='')}/resolve", {})

    def create_task(self, payload: dict[str, Any]) -> dict[str, Any]:
        res = self._request("POST", "/api/v1/cloud/tasks", payload)
        return res.get("task") if isinstance(res.get("task"), dict) else res

    def update_task(self, task_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", f"/api/v1/cloud/tasks/{urllib.parse.quote(task_id.strip(), safe='')}/update", payload)

    def list_tasks(self) -> list[dict[str, Any]]:
        tasks = self._request("GET", "/api/v1/cloud/tasks").get("tasks")
        return tasks if isinstance(tasks, list) else []


def _git_with_askpass(
    args: list[str], *, cwd: Path | None = None, git_user: str = "", git_token: str = "", timeout: int = PUSH_TIMEOUT_S,
) -> subprocess.CompletedProcess[str]:
    env = {
        "PATH": os.environ.get("PATH") or "/usr/local/bin:/usr/bin:/bin",
        "HOME": os.environ.get("HOME") or str(Path.home()),
        "LANG": "C.UTF-8",
        "GIT_TERMINAL_PROMPT": "0",
    }
    askpass_path: Path | None = None
    try:
        if git_token:
            fd, tmp_name = tempfile.mkstemp(prefix="umivo-askpass-", suffix=".sh")
            askpass_path = Path(tmp_name)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(_ASKPASS_SH)
            os.chmod(askpass_path, 0o700)
            env.update({"GIT_ASKPASS": str(askpass_path), "UMIVO_GIT_USER": git_user or "oauth2", "UMIVO_GIT_TOKEN": git_token})
        return subprocess.run(
            ["git", *args], cwd=str(cwd) if cwd else None,
            capture_output=True, text=True, env=env, timeout=timeout,
        )
    finally:
        if askpass_path is not None:
            try:
                askpass_path.unlink(missing_ok=True)
            except OSError:
                pass


def run_setup_script(
    script: str, cwd: Path, *, env_vars: dict[str, str] | None = None, secret_vars: dict[str, str] | None = None,
    cache_enabled: bool = True, timeout_s: int = SETUP_TIMEOUT_S,
) -> tuple[bool, str]:
    """Execute environment setup script (`setup.sh`) with cache dirs and in-memory secrets."""
    clean = (script or "").strip()
    if not clean:
        return True, ""
    run_env, masked = _build_env_and_masks(env_vars, secret_vars, cache_enabled, include_base=True, create_cache_dir=True)
    try:
        proc = subprocess.run(
            ["bash", "-lc", clean], cwd=str(cwd), env=run_env, capture_output=True,
            text=True, encoding="utf-8", errors="replace", timeout=timeout_s,
        )
        combined = _mask_secrets(((proc.stdout or "") + "\n" + (proc.stderr or "")).strip(), masked)
        if len(combined) > 8000:
            combined = combined[:4000] + "\n…\n" + combined[-4000:]
        return proc.returncode == 0, combined
    except subprocess.TimeoutExpired:
        return False, f"Скрипт setup.sh превысил таймаут ({timeout_s}с)."
    except OSError as exc:
        return False, f"Не удалось запустить setup.sh: {exc}"


def create_remote_pr_or_mr(
    *, provider: str, host: str, repo_full_name: str, head_branch: str, base_branch: str,
    title: str, body: str, token: str, auth_kind: str = "oauth",
) -> str:
    """Create (or locate existing) Pull Request on GitHub or Merge Request on GitLab via REST API."""
    clean_token = str(token or "").strip()
    if not clean_token or any(ch in clean_token for ch in "\r\n\x00"):
        raise RuntimeError("Нет корректного токена подключения Git для создания PR/MR.")
    repo = repo_full_name.strip().strip("/").removesuffix(".git")
    if not repo or any(ord(ch) < 32 for ch in repo):
        raise RuntimeError("Некорректное имя репозитория для создания PR/MR.")
    clean_title = (title.strip() or f"Umivo: {head_branch}")[:240]
    clean_body = (body.strip() or "Изменения подготовлены облачным агентом Umivo.")[:16000]
    base = base_branch or "main"

    if provider == "github":
        parts = repo.split("/")
        if len(parts) != 2 or any(p in ("", ".", "..") or not _GH_SEG_RE.fullmatch(p) for p in parts):
            raise RuntimeError("Некорректное имя GitHub-репозитория (ожидается owner/repo).")
        owner_q = urllib.parse.quote(parts[0], safe="")
        name_q = urllib.parse.quote(parts[1], safe="")
        api_url = f"https://api.github.com/repos/{owner_q}/{name_q}/pulls"
        payload = {"title": clean_title, "head": head_branch, "base": base, "body": clean_body}
        headers = {"Authorization": f"Bearer {clean_token}", "Accept": "application/vnd.github+json", "User-Agent": "Umivo-Cloud/1.0", "Content-Type": "application/json"}
        url_field, dup_code, label, empty_err = "html_url", 422, "GitHub PR", "GitHub не вернул ссылку на Pull Request."
        lookup_qs = {"head": f"{parts[0]}:{head_branch}", "state": "open"}
    else:
        if ".." in repo.split("/"):
            raise RuntimeError("Некорректный путь проекта GitLab.")
        clean_host = _validate_git_api_host(host)
        api_url = f"https://{clean_host}/api/v4/projects/{urllib.parse.quote(repo, safe='')}/merge_requests"
        payload = {"source_branch": head_branch, "target_branch": base, "title": clean_title, "description": clean_body}
        headers = {"Accept": "application/json", "User-Agent": "Umivo-Cloud/1.0", "Content-Type": "application/json",
                   ("Authorization" if auth_kind == "oauth" else "PRIVATE-TOKEN"): (f"Bearer {clean_token}" if auth_kind == "oauth" else clean_token)}
        url_field, dup_code, label, empty_err = "web_url", 409, "GitLab MR", "GitLab не вернул ссылку на Merge Request."
        lookup_qs = {"source_branch": head_branch, "state": "opened"}

    opener = _safe_opener()
    req = urllib.request.Request(api_url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
    try:
        with opener.open(req, timeout=20) as resp:
            data = json.loads(auth.read_bounded(resp, _API_MAX_BYTES).decode("utf-8", "replace"))
            if isinstance(data, dict) and data.get(url_field):
                return str(data[url_field])
    except urllib.error.HTTPError as exc:
        err_raw = _mask_secrets((exc.read(_ERR_MAX_BYTES) if exc.fp is not None else b"").decode("utf-8", "replace"), [clean_token])
        if exc.code == dup_code:
            qreq = urllib.request.Request(f"{api_url}?{urllib.parse.urlencode(lookup_qs)}", headers=headers, method="GET")
            try:
                with opener.open(qreq, timeout=15) as qresp:
                    arr = json.loads(auth.read_bounded(qresp, _API_MAX_BYTES).decode("utf-8", "replace"))
                    if isinstance(arr, list) and arr and isinstance(arr[0], dict) and arr[0].get(url_field):
                        return str(arr[0][url_field])
            except Exception:  # noqa: BLE001
                pass
        raise RuntimeError(f"{label} error ({exc.code}): {err_raw[:240]}") from exc
    except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError, ValueError) as exc:
        raise RuntimeError(_mask_secrets(f"{label} error: {exc}", [clean_token])) from exc
    raise RuntimeError(empty_err)


def _slug_branch_name(prompt: str) -> str:
    slug = BRANCH_SLUG_RE.sub("-", prompt.lower()).strip("-")[:28].strip("-") or "task"
    return f"umivo/{slug}-{secrets.token_hex(3)}"


def _ensure_git_identity(repo_dir: Path) -> None:
    for key, val in (("user.name", "Umivo Cloud Agent"), ("user.email", "agent@umivo.pro")):
        chk = _git_with_askpass(["config", "--get", key], cwd=repo_dir, timeout=10)
        if chk.returncode != 0 or not chk.stdout.strip():
            _git_with_askpass(["config", key, val], cwd=repo_dir, timeout=10)


def _try_configure(ctrl: Any, key: str, value: str | None) -> None:
    if isinstance(value, str) and value.strip():
        try:
            ctrl.configure(key, value.strip())
        except Exception:  # noqa: BLE001
            pass


class CloudTaskManager:
    """Runs asynchronous background tasks inside the user's isolated worker container."""

    def __init__(self, api_client: CloudApiClient | None = None) -> None:
        self.api = api_client or CloudApiClient()
        self._lock = threading.Lock()
        self._env_locks: dict[str, threading.Lock] = {}
        self._active: dict[str, dict[str, Any]] = {}

    def _env_lock(self, env_id: str) -> threading.Lock:
        with self._lock:
            return self._env_locks.setdefault(env_id or "_", threading.Lock())

    def active_count(self) -> int:
        with self._lock:
            return len(self._active)

    def active_tasks(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(v) for v in self._active.values()]

    def _find_or_clone_env_repo(self, hub: Any, env_data: dict[str, Any]) -> Path:
        env_id = str(env_data.get("id") or "")
        default_branch = _validate_branch_name(str(env_data.get("default_branch") or "main"), label="базовой ветки")
        with self._env_lock(env_id):
            for p_str, meta in load_project_env_links().items():
                if meta.get("environment_id") == env_id:
                    p = Path(p_str)
                    if p.is_dir() and (p / ".git").exists():
                        _git_with_askpass(
                            ["fetch", "--depth", "1", "origin", "--", default_branch],
                            cwd=p, git_user=str(env_data.get("git_username") or ""),
                            git_token=str(env_data.get("git_token") or ""), timeout=60,
                        )
                        return p

            cloned = hub.clone_project_repo(
                env_data.get("repo_url"), provider=env_data.get("provider") or "gitlab",
                token=env_data.get("git_token") or "", username=env_data.get("git_username") or "",
                branch=env_data.get("default_branch") or "", name=env_data.get("name") or "",
            )
            repo_path = Path(cloned["path"]).resolve()
            _save_env_link_from_data(repo_path, env_data)
            return repo_path

    def connect_environment(self, hub: Any, environment_id: str, *, run_setup: bool = True) -> dict[str, Any]:
        env_data = self.api.resolve_environment(environment_id)
        repo_path = self._find_or_clone_env_repo(hub, env_data)
        setup_ok, setup_output = True, ""
        script = str(env_data.get("setup_script") or "")
        if run_setup and script.strip():
            setup_ok, setup_output = run_setup_script(
                script, repo_path,
                env_vars=env_data.get("env_vars") if isinstance(env_data.get("env_vars"), dict) else None,
                secret_vars=env_data.get("secrets") if isinstance(env_data.get("secrets"), dict) else None,
                cache_enabled=bool(env_data.get("cache_enabled", True)),
            )
        return {
            "path": str(repo_path), "name": repo_path.name,
            "environment_id": str(env_data.get("id") or environment_id),
            "repo_full_name": str(env_data.get("repo_full_name") or ""),
            "default_branch": str(env_data.get("default_branch") or "main"),
            "setup_ok": setup_ok, "setup_output": setup_output,
        }

    def launch_background_task(
        self, hub: Any, *, environment_id: str, prompt: str, branch_name: str = "",
        auto_pr: bool | None = None, notify_telegram: bool | None = None,
        model: str | None = None, reasoning_effort: str | None = None,
    ) -> dict[str, Any]:
        clean_prompt = str(prompt or "").strip()
        if not clean_prompt:
            raise ValueError("Укажите описание задачи для фонового запуска.")

        env_data = self.api.resolve_environment(environment_id)
        use_auto_pr = bool(env_data.get("auto_pr")) if auto_pr is None else bool(auto_pr)
        use_notify = bool(env_data.get("notify_telegram", True)) if notify_telegram is None else bool(notify_telegram)
        branch = _validate_branch_name(str(branch_name or "").strip() or _slug_branch_name(clean_prompt))
        repo_full_name = str(env_data.get("repo_full_name") or env_data.get("name") or "")

        task_row = self.api.create_task({
            "environment_id": environment_id, "repo_full_name": repo_full_name, "branch_name": branch,
            "prompt": clean_prompt, "status": "preparing", "auto_pr": use_auto_pr, "notify_telegram": use_notify,
        })
        task_id = str(task_row.get("id") or secrets.token_hex(12))
        with self._lock:
            self._active[task_id] = {
                "id": task_id, "status": "preparing", "repo_full_name": repo_full_name,
                "branch_name": branch, "started_at": time.time(),
            }
        threading.Thread(
            target=self._run_task_thread, name=f"umivo-cloud-task-{task_id[:8]}", daemon=True,
            kwargs={"hub": hub, "task_id": task_id, "env_data": env_data, "prompt": clean_prompt,
                    "branch": branch, "auto_pr": use_auto_pr, "model": model, "reasoning_effort": reasoning_effort},
        ).start()
        return {"ok": True, "task": task_row}

    def _run_task_thread(
        self, *, hub: Any, task_id: str, env_data: dict[str, Any], prompt: str,
        branch: str, auto_pr: bool, model: str | None, reasoning_effort: str | None,
    ) -> None:
        session_id = ""
        work_dir: Path | None = None
        try:
            repo_path = self._find_or_clone_env_repo(hub, env_data)
            default_branch = str(env_data.get("default_branch") or "main")
            chk = _git_with_askpass(["rev-parse", "--verify", "--quiet", f"origin/{default_branch}^{{commit}}"], cwd=repo_path, timeout=10)
            work_dir = gitflow.new_worktree(repo_path, branch, f"origin/{default_branch}" if chk.returncode == 0 else "")
            head_chk = _git_with_askpass(["rev-parse", "--verify", "--quiet", "HEAD^{commit}"], cwd=work_dir, timeout=10)
            base_rev = head_chk.stdout.strip() if head_chk.returncode == 0 else f"origin/{default_branch}"
            session.set_trust(work_dir, True)
            _save_env_link_from_data(work_dir, {**env_data, "default_branch": default_branch}, auto_pr=auto_pr)

            env_vars = env_data.get("env_vars") if isinstance(env_data.get("env_vars"), dict) else {}
            secret_vars = env_data.get("secrets") if isinstance(env_data.get("secrets"), dict) else {}
            cache_enabled = bool(env_data.get("cache_enabled", True))
            setup_script = str(env_data.get("setup_script") or "").strip()
            if setup_script:
                ok_setup, setup_out = run_setup_script(setup_script, work_dir, env_vars=env_vars, secret_vars=secret_vars, cache_enabled=cache_enabled)
                if not ok_setup:
                    raise RuntimeError(f"Ошибка setup.sh:\n{setup_out[:1200]}")

            ctrl = hub.create(work_dir)
            session_id = ctrl.dir.name
            _try_configure(ctrl, "permission_mode", "turbo")
            ctrl.agent.extra_env, ctrl.agent.masked_values = _build_env_and_masks(env_vars, secret_vars, cache_enabled)
            _try_configure(ctrl, "model", model)
            _try_configure(ctrl, "reasoning_effort", reasoning_effort)

            with self._lock:
                if task_id in self._active:
                    self._active[task_id].update({"status": "running", "session_id": session_id})
            self.api.update_task(task_id, {"status": "running", "session_id": session_id, "project_path": str(work_dir), "branch_name": branch})

            done_ev = threading.Event()
            outcome: dict[str, Any] = {"status": "done", "summary": ""}

            def _on_event(ev: dict[str, Any]) -> None:
                if ev.get("type") == "turn_end":
                    outcome["status"] = str(ev.get("status") or "done")
                    outcome["summary"] = str(ev.get("summary") or "")
                    done_ev.set()

            with ctrl.lock:
                ctrl.listeners.append(_on_event)
            try:
                ctrl.send(prompt)
                if not done_ev.wait(timeout=_TASK_MAX_WAIT_S):
                    try:
                        ctrl.interrupt()
                    except Exception:  # noqa: BLE001
                        pass
                    raise RuntimeError(f"Фоновая задача превысила лимит времени ({_TASK_MAX_WAIT_S}с).")
            finally:
                with ctrl.lock:
                    if _on_event in ctrl.listeners:
                        ctrl.listeners.remove(_on_event)

            summary = outcome["summary"].strip()
            if not summary:
                for ev in reversed(ctrl.agent.items if isinstance(ctrl.agent.items, list) else []):
                    if not isinstance(ev, dict) or ev.get("role") != "assistant":
                        continue
                    cval = ev.get("content")
                    if isinstance(cval, str) and cval.strip():
                        summary = cval.strip()[:1200]
                        break
                    if isinstance(cval, list):
                        parts = [
                            str(b.get("text") or "").strip()
                            for b in cval
                            if isinstance(b, dict) and b.get("type") in ("output_text", "text") and str(b.get("text") or "").strip()
                        ]
                        if parts:
                            summary = "\n".join(parts)[:1200]
                            break
            if outcome["status"] not in ("replied", "done"):
                raise RuntimeError(summary or f"Агент остановился со статусом: {outcome['status']}")

            pr_url = (
                self._maybe_commit_push_and_pr(
                    work_dir=work_dir, env_data=env_data, branch=branch, prompt=prompt, summary=summary, base_rev=base_rev,
                )
                if auto_pr and work_dir is not None else ""
            )
            self.api.update_task(task_id, {
                "status": "completed", "session_id": session_id, "project_path": str(work_dir) if work_dir else "",
                "branch_name": branch, "summary": summary[:3500], "pr_url": pr_url or None,
            })
        except Exception as exc:  # noqa: BLE001
            raw_secrets = env_data.get("secrets")
            secret_vals = [str(v) for v in raw_secrets.values()] if isinstance(raw_secrets, dict) else []
            err_msg = _mask_secrets(str(exc), [str(env_data.get("git_token") or ""), *secret_vals])
            try:
                self.api.update_task(task_id, {
                    "status": "failed", "session_id": session_id,
                    "project_path": str(work_dir) if work_dir else "", "branch_name": branch, "error_text": err_msg[:1800],
                })
            except Exception:  # noqa: BLE001
                pass
        finally:
            with self._lock:
                self._active.pop(task_id, None)

    def _maybe_commit_push_and_pr(
        self, *, work_dir: Path, env_data: dict[str, Any], branch: str, prompt: str, summary: str, base_rev: str = "",
    ) -> str:
        git_token = str(env_data.get("git_token") or "")
        provider = str(env_data.get("provider") or "git")
        repo_full_name = str(env_data.get("repo_full_name") or "")
        default_branch = _validate_branch_name(str(env_data.get("default_branch") or "main"), label="базовой ветки")
        clean_branch = _validate_branch_name(branch)

        _ensure_git_identity(work_dir)
        st = _git_with_askpass(["status", "--porcelain=v1"], cwd=work_dir, timeout=15)
        if st.returncode == 0 and st.stdout.strip():
            _git_with_askpass(["add", "--all"], cwd=work_dir, timeout=30)
            title_line = " ".join(prompt.split())[:72] or "Umivo Cloud task"
            _git_with_askpass(["commit", "-m", f"umivo: {title_line}"], cwd=work_dir, timeout=60)

        rev_range = f"{base_rev or f'origin/{default_branch}'}..HEAD"
        diff_cnt = _git_with_askpass(["rev-list", "--count", rev_range], cwd=work_dir, timeout=15)
        if not (diff_cnt.returncode == 0 and diff_cnt.stdout.strip().isdigit() and int(diff_cnt.stdout.strip()) > 0 and git_token):
            return ""

        push_res = _git_with_askpass(
            ["push", "--set-upstream", "origin", "--", clean_branch], cwd=work_dir,
            git_user=str(env_data.get("git_username") or ""), git_token=git_token, timeout=PUSH_TIMEOUT_S,
        )
        if push_res.returncode != 0:
            err = _mask_secrets((push_res.stderr or push_res.stdout or "git push failed").strip(), [git_token])
            raise RuntimeError(f"Не удалось выполнить git push: {err[:300]}")

        if provider in ("github", "gitlab") and repo_full_name:
            return create_remote_pr_or_mr(
                provider=provider, host=str(env_data.get("host") or ""), repo_full_name=repo_full_name,
                head_branch=branch, base_branch=default_branch,
                title=" ".join(prompt.split())[:100] or f"Umivo: {branch}",
                body=f"### Задача\n{prompt[:1500]}\n\n### Итог\n{summary[:3000] or 'Выполнено облачным агентом Umivo.'}",
                token=git_token, auth_kind=str(env_data.get("git_auth_kind") or "oauth"),
            )
        return ""
