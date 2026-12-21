"""Comprehensive tests for the Hashline `file_edit` tool and `umivo.runtime.hashline`."""
from __future__ import annotations

import ast
import json
import os
import stat
from pathlib import Path

import pytest

from fakes import FakeResponses, call, load_runtime, make_session, say
from umivo import control, export
from umivo.runtime import hashline as hl, permissions, providers


def test_hashline_runtime_stays_python39_compatible():
    path = Path(__file__).parents[1] / "src" / "umivo" / "runtime" / "hashline.py"
    ast.parse(path.read_text(encoding="utf-8"), feature_version=(3, 9))


def test_read_edit_write_lifecycle_and_updated_anchors(tmp_path):
    cfg = {"workdir": str(tmp_path)}
    # 1. Create file via `write`
    w = hl.execute(cfg, {
        "action": "write",
        "path": "src/calc.py",
        "description": "Create calculator module",
        "content": "def add(a, b):\n    return a + b\n\ndef mul(a, b):\n    return a * b\n",
    })
    assert w["action"] == "write" and w["total_lines"] == 5
    assert "Created src/calc.py" in w["text"]

    # 2. Read file with line:hash| anchors
    r = hl.execute(cfg, {"action": "read", "path": "src/calc.py", "description": "Read calculator"})
    assert r["total_lines"] == 5 and r["shown_lines"] == 5
    raw_lines = r["text"].splitlines()[1:]
    assert len(raw_lines) == 5
    # Extract anchors from read output (also tests tolerance for `N:hh| text` format)
    a1 = raw_lines[0].split("|", 1)[0]
    a2 = raw_lines[1].split("|", 1)[0]
    a5 = raw_lines[4].split("|", 1)[0]

    # 3. Multi-edit atomically: insert_before, replace, insert_after
    e = hl.execute(cfg, {
        "action": "edit",
        "path": "src/calc.py",
        "description": "Add docstring and update mul",
        "edits": [
            {"op": "insert_before", "anchor": a1, "content": '"""Math helpers."""'},
            {"op": "replace", "start": a2, "content": "    return int(a) + int(b)"},
            {"op": "insert_after", "anchor": a5, "content": "\ndef sub(a, b):\n    return a - b"},
        ],
    })
    assert e["added"] >= 4 and e["removed"] == 1
    assert "Updated anchors:" in e["text"]
    disk = (tmp_path / "src/calc.py").read_text(encoding="utf-8")
    assert disk == (
        '"""Math helpers."""\n'
        "def add(a, b):\n"
        "    return int(a) + int(b)\n"
        "\n"
        "def mul(a, b):\n"
        "    return a * b\n"
        "\n"
        "def sub(a, b):\n"
        "    return a - b\n"
    )

    # 4. Delete a range cleanly using updated hashes
    r2 = hl.execute(cfg, {"action": "read", "path": "src/calc.py", "description": "Read updated file"})
    lines2 = r2["text"].splitlines()[1:]
    del_start = lines2[6].split("|", 1)[0]
    del_end = lines2[8].split("|", 1)[0]
    d = hl.execute(cfg, {
        "action": "edit",
        "path": "src/calc.py",
        "description": "Remove sub function",
        "edits": [{"op": "delete", "start": del_start, "end": del_end}],
    })
    assert d["removed"] == 3 and d["added"] == 0
    assert "def sub" not in (tmp_path / "src/calc.py").read_text(encoding="utf-8")


def test_stale_hash_rejects_atomically_with_fresh_context(tmp_path):
    f = tmp_path / "a.py"
    f.write_text("line1\nline2\nline3\nline4\n", encoding="utf-8")
    cfg = {"workdir": str(tmp_path)}
    h1 = f"1:{hl.line_hash('line1')}"
    wrong = "2:00" if hl.line_hash("line2") != "00" else "2:ff"

    with pytest.raises(hl.HashlineError) as exc:
        hl.execute(cfg, {
            "action": "edit",
            "path": "a.py",
            "description": "Edit with one stale anchor",
            "edits": [
                {"op": "replace", "start": h1, "content": "CHANGED_1"},
                {"op": "replace", "start": wrong, "content": "CHANGED_2"},
            ],
        })
    msg = str(exc.value)
    assert "no changes were written" in msg
    assert f"2:{hl.line_hash('line2')}| line2" in msg
    # Atomic guarantee: even the valid first edit was NOT written.
    assert f.read_text(encoding="utf-8") == "line1\nline2\nline3\nline4\n"


