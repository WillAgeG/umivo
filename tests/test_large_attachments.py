"""Large screenshots go to the scripted model as bounded copies, not the originals."""
from __future__ import annotations

import base64
import random
from io import BytesIO

import pytest
from PIL import Image

from fakes import FakeResponses, say
from umivo import attachments, inputs, session
from repl_driver import Driver
import test_web_e2e_more as web

page = web.page


@pytest.fixture()
def screenshot(tmp_path):
    path = tmp_path / 'shot.png'
    data = random.Random(42).randbytes(1800 * 900 * 3)
    Image.frombytes('RGB', (1800, 900), data).save(path, compress_level=0)
    assert 4_000_000 < path.stat().st_size < 20_000_000
    return path


def sent_image(model):
    part = model.requests[0]['input'][-1]['content'][-1]
    assert part['type'] == 'input_image' and part['image_url'].startswith('data:image/jpeg;base64,')
    data = base64.b64decode(part['image_url'].split(',')[1])
    assert 0 < len(data) <= 4_000_000
    with Image.open(BytesIO(data)) as image:
        image.load()
        w, h = image.size
    assert 0 < w <= 1800 and abs(w - 2 * h) <= 1
    if len(data) > 500_000:
        assert (w, h) == (1800, 900)
    return data


@pytest.mark.parametrize('kind', ['named', 'clipboard', 'drop'])
def test_terminal_large_image(tmp_path, screenshot, monkeypatch, kind):
    original = screenshot.read_bytes()
    model = FakeResponses([[say('A screenshot.')]])
    try:
        session.save_setting('api_base', model.url)
        driver = Driver(session.create(tmp_path, interactive=True), tmp_path)
        try:
            if kind == 'clipboard':
                monkeypatch.setattr(inputs, 'clipboard_image', lambda: original)
                token = driver.app.paste_image()
                assert token
            elif kind == 'drop':
                token = driver.app.on_paste(str(screenshot))
                assert token.strip() == '[Image #1]'
            else:
                token = screenshot.name
            driver.turn('Review ' + token)
        finally:
            driver.quit()
        sent_image(model)
        assert screenshot.read_bytes() == original
    finally:
        model.close()


@pytest.mark.parametrize('switch', [False, True])
def test_browser_large_image(tmp_path, isolated_home, page, screenshot, switch):
    model = FakeResponses([[say('A screenshot.')]])
    httpd, _ = web.serve(tmp_path, model.url, page)
    try:
        root = page.call('DOM.getDocument')['root']['nodeId']
        node = page.call('DOM.querySelector', {'nodeId': root, 'selector': '#file'})['nodeId']
        page.call('DOM.setFileInputFiles', {'nodeId': node, 'files': [str(screenshot)]})
        page.wait_for('!pendingAttachments().length')
        assert page.eval('view.images.length') == 1
        page.wait_for("document.querySelector('.image-preview img')?.naturalWidth > 0")
        size = page.eval('view.images[0].size')
        assert '→' in page.eval("document.querySelector('.image-preview').title")
        if switch:
            session.save_setting('image_max_bytes', 500_000)
            page.eval('ensureSession()')
            page.wait_for('view.state?.image_max_bytes === 500000')
        page.eval('send()')
        page.wait_for("document.body.textContent.includes('A screenshot.')")
        sent = sent_image(model)
        if switch:
            assert len(sent) <= 500_000 < size
        else:
            assert len(sent) == size
        assert not page.exceptions
    finally:
        web.stop(httpd, model)


def test_fitting_bytes_are_untouched_and_smaller_gateway_budgets_keep_jpeg():
    out = BytesIO()
    image = Image.frombytes('RGB', (640, 320), random.Random(23).randbytes(640 * 320 * 3))
    image.save(out, 'JPEG', quality=98)
    original = out.getvalue()
    assert attachments.prepare(original, len(original)) is original
    copy = attachments.prepare(original, 50_000)
    assert len(copy) <= 50_000
    with Image.open(BytesIO(copy)) as small:
        assert small.format == 'JPEG' and abs(small.width - 2 * small.height) <= 1


