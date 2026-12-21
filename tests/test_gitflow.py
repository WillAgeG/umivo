"""The header's Git action, worktree conversations, project scripts and putting single files back: all started by
the person, offline, with no model call."""
from __future__ import annotations

from pathlib import Path
import subprocess

import pytest

from umivo import gitflow, session
from repl_driver import wait_until
from test_server import Client
from test_workbench import create, get, git, post


@pytest.fixture()
def client(tmp_path):
    c = Client(tmp_path / "project")
    session.set_trust(c.hub.cwd, True)
    yield c
    c.close()


def repo(cwd: Path, remote: Path | None = None) -> None:
    git(cwd, "init", "-b", "main")
    git(cwd, "config", "user.name", "Test")
    git(cwd, "config", "user.email", "test@example.invalid")
    git(cwd, "config", "commit.gpgsign", "false")
    (cwd / "a.txt").write_text("one\n")
    git(cwd, "add", ".")
    git(cwd, "commit", "-m", "initial")
    if remote:
        remote.mkdir()
        git(remote, "init", "--bare", "-b", "main")
        git(cwd, "remote", "add", "origin", str(remote))
        git(cwd, "push", "-u", "origin", "main")


def many_branches(cwd: Path, count: int = 205) -> list[str]:
    repo(cwd)
    head = git(cwd, "rev-parse", "HEAD").strip()
    branches = [f"feature/{i:03d}" for i in range(count)]
    subprocess.run(["git", "update-ref", "--stdin"], cwd=cwd,
                   input="".join(f"create refs/heads/{branch} {head}\n" for branch in branches).encode("utf-8"),
                   capture_output=True, check=True)
    git(cwd, "switch", branches[0])
    return [*branches, "main"]


def test_summary_lists_every_local_branch_even_beyond_two_hundred(client):
    branches = many_branches(client.hub.cwd)
    status, summary = get(client, "git-summary", folder=str(client.hub.cwd), pr="0")
    assert status == 200
    assert summary["branch"] == "feature/000"
    assert summary["branches"] == branches


@pytest.mark.parametrize("state, expected", [
    ({"repo": False}, None),
    ({"branch": "", "changes": 1}, None),
    ({"changes": 2, "remote": ""}, "commit"),
    ({"changes": 2, "behind": 1}, "commit"),
    ({"changes": 2, "branch": "main"}, "commit-push"),
    ({"changes": 2, "branch": "feature"}, "commit-push-pr"),
    ({"changes": 2, "branch": "feature", "pr": {"state": "OPEN"}}, "commit-push"),
    ({"behind": 3}, "pull"),
    ({"behind": 3, "ahead": 1}, None),
    ({"ahead": 1, "branch": "main"}, "push"),
    ({"ahead": 1, "branch": "feature"}, "push-pr"),
    ({"branch": "feature", "pr": {"state": "OPEN"}}, "view-pr"),
    ({"branch": "feature"}, "pr"),
    ({"branch": "main"}, None),
])
def test_the_quick_action_follows_the_branch(state, expected):
    base = {"repo": True, "branch": "feature", "changes": 0, "remote": "origin", "upstream": "origin/x",
            "ahead": 0, "behind": 0, "default": "main", "pr": None}
    found = gitflow.quick_action({**base, **state})
    assert found["action"] == expected and found["label"]
    assert expected or found["hint"]


def test_git_panel_shows_an_orphan_branch_before_its_first_commit(client):
    cwd = client.hub.cwd
    repo(cwd)
    git(cwd, "switch", "--orphan", "pages")
    (cwd / "index.html").write_text("new site")
    sid = create(client)
    status, panel = get(client, "git", sid)
    assert status == 200, panel
    assert panel["branch"] == "pages" and panel["log"] == ""
    assert [row["path"] for row in panel["files"]] == ["index.html"]
    git(cwd, "switch", "--detach", "main")
    assert "initial" in get(client, "git", sid)[1]["log"]


def test_web_addresses_of_remotes():
    assert gitflow.web_url("git@github.com:me/proj.git") == "https://github.com/me/proj"
    assert gitflow.web_url("https://github.com/me/proj.git") == "https://github.com/me/proj"
    assert gitflow.web_url("ssh://git@gitlab.example.com:22/team/proj.git") == "https://gitlab.example.com/team/proj"
    assert gitflow.web_url("/some/local/path") is None


