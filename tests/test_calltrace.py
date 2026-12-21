"""The call trace: every request rebuilt byte for byte, every attempt's outcome, and what each context edit cut."""
from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler

import pytest

from fakes import load_runtime, make_session, say, send_json, send_sse, stream_events
from umivo.runtime import calltrace
from test_runtime import serve


def reply(k, output):
    return {"id": f"resp{k}", "status": "completed", "model": "fake",
            "output": [{"type": "reasoning", "id": f"rs{k}", "summary": [], "encrypted_content": f"enc{k}"}] + output,
            "usage": {"input_tokens": 1000, "input_tokens_details": {"cached_tokens": 0}, "output_tokens": 10,
                      "output_tokens_details": {"reasoning_tokens": 5}}}


def test_requests_are_rebuilt_exactly_failures_kept_and_edits_name_what_they_cut(tmp_path):
    sent: list[bytes] = []
    edit = ("python3 -c \"import json,sys; p=sys.argv[1]; d=json.load(open(p)); d['items']=d['items'][:1]; "
            "json.dump(d, open(p, 'w'))\" ")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            sent.append(self.rfile.read(int(self.headers["Content-Length"])))
            k = len(sent)
            if k == 1:
                return send_json(self, 503, {"error": {"message": "overloaded, try again"}})
            if k in (2, 3):                                    # look around, then cut the transcript to its first item
                cmd = "echo hello" if k == 2 else edit + str(h / "transcript.json")
                out = [{"type": "function_call", "id": f"fc{k}", "call_id": f"c{k}", "name": "bash",
                        "arguments": json.dumps({"command": cmd})}]
            else:
                out = [say("done " + "很长" * 3000)]
            send_sse(self, stream_events(reply(k, out)))

    server, url = serve(Handler)
    try:
        h = make_session(tmp_path, url)
        mod = load_runtime(h)
        mod.RETRY_DELAY_S = 0.01
        assert mod.Agent(h).run() == 0
    finally:
        server.shutdown()
        server.server_close()

    assert not [p for p in h.rglob("*.jsonl") if p.name in ("blobs.jsonl", "requests.jsonl")]   # not where the model looks
    r = calltrace.Reader(calltrace.trace_dir(h))
    assert sorted(r.requests) == [1, 2, 3, 4] and len(sent) == 4
    for n in r.requests:                                       # exactly the bytes that went over the wire
        assert r.check(n) and json.dumps(r.body(n), ensure_ascii=False).encode("utf-8", "backslashreplace") == sent[n - 1]
    first = r.responses[1][0]
    assert not first["ok"] and first["status"] == 503 and "overloaded" in first["error"]
    assert r.requests[2]["keep"] == r.requests[2]["items"] and r.requests[2]["add"] == []   # the retry: same list
    assert r.output(4)[1]["content"][0]["text"] == "done " + "很长" * 3000      # nothing cut
    journal = [json.loads(line) for line in (h / "log" / "journal.jsonl").read_text().splitlines()]
    (ed,) = r.edits
    # requests[4]["list"][0] is the wire-only developer instructions item (#582); transcript items start at index 1.
    assert ed["after"] == r.requests[4]["list"][1:2] and len(ed["removed"]) > 3 and not ed["added"]
    assert all(x in r.blobs for x in ed["removed"])                                         # what was cut is kept
    assert next(e for e in journal if e["kind"] == "model_call")["request"] == 2


def test_the_trace_command_lists_rebuilds_and_verifies(tmp_path, monkeypatch, capsys):
    from umivo import cli, session
    from umivo.runtime.agent import Agent
    from fakes import FakeResponses, call
    srv = FakeResponses([[call("bash", 1, command="echo hi")], [say("ok")]])
    try:
        session.save_setting("api_base", srv.url)
        d = session.create(tmp_path, interactive=True)
        a = Agent(d)
        a.start()
        a.submit("say hi")
    finally:
        srv.close()
    assert cli.main(["trace", d.name]) == 0
    out = capsys.readouterr().out
    assert "2 requests (0 failed)" in out and "ok · 1,000 in" in out
    assert calltrace.trace_dir(d) == session.sessions_dir().parent / "trace" / d.name and not (d / "log" / "trace").exists()
    assert cli.main(["trace", d.name, "--verify"]) == 0 and "2 of 2 requests rebuild exactly" in capsys.readouterr().out
    assert cli.main(["trace", d.name, "--request", "2"]) == 0
    assert json.loads(capsys.readouterr().out) == srv.requests[1]


def test_removing_a_session_removes_its_trace(tmp_path):
    from umivo import cli, session
    d = session.create(tmp_path, interactive=True)
    calltrace.Trace(calltrace.trace_dir(d)).put({"x": 1})
    assert cli.main(["sessions", "rm", d.name, "-y"]) == 0
    assert not d.exists() and not calltrace.trace_dir(d).exists()


@pytest.mark.parametrize("cut", ["inside the JSON", "inside a character", "then joined by an older version"])
def test_a_trace_cut_by_a_crash_is_continued_and_still_rebuilt(tmp_path, cut):
    body = {"model": "m", "input": [{"role": "user", "content": "你好，世界"}]}
    calltrace.Trace(tmp_path).request(body, "input", 1)
    blobs, requests = tmp_path / "blobs.jsonl", tmp_path / "requests.jsonl"
    lines = blobs.read_bytes().splitlines(keepends=True)
    item = next(line for line in lines if "你".encode() in line)
    at = item.index("你".encode()) + 1 if cut == "inside a character" else item.index(b'"v":') + 6
    rest = [line for line in lines if line is not item]
    if cut == "then joined by an older version":       # which appended the next record onto the cut line
        rest, tail = rest[:-1], item[:at] + rest[-1]
    else:
        tail = item[:at]
    blobs.write_bytes(b"".join(rest) + tail)            # the write a crash cut
    requests.write_bytes(requests.read_bytes() + b'{"n":2,"kind":"respo')
    damaged = blobs.read_bytes(), requests.read_bytes()

    resumed = calltrace.Trace(tmp_path)                 # a resumed session continues the record
    assert (blobs.read_bytes(), requests.read_bytes()) == damaged    # opening a session writes nothing
    n = resumed.request(body, "input", 2)
    resumed.response(n, True, output=[])
    reader = calltrace.Reader(tmp_path)
    assert reader.body(n) == body and reader.check(n)
    assert [rec["kind"] for rec in reader.responses[n]] == ["response"]


