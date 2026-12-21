"""Regression tests for session fork spillover outputs and `!command` zero output limit."""
from __future__ import annotations

import copy
import json
import re
import threading
import time
from pathlib import Path

from fakes import FakeResponses, call, make_session, say
from umivo import control, session, ui
from umivo.runtime import agent as runtime


def test_fork_copies_full_tool_outputs_and_rewrites_paths(tmp_path, isolated_home):
    srv = FakeResponses([[call("bash", 1, command="printf '%01000d' 0")], [say("done")]])
    try:
        session.write_settings(dict(model="fake", api_base=srv.url, auth="none", tool_output_max_chars=200))
        sd = session.create(tmp_path, interactive=True)
        ctl = control.Controller(sd, tmp_path)
        try:
            ctl.turn("run", [])
            child = session.fork(sd)
        finally:
            ctl.close()

        # Parent session trashed: forked branch must still hold its own full output file and updated paths.
        session.trash(sd)
        items = json.loads((child / "transcript.json").read_text(encoding="utf-8"))["items"]
        out_text = next(i["output"] for i in items if i.get("type") == "function_call_output")
        match = re.search(r"full output: ([^\]]+)", out_text)
        assert match is not None
        loc = Path(match.group(1))
        assert loc.is_file()
        assert child.resolve() in loc.resolve().parents
        assert len(loc.read_text(encoding="utf-8")) >= 1000

        # Journal references should also point to the forked session's outputs directory.
        journal = (child / "log" / "journal.jsonl").read_text(encoding="utf-8")
        assert str(sd / "log" / "outputs") not in journal
    finally:
        srv.close()


def test_user_shell_respects_zero_tool_output_max_chars(tmp_path, isolated_home):
    session.write_settings(dict(model="fake", api_base="http://127.0.0.1:9999/v1", auth="none"))
    sd = session.create(tmp_path, interactive=True, overrides={"tool_output_max_chars": 0})
    ctl = control.Controller(sd, tmp_path)
    try:
        ctl.shell('python3 -c "print(\'x\' * 50000)"')
        serialized = json.dumps(ctl.agent.items)
        assert "truncated" not in serialized
        assert "x" * 50000 in serialized
    finally:
        ctl.close()

    # TUI `!command` path must also honor tool_output_max_chars == 0.
    import io
    from rich.console import Console

    sd2 = session.create(tmp_path, interactive=True, overrides={"tool_output_max_chars": 0})
    app = ui.Interactive(sd2, tmp_path, console=Console(file=io.StringIO(), highlight=False))
    try:
        app.shell('!python3 -c "print(\'y\' * 50000)"')
        serialized_ui = json.dumps(app.agent.items)
        assert "truncated" not in serialized_ui
        assert "y" * 50000 in serialized_ui
    finally:
        app.agent.close()


def test_fork_preserves_user_text_and_non_child_paths_while_rewriting_tool_outputs(tmp_path, isolated_home):
    session.write_settings(dict(model="fake", api_base="http://127.0.0.1", auth="none"))
    sd = session.create(tmp_path, interactive=True)
    folder = sd / "log" / "outputs"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "t1-1.txt").write_text("full log", encoding="utf-8")

    user_msg = f"Keep exact strings {folder}-backup and {folder}/t1-1.txt untouched in docs"
    tool_msg = f"[truncated; full output: {folder}/t1-1.txt] and literal {folder}-backup"
    items = [
        {"type": "message", "role": "user", "content": [{"type": "input_text", "text": user_msg}]},
        {"type": "function_call_output", "call_id": "c1", "output": tool_msg},
        {"role": "user", "content": [
            {"type": "text", "text": user_msg},
            {"type": "tool_result", "tool_use_id": "t1", "content": tool_msg},
        ]},
    ]
    child = session.fork(sd, items=items, messages=[{"text": user_msg}])
    saved_items = json.loads((child / "transcript.json").read_text(encoding="utf-8"))["items"]
    saved_msgs = json.loads((child / "messages.json").read_text(encoding="utf-8"))

    # User messages and messages.json must stay verbatim.
    assert saved_items[0]["content"][0]["text"] == user_msg
    assert saved_items[2]["content"][0]["text"] == user_msg
    assert saved_msgs[0]["text"] == user_msg

    # Tool outputs rewrite child spillover paths while leaving `-backup` sibling prefixes untouched.
    child_folder = child / "log" / "outputs"
    assert f"{child_folder}/t1-1.txt" in saved_items[1]["output"]
    assert f"{folder}-backup" in saved_items[1]["output"]
    assert f"{child_folder}/t1-1.txt" in saved_items[2]["content"][1]["content"]
    assert f"{folder}-backup" in saved_items[2]["content"][1]["content"]


def test_crash_mid_turn_preserves_completed_tool_result_usage_and_cache_key(tmp_path, isolated_home):
    import subprocess
    import sys

    from fakes import make_session
    from umivo.runtime import agent

    srv = FakeResponses([
        [call("bash", 1, command="echo FIRST_RESULT > marker; cat marker"), call("bash", 2, command="echo two")],
        [say("fine")],
    ])
    try:
        h = make_session(tmp_path, srv.url, parallel_tools=1)
        code = (
            "import os, sys\n"
            "from pathlib import Path\n"
            "from umivo.runtime import agent\n"
            "a = agent.Agent(Path(sys.argv[1]))\n"
            "a.start()\n"
            "orig = a.tool_bash\n"
            "def crash_second(args, k):\n"
            "    if k == 2: os._exit(67)\n"
            "    return orig(args, k)\n"
            "a.tool_bash = crash_second\n"
            "a.submit('original question')\n"
        )
        assert subprocess.run([sys.executable, "-c", code, str(h)], timeout=12, check=False).returncode == 67
        assert (tmp_path / "work" / "marker").read_text(encoding="utf-8").strip() == "FIRST_RESULT"

        resumed = agent.Agent(h)
        assert resumed.start()
        assert resumed.meta["model_calls"] >= 1
        assert resumed.submit("continue")[0] == "replied"
        assert srv.requests[0]["prompt_cache_key"] == srv.requests[1]["prompt_cache_key"]
        assert any("FIRST_RESULT" in str(x.get("output")) for x in srv.requests[1]["input"])
    finally:
        srv.close()


def test_missing_transcript_recovers_last_good_backup(tmp_path, isolated_home):
    from fakes import make_session
    from umivo.runtime import agent

    h = make_session(tmp_path, "http://127.0.0.1:1/v1")
    a = agent.Agent(h)
    a.start()
    a.add_user_context("precious")
    a.save_meta()
    (h / "transcript.json").unlink()
    assert "precious" in (a.state_dir / "transcript.last_good.json").read_text(encoding="utf-8")

    b = agent.Agent(h)
    assert b.start()
    b.add_user_context("next")
    assert "precious" in (b.state_dir / "transcript.last_good.json").read_text(encoding="utf-8")
    assert "next" in (b.state_dir / "transcript.last_good.json").read_text(encoding="utf-8")


def test_interrupt_preserves_mid_turn_transcript_edit_and_persists_note(tmp_path, isolated_home):
    import pytest

    from fakes import make_session
    from umivo.runtime import agent

    h = make_session(tmp_path, "http://127.0.0.1:1/v1")
    a = agent.Agent(h)
    a.start()
    a.add_user_context("precious")
    a.save_meta()
    p = h / "transcript.json"

    def edited_then_cancelled(**kw):
        p.write_text(p.read_text(encoding="utf-8").replace("precious", "edited-context"), encoding="utf-8")
        raise agent.Cancelled()

    a.run_turn = edited_then_cancelled
    with pytest.raises(agent.Cancelled):
        a.submit("start")
    assert "edited-context" in p.read_text(encoding="utf-8")

    restarted = agent.Agent(h)
    restarted.start()
    restarted.flush_notes()
    assert "interrupted" in json.dumps(restarted.items)


def test_early_cancel_on_first_turn_keeps_memory_and_project_context(tmp_path, isolated_home, monkeypatch):
    import threading

    from umivo import memory
    from umivo.runtime import providers

    srv = FakeResponses([[say("ok")]])
    proj = (tmp_path / "proj").resolve()
    proj.mkdir()
    session.set_trust(proj, True)
    memory.command("add IMPORTANT_PREF", None)
    sd = session.create(proj, interactive=True, overrides={
        "provider": providers.RESPONSES, "auth": "none", "api_base": srv.url,
    })
    ctl = control.Controller(sd, proj)
    try:
        ev = threading.Event()
        ev.set()
        monkeypatch.setattr(ctl.snaps, "checkpoint_async", lambda *a: ev)
        ctl.agent.cancel()
        ctl.turn("first", [])
        assert not ctl.agent.items
        ctl.agent.reset_cancel()
        ctl.turn("second", [])
        assert "IMPORTANT_PREF" in json.dumps(srv.requests[0]["input"])
    finally:
        ctl.close()
        srv.close()


