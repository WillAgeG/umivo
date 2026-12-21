"""The post_turn hook hears of every turn's end, also a stopped or failed one, in the terminal and the browser."""
from __future__ import annotations

import io
import json
import sys

import pytest
from rich.console import Console

from fakes import FakeResponses, call, say
from repl_driver import wait_until
from umivo import server, session, ui
from umivo.runtime.agent import Cancelled, SessionBusy

KEYS = {"event", "session", "cwd", "status", "elapsed_s"}
EARLY_EXITS = [
    (Cancelled(), "interrupted"),
    (KeyboardInterrupt(), "interrupted"),
    (SessionBusy("taken by another window"), "error"),
    (RuntimeError("the provider broke"), "error"),
]
NAMES = [type(exc).__name__ for exc, _ in EARLY_EXITS]


def record_post_turn(tmp_path):
    log_file = tmp_path / "post_turn.log"
    script = tmp_path / "post_turn.py"
    script.write_text(f"import sys\nopen({str(log_file)!r}, 'a').write(sys.stdin.read())\n")
    session.save_setting("hooks", {"post_turn": [f"{sys.executable} {script}"]})
    return lambda: [json.loads(line) for line in log_file.read_text().splitlines()] if log_file.exists() else []


def terminal(tmp_path, url):
    session.save_setting("api_base", url)
    session.set_trust(tmp_path, True)
    return ui.Interactive(session.create(tmp_path, interactive=True), tmp_path,
                          console=Console(file=io.StringIO(), width=120, force_terminal=False))


def browser(tmp_path, url):
    session.save_setting("api_base", url)
    session.set_trust(tmp_path, True)
    return server.Hub(tmp_path).controller(session.create(tmp_path, interactive=True).name)


def raising(exc):
    def submit(*args, **kwargs):
        raise exc
    return submit


@pytest.mark.parametrize("exc,status", EARLY_EXITS, ids=NAMES)
def test_the_terminal_tells_post_turn_of_a_turn_that_ended_early(tmp_path, exc, status):
    records = record_post_turn(tmp_path)
    srv = FakeResponses([])
    try:
        app = terminal(tmp_path, srv.url)
        app.agent.submit = raising(exc)
        assert app.send("hello") is False
    finally:
        srv.close()
    [record] = records()
    assert set(record) == KEYS
    assert record["event"] == "post_turn" and record["status"] == status
    assert record["session"] == app.dir.name and record["cwd"] == str(app.cwd)
    assert isinstance(record["elapsed_s"], float) and record["elapsed_s"] == round(record["elapsed_s"], 1)


def test_the_terminal_tells_post_turn_of_a_finished_turn_once(tmp_path):
    records = record_post_turn(tmp_path)
    srv = FakeResponses([[say("hi")]])
    try:
        app = terminal(tmp_path, srv.url)
        assert app.send("hello") is True
    finally:
        srv.close()
    [record] = records()
    assert set(record) == KEYS and record["status"] == "replied" and record["session"] == app.dir.name


@pytest.mark.parametrize("exc,status", EARLY_EXITS, ids=NAMES)
def test_the_browser_tells_post_turn_of_a_turn_that_ended_early(tmp_path, exc, status):
    records = record_post_turn(tmp_path)
    srv = FakeResponses([])
    try:
        c = browser(tmp_path, srv.url)
        seen = []
        c.listeners.append(seen.append)
        c.agent.submit = raising(exc)
        assert c.send("hello") == "started"
        c.worker.join(20)
    finally:
        srv.close()
    [record] = records()
    assert set(record) == KEYS
    assert record["event"] == "post_turn" and record["status"] == status
    assert record["session"] == c.dir.name and record["cwd"] == str(c.cwd)
    assert isinstance(record["elapsed_s"], float) and record["elapsed_s"] == round(record["elapsed_s"], 1)
    assert [e["status"] for e in seen if e["type"] == "turn_end"] == [status]
    assert seen[-1]["type"] == "idle"


def test_the_browser_tells_post_turn_of_a_finished_turn_once(tmp_path):
    records = record_post_turn(tmp_path)
    srv = FakeResponses([[say("hi")]])
    try:
        c = browser(tmp_path, srv.url)
        assert c.send("hello") == "started"
        c.worker.join(20)
    finally:
        srv.close()
    [record] = records()
    assert set(record) == KEYS and record["status"] == "replied" and record["session"] == c.dir.name


def asked_in(request):
    """What the person said in a request to the model, oldest first."""
    return [i["content"][0]["text"].rsplit("\n", 1)[-1] for i in request["input"] if i.get("role") == "user"]


def follow_up_during_slow_hook(tmp_path, first_replies, end_early):
    """end_early(c) starts a browser turn that ends early; "follow up" is sent while its slow post_turn hook runs, then
    a separate question. Returns the hook statuses and the requests the model got."""
    records = record_post_turn(tmp_path)
    slow = {"command": "exec sleep 2", "timeout_s": 1}
    session.save_setting("hooks", {"post_turn": session.load_settings()["hooks"]["post_turn"] + [slow]})
    srv = FakeResponses(first_replies + [[say("about the follow up")], [say("about the separate question")]])
    try:
        c = browser(tmp_path, srv.url)
        seen = []
        c.listeners.append(seen.append)
        end_early(c)
        ended = c.worker
        wait_until(records, what="the post_turn hook to start")
        assert [e["type"] for e in seen if e["type"] in ("turn_end", "idle")] == ["turn_end", "idle"]
        # a queued steer could otherwise slip into the next unrelated request
        assert c.send("follow up") == "started"
        c.worker.join(20)
        ended.join(20)
        session.save_setting("hooks", {})
        assert c.send("separate question") == "started"
        c.worker.join(20)
    finally:
        srv.close()
    return [r["status"] for r in records()], srv.requests


def test_a_message_sent_while_a_slow_hook_hears_of_a_stop_is_a_turn_of_its_own(tmp_path):
    def stop(c):
        c.send("start")
        wait_until(lambda: c._turn_tools, what="the command to start")
        c.interrupt()

    statuses, requests = follow_up_during_slow_hook(tmp_path, [[call("bash", 1, command="sleep 10")]], stop)
    assert statuses == ["interrupted", "replied"]                 # the hook was off for the separate question
    assert [asked_in(r)[-1] for r in requests] == ["start", "follow up", "separate question"]
    assert asked_in(requests[-1]).count("follow up") == 1


@pytest.mark.parametrize("exc", [SessionBusy("taken by another window"), RuntimeError("the provider broke")],
                         ids=["SessionBusy", "RuntimeError"])
def test_a_message_sent_while_a_slow_hook_hears_of_a_failure_is_a_turn_of_its_own(tmp_path, exc):
    def fail(c):
        submit = c.agent.submit

        def fails_once(*args, **kwargs):
            c.agent.submit = submit
            raise exc

        c.agent.submit = fails_once
        c.send("start")

    statuses, requests = follow_up_during_slow_hook(tmp_path, [], fail)
    assert statuses == ["error", "replied"]                       # the hook was off for the separate question
    assert [asked_in(r)[-1] for r in requests] == ["follow up", "separate question"]
    assert asked_in(requests[-1]).count("follow up") == 1
