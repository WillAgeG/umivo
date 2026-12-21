"""Small synthetic fixtures. No network except the loopback UI and fake Responses API."""
import base64
from io import BytesIO
import json
import wave

import av
import pytest
from PIL import Image
from fakes import FakeResponses, say, make_session
from umivo import session
from umivo.runtime import agent, media, providers
import test_web_e2e_more as browser

page = browser.page
ASTRA = "gpt-6.3-astra"


def wav():
    buf = BytesIO()
    with wave.open(buf, "wb") as w:
        w.setparams((1, 2, 16000, 0, "NONE", "NONE"))
        w.writeframes(b"\0\0" * 16000)
    return buf.getvalue()


def mp4():
    buf = BytesIO()
    with av.open(buf, mode="w", format="mp4") as c:
        v = c.add_stream("mpeg4", rate=4)
        v.codec_context.width = v.codec_context.height = 64
        for color in ("red", "red", "blue", "blue"):
            for packet in v.encode(av.VideoFrame.from_image(Image.new("RGB", (64, 64), color))):
                c.mux(packet)
        for packet in v.encode():
            c.mux(packet)
    return buf.getvalue()


def read(key, **overrides):
    return dict(dict(type="video_read_call", execution="client", status="completed", call_id="read",
                     video_id=key, start_seconds=0, end_seconds=1, compression=0.05, modalities=["frames", "audio"],
                     frames={"fps": 2, "size": {"width": 32, "height": 32}}), **overrides)


def test_scoped_video_and_interruption(tmp_path):
    key = "a"*32 + ".mp4"
    folder = tmp_path / ".state/media"
    folder.mkdir(parents=True)
    (folder/key).write_bytes(mp4())
    items = [providers.Responses().user([media.attachment(tmp_path, key)])]
    frames = media.result(tmp_path, items, read(key))["output"]["frames"]
    assert [f["timestamp_seconds"] for f in frames] == [0, .5]
    for f, channel in zip(frames, (0, 2)):
        im = Image.open(BytesIO(base64.b64decode(f["image_url"].split(",")[1])))
        assert im.size == (32, 32) and im.getpixel((1, 1))[channel] > 200
    assert isinstance(media.result(tmp_path, [], read(key))["output"], str)
    assert isinstance(media.result(tmp_path, items, read(key, start_seconds=-1))["output"], str)
    assert isinstance(media.result(tmp_path, items, read(key, frames={"fps": 100000}))["output"], str)
    with pytest.raises(ValueError):
        media.attachment(tmp_path, "../secret.mp4")
    items.append(read(key))
    assert providers.Responses().pair_calls(items, "stopped") == 1
    assert items[-1]["type"] == "video_read_call_output" and items[-1]["output"] == "stopped"
    assert providers.Responses().pair_calls(items, "stopped") == 0
    assert "video_id" not in json.dumps(media.without_recordings(items))


def test_audio_roundtrip_and_model_change(tmp_path):
    srv = FakeResponses([[say("sound")]])
    try:
        h = make_session(tmp_path, srv.url, model=ASTRA, provider=providers.RESPONSES)
        a = agent.Agent(h)
        a.start()
        folder = h / ".state/media"
        folder.mkdir(parents=True, exist_ok=True)
        key = "b"*32 + ".wav"
        (folder/key).write_bytes(wav())
        part = media.attachment(h, key)
        assert base64.b64decode(part["audio_url"].split(",")[1]) == wav()
        a.credentials = lambda force_refresh=False: ("token", "api_key")
        assert a.submit("listen", [part]) == ("replied", "sound")
        assert all(t["type"] == "function" for t in srv.requests[0]["tools"])
        assert "input_audio" in json.dumps(srv.requests[0]["input"])
        a.cfg["model"] = "minimax-m4"
        assert "input_audio" not in json.dumps(a.provider.body(a, False))
        assert "input_audio" in json.dumps(a.items)
        (folder/key).write_bytes(b"not audio")
        with pytest.raises(ValueError):
            media.attachment(h, key)
    finally:
        srv.close()


@pytest.mark.parametrize("desktop", [True, False])
def test_recording_from_composer(tmp_path, isolated_home, page, desktop):
    session.write_settings(dict(model=ASTRA, provider=providers.RESPONSES, file_edit=True))
    def metadata(body):
        key, = media.video_ids(body["input"])
        return [dict(type="video_metadata_call", video_id=key, execution="client", call_id="metadata", status="completed")]

    def frames(body):
        key, = media.video_ids(body["input"])
        return [read(key)]

    srv = FakeResponses([metadata, frames, [say("clip analyzed")]])
    stub = "window.umivoDesktop={platform:'darwin',pathFor:f=>'/private/'+f.name}" if desktop else None
    httpd, hub = browser.serve(tmp_path, srv.url, page, before=stub)
    try:
        files = [f"new File([Uint8Array.from(atob('{base64.b64encode(raw).decode()}'),c=>c.charCodeAt(0))],'{name}')"
                 for name, raw in (("clip.mp4", mp4()), ("sound.wav", wav()))]
        page.eval("attach([" + ",".join(files) + "]); setInput('describe'); send()")
        page.wait_for(browser.IDLE + " && document.body.innerText.includes('clip analyzed')")
        assert len(srv.requests) == 3
        first, second, last = srv.requests
        assert first["tools"][-1] == {"type": "video_read", "execution": "client"}
        assert first["tools"] == last["tools"] and len(first["tools"]) <= 6
        assert "input_audio" in json.dumps(first) and "/private/clip" not in json.dumps(first)
        meta, = [i for i in second["input"] if i.get("type") == "video_metadata_call_output"]
        assert meta["output"]["duration_seconds"] == 1 and not meta["output"]["has_audio"]
        out, = [i for i in last["input"] if i.get("type") == "video_read_call_output"]
        assert len(out["output"]["frames"]) == 2 and "audio" not in out["output"]
        assert next(i for i in last["input"] if i.get("type") == "video_read_call")["compression"] == .05
        c = hub.controller(page.eval("view.session"))
        branch = session.fork(c.dir)
        key, = media.video_ids(first["input"])
        assert media.source(branch, key).read_bytes() == media.source(c.dir, key).read_bytes()
        assert not page.exceptions
    finally:
        browser.stop(httpd, srv)