def test_keepalive_respects_max_cost_and_never_clobbers_other_window_meta(tmp_path, isolated_home):
    import threading
    import time

    from fakes import make_session
    from umivo.runtime import agent, keepalive

    def fake_ping(*_args):
        body = {"status": "completed", "usage": {
            "input_tokens": 50000, "input_tokens_details": {"cached_tokens": 50000}, "output_tokens": 1,
        }}
        return 200, json.dumps(body).encode("utf-8")

    # 1. Keepalive spend counts toward max_cost_usd and stops further warming once limit is reached.
    h1 = make_session(
        tmp_path / "budget", "http://127.0.0.1:1/v1", auth="none", model="minimax-m4",
        cache_keepalive_idle_min_context=16000,
        pricing_per_token={"input": 1e-5, "cached_input": 1e-7, "output": 1e-5},
    )
    a1 = agent.Agent(h1)
    a1.start()
    a1.add_user_context("seed " * 50000)
    a1.meta.update(last_context_tokens=50000, last_cache_warm_at=time.time())
    a1.save_meta()
    a1.cfg["max_cost_usd"] = 0.004
    assert not keepalive.IdleKeepAlive(a1).eligible()
    assert keepalive.send_keepalive_ping(a1, threading.Event(), mode="idle",
                                        transport=fake_ping)["stop_reason"] == "cost_limit"
    assert not a1.meta.get("keepalive_pings")
    a1.cfg["max_cost_usd"] = 0.6
    assert keepalive.IdleKeepAlive(a1).eligible()
    res = keepalive.send_keepalive_ping(a1, threading.Event(), mode="idle", transport=fake_ping)
    a1.cfg["max_cost_usd"] = 0.004
    assert res["ok"] and a1.meta["keepalive_cost_usd"] > a1.cfg["max_cost_usd"]
    assert a1._cost_limit() is not None
    assert not keepalive.IdleKeepAlive(a1).eligible()
    assert keepalive.send_keepalive_ping(a1, threading.Event(), mode="idle", transport=fake_ping)["stop_reason"] == "cost_limit"

    # 2. Stale in-flight idle ping must not overwrite meta.json advanced by another window.
    srv = FakeResponses([[say("second window response")]])
    try:
        h2 = make_session(
            tmp_path / "stale", srv.url, auth="none", model="minimax-m4",
            cache_keepalive_idle_min_context=16000,
            pricing_per_token={"input": 1e-5, "cached_input": 1e-7, "output": 1e-5},
        )
        a2 = agent.Agent(h2)
        a2.start()
        a2.add_user_context("seed " * 50000)
        a2.meta.update(last_context_tokens=50000, last_cache_warm_at=time.time())
        a2.save_meta()

        def other_window(*_args):
            b = agent.Agent(h2)
            assert b.start()
            assert b.submit("second window")[0] == "replied"
            assert b.meta["model_calls"] == 1
            return fake_ping()

        r2 = keepalive.send_keepalive_ping(a2, threading.Event(), mode="idle", transport=other_window)
        assert not r2["ok"] and r2["stop_reason"] == "stale"
        disk_meta = json.loads((a2.state_dir / "meta.json").read_text(encoding="utf-8"))
        assert disk_meta["model_calls"] == 1
    finally:
        srv.close()


def test_cross_window_keepalive_cost_survives_second_ping_and_submit(tmp_path, isolated_home):
    import threading
    import time

    import pytest

    from fakes import make_session
    from umivo.runtime import agent, keepalive

    def fake_ping(*_args):
        body = {"status": "completed", "usage": {
            "input_tokens": 50000, "input_tokens_details": {"cached_tokens": 50000}, "output_tokens": 1,
        }}
        return 200, json.dumps(body).encode("utf-8")

    for mode in ("ping", "submit"):
        srv = FakeResponses([[say("ok")]])
        try:
            h = make_session(
                tmp_path / mode, srv.url, auth="none", model="minimax-m4",
                cache_keepalive_idle_min_context=16000,
                pricing_per_token={"input": 1e-5, "cached_input": 1e-7, "output": 1e-5},
            )
            a = agent.Agent(h)
            a.start()
            a.add_user_context("seed " * 50000)
            a.meta.update(last_context_tokens=50000, last_cache_warm_at=time.time())
            a.save_meta()
            b = agent.Agent(h)
            assert b.start()

            r1 = keepalive.send_keepalive_ping(a, threading.Event(), mode="idle", transport=fake_ping)
            assert r1["ok"]
            expected = r1["ping_cost_usd"]
            if mode == "ping":
                r2 = keepalive.send_keepalive_ping(b, threading.Event(), mode="idle", transport=fake_ping)
                assert r2["ok"]
                expected += r2["ping_cost_usd"]
            else:
                assert b.submit("next")[0] == "replied"
            disk_meta = json.loads((a.state_dir / "meta.json").read_text(encoding="utf-8"))
            assert disk_meta["keepalive_cost_usd"] == pytest.approx(expected)
        finally:
            srv.close()


def test_failed_turn_clears_queued_steer_messages_from_agent(tmp_path, isolated_home, monkeypatch):
    from umivo.runtime import agent, providers

    def queue_on_last_empty(_body):
        assert ctl.send("unsent steer", mode="steer") == "queued"
        return []

    srv = FakeResponses([[], [], queue_on_last_empty, [say("ok")]])
    sd = session.create(tmp_path, interactive=True, overrides={
        "auth": "none", "api_base": srv.url, "provider": providers.RESPONSES,
    })
    ctl = control.Controller(sd, tmp_path)
    monkeypatch.setattr(session, "auto_titles", lambda: False)
    monkeypatch.setattr(agent, "RETRY_DELAY_S", 0)
    try:
        ctl.busy = True
        ctl.work("first", [])
        assert ctl.agent.meta["status"] == "error"
        assert not ctl.state()["queued_messages"]
        ctl.busy = True
        ctl.work("unrelated", [])
        assert len(srv.requests) == 4
        assert "unsent steer" not in json.dumps(srv.requests[-1]["input"])
    finally:
        ctl.close()
        srv.close()


def test_crash_during_single_tool_call_preserves_call_and_pairs_on_resume(tmp_path, isolated_home):
    import subprocess
    import sys

    from fakes import make_session
    from umivo.runtime import agent

    srv = FakeResponses([[call("bash", 1, command="echo executed >> marker")], [say("fine")]])
    try:
        h = make_session(tmp_path, srv.url)
        code = (
            "import os, sys\n"
            "from pathlib import Path\n"
            "from umivo.runtime import agent\n"
            "a = agent.Agent(Path(sys.argv[1]))\n"
            "a.start()\n"
            "orig = a.tool_bash\n"
            "def crash_after(args, k):\n"
            "    orig(args, k)\n"
            "    os._exit(67)\n"
            "a.tool_bash = crash_after\n"
            "a.submit('question')\n"
        )
        assert subprocess.run([sys.executable, "-c", code, str(h)], timeout=12, check=False).returncode == 67
        assert (tmp_path / "work" / "marker").read_text(encoding="utf-8").strip() == "executed"

        resumed = agent.Agent(h)
        assert resumed.start()
        assert resumed.submit("доделай")[0] == "replied"
        assert len(srv.requests) == 2
        first, continued = srv.requests
        assert first["prompt_cache_key"] and first["prompt_cache_key"] == continued["prompt_cache_key"]
        assert continued["input"][:len(first["input"])] == first["input"]
        assert "call_bash_1" in json.dumps(continued["input"])
        assert "доделай" in json.dumps(continued["input"], ensure_ascii=False)
        assert (tmp_path / "work" / "marker").read_text(encoding="utf-8").splitlines() == ["executed"]
    finally:
        srv.close()


