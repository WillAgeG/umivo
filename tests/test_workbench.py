"""Workbench actions are offline, user-triggered, scoped and recoverable."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import time
from urllib.parse import quote

import pytest

from umivo import session, workbench, workbench_state
from umivo.runtime import auth
from umivo.snapshots import SnapshotError
from repl_driver import wait_until
from test_server import Client


@pytest.fixture()
def client(tmp_path):
    c = Client(tmp_path / "project")
    session.set_trust(c.hub.cwd, True)
    yield c
    c.close()


def create(client, no_project=False):
    status, data = client.request("/api/sessions", {"project": None} if no_project else {})
    assert status == 200, data
    return data["id"]


def get(client, action, sid=None, **data):
    args = {**({"session": sid} if sid else {}), **data}
    query = "&".join(f"{key}={quote(str(value))}" for key, value in args.items())
    return client.request(f"/api/workbench/{action}?{query}")


def post(client, route, sid=None, **data):
    return client.request(f"/api/workbench/{route}", {"session": sid, **data})


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                           "-c", "commit.gpgsign=false", *args], cwd=cwd, capture_output=True,
                          text=True, check=True).stdout


def test_state_survives_server_ports_and_merges_separate_drafts(client, tmp_path):
    assert post(client, "state", changes={"umivo.drafts": {"a": "first"}, "umivo.sideWidth": "333"})[0] == 200
    assert post(client, "state", changes={"umivo.drafts": {"b": "second"}})[0] == 200
    assert post(client, "state", changes={"umivo.drafts": {"a": "new"}})[0] == 200
    other = Client(tmp_path / "another")
    try:
        data = get(other, "state")[1]
        assert json.loads(data["umivo.drafts"]) == {"a": "new", "b": "second"}
        assert data["umivo.sideWidth"] == "333" and client.base != other.base
        assert other.request("/api/workbench/state", token=False)[0] == 403
        assert other.request("/api/workbench/state", {"changes": {}}, headers={"Origin": "https://bad.test"})[0] == 403
        assert post(other, "state", changes={"not-a-preference": "x"})[0] == 400
        if os.name != "nt":
            assert (auth.home() / "workbench.sqlite3").stat().st_mode & 0o777 == 0o600
    finally:
        other.close()
    assert post(client, "state", changes={"umivo.drafts": {"a": None}})[0] == 200
    assert json.loads(get(client, "state")[1]["umivo.drafts"]) == {"b": "second"}


def test_explorer_independent_of_replies_and_symlink_boundaries(client, tmp_path):
    sid = create(client, True)
    cwd = client.hub.controller(sid).cwd
    (cwd / "notes").mkdir()
    (cwd / "notes" / "report.csv").write_text('name,value\n"A,B","<script>"\n', encoding="utf-8")
    (cwd / "outside").symlink_to(tmp_path)
    status, data = get(client, "files", sid)
    assert status == 200 and [f["name"] for f in data["items"]] == ["notes"]
    assert get(client, "files", sid, path="outside")[0] == 403
    assert get(client, "files", sid, path="../")[0] == 403
    info = client.request(f"/api/sessions/{sid}/file-preview?path=notes/report.csv")[1]
    assert info["kind"] == "csv" and info["rows"][1] == ["A,B", "<script>"]
    assert not (client.hub.cwd / "notes").exists()
    assert get(client, "files", sid, root="session")[1]["root"].endswith(sid)


def test_pdf_is_data_only_with_size_and_magic_checks(client):
    sid = create(client)
    path = client.hub.cwd / "report.pdf"
    path.write_bytes(b"%PDF-1.4\n%%EOF")
    assert client.request(f"/api/sessions/{sid}/file-preview?path=report.pdf")[1]["kind"] == "pdf"
    headers, data = client.raw(f"/api/sessions/{sid}/pdf?path=report.pdf")
    assert data == path.read_bytes() and headers["Content-Type"] == "application/pdf"
    assert "sandbox" in headers["Content-Security-Policy"]
    path.write_text("<script>evil()</script>")
    assert client.request(f"/api/sessions/{sid}/pdf?path=report.pdf")[0] == 415
    path.write_bytes(b"%PDF-" + b"x" * 30_000_000)
    assert client.request(f"/api/sessions/{sid}/file-preview?path=report.pdf")[0] == 413


def test_export_and_project_promotion_preserve_old_context(client, tmp_path):
    sid = create(client, True)
    c = client.hub.controller(sid)
    (c.cwd / "a.txt").write_text("hello")
    old_cfg = (c.dir / "config.json").read_bytes()
    c.agent.save_transcript()
    old_transcript = (c.dir / "transcript.json").read_bytes()
    target = tmp_path / "copy.txt"
    assert post(client, "save-as", sid, path="a.txt", destination=str(target))[0] == 200
    assert target.read_text() == "hello"
    assert post(client, "save-as", sid, path="a.txt", destination=str(target))[0] == 409
    project = tmp_path / "promoted"
    assert post(client, "promote", sid, destination=str(project))[0] == 200
    assert (project / "a.txt").read_text() == "hello" and (c.cwd / "a.txt").exists()
    assert (c.dir / "config.json").read_bytes() == old_cfg
    assert (c.dir / "transcript.json").read_bytes() == old_transcript
    assert session.trust(project) is None


def test_empty_and_trashed_sessions_keep_workspace_ownership(client):
    sid = create(client, True)
    cwd = client.hub.controller(sid).cwd
    (cwd / "asset").write_bytes(b"12345")
    row = get(client, "workspaces")[1]["items"][0]
    assert row["owners"][0]["id"] == sid and row["bytes"] == 5
    assert post(client, "cleanup", id=cwd.name, confirm=cwd.name)[0] == 409
    client.request(f"/api/sessions/{sid}/delete", {})
    row = get(client, "workspaces")[1]["items"][0]
    assert row["owners"][0]["trash"]
    assert post(client, "cleanup", id=cwd.name, confirm=cwd.name)[0] == 409
    assert post(client, "restore", id=sid)[1]["id"] == sid
    assert (session.sessions_dir() / sid).is_dir() and (cwd / "asset").read_bytes() == b"12345"
    client.request(f"/api/sessions/{sid}/delete", {})
    assert post(client, "purge", id=sid, confirm="wrong")[0] == 400
    assert post(client, "purge", id=sid, confirm=sid)[0] == 200
    assert post(client, "cleanup", id=cwd.name, confirm=cwd.name)[0] == 200
    assert not cwd.exists()


def test_mcp_quotes_advanced_settings_and_skill_management(client):
    assert client.request("/api/mcp", {"name": "space", "command_line": '"/path with spaces/server" "one two" ""',
                                       "pairs_line": 'HOME="a b" ARG="a=b"'})[0] == 200
    spec = session.read_settings()["mcp_servers"]["space"]
    assert spec == {"command": "/path with spaces/server", "args": ["one two", ""], "env": {"HOME": "a b",
      "ARG": "a=b"}}
    assert client.request("/api/mcp", {"name": "bad", "command_line": '"unterminated'})[0] == 400
    config = {"provider": "openai-chat", "api_base": "https://gateway.example/v1", "api_key_env": "CUSTOM_API_KEY",
              "request_extra": {"temperature": 0.1}, "bash_timeout_s": 30}
    assert post(client, "advanced", values=config)[0] == 200
    assert get(client, "advanced")[1]["values"]["request_extra"] == {"temperature": 0.1}
    for value in ("http://remote.example/v1", "https://user:password@example.com", "file:///tmp/api"):
        assert post(client, "advanced", values={"api_base": value})[0] == 400
    assert post(client, "advanced", values={"unknown": True})[0] == 400
    assert post(client, "skill", name="writer", text="# Writer\nUseful skill")[0] == 200
    assert post(client, "skill", name="writer", text="replacement")[0] == 409
    assert post(client, "skill", name="writer", text="replacement", replace=True)[0] == 200
    assert get(client, "skills")[1]["items"][0]["text"] == "replacement"
    assert post(client, "skill", name="../escape", text="bad")[0] == 400
    assert post(client, "skill", name="writer", remove=True, confirm=True)[0] == 200
    assert not get(client, "skills")[1]["items"]


def test_git_operations_and_isolated_worktree(client):
    sid = create(client)
    cwd = client.hub.cwd
    git(cwd, "init", "-b", "main")
    (cwd / "a space.txt").write_text("first\n")
    assert post(client, "git", sid, action="stage", paths=["a space.txt"])[0] == 200
    assert get(client, "git", sid)[1]["files"][0]["index"] == "A"
    assert post(client, "git", sid, action="unstage", paths=["a space.txt"])[0] == 200
    assert get(client, "git", sid)[1]["files"][0]["index"] == "?"
    git(cwd, "add", ".")
    git(cwd, "commit", "-m", "initial")
    (cwd / "a space.txt").write_text("second\n")
    diff = get(client, "git-diff", sid, path="a space.txt")[1]
    assert "+second" in diff["patch"] and "-first" in diff["patch"]
    assert post(client, "git", sid, action="discard", paths=["a space.txt"])[0] == 400
    assert post(client, "git", sid, action="discard", paths=["a space.txt"], confirm=True)[0] == 200
    assert (cwd / "a space.txt").read_text() == "first\n"
    assert post(client, "git", sid, action="stage", paths=["../outside"])[0] == 403
    status, new = post(client, "git", sid, action="worktree-add", branch="task-isolated")
    assert status == 200, new
    path = Path(new["path"])
    assert path.is_dir() and path != cwd
    (path / "a space.txt").write_text("isolated\n")
    assert (cwd / "a space.txt").read_text() == "first\n"
    assert post(client, "git", sid, action="worktree-remove", path=str(path), confirm=True)[0] == 409
    git(path, "restore", "a space.txt")
    assert post(client, "git", sid, action="worktree-remove", path=str(path), confirm=True)[0] == 200
    assert not path.exists()


def test_git_panel_operates_on_the_selected_symbolic_link(client):
    sid = create(client)
    cwd = client.hub.cwd
    git(cwd, "init", "-b", "main")
    target = cwd / "target.md"
    target.write_text("original\n")
    git(cwd, "add", "target.md")
    git(cwd, "commit", "-m", "initial")
    target.write_text("separate edit\n")
    link = cwd / "link.md"
    link.symlink_to("target.md")

    status, preview = get(client, "git-diff", sid, path=link.name, untracked="1")
    assert status == 200 and preview["patch"] == "+target.md"
    assert post(client, "git", sid, action="stage", paths=[link.name])[0] == 200
    assert git(cwd, "diff", "--cached", "--name-only").splitlines() == [link.name]
    assert "target.md" in get(client, "git-diff", sid, path=link.name, staged="1")[1]["patch"]
    assert post(client, "git", sid, action="unstage", paths=[link.name])[0] == 200
    assert git(cwd, "diff", "--cached", "--name-only") == ""
    git(cwd, "add", link.name)
    link.unlink()
    link.symlink_to("missing.md")
    assert post(client, "git", sid, action="discard", paths=[link.name], confirm=True)[0] == 200
    assert link.readlink() == Path("target.md")
    assert target.read_text() == "separate edit\n"
    (cwd / "directory-link").symlink_to(cwd.parent, target_is_directory=True)
    assert get(client, "git-diff", sid, path="directory-link/file", untracked="1")[0] == 403


def test_terminal_interaction_interrupt_and_owner_isolation(client):
    from fakes import py_cmd
    sid, other = create(client), create(client, True)
    status, terminal = post(client, "terminal", sid, action="start")
    assert status == 200, terminal
    tid = terminal["id"]
    eol = "\r" if os.name == "nt" else "\n"
    assert post(client, "terminal", other, action="input", id=tid, text=f"echo wrong{eol}")[0] == 404
    assert post(client, "terminal", sid, action="input", id=tid,
                text=py_cmd("print('term-' + 'ready')") + eol)[0] == 200
    def output():
        return get(client, "terminals", sid, id=tid)[1]["items"][0]["output"]
    wait_until(lambda: "term-ready" in output(), what="interactive terminal output")
    assert post(client, "terminal", sid, action="resize", id=tid, rows=40, cols=110)[0] == 200
    sleep_cmd = "Start-Sleep 30" if os.name == "nt" else "sleep 30"
    post(client, "terminal", sid, action="input", id=tid, text=sleep_cmd + eol)
    time.sleep(0.4)
    assert post(client, "terminal", sid, action="input", id=tid, text="\x03")[0] == 200
    if os.name == "nt":
        time.sleep(0.4)
    post(client, "terminal", sid, action="input", id=tid,
         text=py_cmd("print('after-' + 'interrupt')") + eol)
    wait_until(lambda: "after-interrupt" in output(), what="terminal interrupt")
    assert post(client, "terminal", sid, action="close", id=tid)[0] == 200
    assert not get(client, "terminals", sid)[1]["items"]
    assert client.hub.controller(sid).agent.meta["model_calls"] == 0


def test_terminal_poll_reads_a_snapshot_when_a_terminal_starts_mid_poll(client):
    """Polling and starting a terminal run together: the poll reads a snapshot, not the live dict."""
    sid = create(client)
    wb = client.hub.workbench

    class Stub:
        def __init__(self, tid, read):
            self.id, self.owner, self.read = tid, sid, read

    def read(after):
        wb.terminals["late"] = Stub("late", lambda _after: {"id": "late"})   # a start lands mid-poll
        return {"id": "first"}

    wb.terminals["first"] = Stub("first", read)
    try:
        status, data = get(client, "terminals", sid)
    finally:
        wb.terminals.clear()
    assert status == 200, data
    assert data["items"] == [{"id": "first"}]


def test_safe_undo_preserves_other_files_and_refuses_same_file_edit(client):
    sid = create(client)
    c = client.hub.controller(sid)
    file = c.cwd / "mine.txt"
    file.write_text("before")
    commit = c.snaps.checkpoint("turn A")
    file.write_text("after A")
    c.report_changes(commit)
    (c.cwd / "external.txt").write_text("not the model")
    assert client.request(f"/api/sessions/{sid}/undo", {})[0] == 200
    assert file.read_text() == "before" and (c.cwd / "external.txt").read_text() == "not the model"
    commit = c.snaps.checkpoint("another A")
    file.write_text("A")
    c.report_changes(commit)
    file.write_text("later editor")
    status, data = client.request(f"/api/sessions/{sid}/undo", {})
    assert status == 409 and "changed after" in data["error"]
    assert file.read_text() == "later editor"


def test_safe_undo_refuses_ambiguous_overlapping_turns(client):
    a, b = [client.hub.controller(create(client)) for _ in range(2)]
    ca = a.snaps.checkpoint("A start")
    cb = b.snaps.checkpoint("B start")
    (a.cwd / "shared.txt").write_text("overlap")
    b.report_changes(cb)
    a.report_changes(ca)
    with pytest.raises(SnapshotError, match="overlapped"):
        a.snaps.undo()
    assert (a.cwd / "shared.txt").read_text() == "overlap"


def test_health_invalid_config_backup_and_no_model_calls(client):
    session.settings_path().write_text("{broken")
    data = get(client, "health")[1]
    assert not data["config_ok"] and data["git"]
    assert client.request("/api/sessions", {"project": None})[0] == 409
    status, done = post(client, "repair-config", confirm=True)
    assert status == 200 and Path(done["backup"]).read_text() == "{broken"
    assert session.read_settings() == {} and get(client, "health")[1]["config_ok"]
    assert get(client, "usage")[1]["items"] == []
    assert get(client, "tasks")[1]["items"] == []
    assert get(client, "not-a-route")[0] == 409


def test_state_bad_values_are_transactional():
    workbench_state.patch({"umivo.drafts": {"A": "kept"}})
    with pytest.raises(ValueError):
        workbench_state.patch({"umivo.drafts": {"A": "bad"}, "umivo.large": 123})
    assert json.loads(workbench_state.read()["umivo.drafts"])["A"] == "kept"
    with pytest.raises(workbench.WorkbenchError):
        workbench.parse_mcp("test", "missing-equals")


def test_out_of_order_unload_writes_cannot_replace_newer_draft():
    workbench_state.patch({"umivo.drafts": {"A": "new"}}, "tab", 2)
    workbench_state.patch({"umivo.drafts": {"A": "old", "B": "other"}}, "tab", 1)
    assert json.loads(workbench_state.read()["umivo.drafts"]) == {"A": "new", "B": "other"}
    workbench_state.patch({"umivo.drafts": {"A": None}}, "tab", 3)
    workbench_state.patch({"umivo.drafts": {"A": "new"}}, "tab", 2)
    assert json.loads(workbench_state.read()["umivo.drafts"]) == {"B": "other"}


def test_explicit_project_move_leaves_original_context_and_empty_folder(client, tmp_path):
    sid = create(client, True)
    c = client.hub.controller(sid)
    (c.cwd / "a.txt").write_text("move me")
    destination = tmp_path / "moved-project"
    assert post(client, "promote", sid, destination=str(destination), move=True)[0] == 400
    status, data = post(client, "promote", sid, destination=str(destination), move=True, confirm=True)
    assert status == 200 and not data["original_kept"]
    assert (destination / "a.txt").read_text() == "move me" and c.cwd.is_dir() and not list(c.cwd.iterdir())
    assert session.info(c.dir)["cwd"] == str(c.cwd)


def test_legacy_or_unfinished_undo_is_not_assumed_to_be_this_sessions_work(client):
    sid = create(client)
    c = client.hub.controller(sid)
    c.snaps.checkpoint("no recorded turn end")
    (c.cwd / "external.txt").write_text("unknown authorship")
    status, data = client.request(f"/api/sessions/{sid}/undo", {})
    assert status == 409 and "authorship" in data["error"]
    assert (c.cwd / "external.txt").read_text() == "unknown authorship"


def test_git_commit_branch_remote_configuration_and_history(client):
    sid = create(client)
    cwd = client.hub.cwd
    git(cwd, "init", "-b", "main")
    git(cwd, "config", "user.name", "Workbench test")
    git(cwd, "config", "user.email", "workbench@example.invalid")
    git(cwd, "config", "commit.gpgsign", "false")
    git(cwd, "config", "core.hooksPath", str(cwd / "no-hooks"))
    (cwd / "note.txt").write_text("hello\n")
    assert post(client, "git", sid, action="stage", paths=["note.txt"])[0] == 200
    assert post(client, "git", sid, action="commit", message="Workbench commit")[0] == 200
    state = get(client, "git", sid)[1]
    sha = state["log"].split("\t")[0]
    assert "+hello" in get(client, "git-commit", sid, commit=sha)[1]["patch"]
    assert get(client, "git-commit", sid, commit="--help")[0] == 400
    assert post(client, "git", sid, action="branch", branch="review")[0] == 200
    assert post(client, "git", sid, action="switch", branch="main")[0] == 200
    assert post(client, "git", sid, action="branch-delete", branch="review", confirm=True)[0] == 200
    assert post(client, "git", sid, action="remote-add", name="origin", url="https://example.invalid/repo.git",
                confirm=True)[0] == 200
    assert get(client, "git", sid)[1]["remotes"] == ["origin"]
    assert post(client, "git", sid, action="remote-remove", name="origin", confirm=True)[0] == 200
    assert not get(client, "git", sid)[1]["remotes"]
    assert post(client, "git", sid, action="remote-add", name="bad", url="ext::echo bad", confirm=True)[0] == 400
    assert post(client, "git", sid, action="push")[0] == 400  # no network operation without an explicit user action


def test_editor_argv_and_busy_folder_writes(client, monkeypatch):
    sid = create(client)
    c = client.hub.controller(sid)
    (c.cwd / "a space.py").write_text("pass\n")
    calls = []
    monkeypatch.setattr(workbench, "run", lambda cwd, args, timeout=20: calls.append(args) or "")
    from umivo.runtime import osutil
    assert post(client, "editor", sid, editor="code", path="a space.py", line=7)[0] == 200
    assert calls == [[osutil.resolve_executable("code"), "--goto", str(c.cwd / "a space.py") + ":7"]]
    assert post(client, "editor", sid, editor="arbitrary-executable")[0] == 400
    c.busy = True
    try:
        assert post(client, "save-as", sid, path="a space.py", destination=str(c.cwd.parent / "out"))[0] == 409
    finally:
        c.busy = False


def test_app_inbox_keeps_outcomes_and_usage_is_local(client):
    from test_no_project import record
    sid = create(client, True)
    c = client.hub.controller(sid)
    record(c.dir, "Failed task", 1)
    c.emit({"type": "turn_end", "status": "error"})
    client.hub.controllers.pop(sid)
    rows = get(client, "tasks")[1]["items"]
    assert rows[0]["id"] == sid and rows[0]["status"] == "error"
    assert get(client, "usage")[1]["items"][0]["id"] == sid


def test_active_terminal_keeps_its_session_and_workspace(client, tmp_path):
    sid = create(client, True)
    t = post(client, "terminal", sid, action="start")[1]["id"]
    try:
        assert client.request(f"/api/sessions/{sid}/delete", {})[0] == 409
        assert post(client, "promote", sid, destination=str(tmp_path / "move"), move=True, confirm=True)[0] == 409
        assert client.hub.idle_for() == 0
        assert client.request("/api/ping")[1]["busy"]
    finally:
        post(client, "terminal", sid, action="close", id=t)
    assert client.request(f"/api/sessions/{sid}/delete", {})[0] == 200


def test_compaction_settings_defaults_validation_and_current_session(client):
    sid = create(client)
    config = {"enabled": True, "threshold_tokens": 100000, "reserve_tokens": 16384, "keep_recent_tokens": 20000,
              "model_overrides": {"anthropic/claude-opus-5-5": {"threshold_tokens": 150000}}}
    assert client.hub.controller(sid).agent.cfg["compaction"]["enabled"] is False
    assert post(client, "advanced", values={"compaction": config})[0] == 200
    assert get(client, "advanced")[1]["values"]["compaction"] == config
    assert session.new_config(client.hub.cwd, interactive=True)["compaction"] == config
    assert client.hub.controller(sid).agent.cfg["compaction"]["threshold_tokens"] is None
    for value in (True, {"enabled": "true"}, {"threshold_tokens": -1}, {"model_overrides": {"x": {}}}):
        assert post(client, "advanced", values={"compaction": value})[0] == 400
        assert client.request(f"/api/sessions/{sid}/config", {"key": "compaction", "value": value})[0] == 409
    status, data = client.request(f"/api/sessions/{sid}/config", {"key": "compaction", "value": config})
    assert status == 200 and data["state"]["compaction"] == config
    controller = client.hub.controller(sid)
    assert json.loads((controller.dir / "config.json").read_text())["compaction"] == config
    controller.busy = True
    try:
        controller.configure("compaction", {"enabled": False})
        assert controller.agent.cfg["compaction"]["enabled"]
        assert controller.pending["compaction"] == {"enabled": False}
    finally:
        controller.busy = False
    assert controller.agent.meta["model_calls"] == 0


def test_jobs_lists_commands_newest_first_with_detached_hints(client):
    import tempfile
    sid = create(client, True)
    c = client.hub.controller(sid)
    outdir = c.dir / "log" / "outputs"
    outdir.mkdir(parents=True, exist_ok=True)
    seq = 0

    def run(command, exit_code=0, duration=1.2, output=""):
        nonlocal seq
        seq += 1
        out = outdir / str(seq)
        out.write_text("$ " + command.splitlines()[0] + "\n" + output, encoding="utf-8")
        with open(c.dir / "log" / "journal.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps({"kind": "tool_call", "tool": "bash",
                                "args": json.dumps({"command": command, "description": "t"}),
                                "ts": 1000 + seq}) + "\n")
            f.write(json.dumps({"kind": "tool_result", "tool": "bash", "exit_code": exit_code,
                                "duration_s": duration, "chars": len(output),
                                "output": str(out), "ts": 1000 + seq}) + "\n")

    run("pytest -q", 0, 2.5, "3 passed\n")
    (c.cwd / "server.log").write_text("listening on :8000\n", encoding="utf-8")
    run("nohup python -m http.server > server.log 2>&1 &", 0, 0.1, "")
    run("false", 1, 0.3, "boom\n")
    run("nohup x > /no-such-dir-xyz/q.log 2>&1 &", 0, 0.1, "")
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".log")
    tmp.write(b"tmp hello\n")
    tmp.close()
    run(f"nohup x > {tmp.name} 2>&1 &", 0, 0.1, "")
    try:
        status, data = get(client, "jobs", sid)
        assert status == 200, data
        assert data["running"] is None
        assert [i["command"] for i in data["items"]] == [
            f"nohup x > {tmp.name} 2>&1 &", "nohup x > /no-such-dir-xyz/q.log 2>&1 &",
            "false", "nohup python -m http.server > server.log 2>&1 &", "pytest -q"]
        by_command = {i["command"]: i for i in data["items"]}
        passed = by_command["pytest -q"]
        assert passed["ok"] and passed["status"] == "2.5s" and "3 passed" in (passed["tail"] or "")
        assert passed["detached"] is False and "log" not in passed
        assert by_command["false"]["status"] == "exit 1 · 0.3s"
        http = by_command["nohup python -m http.server > server.log 2>&1 &"]
        assert http["detached"] is True and http["log"]["exists"] is True
        assert "listening" in (http["log"]["tail"] or "")
        outside = by_command["nohup x > /no-such-dir-xyz/q.log 2>&1 &"]
        assert outside["detached"] is True and outside["log"] == {"target": "/no-such-dir-xyz/q.log",
                                                                  "exists": False}
        assert "tmp hello" in (by_command[f"nohup x > {tmp.name} 2>&1 &"]["log"]["tail"] or "")
        c.busy = True
        c.doing = {"kind": "command", "text": "sleep 60"}
        try:
            assert get(client, "jobs", sid)[1]["running"] == {"kind": "command", "text": "sleep 60",
                                                                 "since": None}
        finally:
            c.busy = False
            c.doing = None
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def test_jobs_parser_edges_truncation_cap_and_version(client):
    sid = create(client, True)
    c = client.hub.controller(sid)
    outdir = c.dir / "log" / "outputs"
    outdir.mkdir(parents=True, exist_ok=True)
    seq = 0

    def run(command, exit_code=0, output="", raw_args=None):
        nonlocal seq
        seq += 1
        out = outdir / f"e{seq}"
        out.write_text("$ x\n" + output, encoding="utf-8")
        args = raw_args if raw_args is not None else json.dumps({"command": command, "description": "t"})
        with open(c.dir / "log" / "journal.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps({"kind": "tool_call", "tool": "bash", "args": args, "ts": 2000 + seq}) + "\n")
            if exit_code != "pending":
                f.write(json.dumps({"kind": "tool_result", "tool": "bash", "exit_code": exit_code,
                                    "duration_s": 0.1, "chars": len(output),
                                    "output": str(out), "ts": 2000 + seq}) + "\n")

    (c.cwd / "err.log").write_text("bad\n", encoding="utf-8")
    (c.cwd / "my log.txt").write_text("quoted\n", encoding="utf-8")
    (c.cwd / "a.log").write_text("aaa\n", encoding="utf-8")
    (c.cwd / "b.log").write_text("bbb\n", encoding="utf-8")
    (c.cwd / "t.log").write_text("tmux\n", encoding="utf-8")
    run("cmd 2> err.log &", 0, "")
    run('nohup x > "my log.txt" 2>&1 &', 0, "")
    run("cmd > a.log 2> b.log &", 0, "")
    run("tmux new-session -d -s x 'cmd > t.log 2>&1'", 0, "")
    run("sleep 60 & echo done", 0, "")
    run("a && b", 0, "")
    run("superseded", "pending")
    run("after superseded", 0, "")
    run("live call", "pending")
    run("ignored", 0, "", raw_args=json.dumps({"_truncated": "trunc cmd"}))
    long_command = "first line\n" + "x" * 5000
    run(long_command, 0, "")
    status, data = get(client, "jobs", sid)
    assert status == 200, data
    by_command = {i["command"]: i for i in data["items"]}
    assert by_command["cmd 2> err.log &"]["logs"][0]["target"] == "err.log"
    assert by_command["cmd 2> err.log &"]["logs"][0]["tail"] == "bad\n"
    quoted = by_command['nohup x > "my log.txt" 2>&1 &']
    assert quoted["logs"][0]["target"] == "my log.txt" and quoted["logs"][0]["exists"] is True
    assert quoted["logs"][0]["path"] == str(c.cwd / "my log.txt")
    multi = by_command["cmd > a.log 2> b.log &"]
    assert [log["target"] for log in multi["logs"]] == ["a.log", "b.log"]
    assert multi["log"] == multi["logs"][0]
    assert by_command["tmux new-session -d -s x 'cmd > t.log 2>&1'"]["logs"][0]["tail"] == "tmux\n"
    mid = by_command["sleep 60 & echo done"]
    assert mid["detached"] is True and "logs" not in mid
    assert by_command["a && b"]["detached"] is False
    assert by_command["superseded"]["done"] is False
    assert by_command["superseded"]["status"] == "no result"
    run("tmux new-window -t x", 0, "")
    assert get(client, "jobs", sid)[1]["items"][0]["detached"] is False
    seq += 1
    with open(c.dir / "log" / "journal.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({"kind": "tool_call", "tool": "bash",
                            "args": json.dumps({"command": "preempted", "description": "t"}),
                            "ts": 4000}) + "\n")
        f.write(json.dumps({"kind": "interrupt", "ts": 4001}) + "\n")
    run("next", 0, "")
    assert get(client, "jobs", sid)[1]["items"][1]["status"] == "stopped"
    assert by_command["live call"]["done"] is False
    trailing = create(client, True)
    tc = client.hub.controller(trailing)
    with open(tc.dir / "log" / "journal.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({"kind": "tool_call", "tool": "bash",
                            "args": json.dumps({"command": "sleep 300", "description": "t"}),
                            "ts": 9999}) + "\n")
    assert get(client, "jobs", trailing)[1]["items"] == []
    assert by_command["trunc cmd"]["done"] is True
    long_item = by_command["first line"]
    assert long_item["chars"] == len(long_command) and len(long_item["full"]) == 4000
    assert long_item["full"].startswith("first line\nx")
    data = get(client, "jobs", sid)[1]
    assert data["v"]
    assert get(client, "jobs", sid, v=data["v"])[1] == {"unchanged": True, "running": None, "v": data["v"]}
    run("one more", 0, "")
    assert get(client, "jobs", sid, v=data["v"])[1]["items"][0]["command"] == "one more"
    c.busy = True
    c.doing = {"kind": "command", "text": "sleep 60"}
    c.asked_at = 12345.0
    try:
        running = get(client, "jobs", sid)[1]["running"]
        assert running == {"kind": "command", "text": "sleep 60", "since": 12345.0}
    finally:
        c.busy = False
        c.doing = None
    for n in range(60):
        run(f"filler-{n}", 0, "")
    assert len(get(client, "jobs", sid)[1]["items"]) == 50


def test_git_panel_handles_non_repo_and_initializes_cleanly(client):
    plain_dir = client.hub.cwd
    (plain_dir / "hello.txt").write_text("hi\n", encoding="utf-8")
    sid = create(client)

    # Non-git workspace returns clean not_repo state instead of fatal git stderr.
    status, data = get(client, "git", sid)
    assert status == 200
    assert data.get("not_repo") is True

    # Other git endpoints never leak filesystem boundary errors.
    diff_code, diff_err = get(client, "git-diff", sid, path="hello.txt")
    assert diff_code == 409
    assert "not a Git repository" in diff_err["error"]
    assert "GIT_DISCOVERY_ACROSS_FILESYSTEM" not in diff_err["error"]

    # One-click init creates a repo with default branch + author config, and status works with 0 commits.
    init_code, init_res = post(client, "git", sid, action="init")
    assert init_code == 200
    assert (plain_dir / ".git").is_dir()

    status2, data2 = get(client, "git", sid)
    assert status2 == 200
    assert not data2.get("not_repo")
    assert data2["log"] == ""
    assert any(f["path"] == "hello.txt" for f in data2["files"])

    # Stage + commit works right after init without author identity errors.
    assert post(client, "git", sid, action="stage", paths=["hello.txt"])[0] == 200
    assert post(client, "git", sid, action="commit", message="Initial commit")[0] == 200
    status3, data3 = get(client, "git", sid)
    assert status3 == 200
    assert "Initial commit" in data3["log"]