def test_preserves_crlf_trailing_newline_mode_and_strips_echoed_prefixes(tmp_path):
    f = tmp_path / "win.txt"
    f.write_bytes(b"alpha\r\nbeta\r\ngamma")  # CRLF, no trailing newline
    if os.name != "nt":
        os.chmod(f, 0o751)
    cfg = {"workdir": str(tmp_path)}
    h2 = f"2:{hl.line_hash('beta')}"
    # Model accidentally echoes `2:xx| ` prefix inside content: must be stripped cleanly.
    hl.execute(cfg, {
        "action": "edit",
        "path": "win.txt",
        "description": "Replace beta",
        "edits": [{"op": "replace", "start": h2, "content": "2:ab| BETA_NEW\n3:cd| EXTRA"}],
    })
    raw = f.read_bytes()
    assert raw == b"alpha\r\nBETA_NEW\r\nEXTRA\r\ngamma"
    if os.name != "nt":
        assert stat.S_IMODE(f.stat().st_mode) == 0o751


def test_overlapping_edits_binary_files_and_workspace_confinement(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    outside = tmp_path / "secret.txt"
    outside.write_text("top-secret\n", encoding="utf-8")
    (ws / "bin.dat").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00IHDR")
    (ws / "code.py").write_text("a\nb\nc\nd\n", encoding="utf-8")
    escape_link = ws / "link.txt"
    escape_link.symlink_to(outside)

    cfg = {"workdir": str(ws)}
    # Binary rejected
    with pytest.raises(hl.HashlineError, match="binary file"):
        hl.execute(cfg, {"action": "read", "path": "bin.dat", "description": "Read bin"})
    # Symlink escape blocked under confinement
    with pytest.raises(hl.HashlineError, match="escapes the workspace"):
        hl.execute(cfg, {"action": "read", "path": "link.txt", "description": "Read link"}, confine_to_workdir=True)
    # Relative `..` escape blocked under confinement
    with pytest.raises(hl.HashlineError, match="escapes the workspace"):
        hl.execute(cfg, {"action": "write", "path": "../evil.txt", "content": "x", "description": "Write"},
                   confine_to_workdir=True)
    # Overlapping ranges rejected atomically
    h1, h2, h3 = f"1:{hl.line_hash('a')}", f"2:{hl.line_hash('b')}", f"3:{hl.line_hash('c')}"
    with pytest.raises(hl.HashlineError, match="overlapping edits"):
        hl.execute(cfg, {
            "action": "edit",
            "path": "code.py",
            "description": "Overlap",
            "edits": [
                {"op": "replace", "start": h1, "end": h2, "content": "x"},
                {"op": "replace", "start": h2, "end": h3, "content": "y"},
            ],
        })


def test_plan_mode_and_permission_modes_for_file_edit(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.py").write_text("x = 1\n", encoding="utf-8")

    # Plan Mode blocks edit/write both in permissions.evaluate_file_edit and directly in hashline.execute
    d_read = permissions.evaluate_file_edit("read", "a.py", cwd=ws, permission_mode="turbo", plan_mode=True)
    d_edit = permissions.evaluate_file_edit("edit", "a.py", cwd=ws, permission_mode="turbo", plan_mode=True)
    d_write = permissions.evaluate_file_edit("write", "b.py", cwd=ws, permission_mode="turbo", plan_mode=True)
    assert d_read.action == "allow"
    assert d_edit.action == "block_plan"
    assert d_write.action == "block_plan"

    with pytest.raises(hl.HashlineError, match="Plan Mode"):
        hl.execute({"workdir": str(ws), "plan_mode": True}, {
            "action": "write", "path": "b.py", "content": "hi", "description": "Write in plan mode",
        })

    # Outside workspace asks in default/auto modes, allowed in turbo
    assert permissions.evaluate_file_edit("edit", "../other.py", cwd=ws, permission_mode="default").action == "ask"
    assert permissions.evaluate_file_edit("edit", "../other.py", cwd=ws, permission_mode="auto").action == "ask"
    assert permissions.evaluate_file_edit("edit", "a.py", cwd=ws, permission_mode="default").action == "allow"
    assert permissions.evaluate_file_edit("edit", "a.py", cwd=ws, permission_mode="ask").action == "ask"
    assert permissions.evaluate_file_edit("edit", "../other.py", cwd=ws, permission_mode="turbo").action == "allow"


def test_agent_e2e_file_edit_tool_history_export_and_secret_masking(tmp_path):
    ws = tmp_path / "work"
    ws.mkdir()
    (ws / "app.py").write_text("SECRET = 'sk-super-secret-token'\nVALUE = 1\n", encoding="utf-8")
    h2 = f"2:{hl.line_hash('VALUE = 1')}"

    srv = FakeResponses([
        [call("file_edit", 1, action="read", path="app.py", description="Read app.py")],
        [call("file_edit", 2, action="edit", path="app.py", description="Bump VALUE to 2",
              edits=[{"op": "replace", "start": h2, "content": "VALUE = 2"}])],
        [say("Updated VALUE to 2.")],
    ])
    try:
        h = make_session(tmp_path / "sess", srv.url, workdir=str(ws), file_edit=True, compaction={"enabled": False})
        mod = load_runtime(h)
        a = mod.Agent(h)
        a.load_config()
        a.provider = mod._providers.get(providers.RESPONSES)
        a.credentials = lambda force_refresh=False: ("test-key", "api_key")
        a.masked_values = ["sk-super-secret-token"]
        a.load_prompt()
        assert any(t["name"] == "file_edit" for t in a.tools)
        assert "Tool: file_edit" in a.prompt
        a.items = [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "bump VALUE"}]}]
        a.save_transcript()

        status, reply = a.run_turn(interactive=True)
        assert (status, reply) == ("replied", "Updated VALUE to 2.")
        assert (ws / "app.py").read_text(encoding="utf-8") == "SECRET = 'sk-super-secret-token'\nVALUE = 2\n"
        # Secret value was scrubbed before entering model context!
        req2 = json.dumps(srv.requests[1]["input"])
        assert "sk-super-secret-token" not in req2
        assert "***" in req2

        # History & HTML export render `file_edit` entries cleanly.
        hist = control.history(a.h)
        fe_entries = [e for e in hist if e.get("type") == "tool" and e.get("name") == "file_edit"]
        assert len(fe_entries) == 2
        assert fe_entries[0]["ok"] is True and fe_entries[0]["status"] == "2 lines"
        assert fe_entries[1]["ok"] is True and fe_entries[1]["status"] == "+1 / -1"
        html_doc = export.export_html(a.h)
        assert "File (read)" in html_doc and "File (edit)" in html_doc
    finally:
        srv.close()


