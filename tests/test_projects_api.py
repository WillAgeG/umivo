"""Tests for project creation, folder/file upload, and GitLab/Git clone APIs in umivo.server."""
from __future__ import annotations

import base64
from pathlib import Path
import pytest

from umivo import server


def test_validate_git_clone_url_supports_gitlab_and_github_shorthand():
    url, name = server._validate_git_clone_url("team/platform", "gitlab")
    assert url == "https://gitlab.com/team/platform"
    assert name == "platform"

    url2, name2 = server._validate_git_clone_url("https://gitlab.company.ru/team/app.git", "gitlab")
    assert url2 == "https://gitlab.company.ru/team/app.git"
    assert name2 == "app"

    url3, name3 = server._validate_git_clone_url("octocat/hello-world", "github")
    assert url3 == "https://github.com/octocat/hello-world"
    assert name3 == "hello-world"


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "http://gitlab.umivo.pro/umivo/platform.git",
        "file:///etc/passwd",
        "https://127.0.0.1/repo.git",
        "https://169.254.169.254/latest/meta-data",
        "https://10.0.0.5/internal/repo.git",
        "https://umivo-api/secret",
        "https://localhost/repo.git",
        "git@gitlab.umivo.pro:umivo/platform.git",
        "--upload-pack=evil",
        "https://gitlab.umivo.pro/../../etc/passwd",
    ],
)
def test_validate_git_clone_url_blocks_ssrf_and_unsafe_inputs(bad_url):
    with pytest.raises(server.ApiError):
        server._validate_git_clone_url(bad_url, "gitlab")


def test_create_and_upload_project_files_stay_inside_sandbox(tmp_path, monkeypatch):
    home = tmp_path / "home"
    ws = tmp_path / "workspace"
    home.mkdir()
    ws.mkdir()
    monkeypatch.setenv("UMIVO_HOME", str(home))
    monkeypatch.setenv("UMIVO_WEB_CLOUD", "1")
    monkeypatch.setenv("UMIVO_WEB_SANDBOX_ROOT", str(ws))

    hub = server.Hub(ws)
    created = hub.create_project_folder("landing v2")
    created_path = Path(created["path"])
    assert created_path.is_dir()
    assert created_path.parent == ws.resolve()
    assert created["name"] == "landing-v2"

    # Folder upload strips shared root prefix and uses it as project folder name
    uploaded = hub.upload_project_files(
        "",
        [
            {"path": "my-service/README.md", "data": base64.b64encode(b"# Hello").decode()},
            {"path": "my-service/src/main.py", "data": base64.b64encode(b"print(1)\n").decode()},
        ],
    )
    up_dir = Path(uploaded["path"])
    assert uploaded["name"] == "my-service"
    assert uploaded["files"] == 2
    assert (up_dir / "README.md").read_text() == "# Hello"
    assert (up_dir / "src" / "main.py").read_text() == "print(1)\n"

    # Path traversal in uploaded paths is rejected cleanly
    with pytest.raises(server.ApiError):
        hub.upload_project_files(
            "evil",
            [{"path": "../escape.txt", "data": base64.b64encode(b"nope").decode()}],
        )


def test_clone_project_repo_enforces_connection_host_match(tmp_path, monkeypatch):
    from unittest.mock import patch

    ws = tmp_path / "workspace"
    home = tmp_path / "home"
    ws.mkdir()
    home.mkdir()
    monkeypatch.setenv("UMIVO_HOME", str(home))
    monkeypatch.setenv("UMIVO_WEB_CLOUD", "1")
    monkeypatch.setenv("UMIVO_WEB_SANDBOX_ROOT", str(ws))

    hub = server.Hub(ws)
    monkeypatch.setattr(
        hub.cloud_tasks.api,
        "resolve_connection_token",
        lambda cid: {
            "provider": "gitlab",
            "host": "gitlab.umivo.pro",
            "git_username": "oauth2",
            "git_token": "glpat-super-secret",
        },
    )

    called = {"run": False}

    def _forbid_run(*a, **kw):
        called["run"] = True
        raise AssertionError("git clone must not run when host mismatches connection")

    # Mismatched host MUST be refused before invoking git (prevents token exfiltration)
    with patch.object(server.subprocess, "run", side_effect=_forbid_run):
        with pytest.raises(server.ApiError) as exc_info:
            hub.clone_project_repo(
                "https://attacker.example/steal/repo.git",
                connection_id="conn-1",
            )
    assert exc_info.value.status == 400
    assert called["run"] is False

    # Shorthand uses connection's conn_host rather than hardcoding gitlab.com
    url, repo = server._validate_git_clone_url("team/app", "gitlab", default_host="gitlab.umivo.pro")
    assert url == "https://gitlab.umivo.pro/team/app"
    assert repo == "app"

    # Malformed port returns ApiError(400) instead of uncaught ValueError
    with pytest.raises(server.ApiError):
        server._validate_git_clone_url("https://github.com:notaport/org/repo", "github")


