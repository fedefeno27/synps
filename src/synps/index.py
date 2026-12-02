"""Derived SQLite FTS5 index over the Knowledge Base, brought up to date by every session."""

import difflib
import hashlib
import os
import re
import sqlite3
import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from synps import entries

VERSION = 7
INDEX = ".index.sqlite"
MISSES = ".misses.log"
IGNORE = f"{INDEX}*\n{MISSES}\n"
LOCK_TIMEOUT = 30.0
# A file modified this close to its indexing may change again within the same timestamp tick
# (FAT keeps 2 s), so its stored digest is not trusted: the same rule as git's racy-clean check.
RACY_NS = 2 * 10**9
# Fuzzy fallback for explicit search only: shorter stems and looser matches mis-expanded logged prompts.
MIN_FUZZY = 5
FUZZY_CUTOFF = 0.8
CAMEL_PIECE = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")

SCHEMA = """
CREATE TABLE files (path TEXT PRIMARY KEY, mtime_ns INTEGER, size INTEGER, digest TEXT, seen_ns INTEGER);
CREATE TABLE entries (rowid INTEGER PRIMARY KEY, path TEXT UNIQUE, id TEXT COLLATE NOCASE, type TEXT, title TEXT, replaces TEXT, valid INTEGER NOT NULL DEFAULT 1, replaced_by TEXT);
CREATE TABLE tags (path TEXT, tag TEXT);
CREATE INDEX tags_path ON tags (path);
CREATE INDEX entries_id ON entries (id);
CREATE VIRTUAL TABLE fts USING fts5 (title, body, tags, idents, aliases, tokenize = 'porter unicode61');
"""
# bm25 column weights: title, body, tags, idents, aliases. Aliases weigh as body: at the tag weight
# they outranked the Entries a query named (bench/recall.py).
RANK = "bm25(fts, 10.0, 1.0, 5.0, 1.0, 1.0)"


@dataclass(frozen=True)
class Hit:
    id: str
    title: str
    snippet: str
    replaced_by: str | None


@dataclass(frozen=True)
class Found:
    path: str
    type: str
    replaced_by: str | None


@contextmanager
def session(root: Path, write: bool = False) -> Iterator["Index"]:
    """Yield the index brought up to date with the Entry files, then close it.

    With write, hold the SYNPS writer lock for the whole block, so writers queue; it is released on exit.
    """
    path = root / entries.KNOWLEDGE / INDEX
    try:
        con = _open(path)
    except sqlite3.DatabaseError as error:
        if _is_locked(error):
            raise
        path.unlink()
        con = _open(path)
    try:
        if write:
            _begin_immediate(con)
            _apply(con, root)
        elif _stale(*_stat_all(con, root)):
            with con:
                _begin_immediate(con)
                # Stat again under the lock: another process may have refreshed meanwhile.
                _apply(con, root)
        yield Index(root, con)
    finally:
        if con.in_transaction:
            con.commit()
        con.close()