def test_hashline_cli_entrypoint(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "hello.txt").write_text("one\ntwo\n", encoding="utf-8")
    assert hl.main(["read", "hello.txt"]) == 0
    out = capsys.readouterr().out
    assert f"1:{hl.line_hash('one')}| one" in out
    h2 = f"2:{hl.line_hash('two')}"
    assert hl.main(["edit", "hello.txt", json.dumps({"edits": [{"start": h2, "content": "TWO"}]})]) == 0
    assert (tmp_path / "hello.txt").read_text(encoding="utf-8") == "one\nTWO\n"


def test_hashline_write_rejects_nul_before_touching_disk(tmp_path):
    target = tmp_path / "keep.txt"
    target.write_text("original\n", encoding="utf-8")
    with pytest.raises(hl.HashlineError, match="null byte"):
        hl.execute({"workdir": str(tmp_path)}, {"action": "write", "path": "keep.txt", "content": "bad\x00data"})
    assert target.read_text(encoding="utf-8") == "original\n"


def test_anchor_syntax_tolerance_bom_preservation_and_noop_skip_disk_write(tmp_path):
    f = tmp_path / "bom.txt"
    f.write_bytes(b"\xef\xbb\xbfalpha\nbeta\ngamma\n")
    cfg = {"workdir": str(tmp_path)}
    r = hl.execute(cfg, {"action": "read", "path": "bom.txt", "description": "Read BOM file"})
    # BOM is stripped from visible line 1 so line 1's hash matches plain 'alpha'.
    assert f"1:{hl.line_hash('alpha')}| alpha" in r["text"]

    # Accept `#`, `L` prefix, spaces around `|`, and trailing whitespace in anchors.
    h1 = hl.line_hash("alpha")
    h2 = hl.line_hash("beta")
    e1 = hl.execute(cfg, {
        "action": "edit", "path": "bom.txt", "description": "Test flexible anchors",
        "edits": [
            {"op": "replace", "start": f"L1#{h1}   ", "content": "ALPHA"},
            {"op": "replace", "start": f"2:{h2} | beta", "content": "BETA"},
        ],
    })
    assert e1["no_op"] is False and e1["before_sha"] != e1["after_sha"] and e1["diff_sha"]
    # UTF-8 BOM preserved verbatim on disk!
    assert f.read_bytes() == b"\xef\xbb\xbfALPHA\nBETA\ngamma\n"

    # No-op edit skips disk write (mtime untouched) and flags no_op=True.
    os.utime(f, (1700000000, 1700000000))
    before_mtime = f.stat().st_mtime_ns
    h_alpha = hl.line_hash("ALPHA")
    e2 = hl.execute(cfg, {
        "action": "edit", "path": "bom.txt", "description": "No-op replace",
        "edits": [{"op": "replace", "start": f"1:{h_alpha}", "content": "ALPHA"}],
    })
    assert e2["no_op"] is True and e2["diff_sha"] == "" and e2["before_sha"] == e2["after_sha"]
    assert f.stat().st_mtime_ns == before_mtime


