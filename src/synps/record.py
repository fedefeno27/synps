"""Record Entries: every write goes through the Writer, which validates, writes and commits one file at a time."""

import re
import unicodedata
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

from synps import budget, entries, git, index


class Rejected(Exception):
    """The Entry was not written; args hold one line per reason."""


class Writer:
    """The one way to write an Entry: check it, write it and commit it alone, or raise Rejected."""

    def __init__(self, root: Path, kb: index.Index):
        self.root = root
        self.kb = kb

    def write(self, path: Path, text: str, message: str, *, new: bool, reasons: list[str] = ()) -> None:
        """Write text to path and commit it; a new Entry must not exist yet and must agree with every other Entry.

        reasons are the caller's own objections, rejected together with what validation finds.
        """
        if new and (path.exists() or self.kb.find(entries.id_of(path))):
            raise Rejected(f"already exists: {entries.id_of(path)}")
        entry, found = entries.parse_text(self.root, path, text)
        found += reasons
        if entry and new:
            found += [f"evidence not found: {m}" for m in entries.missing_evidence(self.root, entry)]
            found += self.kb.conflicts(entry)
        if found:
            raise Rejected(*[f"rejected: {r}" for r in found])
        _commit(self.root, path, text, message, replace=not new)


@contextmanager
def writer(root: Path) -> Iterator[Writer]:
    """Yield the Writer; the SYNPS writer lock is held from its checks to the git commit, so writers queue."""
    with index.session(root, write=True) as kb:
        yield Writer(root, kb)


def slugify(title: str) -> str:
    """Return the first 3 meaningful ASCII words of title joined by hyphens."""
    ascii_ = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode().lower()
    return "-".join([w for w in re.findall(r"[a-z0-9]+", ascii_) if w not in entries.STOPWORDS][:3])


def add(root: Path, type_: str, title: str, *, slug: str | None = None, tags: list[str] = (),
        evidence: list[str] = (), body: str = "", replaces: str | None = None, aliases: list[str] = ()) -> str:
    """Write a new Entry and commit it alone; return its id or raise Rejected."""
    slug = slug or slugify(title)
    if not slug:
        raise Rejected("cannot make an id from the title; pass --slug")
    id_ = entries.new_id(type_, slug)
    text = entries.render(type_, id_, title, body, tags=tags, evidence=evidence, replaces=replaces, aliases=aliases)
    with writer(root) as w:
        w.write(entries.path_of(root, type_, id_), text, f"Record {type_} {id_}: {title}", new=True)
    return id_


def add_aliases(root: Path, id_: str, aliases: list[str]) -> int:
    """Add aliases to an existing Entry and commit it alone; return how many were new or raise Rejected.

    Aliases are the one field written after recording: they change what finds an Entry, never what it says.
    """
    with writer(root) as w:
        old = w.kb.entry(id_)
        if old is None:
            raise Rejected(f"rejected: unknown Entry: {id_}")
        if old.type == "status":
            raise Rejected("rejected: Project Status takes no aliases")
        known = {a.casefold() for a in old.aliases}
        new = [a for a in dict.fromkeys(a.strip() for a in aliases) if a and a.casefold() not in known]
        if not new:
            raise Rejected("rejected: no new aliases")
        text = entries.with_aliases(entries.read_text(old.path), [*old.aliases, *new])
        entry, _ = entries.parse_text(root, old.path, text)
        # A stray block-style aliases list could hide other fields; refuse rather than change them.
        changed = entry and replace(entry, aliases=()) != replace(old, aliases=())
        w.write(old.path, text, f"Add aliases to {old.id}", new=False,
                reasons=["aliases line could not be updated alone"] if changed else [])
    return len(new)


def set_status(root: Path, body: str) -> None:
    """Replace Project Status and commit it alone, or raise Rejected."""
    try:
        limit = budget.limit("SYNPS_STATUS_LINES", 20)
    except budget.InvalidLimit as error:
        raise Rejected(f"rejected: {error}") from error
    lines = len(body.strip().splitlines())
    reasons = ["Project Status is empty"] if lines == 0 else []
    if lines > limit:
        reasons.append(f"Project Status has {lines} lines; the limit is {limit}")
    text = entries.render("status", entries.STATUS_ID, entries.STATUS_TITLE, body)
    with writer(root) as w:
        w.write(root / entries.STATUS_PATH, text, "Update Project Status", new=False, reasons=reasons)


def _commit(root: Path, path: Path, text: str, message: str, replace: bool = False) -> None:
    """Write path and commit only it; on any git failure restore what was there before."""
    if git.query(root, "rev-parse", "--is-inside-work-tree") is None:
        raise Rejected("not committed, nothing written: not a git repository")
    path.parent.mkdir(parents=True, exist_ok=True)
    old = path.read_bytes() if replace and path.exists() else None
    with open(path, "wb" if replace else "xb") as f:  # x: never overwrite, even if another process just created it
        f.write(text.encode("utf-8"))
    rel = path.relative_to(root).as_posix()
    try:
        git.run(root, "add", "--", rel)
        git.run(root, "commit", "--only", "-q", "-m", message, "--", rel)
    except git.GitError as error:
        if old is None:
            git.query(root, "rm", "--cached", "-q", "--ignore-unmatch", "--", rel)
            path.unlink()
        else:
            git.query(root, "reset", "-q", "--", rel)
            path.write_bytes(old)
        raise Rejected(f"not committed, nothing written: {error}") from error
