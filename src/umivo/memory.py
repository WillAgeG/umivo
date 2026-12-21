"""Small, user-authored notes for new interactive chats. No model calls or history mining."""
from __future__ import annotations

import hashlib
import html
import json
from pathlib import Path
import re

from umivo.runtime import auth, osutil

MAX_NOTES = 8
MAX_LENGTH = 200
MAX_CHARS = 1000  # per scope, including projects
HELP = "/memory add TEXT · /memory project TEXT · /memory forget ID · /memory clear global|project"
_ALIASES = re.compile(r"^(?:запомни|remember)( для проекта| for this project)? *: *(.+)$", re.I)


def shortcut(text: str) -> str | None:
    match = _ALIASES.fullmatch(text)
    if match:
        return ("project " if match[1] else "add ") + match[2]
    return None


def _path(project: str | None) -> Path:
    key = hashlib.sha256(project.encode()).hexdigest() if project else "global"
    return auth.home() / "memory" / (key + ".json")


def _valid(note: str) -> bool:
    return isinstance(note, str) and 0 < len(note) <= MAX_LENGTH and note.isprintable() and bool(note.strip())


def _read(path: Path) -> list[str]:
    try:
        with path.open(encoding="utf-8") as src:
            notes = json.loads(src.read(16384))
    except FileNotFoundError:
        return []
    if (not isinstance(notes, list) or len(notes) > MAX_NOTES or not all(map(_valid, notes))
            or sum(map(len, notes)) > MAX_CHARS):
        raise ValueError("Invalid memory file")
    return notes


def _id(path: Path, text: str) -> str:
    return hashlib.sha256((path.stem + ":" + text).encode()).hexdigest()[:10]


def context(project: str | None) -> str:
    """Read each file once, only when constructing a fresh conversation's user context."""
    rows = []
    for scope, key in (("global", None), ("project", project)):
        if scope == "project" and not key:
            continue
        try:
            rows.extend(f"- [{scope}] {html.escape(note, quote=False)}" for note in _read(_path(key)))
        except (OSError, ValueError):
            continue  # Damaged notes must not prevent starting a conversation.
    if not rows:
        return ""
    return ('<user_instructions source="memory">\nSaved preferences. Current requests take precedence.\n'
            + "\n".join(rows) + "\n</user_instructions>")


def _read_safe(path: Path) -> list[str]:
    try:
        return _read(path)
    except (OSError, ValueError):
        return []


def command(arg: str, project: str | None) -> dict:
    """Called directly by the two interactive composers, never by tool results or expanded skills."""
    action, _, value = arg.strip().partition(" ")
    value = value.strip()
    paths = {"global": _path(None)}
    if project:
        paths["project"] = _path(project)
    with osutil.file_lock(auth.home() / "memory" / ".lock"):
        if action in ("", "list") and not value:
            notes_out = []
            for scope, path in paths.items():
                for text in _read_safe(path):
                    notes_out.append({"id": _id(path, text), "scope": scope, "text": text})
            return {"action": "list", "project": bool(project), "notes": notes_out}
        if action == "forget":
            for scope, path in paths.items():
                notes = _read_safe(path)
                target = next((s for s in notes if _id(path, s) == value), None)
                if target is not None:
                    notes.remove(target)
                    osutil.atomic_write_text(
                        path, json.dumps(notes, ensure_ascii=False) + "\n", private=True, fsync=True,
                    )
                    return {"action": "removed", "scope": scope}
            raise ValueError("Unknown note ID. Use /memory to list saved notes.")
        if action == "clear" and value in ("global", "project"):
            scope = value
            if scope not in paths:
                raise ValueError("Open a trusted local project to use project memory.")
            osutil.atomic_write_text(paths[scope], "[]\n", private=True, fsync=True)
            return {"action": "removed", "scope": scope}
        if action in ("add", "project"):
            scope = "project" if action == "project" else "global"
            if scope not in paths:
                raise ValueError("Open a trusted local project to use project memory.")
            if not _valid(value):
                raise ValueError(f"Use one line of up to {MAX_LENGTH} characters.")
            notes = _read(paths[scope])
            if value not in notes:
                notes.append(value)
            if len(notes) > MAX_NOTES or sum(map(len, notes)) > MAX_CHARS:
                raise ValueError("Memory is full. Use /memory forget ID to remove a note first.")
            osutil.atomic_write_text(
                paths[scope], json.dumps(notes, ensure_ascii=False) + "\n", private=True, fsync=True,
            )
            return {"action": "saved", "scope": scope}
        raise ValueError(HELP)