def test_memory_survives_pre_turn_shell_reopen_and_deduplicates_across_windows(tmp_path, isolated_home, monkeypatch):
    from umivo import memory
    from umivo.runtime import providers

    monkeypatch.setattr(session, "auto_titles", lambda: False)
    session.set_trust(tmp_path, True)
    memory.command("add always-utf8", None)
    memory.command("project use-ruff", session.memory_project(tmp_path))

    # 1. `!command` before first turn + close + reopen must still inject global & project memory.
    srv1 = FakeResponses([[say("ok")]])
    sd1 = session.create(tmp_path, interactive=True, overrides={
        "auth": "none", "api_base": srv1.url, "provider": providers.RESPONSES,
    })
    c1 = control.Controller(sd1, tmp_path)
    try:
        assert c1.shell("echo shell-ok")["shared"]
        c1.close()
        c1 = control.Controller(sd1, tmp_path)
        assert c1.turn("question", [])
        wire = json.dumps(srv1.requests[0]["input"])
        assert "shell-ok" in wire and "always-utf8" in wire and "use-ruff" in wire
    finally:
        c1.close()
        srv1.close()

    # 2. Two open controllers on a fresh chat must inject initial context & memory exactly once.
    srv2 = FakeResponses([[say("ok")], [say("again")]])
    sd2 = session.create(tmp_path, interactive=True, overrides={
        "auth": "none", "api_base": srv2.url, "provider": providers.RESPONSES,
    })
    a = control.Controller(sd2, tmp_path)
    b = control.Controller(sd2, tmp_path)
    try:
        assert a.turn("question", [])
        assert b.turn("next", [])
        assert json.dumps(srv2.requests[1]["input"]).count("always-utf8") == 1
    finally:
        a.close()
        b.close()
        srv2.close()


def test_fork_preserves_worktree_project_and_recovers_corrupt_transcript_backup(tmp_path, isolated_home):
    from umivo import memory
    from umivo.runtime import agent

    main = tmp_path / "repo"
    wt = tmp_path / "wt"
    main.mkdir()
    wt.mkdir()
    session.set_trust(main, True)
    memory.command("project main-wt-note", session.memory_project(main))

    d_wt = session.create(wt, interactive=True, worktree={"project": str(main), "branch": "feature", "base": "main"})
    a = agent.Agent(d_wt)
    a.start()
    a.add_user_context("retained text")
    a.save_meta()
    a.close()
    branch_wt = session.fork(d_wt)
    assert "main-wt-note" in session.context_block(wt, chat_dir=branch_wt)

    # Corrupt transcript.json must fall back to .state/transcript.last_good.json on fork.
    (d_wt / "transcript.json").write_text("{", encoding="utf-8")
    branch_bak = session.fork(d_wt)
    assert "retained text" in (branch_bak / "transcript.json").read_text(encoding="utf-8")


def test_live_second_window_never_corrupts_inflight_and_already_open_window_repairs_after_crash(
    tmp_path, isolated_home,
):
    import subprocess
    import sys

    from fakes import make_session
    from umivo.runtime import agent

    # 1. Opening a second Agent while the first holds the session lock must not touch inflight.json or transcript.json.
    srv1 = FakeResponses([[call("bash", 1, command="echo one")], [say("ok")]])
    try:
        h1 = make_session(tmp_path / "live", srv1.url)
        a1 = agent.Agent(h1)
        a1.start()
        orig = a1.tool_bash
        seen = []

        def run_while_second_opens(args, k):
            inflight_p = a1.state_dir / "inflight.json"
            assert inflight_p.exists()
            b = agent.Agent(h1)
            b.start()
            seen.append((inflight_p.exists(), "function_call_output" in (h1 / "transcript.json").read_text()))
            b.close()
            return orig(args, k)

        a1.tool_bash = run_while_second_opens
        a1.submit("go")
        assert seen == [(True, False)]
        wire_calls = [x for x in srv1.requests[1]["input"] if x.get("call_id") == "call_bash_1"]
        assert [x["type"] for x in wire_calls] == ["function_call", "function_call_output"]
        assert "one" in str(wire_calls[1]["output"])
    finally:
        srv1.close()

    # 2. An already-open Agent syncing after another process crashes mid-tool must adopt inflight and pair calls.
    srv2 = FakeResponses([[call("bash", 1, command="echo executed > marker")], [say("fine")]])
    try:
        h2 = make_session(tmp_path / "open_before", srv2.url)
        already_open = agent.Agent(h2)
        already_open.start()
        code = (
            "import os, sys\n"
            "from pathlib import Path\n"
            "from umivo.runtime import agent\n"
            "a = agent.Agent(Path(sys.argv[1]))\n"
            "a.start()\n"
            "orig = a.tool_bash\n"
            "def tool(args, k):\n"
            "    orig(args, k)\n"
            "    os._exit(67)\n"
            "a.tool_bash = tool\n"
            "a.submit('question')\n"
        )
        assert subprocess.run([sys.executable, "-c", code, str(h2)], timeout=12, check=False).returncode == 67
        assert already_open.submit("continue")[0] == "replied"
        sent = srv2.requests[-1]["input"]
        assert any(x.get("type") == "function_call" and x.get("call_id") == "call_bash_1" for x in sent)
        assert any(x.get("type") == "function_call_output" and x.get("call_id") == "call_bash_1" for x in sent)
    finally:
        srv2.close()


def test_keepalive_shared_idle_limit_and_sync_reset_across_windows(tmp_path, isolated_home):
    import threading
    import time

    from fakes import make_session
    from umivo.runtime import agent, keepalive

    def fake_ping(*_args):
        body = {"status": "completed", "usage": {
            "input_tokens": 50000, "input_tokens_details": {"cached_tokens": 50000}, "output_tokens": 1,
        }}
        return 200, json.dumps(body).encode("utf-8")

    # 1. Shared max_idle_pings=1 across two open windows must fire at most 1 ping total.
    h1 = make_session(
        tmp_path / "limit", "http://127.0.0.1:1/v1", auth="none", model="minimax-m4",
        cache_keepalive_idle_min_context=16000,
        pricing_per_token={"input": 1e-5, "cached_input": 1e-7, "output": 1e-5},
    )
    a1 = agent.Agent(h1)
    a1.start()
    a1.add_user_context("seed " * 50000)
    a1.meta.update(last_context_tokens=50000, last_cache_warm_at=time.time())
    a1.save_meta()
    b1 = agent.Agent(h1)
    b1.start()
    sent = []

    def count_ping(*_args):
        sent.append(1)
        return fake_ping()

    for w in (a1, b1):
        w.cfg["cache_keepalive_max_idle_pings"] = 1
        if keepalive.IdleKeepAlive(w).eligible():
            keepalive.send_keepalive_ping(w, threading.Event(), mode="idle", transport=count_ping)
    assert len(sent) == 1

    # 2. After window B runs a new turn and clears idle_warming, window A's sync() must reset its stale budget.
    srv = FakeResponses([[say("ok")]])
    try:
        h2 = make_session(
            tmp_path / "reset", srv.url, auth="none", model="minimax-m4",
            cache_keepalive_idle_min_context=16000,
            pricing_per_token={"input": 1e-5, "cached_input": 1e-7, "output": 1e-5},
        )
        a2 = agent.Agent(h2)
        a2.start()
        a2.add_user_context("seed " * 50000)
        a2.meta.update(last_context_tokens=50000, last_cache_warm_at=time.time())
        a2.save_meta()
        assert keepalive.send_keepalive_ping(a2, threading.Event(), mode="idle", transport=fake_ping)["ok"]
        b2 = agent.Agent(h2)
        b2.start()
        assert b2.submit("next")[0] == "replied"
        assert not b2.meta.get("idle_warming")
        assert a2.sync()
        for w in (a2, b2):
            w.cfg.update(cache_keepalive_max_idle_pings=1, cache_keepalive_idle_min_context=500)
        assert keepalive.IdleKeepAlive(b2).eligible()
        assert keepalive.IdleKeepAlive(a2).eligible()
    finally:
        srv.close()


def test_full_rewind_restores_memory_and_clears_stale_interrupt_notes_on_rewind_and_branch(
    tmp_path, isolated_home, monkeypatch,
):
    from umivo import memory
    from umivo.runtime import agent, providers

    monkeypatch.setattr(session, "auto_titles", lambda: False)
    session.set_trust(tmp_path, True)
    memory.command("add global-pref", None)
    memory.command("project local-pref", session.memory_project(tmp_path))

    srv = FakeResponses([[say("ok")], [say("branch ok")], [say("rewound ok")], [say("reopened ok")]])
    sd = session.create(tmp_path, interactive=True, overrides={
        "auth": "none", "api_base": srv.url, "provider": providers.RESPONSES,
    })
    ctl = control.Controller(sd, tmp_path)
    try:
        assert ctl.turn("first question", [])
        with monkeypatch.context() as m:
            m.setattr(ctl.agent, "run_turn", lambda **kw: (_ for _ in ()).throw(agent.Cancelled()))
            assert not ctl.turn("second interrupted", [])
        assert any("interrupted" in n for n in ctl.agent.notes)

        # Branching before the interrupted turn must not carry the stale interrupt note.
        branch_dir = ctl.branch(0)
        b_ctl = control.Controller(branch_dir, tmp_path)
        try:
            assert b_ctl.turn("branch followup", [])
            b_wire = json.dumps(srv.requests[-1]["input"])
            assert "second interrupted" not in b_wire
            assert "interrupted your previous turn" not in b_wire
        finally:
            b_ctl.close()

        # Full rewind clears stale interrupt notes and restores memory/environment both live and after reopen.
        ctl.rewind(0, "conversation")
        assert not ctl.agent.items
        assert ctl.turn("fresh after rewind", [])
        w1 = json.dumps(srv.requests[-1]["input"])
        assert "global-pref" in w1 and "local-pref" in w1 and "<environment>" in w1
        assert "interrupted your previous turn" not in w1

        ctl.rewind(0, "conversation")
        reopened = control.Controller(sd, tmp_path)
        try:
            assert reopened.turn("fresh after reopen", [])
            w2 = json.dumps(srv.requests[-1]["input"])
            assert "global-pref" in w2 and "local-pref" in w2 and "<environment>" in w2
        finally:
            reopened.close()
    finally:
        ctl.close()
        srv.close()