def test_large_corrupt_and_oversize_terminal_images_are_not_attached(tmp_path):
    path = tmp_path / 'bad.png'
    with path.open('wb') as stream:
        stream.write(b'\x89PNG\r\n\x1a\n')
        stream.truncate(20_000_001)
    found, notes = inputs.find_images(path.name, tmp_path)
    assert not found and 'could not read' in notes[0]
    with path.open('r+b') as stream:
        stream.truncate(20_000_000)
    found, notes = inputs.find_images(path.name, tmp_path)
    assert not found and 'could not read' in notes[0]


def test_large_image_errors_and_cancellation(tmp_path, isolated_home, page):
    model = FakeResponses([])
    httpd, _ = web.serve(tmp_path, model.url, page)
    try:
        page.eval("""setInput('Keep this draft');
            attach([new File([new Uint8Array(20000001)], 'huge.png', {type:'image/png'}),
                    new File([new Uint8Array(4000001)], 'broken.png', {type:'image/png'})])""")
        page.wait_for("$('thumbs').querySelectorAll('.bad').length === 2")
        assert 'Could not read' in page.eval("$('thumbs').textContent")
        page.eval('send()')
        assert not model.requests and page.eval('input.value') == 'Keep this draft'
        page.eval("""$('thumbs').querySelectorAll('.bad button').forEach(button => button.click());
            attach([new File([new Uint8Array(4000001)], 'removed.png', {type:'image/png'})]);
            $('thumbs').querySelector('.reading button').click()""")
        page.eval('imageWork')
        assert page.eval('!view.images.length && !attachmentReads.length')
        assert not page.exceptions
    finally:
        web.stop(httpd, model)


def test_multiple_named_images_are_not_truncated(tmp_path):
    for number in range(12):
        (tmp_path / f'{number}.png').write_bytes(web.PNG)
    found, notes = inputs.find_images(" ".join(f"{n}.png" for n in range(12)), tmp_path)
    assert [data for _, data in found] == [web.PNG] * 12
    assert not notes


def test_paste_many_images_and_original_above_20mb(tmp_path, isolated_home, page):
    path = tmp_path / "large.png"
    Image.new("RGB", (3200, 2200), "blue").save(path, compress_level=0)
    original_size = path.stat().st_size
    assert original_size > 20_000_000
    found, notes = inputs.find_images(path.name, tmp_path)
    assert not notes and len(found[0][1]) < 4_000_000
    assert path.stat().st_size == original_size
    model = FakeResponses([[say("Images received.")]])
    httpd, _ = web.serve(tmp_path, model.url, page)
    try:
        root = page.call("DOM.getDocument")["root"]["nodeId"]
        node = page.call("DOM.querySelector", {"nodeId": root, "selector": "#file"})["nodeId"]
        page.call("DOM.setFileInputFiles", {"nodeId": node, "files": [str(path)]})
        page.wait_for("!pendingAttachments().length")
        assert page.eval("view.images[0].originalSize") == original_size
        page.eval("""(() => {
            const dt = new DataTransfer();
            const png = Uint8Array.from(atob('DATA'), c => c.charCodeAt(0));
            for(let i=0;i<10;i++) dt.items.add(new File([png], i+'.png',{type:'image/png'}));
            input.dispatchEvent(new ClipboardEvent('paste',{clipboardData:dt,bubbles:true,cancelable:true}));
        })()""".replace('DATA', base64.b64encode(web.PNG).decode()))
        page.wait_for("!pendingAttachments().length")
        assert page.eval("view.images.length") == 11
        page.eval("setInput('Check all images');send()")
        page.wait_for("document.body.textContent.includes('Images received.')")
        parts = model.requests[0]["input"][-1]["content"]
        assert sum(part["type"] == "input_image" for part in parts) == 11
        assert not page.exceptions
    finally:
        web.stop(httpd, model)


