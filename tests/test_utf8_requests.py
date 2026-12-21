"""Unicode prompts travel as UTF-8 instead of expanded ASCII escape sequences."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from fakes import FakeResponses, say
from umivo.runtime import providers, wsclient


def test_websocket_json_preserves_unicode_with_a_smaller_payload():
    payload = {"text": "你好🌏" * 1000}
    sent = []
    client = wsclient.WebSocket.__new__(wsclient.WebSocket)
    client._send = lambda opcode, data: sent.append((opcode, data))
    client.send_json(payload)
    opcode, data = sent[0]
    assert opcode == 1 and json.loads(data) == payload
    assert len(data) < len(json.dumps(payload).encode()) / 2


def test_http_json_preserves_unicode_with_a_smaller_payload():
    payload = {"input": [{"role": "user", "content": "你好🌏" * 1000}], "stream": False}
    server = FakeResponses([[say("ok")]])
    try:
        agent = SimpleNamespace(cfg={}, user_agent="umivo/test")
        response = providers._post(agent, server.url, {"Content-Type": "application/json"}, payload, None)
        assert response["status"] == "completed"
        assert server.requests == [payload]
        assert int(server.headers[0]["Content-Length"]) < len(json.dumps(payload).encode()) / 2
    finally:
        server.close()


@pytest.mark.parametrize("transport", ["http", "websocket"])
def test_surrogate_escaped_filenames_still_round_trip(transport):
    payload = {"text": "file-\udcff.txt"}
    if transport == "websocket":
        sent = []
        client = wsclient.WebSocket.__new__(wsclient.WebSocket)
        client._send = lambda opcode, data: sent.append(data)
        client.send_json(payload)
        assert json.loads(sent[0]) == payload
    else:
        server = FakeResponses([[say("ok")]])
        try:
            agent = SimpleNamespace(cfg={}, user_agent="umivo/test")
            providers._post(agent, server.url, {"Content-Type": "application/json"}, payload, None)
            assert server.requests == [payload]
        finally:
            server.close()
