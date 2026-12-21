"""A server's progress and unrelated replies do not extend a request's deadline."""
from __future__ import annotations

import pytest

from umivo import mcp


@pytest.mark.parametrize("unrelated", [
    {"jsonrpc": "2.0", "method": "notifications/progress"},
    {"jsonrpc": "2.0", "id": 99, "result": {}},
    {"jsonrpc": "2.0", "id": "server-ping", "method": "ping"},
])
def test_notifications_and_other_messages_do_not_restart_the_request_timeout(monkeypatch, unrelated):
    now = [0.0]
    waits = []

    class Transport:
        def send(self, message):
            pass

        def receive(self, timeout):
            waits.append(timeout)
            now[0] += 0.6
            return unrelated if len(waits) < 3 else {"id": 1, "result": {"done": True}}

    monkeypatch.setattr(mcp.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(mcp, "Stdio", lambda spec: Transport())
    client = mcp.Client("progress", {"command": "fake"}, timeout=1.0)
    with pytest.raises(mcp.McpError, match="1 seconds"):
        client.request("tools/call")
    assert waits == pytest.approx([1.0, 0.4])


def test_reply_before_the_deadline_survives_progress_notifications(monkeypatch):
    now = [0.0]
    messages = iter([{"method": "notifications/progress"}, {"id": 1, "result": {"done": True}}])

    class Transport:
        def send(self, message):
            pass

        def receive(self, timeout):
            now[0] += 0.1
            return next(messages)

    monkeypatch.setattr(mcp.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(mcp, "Stdio", lambda spec: Transport())
    assert mcp.Client("progress", {"command": "fake"}, timeout=1.0).request("tools/call") == {"done": True}