class Index:
    """A fresh view of the Knowledge Base: search, lookup and cross-Entry checks."""

    def __init__(self, root: Path, con: sqlite3.Connection):
        self._root = root
        self._con = con

    def search(self, query: str, type_: str | None = None, tag: str | None = None,
               history: bool = False, limit: int = 10, log: bool = False,
               prefixes: Iterable[str] = ()) -> list[Hit]:
        """Return ranked Hits for any meaningful word in query or prefix; if log, record a query that matches nothing."""
        words = [_quote(w) for w in _words(query)] + [_quote(p) + "*" for p in prefixes]
        if not words:
            return []
        sql = f"""
            SELECT e.id, e.title, snippet(fts, 1, '', '', '...', 16), e.replaced_by
            FROM fts JOIN entries e ON e.rowid = fts.rowid
            WHERE fts MATCH ?
              AND e.valid = 1
              AND (? IS NULL OR e.type = ?)
              AND (? IS NULL OR EXISTS (SELECT 1 FROM tags t WHERE t.path = e.path AND t.tag = ?))
              AND (? OR e.replaced_by IS NULL)
            ORDER BY {RANK}, e.id LIMIT ?"""
        rows = self._con.execute(sql, (" OR ".join(words), type_, type_, tag, tag, history, limit))
        hits = [Hit(i, t, " ".join(s.split()), b) for i, t, s, b in rows]
        if log and not hits:
            self._log_miss(query)
        return hits

    def _log_miss(self, query: str) -> None:
        line = " ".join(query.split())
        with open(self._root / entries.KNOWLEDGE / MISSES, "a", encoding="utf-8") as log:
            log.write(f"{datetime.now().isoformat(timespec='seconds')}\t{line}\n")

    def search_or_closest(self, query: str, type_: str | None = None, tag: str | None = None,
                          history: bool = False, limit: int = 10,
                          log: bool = False) -> tuple[list[Hit], list[str]]:
        """Search; a quoted phrase must appear exactly. If nothing matches and nothing is quoted, search the closest indexed words."""
        phrases = _phrases(query)
        if phrases:
            return self._search_exact(query, phrases, type_, tag, history, limit, log), []
        hits = self.search(query, type_, tag, history, limit, log)
        closest = [] if hits else self.closest(query)
        if closest:
            hits = self.search(query, type_, tag, history, limit, prefixes=closest)
        return hits, closest

    def _search_exact(self, query: str, phrases: list[str], type_: str | None, tag: str | None,
                      history: bool, limit: int, log: bool) -> list[Hit]:
        """Rank by every word as search does, then keep the Entries whose title, body or tags hold each phrase."""
        patterns = [re.compile(r"(?<!\w)" + r"\s+".join(map(re.escape, p.split())) + r"(?!\w)", re.IGNORECASE)
                    for p in phrases]
        hits = []
        for hit in self.search(query, type_, tag, history, limit=-1):
            text = "\n".join(self._con.execute(
                "SELECT fts.title, fts.body, fts.tags FROM fts JOIN entries e ON e.rowid = fts.rowid WHERE e.id = ?",
                (hit.id,)).fetchone())
            if all(p.search(text) for p in patterns):
                hits.append(hit)
                if len(hits) == limit:
                    break
        if log and not hits:
            self._log_miss(query)
        return hits

    def closest(self, query: str) -> list[str]:
        """Return, for each query word not in the index, the closest indexed (stemmed) word, if one is close enough."""
        con = self._con
        con.execute("CREATE VIRTUAL TABLE IF NOT EXISTS temp.vocab USING fts5vocab(main, fts, row)")
        con.execute("CREATE VIRTUAL TABLE IF NOT EXISTS temp.probe USING fts5 (x, tokenize = 'porter unicode61')")
        con.execute("CREATE VIRTUAL TABLE IF NOT EXISTS temp.probe_vocab USING fts5vocab(temp, probe, instance)")
        con.execute("DELETE FROM temp.probe")
        con.execute("INSERT INTO temp.probe VALUES (?)", (" ".join(_words(query)),))
        stems = [s for (s,) in con.execute("SELECT term FROM temp.probe_vocab ORDER BY offset")]
        vocab = {t for (t,) in con.execute("SELECT term FROM temp.vocab")}
        found = []
        for stem in dict.fromkeys(stems):
            if len(stem) >= MIN_FUZZY and stem not in vocab:
                found += difflib.get_close_matches(stem, vocab, n=1, cutoff=FUZZY_CUTOFF)
        return found

    def fingerprint(self) -> str:
        """Return a short hash of every Entry file's path and content; it changes when any file does."""
        return entries.fingerprint(self._con.execute("SELECT path, digest FROM files"))

    def snapshot(self) -> entries.Snapshot:
        """Return every Entry file read from disk, with its problems, Replacement and fingerprint.

        check, review and the Viewer read the Knowledge Base here: missing Evidence is found only
        when read, and the fingerprint is taken from the
        same bytes, so it never describes a different read.
        """
        return entries.scan(self._root, [self._root / rel for rel in _walk(self._root)])

    def find(self, id_: str) -> Found | None:
        """Return where the Entry with id_ lives, its type and the id that replaced it, if any."""
        row = self._con.execute(
            "SELECT path, type, replaced_by FROM entries WHERE id = ? COLLATE NOCASE AND valid = 1"
            " ORDER BY path LIMIT 1",
            (id_,),
        ).fetchone()
        return Found(*row) if row else None

    def entry(self, id_: str) -> entries.Entry | None:
        """Return the valid Entry with id_, read from its file, or None if there is none or the file is gone."""
        found = self.find(id_)
        return self._read(found.path) if found else None

    def _read(self, rel: str) -> entries.Entry | None:
        try:
            return entries.parse(self._root, self._root / rel)[0]
        except FileNotFoundError:
            return None  # deleted since the last refresh

    def active_decisions(self) -> list[tuple[str, str]]:
        """Return (id, title) of every Decision not Replaced, newest first."""
        return self._con.execute(
            "SELECT id, title FROM entries WHERE type = 'decision' AND valid = 1 AND replaced_by IS NULL"
            " ORDER BY id DESC"
        ).fetchall()

    def terms(self, mentioned_in: str) -> list[entries.Entry]:
        """Return the Glossary Terms that text mentions, read from their files, ordered by id.

        Titles are matched in the index, so only the mentioned Terms' files are read.
        """
        rows = self._con.execute("SELECT path, title FROM entries WHERE type = 'term' AND valid = 1 ORDER BY id").fetchall()
        named = entries.mentioned_terms([title for _, title in rows], [mentioned_in])[0]
        return [e for i in named if (e := self._read(rows[i][0]))]

    def conflicts(self, entry: entries.Entry) -> list[str]:
        """Return why entry, added after every indexed Entry, would fail cross-Entry validation."""
        problems, _ = entries.cross_check(_indexed(self._con, self._root) + [entry])
        return [p.reason for p in problems if p.path == entry.path]