def test_idle_keepalive_aborts_before_wire_after_remote_rewind_and_blocks_overlapping_pings(tmp_path, isolated_home):
    """Idle keepalive must verify disk freshness before sending (never sending deleted history after another
    window rewound) and atomically reserve budget/slots so overlapping pings from two windows respect max_idle_pings."""
    import threading
    import time
    from fakes import make_session
    from umivo.runtime import agent, keepalive

    def fake_ping(*_args):
        return 200, json.dumps({
            "status": "completed",
            "usage": {"input_tokens": 50000, "input_tokens_details": {"cached_tokens": 50000}, "output_tokens": 1},
        }).encode()

    # 1. Remote rewind in window A must block window B from sending deleted history even without b.sync().
    h1 = make_session(
        tmp_path / "rewind_ka", "http://127.0.0.1:1/v1", auth="none", model="minimax-m4",
        cache_keepalive_idle_min_context=16000,
        pricing_per_token={"input": 1e-5, "cached_input": 1e-7, "output": 1e-5},
    )
    a1 = agent.Agent(h1)
    a1.start()
    a1.add_user_context("seed " * 50000)
    a1.meta.update(last_context_tokens=50000, last_cache_warm_at=time.time())
    a1.save_meta()

    b1 = agent.Agent(h1)
    assert b1.start()
    assert keepalive.IdleKeepAlive(b1).eligible()
    a1.rewind_to(0)
    a1.save_transcript()
    a1.save_meta()
    assert not keepalive.IdleKeepAlive(b1).eligible()
    sent_bodies = []
    res_stale = keepalive.send_keepalive_ping(
        b1, threading.Event(), mode="idle",
        transport=lambda url, hdrs, body, ev: (sent_bodies.append(body), fake_ping())[1],
    )
    assert res_stale["ok"] is False and res_stale["stop_reason"] == "stale"
    assert sent_bodies == []

    # 2. Overlapping pings (re-entrant AND multithreaded) must respect max_idle_pings=1 and release lease on failure.
    h2 = make_session(
        tmp_path / "overlap_ka", "http://127.0.0.1:1/v1", auth="none", model="minimax-m4",
        cache_keepalive_idle_min_context=16000,
        pricing_per_token={"input": 1e-5, "cached_input": 1e-7, "output": 1e-5},
    )
    a2 = agent.Agent(h2)
    a2.start()
    a2.add_user_context("seed " * 50000)
    a2.meta.update(last_context_tokens=50000, last_cache_warm_at=time.time())
    a2.save_meta()
    b2 = agent.Agent(h2)
    b2.start()
    for w in (a2, b2):
        w.cfg["cache_keepalive_max_idle_pings"] = 1

    # Re-entrant overlapping call on same thread
    sent = []

    def reentrant_req(*_args):
        sent.append(1)
        if len(sent) == 1:
            r_inner = keepalive.send_keepalive_ping(b2, threading.Event(), mode="idle", transport=reentrant_req)
            assert r_inner["ok"] is False and r_inner["stop_reason"] == "max_pings"
        return fake_ping()

    r_outer = keepalive.send_keepalive_ping(a2, threading.Event(), mode="idle", transport=reentrant_req)
    assert r_outer["ok"] is True
    assert len(sent) == 1
    assert not (a2.state_dir / "keepalive_leases.json").exists()

    # Multithreaded concurrent overlapping calls
    h3 = make_session(
        tmp_path / "mt_overlap_ka", "http://127.0.0.1:1/v1", auth="none", model="minimax-m4",
        cache_keepalive_idle_min_context=16000,
        pricing_per_token={"input": 1e-5, "cached_input": 1e-7, "output": 1e-5},
    )
    a3 = agent.Agent(h3)
    a3.start()
    a3.add_user_context("seed " * 50000)
    a3.meta.update(last_context_tokens=50000, last_cache_warm_at=time.time())
    a3.save_meta()
    b3 = agent.Agent(h3)
    b3.start()
    for w in (a3, b3):
        w.cfg["cache_keepalive_max_idle_pings"] = 1

    entered = threading.Event()
    release = threading.Event()
    mt_sent = []

    def slow_req(*_args):
        mt_sent.append(1)
        entered.set()
        release.wait(timeout=5.0)
        return fake_ping()

    out_a: list[dict] = []
    t = threading.Thread(target=lambda: out_a.append(
        keepalive.send_keepalive_ping(a3, threading.Event(), mode="idle", transport=slow_req)
    ))
    t.start()
    assert entered.wait(timeout=5.0)
    res_b = keepalive.send_keepalive_ping(b3, threading.Event(), mode="idle", transport=slow_req)
    release.set()
    t.join(timeout=5.0)
    assert res_b["ok"] is False and res_b["stop_reason"] == "max_pings"
    assert len(mt_sent) == 1 and out_a and out_a[0]["ok"] is True


def test_corrupt_meta_and_inflight_do_not_block_session_open(tmp_path, isolated_home):
    """Damaged .state/meta.json or .state/inflight.json must not raise JSONDecodeError when opening a session."""
    from fakes import make_session
    from umivo.runtime import agent

    h = make_session(tmp_path, "http://127.0.0.1:1/v1", auth="none")
    a = agent.Agent(h)
    a.start()
    a.add_user_context("kept history entry")
    a.save_meta()

    (a.state_dir / "inflight.json").write_text('{"items":', encoding="utf-8")
    b = agent.Agent(h)
    assert b.start() and b.items == a.items
    assert not (a.state_dir / "inflight.json").exists()

    (a.state_dir / "meta.json").write_text('{"turn":', encoding="utf-8")
    c = agent.Agent(h)
    assert c.start() and "kept history entry" in str(c.items)


def test_second_tool_crash_recovers_in_already_open_second_window(tmp_path, isolated_home):
    """If window B opened while window A was executing tool #2 (after mid-turn checkpoint unlinked inflight.json)
    and A hard-crashes, B.submit() must repair the unpaired tool #2 call before calling the API."""
    import subprocess
    import sys
    import time
    from fakes import make_session
    from umivo.runtime import agent

    srv = FakeResponses([[call("bash", 1, command="echo one"), call("bash", 2, command="echo two")], [say("ok")]])
    try:
        h = make_session(tmp_path, srv.url)
        code = (
            "import os, time, sys\n"
            "from pathlib import Path\n"
            "from umivo.runtime import agent\n"
            "h = Path(sys.argv[1])\n"
            "a = agent.Agent(h)\n"
            "a.start()\n"
            "orig = a.tool_bash\n"
            "def tool(args, k):\n"
            "    if k == 2:\n"
            "        (h / 'ready').touch()\n"
            "        for _ in range(500):\n"
            "            if (h / 'finish').exists(): os._exit(67)\n"
            "            time.sleep(0.01)\n"
            "        os._exit(68)\n"
            "    return orig(args, k)\n"
            "a.tool_bash = tool\n"
            "a.submit('question')\n"
        )
        with subprocess.Popen([sys.executable, "-c", code, str(h)]) as proc:
            for _ in range(400):
                if (h / "ready").exists():
                    break
                time.sleep(0.01)
            assert (h / "ready").exists()
            b = agent.Agent(h)
            assert b.start()
            (h / "finish").touch()
            assert proc.wait(timeout=8) == 67
        assert b.submit("continue")[0] == "replied"
        wire = srv.requests[-1]["input"]
        assert any(x.get("call_id") == "call_bash_2" and x.get("type") == "function_call_output" for x in wire)
    finally:
        srv.close()


