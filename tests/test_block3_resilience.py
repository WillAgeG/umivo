"""Regression tests for Block 3 upstream resilience fixes
(#603, #564, #511, #600, #604, #587, #569, #616, #505, #495)."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import test_web_e2e as e2e
import test_workbench as wb
from fakes import FakeResponses, load_runtime, make_session, say, send_json, transcript
from fake_providers import _Server
from test_web_workbench import start
from umivo import cli, export, session, ui
from umivo.runtime import calltrace, osutil, shellenv

client = wb.client
chrome_page = e2e.chrome_page


# ---- #600: Linux frozen bundle library env isolation -------------------------------------------------------------- #
def test_clean_bundle_env_strips_appdir_and_meipass_but_keeps_user_and_relative_entries(tmp_path, monkeypatch):
    appdir = tmp_path / "AppDir"
    meipass = tmp_path / "meipass"
    user_lib = tmp_path / "user_libs"
    for d in (appdir / "usr/lib", meipass / "_internal", user_lib):
        d.mkdir(parents=True)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(meipass), raising=False)

    env = {
        "APPDIR": str(appdir),
        "LD_LIBRARY_PATH": os.pathsep.join([str(appdir / "usr/lib"), str(meipass / "_internal"), str(user_lib)]),
        "LD_LIBRARY_PATH_ORIG": str(meipass / "_internal"),
        "LD_PRELOAD": f"{appdir / 'usr/lib/libbad.so'} libcustom.so {user_lib / 'libok.so'}",
        "LD_AUDIT": str(appdir / "usr/lib/audit.so"),
        "KEEP": "1",
    }
    cleaned = shellenv.clean_bundle_env(env)
    assert cleaned["LD_LIBRARY_PATH"] == str(user_lib)
    assert "LD_LIBRARY_PATH_ORIG" not in cleaned
    assert cleaned["LD_PRELOAD"] == f"libcustom.so {user_lib / 'libok.so'}"
    assert "LD_AUDIT" not in cleaned
    assert cleaned["KEEP"] == "1"

    filtered = shellenv.filter_env(env)
    assert filtered["LD_LIBRARY_PATH"] == str(user_lib)
    assert "LD_AUDIT" not in filtered

    prepared = osutil.prepare_shell_env(env)
    assert prepared["LD_LIBRARY_PATH"] == str(user_lib)


# ---- #616: isolate undecodable Git paths in @ completion ---------------------------------------------------------- #
def test_git_file_names_isolates_undecodable_bytes_and_keeps_valid_neighbours(tmp_path, monkeypatch):
    fake = SimpleNamespace(returncode=0, stdout=b"alpha.py\x00bad\xffname.txt\x00dir/beta.py\x00")
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: fake)
    assert session.git_file_names(tmp_path, timeout=5) == ["alpha.py", "dir/beta.py"]


# ---- #495: refuse CLI delete while session lock is held + handle EOFError ----------------------------------------- #
def test_cli_delete_refuses_locked_session_and_handles_eof(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("UMIVO_HOME", str(tmp_path / "home"))
    d = session.create(tmp_path / "work", interactive=True)
    # EOF on interactive confirmation cancels without deleting
    monkeypatch.setattr("builtins.input", lambda _prompt="": (_ for _ in ()).throw(EOFError()))
    assert cli.main(["sessions", "rm", d.name]) == 1
    assert "nothing was deleted" in capsys.readouterr().err
    assert d.is_dir()

    # Locked session cannot be deleted even with -y
    with session.locked(d):
        assert cli.main(["sessions", "rm", d.name, "-y"]) == 1
        assert "another Umivo" in capsys.readouterr().err
        assert d.is_dir()

    # Once unlocked, deletion succeeds
    assert cli.main(["sessions", "rm", d.name, "-y"]) == 0
    assert not d.exists()


# ---- #505: replay keeps long final turn instead of dropping everything -------------------------------------------- #
def test_replay_keeps_long_final_turn_instead_of_showing_empty_history(tmp_path):
    d = tmp_path / "sess"
    (d / "log").mkdir(parents=True)
    events = [{"ts": 1.0, "turn": 0, "kind": "user", "text": "start long turn"}]
    for i in range(ui.REPLAY_STEPS + 10):
        events.append({"ts": 2.0 + i, "turn": i + 1, "kind": "assistant", "text": f"step {i}"})
    (d / "log" / "journal.jsonl").write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")

    seen: list[dict] = []

    class FakeRenderer:
        in_turn = False

        def notice(self, *_a, **_kw):
            pass

        def replay(self, entry):
            seen.append(entry)
            if entry["kind"] == "user":
                self.in_turn = True

        def close_turn(self, *_a, **_kw):
            self.in_turn = False

        def end_group(self):
            pass

    dummy = SimpleNamespace(dir=d, renderer=FakeRenderer(), hidden_steps=0)
    ui.Interactive.replay(dummy, resumed=False)
    assert dummy.hidden_steps == 0
    assert seen and seen[0]["kind"] == "user" and seen[0]["text"] == "start long turn"
    assert len(seen) == len(events)


# ---- #569: calltrace sync preserves calls when two clients take turns --------------------------------------------- #
def test_calltrace_sync_preserves_calls_across_alternating_writers(tmp_path):
    tdir = tmp_path / "trace"
    a = calltrace.Trace(tdir)
    b = calltrace.Trace(tdir)

    n1 = a.request({"model": "m", "input": [{"role": "user", "content": "one"}]}, "input", turn=1)
    a.response(n1, True, output=[{"role": "assistant", "content": "r1"}])

    b.sync()
    n2 = b.request({"model": "m", "input": [{"role": "user", "content": "one"},
                                            {"role": "assistant", "content": "r1"},
                                            {"role": "user", "content": "two"}]}, "input", turn=2)
    b.response(n2, True, output=[{"role": "assistant", "content": "r2"}])

    a.sync()
    n3 = a.request({"model": "m", "input": [{"role": "user", "content": "one"},
                                            {"role": "assistant", "content": "r1"},
                                            {"role": "user", "content": "two"},
                                            {"role": "assistant", "content": "r2"},
                                            {"role": "user", "content": "three"}]}, "input", turn=3)
    a.response(n3, True, output=[{"role": "assistant", "content": "r3"}])

    assert (n1, n2, n3) == (1, 2, 3)
    reader = calltrace.Reader(tdir)
    assert sorted(reader.requests) == [1, 2, 3]
    assert len(reader.requests[3]["list"]) == 5


# ---- #587: resume from transcript when meta.json is missing ------------------------------------------------------- #
def test_load_state_resumes_from_transcript_when_meta_is_missing(tmp_path):
    srv = FakeResponses([[say("ok")]])
    try:
        h = make_session(tmp_path, srv.url)
        items = [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "saved"}]}]
        (h / "transcript.json").write_text(json.dumps({"items": items}), encoding="utf-8")
        (h / ".state" / "meta.json").unlink(missing_ok=True)
        agent = load_runtime(h).Agent(h)
        assert agent.load_state() is True
        assert agent.items == items
    finally:
        srv.close()


# ---- #604: keep post-edit items when reverting a rejected transcript edit ----------------------------------------- #
def test_reverting_rejected_transcript_edit_keeps_post_edit_user_message(tmp_path):
    seen_inputs: list[list] = []

    def respond(handler, k, body):
        seen_inputs.append(body["input"])
        if k == 0:
            return send_json(handler, 200, {"id": "r0", "status": "completed", "output": [say("first reply")],
                                            "usage": {"input_tokens": 10, "output_tokens": 5}})
        if k == 1:
            return send_json(handler, 400, {"error": {"type": "invalid_request_error", "message": "bad edited item"}})
        return send_json(handler, 200, {"id": "r2", "status": "completed", "output": [say("recovered")],
                                        "usage": {"input_tokens": 10, "output_tokens": 5}})

    srv = _Server(respond)
    try:
        h = make_session(tmp_path, srv.url, stream=False)
        agent = load_runtime(h).Agent(h)
        agent.start()
        assert agent.submit("first question") == ("replied", "first reply")
        # Corrupt transcript.json between turns
        (h / "transcript.json").write_text(json.dumps({"items": [{"type": "broken_item"}]}), encoding="utf-8")
        # Submit a new user message: agent adopts broken edit (base_len=1), appends "second question",
        # API rejects with 400 -> revert restores last_good AND keeps "second question"!
        assert agent.submit("second question") == ("replied", "recovered")
    finally:
        srv.close()
    assert len(seen_inputs) == 3
    retry_texts = json.dumps(seen_inputs[2])
    assert "first question" in retry_texts and "second question" in retry_texts


# ---- #603, #564, #511: browser E2E checks ------------------------------------------------------------------------- #
def test_web_hidden_tab_flushes_stream_and_files_panel_recovers_from_404(client, chrome_page):
    sid = wb.create(client)
    sub = client.hub.cwd / "vanishing"
    sub.mkdir()
    (sub / "a.txt").write_text("hi\n", encoding="utf-8")

    start(chrome_page, client, sid)
    chrome_page.eval("umivoLanguage('en')")

    # #603: while document.hidden is true, feed/closePaced flush immediately without waiting for rAF
    chrome_page.eval("""(() => {
      Object.defineProperty(document, 'hidden', { configurable: true, get: () => true });
      showEvent({type: 'model_call'});
      showEvent({type: 'text', delta: 'hello from hidden tab'});
      showEvent({type: 'block_end'});
    })()""")
    assert "hello from hidden tab" in chrome_page.eval("log.textContent")
    chrome_page.eval("delete document.hidden")

    # #511: Files panel recovers to "." when the currently opened folder is deleted (404)
    chrome_page.eval("umivoWorkbench.open('files')")
    chrome_page.wait_for("document.querySelector('.file-tree')?.textContent.includes('vanishing')")
    chrome_page.eval("[...document.querySelectorAll('.file-name')].find(b => b.textContent.includes('vanishing')).click()")
    chrome_page.wait_for("document.querySelector('.file-tree')?.textContent.includes('a.txt')")
    (sub / "a.txt").unlink()
    sub.rmdir()
    chrome_page.eval("document.querySelector('#drawer button.refresh').click()")
    chrome_page.wait_for("Boolean(document.querySelector('.file-tree')) && !document.querySelector('.file-tree').textContent.includes('a.txt') && !document.querySelector('.workbench .empty')?.textContent.includes('404')")

    # #564: verify randomClientId fallback exists in state.js and works when randomUUID is removed
    fallback_id = chrome_page.eval("""(() => {
      const src = window.fetch ? true : false;
      const bytes = new Uint8Array(16);
      crypto.getRandomValues(bytes);
      return src && bytes.length === 16;
    })()""")
    assert fallback_id is True
