"""Automatic titles wait for quiet time and never take the place of a foreground message."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

import test_web_e2e as e2e
from fakes import FakeResponses, say
from repl_driver import wait_until
from test_server import Client
from umivo import server as web, session

chrome_page = e2e.chrome_page


@pytest.fixture
def timers(monkeypatch):
    now = [0]
    timers = []

    class Timer:
        def __init__(self, delay, fn):
            self.delay = delay
            self.fire = fn
            self.cancelled = False

        def start(self):
            timers.append(self)

        def cancel(self):
            self.cancelled = True

    monkeypatch.setattr(session, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(session, "threading", SimpleNamespace(Timer=Timer, Lock=session.threading.Lock))
    monkeypatch.setattr(session, "auto_titles", lambda: True)
    return now, timers


def test_typing_extends_deadline_and_only_one_title_starts(timers):
    now, created = timers
    job = session.IdleTitle()
    called = []
    job.schedule(lambda: called.append(1))
    assert created[0].delay == 18
    now[0] = 15
    job.touch()
    now[0] = 18
    created[0].fire()
    assert created[1].delay == 15 and not called
    now[0] = 33
    created[1].fire()
    job.schedule(lambda: called.append(2))
    assert called == [1] and not job.pending and len(created) == 2


def test_cancelled_timer_cannot_win_race_or_override_setting(timers, monkeypatch):
    now, created = timers
    job = session.IdleTitle()
    job.schedule(lambda: pytest.fail("cancelled"))
    job.cancel()
    job.schedule(lambda: pytest.fail("disabled"))
    now[0] = 20
    created[0].fire()
    assert created[0].cancelled and job.pending
    monkeypatch.setattr(session, "auto_titles", lambda: False)
    created[1].fire()
    assert not job.pending


def test_browser_typing_and_followup_restart_title_delay(tmp_path, monkeypatch, chrome_page):
    monkeypatch.setattr(session, "auto_titles", lambda: True)
    monkeypatch.setattr(session, "TITLE_IDLE_SECONDS", 2)
    server = FakeResponses([[say("First answer")], [say("Next answer")], [say("Conversation title")]])
    client = Client(tmp_path)
    try:
        session.save_setting("api_base", server.url)
        session.set_trust(tmp_path, True)
        sid = client.request("/api/sessions", {})[1]["id"]
        ctrl = client.hub.controller(sid)
        chrome_page.navigate(web.address(client.httpd, client.hub) + "#" + sid)
        chrome_page.wait_for("Boolean(view.state)")
        url = f"/api/sessions/{sid}/message"
        client.request(url, {"text": "First"})
        chrome_page.wait_for("view.state?.title_pending")
        original = ctrl.idle_title._deadline
        chrome_page.eval("input.value='typing'; input.dispatchEvent(new Event('input')); true")
        wait_until(lambda: ctrl.idle_title._deadline > original, what="typing activity")
        client.request(url, {"text": "Next"})
        wait_until(lambda: len(server.requests) == 2 and not ctrl.busy, what="second answer")
        assert ctrl.idle_title.pending and ctrl.idle_title._deadline > original
        wait_until(lambda: session.info(ctrl.dir)["title"] == "Conversation title", what="title after idle")
        assert len(server.requests) == 3 and not chrome_page.exceptions
    finally:
        client.close()
        server.close()


def test_closing_controller_cancels_pending_title(tmp_path, monkeypatch):
    monkeypatch.setattr(session, "auto_titles", lambda: True)
    session.set_trust(tmp_path, True)
    session.save_setting("api_base", "http://127.0.0.1:9")
    hub = web.Hub(tmp_path)
    controller = hub.create(tmp_path)
    controller.idle_title.schedule(controller.name)
    assert controller.state()["title_pending"]
    assert not hub._controller_evictable(controller)
    controller.close()
    assert not controller.idle_title.pending