def test_compaction_preserves_memory_after_initial_shell_and_remote_rewind_restores_memory(
    tmp_path, isolated_home, monkeypatch,
):
    """Compacting a chat that started with `!command` must preserve `<context>` (long-term memory), and a full
    rewind in window A must re-enable memory injection when window B sends the next turn."""
    from umivo import memory
    from umivo.runtime import providers

    monkeypatch.setattr(session, "auto_titles", lambda: False)
    session.set_trust(tmp_path, True)
    memory.command("add global-preference", None)
    memory.command("project local-preference", session.memory_project(tmp_path))

    # 1. Compaction after `!command` preserves both global and project memory across rolling compactions.
    srv1 = FakeResponses([
        [say("work " + "y" * 6000)],
        [say("short summary 1")],
        [say("finished 1 " + "w" * 6000)],
        [say("short summary 2")],
        [say("finished 2")],
    ])
    d1 = session.create(tmp_path, interactive=True, overrides={
        "auth": "none", "api_base": srv1.url, "provider": providers.RESPONSES,
    })
    c1 = control.Controller(d1, tmp_path)
    try:
        assert c1.shell("echo hi")["shared"]
        assert c1.turn("first " + "x" * 12000, [])
        assert "local-preference" in str(srv1.requests[0]["input"])
        c1.agent.cfg["compaction"] = {"enabled": True, "threshold_tokens": 1000, "keep_recent_tokens": 200}
        assert c1.turn("new " + "z" * 1200, [])
        w1 = str(srv1.requests[-1]["input"])
        assert "short summary 1" in w1 and "global-preference" in w1 and "local-preference" in w1
        # Second rolling compaction must also preserve the context block now anchored at item 0.
        assert c1.turn("third " + "q" * 1200, [])
        w2 = str(srv1.requests[-1]["input"])
        assert "short summary 2" in w2 and "global-preference" in w2 and "local-preference" in w2
    finally:
        c1.close()
        srv1.close()

    # 2. Remote rewind in window A must re-arm memory injection for already-open window B.
    srv2 = FakeResponses([[say("ok")], [say("after remote rewind")]])
    d2 = session.create(tmp_path, interactive=True, overrides={
        "auth": "none", "api_base": srv2.url, "provider": providers.RESPONSES,
    })
    a_ctl = control.Controller(d2, tmp_path)
    try:
        assert a_ctl.turn("first question", [])
        b_ctl = control.Controller(d2, tmp_path)
        try:
            a_ctl.rewind(0, "conversation")
            assert not a_ctl.agent.items
            assert b_ctl.turn("second question", [])
            wire = str(srv2.requests[-1]["input"])
            assert "global-preference" in wire and "local-preference" in wire and "<environment>" in wire
        finally:
            b_ctl.close()
    finally:
        a_ctl.close()
        srv2.close()


def test_queued_steer_message_survives_crash_before_next_model_call(tmp_path, isolated_home):
    """A queued follow-up delivered between tool execution and the next model call must be persisted to
    transcript.json before `model_call`, so a crash never leaves it only in journal.jsonl."""
    import subprocess
    import sys
    from fakes import make_session
    from umivo.runtime import agent

    srv = FakeResponses([[call("bash", 1, command="echo done")], [say("fine")], [say("ok")]])
    try:
        h = make_session(tmp_path, srv.url)
        code = (
            "import os, sys\n"
            "from pathlib import Path\n"
            "from umivo.runtime import agent\n"
            "a = agent.Agent(Path(sys.argv[1]))\n"
            "a.start()\n"
            "def observe(kind, **fields):\n"
            "    if kind == 'tool_end': a.queue_message('followup-marker')\n"
            "    if kind == 'model_call' and fields.get('turn') == 2: os._exit(67)\n"
            "a.observe = observe\n"
            "a.submit('first')\n"
        )
        assert subprocess.run([sys.executable, "-c", code, str(h)], timeout=10, check=False).returncode == 67
        b = agent.Agent(h)
        assert b.start()
        assert "followup-marker" in (b.log_dir / "journal.jsonl").read_text(encoding="utf-8")
        assert b.submit("continue")[0] == "replied"
        assert "followup-marker" in str(srv.requests[-1]["input"])
    finally:
        srv.close()


def test_keepalive_stops_on_remote_model_switch_and_records_cost_under_session_lock(tmp_path, isolated_home):
    """Switching model in window A must prevent window B from warming the old model (both before and after sync),
    and a billable idle ping finishing while another window holds session.lock must still persist keepalive spend."""
    import contextlib
    import threading
    import time
    from fakes import make_session
    from umivo.runtime import agent, keepalive

    def fake_ping(*_args):
        return 200, json.dumps({
            "status": "completed",
            "usage": {"input_tokens": 50000, "input_tokens_details": {"cached_tokens": 50000}, "output_tokens": 1},
        }).encode()

    # 1. Model switch in window A invalidates keepalive in window B both before and after b.sync().
    h1 = make_session(
        tmp_path / "model_switch", "http://127.0.0.1:1/v1", auth="none", model="minimax-m4",
        cache_keepalive_idle_min_context=16000,
        pricing_per_token={"input": 1e-5, "cached_input": 1e-7, "output": 1e-5},
    )
    a1 = agent.Agent(h1)
    a1.start()
    a1.add_user_context("seed " * 50000)
    a1.meta.update(last_context_tokens=50000, last_cache_warm_at=time.time())
    a1.save_meta()
    b1 = agent.Agent(h1)
    b1.start()
    c1 = control.Controller(h1, tmp_path / "model_switch")
    try:
        c1.configure("model", "gpt-6.3-astra")
        assert c1.agent.meta["last_cache_warm_at"] == 0.0
    finally:
        c1.close()

    # Before sync: keepalive must detect stale disk config and refuse to send to minimax-m4.
    assert not keepalive.IdleKeepAlive(b1).eligible()
    r_pre = keepalive.send_keepalive_ping(b1, threading.Event(), mode="idle", transport=fake_ping)
    assert r_pre["ok"] is False and r_pre["stop_reason"] == "stale"

    # After sync: b1 reloads the new model and cleared warm timestamp.
    assert b1.sync()
    assert b1.cfg["model"] == "gpt-6.3-astra"
    assert b1.meta["last_cache_warm_at"] == 0.0
    assert not keepalive.IdleKeepAlive(b1).eligible()

    # 2. If another window acquires session.lock while a billable idle ping is in flight,
    # meta.json must still record keepalive_pings=1 and keepalive_cost_usd > 0, and a subsequent
    # save_meta() from the other window must not overwrite that spend back to 0.
    h2 = make_session(
        tmp_path / "lock_cost", "http://127.0.0.1:1/v1", auth="none", model="minimax-m4",
        cache_keepalive_idle_min_context=16000,
        pricing_per_token={"input": 1e-5, "cached_input": 1e-7, "output": 1e-5},
    )
    a2 = agent.Agent(h2)
    a2.start()
    a2.add_user_context("seed " * 50000)
    a2.meta.update(last_context_tokens=50000, last_cache_warm_at=time.time())
    a2.save_meta()
    b2 = agent.Agent(h2)
    b2.start()
    with contextlib.ExitStack() as stack:
        def locked_transport(*_args):
            stack.enter_context(b2._session_lock())
            return fake_ping()
        r_lock = keepalive.send_keepalive_ping(a2, threading.Event(), mode="idle", transport=locked_transport)
    assert r_lock["ok"] is False and r_lock["stop_reason"] == "stale"
    m_after_ping = json.loads((a2.state_dir / "meta.json").read_text(encoding="utf-8"))
    assert m_after_ping.get("keepalive_pings") == 1
    assert m_after_ping.get("keepalive_cost_usd", 0.0) > 0.0
    b2.save_meta()
    m_after_b = json.loads((a2.state_dir / "meta.json").read_text(encoding="utf-8"))
    assert m_after_b.get("keepalive_pings") == 1
    assert m_after_b.get("keepalive_cost_usd") == m_after_ping["keepalive_cost_usd"]


def test_compaction_pending_and_claude_cache_breakpoints_persist_across_restart(tmp_path, isolated_home):
    """`_compaction_pending` and `request_ends` must persist in meta.json across restarts so rejected summaries
    never re-compact twice and Claude Chat Completions cache_control breakpoints stay aligned."""
    from fakes import make_session
    from test_memory_audit_fixes import _ScriptedResponses, _user
    from umivo.runtime import agent, providers

    # 1. Compaction pending persists across restart: 400 on compacted transcript reverts once without re-compacting.
    srv = _ScriptedResponses([
        [say("Short summary")],
        (400, {"error": {"type": "invalid_request_error", "message": "consecutive user messages rejected"}}),
        [say("Recovered")],
        [say("extra")],
    ])
    try:
        h = make_session(
            tmp_path / "compact_restart", srv.url, model="deepseek-v4.1-flash-1214", max_turns=5,
            compaction={"enabled": True, "threshold_tokens": 1500, "keep_recent_tokens": 200},
        )
        a = agent.Agent(h)
        a.start()
        a.items = [_user("old " + "x" * 12000), say("work " + "y" * 4000), _user("latest")]
        a.save_transcript()
        assert a.compact_context()
        a.close()
        a2 = agent.Agent(h)
        assert a2.start()
        assert a2._compaction_pending is True
        status, _ = a2.run_turn(interactive=True)
        assert status == "replied"
        assert len(srv.requests) == 3
    finally:
        srv.close()

    # 2. Claude Chat Completions `request_ends` breakpoints persist across restart.
    h_cc = make_session(
        tmp_path / "claude_cache_pts", "https://openrouter.ai/api/v1",
        model="anthropic/claude-sonnet-4", provider=providers.CHAT,
    )
    ac = agent.Agent(h_cc)
    ac.start()
    ac.items = [{"role": "user", "content": "prior"}]
    ac.request_ends = [len(ac.provider.body(ac)["messages"])]
    ac.items.extend([{"role": "assistant" if i % 2 == 0 else "user", "content": str(i)} for i in range(26)])
    ac.save_transcript()
    ac.save_meta()

    def marked(w):
        return [i for i, m in enumerate(w.provider.body(w)["messages"]) if "cache_control" in str(m)]

    before = marked(ac)
    assert len(before) == 3
    bc = agent.Agent(h_cc)
    assert bc.start()
    assert marked(bc) == before


