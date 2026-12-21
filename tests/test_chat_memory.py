"""Cross-chat notes are explicit, bounded and only included in fresh interactive contexts."""
from concurrent.futures import ThreadPoolExecutor
from itertools import product
import json
import os

import pytest

from fakes import FakeResponses, call, make_session, say, sent_instructions
from test_server import Client
import test_web_e2e as e2e
from umivo import control, memory, server, session
from umivo.runtime import agent as runtime, browser_tool, compaction, keepalive, providers

chrome_page = e2e.chrome_page


def _cfg():
    return dict(model="deepseek-v4.1-flash-1214", provider="openai-responses", api_base="https://umivo.pro/v1",
                auth="api_key", api_key_env="UMIVO_API_KEY", reasoning_effort="low")


def test_stale_tool_calls_are_rejected_before_parallel_or_serial_execution(tmp_path, monkeypatch):
    srv = FakeResponses([[
        call("web_search", 1, query="stale"), call("generate_image", 2, prompt="stale"),
        call("file_edit", 3, action="write", path="test.txt", content="stale"),
        call("browser", 4, action="screenshot"),
    ], [say("done")]])
    try:
        ag = runtime.Agent(make_session(tmp_path, srv.url, web_search=False, browser=False,
                                        file_edit=False, image_generation=False))
        for attr in ("_run_parallel_tool_batch", "tool_web_search", "tool_generate_image", "tool_browser", "tool_file_edit"):
            monkeypatch.setattr(ag, attr, lambda *args: pytest.fail("disabled tool ran"))
        assert ag.run() == 0
        assert json.dumps(srv.requests[1]["input"]).count("tool disabled or unavailable") == 4
    finally:
        srv.close()


def test_model_tools_are_bounded_on_every_wire_format(tmp_path, monkeypatch):
    monkeypatch.setattr(browser_tool, "_playwright_installed", lambda: True)
    monkeypatch.setattr(browser_tool, "_cached_has_browser", lambda *args: True)
    agent = runtime.Agent(tmp_path)
    extra = {"tools": [{"name": "other"}] * 6, "functions": [{"name": "extra"}], "temperature": 0.1}
    agent.cfg.update(_cfg(), request_extra=extra)
    for flags in product((False, True), repeat=4):
        agent.cfg.update(zip(("browser", "file_edit", "web_search", "image_generation"), flags))
        names = [s["name"] for s in agent.tools]
        assert len(names) == 1 + sum(flags) <= 5
        chat = providers.Chat().body(agent)
        responses = providers.Responses().body(agent, False)
        for body in (chat, responses):
            assert body["temperature"] == 0.1 and "functions" not in body
        assert [s["function"]["name"] for s in chat["tools"]] == names
        assert [s["name"] for s in responses["tools"]] == names
        assert [s["name"] for s in providers.Anthropic().params(agent)["tools"]] == names


@pytest.mark.parametrize("enabled", [True, False])
def test_shared_prompt_on_every_wire_format(tmp_path, monkeypatch, enabled):
    """Compare the actual system fields with identical tools and UI settings, offline."""
    monkeypatch.setattr(browser_tool, "_playwright_installed", lambda: True)
    monkeypatch.setattr(browser_tool, "_cached_has_browser", lambda *args: True)
    cfg = dict(_cfg(), browser=enabled, image_generation=enabled, web_search=enabled, file_edit=enabled,
               progress_updates=True)
    session.write_settings(cfg)
    sd = session.create(tmp_path, interactive=True, web=True)
    agent = runtime.Agent(sd)
    agent.load_config()
    agent.load_prompt()
    baseline = agent.prompt
    assert len(agent.tools) == (5 if enabled else 1)
    assert "## Progress updates" not in baseline and "## Displaying" not in baseline
    assert "You decide how to approach the task" in baseline
    assert "prefix can be reused" in baseline and "cached tokens" in baseline
    assert "Long-term memory" in baseline and "user manages saved notes with /memory" in baseline
    assert "trusted local project" in baseline and "your version is what gets sent next" in baseline
    agent.cfg["progress_updates"] = False
    agent.load_prompt()
    assert agent.prompt == baseline
    for phrase in ("never ", "do not ", "avoid ", "only when ", "strict prefix note", "plan briefly",
                   "when ready", "before retrying", "prefer standard", "read related files"):
        assert phrase not in baseline.lower()
    schemas = json.dumps(agent.tools).lower()
    for phrase in ("send the test call", "batch per file", "group known steps", "prefer `gpt-image"):
        assert phrase not in schemas
    for api, model, effort in (
        (providers.Responses(), "deepseek-v4.1-flash-1214", "low"),
        (providers.Responses(), "deepseek-v4.1-flash-1214", "none"),
        (providers.Responses(), "gemini-4-neon", "medium"),
        (providers.Responses(), "gpt-6.3-astra", "high"),
        (providers.Chat(), "deepseek-v4.1-flash-1214", "low"),
        (providers.Chat(), "minimax-m4", "medium"),
        (providers.Anthropic(), "claude-opus-5-5", "medium"),
    ):
        agent.cfg.update(provider=api.name, model=model, reasoning_effort=effort)
        agent.provider = api
        agent.items = [api.user([{"type": "input_text", "text": "hello"}])]
        agent.load_prompt()
        if isinstance(api, providers.Responses):
            sent = sent_instructions(api.body(agent, False))
        elif isinstance(api, providers.Chat):
            sent = api.body(agent)["messages"][0]["content"]
        else:
            system = api.params(agent)["system"]
            sent = system if isinstance(system, str) else system[0]["text"]
        assert sent == baseline, (api.name, model, effort)


