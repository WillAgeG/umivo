"""Real headless Chromium tests verifying Block 2 streaming & i18n performance fixes."""
from __future__ import annotations

import test_web_e2e as e2e
import test_workbench as wb
from test_web_workbench import start

client = wb.client
chrome_page = e2e.chrome_page


def test_streaming_tokens_avoid_tick_dom_churn_and_throttle_hidden_renders(client, chrome_page):
    sid = wb.create(client)
    start(chrome_page, client, sid)

    # The full first burst should reach the next frame, even on a fast model.
    assert chrome_page.eval("""(async () => {
      const n = document.createElement("div");
      log.append(n);
      const block = paced(n, raw => { n.textContent = raw; }, () => {});
      feed(block, "x".repeat(3000));
      await new Promise(requestAnimationFrame);
      const length = n.textContent.length;
      closePaced(block, true);
      n.remove();
      return length;
    })()""") == 3000

    # 2. Streaming 40 rapid SSE text deltas does NOT mutate .turn.live > summary > .took on every token
    mutations = chrome_page.eval("""(() => {
      setState({busy: true, model: 'minimax-m4', project: null, since: Date.now() / 1000});
      show({type: 'user', text: 'Build page', n: 0});
      show({type: 'model_call'});
      const summary = document.querySelector('.turn.live > summary');
      let count = 0;
      const mo = new MutationObserver((recs) => { count += recs.length; });
      mo.observe(summary, { childList: true, subtree: true, characterData: true });
      for (let i = 0; i < 40; i++) show({type: 'text', delta: 'word' + i + ' '});
      // Drain sync mutations
      count += mo.takeRecords().length;
      mo.disconnect();
      return count;
    })()""")
    assert mutations == 0, f"Expected 0 summary mutations across 40 streamed text tokens, got {mutations}"

    # 3. Hidden tab coalesces rapid feed() deltas instead of running O(N^2) renderMarkdown per delta,
    #    then flushes on the throttled timer AND immediately on block_end (preserving #603).
    hidden_stats = chrome_page.eval("""(() => {
      show({type: 'block_end'});
      closeBlocks(true);
      let renders = 0;
      const origRender = renderMarkdown;
      renderMarkdown = function(node, text) { renders += 1; return origRender(node, text); };
      Object.defineProperty(document, 'hidden', { configurable: true, get: () => true });
      try {
        show({type: 'model_call'});
        for (let i = 0; i < 25; i++) show({type: 'text', delta: 'chunk-' + i + ' '});
        const rendersBeforeEnd = renders;
        show({type: 'block_end'});
        const hasLast = log.textContent.includes('chunk-24');
        return { rendersBeforeEnd, rendersAfterEnd: renders, hasLast };
      } finally {
        delete document.hidden;
        renderMarkdown = origRender;
      }
    })()""")
    assert hidden_stats["rendersBeforeEnd"] == 0, f"Hidden deltas must coalesce instead of rendering synchronously: {hidden_stats}"
    assert hidden_stats["rendersAfterEnd"] == 1 and hidden_stats["hasLast"] is True

    # 4. Russian i18n (now rAF-batched) still translates dynamic toasts cleanly
    chrome_page.eval("umivoLanguage('ru'); toast('Saved');")
    chrome_page.wait_for("[...document.querySelectorAll('.toast')].some(t => t.textContent.includes('Сохранено'))")
    assert not chrome_page.exceptions, chrome_page.exceptions


def test_incremental_markdown_preserves_prefix_and_corrects_rewritten_tail(client, chrome_page):
    start(chrome_page, client, wb.create(client))
    assert chrome_page.eval(r"""(() => {
      const n=document.createElement('div');
      log.append(n);
      let text="## Heading\n\nSome text\n\n```js\nconst a = 1;\n```\n\nLine 1\n\nLine 2\n\n";
      renderMarkdown(n,text);
      const first=n.firstElementChild;
      for (const part of ["More"," **rich**\n\n","## Next\n\n","Tail\n\n","Last"]) {
        text+=part;
        renderMarkdown(n,text);
        const expected=document.createElement("div");
        expected.innerHTML=markdown(text);
        if (first!==n.firstElementChild) throw new Error("lost stable heading");
        if (!n.isEqualNode(expected)) throw new Error(n.innerHTML.slice(-190)+" VS "+expected.innerHTML.slice(-190));
      }
      renderMarkdown(n,"replacement");
      return n.innerHTML===markdown("replacement");
    })()""")
