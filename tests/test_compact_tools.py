"""Model-facing tool results, permission boundaries and stable replay."""
from __future__ import annotations

import json

import pytest

from fakes import FakeResponses, call, load_runtime, make_session, py_cmd, say, transcript
from umivo.runtime import agent, hashline


def test_output_prefers_whole_lines_and_tail():
    text = "".join(f"{n:04}: detail\n" for n in range(1200))
    shown = agent.truncate_middle(text, 12000, "/logs/result.txt")
    head, tail = shown.split("\n…[")
    marker, tail = tail.split("]…\n")
    assert text.startswith(head + "\n") and text.endswith("\n" + tail)
    assert 3900 < len(head) <= 4000 and 7900 < len(tail) <= 8000
    assert "full output: /logs/result.txt" in marker
    assert agent.truncate_middle(text, 0, None) == text
    assert agent.truncate_middle(text, len(text), None) == text


@pytest.mark.parametrize("args", [
    {"cmd": "echo x", "command": "echo y"},
    {"cmd": "echo x", "script": "echo y"},
    {"command": "echo x", "timeout": 1, "timeout_s": 2},
])
def test_conflicting_aliases_are_never_executed(args):
    assert "conflict" in agent.normalize_arguments("bash", args)


def test_invalid_arguments_do_not_echo_user_content():
    msg = agent.normalize_arguments("file_edit", {"content": "private text"})
    assert "private" not in msg and "action" in msg and "path" in msg
    assert agent.normalize_arguments("bash", {"script": "echo hi", "timeoutSeconds": "bad"})
    assert agent.normalize_arguments("file_edit", {"path": "x", "action": "write", "filename": "y"})


def test_provider_history_is_unchanged_and_aliases_obey_plan_mode(tmp_path):
    srv = FakeResponses([[call("file_edit", 1, filePath="x", action="write", content="changed")], [say("ok")]])
    try:
        h = make_session(tmp_path, srv.url, file_edit=True, plan_mode=True)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    items = transcript(h)
    assert not (tmp_path / "work/x").exists()
    assert "Plan Mode" in next(i["output"] for i in items if i["type"] == "function_call_output")
    args = next(i["arguments"] for i in items if i["type"] == "function_call")
    assert json.loads(args)["filePath"] == "x" and "path" not in json.loads(args)


@pytest.mark.parametrize("length, truncated", [(6000, False), (16000, True)])
def test_bash_alias_and_truncated_output_still_recoverable(tmp_path, length, truncated):
    script = py_cmd(f"print('first');print('xy'*{length});print('needle');print('ab'*{length});print('last')")
    srv = FakeResponses([[call("bash", 1, cmd=script, timeoutSeconds=10)], [say("ok")]])
    try:
        h = make_session(tmp_path, srv.url)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    result = next(i["output"] for i in transcript(h) if i["type"] == "function_call_output")
    assert "first" in result and "last" in result
    if not truncated:
        assert "needle" in result and "full output: " not in result
        return
    assert "needle" not in result and "full output: " in result and len(result) < 41000
    from pathlib import Path
    assert "needle" in Path(result.split("full output: ")[1].split("]…")[0]).read_text()


@pytest.mark.parametrize("old,new", [("--value", "++value"), ("++value", "--value"), ("x"*8000, "y")])
def test_compact_edits_preserve_counts_and_new_anchors(tmp_path, old, new):
    cfg = {"workdir": str(tmp_path)}
    (tmp_path / "f").write_text(old + "\n")
    info = hashline.execute(cfg, dict(action="edit", path="f", edits=[
        dict(op="replace", start="1:" + hashline.line_hash(old), content=new)]))
    assert info["added"] == info["removed"] == 1 and info["diff_sha"]
    assert info["text"].count(new) == 1
    assert "1:" + hashline.line_hash(new) in info["text"]
    assert len(info["text"]) < 3200


def test_no_partial_hashline_for_long_replacement(tmp_path):
    (tmp_path / "t").write_text("a\n")
    info = hashline.execute({"workdir": str(tmp_path)}, dict(action="edit", path="t", edits=[
        dict(op="replace", start="1:" + hashline.line_hash("a"), content="z"*6000)]))
    assert "omitted" in info["text"] and "zzz" not in info["text"]
    assert (tmp_path / "t").read_text().strip() == "z"*6000