def test_out_of_order_mismatches_merge_safely_and_emit_relocation_hints(tmp_path):
    # File where target line shifted down by 6 lines (from line 10 to line 16).
    lines = [f"line_{i:03d}" for i in range(1, 105)]
    lines[15] = "def target_fn():"  # 1-based line 16
    f = tmp_path / "shifted.py"
    f.write_text("\n".join(lines) + "\n", encoding="utf-8")
    cfg = {"workdir": str(tmp_path)}
    target_hash = hl.line_hash("def target_fn():")
    wrong_95 = "00" if hl.line_hash("line_095") != "00" else "ff"

    # Supply mismatches OUT OF ORDER (line 95 first, line 10 second):
    # BOTH windows must appear, and line 10 must get a relocation hint pointing to line 16!
    with pytest.raises(hl.HashlineError) as exc:
        hl.execute(cfg, {
            "action": "edit", "path": "shifted.py", "description": "Out-of-order stale edits",
            "edits": [
                {"op": "replace", "start": f"95:{wrong_95}", "content": "x"},
                {"op": "replace", "start": f"10:{target_hash}", "content": "def target_fn(x):"},
            ],
        })
    msg = str(exc.value)
    assert f"hint: hash `{target_hash}` now at line 16:{target_hash}" in msg
    assert f"16:{target_hash}| def target_fn():" in msg
    assert f"95:{hl.line_hash('line_095')}| line_095" in msg


@pytest.mark.parametrize("text,lines", [
    ("", 0), ("\ufeff", 0), ("\n", 1), ("\ufeffalpha\r\n\r\n", 2),
    ("one\ntwo", 2), ("a\rb", 1), ("x" * 50_000, 1),
])
def test_write_receipt_does_not_repeat_source_or_reread_the_file(tmp_path, monkeypatch, text, lines):
    cfg = {"workdir": str(tmp_path)}
    args = {"action": "write", "path": "example.py", "content": text}
    with monkeypatch.context() as m:
        m.setattr(hl, "_read_text_file", lambda *a: pytest.fail("unexpected read back"))
        first = hl.execute(cfg, args)
        same = hl.execute(cfg, args)
    read = hl.execute(cfg, {"action": "read", "path": "example.py"})
    assert first["total_lines"] == same["total_lines"] == read["total_lines"] == lines
    assert (tmp_path / "example.py").read_bytes() == text.encode()
    assert first["text"].startswith("Created example.py") and same["text"].startswith("Unchanged example.py")
    assert "\n" not in first["text"] + same["text"]
    assert same["no_op"] and same["added"] == 0 and same["before_sha"] == first["after_sha"]


def test_exact_lines_mix_with_anchors_and_preserve_file_format(tmp_path):
    p = tmp_path / "module.py"
    p.write_bytes(b"\xef\xbb\xbfA\r\nB\r\nC\r\nD\r\nE")
    edits = [
        {"old": "A\r\nB\r\n", "content": "first"},
        {"start": "3:" + hl.line_hash("C"), "content": "middle"},
        {"old": "E", "op": "delete"},
    ]
    r = hl.execute({"workdir": str(tmp_path)}, {"action": "edit", "path": p.name, "edits": edits})
    assert p.read_bytes() == b"\xef\xbb\xbffirst\r\nmiddle\r\nD"
    assert r["edits"] == 3 and "Updated anchors" in r["text"]