def test_commit_and_push_from_the_header_and_the_pr_page_without_gh(client, tmp_path, monkeypatch):
    monkeypatch.setattr(gitflow.shutil, "which", lambda name: None if name == "gh" else "/usr/bin/" + name)
    cwd = client.hub.cwd
    repo(cwd, tmp_path / "remote.git")
    git(cwd, "remote", "set-url", "--push", "origin", str(tmp_path / "remote.git"))
    sid = create(client)
    (cwd / "b.txt").write_text("two\n")
    status, s = get(client, "git-summary", sid)
    assert status == 200 and s["branch"] == "main" and s["changes"] == 1 and s["changed"] == ["b.txt"]
    assert s["quick"]["action"] == "commit-push"
    assert post(client, "git", sid, action="commit-push", message="add b")[0] == 400      # a push is confirmed
    status, done = post(client, "git", sid, action="commit-push", message="add b", confirm=True)
    assert status == 200, done
    assert "add b" in git(tmp_path / "remote.git", "log", "--format=%s", "-1")
    git(cwd, "switch", "-c", "feature")
    (cwd / "c.txt").write_text("three\n")
    s = get(client, "git-summary", sid)[1]
    assert s["quick"]["action"] == "commit-push-pr"
    git(cwd, "remote", "set-url", "origin", "git@github.com:me/proj.git")
    git(cwd, "remote", "set-url", "--push", "origin", str(tmp_path / "remote.git"))
    status, pr = post(client, "git", sid, action="create-pr", message="add c", confirm=True)
    assert status == 200, pr
    assert pr["url"] == "https://github.com/me/proj/compare/main...feature?expand=1" and not pr["created"]
    assert "feature" in git(tmp_path / "remote.git", "branch")


@pytest.mark.parametrize("remote_url, remote, branch, remote_branch, expected_base, encoded", [
    ("https://gitlab.com/team/platform/project.git", "origin", "feature/login", "feature/login",
     "https://gitlab.com/team/platform/project", "feature%2Flogin"),
    ("git@gitlab.com:team/platform/project.git", "origin", "fix/#123", "fix/#123",
     "https://gitlab.com/team/platform/project", "fix%2F%23123"),
    ("ssh://git@gitlab.umivo.pro:2222/team/app.git", "origin", "feat/ui", "feat/ui",
     "https://gitlab.umivo.pro/team/app", "feat%2Fui"),
    ("https://gitlab.company.ru/org/service.git", "team/gitlab", "local", "feature/a&b",
     "https://gitlab.company.ru/org/service", "feature%2Fa%26b"),
])
def test_pushed_gitlab_branches_offer_mr_form_without_gh(client, tmp_path, monkeypatch,
                                                         remote_url, remote, branch, remote_branch,
                                                         expected_base, encoded):
    def no_gh(*args, **kwargs):
        pytest.fail("GitLab must not run gh")

    monkeypatch.setattr(gitflow.shutil, "which", lambda name: "/bin/gh" if name == "gh" else None)
    monkeypatch.setattr(gitflow, "run", no_gh)
    cwd = client.hub.cwd
    repo(cwd, tmp_path / "remote.git")
    if remote != "origin":
        git(cwd, "remote", "rename", "origin", remote)
    target = "release/#stable"
    git(cwd, "push", remote, f"main:refs/heads/{target}")
    git(cwd, "symbolic-ref", f"refs/remotes/{remote}/HEAD", f"refs/remotes/{remote}/{target}")
    git(cwd, "switch", "-c", branch)
    git(cwd, "commit", "--allow-empty", "-m", "work")
    git(cwd, "push", "-u", remote, f"{branch}:refs/heads/{remote_branch}")
    git(cwd, "remote", "set-url", remote, remote_url)
    sid = create(client)
    url = (f"{expected_base}/-/merge_requests/new?"
           f"merge_request%5Bsource_branch%5D={encoded}&merge_request%5Btarget_branch%5D=release%2F%23stable")
    status, summary = get(client, "git-summary", sid)
    assert status == 200 and summary["quick"] == {"label": "Create MR", "action": "mr"}
    assert summary["mr_url"] == url and summary["pr"] is None and summary["gitlab"] is True

    def no_push(*args, **kwargs):
        pytest.fail("Opening a GitLab form must not push")

    monkeypatch.setattr(gitflow, "push", no_push)
    assert gitflow.create_pr(cwd) == {"url": url, "created": False}
    (cwd / "a.txt").write_text("uncommitted")
    assert get(client, "git-summary", sid)[1]["quick"]["action"] == "commit-push"
    git(cwd, "commit", "-am", "local change")
    summary = get(client, "git-summary", sid)[1]
    assert summary["quick"]["action"] == "push" and summary["mr_url"] is None


