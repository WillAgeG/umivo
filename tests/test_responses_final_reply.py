"""A Responses progress message is activity, even when it accompanies a final answer."""
from __future__ import annotations

import json

import pytest

from fakes import FakeResponses, call, load_runtime, make_session, meta, say
from umivo import cli, session


def message(number, phase, text):
    return {**say(text), "id": f"msg{number}", "phase": phase}


def assistant_log(directory):
    events = (directory / "log" / "journal.jsonl").read_text().splitlines()
    return [event["text"] for event in map(json.loads, events) if event["kind"] == "assistant"]


def test_print_and_continue_return_final_text_and_keep_progress(tmp_path, monkeypatch, capsys):
    srv = FakeResponses([
        [message(1, "commentary", "Checking."), call("bash", 1, command="echo 7")],
        [message(2, "commentary", "Ready."), message(3, "final_answer", '{"total":7}')],
        [message(4, "final_answer", "O"), message(5, "commentary", "One more check."), message(6, "final_answer", "K")],
    ])
    try:
        session.save_setting("api_base", srv.url)
        monkeypatch.chdir(tmp_path)
        assert cli.main(["-p", "Return the total as JSON."]) == 0
        assert capsys.readouterr().out == '{"total":7}\n'
        assert cli.main(["-c", "-p", "Confirm.", "--json"]) == 0
    finally:
        srv.close()
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert events[-1]["type"] == "result" and events[-1]["summary"] == "OK"
    assert [e["delta"] for e in events if e["type"] == "text"] == ["O", "One more check.", "K"]
    directory = session.find(events[0]["id"])
    assert assistant_log(directory) == ["Checking.", 'Ready.{"total":7}', "OOne more check.K"]
    assert (directory / "log" / "result.md").read_text() == '# done\n\n{"total":7}\n'


@pytest.mark.parametrize("recovers", [True, False])
def test_explicit_blank_final_retries_and_keeps_each_progress_message(tmp_path, recovers):
    empty = [message(1, "commentary", "Working."), message(2, "final_answer", " ")]
    final = [message(3, "commentary", "Verifying."), message(4, "final_answer", "OK")]
    srv = FakeResponses([empty, final] if recovers else [empty] * 3)
    try:
        directory = make_session(tmp_path, srv.url, auth="none", stream=False)
        runtime = load_runtime(directory)
        runtime.RETRY_DELAY_S = 0.01
        rc = runtime.Agent(directory).run()
    finally:
        srv.close()
    count = 2 if recovers else 3
    assert len(srv.requests) == count
    assert all(r["input"] == srv.requests[0]["input"] for r in srv.requests)
    saved = meta(directory)
    assert saved["model_calls"] == count and saved["output_tokens"] == count * 50
    if recovers:
        assert rc == 0 and saved["finish_summary"] == "OK"
        assert assistant_log(directory) == ["Working. ", "Verifying.OK"]
    else:
        assert rc == 1 and "no final answer" in saved["finish_summary"]
        assert assistant_log(directory) == ["Working. "] * count


@pytest.mark.parametrize("steered, expected", [([], "OK"), (["one more thing"], "Working.OK")])
def test_completed_responses_with_and_without_a_steered_continuation(tmp_path, steered, expected):
    directory = make_session(tmp_path, "http://unused.invalid", auth="none")
    agent = load_runtime(directory).Agent(directory)
    agent.start()
    output = [message(1, "commentary", "Working.")]
    if steered:
        output.append(agent.provider.user([{"type": "input_text", "text": steered[0]}]))
    output.append(message(2, "final_answer", "OK"))
    agent.call_model = lambda: {"status": "completed", "_steered": steered, "output": output}
    assert agent.submit("Check it.") == ("replied", expected)
