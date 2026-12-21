"""Local image blocks are converted on the wire, never left to poison an Anthropic session."""
from __future__ import annotations

import ast
import base64
import copy
import errno
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from fake_providers import FakeAnthropic, text, thinking, tool_use
from fakes import load_runtime, make_session, meta, py_cmd, transcript
from umivo.runtime import providers


PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a0u0AAAAASUVORK5CYII=")
MISSING_SOURCE = "Failed to deserialize the JSON body into the target type: messages[1].content: missing field `source`"


def messages(block, nested=False):
    if nested:
        return [{"role": "assistant", "content": [tool_use("bash", 99, command="true")]},
                {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_bash_99",
                                               "content": [text("Keep this result."), block]}]}]
    return [{"role": "user", "content": [text("Keep this message."), block]}]


def blocks(items):
    for item in items:
        for b in item.get("content", []) if isinstance(item.get("content"), list) else []:
            if b.get("type") == "tool_result" and isinstance(b.get("content"), list):
                yield from b["content"]
            else:
                yield b


def params(items, workdir):
    agent = SimpleNamespace(items=items, cfg={"model": "claude-opus-5-5", "workdir": str(workdir)},
                            prompt="test", tools=[])
    return providers.Anthropic().params(agent)["messages"]


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize("data,mime", [
    (PNG, "image/png"), (b"\xff\xd8\xff\xe0test", "image/jpeg"),
    (b"GIF87atest", "image/gif"), (b"GIF89atest", "image/gif"),
    (b"RIFF\x00\x00\x00\x00WEBPtest", "image/webp"),
])
@pytest.mark.parametrize("relative", [False, True])
def test_path_images_are_sniffed_and_materialized_without_editing_items(tmp_path, nested, data, mime, relative):
    path = tmp_path / "wrong-extension.txt"
    path.write_bytes(data)
    block = {"type": "image", "path": path.name if relative else str(path), "cache_control": {"type": "ephemeral"}}
    items = messages(block, nested)
    original = copy.deepcopy(items)
    sent = params(items, tmp_path)
    assert list(blocks(sent))[-1] == {
        "type": "image", "source": {"type": "base64", "media_type": mime, "data": base64.b64encode(data).decode()},
        "cache_control": {"type": "ephemeral"}}
    assert items == original
    assert params(items, tmp_path) == sent


@pytest.mark.parametrize("source", [None, {}, [], "invalid", {"type": "base64"},
    {"type": "base64", "media_type": "image/png", "data": ""},
    {"type": "base64", "media_type": "image/png", "data": 42},
    {"type": "base64", "media_type": "image/svg+xml", "data": "AAAA"},
    {"type": "url"}, {"type": "url", "url": ""}, {"type": "url", "url": 42}])
@pytest.mark.parametrize("has_path", [False, True])
def test_malformed_sources_are_converted_or_replaced(tmp_path, source, has_path):
    path = tmp_path / "image.png"
    path.write_bytes(PNG)
    block = {"type": "image", "source": source, **({"path": str(path)} if has_path else {})}
    items = messages(block, nested=True)
    original = copy.deepcopy(items)
    sent = list(blocks(params(items, tmp_path)))[-1]
    if has_path:
        assert sent["source"] == {"type": "base64", "media_type": "image/png", "data": base64.b64encode(PNG).decode()}
        assert "path" not in sent
    else:
        assert sent["type"] == "text" and sent["text"].startswith("[harness] image not sent:")
        assert "source" in sent["text"] and "path" in sent["text"]
    assert items == original


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize("case,reason", [
    ("missing", "does not exist"), ("directory", "not a regular file"), ("nonimage", "not a supported"),
    ("empty", "not a supported"), ("bad-path", "no local image path"), ("nul-path", "NUL"),
])
def test_unusable_paths_become_explanatory_text(tmp_path, nested, case, reason):
    path = tmp_path / "image.png"
    if case == "directory":
        path.mkdir()
    elif case in ("nonimage", "empty"):
        path.write_bytes(b"not an image" if case == "nonimage" else b"")
    raw = [] if case == "bad-path" else "\x00" if case == "nul-path" else str(path)
    items = messages({"type": "image", "path": raw, "cache_control": {"type": "ephemeral"}}, nested)
    original = copy.deepcopy(items)
    sent = list(blocks(params(items, tmp_path)))[-1]
    assert sent["type"] == "text" and sent["text"].startswith("[harness] image not sent:")
    assert reason in sent["text"] and sent["cache_control"] == {"type": "ephemeral"}
    assert items == original