def test_gitlab_push_without_upstream_lets_site_pick_unknown_target(tmp_path):
    cwd = tmp_path / "project"
    cwd.mkdir()
    repo(cwd, tmp_path / "remote.git")
    git(cwd, "config", "push.autoSetupRemote", "false")
    git(cwd, "switch", "-c", "feature")
    git(cwd, "commit", "--allow-empty", "-m", "work")
    git(cwd, "push", "origin", "feature")
    git(cwd, "remote", "set-url", "origin", "https://gitlab.com/team/project.git")
    summary = gitflow.summary(cwd)
    assert not summary["upstream"] and not summary["default"] and summary["ahead"] == 0
    assert summary["quick"] == {"label": "Create MR", "action": "mr"}
    assert summary["mr_url"] == ("https://gitlab.com/team/project/-/merge_requests/new?"
                                 "merge_request%5Bsource_branch%5D=feature")
    git(cwd, "commit", "--allow-empty", "-m", "not pushed")
    summary = gitflow.summary(cwd)
    assert summary["quick"] == {"label": "Push", "action": "push"} and summary["mr_url"] is None


def test_github_remote_keeps_gh_workflow(client, tmp_path, monkeypatch):
    calls = []
    url = "https://github.com/me/proj/pull/42"

    def gh(root, args, *, timeout):
        calls.append(args)
        return "{}" if args[2] == "view" else url

    monkeypatch.setattr(gitflow.shutil, "which", lambda name: "/bin/gh" if name == "gh" else None)
    monkeypatch.setattr(gitflow, "run", gh)
    cwd = client.hub.cwd
    repo(cwd, tmp_path / "remote.git")
    git(cwd, "switch", "-c", "feature")
    git(cwd, "commit", "--allow-empty", "-m", "work")
    git(cwd, "push", "-u", "origin", "feature")
    git(cwd, "remote", "set-url", "origin", "https://github.com/me/proj.git")
    sid = create(client)
    status, summary = get(client, "git-summary", sid)
    assert status == 200 and summary["quick"] == {"label": "Create PR", "action": "pr"}
    assert summary["mr_url"] is None and summary["gitlab"] is False
    status, pr = post(client, "git", sid, action="create-pr", confirm=True)
    assert status == 200 and pr["created"] and pr["url"] == url
    assert calls == [["gh", "pr", "view", "feature", "--json", "number,url,state,title"],
                     ["gh", "pr", "create", "--head", "feature", "--base", "main", "--fill"]]


def test_a_conversation_in_a_new_worktree_is_listed_under_its_project_and_merges_back(client):
    cwd = client.hub.cwd
    repo(cwd)
    status, data = client.request("/api/sessions", {"cwd": str(cwd), "worktree": {"branch": "fh/task"}})
    assert status == 200, data
    sid = data["id"]
    info = session.info(session.sessions_dir() / sid)
    work = Path(info["cwd"])
    assert info["project"] == str(cwd) and info["worktree"]["branch"] == "fh/task" and work != cwd
    assert git(work, "branch", "--show-current").strip() == "fh/task"
    assert client.hub.controller(sid).agent.cfg.get("project_instructions") is True     # the project is trusted
    status, again = client.request("/api/sessions", {"cwd": str(cwd), "worktree": {"branch": "fh/task"}})
    assert status == 409 and "already exists" in again["error"]
    (work / "a.txt").write_text("from the worktree\n")
    s = get(client, "git-summary", sid)[1]
    assert s["worktree"] and s["main"] == str(cwd.resolve())
    status, refused = post(client, "git", sid, action="merge-back", confirm=True)
    assert status == 409 and "Commit the worktree" in refused["error"]
    git(work, "commit", "-am", "work")
    status, merged = post(client, "git", sid, action="merge-back", confirm=True)
    assert status == 200 and merged["into"] == "main", merged
    assert (cwd / "a.txt").read_text() == "from the worktree\n"
    listed = {**session.info(session.sessions_dir() / sid), "has_messages": True}
    projects = client.hub.projects(None, found=[listed])
    assert [(p["path"], [r["branch"] for r in p["sessions"]]) for p in projects] == [(str(cwd), ["fh/task"])]


