"""Getting set up and scripting: settings that cannot be read, credentials (none, saved keys), headless sessions."""
from __future__ import annotations

import io
import json
import os
import stat
import sys

import pytest

from fakes import FakeResponses, call, meta, say
from repl_driver import Driver, wait_until
from umivo import cli, session
from umivo.runtime import auth, providers


# ---- settings ------------------------------------------------------------------------------------------------------ #
def test_settings_that_are_not_valid_json_stop_the_command_line_and_are_never_written_over(isolated_home, capsys):
    isolated_home.mkdir(parents=True)
    broken = '{"model": "gpt-6-astra", "gateway": {"api_base": "http://127.0.0.1:4000/v1"},\n "theme": "dark",}\n'
    (isolated_home / "config.json").write_text(broken)

    assert cli.main(["sessions"]) == 2
    err = capsys.readouterr().err
    assert "config.json is not valid JSON (line 2, column " in err and "Fix it" in err
    with pytest.raises(session.SettingsError):
        session.save_setting("theme", "light")          # e.g. /theme in a session that was already open
    assert (isolated_home / "config.json").read_text() == broken
    assert session.load_settings() == {}


def test_settings_must_be_a_json_object(isolated_home, capsys):
    isolated_home.mkdir(parents=True)
    (isolated_home / "config.json").write_text('["model"]\n')
    assert cli.main(["status"]) == 2
    assert "must hold a JSON object" in capsys.readouterr().err


def test_model_options_must_be_an_object_of_objects(isolated_home, capsys):
    isolated_home.mkdir(parents=True)
    (isolated_home / "config.json").write_text('{"model_options": "none"}\n')
    assert cli.main(["status"]) == 2
    assert "model_options must be a JSON object" in capsys.readouterr().err

    (isolated_home / "config.json").write_text('{"model_options": {"gpt-6-astra": "high"}}\n')
    assert cli.main(["status"]) == 2
    assert "model_options['gpt-6-astra'] must be a JSON object" in capsys.readouterr().err


def test_a_setting_is_saved_next_to_the_others(isolated_home):
    session.save_setting("model", "gpt-6-astra")
    session.save_setting("theme", "light")
    assert json.loads((isolated_home / "config.json").read_text()) == {"model": "gpt-6-astra", "theme": "light"}
    names = sorted(p.name for p in isolated_home.iterdir())
    assert "config.json" in names and not any(n.endswith(".tmp") for n in names)   # no temporary file is left


