"""The sidebar keeps one quota ring while limits are loading or unavailable."""
import test_web_timeline as timeline

page = timeline.page


def hold_limits(page):
    page.eval("""
        window.realLimitsApi = api;
        window.limitRequest = new Promise((resolve, reject) => {
            window.limitResolve = resolve;
            window.limitReject = reject;
        });
        api = (path, body) => String(path).startsWith('/api/workbench/limits')
            ? limitRequest : realLimitsApi(path, body);
        window.umivoLimitsCache.clear();
        window.umivoCloud = true;
        drawService('Umivo', true, true);
        window.meter = document.querySelector('#service .quota-ring');
        window.labelX = document.querySelector('#service .name').getBoundingClientRect().x;
    """)
    assert page.eval("!!meter && $('service').ariaBusy === 'true' && !meter.classList.contains('low')")


def test_stale_quota_keeps_ring_and_shows_last_known_note(page):
    hold_limits(page)
    page.eval("""window.umivoLimitsCache.save([{id:'umivo',service:'Umivo',state:'ok',plan:'Plus',windows:[
        {minutes:10080,used_percent:40,resets_at:Date.now()/1000+2000},
        {minutes:300,used_percent:25,resets_at:Date.now()/1000+1000}]}]);
        drawService('Umivo');""")
    assert page.eval("$('service-card').textContent.includes('75%')")
    assert page.eval("document.querySelector('#service-card .quota-status').textContent.includes('Updating')")
    assert page.eval("$('service').children.length === 2 && !document.querySelector('#service-wrap .spinner')")
    assert page.eval("meter.isConnected && meter.style.getPropertyValue('--left') === '75'")
    assert page.eval("getComputedStyle(meter, '::after').animationName === 'none'")
    page.call("Emulation.setEmulatedMedia", {"features": [{"name": "prefers-reduced-motion", "value": "no-preference"}]})
    assert page.eval("getComputedStyle(meter, '::after').animationName === 'spin'")
    page.eval("limitReject(new Error('TLS timeout'))")
    page.wait_for("document.querySelector('#service-card .quota-status')?.textContent.includes('last known')")
    assert page.eval("$('service-card').textContent.includes('75%')")
    assert page.eval("meter.isConnected && getComputedStyle(meter, '::after').animationName === 'none'")
    assert page.eval("document.querySelector('#service .name').getBoundingClientRect().x === labelX")


def test_quota_first_load_refresh_and_low_balance(page):
    hold_limits(page)
    page.eval("""limitResolve({items:[{id:'umivo',service:'Umivo',state:'ok',
        windows:[{minutes:300,used_percent:95}]}]})""")
    page.wait_for("$('service').ariaBusy === 'false'")
    assert page.eval("meter.isConnected && meter.classList.contains('low') && meter.style.getPropertyValue('--left') === '5'")
    page.eval("""window.limitRequest = new Promise(resolve => { window.limitResolve = resolve; });
        drawService('', true, true);""")
    assert page.eval("$('service').ariaBusy === 'true' && meter.isConnected && meter.classList.contains('low')")
    assert page.eval("document.querySelector('#service .name').getBoundingClientRect().x === labelX")
    page.eval("""limitResolve({items:[{id:'umivo',service:'Umivo',state:'ok',
        windows:[{minutes:300,used_percent:0}]}]})""")
    page.wait_for("$('service').ariaBusy === 'false'")
    assert page.eval("meter.isConnected && !meter.classList.contains('low') && meter.style.getPropertyValue('--left') === '100'")
    assert page.eval("document.querySelector('#service .name').getBoundingClientRect().x === labelX")
