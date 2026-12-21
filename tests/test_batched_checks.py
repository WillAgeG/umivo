"""Ordered file mutations and verification share one model reply across wire formats."""
import json

import pytest

from fake_providers import FakeAnthropic, FakeChat, text, tool_use
from fakes import FakeResponses, call, say
from test_progress_updates import agent


@pytest.mark.parametrize("provider", ["openai-responses", "openai-chat", "anthropic"])
@pytest.mark.parametrize("stale", [False, True])
def test_ordered_edits_and_check_preserve_results_and_warn_on_stale_input(tmp_path, provider, stale):
    calls = [
        ("file_edit", dict(action="edit", path="a", edits=[dict(old="stale" if stale else "old", content="new")])),
        ("file_edit", dict(action="write", path="b", content="value")),
        ("bash", dict(command="cat a b")),
    ]
    srv = {
        "openai-responses": lambda: FakeResponses([
            [call(name, i, **args) for i, (name, args) in enumerate(calls, 1)], [say("done")]
        ]),
        "openai-chat": lambda: FakeChat([{"tool_calls": calls}, {"content": "done"}]),
        "anthropic": lambda: FakeAnthropic([
            [tool_use(name, i, **args) for i, (name, args) in enumerate(calls, 1)], [text("done")]
        ]),
    }[provider]()
    try:
        a = agent(tmp_path, srv, provider, file_edit=True)
        (tmp_path / "work/a").write_text("old\n")
        results = []
        a.observer = lambda kind, event: results.append(event["result"]) if kind == "tool_end" else None
        assert a.submit("edit both and check") == ("replied", "done")
        assert len(srv.requests) == 2
        assert srv.requests[0]["tools"] == srv.requests[1]["tools"]
        assert len(results) == 3
        assert results[-1].startswith(("old" if stale else "new") + "\nvalue")
        assert "[exit 0," in results[-1]
        wire = json.dumps(srv.requests[-1].get("input") or srv.requests[-1]["messages"])
        assert wire.count("An earlier edit failed") == int(stale)
        if stale:
            assert wire.index("[exit 0,") < wire.index("An earlier edit failed")
    finally:
        srv.close()


def test_failed_read_is_not_a_failed_mutation(tmp_path):
    srv = FakeResponses([[call("file_edit", 1, action="read", path="missing"),
                          call("bash", 2, command="echo present")], [say("done")]])
    try:
        a = agent(tmp_path, srv, file_edit=True)
        assert a.submit("inspect") == ("replied", "done")
        assert "An earlier edit failed" not in json.dumps(srv.requests[-1])
    finally:
        srv.close()


def test_ordered_calls_still_require_individual_approval(tmp_path):
    srv = FakeResponses([
        [call("file_edit", 1, action="write", path="denied", content="x"),
         call("bash", 2, command="echo permitted")],
        [call("file_edit", 3, action="write", path="approved", content="y"),
         call("bash", 4, command="echo blocked > denied")],
        [say("done")],
    ])
    try:
        a = agent(tmp_path, srv, file_edit=True)
        requested = []
        decisions = iter([False, True, True, False])

        def approve(event):
            requested.append(event["tool"])
            return {"approved": next(decisions)}

        a.approval_hook = approve
        assert a.submit("check") == ("replied", "done")
        assert requested == ["file_edit", "bash", "file_edit", "bash"]
        assert not (tmp_path / "work/denied").exists()
        assert (tmp_path / "work/approved").read_text().strip() == "y"
        wire = json.dumps(srv.requests[-1]["input"])
        assert wire.count("An earlier edit failed") == 1
        assert "command was denied" in wire
    finally:
        srv.close()