def test_cross_window_configure_preserves_counts_and_other_window_model_changes(tmp_path, isolated_home):
    """Configuring one window must sync newer meta.json stats/session_id and reload merged config.json so neither
    counters nor another window's model selection are lost or desynchronized."""
    from fakes import make_session

    # 1. Window Y configuring model after window X ran a turn must not reset model_calls/tokens/session_id.
    srv = FakeResponses([[say("ok")]])
    h1 = make_session(tmp_path / "counts", srv.url)
    x1 = control.Controller(h1, tmp_path / "counts")
    y1 = control.Controller(h1, tmp_path / "counts")
    try:
        assert x1.agent.submit("first")[0] == "replied"
        meta_path = x1.agent.state_dir / "meta.json"
        before = json.loads(meta_path.read_text(encoding="utf-8"))
        y1.configure("model", "gpt-6.3-astra")
        after = json.loads(meta_path.read_text(encoding="utf-8"))
        assert after["model_calls"] == before["model_calls"] == 1
        assert after["input_tokens"] == before["input_tokens"]
        assert after["session_id"] == before["session_id"]
    finally:
        x1.close()
        y1.close()
        srv.close()

    # 2. Window X switches model, window Y edits another setting -> Y must reflect X's model too.
    h2 = make_session(tmp_path / "settings", "http://127.0.0.1:1/v1", auth="none", model="minimax-m4")
    x2 = control.Controller(h2, tmp_path / "settings")
    y2 = control.Controller(h2, tmp_path / "settings")
    try:
        x2.configure("model", "gpt-6.3-astra")
        y2.configure("progress_updates", True)
        y2.agent.sync()
        assert json.loads((h2 / "config.json").read_text(encoding="utf-8"))["model"] == "gpt-6.3-astra"
        assert y2.agent.cfg["model"] == "gpt-6.3-astra"
        assert y2.agent.cfg["progress_updates"] is True
    finally:
        x2.close()
        y2.close()


def test_double_crash_during_inflight_recovery_preserves_unfinished_tool_call(tmp_path, isolated_home):
    """If the harness crashes mid-tool AND a second startup crashes during start() before save_transcript() runs,
    inflight.json must remain on disk so the third startup still recovers and pairs the tool call."""
    import subprocess
    import sys
    from fakes import make_session
    from umivo.runtime import agent

    srv = FakeResponses([[call("bash", 1, command="echo executed > marker")], [say("ok")]])
    try:
        h = make_session(tmp_path, srv.url)
        prefix = (
            "import os, sys\n"
            "from pathlib import Path\n"
            "from umivo.runtime import agent\n"
            "a = agent.Agent(Path(sys.argv[1]))\n"
        )
        first = prefix + (
            "a.start()\n"
            "orig = a.tool_bash\n"
            "def tool(args, k):\n"
            "    orig(args, k)\n"
            "    os._exit(67)\n"
            "a.tool_bash = tool\n"
            "a.submit('first')\n"
        )
        second = prefix + "a.load_config = lambda: os._exit(68)\na.start()\n"
        for code, rc in ((first, 67), (second, 68)):
            assert subprocess.run([sys.executable, "-c", code, str(h)], timeout=10, check=False).returncode == rc
        assert (tmp_path / "work" / "marker").read_text(encoding="utf-8").strip() == "executed"
        assert (h / ".state" / "inflight.json").is_file()
        b = agent.Agent(h)
        assert b.start()
        assert not (h / ".state" / "inflight.json").exists()
        assert b.submit("next")[0] == "replied"
        assert "call_bash_1" in str(srv.requests[-1]["input"])
    finally:
        srv.close()


def test_keepalive_respects_disk_disable_without_sync(tmp_path, isolated_home):
    """Setting cache_keepalive_max_idle_pings=0 in config.json on disk must immediately stop an already-open
    Agent instance from warming the cache even before sync()."""
    import threading
    import time
    from fakes import make_session
    from umivo.runtime import agent, keepalive

    h = make_session(
        tmp_path, "http://127.0.0.1:1/v1", auth="none", model="minimax-m4",
        cache_keepalive_idle_min_context=16000,
        pricing_per_token={"input": 1e-5, "cached_input": 1e-7, "output": 1e-5},
    )
    a = agent.Agent(h)
    a.start()
    a.add_user_context("seed " * 50000)
    a.meta.update(last_context_tokens=50000, last_cache_warm_at=time.time())
    a.save_meta()
    assert keepalive.IdleKeepAlive(a).eligible()

    cfg = json.loads((h / "config.json").read_text(encoding="utf-8"))
    cfg["cache_keepalive_max_idle_pings"] = 0
    session._atomic_write_json(h / "config.json", cfg)

    assert not keepalive.IdleKeepAlive(a).eligible()
    sent = []
    res = keepalive.send_keepalive_ping(
        a, threading.Event(), mode="idle",
        transport=lambda *args: (sent.append(1), (200, b"{}"))[1],
    )
    assert res["ok"] is False and res["stop_reason"] == "max_pings"
    assert sent == []


def test_full_rewind_then_shell_restores_memory_and_branch_recomputes_plan_mode(
    tmp_path, isolated_home, monkeypatch,
):
    """After a full rewind + `!command`, the next turn must still inject global/project memory and environment;
    branching to before Plan Mode was announced must re-announce Plan Mode in the new branch."""
    from umivo import memory
    from umivo.runtime import providers
    from umivo.runtime.permissions import PLAN_MODE_PROMPT

    monkeypatch.setattr(session, "auto_titles", lambda: False)
    session.set_trust(tmp_path, True)
    memory.command("add global-note", None)
    memory.command("project project-note", session.memory_project(tmp_path))

    srv = FakeResponses([[say("ok")], [say("after rewind shell")], [say("in plan")], [say("branched plan")]])
    d = session.create(tmp_path, interactive=True, overrides={
        "auth": "none", "api_base": srv.url, "provider": providers.RESPONSES,
    })
    c = control.Controller(d, tmp_path)
    try:
        assert c.turn("first question", [])
        assert "global-note" in str(srv.requests[0]["input"])

        # 1. Full rewind -> `!command` -> new message must re-inject global/project memory and <environment>.
        c.rewind(0, "conversation")
        assert not c.agent.items
        assert c.shell("echo test")["shared"]
        assert c.turn("new question", [])
        w_mem = str(srv.requests[-1]["input"])
        assert "global-note" in w_mem and "project-note" in w_mem and "<environment>" in w_mem

        # 2. Enable plan_mode on turn 2, then branch after turn 1 (before PLAN_MODE_PROMPT) -> branch must announce it.
        c.configure("plan_mode", True)
        assert c.turn("plan turn", [])

        def has_plan_prompt() -> bool:
            return any(
                PLAN_MODE_PROMPT in block.get("text", "")
                for it in srv.requests[-1]["input"]
                for block in (it.get("content") if isinstance(it.get("content"), list) else [])
                if isinstance(block, dict)
            )

        assert has_plan_prompt()
        branch_dir = c.branch(0)
        b = control.Controller(branch_dir, tmp_path)
        try:
            assert b.agent.cfg["plan_mode"] is True
            assert b.turn("new branch turn", [])
            assert has_plan_prompt()
        finally:
            b.close()
    finally:
        c.close()
        srv.close()


