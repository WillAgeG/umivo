"""Tests for upgraded _DoomLoopTracker: edit->test->fail persistence, volatility normalization,
file_edit failure detection, and diff-fingerprinting oscillation / same-diff / no-op detection."""
from __future__ import annotations

import json

from fakes import FakeResponses, call, load_runtime, make_session, say
from umivo.runtime import agent as agent_mod, hashline as hl, providers


def test_edit_read_test_fail_loop_is_not_wiped_and_normalizes_volatile_tokens():
    tracker = agent_mod._DoomLoopTracker(3)

    # Simulate 3 cycles of: file_edit(read) -> file_edit(edit) -> bash(pytest FAIL with changing duration/hex/paths)
    for cycle in range(1, 4):
        assert tracker.observe("file_edit", {"action": "read", "path": "app.py"}, "app.py (lines 1-5 of 5)\n1:aa| x=1") is None
        assert tracker.observe(
            "file_edit", {"action": "edit", "path": "app.py"}, "Edited app.py (+1/-1)",
            edit_meta={
                "action": "edit", "rel_path": "app.py",
                "before_sha": f"s{cycle - 1}", "after_sha": f"s{cycle}", "diff_sha": f"d{cycle}", "no_op": False,
            },
        ) is None
        # Volatile timestamp, duration, hex pointer, pytest temp dir, and output-filter footer differ every run!
        err_out = (
            f"2026-12-15T21:30:0{cycle}Z FAIL /tmp/pytest-{500 + cycle}/test_app.py\n"
            f"AssertionError: <Obj at 0x10a64{cycle:04x}> expected 200 got 403 in 1.{cycle}4s\n"
            f"[output filtered: 5,000 -> 200 chars (-96%); full output: /sess/log/outputs/t00{cycle}_c1.txt]\n"
            f"[exit 1, 1.{cycle}s]"
        )
        hit = tracker.observe("bash", {"command": f"pytest tests/test_app.py -k c{cycle}"}, err_out)
        if cycle < 3:
            assert hit is None
        else:
            assert hit == (3, "error")

    # Once a verification command (`pytest`) passes, failure & edit-loop state clears cleanly!
    assert tracker.observe("bash", {"command": "pytest tests/test_app.py -k c3"}, "1 passed in 0.2s\n[exit 0, 0.2s]") is None
    assert tracker._failures == []
    assert tracker._file_states == {}


def test_file_edit_hash_mismatch_is_detected_as_failure():
    tracker = agent_mod._DoomLoopTracker(3)
    for i in range(1, 4):
        err = (
            "file_edit: hash mismatch on 1 anchor(s) — no changes were written (file has 10 lines):\n"
            "  - line 3: expected hash `aa`, actual `bb`\n\n"
            f"Current lines:\n3:bb| changed content iteration {i}"
        )
        hit = tracker.observe("file_edit", {"action": "edit", "path": "x.py", "edits": [{"start": "3:aa"}]}, err)
        if i < 3:
            assert hit is None
        else:
            assert hit is not None and hit[0] == 3


def test_diff_fingerprinting_catches_oscillation_allows_single_undo_and_catches_noop():
    tracker = agent_mod._DoomLoopTracker(3)

    # A -> B (1st edit): normal
    assert tracker.observe(
        "file_edit", {"action": "edit", "path": "a.py"}, "Edited a.py (+1/-1)",
        edit_meta={"action": "edit", "rel_path": "a.py", "before_sha": "H0", "after_sha": "H1", "diff_sha": "D_ab", "no_op": False},
    ) is None
    # B -> A (1st revisit = legitimate single revert): MUST NOT nag yet!
    assert tracker.observe(
        "file_edit", {"action": "edit", "path": "a.py"}, "Edited a.py (+1/-1)",
        edit_meta={"action": "edit", "rel_path": "a.py", "before_sha": "H1", "after_sha": "H0", "diff_sha": "D_ba", "no_op": False},
    ) is None
    # A -> B again (2nd revisit = flip-flop oscillation!): MUST fire!
    hit = tracker.observe(
        "file_edit", {"action": "edit", "path": "a.py"}, "Edited a.py (+1/-1)",
        edit_meta={"action": "edit", "rel_path": "a.py", "before_sha": "H0", "after_sha": "H1", "diff_sha": "D_ab2", "no_op": False},
    )
    assert hit == (3, "oscillation:a.py")

    # Repeated identical diff on another file (even with different state hashes) -> catches `same_diff`!
    assert tracker.observe(
        "file_edit", {"action": "edit", "path": "b.py"}, "Edited b.py (+1/-1)",
        edit_meta={"action": "edit", "rel_path": "b.py", "before_sha": "X0", "after_sha": "X1", "diff_sha": "SAME_DIFF", "no_op": False},
    ) is None
    hit_diff = tracker.observe(
        "file_edit", {"action": "edit", "path": "b.py"}, "Edited b.py (+1/-1)",
        edit_meta={"action": "edit", "rel_path": "b.py", "before_sha": "X2", "after_sha": "X3", "diff_sha": "SAME_DIFF", "no_op": False},
    )
    assert hit_diff == (2, "same_diff:b.py")

    # Repeated no-op edits -> catches `no_op`!
    assert tracker.observe(
        "file_edit", {"action": "edit", "path": "c.py"}, "Edited c.py (+0/-0) (no net diff)",
        edit_meta={"action": "edit", "rel_path": "c.py", "before_sha": "Z0", "after_sha": "Z0", "diff_sha": "", "no_op": True},
    ) is None
    hit_noop = tracker.observe(
        "file_edit", {"action": "edit", "path": "c.py"}, "Edited c.py (+0/-0) (no net diff)",
        edit_meta={"action": "edit", "rel_path": "c.py", "before_sha": "Z0", "after_sha": "Z0", "diff_sha": "", "no_op": True},
    )
    assert hit_noop == (2, "no_op:c.py")


