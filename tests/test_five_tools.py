"""Compact browser schema, file images on each wire, and safety checks before reading."""
from __future__ import annotations

import base64
import json
from io import BytesIO

import pytest
from PIL import Image

from fake_providers import FakeAnthropic, FakeChat, text, tool_use
from fakes import FakeResponses, call, say
from test_browser_tool import _tiny_png
from test_progress_updates import agent
from umivo.runtime import agent as runtime, browser_tool, hashline


def test_browser_schema_retains_batch_types_and_all_five_tools():
    tools = runtime.tool_specs("tester", include_browser=True, include_image_gen=True,
                               include_web_search=True, include_file_edit=True)
    assert [t["name"] for t in tools] == ["bash", "generate_image", "browser", "web_search", "file_edit"]
    browser = tools[2]
    assert len(json.dumps(browser, separators=(",", ":"))) < 1900
    params = browser["parameters"]
    assert params["required"] == ["actions"] and not params["additionalProperties"]
    fields = params["properties"]
    assert sorted(fields) == ["actions", "full_page", "output_path", "screenshot"]
    assert fields["actions"]["minItems"] == 1 and fields["actions"]["maxItems"] == 32
    step = fields["actions"]["items"]
    assert step["required"] == ["action"] and not step["additionalProperties"]
    assert step["properties"]["action"]["enum"] == [a for a in browser_tool.SUPPORTED_ACTIONS if a != "batch"]
    assert {"url", "ref", "selector", "text", "value", "viewport", "width", "height", "output_path", "full_page"} <= step["properties"].keys()


def test_browser_normalize_arguments_unifies_single_batch_and_legacy_calls():
    single = {"actions": [{"action": "open", "url": "index.html", "output_path": None}], "screenshot": True, "output_path": "shot.png"}
    assert runtime.normalize_arguments("browser", single) is None
    assert single == {"action": "open", "url": "index.html", "screenshot": True, "output_path": "shot.png"}

    batch = {"actions": [{"action": "open", "url": "index.html"}, {"action": "click", "selector": "button"}]}
    assert runtime.normalize_arguments("browser", batch) is None
    assert batch["action"] == "batch" and len(batch["actions"]) == 2

    solo_snapshot = {"actions": [{"action": "snapshot"}]}
    assert runtime.normalize_arguments("browser", solo_snapshot) is None
    assert solo_snapshot == {"action": "snapshot"}

    legacy = {"action": "open", "url": "index.html"}
    assert runtime.normalize_arguments("browser", legacy) is None
    assert legacy == {"action": "open", "url": "index.html"}

    with_trailing_close = {"actions": [{"action": "open", "url": "index.html"}, {"action": "close"}]}
    assert runtime.normalize_arguments("browser", with_trailing_close) is None
    assert with_trailing_close["action"] == "batch"

    bad_close_pos = {"actions": [{"action": "close"}, {"action": "open", "url": "index.html"}]}
    assert "last action" in (runtime.normalize_arguments("browser", bad_close_pos) or "")

    with_snapshot_mix = {"actions": [{"action": "open", "url": "index.html"}, {"action": "snapshot"}]}
    assert runtime.normalize_arguments("browser", with_snapshot_mix) is None
    assert with_snapshot_mix["action"] == "batch"

    nested_batch = {"actions": [{"action": "batch"}]}
    assert "invalid action" in (runtime.normalize_arguments("browser", nested_batch) or "")

    empty = {"actions": []}
    assert "1–32" in (runtime.normalize_arguments("browser", empty) or "")


@pytest.mark.parametrize("provider", ["openai-responses", "openai-chat", "anthropic"])
def test_image_follows_all_tool_results_and_is_named(tmp_path, provider):
    args = [dict(action="read", path=p, description="View file") for p in ("chart.png", "data.txt")]
    srv = {
        "openai-responses": lambda: FakeResponses([[call("file_edit", i, **a) for i,a in enumerate(args,1)], [say("OK")]]),
        "openai-chat": lambda: FakeChat([{"tool_calls": [("file_edit", a) for a in args]}, {"content": "OK"}]),
        "anthropic": lambda: FakeAnthropic([[tool_use("file_edit", i, **a) for i,a in enumerate(args,1)], [text("OK")]]),
    }[provider]()
    try:
        a = agent(tmp_path, srv, provider, file_edit=True)
        original = _tiny_png()
        (tmp_path / "work/chart.png").write_bytes(original)
        (tmp_path / "work/data.txt").write_text("endmark")
        assert "Local images are available through file_edit read." in a.prompt
        assert a.submit("inspect") == ("replied", "OK")
        assert len(srv.requests) == 2 and a.meta["images"] == 1
        req = srv.requests[1]
        history = json.dumps(req.get("input") or req["messages"])
        payload = base64.b64encode(original).decode()
        assert history.count(payload) == 1
        assert history.index("endmark") < history.index("File image: chart.png") < history.index(payload)
        assert payload not in (a.h / "log/journal.jsonl").read_text()
        assert req["tools"] == srv.requests[0]["tools"]
    finally:
        srv.close()


@pytest.mark.parametrize("mode", ["invalid", "truncated", "blocked", "disallowed", "outside"])
def test_bad_or_forbidden_image_does_not_enter_history(tmp_path, mode):
    srv = FakeResponses([[call("file_edit", 1, action="read", path="test.png")], [say("Done")]])
    try:
        cfg = {"sandbox": {"mode": "workspace", "denied_read_paths": ["test.png"]}} if mode == "blocked" else {}
        a = agent(tmp_path, srv, file_edit=True, **cfg)
        path = tmp_path / "work/test.png"
        if mode == "outside":
            (tmp_path / "secret.png").write_bytes(_tiny_png())
            path.symlink_to(tmp_path / "secret.png")
            with pytest.raises(hashline.HashlineError):
                hashline.execute(a.cfg, {"action":"read", "path":"test.png"}, allow_images=True, confine_to_workdir=True)
            return
        if mode == "disallowed":
            a.approval_hook = lambda data: {"approved": False}
        path.write_bytes({"invalid": b"<html>not an image", "truncated": _tiny_png()[:26]}.get(mode, _tiny_png()))
        assert a.submit("inspect") == ("replied", "Done")
        history = json.dumps(srv.requests[1]["input"])
        assert "file_edit:" in history and "data:image/" not in history
        assert not a.meta.get("images")
    finally:
        srv.close()


@pytest.mark.parametrize("fmt,ext", [("JPEG","jpg"),("PNG","png"),("GIF","gif"),("WEBP","webp")])
def test_local_formats_and_bounded_transport(tmp_path, fmt, ext):
    path = tmp_path / ("image." + ext)
    Image.new("RGB", (4320, 1080), (8, 22, 38)).save(path, fmt)
    before = path.read_bytes()
    mime, data, error = runtime._encode_local_image_file(path, 4_000_000, verify=True)
    assert mime and not error and data
    with Image.open(BytesIO(base64.b64decode(data))) as image:
        assert image.size == (3840, 960)
    assert path.read_bytes() == before


def test_pruning_excludes_human_uploads():
    def message(label):
        return {"role":"user", "content":[{"type":"input_text","text":label},
                                          {"type":"input_image","image_url":"data:image/png;base64,abc"}]}
    items = [message("my upload"), message("[harness] File image: chart.png")]
    assert runtime._prune_old_browser_screenshots(items) == 1
    assert len(items[0]["content"]) == 2 and len(items[1]["content"]) == 1
    assert "chart.png" in items[1]["content"][0]["text"]
