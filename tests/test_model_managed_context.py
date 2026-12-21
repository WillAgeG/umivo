"""Model-facing defaults, measured at the provider boundary without a paid request."""
import json

import pytest

from fakes import FakeResponses, load_runtime, make_session, say
from test_progress_updates import fake
from umivo.runtime import compaction, progress, providers


@pytest.mark.parametrize("provider,cached", [
    (providers.RESPONSES, 900), (providers.CHAT, 800), (providers.ANTHROPIC, 850),
])
def test_code_meter_reaches_next_request_without_strategy_reminders(tmp_path, provider, cached):
    srv = fake(provider, [None] * 6 + ["Done."])
    try:
        h = make_session(tmp_path, srv.url, provider=provider, context_window=128000,
                         file_edit=True)
        a = load_runtime(h).Agent(h)
        a.start()
        a.credentials = lambda force_refresh=False: ("test-key", "api_key")
        assert a.submit("check") == ("replied", "Done.")
        assert len(srv.requests) == 7
        first, second = [json.dumps(req) for req in srv.requests[:2]]
        assert "[harness] turn" not in first
        assert second.count("[harness] turn 1") == 1
        assert "context 1,000 / 128,000 tokens" in second
        assert f"cached {cached}" in second
        assert "total in 1,000" in second and " out " in second
        assert "$0.00" in second and "$0.00 |" not in second and "min elapsed" in second
        last = json.dumps(srv.requests[-1])
        assert "[harness] turn 6" in last and f"cached {cached * 6:,}" in last
        assert "Same command and output" not in last and progress.REMINDER not in last
        assert a.meta["compaction_usage"]["tokens"] == a.meta["last_context_tokens"]
    finally:
        srv.close()


def test_expired_cache_does_not_change_default_history(tmp_path):
    h = make_session(tmp_path, "http://127.0.0.1:1", context_window=128000)
    a = load_runtime(h).Agent(h)
    a.start()
    a.items = [a.provider.user("history")]
    for i in range(10):
        a.items.append(a.provider.tool_result(str(i), "result " * 2000))
    a.meta["last_cache_warm_at"] = 1
    original = json.dumps(a.items)
    assert not compaction.settings(a.cfg)["enabled"]
    assert not a.cfg["observation_masking"]
    assert not a.compact_context()
    assert not a.mask_old_observations()
    assert json.dumps(a.items) == original


def test_small_window_does_not_trigger_fallback_on_first_token():
    cfg = {"context_window": 8192}
    assert compaction.threshold(cfg, compaction.settings(cfg)) == 8192


def test_small_window_fallback_keeps_last_request_and_archives_history(tmp_path):
    srv = FakeResponses([[say("Summary.")], [say("Done.")]])
    try:
        h = make_session(tmp_path, srv.url, context_window=8192)
        a = load_runtime(h).Agent(h)
        a.start()
        a.credentials = lambda force_refresh=False: ("test-key", "api_key")
        a.items = [a.provider.user(str(i) + " history" * 800) for i in range(10)]
        a.items.append(a.provider.user("latest request"))
        a.save_transcript()
        original = list(a.items)
        assert compaction.context_tokens(a) > 8192
        assert a.compact_context()
        assert compaction.context_tokens(a) <= a.cfg["context_window"]
        assert a.run_turn(interactive=True) == ("replied", "Done.")
        assert len(srv.requests) == 2
        assert "latest request" in json.dumps(srv.requests[-1])
        archive, = a.out_dir.glob("compaction-*.json")
        assert json.loads(archive.read_text())["items"] == original
    finally:
        srv.close()
