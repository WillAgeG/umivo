"""Opt-in offline benchmark. Run pytest -s tests/bench_ui_scale.py in an isolated test home."""

import json
import threading
import time
from statistics import median

import test_web_e2e as e2e
from umivo import session, server


chrome_page = e2e.chrome_page


def seed(d, n):
    events = []
    for i in range(n):
        at = 1732500000 + 120 * i
        code = "    price = sum(row['value'] for row in rows)  # расчёт\n" * (
            25 if n >= 100 else 1
        )
        text = (
            f"## Проверка {i}\n\n"
            + "Проверил поставщиков и остатки на складе. Учитываю все доступные цены. "
            * 6
        )
        text += f"\n\n```python\ndef total_{i}(rows):\n{code}    return price\n```"
        events.extend(
            [
                dict(ts=at, kind="user", text=f"Проверь файл {i}"),
                dict(ts=at + 1, kind="assistant", text=text),
                dict(ts=at + 2, kind="turn_end", status="done"),
            ]
        )
    (d / "log").mkdir(exist_ok=True)
    (d / "log/journal.jsonl").write_text(
        "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in events),
        encoding="utf8",
    )
    (d / "messages.json").write_text(
        json.dumps(
            [
                dict(time=1732500000 + 120 * i, items=i * 2, text=f"Проверь файл {i}")
                for i in range(n)
            ]
        )
    )


def test_scale(chrome_page, tmp_path, isolated_home):
    def bench(title, fn):
        vals = []
        for _ in range(4):
            a = time.perf_counter()
            fn()
            vals.append(round((time.perf_counter() - a) * 1000, 2))
        print(title, vals, "warm", median(vals[1:]), flush=True)

    session.set_trust(tmp_path, True)
    session.save_setting("api_base", "http://127.0.0.1:9")
    httpd, hub = server.make_server(tmp_path, 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    p = chrome_page
    try:
        ds = []
        for n in (10, 100, 300):
            d = session.create(tmp_path, interactive=True, web=True)
            seed(d, n)
            ds.append(d)
        p.navigate(server.address(httpd, hub))
        p.wait_for("Boolean(view.overview?.version)")
        p.eval("window.ms=()=>performance.now();true")
        for idx in (0, 1, 2) * 3:
            res = p.eval(
                """(async()=>{let t=ms();await openSession('%s');await new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)));return [ms()-t,log.querySelectorAll('*').length,log.querySelectorAll(':scope > .you').length]})()"""
                % ds[idx].name
            )
            assert res[2] == (10, 100, 300)[idx]
            print("open", idx, res, flush=True)
        print(
            "markdown",
            p.eval(
                """(()=>{let n=document.createElement('div');log.append(n);let s='',times=[];for(let i=0;i<60;i++){s+=("## File "+i+"\\n\\n"+"hello world ".repeat(50)+"\\n\\n```python\\nprint(1)\\n```\\n\\n");let t=ms();renderMarkdown(n,s);times.push(ms()-t)}n.remove();return [s.length,times.reduce((a,b)=>a+b),times.slice(-10)]})()"""
            ),
            flush=True,
        )
        print(
            "attachment",
            p.eval("""(async()=>{
            let canvas=document.createElement('canvas');canvas.width=3840;canvas.height=2160;
            let ctx=canvas.getContext("2d");ctx.fillStyle="#19212f";ctx.fillRect(0,0,3840,2160);ctx.font="17px monospace";
            for(let y=22;y<2160;y+=23) for(let x=10;x<3800;x+=390) {
                ctx.fillStyle="hsl("+((x+y)%360)+",70%,75%)";ctx.fillText("const product_"+x+" = "+y+" * price;",x,y)}
            const b=await new Promise(r=>canvas.toBlob(r,"image/png"));
            let a=[b.size];for(const count of [1,1,1,3,3,3]){let t=ms();let out=await Promise.all(Array.from({length:count},()=>readImage(b,{name:'shot.png'},imageBudget(count))));
            a.push([count,ms()-t,out[0].size]);out.forEach(r=>URL.revokeObjectURL(r.url))}return a})()"""),
            flush=True,
        )
        info = json.loads((ds[0] / "session.json").read_text())
        for j in range(3, 10000):
            d = session.sessions_dir() / ("perftest" + str(j))
            d.mkdir()
            info.update(id=d.name, title=f"Поставки {j}")
            (d / "session.json").write_text(json.dumps(info))
            seed(d, 50)
        if hasattr(hub, "catalog"):
            start = time.monotonic()
            hub.overview(tmp_path)
            with hub.catalog.index._building:
                print(
                    "indexed",
                    len(hub.catalog.index._versions),
                    round(time.monotonic() - start, 2),
                    flush=True,
                )
        bench("overview", lambda: hub.overview(tmp_path))
        assert len(session.all_sessions()) == 10000
        bench("miss", lambda: hub.search("missing12345"))
        bench("hit", lambda: hub.search("поставщиков"))
        print(
            "ui search",
            p.eval(
                """(async()=>{let t=ms();search(true);find.value="missing12345";view.found=null;find.dispatchEvent(new Event("input"));while(!view.found&&ms()-t<20000)await new Promise(r=>setTimeout(r,10));return [ms()-t,view.found?.q]})()"""
            ),
            flush=True,
        )
        assert p.eval("view.found?.q") == "missing12345"
        assert len(hub.search("поставщиков")) == 40
        assert not hub.search("missing12345")
        assert not p.exceptions
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_return_to_older_reply(chrome_page, tmp_path, isolated_home):
    session.set_trust(tmp_path, True)
    session.save_setting("api_base", "http://127.0.0.1:9")
    httpd, hub = server.make_server(tmp_path, 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        long = session.create(tmp_path, interactive=True, web=True)
        other = session.create(tmp_path, interactive=True, web=True)
        seed(long, 100)
        seed(other, 10)
        chrome_page.navigate(server.address(httpd, hub))
        chrome_page.wait_for("Boolean(view.overview?.version)")
        positions = chrome_page.eval(
            """(async () => {
            const frame = () => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
            const target = () => log.querySelectorAll(":scope > .you")[10];
            const top = () => target().getBoundingClientRect().top - log.getBoundingClientRect().top;
            await openSession('%s');
            await frame();
            log.scrollTop += top() + 90;
            const requested = top();
            await frame();
            await frame();
            const before = top();
            await openSession('%s');
            await frame();
            await openSession('%s');
            await frame(); await frame();
            return [requested, before, top()];
        })()"""
            % (long.name, other.name, long.name)
        )
        assert max(positions) - min(positions) < 3
        assert not chrome_page.exceptions
    finally:
        httpd.shutdown()
        httpd.server_close()
