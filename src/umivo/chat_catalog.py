"""Per-server sidebar cache and disposable search accelerator. JSON files stay authoritative."""

from __future__ import annotations

import os
import threading
import time

from umivo import session

try:
    import sqlite3
except ImportError:  # minimal Python builds
    sqlite3 = None


def stamp(path):
    try:
        st = os.stat(path)
        return st.st_mtime_ns, st.st_ctime_ns, st.st_ino, st.st_size
    except OSError:
        return None


class Catalog:
    def __init__(self):
        self._lock = threading.Lock()
        self._rows = {}
        self.index = SearchIndex()

    def sessions(self):
        root = session.sessions_dir()
        with self._lock:
            rows, found = {}, []
            if not root.is_dir():
                return []
            for name in os.listdir(root):
                d = root / name
                base = str(d) + os.sep
                version = (
                    stamp(base + "session.json"),
                    stamp(base + ".state/meta.json"),
                    stamp(base + "messages.json"),
                )
                if version[0] is None:
                    continue
                old = self._rows.get(d)
                if (
                    old
                    and old[0] == version
                    and (old[1] is None or old[1] == self._title_stamp(base))
                ):
                    row = old[2]
                else:
                    try:
                        row = session.info(d, sidebar=True)
                    except OSError:
                        continue  # deleted while listing
                    if not row:
                        continue
                    title = (
                        self._title_stamp(base)
                        if row.pop("_derived_title", False)
                        else None
                    )
                    old = (version, title, row)
                rows[d] = old
                if row.get("turns") or row.get("has_messages"):
                    found.append(row)
            self._rows = rows
        return found

    @staticmethod
    def _title_stamp(base):
        return stamp(base + "transcript.json"), stamp(
            base + ".state/transcript.last_good.json"
        )


class SearchIndex:
    """Contentless in-memory trigram postings. Only skip a file if its exact version was indexed."""

    def __init__(self):
        self._lock = threading.Lock()
        self._building = threading.Lock()
        self._versions = {}
        self._refresh_after = 0.0
        self._db = None
        self._disabled = sqlite3 is None or sqlite3.sqlite_version_info < (3, 43)

    def warm(self, rows):
        if self._disabled or len(rows) < 100 or time.monotonic() < self._refresh_after:
            return
        if not self._building.acquire(False):
            return
        threading.Thread(
            target=self._build, args=(tuple(rows),), daemon=True, name="chat-search"
        ).start()

    def _build(self, rows):
        try:
            with self._lock:
                if self._db is None:
                    self._db = sqlite3.connect(
                        ":memory:", check_same_thread=False, isolation_level=None
                    )
                    self._db.execute("PRAGMA temp_store=MEMORY")
                    self._db.execute("PRAGMA max_page_count=16384")
                    self._db.execute(
                        "CREATE VIRTUAL TABLE docs USING fts5(body, tokenize='trigram case_sensitive 1', "
                        "content='', contentless_delete=1, detail=none)"
                    )
            paths = {r["path"] for r in rows if r.get("interactive")}
            with self._lock:
                for d in self._versions.keys() - paths:
                    self._db.execute(
                        "DELETE FROM docs WHERE rowid=?", (self._versions.pop(d)[1],)
                    )
            for row in rows:
                d = row["path"]
                if d not in paths:
                    continue
                path = d / "log/journal.jsonl"
                version = stamp(path)
                old = self._versions.get(d)
                if (
                    not version
                    or (old and old[0] == version)
                    or version[-1] > 4_000_000
                ):
                    continue
                try:
                    text = path.read_text(encoding="utf8", errors="replace").lower()
                except OSError:
                    continue
                with self._lock:
                    if old:
                        self._versions.pop(d)
                        self._db.execute("DELETE FROM docs WHERE rowid=?", (old[1],))
                    key = self._db.execute(
                        "INSERT INTO docs(body) VALUES (?)", (text,)
                    ).lastrowid
                    self._versions[d] = (version, key)
        except sqlite3.Error:
            with self._lock:
                self._disabled = True
                self._versions.clear()
                self._db = None
        finally:
            # During this interval changed files are still searched directly.
            self._refresh_after = time.monotonic() + 30
            self._building.release()

    def excluded(self, text):
        # detail=none stores no offsets. Verify candidates against the actual timeline in Hub.search.
        if len(text) < 3 or self._disabled:
            return {}
        with self._lock:
            if not self._versions:
                return {}
            query = " AND ".join(
                '"' + part.replace('"', '""') + '"' for part in {text[:3], text[-3:]}
            )
            try:
                matches = {
                    r[0]
                    for r in self._db.execute(
                        "SELECT rowid FROM docs WHERE docs MATCH ?", (query,)
                    )
                }
            except sqlite3.Error:
                return {}
            return {
                d: version
                for d, (version, key) in self._versions.items()
                if key not in matches
            }