def test_video_timestamp_crop_and_cancel(tmp_path):
    key = "c"*32 + ".mp4"
    folder = tmp_path / ".state/media"
    folder.mkdir(parents=True)
    (folder/key).write_bytes(mp4())
    items = [providers.Responses().user([media.attachment(tmp_path, key)])]
    call = read(key, frames=dict(fps=4, crop=dict(x=0, y=0, width=32, height=16)), start_seconds=.5,
                end_seconds=.75)
    frame, = media.result(tmp_path, items, call)["output"]["frames"]
    assert frame["timestamp_seconds"] == .5
    assert Image.open(BytesIO(base64.b64decode(frame["image_url"].split(",")[1]))).size == (32, 16)

    def cancel():
        raise agent.Cancelled()

    with pytest.raises(agent.Cancelled):
        media.result(tmp_path, items, call, cancel)


def test_audio_video_data_omitted_from_estimates(tmp_path):
    t = [{"type": "input_audio", "audio_url": "data:audio/wav;base64," + "A" * 128000}]
    assert agent.text_size(t)[0] < 100
    from umivo.runtime import compaction
    assert compaction.estimate(t) < 1000


def test_native_tool_removed_after_history_edit(tmp_path):
    h = make_session(tmp_path, "http://127.0.0.1:1", model=ASTRA, provider=providers.RESPONSES)
    a = agent.Agent(h)
    a.start()
    a.items = [a.provider.user([{"type": "input_text", "text": "hello"}])]
    before = a.provider.body(a, False)
    a.items.append(read("x"))
    a.items.append(dict(type="video_read_call_output", output="no file", call_id="read"))
    assert a.provider.body(a, False) == before
    assert all(t["type"] == "function" for t in before["tools"])


@pytest.mark.parametrize("other_provider,other_model", [
    (providers.CHAT, "minimax-m4"),
    (providers.ANTHROPIC, "claude-opus-5-5"),
])
def test_switch_api_roundtrip_preserves_audio_and_video_while_hiding_on_wire(tmp_path, other_provider, other_model):
    a = agent.Agent(make_session(tmp_path, "http://127.0.0.1:1", provider=providers.RESPONSES, model=ASTRA))
    a.start()
    try:
        a.items = [a.provider.user([
            {"type": "input_text", "text": "Hello"},
            {"type": "input_audio", "audio_url": media._url("audio/wav", wav())},
            {"type": "input_video_reference", "video_id": "c" * 32 + ".mp4", "execution": "client"},
        ])]
        a.save_transcript()
        a.switch_api(other_model, other_provider)
        wire = a.provider.body(a) if other_provider == providers.CHAT else a.provider.params(a)
        wire_json = json.dumps(wire)
        assert "input_audio" not in wire_json and "input_video_reference" not in wire_json
        assert "[recording omitted for this model]" in wire_json
        # Transcript retains recordings across the switch so returning to Astra restores them intact.
        a.switch_api(ASTRA, providers.RESPONSES)
        items_json = json.dumps(a.items)
        assert "input_audio" in items_json and "input_video_reference" in items_json
        assert "c" * 32 + ".mp4" in media.video_ids(a.items)
    finally:
        a.close()


def test_audio_resampler_flushes_tail_and_preserves_short_clips(tmp_path):
    full = tmp_path / "one_sec_48k.wav"
    with wave.open(str(full), "wb") as w:
        w.setparams((1, 2, 48000, 0, "NONE", "NONE"))
        w.writeframes(bytes(96000))
    with media._open(full) as c:
        sound = media._audio(c, c.streams.audio[0], 0, 1)
    assert sound is not None
    with wave.open(BytesIO(base64.b64decode(sound["audio_url"].split(",")[1]))) as w:
        assert w.getnframes() == 16000

    short = tmp_path / "short_48k.wav"
    with wave.open(str(short), "wb") as w:
        w.setparams((1, 2, 48000, 0, "NONE", "NONE"))
        w.writeframes(b"\x80\x01" * 600)
    with media._open(short) as c:
        short_sound = media._audio(c, c.streams.audio[0], 0, 0.0125)
    assert short_sound is not None
    with wave.open(BytesIO(base64.b64decode(short_sound["audio_url"].split(",")[1]))) as w:
        assert w.getnframes() == 200