@pytest.mark.parametrize("worker", [True, False])
def test_small_attachment_does_not_overtake_large_one(tmp_path, isolated_home, page, screenshot, worker):
    tiny = tmp_path / 'tiny.png'
    Image.new('RGB', (4, 4), 'red').save(tiny)
    model = FakeResponses([])
    httpd, _ = web.serve(tmp_path, model.url, page)
    try:
        if not worker:
            page.eval('window.Worker = undefined')
        root = page.call('DOM.getDocument')['root']['nodeId']
        node = page.call('DOM.querySelector', {'nodeId': root, 'selector': '#file'})['nodeId']
        page.call('DOM.setFileInputFiles', {'nodeId': node, 'files': [str(screenshot), str(tiny)]})
        page.wait_for('!pendingAttachments().length')
        assert page.eval('view.images.map(i => i.name)') == ['shot.png', 'tiny.png']
        assert base64.b64decode(page.eval('view.images[1].data')) == tiny.read_bytes()
        assert not page.exceptions
    finally:
        web.stop(httpd, model)


def test_stream_upload_is_bounded_and_cleans_up_incomplete_file(tmp_path):
    from types import SimpleNamespace
    from umivo import server

    class Stream(BytesIO):
        def read(self, n=-1):
            assert 0 < n <= 1024 * 1024
            return super().read(n)

    c = SimpleNamespace(agent=SimpleNamespace(cfg={}), cwd=tmp_path)
    payload = b"abc" * 800_000
    filename = {"name": "../report.bin"}
    with pytest.raises(server.ApiError, match="interrupted"):
        server._save_session_upload(c, filename, stream=Stream(payload), size=len(payload) + 1)
    assert not list((tmp_path / "uploads").iterdir())
    first = server._save_session_upload(c, filename, stream=Stream(payload), size=len(payload))
    second = server._save_session_upload(c, dict(filename, data="eA=="))
    assert first["name"] == "report.bin" and second["name"] == "report-2.bin"
    assert (tmp_path / "uploads/report.bin").read_bytes() == payload
    assert (tmp_path / "uploads/report-2.bin").read_bytes() == b"x"


def test_file_body_only_accepted_by_authorized_session_upload(tmp_path):
    from test_server import Client
    client = Client(tmp_path)
    try:
        session.set_trust(tmp_path, True)
        status, made = client.request("/api/sessions", {})
        assert status == 200
        root = "/api/sessions/" + made["id"]
        headers = {"Content-Type": "application/octet-stream", "X-Umivo-Filename": "report.txt"}
        assert client.request(root + "/upload", {}, headers, token=False)[0] == 403
        assert client.request(root + "/upload", {}, dict(headers, Origin="https://other.invalid"))[0] == 403
        assert client.request(root + "/message", {}, headers)[0] == 403
        assert not (tmp_path / "uploads").exists()
        assert client.request(root + "/upload", {}, headers)[0] == 200
        assert (tmp_path / "uploads/report.txt").read_bytes() == b"{}"
    finally:
        client.close()