# ---- Cache Audit Round 9 Regressions ------------------------------------------------------------------------------- #
def test_flash_compaction_stays_on_chat_completions_with_identical_prefix(tmp_path, monkeypatch):
    """DeepSeek Flash (effort=none on Umivo Responses) runs normal turns on /v1/chat/completions;
    Cache-Safe Fork compaction MUST stay on /v1/chat/completions with the exact same prefix and thinking=disabled."""
    from umivo.runtime import providers

    monkeypatch.setenv("UMIVO_API_KEY", "test-flash-key")
    h = make_session(
        tmp_path, "https://umivo.pro/v1",
        model="deepseek-v4.1-flash-1214", auth="api_key", api_key_env="UMIVO_API_KEY",
        reasoning_effort="none", browser=False,
        compaction={"enabled": True, "keep_recent_tokens": 50},
    )
    ag = runtime.Agent(h)
    ag.start()
    ag.log_to_stderr = False
    ag.items = [
        ag.provider.user([{"type": "input_text", "text": "Build module A " + ("x" * 600)}]),
        say("Done with module A " + ("y" * 600)),
        ag.provider.user([{"type": "input_text", "text": "Now add tests"}]),
        say("Tests added."),
    ]
    seen: list[tuple[str, dict]] = []

    def fake_post(req_ag, url, headers, body, read_stream):
        seen.append((url, copy.deepcopy(body)))
        text_out = "## Goal\nSummary of module A." if getattr(req_ag, "_compacting", False) else "ok"
        return {
            "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": text_out}}],
            "usage": {"prompt_tokens": 500, "prompt_cache_hit_tokens": 450, "completion_tokens": 20},
        }

    monkeypatch.setattr(providers, "_post", fake_post)
    try:
        ag.call_model()
        assert ag.compact_context(force=True) is True
    finally:
        ag.close()

    assert len(seen) == 2
    assert seen[0][0].endswith("/chat/completions")
    assert seen[1][0].endswith("/chat/completions")
    assert seen[0][1]["thinking"] == seen[1][1]["thinking"] == {"type": "disabled"}
    assert seen[0][1]["prompt_cache_key"] == seen[1][1]["prompt_cache_key"]
    # Compaction fork messages[:-1] must be an exact prefix of the normal turn's messages.
    compact_prefix = seen[1][1]["messages"][:-1]
    assert len(compact_prefix) >= 2
    assert seen[0][1]["messages"][:len(compact_prefix)] == compact_prefix


def test_chat_compaction_bridges_only_final_fork_prompt_preserving_cached_prefix():
    """Chat.body() during compaction must NOT splice synthetic 'Done.' messages into earlier tool->user boundaries;
    it may only bridge right before the final compaction fork prompt."""
    from types import SimpleNamespace
    from umivo.runtime import providers
    from umivo.runtime.compaction import SummaryRequest

    items = [
        {"role": "user", "content": "step 1"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "bash", "arguments": '{"command":"ls"}'}}
        ]},
        {"role": "tool", "tool_call_id": "c1", "content": "file.py"},
        {"role": "user", "content": "[harness] turn 2 note"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "c2", "type": "function", "function": {"name": "bash", "arguments": '{"command":"pwd"}'}}
        ]},
        {"role": "tool", "tool_call_id": "c2", "content": "/repo"},
    ]
    base_ag = SimpleNamespace(
        cfg={"model": "deepseek-v4.1-flash-1214", "api_base": "https://umivo.pro/v1", "stream": True},
        meta={"session_id": "sess-bridge-1"},
        prompt="You are a coding agent.",
        tools=runtime.tool_specs("u1"),
        items=list(items),
        request_ends=[],
        _compacting=False,
    )
    chat = providers.Chat()
    normal_msgs = chat.body(base_ag)["messages"]

    base_ag._compacting = True
    fork_req = SummaryRequest(base_ag)
    fork_req.items = [*items, {"role": "user", "content": "[harness] Context compaction checkpoint."}]
    compact_msgs = chat.body(fork_req)["messages"]

    # Earlier prefix is 100% identical (no synthetic 'Done.' inserted at earlier tool->user boundary).
    assert compact_msgs[:len(normal_msgs)] == normal_msgs
    # Only a single bridge assistant message is appended right before the final fork prompt.
    assert compact_msgs[len(normal_msgs):] == [
        {"role": "assistant", "content": "Done."},
        {"role": "user", "content": "[harness] Context compaction checkpoint."},
    ]


def test_compaction_cache_fork_preserves_video_read_when_video_in_kept_tail():
    """When a video attachment sits only in kept_tail (not prefix[:cut]), a Cache-Safe Fork SummaryRequest
    must retain the video_read tool in body['tools'] to match the live request prefix."""
    from types import SimpleNamespace
    from umivo.runtime import providers
    from umivo.runtime.compaction import SummaryRequest

    full_items = [
        {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "early text"}]},
        {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "early reply"}]},
        {"type": "message", "role": "user", "content": [
            {"type": "input_text", "text": "watch this"},
            {"type": "input_video_reference", "execution": "client", "video_id": ("a" * 32) + ".mp4"},
        ]},
    ]
    ag = SimpleNamespace(
        cfg={"model": "gpt-6.3-astra", "api_base": "https://umivo.pro/v1", "reasoning_effort": "medium"},
        meta={"session_id": "sess-vid-1"},
        prompt="You are a coding agent.",
        tools=runtime.tool_specs("u1"),
        items=full_items,
        request_ends=[],
        _compacting=True,
    )
    req = SummaryRequest(ag)
    req.items = [*full_items[:2], {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "summarize"}]}]

    resp_prov = providers.Responses()
    fork_body = resp_prov.body(req, plan=False)
    assert any(t.get("type") == "video_read" for t in fork_body["tools"])

    # Non-fork fallback with tools=[] must NOT re-inject video_read.
    req._cache_fork = False
    req.tools = []
    fallback_body = resp_prov.body(req, plan=False)
    assert fallback_body["tools"] == []


def test_prefix_cache_active_survives_idle_ttl_gap_and_subthreshold_prompts(tmp_path):
    """Cold misses caused by idle TTL expiry or sub-threshold prompts must never disable cache protection."""
    ag = runtime.Agent(tmp_path / "warm_guard")
    ag.cfg.update(model="deepseek-v4.1-flash-1214", provider="openai-responses")
    ag.journal = lambda *a, **kw: None

    # Turn 1: cold start (15k tokens).
    ag.account({"usage": {"input_tokens": 15000, "output_tokens": 50,
                          "input_tokens_details": {"cached_tokens": 0}}})
    assert ag.meta["warm_cache_misses"] == 0
    assert ag._prefix_cache_active() is True

    # Idle gap > 300s TTL -> Turn 2 misses because cache expired, NOT because endpoint is uncached!
    ag.meta["last_cache_warm_at"] = time.time() - 600.0
    ag.account({"usage": {"input_tokens": 18000, "output_tokens": 50,
                          "input_tokens_details": {"cached_tokens": 0}}})
    assert ag.meta["cache_misses"] == 2
    assert ag.meta["warm_cache_misses"] == 0
    assert ag._prefix_cache_active() is True

    # Two tiny prompts (<1000 tokens) within TTL also do not mark caching broken.
    ag2 = runtime.Agent(tmp_path / "tiny")
    ag2.cfg.update(model="deepseek-v4.1-flash-1214", provider="openai-responses")
    ag2.journal = lambda *a, **kw: None
    for _ in range(4):
        ag2.account({"usage": {"input_tokens": 300, "output_tokens": 10,
                               "input_tokens_details": {"cached_tokens": 0}}})
    assert ag2.meta["warm_cache_misses"] == 0
    assert ag2._prefix_cache_active() is True

    # Two consecutive warm misses (>=1000 tokens within TTL) DO mark caching inactive, and a hit resets it.
    ag.account({"usage": {"input_tokens": 19000, "output_tokens": 50,
                          "input_tokens_details": {"cached_tokens": 0}}})
    assert ag.meta["warm_cache_misses"] == 1 and ag._prefix_cache_active() is True
    ag.account({"usage": {"input_tokens": 20000, "output_tokens": 50,
                          "input_tokens_details": {"cached_tokens": 0}}})
    assert ag.meta["warm_cache_misses"] == 2 and ag._prefix_cache_active() is False
    ag.account({"usage": {"input_tokens": 21000, "output_tokens": 50,
                          "input_tokens_details": {"cached_tokens": 18000}}})
    assert ag.meta["warm_cache_misses"] == 0 and ag._prefix_cache_active() is True


