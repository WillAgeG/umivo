"""A journal whose last write was cut inside a multi-byte character still exports: the torn line is skipped."""
from __future__ import annotations

import json

from umivo import export, session


def _torn_journal(saved):
    (saved / "log").mkdir(exist_ok=True)
    good = json.dumps({"kind": "user", "text": "hello"}, ensure_ascii=False) + "\n"
    torn = json.dumps({"kind": "assistant", "text": "café"}, ensure_ascii=False).encode()
    torn = torn[:torn.index("é".encode()) + 1]
    (saved / "log" / "journal.jsonl").write_bytes(good.encode() + torn)


def test_journal_skips_a_line_cut_inside_a_character(tmp_path):
    saved = session.create(tmp_path, interactive=True)
    _torn_journal(saved)
    assert [ev["text"] for ev in export.journal(saved)] == ["hello"]


def test_markdown_export_survives_a_line_cut_inside_a_character(tmp_path):
    saved = session.create(tmp_path, interactive=True)
    _torn_journal(saved)
    text = session.export_markdown(saved)
    assert "hello" in text
    assert "caf" not in text