def test_cloud_sandbox_blocks_umivo_home_and_allows_legacy_siblings(tmp_path, monkeypatch):
    root = tmp_path / "user-root"
    home = root / "home"
    ws = root / "workspace"
    tmpdir = root / "tmp"
    legacy = root / "legacy-project"
    for d in (home, ws, tmpdir, legacy):
        d.mkdir(parents=True)
    (home / "auth.json").write_text('{"api_keys":{"UMIVO_API_KEY":"umv_secret"}}', encoding="utf-8")

    monkeypatch.setenv("UMIVO_HOME", str(home))
    monkeypatch.setenv("UMIVO_WEB_CLOUD", "1")
    monkeypatch.setenv("UMIVO_WEB_SANDBOX_ROOT", str(root))

    hub = server.Hub(ws)

    # Reserved dirs (home, parent root, tmp) MUST be refused as project folders
    for forbidden in (root, home, tmpdir):
        with pytest.raises(server.ApiError) as exc_info:
            hub.folder(str(forbidden))
        assert exc_info.value.status == 403

    # Workspace and legacy sibling projects still work
    assert hub.folder(str(ws)) == ws.resolve()
    assert hub.folder(str(legacy)) == legacy.resolve()

    # New projects land in workspace/, not as siblings of home/
    created = hub.create_project_folder("fresh-app")
    assert Path(created["path"]).parent == ws.resolve()

    # Folder browsing under ~ never reveals home/ or tmp/
    listed = server.folders_search({"query": "~/"})
    assert listed["home"] == str(ws.resolve())
    assert all("/home" not in p and "/tmp" not in p for p in listed["paths"])


def test_cloud_tasks_blocks_ssrf_hosts_traversal_and_branch_flags():
    import urllib.request
    from umivo import cloud_tasks

    for bad_host in ("169.254.169.254", "127.0.0.1", "localhost", "umivo-api.internal", "gitlab.com/evil#", "bad host"):
        with pytest.raises(RuntimeError):
            cloud_tasks.create_remote_pr_or_mr(
                provider="gitlab",
                host=bad_host,
                repo_full_name="team/app",
                head_branch="umivo/fix",
                base_branch="main",
                title="Fix",
                body="Desc",
                token="glpat-secret",
            )

    for bad_repo in ("org/repo/../../user/keys", "onlyone", "org/..", "org/repo?x=1"):
        with pytest.raises(RuntimeError):
            cloud_tasks.create_remote_pr_or_mr(
                provider="github",
                host="github.com",
                repo_full_name=bad_repo,
                head_branch="umivo/fix",
                base_branch="main",
                title="Fix",
                body="Desc",
                token="ghp_secret",
            )

    for bad_branch in ("", "--delete", "../main", "feat.lock", "a//b"):
        with pytest.raises(ValueError):
            cloud_tasks._validate_branch_name(bad_branch)

    # Cross-origin redirect strips GitLab PRIVATE-TOKEN
    handler = cloud_tasks._GitApiRedirectHandler()
    req = urllib.request.Request(
        "https://gitlab.example/api/v4/projects/1/merge_requests",
        headers={"PRIVATE-TOKEN": "glpat-secret", "Authorization": "Bearer secret"},
        method="GET",
    )
    redirected = handler.redirect_request(req, None, 302, "Found", {}, "https://evil.example/steal")
    assert redirected is not None
    all_hdrs = {k.lower() for k in (*redirected.headers, *redirected.unredirected_hdrs)}
    assert "private-token" not in all_hdrs
    assert "authorization" not in all_hdrs