def test_two_resumes_after_truncated_blob_rewrite_blob_and_helpers_are_safe(tmp_path):
    from pathlib import Path
    body = {"model": "m", "input": [{"role": "user", "content": "survive \ud800 double resume"}]}
    t1 = calltrace.Trace(tmp_path)
    t1.request(body, "input", 1)
    blobs = tmp_path / "blobs.jsonl"
    # Simulate Crash 1: cut the user-item blob line mid-JSON (no trailing newline)
    lines = blobs.read_bytes().splitlines(keepends=True)
    cut_line = next(line for line in lines if b"double resume" in line)
    others = [line for line in lines if line is not cut_line]
    blobs.write_bytes(b"".join(others) + cut_line[:85])

    # Resume 1 appends an unrelated blob, which terminates the truncated line with '\n'
    t2 = calltrace.Trace(tmp_path)
    t2.put({"other": "blob"})

    # Resume 2 must NOT falsely mark the truncated blob hash in self.seen!
    t3 = calltrace.Trace(tmp_path)
    n = t3.request(body, "input", 2)
    reader = calltrace.Reader(tmp_path)
    assert reader.check(n) and reader.body(n)["model"] == "m"

    # trace_dir(Path('.')) never returns '..trace', and mark_cache_points guards bad items
    assert calltrace.trace_dir(Path(".")).name != "..trace"
    weird = [{"role": "user", "content": "string-not-list"}, {"role": "user", "content": []}, "not-a-dict"]
    assert calltrace.mark_cache_points(weird, [0, 1, 2, 99, -1]) == weird


@pytest.mark.parametrize(
    ("before", "after", "removed", "added"),
    [("abaca", "a", "baca", ""), ("a", "abaca", "", "baca"), ("aba", "aab", "", "")],
    ids=["remove-duplicates", "add-duplicates", "reorder"],
)
def test_edit_records_net_item_occurrences_in_order(tmp_path, before, after, removed, added):
    trace = calltrace.Trace(tmp_path)
    trace.edit(1, "between turns", [{"role": "user", "content": x} for x in before],
               [{"role": "user", "content": x} for x in after])
    reader = calltrace.Reader(tmp_path)
    (edit,) = reader.edits
    for field, expected in (("removed", removed), ("added", added), ("after", after)):
        assert [reader.blobs[h]["content"] for h in edit[field]] == list(expected)


def test_trace_distinguishes_missing_chat_usage_from_an_explicit_zero(tmp_path, capsys):
    from fake_providers import _Server, _sse
    from umivo import cli, session
    from umivo.runtime.agent import Agent

    def respond(handler, index, body):
        chunk = {"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}]}
        if index == 0:  # EOF after the final answer, before the requested usage chunk and [DONE]
            _sse(handler, [(None, chunk)])
        elif index == 1:
            usage = {"prompt_tokens": 0, "completion_tokens": 0}
            _sse(handler, [(None, chunk), (None, {"choices": [], "usage": usage}), (None, "[DONE]")])
        else:           # a service that answers with JSON and reports only one count
            send_json(handler, 200, {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
                                     "usage": {"completion_tokens": 3}})

    srv = _Server(respond)
    try:
        session.write_settings({"provider": "openai-chat", "api_base": srv.url, "model": "offline"})
        d = session.create(tmp_path, interactive=True)
        agent = Agent(d)
        agent.start()
        for task in ("one", "two", "three"):
            assert agent.submit(task) == ("replied", "ok")
            assert agent.meta["usage_incomplete"]  # Even a complete second call leaves the first unmeasured.
    finally:
        srv.close()
    assert len(srv.requests) == 3 and srv.requests[0]["stream_options"]["include_usage"]
    reader = calltrace.Reader(calltrace.trace_dir(d))
    first, second, third = (reader.responses[i][0] for i in (1, 2, 3))
    assert first["usage"]["input_tokens"] is None and first["usage"]["output_tokens"] is None
    assert first["missing_done"] and not second.get("missing_done") and not third.get("missing_done")
    assert second["usage"]["input_tokens"] == second["usage"]["output_tokens"] == 0
    assert third["usage"]["input_tokens"] is None and third["usage"]["output_tokens"] == 3
    journal = [json.loads(line) for line in (d / "log" / "journal.jsonl").read_text().splitlines()]
    flags = [e.get("usage_incomplete", False) for e in journal if e["kind"] == "model_call"]
    assert flags == [True, False, True]
    calls = [e for e in journal if e["kind"] == "model_call"]
    assert [(e["cache_reads_reported"], e["cache_writes_reported"]) for e in calls] == [
        (False, False), (False, False), (False, False)
    ]
    assert agent.meta["usage_incomplete"] and agent.meta["output_tokens"] == 3
    assert cli.main(["trace", d.name]) == 0
    out = capsys.readouterr().out
    assert "ok · ? in, ? out · no [DONE]" in out and "ok · 0 in, 0 out" in out and "ok · ? in, 3 out" in out
