"""The Anthropic prompt-cache TTL control in connection settings."""
from __future__ import annotations

import json

import pytest

from umivo import session, ui
from test_web_model_settings import choose, loaded, open_models, save
from test_web_workbench import start
import test_web_e2e as e2e
import test_workbench as wb

client = wb.client
chrome_page = e2e.chrome_page
CACHE_TTL = '[data-section=models] select[aria-label="Prompt cache TTL"]'


@pytest.fixture(autouse=True)
def offline_models(monkeypatch):
    monkeypatch.setattr(ui, "_fetch_models", lambda cfg: ["claude-opus-5-5"])


def test_cache_ttl_round_trip_and_protocol_switch_clears_it(client, chrome_page):
    session.save_setting("provider", "anthropic")
    session.save_setting("model", "claude-opus-5-5")
    start(chrome_page, client, wb.create(client))
    open_models(chrome_page)
    assert not chrome_page.eval(f"document.querySelector({json.dumps(CACHE_TTL)}).closest('.card').hidden")

    choose(chrome_page, "Prompt cache TTL", "1h")
    save(chrome_page)
    loaded(chrome_page)
    assert session.read_settings()["cache_ttl"] == "1h"
    assert session.new_config(client.hub.cwd, interactive=True)["cache_ttl"] == "1h"
    assert chrome_page.eval(f"document.querySelector({json.dumps(CACHE_TTL)}).value") == "1h"

    choose(chrome_page, "Prompt cache TTL", "")
    save(chrome_page)
    loaded(chrome_page)
    assert "cache_ttl" not in session.read_settings()

    choose(chrome_page, "Prompt cache TTL", "1h")
    choose(chrome_page, "Protocol", "openai-responses")
    assert chrome_page.eval(f"document.querySelector({json.dumps(CACHE_TTL)}).closest('.card').hidden")
    save(chrome_page)
    loaded(chrome_page)
    assert "cache_ttl" not in session.read_settings() and not chrome_page.exceptions


def test_typing_aborts_a_running_ping_once(client, chrome_page):
    sid = wb.create(client)
    start(chrome_page, client, sid)
    assert chrome_page.eval("""(() => {
      const previous = window.fetch;
      const sent = [];
      window.fetch = (url, opts) => {
        if (String(url).endsWith('/keepalive')) {
          sent.push(JSON.parse(opts.body));
          return Promise.resolve(new Response('{}'));
        }
        return previous(url, opts);
      };
      try {
        keepAliveArmedSid = view.session;
        view.state.keepalive = {active: true, warming: true};
        for (const text of ['a', 'ab', 'abc']) {
          input.value = text;
          input.dispatchEvent(new Event('input', {bubbles:true}));
        }
        return sent;
      } finally {
        window.fetch = previous;
      }
    })()""") == [{"enabled": False, "reason": "typing"}]
    assert not chrome_page.exceptions