def test_browser_image_bytes_across_400kb(tmp_path, isolated_home, page, screenshot):
    """Check the actual message, including the boundary between pass-through and re-encoding."""
    from PIL.PngImagePlugin import PngInfo

    model = FakeResponses([[say("Images received.")]])
    httpd, _ = web.serve(tmp_path, model.url, page)
    try:
        paths = []
        image = Image.new("RGB", (800, 450), "#384982")
        raw = BytesIO()
        image.save(raw, "PNG")
        for size in (399_999, 400_000, 400_001, 4_000_000, 4_000_001):
            path = tmp_path / f"{size}.png"
            info = PngInfo()
            info.add(b"teSt", bytes(size - len(raw.getvalue()) - 12))
            image.save(path, pnginfo=info)
            assert path.stat().st_size == size
            paths.append(path)
        paths.append(screenshot)
        root = page.call("DOM.getDocument")["root"]["nodeId"]
        node = page.call("DOM.querySelector", {"nodeId": root, "selector": "#file"})["nodeId"]
        page.call("DOM.setFileInputFiles", {"nodeId": node, "files": list(map(str, paths))})
        page.wait_for("!pendingAttachments().length")
        page.eval("send()")
        page.wait_for("document.body.textContent.includes('Images received.')")
        parts = model.requests[0]["input"][-1]["content"]
        sent = [base64.b64decode(p["image_url"].split(",")[1]) for p in parts if p["type"] == "input_image"]
        assert len(sent) == len(paths)
        for path, data in zip(paths, sent):
            if path.stat().st_size <= 400_000:
                assert data == path.read_bytes()
            else:
                assert 0 < len(data) <= 4_000_000 and len(data) < path.stat().st_size
                with Image.open(BytesIO(data)) as copy:
                    copy.load()
                    if path != screenshot:
                        assert copy.size == image.size and copy.convert("RGB").tobytes() == image.tobytes()
    finally:
        web.stop(httpd, model)


def test_4k_photo_and_larger_screenshots_keep_detail(tmp_path, isolated_home, page):
    from PIL import ImageChops, ImageStat

    # A repeatable textured fixture with gradients, including low contrast detail.
    photo = tmp_path / "4k.jpg"
    texture = Image.frombytes("L", (960, 540), random.Random(37).randbytes(960 * 540))
    light = Image.linear_gradient("L").resize((3840, 2160))
    detail = Image.blend(light, texture.resize(light.size, Image.Resampling.BICUBIC), 0.28)
    Image.merge("RGB", (light, detail, detail)).save(photo, quality=99, subsampling=0)
    assert photo.stat().st_size > 400_000
    cases = [(photo, (3840, 2160))]
    for size, expected in [((7680, 4320), (3840, 2160)), ((2304, 4096), (2160, 3840)),
                           ((4096, 2160), (4096, 2160)), ((5120, 2160), (3840, 1620))]:
        path = tmp_path / f"{size[0]}.png"
        pic = Image.new("RGBA", size, (0, 0, 0, 0))
        pic.paste("#414ef1", (0, 0, size[0] // 2, size[1]))
        pic.save(path)
        assert path.stat().st_size < 400_000  # the dimension check applies even to highly compressed files
        cases.append((path, expected))

    model = FakeResponses([[say("4K received.")]])
    httpd, _ = web.serve(tmp_path, model.url, page)
    try:
        root = page.call("DOM.getDocument")["root"]["nodeId"]
        node = page.call("DOM.querySelector", {"nodeId": root, "selector": "#file"})["nodeId"]
        page.call("DOM.setFileInputFiles", {"nodeId": node, "files": [str(p) for p, _ in cases]})
        page.wait_for("!pendingAttachments().length")
        page.eval("send()")
        page.wait_for("document.body.textContent.includes('4K received.')")
        parts = model.requests[0]["input"][-1]["content"]
        sent = [base64.b64decode(p["image_url"].split(",")[1]) for p in parts if p["type"] == "input_image"]
        assert len(sent) == len(cases)
        for (path, expected), web_copy in zip(cases, sent):
            original = path.read_bytes()
            terminal_copy = attachments.prepare_file(path, 4_000_000)
            for data in (web_copy, terminal_copy):
                with Image.open(BytesIO(data)) as copy:
                    assert copy.size == expected and len(data) <= 4_000_000
                    if path == photo:
                        assert len(data) < len(original)
                        with Image.open(path) as source:
                            rms = ImageStat.Stat(ImageChops.difference(copy, source)).rms
                            assert max(rms) < 5
                    else:
                        assert copy.getpixel((1, 1)) == (65, 78, 241, 255)
                        assert copy.getpixel((copy.width - 1, 1))[3] == 0
            assert path.read_bytes() == original
        assert not page.exceptions
    finally:
        web.stop(httpd, model)
