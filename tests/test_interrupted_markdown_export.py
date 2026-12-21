"""Interrupted commands must not absorb later messages or usage totals into a code fence."""
from __future__ import annotations

import json

import pytest
from markdown_it import MarkdownIt

from umivo import session


@pytest.mark.parametrize("continued", [False, True])
def test_markdown_export_closes_a_command_that_never_received_a_result(tmp_path, continued):
    saved = session.create(tmp_path, interactive=True)
    (saved / "log").mkdir(exist_ok=True)
    (saved / ".state").mkdir(exist_ok=True)
    (saved / ".state" / "meta.json").write_text('{"model_calls": 1}')
    entries = [{"kind": "tool_call", "tool": "bash", "args": json.dumps({"command": "sleep 10"})}]
    if continued:
        entries += [{"kind": "interrupt"}, {"kind": "assistant", "text": "The command was stopped."}]
    (saved / "log" / "journal.jsonl").write_text("\n".join(json.dumps(item) for item in entries))
    tokens = MarkdownIt().parse(session.export_markdown(saved))
    code = [token.content for token in tokens if token.type == "fence"]
    assert code == ["$ sleep 10\n"]
    assert any(token.type == "inline" and "1 model calls" in token.content for token in tokens)
    if continued:
        assert any(token.type == "inline" and token.content == "The command was stopped." for token in tokens)


@pytest.mark.parametrize("fence", ["```python", "~~~~"])
def test_markdown_export_closes_a_code_block_a_stopped_reply_left_open(tmp_path, fence):
    saved = session.create(tmp_path, interactive=True)
    (saved / "log").mkdir(exist_ok=True)
    # what the terminal and the browser journal when a reply is stopped while it streams a code block
    entries = [{"kind": "user", "text": "Write a parser", "images": 0},
               {"kind": "assistant", "text": f"Here it is:\n\n{fence}\ndef parse(text):"},
               {"kind": "interrupt"},
               {"kind": "user", "text": "Use Go instead", "images": 0},
               {"kind": "assistant", "text": "Sure."}]
    (saved / "log" / "journal.jsonl").write_text("\n".join(json.dumps(item) for item in entries))
    tokens = MarkdownIt().parse(session.export_markdown(saved))
    assert [token.content for token in tokens if token.type == "fence"] == ["def parse(text):\n"]
    text = [token.content for token in tokens if token.type == "inline"]
    assert "Use Go instead" in text and "Sure." in text


@pytest.mark.parametrize("message", ["```\nx\n```", "```\nx\n```\n", "````\n```\nx\n```\n````", "```\nafter\n```",
                                     "1. Run it:\n\n   ```\n   make"])
def test_markdown_export_leaves_a_message_that_closes_its_code_blocks_as_it_is(message):
    assert session.closed_fence(message) == message
