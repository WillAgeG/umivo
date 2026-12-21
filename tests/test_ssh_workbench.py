"""SSH remote workspaces in the workbench: files, Git, previews, terminals and the web entry point,
all against the fake ssh (tests/ssh_helpers.py). No real host, no ~/.ssh, no browser.
"""
from __future__ import annotations

import json
import threading
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from umivo import control, server, session, workbench
from umivo import remotehost
from umivo.runtime import auth, remote
from fakes import FakeResponses, call, say
from repl_driver import wait_until
from ssh_helpers import FakeSsh, probe
from test_server import Client


def remote_cwd(fake_ssh: FakeSsh) -> Path:
    p = probe(fake_ssh)
    return Path(remotehost.canonical("devbox", p["path"]))


# ---- the file listing --------------------------------------------------------------------------------------------- #
def test_files_lists_a_remote_directory_like_the_local_one(fake_ssh, tmp_path):
    p = probe(fake_ssh)
    work = fake_ssh.home / "work"
    (work / "a.txt").write_text("a")
    (work / "sub").mkdir()
    (work / "sub" / "b.md").write_text("b")
    (work / ".git").mkdir()
    (work / "in").symlink_to(work / "sub")
    outside = fake_ssh.home / "elsewhere"
    outside.mkdir()
    (work / "out").symlink_to(outside)
    srv = FakeResponses([[say("never")]])
    try:
        session.save_setting("api_base", srv.url)
        cwd = Path(remotehost.canonical("devbox", p["path"]))
        d = session.create(cwd, interactive=True, web=True, remote=p)
        client = Client(tmp_path)
        try:
            status, got = client.request(f"/api/workbench/files?session={d.name}&path=.")
            assert status == 200
            names = [r["name"] for r in got["items"]]
            assert names.index("sub") < names.index("a.txt")        # directories first
            assert ".git" not in names and "out" not in names       # skipped, and the link out is left out
            row = next(r for r in got["items"] if r["name"] == "in")
            assert row["directory"] is True and row["symlink"] is True
            assert row["path"] == f"devbox:{work / 'in'}"
            assert got["cut"] is False
        finally:
            client.close()
    finally:
        srv.close()


def test_files_caps_the_listing(fake_ssh, tmp_path, monkeypatch):
    p = probe(fake_ssh)
    for i in range(6):
        (fake_ssh.home / "work" / f"f{i}.txt").write_text("x")
    monkeypatch.setattr(workbench, "FILES_CAP", 3)
    cwd = Path(remotehost.canonical("devbox", p["path"]))
    d = session.create(cwd, interactive=True, web=True, remote=p)
    client = Client(tmp_path)
    try:
        status, got = client.request(f"/api/workbench/files?session={d.name}&path=.")
        assert status == 200 and len(got["items"]) == 3 and got["cut"] is True
    finally:
        client.close()


def test_inside_refuses_a_symlink_that_escapes_the_remote_root(fake_ssh):
    p = probe(fake_ssh)
    work = fake_ssh.home / "work"
    outside = fake_ssh.home / "elsewhere"
    outside.mkdir()
    (work / "escape").symlink_to(outside)
    (work / "keep.txt").write_text("a")
    root = Path(remotehost.canonical("devbox", p["path"]))
    with pytest.raises(workbench.WorkbenchError) as exc:
        workbench.inside(root, "escape")
    assert exc.value.status == 403 and "outside" in str(exc.value)
    assert remotehost.is_remote(workbench.inside(root, "keep.txt"))
    with pytest.raises(workbench.WorkbenchError) as exc:
        workbench.inside(root, "missing.txt")
    assert exc.value.status == 404


# ---- git ---------------------------------------------------------------------------------------------------------- #
def test_git_status_commit_and_log_on_a_remote_repository(fake_ssh, tmp_path):
    git = shutil.which("git")
    if not git:
        pytest.skip("git is not installed")
    p = probe(fake_ssh)
    work = fake_ssh.home / "work"
    subprocess.run([git, "init", "-q"], cwd=work, check=True)
    subprocess.run([git, "config", "user.name", "t"], cwd=work, check=True)
    subprocess.run([git, "config", "user.email", "t@t"], cwd=work, check=True)
    (work / "a.txt").write_text("hello\n")
    d = session.create(Path(remotehost.canonical("devbox", p["path"])), interactive=True, web=True, remote=p)
    client = Client(tmp_path)
    try:
        status, got = client.request(f"/api/workbench/git?session={d.name}")
        assert status == 200
        assert got["branch"] and got["files"] and got["files"][0]["path"] == "a.txt"
        # the file is untracked: the untracked diff shows it, the working-tree diff is empty
        status, untracked = client.request(f"/api/workbench/git-diff?session={d.name}&path=a.txt&untracked=1")
        assert status == 200 and "+hello" in untracked["patch"]
        status, diff = client.request(f"/api/workbench/git-diff?session={d.name}&path=a.txt")
        assert status == 200 and diff["patch"] == ""
        status, committed = client.request("/api/workbench/git", {"session": d.name, "action": "commit-all",
                                                                  "message": "first commit"})
        assert status == 200
        status, after = client.request(f"/api/workbench/git?session={d.name}")
        assert status == 200 and after["files"] == [] and "first commit" in after["log"]
    finally:
        client.close()


def test_untracked_diff_and_csv_limits_hold_on_the_remote(fake_ssh, tmp_path):
    git = shutil.which("git")
    if not git:
        pytest.skip("git is not installed")
    p = probe(fake_ssh)
    work = fake_ssh.home / "work"
    subprocess.run([git, "init", "-q"], cwd=work, check=True)
    (work / "big.txt").write_text("x" * 1_500_000)
    (work / "data.csv").write_text("a,b\n1,2\n")
    (work / "huge.csv").write_text("x" * 2_500_000)
    d = session.create(Path(remotehost.canonical("devbox", p["path"])), interactive=True, web=True, remote=p)
    client = Client(tmp_path)
    try:
        status, too_big = client.request(f"/api/workbench/git-diff?session={d.name}&path=big.txt&untracked=1")
        assert status == 400 and "too large" in too_big["error"]
        status, rows = client.request(f"/api/workbench/csv?session={d.name}&path=data.csv")
        assert status == 200 and rows["rows"] == [["a", "b"], ["1", "2"]]
        status, huge = client.request(f"/api/workbench/csv?session={d.name}&path=huge.csv")
        assert status == 400 and "2 MB" in huge["error"]
        status, missing = client.request(f"/api/workbench/csv?session={d.name}&path=nope.csv")
        assert status == 404
    finally:
        client.close()


