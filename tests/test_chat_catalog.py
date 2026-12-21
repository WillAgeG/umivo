"""The local cache can accelerate a lookup, never decide whether a changed chat is visible."""

import json
import shutil

from umivo import server, session


def test_sidebar_metadata_tracks_replacements_and_deletions(tmp_path, monkeypatch):
    hub = server.Hub(tmp_path)
    d = session.create(tmp_path, interactive=True)
    assert not hub.listed_sessions()
    (d / "messages.json").write_text('[{"time":1}]')
    transcript = d / "transcript.json"
    transcript.write_text('[{"role":"user","content":"original"}]')
    assert hub.listed_sessions()[0]["title"] == "original"
    orig = session.info
    loads = []

    def counted(*args, **kwargs):
        loads.append(1)
        return orig(*args, **kwargs)

    monkeypatch.setattr(session, "info", counted)
    assert hub.listed_sessions()[0]["asked"] == 1
    assert not loads
    transcript.write_text('[{"role":"user","content":"modified"}]')
    assert hub.listed_sessions()[0]["title"] == "modified"
    path = d / "session.json"
    session._atomic_write_json(
        path, dict(json.loads(path.read_text()), title="renamed", pinned=True)
    )
    assert hub.listed_sessions()[0]["pinned"]
    assert hub.listed_sessions()[0]["title"] == "renamed"
    (d / ".state").mkdir(exist_ok=True)
    (d / ".state/meta.json").write_text('{"turn":33}')
    assert hub.listed_sessions()[0]["turns"] == 33
    shutil.rmtree(d)
    assert not hub.listed_sessions()


def test_search_verifies_updated_deleted_and_rewound_history(tmp_path):
    hub = server.Hub(tmp_path)
    d = session.create(tmp_path, interactive=True)
    (d / "messages.json").write_text('[{"time":1}]')
    log = d / "log/journal.jsonl"
    log.parent.mkdir(exist_ok=True)

    def append(kind, **kw):
        with log.open("a", encoding="utf8") as out:
            print(json.dumps(dict(kind=kind, **kw), ensure_ascii=False), file=out)

    append("user", text='Найти "ключ" C:\\work\\code 🦊')
    index = hub.catalog.index
    rows = hub.listed_sessions()
    if not index._disabled:
        index._building.acquire()
        index._build(rows)
        if not index._disabled:
            assert d in index.excluded("xyz")
    for query in ("НАЙТИ", '"ключ"', r"C:\work", "ти", "🦊"):
        assert [r["id"] for r in hub.search(query)] == [d.name]
    assert not hub.search("новый")
    append("user", text="новый ответ")
    assert hub.search("новый")
    append("rewind", users=1)
    assert not hub.search("новый")
    assert hub.search("найти")
    log.unlink()
    assert not hub.search("найти")


def test_search_background_refresh_and_unavailable_index(tmp_path):
    hub = server.Hub(tmp_path)
    index = hub.catalog.index
    chat = session.create(tmp_path, interactive=True)
    (chat / "messages.json").write_text('[{"time":1}]')
    log = chat / "log/journal.jsonl"
    log.parent.mkdir(exist_ok=True)
    log.write_text('{"kind":"user","text":"early message"}\n')
    rows = hub.listed_sessions()
    # Reach the background build threshold with independent paths.
    rows.extend(dict(path=tmp_path / str(i), interactive=True) for i in range(99))
    index.warm(rows)
    assert index._building.acquire(timeout=5)
    index._building.release()
    if not index._disabled:
        assert chat in index.excluded("latest")
    log.write_text('{"kind":"user","text":"latest message"}\n')
    assert hub.search("latest")
    index._refresh_after = 0
    index.warm(rows)
    assert index._building.acquire(timeout=5)
    index._building.release()
    assert hub.search("latest")
    assert not hub.search("early")
    if not index._disabled:
        assert chat in index.excluded("early")
    index._disabled = True
    assert hub.search("latest")
    assert not hub.search("early")
