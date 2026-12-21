"""Exercise the paid replay transport without a real relay."""
import io
import json
from pathlib import Path

import pytest


def test_replay_recovers_empty_m4_response_and_keeps_both_receipts(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts" / "benchmark"))
    import cache_routes

    monkeypatch.setenv("BENCH_KEY", "fake")
    monkeypatch.setenv("BENCH_URL", "https://example.invalid/v1")
    attempts = []

    def open_request(request, timeout):
        attempts.append(json.loads(request.data))
        result = io.BytesIO(
            b'data: {"type":"response.failed","response":{"error":{"code":"empty_response"}}}\n\n'
            if len(attempts) == 1 else b'{"status":"completed","output":[]}'
        )
        result.headers = {"X-Oneapi-Request-Id": str(len(attempts))}
        return result

    monkeypatch.setattr(cache_routes.urllib.request, "urlopen", open_request)
    body = {"model": "minimax-m4", "stream": True, "input": []}
    stats = {}
    assert cache_routes.send(body, "test", stats=stats)["status"] == "completed"
    assert attempts == [body, {**body, "stream": False}]
    assert stats["request_ids"] == ["1", "2"]
    assert stats["retry"] == "json"
    attempts.clear()
    from umivo.runtime.providers import StreamFailure

    with pytest.raises(StreamFailure):
        cache_routes.send({**body, "model": "gpt-6.3-astra"}, "test", stats={})
    assert len(attempts) == 1