# ---- the web entry point ------------------------------------------------------------------------------------------ #
def test_api_projects_accepts_an_ssh_folder_and_lists_it(fake_ssh, tmp_path):
    (fake_ssh.home / "work").mkdir()
    client = Client(tmp_path)
    try:
        status, got = client.request("/api/projects", {"ssh": "devbox:~/work"})
        assert status == 200
        canonical = f"devbox:{fake_ssh.home / 'work'}"
        assert got["path"] == canonical
        status, state = client.request("/api/state")
        assert status == 200
        row = next(p for p in state["projects"] if p["path"] == canonical)
        assert row["ssh"] is True and row["missing"] is False and row["name"] == "devbox:work"
        assert not Path("devbox:").exists()            # nothing on the local disk
        status, bad = client.request("/api/projects", {"ssh": "-bad:/x"})
        assert status == 400 and "not a valid host name" in bad["error"]
        status, gone = client.request("/api/projects", {"ssh": "unreachable:/x"})
        assert status == 400 and "BatchMode=yes" in gone["error"]
    finally:
        client.close()


def test_create_in_a_remote_project_probes_trusts_and_refuses_worktrees(fake_ssh, tmp_path):
    (fake_ssh.home / "work").mkdir()
    srv = FakeResponses([[say("hello from the model")]])
    try:
        session.save_setting("api_base", srv.url)
        client = Client(tmp_path)
        try:
            status, added = client.request("/api/projects", {"ssh": "devbox:~/work"})
            assert status == 200
            canonical = added["path"]
            status, refused = client.request("/api/sessions", {"cwd": canonical})
            assert status == 409 and refused["code"] == "needs_trust"
            assert refused["project"].startswith("devbox:")
            status, worktree = client.request("/api/sessions", {"cwd": canonical,
                                                                "worktree": {"branch": "b", "base": ""}})
            assert status == 409 and "worktrees" in worktree["error"]
            status, ok = client.request("/api/trust", {"cwd": canonical, "trusted": True})
            assert status == 200
            status, made = client.request("/api/sessions", {"cwd": canonical})
            assert status == 200
            cfg = json.loads((auth.home() / "sessions" / made["id"] / "config.json").read_text(encoding="utf-8"))
            assert cfg["workdir"] == canonical and cfg["remote"]["host"] == "devbox"
            assert cfg["remote"]["path"] == str(fake_ssh.home / "work")
            # the sidebar row of a remote session carries the host and the SSH mark flag
            status, _ = client.request(f"/api/sessions/{made['id']}/message", {"text": "hello"})
            assert status == 200
            wait_until(lambda: not client.hub.controllers[made["id"]].busy, 20, "the turn")
            status, state = client.request("/api/state")
            assert status == 200
            row = next(s for p in state["projects"] if p["path"] == canonical for s in p["sessions"])
            assert row["ssh"] is True and row["project"] == "devbox:work"
        finally:
            client.close()
    finally:
        srv.close()