def test_unreadable_image_is_a_note_not_an_exception(tmp_path, monkeypatch):
    path = tmp_path / "image.png"
    path.write_bytes(PNG)
    def denied(*args, **kwargs):
        raise PermissionError(errno.EACCES, "Permission denied")
    monkeypatch.setattr(Path, "open", denied)
    sent = list(blocks(params(messages({"type": "image", "path": str(path)}), tmp_path)))[-1]
    assert sent["type"] == "text" and "Permission denied" in sent["text"]


@pytest.mark.parametrize("source", [
    {"type": "base64", "media_type": "image/png", "data": base64.b64encode(PNG).decode()},
    {"type": "url", "url": "https://example.invalid/image.png"},
])
def test_native_sources_and_unrelated_blocks_are_unchanged(tmp_path, monkeypatch, source):
    native = {"type": "image", "source": source, "cache_control": {"type": "ephemeral"}}
    items = messages(native, nested=True)
    items[0]["content"].insert(0, thinking("Keep this reasoning.", "valid-signature"))
    items[0]["content"][-1]["input"]["example"] = {"type": "image", "path": "tool-input-not-an-attachment.png"}
    items.append({"role": "user", "content": "Keep this string."})
    items[-2]["content"][0]["is_error"] = True
    original = copy.deepcopy(items)
    def no_reads(*args, **kwargs):
        pytest.fail("Native images and tool arguments must not read local files")
    monkeypatch.setattr(Path, "open", no_reads)
    assert params(items, tmp_path) == original
    assert items == original


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize("readable", [False, True])
@pytest.mark.parametrize("edited", [False, True], ids=["resumed", "edited"])
def test_strict_gateway_accepts_path_images_without_rewriting_transcript(
        tmp_path, monkeypatch, nested, readable, edited):
    path = tmp_path / "image.png"
    if readable:
        path.write_bytes(PNG)
    additions = messages({"type": "image", "path": str(path)}, nested)
    edit = py_cmd(
        "import json, os\nfrom pathlib import Path\n"
        "p = Path(os.environ['UMIVO_SESSION']) / 'transcript.json'\n"
        "t = json.loads(p.read_text(encoding='utf-8'))\n"
        f"t['items'].extend(json.loads({json.dumps(additions)!r}))\n"
        "p.write_text(json.dumps(t), encoding='utf-8')"
    )
    def strict(body):
        if any(b.get("type") == "image" and "source" not in b
               for b in blocks(body["messages"])):
            return "error", 422, {"error": {"message": MISSING_SOURCE}}
        return [text("accepted")]
    srv = FakeAnthropic(([[tool_use("bash", 1, command=edit)]] if edited else []) + [strict])
    try:
        monkeypatch.setenv("FH_ANTHROPIC_KEY", "test-key")
        h = make_session(tmp_path, srv.url, provider="anthropic", model="claude-opus-5-5",
                         api_key_env="FH_ANTHROPIC_KEY", max_turns=5)
        agent = load_runtime(h).Agent(h)
        agent.start()
        if not edited:
            agent.items.extend(copy.deepcopy(additions))
            agent.save_transcript()
            agent.save_meta()
            agent = load_runtime(h).Agent(h)
        assert agent.run() == 0
    finally:
        srv.close()
    assert len(srv.requests) == (2 if edited else 1)
    assert meta(h)["finish_summary"] == "accepted"
    sent = list(blocks(srv.requests[-1]["messages"]))
    if readable:
        images = [b for b in sent if b["type"] == "image"]
        assert len(images) == 1 and base64.b64decode(images[0]["source"]["data"]) == PNG
    else:
        assert not any(b["type"] == "image" for b in sent)
        assert any("does not exist" in b.get("text", "") for b in sent)
    assert {"type": "image", "path": str(path)} in list(blocks(transcript(h)))


