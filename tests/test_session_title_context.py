"""Literal context tags in a user's message must not hide or break its session title."""
from __future__ import annotations

import json

import pytest

from umivo import session


@pytest.mark.parametrize("text, expected", [
    ("</context>", "</context>"),
    ("Explain </context> safely", "Explain </context> safely"),
    ("<context>project</context>\nQuestion </context>", "Question </context>"),
    ("<context>project</context>\n", ""),
])
@pytest.mark.parametrize("chat", [False, True])
def test_first_user_title_removes_only_the_leading_context_block(tmp_path, text, expected, chat):
    content = text if chat else [{"type": "input_text", "text": text}]
    (tmp_path / "transcript.json").write_text(json.dumps({"items": [{"role": "user", "content": content}]}))
    assert session.first_user_text(tmp_path) == expected