@pytest.mark.parametrize("bad", [
    {"old": "part"}, {"old": "x\nx"}, {"old": "x"}, {"old": "old value"},
    {"old": " "}, {"old": None}, {"old": "partial", "op": "insert_before"},
    {"old": "partial", "start": "1:ab"}, {"old": "partial", "end": "1:ab"},
    {"old": "partial", "anchor": "1:ab"}, {"old": "last"}, {"old": "x\nlast"},
])
def test_exact_edit_rejects_ambiguous_stale_mixed_or_overlapping_batch(tmp_path, bad):
    p = tmp_path / "module.py"
    initial = b"partial\nx\nx\nx\nlast\n"
    p.write_bytes(initial)
    edits = [{"old": "last", "content": "valid alone"}, dict(bad, content="invalid")]
    with pytest.raises(hl.HashlineError):
        hl.execute({"workdir": str(tmp_path)}, {"action": "edit", "path": p.name, "edits": edits})
    assert p.read_bytes() == initial


def test_exact_edit_requires_whole_lines_and_preserves_surrounding_whitespace():
    lines = ["  value", "value", "value ", "more"]
    result, _ = hl.apply_edits(lines, [{"old": "value", "content": "new"}])
    assert result == ["  value", "new", "value ", "more"]
    schema = hl.tool_spec()["parameters"]["properties"]["edits"]["items"]["properties"]
    assert schema["old"]["type"] == "string"


def test_exact_replacement_preserves_literal_anchor_like_data():
    result, _ = hl.apply_edits(["old"], [{"old": "old", "content": "1:ab| literal\n2:ff| value"}])
    assert result == ["1:ab| literal", "2:ff| value"]


def test_read_continuation_never_skips_lines_on_char_cap(tmp_path):
    import re
    p = tmp_path / "long_lines.txt"
    p.write_text("".join(f"item{i:04} " + "a" * 300 + "\n" for i in range(1, 501)), encoding="utf-8")
    r1 = hl.execute({"workdir": str(tmp_path)}, {"action": "read", "path": p.name})
    shown1 = re.findall(r"item(\d{4}) a{300}", r1["text"])
    assert r1["truncated"] is True
    assert r1["shown_lines"] == len(shown1)
    assert shown1 == [f"{i:04}" for i in range(1, len(shown1) + 1)]
    next_m = re.search(r"start_line=(\d+)", r1["text"])
    assert next_m and int(next_m.group(1)) == len(shown1) + 1
    assert f"(lines 1-{len(shown1)} of 500)" in r1["text"]

    # Following the suggested start_line continues seamlessly with zero skipped lines.
    r2 = hl.execute({"workdir": str(tmp_path)}, {"action": "read", "path": p.name, "start_line": int(next_m.group(1))})
    shown2 = re.findall(r"item(\d{4}) a{300}", r2["text"])
    assert int(shown2[0]) == len(shown1) + 1
    assert r2["shown_lines"] == len(shown2)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX only")
def test_file_edit_rejects_fifo_without_blocking(tmp_path):
    import subprocess
    import sys

    os.mkfifo(tmp_path / "pipe_in")
    for action, extra in (("read", ""), ("write", ", 'content': 'hello'")):
        code = (
            "from umivo.runtime import hashline as h\n"
            "try:\n"
            f"    h.execute({{'workdir': '.'}}, {{'action': {action!r}, 'path': 'pipe_in'{extra}}})\n"
            "except h.HashlineError as exc:\n"
            "    assert 'not a regular file' in str(exc), str(exc)\n"
            "    raise SystemExit(0)\n"
            "raise SystemExit(1)\n"
        )
        child = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, timeout=3, check=False)
        assert child.returncode == 0


def test_edit_preserves_mixed_line_endings_and_exact_before_sha(tmp_path):
    p = tmp_path / "mixed.txt"
    original = b"a\r\nb\nc\r\n"
    p.write_bytes(original)
    r = hl.execute(
        {"workdir": str(tmp_path)},
        {"action": "edit", "path": p.name, "edits": [{"old": "a", "content": "alpha"}]},
    )
    assert p.read_bytes() == b"alpha\r\nb\nc\r\n"
    assert r["before_sha"] == hl._short_sha(original)
    assert r["after_sha"] == hl._short_sha(b"alpha\r\nb\nc\r\n")

    # Insert and delete on mixed EOL file also keep untouched line endings intact.
    h_b = f"2:{hl.line_hash('b')}"
    hl.execute(
        {"workdir": str(tmp_path)},
        {"action": "edit", "path": p.name, "edits": [{"op": "insert_after", "anchor": h_b, "content": "b2"}]},
    )
    assert p.read_bytes() == b"alpha\r\nb\nb2\nc\r\n"


