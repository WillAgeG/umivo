"""Unified tool set, legacy sessions, composer and browser previews."""

import json

import pytest

from fakes import FakeResponses, call, make_session, say
from test_server import Client
import test_web_timeline as timeline
from umivo import session
from umivo.runtime import agent as runtime, browser_tool


page = timeline.page


@pytest.fixture
def available(monkeypatch):
    monkeypatch.setattr(browser_tool, "_playwright_installed", lambda: True)
    monkeypatch.setattr(browser_tool, "_cached_has_browser", lambda *args: True)
    return dict(browser=True, image_generation=True, web_search=True, file_edit=True)


ALL = ["bash", "generate_image", "browser", "web_search", "file_edit"]


@pytest.mark.parametrize("old", ["full", "code", "browser", "search"])
def test_legacy_sessions_resume_and_fork_with_all_available_tools(tmp_path, available, old):
    session.write_settings(available)
    path = session.create(tmp_path, interactive=True)
    file = path / "config.json"
    cfg = json.loads(file.read_text())
    assert "tool_profile" not in cfg
    file.write_text(json.dumps({**cfg, "tool_profile": old}))
    for directory in (path, session.fork(path)):
        agent = runtime.Agent(directory)
        agent.load_config()
        agent.load_prompt()
        assert "tool_profile" not in agent.cfg
        assert [t["name"] for t in agent.tools] == ALL
        listing = [line for line in agent.prompt.splitlines() if line.startswith("Tool: ")]
        assert listing == [f"Tool: {name}." for name in ALL]
        assert all(t["description"].strip() for t in agent.tools)
        agent.cfg["remote"] = {"host": "host", "path": "/work"}
        assert [t["name"] for t in agent.tools] == ["bash", "generate_image", "web_search"]
        agent.cfg.update(file_edit=False, web_search=False, image_generation=False, browser=False)
        assert [t["name"] for t in agent.tools] == ["bash"]


def test_explicitly_disabled_tools_reject_stale_calls(tmp_path, available, monkeypatch):
    srv = FakeResponses(
        [
            [
                call("browser", 1, action="snapshot"),
                call("web_search", 2, query="x"),
                call("generate_image", 3, prompt="x"),
            ],
            [say("ok")],
        ]
    )
    try:
        agent = runtime.Agent(make_session(tmp_path, srv.url, file_edit=True, browser=False, web_search=False, image_generation=False))
        for attr in ("_run_parallel_tool_batch", "tool_web_search", "tool_generate_image", "tool_browser"):
            monkeypatch.setattr(agent, attr, lambda *args: pytest.fail("disabled tool ran"))
        assert agent.run() == 0
        assert [t["name"] for t in srv.requests[0]["tools"]] == ["bash", "file_edit"]
        assert srv.requests[0]["tools"] == srv.requests[1]["tools"]
        assert json.dumps(srv.requests[1]["input"]).count("tool disabled or unavailable") == 3
    finally:
        srv.close()


def test_old_api_clients_cannot_narrow_the_tool_set(tmp_path, available):
    session.write_settings(available)
    client = Client(tmp_path)
    try:
        assert "tool_profiles" not in client.request("/api/state")[1]
        status, made = client.request("/api/sessions", {"no_project": True, "tool_profile": "code"})
        assert status == 200
        ctl = client.hub.controller(made["id"])
        assert "tool_profile" not in ctl.state()
        assert [t["name"] for t in ctl.agent.tools] == ALL
    finally:
        client.close()


def test_compact_preview_keeps_evidence_and_offers_expansion():
    snap = dict(
        url="https://example.org",
        title="Orders",
        text="start" + "x" * 7300 + "end",
        elements=[dict(tag="button", ref=i, label=f"item {i}") for i in range(1, 81)],
    )
    kwargs = dict(
        status=200,
        action_note="Step 2 failed",
        screenshot_rel="shot.png",
        downloads=[dict(rel="download.csv", size_bytes=82)],
    )
    logs = ["old", "1", "2", "latest"]
    preview = browser_tool._format_snapshot(snap, logs, compact=True, **kwargs)
    full = browser_tool._format_snapshot(snap, logs, **kwargs)
    for value in (
        "start",
        "end",
        "[16]",
        "snapshot",
        "latest",
        "Step 2 failed",
        "shot.png",
        "download.csv",
        "HTTP 200",
    ):
        assert value in preview
    assert len(preview) < 2200
    assert "[17]" not in preview and "old" not in preview
    assert "[80]" in full and "old" in full and snap["text"] in full