def test_add_user_context_persists_meta_so_keepalive_does_not_go_stale(tmp_path):
    """add_user_context() must save meta.json alongside transcript.json so transcript_sha stays in sync."""
    from umivo.runtime import keepalive

    h = make_session(tmp_path, "http://127.0.0.1:9", model="minimax-m4", auth="none")
    ag = runtime.Agent(h)
    ag.start()
    ag.items = [ag.provider.user([{"type": "input_text", "text": "hello"}])]
    ag.meta["last_context_tokens"] = 30000
    ag.meta["last_cache_warm_at"] = time.time()
    ag.save_transcript()
    ag.save_meta()

    ag.add_user_context("$ echo hi\nhi")
    disk_meta = json.loads((h / ".state" / "meta.json").read_text(encoding="utf-8"))
    assert disk_meta["transcript_sha"] == ag.transcript_sha

    res = keepalive.send_keepalive_ping(
        ag, threading.Event(), mode="idle",
        transport=lambda *args: (200, json.dumps({
            "id": "k1", "status": "completed", "output": [say(".")],
            "usage": {"input_tokens": 30000, "input_tokens_details": {"cached_tokens": 29000}, "output_tokens": 2},
        }).encode()),
    )
    assert res["ok"] is True and res.get("stop_reason") is None


def test_keepalive_ttl_isolation_minimax_effort_none_headers_google_auth_and_inflight_elapsed(tmp_path, monkeypatch):
    """Verify TTL does not leak cache_ttl='1h' to non-Claude models, presence timeout > ping1 delay,
    MiniMax effort='none' stays 'none', User-Agent and auth='google' work, and InFlightKeepAlive subtracts warm age."""
    from umivo.runtime import auth as auth_mod, keepalive

    # 1. cache_ttl='1h' applies ONLY to Anthropic/Claude, never DeepSeek/MiniMax/GPT.
    assert keepalive.estimated_ttl_s({"provider": "openai-responses", "model": "deepseek-v4.1-flash-1214", "cache_ttl": "1h"}) == 300
    assert keepalive.estimated_ttl_s({"provider": "openai-responses", "model": "minimax-m4", "cache_ttl": "1h"}) == 300
    assert keepalive.estimated_ttl_s({"provider": "openai-responses", "model": "gpt-6.3-astra", "cache_ttl": "1h"}) == 1800
    assert keepalive.estimated_ttl_s({"provider": "anthropic", "model": "claude-opus-4-6", "cache_ttl": "1h"}) == 3600
    assert keepalive.estimated_ttl_s({"provider": "openai-chat", "model": "anthropic/claude-opus-4-6", "cache_ttl": "1h"}) == 3600

    # 2. Default presence timeout strictly exceeds Ping #1 interval for both MiniMax (210s) and GPT-6.3 (900s).
    for model in ("minimax-m4", "gpt-6.3-astra", "deepseek-v4.1-flash-1214"):
        cfg = {"provider": "openai-responses", "model": model}
        assert keepalive.effective_presence_timeout_s(cfg) > keepalive.effective_interval_s(cfg)

    # 3. MiniMax effort='none' must NOT be upgraded to 'low' on ping; high effort IS lowered to 'low'; User-Agent set.
    h = make_session(tmp_path / "mm", "https://umivo.pro/v1", model="minimax-m4", auth="none", reasoning_effort="none")
    ag = runtime.Agent(h)
    ag.start()
    ag.items = [ag.provider.user([{"type": "input_text", "text": "hi"}])]
    built_none = keepalive.build_ping_request(ag)
    assert built_none is not None
    _, hdrs_none, body_none = built_none
    assert body_none["reasoning"] == {"effort": "none"}
    assert hdrs_none.get("User-Agent", "").startswith("umivo")

    ag.cfg["reasoning_effort"] = "high"
    built_high = keepalive.build_ping_request(ag)
    assert built_high is not None and built_high[2]["reasoning"] == {"effort": "low"}

    # 4. auth='google' resolves bearer token via auth.google_token().
    monkeypatch.setattr(auth_mod, "google_token", lambda force_refresh=False: "goog-oauth-tok")
    ag.cfg["auth"] = "google"
    assert keepalive._resolve_token(ag) == "goog-oauth-tok"

    # 5. InFlightKeepAlive subtracts already-elapsed warm age before Ping #1.
    h2 = make_session(
        tmp_path / "inflight_age", "http://127.0.0.1:9", model="minimax-m4", auth="none",
        cache_keepalive_inflight=True, cache_keepalive_min_context=1000,
        cache_keepalive_interval_s=0.50, cache_keepalive_max_inflight_pings=1,
    )
    ag2 = runtime.Agent(h2)
    ag2.start()
    ag2.items = [ag2.provider.user([{"type": "input_text", "text": "work"}])]
    ag2.meta["last_context_tokens"] = 20000
    # 0.42s already elapsed out of 0.50s interval -> Ping #1 should fire in ~0.08s, well before 0.30s!
    ag2.meta["last_cache_warm_at"] = time.time() - 0.42
    fired = threading.Event()

    def fake_ping(_ag, _stop, mode="inflight"):
        fired.set()
        return {"ok": True, "ping_cost_usd": 0.001, "miss_cost_usd": 1.0, "cached_tokens": 19000}

    monkeypatch.setattr(keepalive, "send_keepalive_ping", fake_ping)
    t0 = time.monotonic()
    with keepalive.inflight(ag2):
        assert fired.wait(0.30), "InFlightKeepAlive should subtract prior elapsed warm age"
    assert time.monotonic() - t0 < 0.35


def test_one_shot_suggestions_and_auto_title_omit_cache_control_and_tools(tmp_path, isolated_home, monkeypatch):
    """1-shot Suggestions and auto_title() must never emit Anthropic cache_control breakpoints, tools,
    or throwaway prompt_cache_key, and Suggestions must pick 'none' effort when offered."""
    from umivo import suggestions
    from umivo.runtime import providers

    captured_params: list[tuple[str, dict, list]] = []

    def fake_anthropic_send(self, req_ag, token, kind):
        params = self.params(req_ag)
        use_cc = not getattr(req_ag, "_disable_cache_control", False)
        pts = self.cache_points(req_ag.request_ends, params["messages"], budget=4, include_last=True) if use_cc else []
        captured_params.append((params["model"], copy.deepcopy(params), list(pts)))
        return {"status": "completed", "output": [{"type": "text", "text": "Short title"}],
                "usage": {"input_tokens": 50, "output_tokens": 5}}

    monkeypatch.setattr(providers.Anthropic, "send", fake_anthropic_send)
    monkeypatch.setattr(runtime.Agent, "credentials", lambda self, force_refresh=False: ("sk-ant-test", "api_key"))

    proj = (tmp_path / "proj").resolve()
    proj.mkdir()
    session.set_trust(proj, True)
    sdir = session.create(proj, interactive=True, overrides={
        "provider": providers.ANTHROPIC,
        "api_base": "https://api.anthropic.com",
        "model": "claude-opus-4-6",
        "cache_ttl": "1h",
        "request_extra": {"custom_flag": True},
    })
    ag = runtime.Agent(sdir)
    ag.start()
    ag.journal("user", text="Help me fix caching")
    ag.journal("assistant", text="Sure, let's check.")

    title = session.auto_title(sdir)
    assert title == "Short title"

    done = threading.Event()
    sug_res: list[dict] = []

    def on_pub(d: dict) -> None:
        if d.get("status") not in ("pending",):
            sug_res.append(d)
            done.set()

    mgr = suggestions.Suggestions(sdir / "suggestion.json", on_pub)
    cfg = json.loads((sdir / "config.json").read_text(encoding="utf-8"))
    mgr.request("t1", cfg, [{"kind": "user", "text": "Help me fix caching"}, {"kind": "assistant", "text": "Done."}])
    assert done.wait(5.0)
    assert sug_res and sug_res[-1]["status"] == "ready"

    assert len(captured_params) == 2
    for _model, params, pts in captured_params:
        assert params["tools"] == []
        assert "cache_control" not in params
        assert not isinstance(params.get("system"), list)
        assert pts == []
        assert "cache_control" not in json.dumps(params)

    # Suggestions on DeepSeek Flash picks effort='none' when offered (not hardcoded 'low').
    seen_effort: list[str] = []

    def fake_post(req_ag, url, headers, body, read_stream):
        seen_effort.append(str(req_ag.cfg.get("reasoning_effort")))
        assert "prompt_cache_key" not in body
        assert body.get("tools") == []
        return {"choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "Run tests"}}]}

    monkeypatch.setattr(providers, "_post", fake_post)
    monkeypatch.setattr(session, "model_efforts", lambda _cfg, _m=None: ["none", "medium", "high"])
    done2 = threading.Event()
    mgr2 = suggestions.Suggestions(sdir / "suggestion2.json", lambda d: done2.set() if d.get("status") != "pending" else None)
    mgr2.request("t2", {
        "provider": providers.RESPONSES, "api_base": "https://umivo.pro/v1",
        "model": "deepseek-v4.1-flash-1214", "auth": "api_key",
    }, [{"kind": "user", "text": "Hi"}, {"kind": "assistant", "text": "Hello"}])
    assert done2.wait(5.0)
    assert seen_effort == ["none"]