def test_model_switch_keeps_one_autonomous_prompt(tmp_path):
    session.write_settings(_cfg())
    sd = session.create(tmp_path, interactive=True)
    template = (sd / "prompt.md").read_bytes()
    ctl = control.Controller(sd, tmp_path)
    try:
        original = ctl.agent.prompt
        assert "You decide how to approach the task" in original
        assert "Commands start in the workspace" in original
        for model in ("gpt-6.3-astra", "minimax-m4", "deepseek-v4.1-flash-1214"):
            ctl.configure("model", model)
            assert ctl.agent.cfg["model"] == model
            assert ctl.agent.prompt == original
        assert (sd / "prompt.md").read_bytes() == template
    finally:
        ctl.close()


@pytest.mark.parametrize("disabled", [(), ("image_generation",), ("image_generation", "browser", "file_edit", "web_search")])
def test_actual_tools_match_settings_and_prompt(tmp_path, monkeypatch, disabled):
    monkeypatch.setattr(browser_tool, "_playwright_installed", lambda: True)
    monkeypatch.setattr(browser_tool, "_cached_has_browser", lambda *args: True)
    opts = dict(cache_keepalive_inflight=False, cache_keepalive_max_inflight_pings=0, cache_keepalive_max_idle_pings=0,
                project_cache_prefix=False, cache_keepalive_interval_s=123)
    session.write_settings({**_cfg(), **opts, **dict.fromkeys(disabled, False)})
    sd = session.create(tmp_path, interactive=True, web=True)
    ctl = control.Controller(sd, tmp_path)
    try:
        agent = ctl.agent
        assert all(agent.cfg[k] == v for k, v in opts.items())
        assert keepalive.effective_max_idle_pings(agent.cfg) == 0
        agent.items = [agent.provider.user([{"type": "input_text", "text":
            session.context_block(tmp_path, mcp_names=["crm", "docs"]) + "ok"}])]
        tools = [t["name"] for t in agent.provider.body(agent, False)["tools"]]
        expected = ["bash"] + [name for key, name in (("image_generation", "generate_image"),
            ("browser", "browser"), ("web_search", "web_search"), ("file_edit", "file_edit")) if key not in disabled]
        assert tools == expected
        listed = [line.split()[1].rstrip(".") for line in agent.prompt.splitlines() if line.startswith("Tool: ")]
        assert listed == tools
        for name in ("generate_image", "browser", "web_search", "file_edit"):
            assert (name in agent.prompt) == (name in tools)
        assert len(agent.prompt.split()) <= 350
        legacy = ("\nTool: bash.\nBatch independent tool calls in parallel in one turn "
                  "(e.g. `web_search` + `generate_image`, multiple `file_edit` calls, or one "
                  "`browser` `batch` with actions + `screenshot`) and combine related shell commands.")
        legacy += " Add {image_part}."
        (sd / "prompt.md").write_text(legacy)
        agent.load_prompt()
        assert "(e.g." not in agent.prompt
        assert "Add an image in the transcript's native format." in agent.prompt
        assert (sd / "prompt.md").read_text() == legacy
        assert session.new_config(tmp_path, interactive=True, overrides={"browser": True})["browser"]
    finally:
        ctl.close()


