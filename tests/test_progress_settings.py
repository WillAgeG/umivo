"""Interactive sessions default to progress updates unless told no; an open session changes after its turn."""
from __future__ import annotations

import json

import pytest

import test_server as api
from umivo import session

client = api.client


def create(client, tmp_path):
    session.set_trust(tmp_path, True)
    status, made = client.request("/api/sessions", {})
    assert status == 200
    return made["id"], client.hub.controller(made["id"])


def test_default_is_off_and_new_sessions_inherit_the_explicit_choice(client, tmp_path):
    assert client.request("/api/settings")[1]["values"]["progress_updates"] is None
    sid, first = create(client, tmp_path)
    assert first.state()["progress_updates"] is False and first.agent.prompt
    for value in (False, True, None):
        status, saved = client.request("/api/settings", {"key": "progress_updates", "value": value})
        assert status == 200 and saved["values"]["progress_updates"] is value
        _, controller = create(client, tmp_path)
        assert controller.state()["progress_updates"] is (value is True)
        assert controller.agent.prompt == first.agent.prompt
    assert client.request(f"/api/sessions/{sid}")[1]["state"]["progress_updates"] is False


def test_headless_and_older_sessions_stay_off(tmp_path):
    from umivo.runtime.agent import Agent

    d = session.create(tmp_path, interactive=False)
    assert "progress_updates" not in json.loads((d / "config.json").read_text())
    agent = Agent(d)
    agent.load_config()
    assert agent.cfg["progress_updates"] is False
    d = session.create(tmp_path, interactive=True)
    cfg = json.loads((d / "config.json").read_text())
    assert cfg["progress_updates"] is False
    del cfg["progress_updates"]
    (d / "config.json").write_text(json.dumps(cfg))
    agent = Agent(d)
    agent.load_config()
    assert agent.cfg["progress_updates"] is False


@pytest.mark.parametrize("value", [1, 0, "true", "false", {}, []])
def test_settings_reject_non_booleans(client, value):
    assert client.request("/api/settings", {"key": "progress_updates", "value": value})[0] == 400


def test_current_session_can_enable_disable_and_resume_without_rewriting_prompt_file(client, tmp_path):
    sid, c = create(client, tmp_path)
    prompt = (c.dir / "prompt.md").read_text()
    original = c.agent.prompt
    for value in (True, False):
        status, result = client.request(f"/api/sessions/{sid}/config", {"key": "progress_updates", "value": value})
        assert status == 200 and result["state"]["progress_updates"] is value
        assert c.agent.cfg["progress_updates"] is value and c.agent.prompt == original
        assert (c.dir / "prompt.md").read_text() == prompt
        assert session.read_settings()["progress_updates"] is value
        assert json.loads((c.dir / "config.json").read_text())["progress_updates"] is value
        c.agent.start()
        assert c.agent.cfg["progress_updates"] is value and c.agent.prompt == original
    assert client.request(f"/api/sessions/{sid}/config", {"key": "progress_updates", "value": 1})[0] == 409


def test_busy_session_defers_progress_setting_until_the_turn_ends(client, tmp_path):
    sid, c = create(client, tmp_path)
    original = c.agent.prompt
    with c.lock:
        c.busy = True
    status, result = client.request(f"/api/sessions/{sid}/config", {"key": "progress_updates", "value": True})
    assert status == 200 and result["state"]["pending"]["progress_updates"] is True
    assert c.agent.prompt == original and c.state()["progress_updates"] is False
    assert session.read_settings().get("progress_updates") is None
    with c.lock:
        c.busy = False
    assert c.apply_pending() is None
    assert c.state()["progress_updates"] is True
    assert c.agent.prompt == original and session.read_settings()["progress_updates"] is True


def test_automatic_title_call_does_not_inherit_progress_instructions(client, tmp_path):
    from fakes import FakeResponses, say, sent_instructions

    srv = FakeResponses([[say("The result.")], [say("A useful title")]])
    try:
        session.save_setting("api_base", srv.url)
        session.save_setting("progress_updates", True)
        _, c = create(client, tmp_path)
        assert c.agent.submit("check this") == ("replied", "The result.")
        assert session.auto_title(c.dir) == "A useful title"
        assert sent_instructions(srv.requests[0]) == c.agent.prompt
        assert "## Progress updates" not in c.agent.prompt
        assert srv.requests[1]["instructions"] == session.TITLE_PROMPT
    finally:
        srv.close()
