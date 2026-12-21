"""Local labels for new calls and compatibility with older descriptions."""
from __future__ import annotations

import pytest

from fake_providers import FakeAnthropic, FakeChat, text, tool_use
from fakes import FakeResponses, call, say
from test_progress_updates import agent
from umivo.control import doing
from umivo.runtime.agent import tool_specs


def test_all_tools_have_compact_fresh_schemas_without_display_arguments():
    import json
    def tools():
        return tool_specs("someone", include_image_gen=True, include_browser=True,
                          include_web_search=True, include_file_edit=True)
    specs = tools()
    assert len(specs) == 5
    assert len(json.dumps(specs, separators=(",", ":")).encode()) < 5100
    for spec in specs:
        params = spec["parameters"]
        assert params["required"] and set(params["required"]) <= params["properties"].keys()
        assert "description" not in params["properties"]
        assert params["additionalProperties"] is False
    assert specs[2]["name"] == "browser" and specs[2]["parameters"]["required"] == ["actions"]
    specs[0]["parameters"]["required"].clear()
    assert tools()[0]["parameters"]["required"] == ["command"]


@pytest.mark.parametrize("provider", ["openai-responses", "openai-chat", "anthropic"])
@pytest.mark.parametrize("enabled", [False, True])
def test_descriptions_survive_all_providers_and_progress_toggle_without_extra_requests(tmp_path, provider, enabled):
    args = {"command": "printf actual-output", "description": "检查回归测试"}
    script = {"openai-responses": [[call("bash", 1, **args)], [say("Done")]],
              "openai-chat": [{"tool_calls": [("bash", args)]}, {"content": "Done"}],
              "anthropic": [[tool_use("bash", 1, **args)], [text("Done")]]}[provider]
    srv = {"openai-responses": FakeResponses, "openai-chat": FakeChat, "anthropic": FakeAnthropic}[provider](script * 2)
    try:
        a = agent(tmp_path, srv, provider, progress_updates=enabled)
        seen = []
        a.observer = lambda kind, data: seen.append((kind, data))
        assert a.submit("check") == ("replied", "Done")
        assert len(srv.requests) == 2
        a.cfg["progress_updates"] = not enabled
        a.load_prompt()
        assert a.tools == tool_specs(a.user)
        assert a.submit("check again") == ("replied", "Done")
        assert len(srv.requests) == 4
        for request in srv.requests:
            tool = request["tools"][0]
            tool = tool.get("function", tool)
            schema = tool.get("parameters", tool.get("input_schema"))
            assert schema["required"] == ["command"]
            assert "description" not in schema["properties"]
        assert next(d for k, d in seen if k == "tool_start")["args"] == args
        assert "actual-output" in next(d for k, d in seen if k == "tool_end")["result"]
    finally:
        srv.close()


def test_activity_prefers_a_bounded_plain_text_description_and_keeps_command_fallback():
    event = {"type": "tool_start", "name": "bash", "args": {"command": "  pytest -q\nmore"}}
    assert doing(event, None) == {"kind": "command", "text": "pytest -q"}
    for value in (None, {}, 5, "  "):
        event["args"]["description"] = value
        assert doing(event, None)["text"] == "pytest -q"
    event["args"]["description"] = "  检查\n 回归测试 "
    assert doing(event, None)["text"] == "检查 回归测试"
    event["args"]["description"] = "x" * 500
    assert len(doing(event, None)["text"]) == 120


@pytest.mark.parametrize("provider", ["openai-responses", "openai-chat", "anthropic"])
def test_code_labels_are_local_without_changing_execution_or_wire_history(tmp_path, provider):
    import json
    from umivo.control import history

    write = dict(action="write", path="result.txt", content="ok")
    cmd = dict(command="cat result.txt")
    srv = {
        "openai-responses": lambda: FakeResponses([[call("file_edit", 1, **write), call("bash", 2, **cmd)], [say("OK")]]),
        "openai-chat": lambda: FakeChat([{"tool_calls": [("file_edit", write), ("bash", cmd)]}, {"content": "OK"}]),
        "anthropic": lambda: FakeAnthropic([[tool_use("file_edit", 1, **write), tool_use("bash", 2, **cmd)], [text("OK")]]),
    }[provider]()
    try:
        a = agent(tmp_path, srv, provider, file_edit=True)
        seen = []
        a.observer = lambda kind, data: seen.append((kind, data))
        executed = []
        original = a.tool_bash
        a.tool_bash = lambda args, k: (executed.append(args), original(args, k))[1]
        assert a.submit("check") == ("replied", "OK")
        assert len(srv.requests) == 2 and executed == [cmd]
        assert (tmp_path / "work/result.txt").read_text() == "ok"
        assert srv.requests[0]["tools"] == srv.requests[1]["tools"]
        for item in srv.requests[0]["tools"]:
            spec = item.get("function", item)
            schema = spec.get("parameters", spec.get("input_schema"))
            assert "description" not in schema["required"] and "description" not in schema["properties"]
            assert schema["required"] == (["command"] if spec["name"] == "bash" else ["action", "path"])
        sent = json.dumps(srv.requests[1].get("input") or srv.requests[1]["messages"])
        assert "Run command" not in sent and "Write file" not in sent
        expected = [dict(write, description="Write file"), dict(cmd, description="Run command")]
        assert [d["args"] for k, d in seen if k == "tool_start"] == expected
        assert [d["args"] for d in history(a.h) if d["type"] == "tool"] == expected
    finally:
        srv.close()