# ---- credentials --------------------------------------------------------------------------------------------------- #
def test_print_mode_without_credentials_says_how_to_get_them_and_sends_nothing(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.chdir(tmp_path)
    assert cli.main(["-p", "say hi"]) == 2
    err = capsys.readouterr().err
    assert "umivo login " in err and "umivo login openai" in err and "umivo login anthropic" in err
    assert cli.main(["--provider", "anthropic", "-p", "say hi"]) == 2
    assert "umivo login anthropic" in capsys.readouterr().err
    assert not list(session.sessions_dir().iterdir())                         # no session is left behind


def test_a_gateway_or_a_local_server_needs_no_credentials():
    assert session.credentials_problem({"provider": "openai-responses", "api_base": "http://127.0.0.1:4000/v1"}) is None
    assert session.credentials_problem({"provider": "openai-chat", "api_base": "http://127.0.0.1:11434/v1"}) is None
    assert session.credentials_problem({"provider": "openai-responses", "auth": "none"}) is None
    assert "umivo login" in session.credentials_problem({"provider": "openai-responses"})


def test_a_saved_api_key_signs_requests_and_is_never_printed(tmp_path, monkeypatch, capsys, isolated_home):
    monkeypatch.setattr(sys, "stdin", io.StringIO("sk-saved-key\n"))
    assert cli.main(["login", "openai"]) == 0
    if os.name != "nt":
        assert stat.S_IMODE((isolated_home / "auth.json").stat().st_mode) == 0o600
    assert providers.api_key("OPENAI_API_KEY") == "sk-saved-key"
    assert session.credentials_problem({"provider": "openai-responses"}) is None
    assert cli.main(["status"]) == 0
    out = capsys.readouterr()
    assert "API key OPENAI_API_KEY: saved" in out.out and "sk-saved-key" not in out.out + out.err

    srv = FakeResponses([[say("hi")]])
    try:
        session.save_setting("api_base", srv.url)
        session.save_setting("api_key_env", "OPENAI_API_KEY")       # named: another address is not sent it otherwise
        monkeypatch.chdir(tmp_path)
        assert cli.main(["-p", "say hi"]) == 0
        assert srv.headers[0]["Authorization"] == "Bearer sk-saved-key"
        monkeypatch.setenv("OPENAI_API_KEY", "sk-from-env")                   # the environment comes first
        assert cli.main(["-p", "say hi"]) == 0
        assert srv.headers[1]["Authorization"] == "Bearer sk-from-env"
    finally:
        srv.close()

    assert cli.main(["logout", "openai"]) == 0 and "Removed" in capsys.readouterr().out
    assert auth.Store().api_keys() == {}


def test_the_only_credential_decides_the_provider_of_new_sessions(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    session.save_setting("model", "gpt-6-astra")                              # set for the provider before it
    monkeypatch.setattr(sys, "stdin", io.StringIO("sk-ant-saved\n"))
    assert cli.main(["login", "anthropic"]) == 0
    assert "New sessions use Anthropic" in capsys.readouterr().out
    settings = session.load_settings()
    assert settings["provider"] == "anthropic" and "model" not in settings
    assert settings["connections"]["current"]["config"]["model"] == "gpt-6-astra"
    cfg = json.loads((session.create(tmp_path, interactive=True) / "config.json").read_text())
    assert cfg["provider"] == "anthropic" and cfg["model"] == "claude-opus-5-5"

    monkeypatch.setattr(sys, "stdin", io.StringIO("sk-openai\n"))             # a second one changes nothing by itself
    assert cli.main(["login", "openai"]) == 0
    assert session.load_settings()["provider"] == "anthropic" and "--default" in capsys.readouterr().out
    monkeypatch.setattr(sys, "stdin", io.StringIO("sk-openai\n"))
    assert cli.main(["login", "openai", "--default"]) == 0
    assert session.load_settings()["provider"] == "openai-responses"


def test_a_key_for_another_service_is_saved_under_the_name_config_json_uses(monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO("gw-key\n"))
    assert cli.main(["login", "--key-env", "GATEWAY_API_KEY"]) == 0
    assert providers.api_key("GATEWAY_API_KEY") == "gw-key"
    assert '"api_key_env": "GATEWAY_API_KEY"' in capsys.readouterr().out
    assert cli.main(["logout", "--key-env", "GATEWAY_API_KEY"]) == 0 and providers.api_key("GATEWAY_API_KEY") is None


def test_a_message_without_credentials_is_kept_in_the_input_and_nothing_is_sent(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    auth.Store().set_api_key("OPENAI_API_KEY", "sk-about-to-go")              # so the session starts at the input
    d = session.create(tmp_path, interactive=True)
    drv = Driver(d, tmp_path)
    auth.Store().set_api_key("OPENAI_API_KEY", None)
    drv.send("hello there\r")
    wait_until(lambda: drv.app.asking == "Set up Umivo", what="the ways to sign in")
    drv.send("\x1b")                                                          # not now
    wait_until(lambda: drv.app.prompt.app.is_running and drv.app.prompt.buffer.text == "hello there",
               what="the message back in the input")
    assert not drv.app.busy and drv.app.prefill == "" and drv.app.turns_started == 0
    assert "Nothing to sign requests with yet: /login brings the choices back." in drv.out
    drv.send("\x15")                                                          # ctrl+u: clear the input, then leave
    drv.quit()


# ---- what the first message carries -------------------------------------------------------------------------------- #
def test_the_persons_own_instructions_come_before_the_projects(tmp_path, isolated_home):
    (tmp_path / "AGENTS.md").write_text("project rules")
    plain = session.context_block(tmp_path)
    assert "user_instructions" not in plain and "<skills>" not in plain       # nothing there, nothing added
    isolated_home.mkdir(parents=True, exist_ok=True)
    (isolated_home / "AGENTS.md").write_text("always answer in French\n")
    block = session.context_block(tmp_path)
    mine = isolated_home / "AGENTS.md"
    assert f'<user_instructions path="{mine}">\nalways answer in French\n</user_instructions>' in block
    assert block.index("always answer in French") < block.index("project rules")
    assert "always answer in French" in session.context_block(tmp_path, project=False)   # theirs, whatever the folder


def test_skills_are_named_with_their_description_and_the_projects_only_in_a_trusted_folder(
        tmp_path, isolated_home, capsys, monkeypatch):
    mine = isolated_home / "skills" / "release"
    mine.mkdir(parents=True)
    (mine / "SKILL.md").write_text("---\nname: release\ndescription: >\n  Cut a release:\n  tag, build, publish.\n"
                                   "---\n# Steps\n")
    theirs = tmp_path / ".agents" / "skills" / "db-migrations"
    theirs.mkdir(parents=True)
    (theirs / "SKILL.md").write_text('---\ndescription: "Write and test a schema migration"\n---\nbody\n')
    (tmp_path / ".agents" / "skills" / "not-a-skill").mkdir()

    found = session.skills(tmp_path)
    assert [(s["name"], s["description"]) for s in found] == [
        ("release", "Cut a release: tag, build, publish."), ("db-migrations", "Write and test a schema migration")]
    block = session.context_block(tmp_path)
    assert f"- release: Cut a release: tag, build, publish. ({mine / 'SKILL.md'})" in block
    assert f"- db-migrations: Write and test a schema migration ({theirs / 'SKILL.md'})" in block
    assert "# Steps" not in block                                             # the model reads a skill when it wants it
    untrusted = session.context_block(tmp_path, project=False)
    assert "release" in untrusted and "db-migrations" not in untrusted

    monkeypatch.chdir(tmp_path)
    assert cli.main(["skills"]) == 0
    out = capsys.readouterr().out
    assert "release" in out and "db-migrations" not in out                    # undecided folder: project skills omitted
    session.set_trust(tmp_path, True)
    assert cli.main(["skills"]) == 0
    out = capsys.readouterr().out
    assert "release" in out and "db-migrations" in out and str(theirs / "SKILL.md") in out


# ---- headless ------------------------------------------------------------------------------------------------------ #
def test_print_mode_expands_slash_commands_that_are_messages(tmp_path, monkeypatch):
    (auth.home() / "commands").mkdir(parents=True)
    (auth.home() / "commands" / "fix-issue.md").write_text("Fix issue $ARGUMENTS, with a test.")
    work = tmp_path / "work"
    (work / ".umivo" / "commands").mkdir(parents=True)
    (work / ".umivo" / "commands" / "theirs.md").write_text("The project's own way.")
    srv = FakeResponses([[say("one")], [say("two")], [say("three")], [say("four")]])
    try:
        session.save_setting("api_base", srv.url)
        monkeypatch.chdir(work)
        assert cli.main(["-p", "/fix-issue 42"]) == 0                     # a new session's task
        assert cli.main(["-c", "-p", "/review"]) == 0                     # a message to an earlier session
        assert cli.main(["-c", "-p", "/theirs"]) == 0                     # undecided folder: its commands stay out
        assert cli.main(["-c", "-p", "/fix-issue"]) == 0                  # without arguments
    finally:
        srv.close()
    users = [i["content"][0]["text"] for i in srv.requests[3]["input"] if i.get("role") == "user"]
    # Wire split (#627): users[0] is the fixed <context> block, users[1] is the expanded first task.
    assert users[0].startswith("<context>\n") and users[0].endswith("\n</context>")
    assert users[1] == "Fix issue 42, with a test.\n" and "/fix-issue" not in users[1]
    assert "Do not change any file." in users[2] and not users[2].startswith("/review")
    assert users[3] == "/theirs"
    assert users[4].startswith("Fix issue ")


def test_print_mode_uses_a_trusted_projects_commands(tmp_path, monkeypatch):
    (tmp_path / ".umivo" / "commands").mkdir(parents=True)
    (tmp_path / ".umivo" / "commands" / "theirs.md").write_text("The project's own way.")
    session.set_trust(tmp_path, True)
    srv = FakeResponses([[say("done")]])
    try:
        session.save_setting("api_base", srv.url)
        monkeypatch.chdir(tmp_path)
        assert cli.main(["-p", "/theirs now"]) == 0
    finally:
        srv.close()
    users = [i["content"][0]["text"] for i in srv.requests[0]["input"] if i.get("role") == "user"]
    assert users[0].startswith("<context>\n") and users[1] == "The project's own way.\n\nnow\n"


def test_print_mode_continues_the_last_session_of_the_directory(tmp_path, monkeypatch, capsys):
    srv = FakeResponses([[say("first done")], [say("The second answer.")]])
    try:
        session.save_setting("api_base", srv.url)
        monkeypatch.chdir(tmp_path)
        assert cli.main(["-p", "first task"]) == 0
        assert cli.main(["-c", "--model", "other-model", "-p", "and now this"]) == 0
    finally:
        srv.close()
    assert capsys.readouterr().out == "first done\nThe second answer.\n"
    users = [i["content"][0]["text"] for i in srv.requests[1]["input"] if i.get("role") == "user"]
    assert users[0].startswith("<context>\n") and users[1] == "first task\n" and users[2] == "and now this"
    assert srv.requests[1]["model"] == "other-model"
    found = session.for_cwd(tmp_path, interactive_only=False)
    assert len(found) == 1 and found[0]["meta"]["status"] == "idle"

    assert cli.main(["--resume", "no-such-session", "-p", "x"]) == 2


@pytest.mark.parametrize("previous_calls", [1, 2, 3])
def test_print_mode_resume_gets_a_full_max_turns_budget(tmp_path, monkeypatch, capsys, previous_calls):
    script = [[call("bash", k, command="true")] for k in range(1, previous_calls)]
    script += [[say("first done")], [call("bash", previous_calls, command="true")], [say("second done")]]
    srv = FakeResponses(script)
    try:
        session.save_setting("api_base", srv.url)
        monkeypatch.chdir(tmp_path)
        assert cli.main(["-p", "first task", "--json"]) == 0
        first = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
        d = session.find(first[0]["id"])
        assert d is not None and meta(d)["turn"] == previous_calls
        config_path = d / "config.json"
        config = json.loads(config_path.read_text())
        config["max_turns"] = 2
        config_path.write_text(json.dumps(config))

        monkeypatch.setattr(sys, "stdin", io.StringIO("second task\n"))
        assert cli.main(["--resume", d.name, "-p", "-", "--json"]) == 0
        second = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    finally:
        srv.close()
    assert first[-1]["status"] == "done"
    assert second[0]["id"] == first[0]["id"] and second[0]["resumed"] is True
    assert second[-1]["status"] == "replied" and second[-1]["summary"] == "second done"
    assert second[-1]["usage"]["model_calls"] == previous_calls + 2
    assert meta(d)["turn"] == len(srv.requests) == previous_calls + 2
    assert meta(d)["status"] == "idle"
    users = [i["content"][0]["text"] for i in srv.requests[previous_calls]["input"] if i.get("role") == "user"]
    assert len(users) == 3 and users[0].startswith("<context>\n") and users[1] == "first task\n" and users[2] == "second task"
    assert any(i.get("role") == "assistant" and i["content"][0]["text"] == "first done"
               for i in srv.requests[previous_calls]["input"])


def test_print_mode_reads_the_task_from_standard_input(tmp_path, monkeypatch, capsys):
    srv = FakeResponses([[say("read it")]])
    try:
        session.save_setting("api_base", srv.url)
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(sys, "stdin", io.StringIO("explain this failure:\nTraceback ...\n"))
        assert cli.main(["-p", "-"]) == 0
        monkeypatch.setattr(sys, "stdin", io.StringIO(""))
        assert cli.main(["-p", "-"]) == 2
    finally:
        srv.close()
    users = [i["content"][0]["text"] for i in srv.requests[0]["input"] if i.get("role") == "user"]
    assert users[0].startswith("<context>\n") and users[1] == "explain this failure:\nTraceback ...\n"
    assert len(srv.requests) == 1


def test_the_json_stream_opens_with_the_session_and_closes_with_the_result(tmp_path, monkeypatch, capsys):
    srv = FakeResponses([[call("bash", 1, command="echo hi")], [say("said hi")], [say("Again.")]])
    try:
        session.save_setting("api_base", srv.url)
        monkeypatch.chdir(tmp_path)
        assert cli.main(["-p", "say hi", "--json"]) == 0
        first = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
        assert cli.main(["-c", "-p", "again", "--json"]) == 0
        second = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    finally:
        srv.close()
    assert first[0]["type"] == "session" and first[0]["schema"] == 1 and first[0]["resumed"] is False
    assert [e["type"] for e in first if e["type"] in ("tool_start", "tool_end")] == ["tool_start", "tool_end"]
    assert first[-1]["type"] == "result" and first[-1]["status"] == "done" and first[-1]["summary"] == "said hi"
    assert second[0]["id"] == first[0]["id"] and second[0]["resumed"] is True
    assert second[-1]["status"] == "replied" and second[-1]["summary"] == "Again."


def test_signing_in_over_ssh_says_how_the_browser_gets_back_and_opens_none(monkeypatch, capsys):
    # The sign-in ends at 127.0.0.1 on the machine Umivo runs on; a browser on another computer cannot reach it.
    from umivo.runtime import auth
    seen = {}

    def fake_login(store, **kw):
        seen.update(kw)
        raise auth.AuthError("stopped by the test")
    monkeypatch.setattr(auth, "login", fake_login)
    monkeypatch.setenv("SSH_CONNECTION", "10.0.0.2 50000 10.0.0.3 22")
    assert cli.main(["login"]) == 1
    err = capsys.readouterr().err
    assert "ssh -L 1455:127.0.0.1:1455" in err
    opened = []
    seen["open_browser"]("https://example.invalid/") if seen["open_browser"] else opened.append(1)
    assert not opened                                    # nothing tries to open a browser on the remote machine
    monkeypatch.delenv("SSH_CONNECTION")
    monkeypatch.delenv("SSH_TTY", raising=False)
    assert cli.remote_sign_in() is None or "container" in cli.remote_sign_in()


@pytest.mark.parametrize("args", [["-p", "-"], ["--resume", "no-such-session", "-p", "hi"]])
def test_json_without_a_session_still_has_one_result(args, monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    assert cli.main([*args, "--json"]) == 2
    output = capsys.readouterr()
    assert output.err.strip()
    assert json.loads(output.out) == {"type": "result", "status": "error", "summary": output.err.strip()}


@pytest.mark.parametrize("as_json", [True, False])
def test_headless_busy_resume_is_a_startup_error(tmp_path, capsys, as_json):
    from umivo.runtime.agent import Agent
    session.save_setting("api_base", "http://127.0.0.1:1")
    d = session.create(tmp_path, interactive=True)
    with Agent(d)._session_lock():
        args = ["--resume", d.name, "-p", "must not be sent"]
        assert cli.main(args + (["--json"] if as_json else [])) == 2
        assert not (d / "transcript.json").exists()
        assert not (d / "snapshots.json").exists()
        assert not (d / "messages.json").exists()
    output = capsys.readouterr()
    assert "already running" in output.err and "Traceback" not in output.err
    if as_json:
        start, end = map(json.loads, output.out.splitlines())
        assert start["type"] == "session"
        assert end["type"] == "result" and end["status"] == "error"
        assert end["session"] == str(d) and "already running" in end["summary"]
    else:
        assert output.out == ""


def test_headless_interrupt_finishes_the_json_stream(tmp_path, monkeypatch, capsys):
    from umivo.runtime.agent import Agent
    srv = FakeResponses([[call("bash", 1, command="true")]])
    try:
        session.save_setting("api_base", srv.url)
        monkeypatch.chdir(tmp_path)
        observe = Agent.observe

        def interrupt(self, kind, **data):
            observe(self, kind, **data)
            if kind == "tool_start":
                raise KeyboardInterrupt

        monkeypatch.setattr(Agent, "observe", interrupt)
        assert cli.main(["-p", "run it", "--json"]) == 130
    finally:
        srv.close()
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [e["type"] for e in events][-2:] == ["tool_start", "result"]
    assert events[-1]["status"] == "interrupted" and events[-1]["summary"]
    assert events[-1]["session"] == events[0]["path"]