def test_real_snapshot_expands_preview(tmp_path):
    if not browser_tool.is_enabled({"browser": True}):
        pytest.skip("Chromium unavailable")
    (tmp_path / "long.html").write_text("<p>" + "x" * 3000 + "middle" + "y" * 3000 + "</p>")
    browser = browser_tool.BrowserSession()
    try:
        cfg = {"workdir": str(tmp_path)}
        preview = browser.execute(cfg, {"action": "open", "url": "long.html", "description": "open"})
        expanded = browser.execute(cfg, {"action": "snapshot", "description": "inspect"})
        assert "middle" not in preview["text"] and "snapshot" in preview["text"]
        assert "middle" in expanded["text"]
    finally:
        browser.close()


def test_cli_new_chat_and_resume(tmp_path, monkeypatch, available):
    from umivo import cli, ui

    srv = FakeResponses([[say("ok")], [say("again")]])
    try:
        session.write_settings(
            dict(api_base=srv.url, auth="none", **available)
        )
        session.set_trust(tmp_path, True)
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(ui, "WARM", False)
        assert cli.main(["-p", "one"]) == 0
        assert cli.main(["-c", "-p", "two"]) == 0
        assert len(srv.requests) == 2
        for request in srv.requests:
            assert [tool["name"] for tool in request["tools"]] == ALL
    finally:
        srv.close()


def test_model_options_cannot_restore_a_legacy_profile(tmp_path):
    cfg = session.new_config(tmp_path, interactive=True, overrides={"tool_profile": "code"})
    cfg["model_options"] = {"other": {"tool_profile": "full"}}
    cfg.update(session.model_changes(cfg, "other"))
    assert "tool_profile" not in cfg


def test_all_tools_on_first_message_from_composer(page, tmp_path, available):
    srv = FakeResponses([[say("profile-check-done")]])
    try:
        session.write_settings(dict(api_base=srv.url, auth="none", **available))
        session.set_trust(tmp_path, True)
        page.eval("loadOverview().then(() => true)")
        assert page.eval("!$('tool-profile')")
        page.eval("view.next={tool_profile:'code'}")
        page.eval("input.value='profile check'; send('steer').then(() => true)")
        page.wait_for("log.textContent.includes('profile-check-done')")
        assert len(srv.requests) == 1
        assert [t["name"] for t in srv.requests[0]["tools"]] == ALL
        assert page.eval("!view.state.tool_profile && !view.next")
    finally:
        srv.close()


@pytest.mark.parametrize("override,expected", [(None, True), (False, False)])
def test_usage_is_visible_by_default_across_forks(tmp_path, override, expected):
    options = {}
    if override is not None:
        options["status_line"] = override
    path = session.create(tmp_path, interactive=True, overrides=options)
    for folder in (path, session.fork(path)):
        agent = runtime.Agent(folder)
        agent.load_config()
        assert agent.cfg["status_line"] is expected
        assert agent.cfg["progress_updates"] is False


def test_local_header_is_shared_until_project_directory(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    first, second = (session.context_block(p, project=False) for p in (a, b))
    prefix = first.split(f"cwd: {a}")[0]
    assert "shell:" in prefix and "mcp cli:" in prefix
    assert second.startswith(prefix + f"cwd: {b}") and str(a) not in second


def test_local_code_titles_keep_command_and_path_in_details(page):
    page.eval("""view.state = {...view.state};
        drawHistory([{type:'user',n:0,text:'Work'}],true);
        show({type:'tool_start', name:'bash', args:{description:'Run command',command:'echo sample'}});""")
    assert page.eval("!!liveLabel() && !liveLabel().includes('sample')")
    assert page.eval("view.tool.box.querySelector('.raw-command').textContent") == "echo sample"
    assert page.eval("toolDescription({description:'Write file',path:'sub/app.py'}).endsWith(' · app.py')")
    assert page.eval("toolDescription({description:'Run command',command:'git diff -- private.txt'}).endsWith(' · git')")
    assert page.eval("!toolDescription({description:'Run command',command:'TOKEN=value python run.py'}).includes('value')")