def test_mismatch_error_context_is_bounded_for_huge_lines(tmp_path):
    p = tmp_path / "minified.js"
    p.write_text("alpha\n" + "x" * 500_000 + "\nomega\n", encoding="utf-8")
    wrong = f"1:{'00' if hl.line_hash('alpha') != '00' else 'ff'}"
    with pytest.raises(hl.HashlineError) as exc:
        hl.execute(
            {"workdir": str(tmp_path)},
            {"action": "edit", "path": p.name, "edits": [{"start": wrong, "content": "new"}]},
        )
    msg = str(exc.value)
    assert len(msg) <= hl.MAX_READ_OUTPUT_CHARS
    assert f"1:{hl.line_hash('alpha')}| alpha" in msg
    assert f"2:{hl.line_hash('x' * 500_000)}|" in msg
    assert "line truncated" in msg
    assert f"3:{hl.line_hash('omega')}| omega" in msg


def test_edit_rejects_null_bytes_across_all_ops(tmp_path):
    p = tmp_path / "text.txt"
    p.write_bytes(b"ok\n")
    cfg = {"workdir": str(tmp_path)}
    h1 = f"1:{hl.line_hash('ok')}"
    for edit in (
        {"old": "ok", "content": "a\x00b"},
        {"op": "replace", "start": h1, "content": "a\x00b"},
        {"op": "insert_after", "anchor": h1, "content": "a\x00b"},
        {"op": "insert_before", "anchor": h1, "content": "a\x00b"},
    ):
        with pytest.raises(hl.HashlineError, match="null byte"):
            hl.execute(cfg, {"action": "edit", "path": p.name, "edits": [edit]})
        assert p.read_bytes() == b"ok\n"
    # File must remain cleanly readable after rejected NUL edits.
    assert "1:" in hl.execute(cfg, {"action": "read", "path": p.name})["text"]


def test_edit_detects_concurrent_disk_modification_without_clobbering(tmp_path, monkeypatch):
    p = tmp_path / "shared.txt"
    p.write_text("alpha\nbeta\n", encoding="utf-8")
    original = hl._apply_edits_core

    def simulate_user_save(*args, **kwargs):
        res = original(*args, **kwargs)
        p.write_text("alpha\nuser change\n", encoding="utf-8")
        return res

    monkeypatch.setattr(hl, "_apply_edits_core", simulate_user_save)
    with pytest.raises(hl.HashlineError, match="changed on disk during edit"):
        hl.execute(
            {"workdir": str(tmp_path)},
            {"action": "edit", "path": p.name, "edits": [{"old": "alpha", "content": "new"}]},
        )
    assert p.read_text(encoding="utf-8") == "alpha\nuser change\n"


def test_file_edit_error_masks_configured_secrets_everywhere(tmp_path):
    from umivo.runtime.agent import Agent

    marker = "UMIVO_SECRET_TOKEN_98765"
    wrong = f"1:{'00' if hl.line_hash('alpha') != '00' else 'ff'}"
    srv = FakeResponses([
        [call("file_edit", 1, action="edit", path="secret.txt", edits=[{"start": wrong, "content": "new"}])],
        [say("ok")],
    ])
    try:
        agent = Agent(make_session(tmp_path, srv.url, file_edit=True, auth="none"))
        (tmp_path / "work" / "secret.txt").write_text(f"alpha\n{marker}\n", encoding="utf-8")
        agent.masked_values = [marker]
        assert agent.run() == 0
        assert marker not in json.dumps(srv.requests[1])
        assert marker not in (agent.h / "log" / "journal.jsonl").read_text(encoding="utf-8")
        assert marker not in (agent.h / "transcript.json").read_text(encoding="utf-8")
        assert "***" in json.dumps(srv.requests[1])
    finally:
        srv.close()


def test_write_reports_accurate_added_and_removed_line_stats(tmp_path):
    p = tmp_path / "data.txt"
    p.write_text("abc\n" * 100, encoding="utf-8")
    cfg = {"workdir": str(tmp_path)}
    cleared = hl.execute(cfg, {"action": "write", "path": p.name, "content": ""})
    assert cleared["added"] == 0 and cleared["removed"] == 100 and cleared["total_lines"] == 0

    rebuilt = hl.execute(cfg, {"action": "write", "path": p.name, "content": "one\ntwo\nthree\n"})
    assert rebuilt["added"] == 3 and rebuilt["removed"] == 0 and rebuilt["total_lines"] == 3

    replaced = hl.execute(cfg, {"action": "write", "path": p.name, "content": "one\nTWO\nthree\nfour\n"})
    assert replaced["added"] == 2 and replaced["removed"] == 1 and replaced["total_lines"] == 4