def _apply(con: sqlite3.Connection, root: Path) -> None:
    known, disk = _stat_all(con, root)
    changed, gone = _stale(known, disk) or (set(), set())
    for rel in changed | gone:
        _delete(con, rel)
    for rel in sorted(changed):
        _insert(con, root, rel, disk[rel])
    _reconcile(con, root)


def _open(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(path, timeout=0.25, isolation_level=None)
    try:
        version = con.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            _begin_immediate(con)
            # Re-read under the lock: a parallel process may have created the schema meanwhile.
            version = con.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                # Not executescript: it commits first, which would drop the lock.
                for statement in filter(str.strip, SCHEMA.split(";")):
                    con.execute(statement)
                con.execute(f"PRAGMA user_version = {VERSION}")
                version = VERSION
            con.execute("COMMIT")
        if version != VERSION:
            raise sqlite3.DatabaseError(f"index version {version}")
    except sqlite3.DatabaseError:
        con.close()
        raise
    return con


Known = dict[str, tuple[int, int, str, int]]
Disk = dict[str, tuple[int, int]]


def _stat_all(con: sqlite3.Connection, root: Path) -> tuple[Known, Disk]:
    """Return the indexed {path: (mtime_ns, size, digest, seen_ns)} and the files on disk as {path: (mtime_ns, size)}."""
    known = {p: (m, s, d, n) for p, m, s, d, n in con.execute("SELECT path, mtime_ns, size, digest, seen_ns FROM files")}
    return known, _walk(root)


def _walk(root: Path) -> Disk:
    """Return {relative path: (mtime_ns, size)} for every Entry file: each *.md under knowledge/ not starting with a dot.

    os.scandir and plain strings: on Windows the listing carries the stat, and pathlib costs more than the disk.
    """
    disk: Disk = {}
    pending = [(os.path.join(root, entries.KNOWLEDGE), entries.KNOWLEDGE)]
    while pending:
        folder, rel = pending.pop()
        try:
            listing = list(os.scandir(folder))
        except FileNotFoundError:
            continue
        for item in listing:
            try:
                if item.is_dir(follow_symlinks=False):
                    pending.append((item.path, f"{rel}/{item.name}"))
                elif item.name.endswith(".md") and not item.name.startswith(".") and item.is_file():
                    stat = item.stat()
                    disk[f"{rel}/{item.name}"] = (stat.st_mtime_ns, stat.st_size)
            except FileNotFoundError:
                continue  # deleted while listing; the next refresh sees it gone
    return disk


def _trusted(row: tuple[int, int, str, int]) -> bool:
    """Return whether a stored row still describes a file whose stat has not changed."""
    mtime_ns, _, _, seen_ns = row
    return mtime_ns + RACY_NS <= seen_ns


def _stale(known: Known, disk: Disk) -> tuple[set[str], set[str]] | None:
    # An untrusted row is re-indexed even if its stat is unchanged, so its new seen_ns can make it trusted.
    changed = {rel for rel, stat in disk.items() if rel not in known or known[rel][:2] != stat or not _trusted(known[rel])}
    gone = known.keys() - disk.keys()
    return (changed, gone) if changed or gone else None


def _delete(con: sqlite3.Connection, rel: str) -> None:
    con.execute("DELETE FROM fts WHERE rowid IN (SELECT rowid FROM entries WHERE path = ?)", (rel,))
    con.execute("DELETE FROM entries WHERE path = ?", (rel,))
    con.execute("DELETE FROM tags WHERE path = ?", (rel,))
    con.execute("DELETE FROM files WHERE path = ?", (rel,))


def _insert(con: sqlite3.Connection, root: Path, rel: str, stat: tuple[int, int]) -> None:
    try:
        data = (root / rel).read_bytes()
    except FileNotFoundError:
        return  # deleted after listing; the next refresh sees it gone
    entry, reasons = entries.parse(root, root / rel, data)
    con.execute("INSERT INTO files VALUES (?, ?, ?, ?, ?)", (rel, *stat, hashlib.sha256(data).hexdigest(), time.time_ns()))
    if entry is None or reasons:
        return
    cur = con.execute(
        "INSERT INTO entries (path, id, type, title, replaces, valid) VALUES (?, ?, ?, ?, ?, 1)",
        (rel, entry.id, entry.type, entry.title, entry.replaces),
    )
    con.executemany("INSERT INTO tags VALUES (?, ?)", [(rel, t) for t in entry.tags])
    con.execute(
        "INSERT INTO fts (rowid, title, body, tags, idents, aliases) VALUES (?, ?, ?, ?, ?, ?)",
        (cur.lastrowid, entry.title, entry.body, " ".join(entry.tags), _split_identifiers(f"{entry.title} {entry.body}"),
         " ".join(entry.aliases)),
    )


def _reconcile(con: sqlite3.Connection, root: Path) -> None:
    """Store cross-Entry validity and Replacement, derived exactly as synps check derives them."""
    problems, replaced_by = entries.cross_check(_indexed(con, root))
    con.execute("UPDATE entries SET valid = 1, replaced_by = NULL")
    for problem in problems:
        con.execute("UPDATE entries SET valid = 0 WHERE path = ?", (problem.path.relative_to(root).as_posix(),))
    con.executemany("UPDATE entries SET replaced_by = ? WHERE id = ?", [(by, id_) for id_, by in replaced_by.items()])


def _indexed(con: sqlite3.Connection, root: Path) -> list[entries.Entry]:
    """Return every Entry valid on its own, in path order, with only what cross_check reads."""
    rows = con.execute("SELECT path, id, type, title, replaces FROM entries").fetchall()
    rows.sort(key=lambda row: entries.path_order(row[0].split("/")))
    return [entries.Entry(id=i, type=t, title=ti, path=root / p, body="", replaces=s) for p, i, t, ti, s in rows]


def _is_locked(error: sqlite3.DatabaseError) -> bool:
    return isinstance(error, sqlite3.OperationalError) and any(
        word in str(error).casefold() for word in ("locked", "busy")
    )


def _begin_immediate(con: sqlite3.Connection) -> None:
    deadline = time.monotonic() + LOCK_TIMEOUT
    while True:
        try:
            con.execute("BEGIN IMMEDIATE")
            return
        except sqlite3.OperationalError as error:
            if not _is_locked(error) or time.monotonic() >= deadline:
                raise
            time.sleep(0.05)


def _words(query: str) -> list[str]:
    """Return the meaningful words of query, casefolded, each once.

    Repeated words make FTS5 rescan the same postings once per copy.
    """
    unique = dict.fromkeys(w.casefold() for w in query.split() if re.search(r"\w", w))
    return [w for w in unique if w not in entries.STOPWORDS]


def _phrases(query: str) -> list[str]:
    """Return the quoted phrases in query that hold a word, whitespace collapsed."""
    return [" ".join(p.split()) for p in re.findall(r'"([^"]*)"', query) if re.search(r"\w", p)]


def _quote(word: str) -> str:
    return '"' + word.replace('"', '""') + '"'


def _split_identifiers(text: str) -> str:
    """Return the parts of camelCase words, so 'fetch' finds 'fetchAll'."""
    parts = []
    for word in re.findall(r"[A-Za-z0-9]+", text):
        if word[1:].islower() and word.isalpha():
            continue  # lowercase or Capitalised: always one piece
        pieces = CAMEL_PIECE.findall(word)
        if len(pieces) > 1:
            parts += pieces
    return " ".join(parts)
