"""The Usage page in Settings: shows plan quota limits only (no API-price spend charts or token analytics)."""
from __future__ import annotations

import test_web_e2e as e2e
import test_workbench as wb
from test_web_workbench import start

chrome_page = e2e.chrome_page
client = wb.client


def test_usage_page_shows_only_plan_limits_without_cost_or_token_analytics(client, chrome_page):
    sid = wb.create(client)
    start(chrome_page, client, sid)
    chrome_page.set_viewport(1280, 900)
    chrome_page.eval("""(() => {
      const now = Date.now() / 1000;
      const limits = [{
        id: 'umivo', name: 'Umivo', service: 'Umivo', state: 'ok', plan: 'Plus',
        source: 'Umivo', manage: 'https://umivo.pro/account/',
        windows: [
          { id: '5h', minutes: 300, used_percent: 4, resets_at: now + 9000 },
          { id: '7d', minutes: 10080, used_percent: 41, resets_at: now + 500000 },
          { id: '30d', minutes: 43200, used_percent: 20, resets_at: now + 1800000 },
        ],
      }];
      const real = window.fetch;
      window.fetch = (path, options) => String(path).startsWith('/api/workbench/limits')
        ? Promise.resolve(new Response(JSON.stringify({ items: limits })))
        : real(path, options);
    })()""")
    chrome_page.eval("void openSettings('usage')")
    chrome_page.wait_for("document.querySelectorAll('dialog.settings .usage-limit').length === 3")
    rows = chrome_page.eval("[...document.querySelectorAll('.usage-limit')].map(r => "
                            "[r.querySelector('.ring').style.getPropertyValue('--left'), "
                            "r.querySelector('.left').textContent.includes('96') || r.querySelector('.left').textContent.includes('59') || r.querySelector('.left').textContent.includes('80')])")
    assert [row[0] for row in rows] == ["96", "59", "80"]
    assert all(row[1] for row in rows)
    assert not chrome_page.eval("Boolean(document.querySelector('.usage-overview, .usage-chart, .usage-models'))")
    assert not chrome_page.exceptions
