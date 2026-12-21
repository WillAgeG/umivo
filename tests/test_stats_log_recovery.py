"""Usage reporting keeps valid records when external log files contain malformed entries or disappear."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from umivo import stats


def test_codex_usage_keeps_the_last_valid_total(tmp_path):
    bad = [None, [], True, 42, "diagnostic", {"type": "event_msg", "payload": []},
           {"type": "event_msg", "payload": {"type": "token_count", "info": []}},
           {"type": "event_msg", "payload": {"type": "token_count", "info": {"total_token_usage": []}}},
           {"type": "event_msg", "payload": {"type": "token_count", "info": {
               "total_token_usage": {"input_tokens": "invalid"}}}}]
    valid = [{"type": "turn_context", "payload": {"model": "test-model"}},
             {"type": "event_msg", "payload": {"type": "token_count", "info": {"total_token_usage": {
                 "input_tokens": 10, "cached_input_tokens": 2, "output_tokens": 3}}}}]
    (tmp_path / "rollout-one.jsonl").write_text("\n".join(json.dumps(item) for item in bad + valid + bad))
    by = {}
    stats.codex(0, by, tmp_path)
    total = by["Codex|test-model"]
    assert (total.calls, total.input, total.cached, total.output) == (1, 10, 2, 3)


def test_claude_usage_skips_malformed_messages_and_usage_objects(tmp_path):
    folder = tmp_path / "project"
    folder.mkdir()
    bad = [None, [], True, 42, "diagnostic", {"type": "assistant", "message": []},
           {"type": "assistant", "message": {"usage": []}},
           {"type": "assistant", "message": {"usage": {"input_tokens": "invalid"}}}]
    valid = {"type": "assistant", "requestId": "request", "message": {"id": "message", "model": "test-model",
             "usage": {"input_tokens": 10, "cache_read_input_tokens": 2, "output_tokens": 3}}}
    (folder / "session.jsonl").write_text("\n".join(json.dumps(item) for item in bad + [valid] + bad))
    by = {}
    stats.claude_code(0, by, tmp_path)
    total = by["Claude Code|test-model"]
    assert (total.calls, total.input, total.cached, total.output) == (1, 12, 2, 3)


@pytest.mark.parametrize("reader", [stats.codex, stats.claude_code])
def test_a_log_removed_during_discovery_does_not_abort_usage_reporting(tmp_path, monkeypatch, reader):
    missing = tmp_path / "removed.jsonl"
    original = Path.glob
    monkeypatch.setattr(Path, "glob", lambda path, pattern: iter([missing]) if path == tmp_path
                        else original(path, pattern))
    by = {}
    reader(0, by, tmp_path)
    assert by == {}