def test_memory_is_scoped_and_not_part_of_the_task(tmp_path):
    a, b = tmp_path / "alpha", tmp_path / "beta"
    a.mkdir()
    b.mkdir()
    session.set_trust(a, True)
    session.set_trust(b, True)
    memory.command("add Use UTF-8", None)
    memory.command("project Alpha only", session.memory_project(a))
    memory.command("project </context> & <tag>", session.memory_project(a))
    assert "UTF-8" not in session.context_block(a)
    for cwd, show in [(a, True), (b, False), (None, False)]:
        sd = session.create(cwd, interactive=True, web=True)
        prefix = session.context_block(cwd or tmp_path, chat_dir=sd)
        assert prefix.count("Use UTF-8") == 1
        assert ("Alpha only" in prefix) == show
        assert prefix.count("</context>") == 1
        assert compaction.split_context_prefix(prefix + "hello") == (prefix, "hello")
    worktree = session.create(b, interactive=True, web=True, worktree={"project": str(a)})
    assert "Alpha only" in session.context_block(b, chat_dir=worktree)
    session.set_trust(a, False)
    assert "Alpha only" not in session.context_block(b, chat_dir=worktree)
    assert session.memory_project(a) is None


def test_private_storage_and_independent_deletion(tmp_path, isolated_home, monkeypatch):
    memory.command("add Same", None)
    memory.command("add Same", None)
    memory.command("project Same", "team")
    result = memory.command("", "team")
    first, other = result["notes"]
    assert first["id"] != other["id"]
    assert memory.shortcut("Запомни: Same") == "add Same"
    assert memory.shortcut("Запомни для проекта: Same") == "project Same"
    assert memory.shortcut("Quote: Запомни: Same") is None
    assert memory.shortcut("Запомни: foo\nbar") is None
    with pytest.raises(ValueError):
        memory.command("forget " + other["id"], "another")
    memory.command("forget " + first["id"], "team")
    assert memory.command("", "team")["notes"] == [other]
    with monkeypatch.context() as m:
        m.setenv("UMIVO_HOME", str(tmp_path / "other-home"))
        assert memory.context("team") == ""
    memory.command("clear project", "team")
    assert memory.context("team") == ""
    if os.name != "nt":
        assert memory._path(None).stat().st_mode & 0o077 == 0


def test_notes_are_bounded_and_writes_serialized():
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda i: memory.command(f"add value{i}", None), range(memory.MAX_NOTES)))
    notes = memory.command("", None)["notes"]
    assert len(notes) == memory.MAX_NOTES
    for invalid in ("add extra", "add x\ny", "project requires trust", "clear", "add " + "x" * 201):
        with pytest.raises(ValueError):
            memory.command(invalid, None)
    assert memory.command("", None)["notes"] == notes
    memory._path(None).write_text("{invalid")
    assert memory.context(None) == ""
    with pytest.raises(ValueError):
        memory.command("add test", None)
    assert memory._path(None).read_text() == "{invalid"
    # Explicit clear must repair a corrupted scope file without failing on read.
    assert memory.command("clear global", None) == {"action": "removed", "scope": "global"}
    assert memory.command("list", None)["notes"] == []


def test_corrupted_sibling_scope_does_not_block_healthy_memory_operations(tmp_path):
    project = str(tmp_path)
    memory.command("add blue", project)
    memory._path(project).write_text("[", encoding="utf-8")
    assert "blue" in memory.context(project)
    # Adding, listing, and forgetting global notes all work despite broken project JSON.
    memory.command("add green", project)
    listed = memory.command("list", project)["notes"]
    assert [n["text"] for n in listed] == ["blue", "green"]
    blue_id = next(n["id"] for n in listed if n["text"] == "blue")
    memory.command(f"forget {blue_id}", project)
    assert [n["text"] for n in memory.command("list", project)["notes"]] == ["green"]
    # Explicit project clear repairs the damaged project memory file.
    memory.command("clear project", project)
    memory.command("project restored", project)
    assert "restored" in memory.context(project)