def test_project_scripts_are_the_persons_and_run_in_a_terminal(client):
    from fakes import py_cmd
    cwd = client.hub.cwd
    cmd = py_cmd("print('hi-' + 'there')")
    status, saved = post(client, "scripts", None, folder=str(cwd),
                         items=[{"name": "Say hi", "command": cmd, "setup": True}])
    assert status == 200 and saved["items"][0]["setup"] is True
    assert post(client, "scripts", None, folder="/")[0] == 404                  # only a project of the sidebar
    assert post(client, "scripts", None, folder=str(cwd), items=[{"name": "x", "command": "a\nb"}])[0] == 400
    sid = create(client)
    assert get(client, "scripts", sid)[1]["items"][0]["name"] == "Say hi"
    assert session.load_settings()["project_scripts"][str(cwd)][0]["command"] == cmd
    status, term = post(client, "terminal", sid, action="start", command=cmd, name="Say hi")
    assert status == 200 and term["name"] == "Say hi"

    def output():
        return get(client, "terminals", sid, id=term["id"])[1]["items"][0]["output"]
    wait_until(lambda: "hi-there" in output(), what="the script's output")
    post(client, "terminal", sid, action="close", id=term["id"])


def test_one_file_is_put_back_and_the_rest_stay(client):
    sid = create(client)
    c = client.hub.controller(sid)
    (c.cwd / "keep.txt").write_text("before")
    (c.cwd / "back.txt").write_text("before")
    commit = c.snaps.checkpoint("turn A")
    (c.cwd / "keep.txt").write_text("after")
    (c.cwd / "back.txt").write_text("after")
    (c.cwd / "new.txt").write_text("made")
    c.report_changes(commit)
    status, done = client.request(f"/api/sessions/{sid}/revert-files", {"paths": ["back.txt", "new.txt"]})
    assert status == 200, done
    assert sorted(f["path"] for f in done["files"]) == ["back.txt", "new.txt"]
    assert (c.cwd / "back.txt").read_text() == "before" and not (c.cwd / "new.txt").exists()
    assert (c.cwd / "keep.txt").read_text() == "after"
    assert any("back.txt" in n for n in c.agent.notes)
    assert [f["path"] for f in client.request(f"/api/sessions/{sid}/changes")[1]["files"]] == ["keep.txt"]


def test_an_unreadable_checkpoint_is_explained_not_dumped(client, monkeypatch):
    from umivo.snapshots import SnapshotError, Snapshots
    sid = create(client)
    c = client.hub.controller(sid)
    c.snaps.checkpoint("turn")

    def broken(*args, **kwargs):
        raise SnapshotError("fatal: bad object 1234")
    monkeypatch.setattr(Snapshots, "diff", broken)
    status, data = client.request(f"/api/sessions/{sid}/changes")
    assert status == 409 and "ControlError" not in data["error"] and "Git panel" in data["error"]
    assert "bad object" in data["detail"]


def test_push_rejects_leading_dash_branch_name(client):
    from umivo.workbench import WorkbenchError
    cwd = client.hub.cwd
    repo(cwd)
    evil = cwd / "evil.sh"
    evil.write_text("#!/bin/sh\ntouch PWNED_BY_GITFLOW_PUSH\n")
    evil.chmod(0o755)
    git(cwd, "update-ref", "refs/heads/--receive-pack=./evil.sh", "HEAD")
    git(cwd, "symbolic-ref", "HEAD", "refs/heads/--receive-pack=./evil.sh")
    git(cwd, "remote", "add", "origin", ".")

    with pytest.raises(WorkbenchError, match="Invalid branch name"):
        gitflow.push(cwd)
    assert not (cwd / "PWNED_BY_GITFLOW_PUSH").exists()

    sid = create(client)
    status, data = post(client, "git", sid, action="push", upstream="origin", confirm=True)
    assert status == 400 and "Invalid branch name" in data["error"]
    assert not (cwd / "PWNED_BY_GITFLOW_PUSH").exists()