def test_agent_e2e_catches_file_edit_oscillation_doom_loop(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    f = ws / "cfg.py"
    f.write_text("MODE = 'a'\n", encoding="utf-8")
    ha = "1:" + hl.line_hash("MODE = 'a'")
    hb = "1:" + hl.line_hash("MODE = 'b'")

    srv = FakeResponses([
        [call("file_edit", 1, action="edit", path="cfg.py", description="Switch to b",
              edits=[{"op": "replace", "start": ha, "content": "MODE = 'b'"}])],
        [call("file_edit", 2, action="edit", path="cfg.py", description="Revert to a",
              edits=[{"op": "replace", "start": hb, "content": "MODE = 'a'"}])],
        [call("file_edit", 3, action="edit", path="cfg.py", description="Switch back to b",
              edits=[{"op": "replace", "start": ha, "content": "MODE = 'b'"}])],
        [say("paused to rethink")],
    ])
    try:
        h = make_session(tmp_path / "sess", srv.url, workdir=str(ws), file_edit=True, compaction={"enabled": False})
        mod = load_runtime(h)
        a = mod.Agent(h)
        a.load_config()
        a.provider = mod._providers.get(providers.RESPONSES)
        a.credentials = lambda force_refresh=False: ("test-key", "api_key")
        a.load_prompt()
        a.items = [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "fix mode"}]}]
        a.save_transcript()

        status, reply = a.run_turn(interactive=True)
        assert (status, reply) == ("replied", "paused to rethink")
        assert len(srv.requests) == 4
        assert "Edit oscillation" not in json.dumps(srv.requests)
        records = [json.loads(line) for line in (a.log_dir / "journal.jsonl").read_text().splitlines()]
        events = [r for r in records if r.get("kind") == "tool_repetition"]
        assert len(events) == 1 and events[0]["reason"] == "oscillation:cfg.py"
    finally:
        srv.close()


def test_success_detection_ignores_only_duration_and_display_label():
    tracker = agent_mod._DoomLoopTracker(3)
    hits = [
        tracker.observe("bash", {"command": "pytest -q", "description": str(i)}, f"PASS\n[exit 0, {i}.1s]")
        for i in range(7)
    ]
    assert hits == [None, None, (3, "unchanged_success"), None, None, None, None]


def test_recheck_after_edit_different_output_or_failure_starts_fresh():
    tracker = agent_mod._DoomLoopTracker(2)
    args = {"command": "python check.py"}
    for result in ("waiting 1", "waiting 2", "PASS"):
        assert tracker.observe("bash", args, result + "\n[exit 0, 0.1s]") is None
    assert tracker.observe("file_edit", {"action": "edit", "path": "a.py"}, "Edited a.py") is None
    assert tracker.observe("bash", args, "PASS\n[exit 0, 0.2s]") is None
    assert tracker.observe("bash", args, "FAIL\n[exit 1, 0.2s]") is None
    assert tracker.observe("bash", args, "PASS\n[exit 0, 0.2s]") is None
    assert tracker.observe("bash", args, "PASS\n[exit 0, 0.1s]") == (2, "unchanged_success")


def test_full_command_and_file_edit_keys_distinguish_late_changes():
    tracker = agent_mod._DoomLoopTracker(2)
    for end in ("'a  b'", "'a b'", "'a c'"):
        args = {"command": "#" * 500 + "\nprintf " + end}
        assert tracker.observe("bash", args, "[exit 1, 0.1s]") is None
    assert tracker.observe("bash", args, "[exit 1, 0.1s]") == (2, "command")
    keys = [tracker._cmd_key("file_edit", {"content": "x" * 500 + c}) for c in "ab"]
    assert keys[0] != keys[1]


def test_success_loop_hint_is_optional():
    for threshold in (0, None):
        tracker = agent_mod._DoomLoopTracker(threshold)
        for _ in range(5):
            assert tracker.observe("bash", {"command": "true"}, "[exit 0, 0.0s]") is None


def test_same_successful_command_still_executes_and_keeps_all_results(tmp_path):
    ws = tmp_path / "work"
    ws.mkdir()
    cmd = "echo tick >> count.txt && echo PASS"
    srv = FakeResponses([[call("bash", i, command=cmd)] for i in range(1, 5)] + [[say("finished")]])
    try:
        session = make_session(tmp_path / "sess", srv.url, workdir=str(ws))
        mod = load_runtime(session)
        agent = mod.Agent(session)
        agent.load_config()
        agent.provider = mod._providers.get(providers.RESPONSES)
        agent.credentials = lambda force_refresh=False: ("test-key", "api_key")
        agent.load_prompt()
        agent.items = [agent.provider.user("Run the command four times")]
        agent.save_transcript()
        assert agent.run_turn(interactive=True) == ("replied", "finished")
        assert (ws / "count.txt").read_text().splitlines() == ["tick"] * 4
        requests = [r["input"] for r in srv.requests]
        assert [json.dumps(items).count("Same command and output") for items in requests] == [0, 0, 0, 0, 0]
        assert sum(item.get("type") == "function_call_output" for item in requests[-1]) == 4
    finally:
        srv.close()