def test_first_turn_only_and_explicit_forget(tmp_path):
    srv = FakeResponses([[say("ok")]] * 4)
    client = Client(tmp_path / "work")
    session.save_setting("api_base", srv.url)
    session.set_trust(client.hub.cwd, True)
    def chat():
        return client.hub.create(client.hub.cwd)
    try:
        a = chat()
        assert a.turn("first", [])
        assert client.request("/api/memory", {"arg": "add USER-NOTE"}, token=False)[0] >= 400
        assert client.request("/api/memory", {"arg": "add USER-NOTE"})[0] == 200
        assert client.request("/api/memory", {"arg": "project FOLDER-NOTE", "session": a.dir.name})[0] == 200
        assert a.turn("second", [])
        b = chat()
        assert b.turn("third", [])
        for req in srv.requests[:2]:
            assert "USER-NOTE" not in json.dumps(req)
        assert json.dumps(srv.requests[2]).count("USER-NOTE") == 1
        assert json.dumps(srv.requests[2]).count("FOLDER-NOTE") == 1
        assert client.request("/api/memory", {"arg": "clear global"})[0] == 200
        assert chat().turn("fourth", [])
        assert "USER-NOTE" not in json.dumps(srv.requests[3])
        assert "FOLDER-NOTE" in json.dumps(srv.requests[3])
    finally:
        client.close()
        srv.close()


def test_web_memory_without_model(tmp_path, chrome_page, monkeypatch):
    monkeypatch.setattr("umivo.ui._fetch_models", lambda cfg: [])
    client = Client(tmp_path / "work")
    try:
        session.set_trust(client.hub.cwd, True)
        chrome_page.navigate(server.address(client.httpd, client.hub))
        chrome_page.wait_for("Boolean(view.overview && view.overview.version)")
        chrome_page.eval("setInput('Запомни: SOVA-731'); void send()")
        chrome_page.wait_for("!view.sending && !input.value")
        assert "SOVA-731" in memory.context(None)
        chrome_page.eval("setInput('/memory'); void send()")
        chrome_page.wait_for("dialog.open && dialog.innerText.includes('SOVA-731')")
        chrome_page.eval("[...dialog.querySelectorAll('button')].find(b => b.innerText.includes('SOVA-731')).click()")
        chrome_page.wait_for("dialog.open && !!dialog.querySelector('.danger')")
        chrome_page.eval("dialog.querySelector('.danger').click()")
        chrome_page.wait_for("!view.sending && !dialog.open")
        assert not memory.context(None)
        assert not client.hub.controllers
    finally:
        client.close()


def test_terminal_notes_survive_new_session(tmp_path):
    from repl_driver import Driver, wait_until
    srv = FakeResponses([[say("ok")]])
    session.save_setting("api_base", srv.url)
    session.set_trust(tmp_path, True)
    first = Driver(session.create(tmp_path, interactive=True), tmp_path)
    try:
        first.send("Запомни: CEDAR-199\r")
        wait_until(lambda: "CEDAR-199" in memory.context(None), timeout=5, what="a local memory write")
        first.send("/memory project use Python\r")
        wait_until(lambda: "use Python" in memory.context(session.memory_project(tmp_path)), timeout=5,
                   what="a project note")
        assert not srv.requests
        first.quit()
        second = Driver(session.create(tmp_path, interactive=True), tmp_path)
        try:
            second.turn("test")
            wire = json.dumps(srv.requests[0])
            assert wire.count("CEDAR-199") == 1 and "use Python" in wire
        finally:
            second.close()
    finally:
        first.close()
        srv.close()


@pytest.mark.parametrize("budget", [0, "invalid"])
def test_no_background_requests_with_zero_or_invalid_budget(tmp_path, budget):
    import time
    session.write_settings({**_cfg(), "cache_keepalive_budget_ratio": budget, "reasoning_effort": "none"})
    agent = runtime.Agent(session.create(tmp_path, interactive=True))
    agent.load_config()
    agent.items = [agent.provider.user([{"type": "input_text", "text": "test"}])]
    agent.meta.update(last_context_tokens=30000, last_cache_warm_at=time.time())
    assert keepalive.is_supported(agent)
    with keepalive.InFlightKeepAlive(agent) as worker:
        assert worker._thread is None
    assert not keepalive.IdleKeepAlive(agent).eligible()