# ---- linked files ------------------------------------------------------------------------------------------------- #
def test_linked_file_preview_reads_a_remote_text_and_image(fake_ssh, tmp_path):
    p = probe(fake_ssh)
    work = fake_ssh.home / "work"
    (work / "note.txt").write_text("hello from the remote\n")
    (work / "pic.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)
    d = session.create(Path(remotehost.canonical("devbox", p["path"])), interactive=True, web=True, remote=p)
    client = Client(tmp_path)
    try:
        status, info = client.request(f"/api/sessions/{d.name}/file-info?path={work / 'note.txt'}")
        assert status == 200 and info["ssh"] is True
        assert info["path"] == f"devbox:{work / 'note.txt'}"      # the remote location, not a local path
        status, preview = client.request(f"/api/sessions/{d.name}/file-preview?path={work / 'note.txt'}")
        assert status == 200 and preview["kind"] == "text" and preview["text"] == "hello from the remote\n"
        assert "preview_url" not in preview
        status, pic = client.request(f"/api/sessions/{d.name}/file-preview?path={work / 'pic.png'}")
        assert status == 200 and pic["kind"] == "image"
        headers, body = client.raw(f"/api/sessions/{d.name}/download?path={work / 'note.txt'}")
        assert b"hello from the remote" in body
        status, refused = client.request(f"/api/sessions/{d.name}/file-preview?path={work / 'escape.txt'}")
        assert status == 404
    finally:
        client.close()


def test_linked_file_preview_reads_a_remote_pdf(fake_ssh, tmp_path):
    p = probe(fake_ssh)
    work = fake_ssh.home / "work"
    pdf = b"%PDF-1.4\n" + b"0" * 2000 + b"\n%%EOF\n"
    (work / "doc.pdf").write_bytes(pdf)
    (work / "not.pdf").write_bytes(b"hello, this is not a PDF\n")
    d = session.create(Path(remotehost.canonical("devbox", p["path"])), interactive=True, web=True, remote=p)
    client = Client(tmp_path)
    try:
        status, preview = client.request(f"/api/sessions/{d.name}/file-preview?path={work / 'doc.pdf'}")
        assert status == 200 and preview["kind"] == "pdf" and preview["size"] == len(pdf)
        headers, body = client.raw(f"/api/sessions/{d.name}/pdf?path={work / 'doc.pdf'}")
        assert headers["Content-Type"] == "application/pdf" and body == pdf
        status, refused = client.request(f"/api/sessions/{d.name}/file-preview?path={work / 'not.pdf'}")
        assert status == 415
        assert remotehost.read_path("devbox", str(work / "doc.pdf"), 5, head=True) == b"%PDF-"
    finally:
        client.close()


def test_open_and_editor_are_refused_for_remote_files(fake_ssh, tmp_path):
    p = probe(fake_ssh)
    (fake_ssh.home / "work" / "note.txt").write_text("hi\n")
    d = session.create(Path(remotehost.canonical("devbox", p["path"])), interactive=True, web=True, remote=p)
    client = Client(tmp_path)
    try:
        for action in ("open", "reveal", "editor"):
            status, got = client.request(f"/api/sessions/{d.name}/file-action",
                                         {"path": str(fake_ssh.home / "work" / "note.txt"), "action": action})
            assert status == 409 and "SSH workspaces" in got["error"]
    finally:
        client.close()


# ---- terminals ---------------------------------------------------------------------------------------------------- #
def test_terminal_start_builds_the_ssh_line_and_round_trips(fake_ssh, tmp_path):
    p = probe(fake_ssh)
    d = session.create(Path(remotehost.canonical("devbox", p["path"])), interactive=True, web=True, remote=p)
    client = Client(tmp_path)
    try:
        status, started = client.request("/api/workbench/terminal", {"session": d.name, "action": "start"})
        assert status == 200
        tid = started["id"]
        wait_until(lambda: any("-tt" in e["argv"] for e in fake_ssh.entries()), 10, "the ssh line")
        entry = next(e for e in fake_ssh.entries() if "-tt" in e["argv"])
        assert entry["argv"][-3:] == ["--", "devbox", f"cd '{fake_ssh.home / 'work'}' && exec $SHELL -l"]
        assert entry["command"] == f"cd '{fake_ssh.home / 'work'}' && exec $SHELL -l"
        status, _ = client.request("/api/workbench/terminal",
                                   {"session": d.name, "id": tid, "action": "input", "text": "echo pty-ok\r"})
        assert status == 200

        def seen() -> bool:
            _, rows = client.request(f"/api/workbench/terminals?session={d.name}&id={tid}")
            return "pty-ok" in rows["items"][0]["output"]
        wait_until(seen, 15, "the pty round trip")
        status, _ = client.request("/api/workbench/terminal", {"session": d.name, "id": tid, "action": "close"})
        assert status == 200
    finally:
        client.close()


# ---- gh ----------------------------------------------------------------------------------------------------------- #
def test_gh_availability_comes_from_the_remote(fake_ssh, tmp_path, monkeypatch):
    git = shutil.which("git")
    if not git:
        pytest.skip("git is not installed")
    p = probe(fake_ssh)
    subprocess.run([git, "init", "-q"], cwd=fake_ssh.home / "work", check=True)
    d = session.create(Path(remotehost.canonical("devbox", p["path"])), interactive=True, web=True, remote=p)
    client = Client(tmp_path)
    try:
        status, summary = client.request(f"/api/workbench/git-summary?session={d.name}")
        assert status == 200
        assert summary["gh"] is bool(remotehost.which("devbox", "gh"))
        monkeypatch.setattr(remotehost, "known_host", lambda host: {**p, "gh": ""})
        monkeypatch.setattr(remotehost, "_remote_which", {})
        status, without = client.request(f"/api/workbench/git-summary?session={d.name}")
        assert status == 200 and without["gh"] is False
    finally:
        client.close()


# ---- path round trips ---- #
def test_file_tree_paths_round_trip_the_way_the_page_sends_them(fake_ssh, tmp_path):
    p = probe(fake_ssh)
    work = fake_ssh.home / "work"
    (work / "sub").mkdir()
    (work / "sub" / "b.txt").write_text("bb\n")
    (work / "a.txt").write_text("aa\n")
    d = session.create(Path(remotehost.canonical("devbox", p["path"])), interactive=True, web=True, remote=p)
    client = Client(tmp_path)
    try:
        status, root = client.request(f"/api/workbench/files?session={d.name}&path=.")
        assert status == 200 and root["root"] == f"devbox:{work}" and root["folder"] == f"devbox:{work}"
        sub = next(r for r in root["items"] if r["name"] == "sub")
        assert sub["path"] == f"devbox:{work / 'sub'}"
        # a folder item by its returned path
        status, inside = client.request(f"/api/workbench/files?session={d.name}&path={sub['path']}")
        assert status == 200 and [r["name"] for r in inside["items"]] == ["b.txt"]
        # a breadcrumb target, built the way workbench.js builds it
        status, crumb = client.request(f"/api/workbench/files?session={d.name}&path={root['root']}/{sub['name']}")
        assert status == 200 and [r["name"] for r in crumb["items"]] == ["b.txt"]
        # another host is refused
        status, foreign = client.request(f"/api/workbench/files?session={d.name}&path=otherhost:/x")
        assert status == 403
    finally:
        client.close()


def test_git_preview_and_download_round_trip_host_paths(fake_ssh, tmp_path):
    git = shutil.which("git")
    if not git:
        pytest.skip("git is not installed")
    p = probe(fake_ssh)
    work = fake_ssh.home / "work"
    subprocess.run([git, "init", "-q"], cwd=work, check=True)
    (work / "a.txt").write_text("hello\n")
    d = session.create(Path(remotehost.canonical("devbox", p["path"])), interactive=True, web=True, remote=p)
    client = Client(tmp_path)
    try:
        status, g = client.request(f"/api/workbench/git?session={d.name}")
        assert status == 200 and g["root"] == f"devbox:{work}"
        # the Git panel's Preview: root + "/" + file.path
        path = f"{g['root']}/{g['files'][0]['path']}"
        status, diff = client.request(f"/api/workbench/git-diff?session={d.name}&path={path}&untracked=1")
        assert status == 200 and "+hello" in diff["patch"]
        status, preview = client.request(f"/api/sessions/{d.name}/file-preview?path={path}")
        assert status == 200 and preview["path"] == f"devbox:{work / 'a.txt'}"
        headers, body = client.raw(f"/api/sessions/{d.name}/download?path={preview['path']}")
        assert body == b"hello\n"
    finally:
        client.close()

# ---- batched stat ---- #
def test_list_dir_batches_stat_and_follows_links_for_size(fake_ssh, tmp_path, monkeypatch):
    p = probe(fake_ssh)
    work = fake_ssh.home / "work"
    for i in range(300):
        (work / f"f{i}.txt").write_text("x" * (i % 10))
    (work / "target.txt").write_text("ten bytes!")
    (work / "link.txt").symlink_to(work / "target.txt")
    count = tmp_path / "stat.count"
    monkeypatch.setenv("STAT_COUNT", str(count))
    shim = fake_ssh.log.parent / "bin" / "stat"
    shim.write_text("#!/bin/sh\nprintf x >> \"$STAT_COUNT\"\nexec /usr/bin/stat \"$@\"\n")
    shim.chmod(0o755)
    cwd = Path(remotehost.canonical("devbox", p["path"]))
    d = session.create(cwd, interactive=True, web=True, remote=p)
    client = Client(tmp_path)
    try:
        status, got = client.request(f"/api/workbench/files?session={d.name}&path=.")
        assert status == 200 and len(got["items"]) == 302
        assert len(count.read_text()) <= 3              # one batched stat call, not one per entry
        row = next(r for r in got["items"] if r["name"] == "link.txt")
        assert row["bytes"] == 10 and row["symlink"] is True and row["directory"] is False
    finally:
        client.close()

# ---- reply images ---- #
def test_remote_reply_files_never_ask_the_local_worktree_check(fake_ssh, tmp_path, monkeypatch):
    p = probe(fake_ssh)
    work = fake_ssh.home / "work"
    png = b"\x89PNG\r\n\x1a\n" + bytes(range(64))
    (work / "plot.png").write_bytes(png)
    (work / "note.txt").write_text("hi\n")
    cwd = Path(remotehost.canonical("devbox", p["path"]))
    d = session.create(cwd, interactive=True, web=True, remote=p)

    def explode(cwd, path):
        raise AssertionError("the local worktree check must not run for a remote session")

    monkeypatch.setattr("umivo.workbench.in_related_worktree", explode)
    ctl = control.Controller(d, cwd)
    data, kind = ctl.image_file(str(work / "plot.png"))
    assert data == png
    # /etc/hosts, not a file under tmp_path: on Linux pytest's tmp_path lies under /tmp, one of the remote roots
    with pytest.raises(server.ApiError) as exc:
        ctl.image_file("/etc/hosts")
    assert exc.value.status == 404
    linked = server.linked_file(ctl, str(work / "note.txt"))
    assert isinstance(linked, remotehost.RemoteFile) and linked.path == str(work / "note.txt")
    with pytest.raises(server.ApiError) as exc:
        server.linked_file(ctl, "/etc/hosts")
    assert exc.value.status == 404
    assert "outside the session's working, session and temporary directories" in str(exc.value)
    with pytest.raises(server.ApiError) as exc:
        server.linked_file(ctl, str(work / "gone.txt"))
    assert exc.value.status == 404 and "no longer exists" in str(exc.value)


def test_reply_images_load_from_a_remote_session(fake_ssh, tmp_path):
    p = probe(fake_ssh)
    work = fake_ssh.home / "work"
    png = b"\x89PNG\r\n\x1a\n" + bytes(range(64))
    (work / "plot.png").write_bytes(png)
    (work / "notimg.txt").write_text("hello\n")
    d = session.create(Path(remotehost.canonical("devbox", p["path"])), interactive=True, web=True, remote=p)
    client = Client(tmp_path)
    try:
        headers, body = client.raw(f"/api/sessions/{d.name}/file?path={work / 'plot.png'}")
        assert body == png and "image/png" in headers["Content-Type"]
        headers, body = client.raw(f"/api/sessions/{d.name}/file?path=devbox:{work / 'plot.png'}")
        assert body == png
        status, _ = client.request(f"/api/sessions/{d.name}/file?path={work / 'notimg.txt'}")
        assert status == 404
        status, _ = client.request(f"/api/sessions/{d.name}/file?path={fake_ssh.home / 'elsewhere.png'}")
        assert status == 404                                   # a missing file
        status, _ = client.request(f"/api/sessions/{d.name}/file?path=/etc/hosts")
        assert status == 404                                   # a file outside the roots
    finally:
        client.close()

# ---- normpath ---- #
def test_inside_normalises_dotdot_paths(fake_ssh):
    p = probe(fake_ssh)
    root = Path(remotehost.canonical("devbox", p["path"]))
    with pytest.raises(workbench.WorkbenchError) as exc:
        workbench.inside(root, "../../etc/passwd", exists=False)
    assert exc.value.status == 403

# ---- session's own workdir ---- #
def test_linked_file_uses_the_sessions_own_workdir(fake_ssh, tmp_path):
    p = probe(fake_ssh)
    work = fake_ssh.home / "work"
    (work / "note.txt").write_text("hi\n")
    cwd = Path(remotehost.canonical("devbox", p["path"]))
    d = session.create(cwd, interactive=True, web=True, remote=p)
    cfg = json.loads((d / "config.json").read_text(encoding="utf-8"))
    cfg["remote"]["path"] = "/some/other/folder"        # a stale probe value must not matter
    (d / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    client = Client(tmp_path)
    try:
        status, info = client.request(f"/api/sessions/{d.name}/file-info?path={work / 'note.txt'}")
        assert status == 200 and info["ssh"] is True
    finally:
        client.close()

def test_put_back_has_nothing_to_restore_in_a_remote_session(fake_ssh, tmp_path):
    srv = FakeResponses([[say("ok")]])
    try:
        session.save_setting("api_base", srv.url)
        p = probe(fake_ssh)
        cwd = Path(remotehost.canonical("devbox", p["path"]))
        d = session.create(cwd, interactive=True, remote=p)
        ctl = control.Controller(d, cwd)
        assert ctl.send("hello") == "started"
        wait_until(lambda: not ctl.busy, 20, "the turn to finish")
        before = len(fake_ssh.entries())
        with pytest.raises(control.ControlError) as exc:
            ctl.put_back()
        assert "There are no overwritten changes to put back." in str(exc.value)
        with pytest.raises(control.ControlError) as exc_force:
            ctl.rewind(0, "code", force=True)
        with pytest.raises(control.ControlError) as exc_plain:
            ctl.rewind(0, "code")
        assert str(exc_force.value) == str(exc_plain.value)
        assert len(fake_ssh.entries()) == before              # none of it touched the host
    finally:
        srv.close()


# ---- worktrees and merges ---- #
def test_remote_main_checkout_is_not_a_worktree(fake_ssh, tmp_path):
    git = shutil.which("git")
    if not git:
        pytest.skip("git is not installed")
    p = probe(fake_ssh)
    work = fake_ssh.home / "work"
    subprocess.run([git, "init", "-q"], cwd=work, check=True)
    subprocess.run([git, "config", "user.name", "t"], cwd=work, check=True)
    subprocess.run([git, "config", "user.email", "t@t"], cwd=work, check=True)
    (work / "a.txt").write_text("a\n")
    subprocess.run([git, "add", "-A"], cwd=work, check=True)
    subprocess.run([git, "commit", "-qm", "one"], cwd=work, check=True)
    d = session.create(Path(remotehost.canonical("devbox", p["path"])), interactive=True, web=True, remote=p)
    client = Client(tmp_path)
    try:
        status, s = client.request(f"/api/workbench/git-summary?session={d.name}")
        assert status == 200 and s["repo"] and s["worktree"] is False
        assert s["ssh"] is True
    finally:
        client.close()


def test_remote_worktree_merges_into_the_main_checkout_over_ssh(fake_ssh, tmp_path, monkeypatch):
    git = shutil.which("git")
    if not git:
        pytest.skip("git is not installed")
    probe(fake_ssh)
    work = fake_ssh.home / "work"
    subprocess.run([git, "init", "-q"], cwd=work, check=True)
    subprocess.run([git, "config", "user.name", "t"], cwd=work, check=True)
    subprocess.run([git, "config", "user.email", "t@t"], cwd=work, check=True)
    (work / "a.txt").write_text("a\n")
    subprocess.run([git, "add", "-A"], cwd=work, check=True)
    subprocess.run([git, "commit", "-qm", "one"], cwd=work, check=True)
    # a linked worktree made on the remote itself
    remotehost.run("devbox", str(work), [git, "worktree", "add", "-b", "side", str(fake_ssh.home / "wt")], timeout=60)
    wt = fake_ssh.home / "wt"
    subprocess.run([git, "config", "user.name", "t"], cwd=wt, check=True)
    subprocess.run([git, "config", "user.email", "t@t"], cwd=wt, check=True)
    (wt / "b.txt").write_text("b\n")
    subprocess.run([git, "add", "-A"], cwd=wt, check=True)
    subprocess.run([git, "commit", "-qm", "two"], cwd=wt, check=True)
    probe2 = remotehost.probe("devbox", "~/wt")
    d = session.create(Path(remotehost.canonical("devbox", probe2["path"])), interactive=True, web=True, remote=probe2)
    # the local branch of workbench.run must not be used: any local subprocess fails the call
    monkeypatch.setattr(workbench.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("local git")))
    client = Client(tmp_path)
    try:
        status, s = client.request(f"/api/workbench/git-summary?session={d.name}")
        assert status == 200 and s["worktree"] is True and s["main"].startswith("devbox:")
        status, merged = client.request("/api/workbench/git", {"session": d.name, "action": "merge-back",
                                                               "confirm": True})
        assert status == 200
        head = remotehost.run("devbox", str(work), [git, "log", "-1", "--format=%s", "HEAD^2"], timeout=20)
        assert head.stdout.decode().strip() == "two"   # the branch's commit, merged into the main checkout
    finally:
        client.close()

# ---- file urls and colon names ---- #
def test_file_urls_and_colon_names_in_remote_sessions(fake_ssh, tmp_path):
    import urllib.parse
    p = probe(fake_ssh)
    work = fake_ssh.home / "work"
    (work / "x.txt").write_text("x\n")
    (work / "notes:v2.md").write_text("n\n")
    (work / "p.png").write_bytes(b"\x89PNG\r\n\x1a\n" + bytes(range(32)))
    d = session.create(Path(remotehost.canonical("devbox", p["path"])), interactive=True, web=True, remote=p)
    client = Client(tmp_path)
    try:
        as_url = urllib.parse.quote("file://" + str(work / "x.txt"))
        status, info = client.request(f"/api/sessions/{d.name}/file-info?path={as_url}")
        assert status == 200 and info["ssh"] is True
        status, preview = client.request(f"/api/sessions/{d.name}/file-preview?path={as_url}")
        assert status == 200 and preview["text"] == "x\n"
        # a relative name with a colon is a plain name, not a foreign host
        status, info = client.request(f"/api/sessions/{d.name}/file-info?path=notes:v2.md")
        assert status == 200 and info["ssh"] is True
        # the image route takes file:// too
        as_url = urllib.parse.quote("file://" + str(work / "p.png"))
        headers, body = client.raw(f"/api/sessions/{d.name}/file?path={as_url}")
        assert body[:8] == b"\x89PNG\r\n\x1a\n" and "image/png" in headers["Content-Type"]
        status, foreign = client.request(f"/api/sessions/{d.name}/file-info?path=otherhost:/x")
        assert status == 403
    finally:
        client.close()

# ---- dotdot without readlink -f ---- #
def test_inside_refuses_dotdot_without_readlink_f(fake_ssh):
    p = probe(fake_ssh)
    shim = fake_ssh.log.parent / "bin" / "readlink"
    shim.write_text("#!/bin/sh\nif [ \"$1\" = \"-f\" ]; then echo no -f >&2; exit 1; fi\n"
                    "exec /usr/bin/readlink \"$@\"\n")
    shim.chmod(0o755)
    root = Path(remotehost.canonical("devbox", p["path"]))
    with pytest.raises(workbench.WorkbenchError) as exc:
        workbench.inside(root, "..")
    assert exc.value.status == 403

# ---- server flags ---- #
def test_server_flags_remote_in_the_listings(fake_ssh, tmp_path):
    git = shutil.which("git")
    if not git:
        pytest.skip("git is not installed")
    p = probe(fake_ssh)
    (fake_ssh.home / "work" / "a.txt").write_text("a\n")
    d = session.create(Path(remotehost.canonical("devbox", p["path"])), interactive=True, web=True, remote=p)
    client = Client(tmp_path)
    try:
        status, files = client.request(f"/api/workbench/files?session={d.name}&path=.")
        assert status == 200 and files["ssh"] is True
        status, info = client.request(f"/api/sessions/{d.name}/file-info?path={fake_ssh.home / 'work' / 'a.txt'}")
        assert status == 200 and info["ssh"] is True and info["can_open"] is False and info["can_edit"] is False
        status, preview = client.request(f"/api/sessions/{d.name}/file-preview?path={fake_ssh.home / 'work' / 'a.txt'}")
        assert status == 200 and preview["ssh"] is True
    finally:
        client.close()

# ---- pdf and download error paths ---- #
def test_pdf_of_a_missing_remote_file_is_404(fake_ssh, tmp_path, monkeypatch):
    p = probe(fake_ssh)
    (fake_ssh.home / "work" / "x.pdf").write_bytes(b"%PDF-1.4 fake")
    d = session.create(Path(remotehost.canonical("devbox", p["path"])), interactive=True, web=True, remote=p)

    def fail(*args, **kwargs):
        raise remote.RemoteError("connection dropped")
    monkeypatch.setattr(remotehost, "read_path", fail)      # the file was there, the read fails: 404, not a 500
    monkeypatch.setattr(server, "file_preview", lambda path: {"kind": "pdf", "size": 10})
    client = Client(tmp_path)
    try:
        status, got = client.request(f"/api/sessions/{d.name}/pdf?path={fake_ssh.home / 'work' / 'x.pdf'}")
        assert status == 404
    finally:
        client.close()


def test_download_too_large_remote_has_no_local_hint(fake_ssh, tmp_path, monkeypatch):
    p = probe(fake_ssh)
    (fake_ssh.home / "work" / "big.bin").write_bytes(b"x" * 100)
    d = session.create(Path(remotehost.canonical("devbox", p["path"])), interactive=True, web=True, remote=p)
    monkeypatch.setattr(remotehost, "file_size", lambda host, path: 101_000_000)
    client = Client(tmp_path)
    try:
        status, got = client.request(f"/api/sessions/{d.name}/download?path={fake_ssh.home / 'work' / 'big.bin'}")
        assert status == 413 and "Show in folder" not in got["error"]
    finally:
        client.close()

# ---- local responses carry no ssh flag ---- #
def test_local_responses_have_no_ssh_flag(fake_ssh, tmp_path):
    """The flag appears only in an SSH workspace: a local summary, git status and session row stay upstream-exact."""
    git = shutil.which("git")
    if not git:
        pytest.skip("git is not installed")
    srv = FakeResponses([[say("ok")]])
    try:
        session.save_setting("api_base", srv.url)
        local = tmp_path / "local"
        local.mkdir()
        subprocess.run([git, "init", "-q"], cwd=local, check=True)
        subprocess.run([git, "config", "user.name", "t"], cwd=local, check=True)
        subprocess.run([git, "config", "user.email", "t@t"], cwd=local, check=True)
        (local / "a.txt").write_text("a\n")
        subprocess.run([git, "add", "-A"], cwd=local, check=True)
        subprocess.run([git, "commit", "-qm", "one"], cwd=local, check=True)
        client = Client(tmp_path)
        try:
            status, made = client.request("/api/sessions", {"cwd": str(local)})
            if status == 409 and made.get("code") == "needs_trust":
                client.request("/api/trust", {"cwd": str(local), "trusted": True})
                status, made = client.request("/api/sessions", {"cwd": str(local)})
            assert status == 200
            status, s = client.request(f"/api/workbench/git-summary?session={made['id']}")
            assert status == 200 and "ssh" not in s
            status, st = client.request(f"/api/workbench/git?session={made['id']}")
            assert status == 200 and "ssh" not in st
            # the sidebar row: a session is listed once it has run a turn
            status, _ = client.request(f"/api/sessions/{made['id']}/message", {"text": "hi"})
            assert status == 200
            wait_until(lambda: not client.hub.controllers[made["id"]].busy, 20, "the turn")
            status, state = client.request("/api/state")
            assert status == 200
            row = next(s for p in state["projects"] if p["path"] == str(local) for s in p["sessions"])
            assert "ssh" not in row
        finally:
            client.close()
    finally:
        srv.close()


# ---- web delete removes the remote mirror ---- #
def test_web_delete_removes_the_remote_mirror(fake_ssh, tmp_path):
    """Hub.remove must start the same cleanup as session.trash(): deleting in the page leaves no transcript copy."""
    (fake_ssh.home / "work").mkdir()
    srv = FakeResponses([[call("bash", 1, command="true")], [say("ok")]])
    try:
        session.save_setting("api_base", srv.url)
        client = Client(tmp_path)
        try:
            status, added = client.request("/api/projects", {"ssh": "devbox:~/work"})
            assert status == 200
            client.request("/api/trust", {"cwd": added["path"], "trusted": True})
            status, made = client.request("/api/sessions", {"cwd": added["path"]})
            assert status == 200
            status, _ = client.request(f"/api/sessions/{made['id']}/message", {"text": "hi"})
            assert status == 200
            wait_until(lambda: not client.hub.controllers[made["id"]].busy, 20, "the turn")
            mirror = fake_ssh.home / ".cache" / "umivo" / "sessions" / made["id"]
            wait_until(lambda: mirror.is_dir(), 20, "the transcript mirror on the fake remote")
            status, deleted = client.request(f"/api/sessions/{made['id']}/delete", {})
            assert status == 200 and deleted == {"ok": True}
            wait_until(lambda: not mirror.exists(), 20, "the mirror to be removed")
        finally:
            client.close()
    finally:
        srv.close()


def test_web_delete_of_an_unreachable_remote_session_returns_fast(fake_ssh, tmp_path):
    """The cleanup runs in a thread: deleting a remote session whose host does not answer must not freeze."""
    (fake_ssh.home / "work").mkdir()
    client = Client(tmp_path)
    try:
        status, added = client.request("/api/projects", {"ssh": "devbox:~/work"})
        assert status == 200
        client.request("/api/trust", {"cwd": added["path"], "trusted": True})
        status, made = client.request("/api/sessions", {"cwd": added["path"]})
        assert status == 200
        cfg = json.loads((auth.home() / "sessions" / made["id"] / "config.json").read_text(encoding="utf-8"))
        cfg["remote"]["host"] = "unreachable-slow"          # answers only after 12 s
        (auth.home() / "sessions" / made["id"] / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
        t0 = time.time()
        status, deleted = client.request(f"/api/sessions/{made['id']}/delete", {})
        assert status == 200 and time.time() - t0 < 1
    finally:
        client.close()

# ---- the Add project sheet's folder search and create ---- #
def _clear_search_cache():
    server._index_cache.clear()


def test_search_typed_path_lists_the_parent_with_the_prefix_and_hidden_rule(fake_ssh, tmp_path):
    probe(fake_ssh)
    work = fake_ssh.home / "work"
    for name in ("app-one", "apple", "apples", ".app-hidden"):
        (work / name).mkdir(exist_ok=True)
    (work / "not-app").mkdir()
    (work / "file.txt").write_text("x")
    client = Client(tmp_path)
    try:
        status, got = client.request("/api/folders/search", {"ssh": "devbox", "query": "~/work/app"})
        assert status == 200
        names = [p.rsplit("/", 1)[-1] for p in got["paths"]]
        assert names == ["app-one", "apple", "apples"]
        status, got = client.request("/api/folders/search", {"ssh": "devbox", "query": "~/work/.app"})
        assert status == 200 and [p.rsplit("/", 1)[-1] for p in got["paths"]] == [".app-hidden"]
    finally:
        client.close()


def test_search_ranking_tiers_and_depth(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)
    # exact, whole word, prefix, word start, substring, subsequence; and depth order within one tier
    (home / "tar").mkdir()
    (home / "my-tar").mkdir()
    (home / "tardis").mkdir()
    (home / "atarb").mkdir()
    (home / "restart").mkdir()
    (home / "tamar").mkdir()
    (home / "deep").mkdir()
    (home / "deep" / "tar").mkdir()
    (home / "deep" / "tar" / "tar").mkdir()
    _clear_search_cache()
    client = Client(tmp_path)
    try:
        status, got = client.request("/api/folders/search", {"query": "tar"})
        assert status == 200
        names = [p.rsplit("/", 1)[-1] for p in got["paths"]]
        assert names[0] == "tar"                          # exact (tier 0)
        assert names.index("my-tar") < names.index("tardis")   # whole word before prefix
        assert names.index("tardis") < names.index("atarb")   # prefix before word start
        assert names.index("atarb") < names.index("restart")   # word start before substring
        assert names.index("restart") < names.index("tamar")   # substring before subsequence
        assert f"{home}/deep/tar" in got["paths"] and f"{home}/deep/tar/tar" in got["paths"]
        assert got["paths"].index(f"{home}/deep/tar") < got["paths"].index(f"{home}/deep/tar/tar")
    finally:
        client.close()


def test_search_skips_hidden_ignored_and_symlink_loops(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    (home / ".hidden").mkdir()
    (home / "node_modules").mkdir()
    (home / "good").mkdir()
    (home / "good" / "loop").symlink_to(home / "good")
    monkeypatch.setattr(Path, "home", lambda: home)
    _clear_search_cache()
    client = Client(tmp_path)
    try:
        status, got = client.request("/api/folders/search", {"query": "good"})
        assert status == 200 and [p.rsplit("/", 1)[-1] for p in got["paths"]] == ["good"]
        status, got = client.request("/api/folders/search", {"query": "hidden"})
        assert status == 200 and got["paths"] == []
        status, got = client.request("/api/folders/search", {"query": "node_modules"})
        assert status == 200 and got["paths"] == []
    finally:
        client.close()


def test_search_respects_the_index_cap(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    for i in range(8):
        (home / f"proj{i}").mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setattr(server, "INDEX_CAP", 4)
    _clear_search_cache()
    client = Client(tmp_path)
    try:
        status, got = client.request("/api/folders/search", {"query": "proj"})
        assert status == 200 and len(got["paths"]) == 4
    finally:
        client.close()


def test_search_cache_builds_the_remote_index_once(fake_ssh, tmp_path):
    probe(fake_ssh)
    for i in range(5):
        (fake_ssh.home / f"dir{i}").mkdir()
    _clear_search_cache()
    client = Client(tmp_path)
    try:
        before = len(fake_ssh.entries())
        client.request("/api/folders/search", {"ssh": "devbox", "query": "dir"})
        after_first = len(fake_ssh.entries())
        assert after_first == before + 1          # one call: the index build (the probe answers from its cache)
        client.request("/api/folders/search", {"ssh": "devbox", "query": "dir"})
        assert len(fake_ssh.entries()) == after_first   # the cached index answers
    finally:
        client.close()


def test_search_errors(fake_ssh, tmp_path):
    probe(fake_ssh)
    client = Client(tmp_path)
    try:
        status, got = client.request("/api/folders/search", {"ssh": "unreachable", "query": "x"})
        assert status == 400 and "Connection refused" in got["error"]
        status, got = client.request("/api/folders/search", {"ssh": "-bad", "query": "x"})
        assert status == 400 and "host" in got["error"].lower()
    finally:
        client.close()


def test_search_unreadable_typed_paths_answer_cannot_be_read(fake_ssh, tmp_path):
    if os.geteuid() == 0:
        pytest.skip("root reads folders regardless of their permissions")
    probe(fake_ssh)
    locked = fake_ssh.home / "locked"
    locked.mkdir()
    locked.chmod(0o000)
    client = Client(tmp_path)
    try:
        status, got = client.request("/api/folders/search", {"ssh": "devbox", "query": "~/locked/x"})
        assert status == 400 and got["error"] == "folder ~/locked on devbox cannot be read"
    finally:
        locked.chmod(0o755)
        client.close()


def test_create_folder_here_and_on_the_fake_remote(fake_ssh, tmp_path):
    probe(fake_ssh)
    base = fake_ssh.home / "work"
    base.mkdir(exist_ok=True)
    local = tmp_path / "local-parent"
    local.mkdir()
    client = Client(tmp_path)
    try:
        status, made = client.request("/api/folders/create", {"parent": "~/work", "name": "made", "ssh": "devbox"})
        assert status == 200 and made["path"] == str(base / "made")
        status, made = client.request("/api/folders/create", {"parent": str(local), "name": "made"})
        assert status == 200 and made["path"] == str(local / "made")
        status, got = client.request("/api/folders/create", {"parent": "~/work", "name": "made", "ssh": "devbox"})
        assert status == 400 and "already exists" in got["error"]
        status, got = client.request("/api/folders/create", {"parent": "~/missing", "name": "x", "ssh": "devbox"})
        assert status == 400 and got["error"] == "~/missing does not exist."
        status, got = client.request("/api/folders/create", {"parent": "~/work", "name": "..", "ssh": "devbox"})
        assert status == 400 and got["error"] == "Enter a folder name"
        status, got = client.request("/api/folders/create", {"parent": "~/work", "name": "a/b", "ssh": "devbox"})
        assert status == 400 and got["error"] == "Use a name without slashes"
    finally:
        client.close()

# ---- the folder index and the search answers ---- #
def _index_tree(home):
    for d in ("a", "a/b", "a/b/c", "top2", ".cache/umivo", "node_modules/pkg", "a/.git/x", "a/b/build/c"):
        (home / d).mkdir(parents=True)


def test_remote_folder_index_prunes_at_every_level(fake_ssh):
    probe(fake_ssh)
    _index_tree(fake_ssh.home)
    from umivo import remotehost as _remotehost
    paths = _remotehost.folder_index("devbox", budget=20000)
    assert sorted(paths) == ["a", "a/b", "a/b/c", "top2", "work"], paths   # work: the probe's own folder


def test_local_folder_index_prunes_at_every_level(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    _index_tree(home)
    monkeypatch.setattr(Path, "home", lambda: home)
    from umivo import server as _server
    paths = _server._build_index_here(home)
    assert sorted(paths) == [str(home / "a"), str(home / "a/b"), str(home / "a/b/c"), str(home / "top2")], paths


def test_search_answers_are_absolute_on_both_hosts(fake_ssh, tmp_path, monkeypatch):
    probe(fake_ssh)
    (fake_ssh.home / "proj").mkdir()
    home = tmp_path / "home"
    home.mkdir()
    (home / "proj").mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)
    _clear_search_cache()
    client = Client(tmp_path)
    try:
        status, got = client.request("/api/folders/search", {"ssh": "devbox", "query": "proj"})
        assert status == 200 and got["paths"] == [f"{fake_ssh.home}/proj"], got
        assert got["home"] == str(fake_ssh.home)
        status, got = client.request("/api/folders/search", {"query": "proj"})
        assert status == 200 and got["paths"] == [str(home / "proj")], got
    finally:
        client.close()


def test_search_typed_paths_split_like_paseo(fake_ssh, tmp_path):
    probe(fake_ssh)
    work = fake_ssh.home / "work"
    for name in ("apple", "apricot", ".app-hidden"):
        (work / name).mkdir(exist_ok=True)
    local = tmp_path / "w"
    local.mkdir()
    (local / "apple").mkdir()
    client = Client(tmp_path)
    try:
        cases = (("~/work/", [str(work / "apple"), str(work / "apricot")]),
                 ("~/work/app", [str(work / "apple")]),
                 ("~", None), ("~/", None))
        for query, expected in cases:
            status, got = client.request("/api/folders/search", {"ssh": "devbox", "query": query})
            assert status == 200
            if expected is not None:
                assert got["paths"] == expected, (query, got)
        status, got = client.request("/api/folders/search", {"ssh": "devbox", "query": "/"})
        assert status == 200 and got["paths"] and all(p.startswith("/") and "//" not in p for p in got["paths"])
        status, got = client.request("/api/folders/search", {"query": str(local) + "/app"})
        assert status == 200 and got["paths"] == [str(local / "apple")]
        status, got = client.request("/api/folders/search", {"query": "/"})
        assert status == 200 and got["paths"] and all("//" not in p for p in got["paths"])
    finally:
        client.close()


def test_two_hosts_build_their_indexes_independently(fake_ssh, tmp_path, monkeypatch):
    probe(fake_ssh)
    (fake_ssh.home / "x").mkdir()
    release = threading.Event()
    original = server._index_ssh

    def held(ssh, home):
        release.wait(1)
        return original(ssh, home)

    monkeypatch.setattr(server, "_index_ssh", held)
    _clear_search_cache()
    client = Client(tmp_path)
    try:
        status, got = client.request("/api/folders/search", {"ssh": "devbox", "query": "x"})
        assert status == 200 and got["paths"] == [f"{fake_ssh.home}/x"]
    finally:
        client.close()


def test_search_create_error_ends_with_a_period(fake_ssh, tmp_path):
    if os.geteuid() == 0:
        pytest.skip("root creates folders regardless of their permissions")
    probe(fake_ssh)
    base = fake_ssh.home / "locked-parent"
    base.mkdir()
    base.chmod(0o555)
    client = Client(tmp_path)
    try:
        status, got = client.request("/api/folders/create", {"ssh": "devbox", "parent": "~/locked-parent",
                                                             "name": "x"})
        assert status == 400 and got["error"].endswith("."), got
        locked = tmp_path / "locked"
        locked.mkdir()
        locked.chmod(0o555)
        status, got = client.request("/api/folders/create", {"parent": str(locked), "name": "x"})
        assert status == 400 and got["error"].endswith("."), got
    finally:
        base.chmod(0o755)
        client.close()

# ---- the typed-path listing's cap ---- #
def test_typed_path_listing_lists_every_folder_in_order(fake_ssh, tmp_path, monkeypatch):
    probe(fake_ssh)
    work = fake_ssh.home / "work"
    for i in range(40):
        (work / f"f{i:02d}").mkdir()
    local = tmp_path / "w"
    local.mkdir()
    for i in range(40):
        (local / f"f{i:02d}").mkdir()
    client = Client(tmp_path)
    try:
        status, got = client.request("/api/folders/search", {"ssh": "devbox", "query": "~/work/"})
        assert status == 200 and got["paths"] == [str(work / f"f{i:02d}") for i in range(40)], got
        assert got["more"] is False
        status, got = client.request("/api/folders/search", {"query": str(local) + "/"})
        assert status == 200 and got["paths"] == [str(local / f"f{i:02d}") for i in range(40)], got
        assert got["more"] is False
    finally:
        client.close()


def test_typed_path_listing_reports_more_beyond_the_cap(fake_ssh, tmp_path, monkeypatch):
    monkeypatch.setattr(server, "BROWSE_RESULTS", 5)
    probe(fake_ssh)
    work = fake_ssh.home / "work"
    for i in range(8):
        (work / f"f{i}").mkdir()
    client = Client(tmp_path)
    try:
        status, got = client.request("/api/folders/search", {"ssh": "devbox", "query": "~/work/"})
        assert status == 200 and len(got["paths"]) == 5 and got["more"] is True, got
    finally:
        client.close()


def test_the_ranked_search_still_caps_at_30(fake_ssh, tmp_path, monkeypatch):
    probe(fake_ssh)
    for i in range(40):
        (fake_ssh.home / f"proj{i}").mkdir()
    _clear_search_cache()
    client = Client(tmp_path)
    try:
        status, got = client.request("/api/folders/search", {"ssh": "devbox", "query": "proj"})
        assert status == 200 and len(got["paths"]) == 30, got
    finally:
        client.close()