@pytest.mark.parametrize("status", [400, 422])
@pytest.mark.parametrize("nested", [False, True])
def test_image_rejection_is_stripped_and_retried(tmp_path, monkeypatch, status, nested):
    error = ("error", status, {"error": {"message": "invalid image data"}})
    srv = FakeAnthropic([error, [text("recovered")]])
    try:
        monkeypatch.setenv("FH_ANTHROPIC_KEY", "test-key")
        h = make_session(tmp_path, srv.url, provider="anthropic", model="claude-opus-5-5",
                         api_key_env="FH_ANTHROPIC_KEY", max_turns=5)
        agent = load_runtime(h).Agent(h)
        agent.start()
        agent.items.extend(messages({"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                                                 "data": "invalid-payload"}}, nested))
        agent.save_transcript()
        agent.save_meta()
        assert agent.run() == 0
    finally:
        srv.close()
    assert len(srv.requests) == 2 and meta(h)["finish_summary"] == "recovered"
    assert any(b["type"] == "image" for b in blocks(srv.requests[0]["messages"]))
    assert not any(b["type"] == "image" for b in blocks(srv.requests[1]["messages"]))
    assert not any(b["type"] == "image" for b in blocks(transcript(h)))
    assert f"HTTP {status}" in json.dumps(srv.requests[1]["messages"])
    journal = [json.loads(line) for line in (h / "log" / "journal.jsonl").read_text().splitlines()]
    assert len([item for item in journal if item["kind"] == "image_strip"]) == 1


@pytest.mark.parametrize("message", ["invalid image data", "tools[0]: missing field `name`", MISSING_SOURCE])
@pytest.mark.parametrize("has_image", [False, True])
def test_recovery_does_not_loop_or_strip_images_for_unrelated_422(tmp_path, monkeypatch, message, has_image):
    error = ("error", 422, {"error": {"message": message}})
    srv = FakeAnthropic([error, error, error])
    try:
        monkeypatch.setenv("FH_ANTHROPIC_KEY", "test-key")
        h = make_session(tmp_path, srv.url, provider="anthropic", model="claude-opus-5-5",
                         api_key_env="FH_ANTHROPIC_KEY", max_turns=5)
        agent = load_runtime(h).Agent(h)
        agent.start()
        if has_image:
            agent.items.extend(messages({"type": "image", "source": {"type": "url",
                                                                     "url": "https://example.invalid/image.png"}}))
            agent.save_transcript()
            agent.save_meta()
        assert agent.run() == 1
    finally:
        srv.close()
    stripped = has_image and message == "invalid image data"
    assert len(srv.requests) == (2 if stripped else 1)
    assert meta(h)["status"] == "error"
    assert any(b["type"] == "image" for b in blocks(transcript(h))) == (has_image and not stripped)


def test_providers_stay_python39_compatible():
    ast.parse(Path(providers.__file__).read_text(), feature_version=(3, 9))


def test_materialize_images_enforces_size_limit_and_cloud_workspace_containment(tmp_path, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    outside = tmp_path / "outside.png"
    outside.write_bytes(PNG)
    big = work / "big.png"
    big.write_bytes(PNG + b"\x00" * 200)

    limited = providers.get("anthropic").materialize_images(
        messages({"type": "image", "path": "big.png"}), str(work), max_bytes=99)
    assert "exceeds" in list(blocks(limited))[-1]["text"]
    monkeypatch.setattr(providers, "MAX_MATERIALIZED_IMAGE_BYTES", 100)
    sent_big = list(blocks(params(messages({"type": "image", "path": "big.png"}), work)))[-1]
    assert sent_big["type"] == "text" and "exceeds" in sent_big["text"]

    monkeypatch.setenv("UMIVO_WEB_CLOUD", "1")
    sent_out = list(blocks(params(messages({"type": "image", "path": "../outside.png"}), work)))[-1]
    assert sent_out["type"] == "text" and "inside workspace" in sent_out["text"]


def test_anthropic_caches_httpx_client_across_turns_and_rotates_on_token_change(tmp_path, monkeypatch):
    srv = FakeAnthropic([[text("turn 1")], [text("turn 2")], [text("turn 3")]])
    created: list[tuple[str, str]] = []
    orig_client = providers.anthropic_client

    def spy_client(key, base, **kw):
        created.append((key, base))
        return orig_client(key, base, **kw)

    monkeypatch.setattr(providers, "anthropic_client", spy_client)
    provider = providers.Anthropic()
    agent = SimpleNamespace(
        cfg={"model": "claude-opus-5-5", "api_base": srv.url, "workdir": str(tmp_path), "stream_idle_timeout_ms": 5000},
        items=[{"role": "user", "content": [{"type": "text", "text": "hi"}]}],
        prompt="sys",
        tools=[],
        meta={"session_id": "custom-id"},
        request_ends=[],
        sending=lambda *a: None,
        _on_stream=lambda *a: None,
        _check_cancel=lambda: None,
        _response_started=False,
        _resp=None,
    )
    try:
        provider.send(agent, "tok-1", "api_key")
        provider.send(agent, "tok-1", "api_key")
        assert len(created) == 1
        provider.send(agent, "tok-2", "api_key")
        assert len(created) == 2
    finally:
        provider.close()
        srv.close()
