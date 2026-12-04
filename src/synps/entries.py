"""Read and validate Knowledge Base Entries from knowledge/."""

import functools
import hashlib
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import yaml

from synps import git

KNOWLEDGE = "knowledge"
# libyaml's C parser is about 10x faster; fall back where PyYAML was built without it.
SAFE_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

FOLDERS = {"decision": "decisions", "term": "glossary", "status": "status"}
COMMON = {"id", "type", "title"}
REQUIRED = {"decision": COMMON | {"evidence"}, "term": COMMON, "status": COMMON}
OPTIONAL = {"decision": {"tags", "aliases", "replaces"}, "term": {"tags", "aliases"}, "status": set()}
STRINGS = ("id", "title", "replaces")
LISTS = ("tags", "aliases", "evidence")

SLUG = r"[a-z0-9]+(?:-[a-z0-9]+){0,2}"
DECISION_ID = re.compile(rf"(\d{{4}}-\d{{2}}-\d{{2}})-{SLUG}")
TERM_ID = re.compile(SLUG)
STATUS_ID = "project-status"
STATUS_TITLE = "Project Status"
STATUS_PATH = f"{KNOWLEDGE}/status/{STATUS_ID}.md"
# The front matter between two --- lines, then the body; CRLF is accepted so host can edit files in place.
FRONT_MATTER = re.compile(r"---\r?\n(.*?)\r?\n---(?:\r?\n|$)(.*)", re.DOTALL)
JIRA_KEY = re.compile(r"[A-Z][A-Z0-9]+-\d+")
COMMIT = re.compile(r"[0-9a-f]{7,40}")
# Dropped from slugs and from search queries: they would match almost every Entry.
STOPWORDS = set("a an the of for to in on and or is are be with by as at we use uses using from into it its this that our via".split())
WORD = re.compile(r"\w+")

# Each pattern starts with its literal, so the regex engine skips ahead to it; the lookbehind after
# the literal does what a leading \b would, at a tenth of the cost.
SECRETS = re.compile(
    "|".join([
        r"(?i:password(?<!\wpassword)\s*[:=]\s*\S+)",
        r"gh[pousr]_(?<!\wgh[pousr]_)[A-Za-z0-9]{36}",
        r"github_pat_(?<!\wgithub_pat_)\w{20,}",
        r"AKIA(?<!\wAKIA)[0-9A-Z]{16}\b",
        r"ATATT(?<!\wATATT)[A-Za-z0-9_\-=]{8,}",
        r"sk-(?<!\wsk-)[A-Za-z0-9_-]{20,}",
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    ])
)
# Its variable-length prefix cannot start with a literal, but it needs "=", which most Entries lack.
ASSIGNED_SECRET = re.compile(r"(?i:\b[A-Z0-9_]*(?:PASSWORD|SECRET|API_?KEY|TOKEN)\s*=\s*\S{8,})")


class _Loader(SAFE_LOADER):
    """Safe loader that rejects duplicate keys, which PyYAML would silently overwrite."""


def _mapping(loader: _Loader, node: yaml.MappingNode) -> dict:
    mapping = loader.construct_mapping(node)
    if len(mapping) != len(node.value):
        raise yaml.constructor.ConstructorError(None, None, "duplicate key", node.start_mark)
    return mapping


_Loader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping)


@dataclass(frozen=True)
class Entry:
    id: str
    type: str
    title: str
    path: Path
    body: str
    tags: tuple[str, ...] = ()
    evidence: tuple[str, ...] = ()
    replaces: str | None = None
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True)
class Problem:
    path: Path
    reason: str


@dataclass(frozen=True)
class Snapshot:
    """The Knowledge Base as read from its files: what is valid, what is not, what only warns, and its fingerprint."""

    valid: list[Entry]
    invalid: dict[Path, list[str]]
    missing_evidence: dict[str, tuple[str, ...]]
    replaced_by: dict[str, str]
    version: str

    def problems(self) -> list[Problem]:
        """Return every invalid reason, missing Evidence item and unknown id mention, ordered by path."""
        paths = {e.id: e.path for e in self.valid}
        found = [Problem(p, r) for p, rs in self.invalid.items() for r in rs]
        found += [Problem(paths[i], f"evidence not found: {m}") for i, ms in self.missing_evidence.items() for m in ms]
        # A replaced Entry is never edited, so its Replacement is the fix; reporting its mentions would never clear.
        found += [Problem(e.path, f"mentions unknown id: {m}") for e in self.valid if e.id not in self.replaced_by
                  for m in unknown_mentions(e, set(paths))]
        return sorted(found, key=lambda p: p.path)


def unknown_mentions(entry: Entry, ids: set[str]) -> list[str]:
    """Return the Decision ids entry's body names that are not in ids, in order, its own id excepted."""
    mentioned = dict.fromkeys(m.group(0) for m in DECISION_ID.finditer(entry.body))
    return [m for m in mentioned if m not in ids and m != entry.id]


def mentions_term(title: str, text: str) -> bool:
    """Return whether text names the Glossary Term title, plurals included, but not inside a longer word or id."""
    return _term_pattern(title).search(text) is not None


def mentioned_terms(titles: list[str], texts: list[str]) -> list[list[int]]:
    """Return, for each text, the indexes of the titles it mentions, as mentions_term finds them.

    A title is searched for only in the texts holding all its words, the last one perhaps plural,
    so the cost follows the mentions, not titles times texts.
    """
    holding: dict[str, set[int]] = {}
    for i, text in enumerate(texts):
        for word in set(WORD.findall(text.lower())):
            holding.setdefault(word, set()).add(i)
    found: list[list[int]] = [[] for _ in texts]
    for t, title in enumerate(titles):
        words = WORD.findall(title.lower())
        if words:
            *head, last = words
            candidates = set().union(*(holding.get(last + s, set()) for s in ("", "s", "es")))
            candidates = candidates.intersection(*(holding.get(w, set()) for w in head))
        else:
            candidates = range(len(texts))
        for i in sorted(candidates):
            if mentions_term(title, texts[i]):
                found[i].append(t)
    return found


@functools.cache
def _term_pattern(title: str) -> re.Pattern:
    # Title first, so the regex engine skips ahead to it; the lookbehind then checks the character before it.
    title = re.escape(title)
    return re.compile(rf"{title}(?<![\w-]{title})(?:e?s)?(?![\w-])", re.IGNORECASE)


def read_status(root: Path) -> str | None:
    """Return the Project Status body, or None if there is none yet; raise ValueError if the file is invalid."""
    path = root / STATUS_PATH
    if not path.exists():
        return None
    entry, reasons = parse(root, path)
    if reasons:
        raise ValueError(f"Project Status is invalid: {reasons[0]}; run synps check")
    return entry.body


def find_root(start: Path) -> Path | None:
    """Return the nearest directory at or above start that contains knowledge/."""
    for directory in (start, *start.parents):
        if (directory / KNOWLEDGE).is_dir():
            return directory
    return None


def new_id(type_: str, slug: str) -> str:
    """Return the id of a new Entry: a Decision's slug is prefixed with today's date."""
    if type_ == "status":
        return STATUS_ID
    return f"{date.today().isoformat()}-{slug}" if type_ == "decision" else slug


def path_order(parts: Iterable[str]) -> tuple[tuple[str, str], ...]:
    """Return the sort key of a path given as its parts: case-insensitive, the same on every OS.

    The index sorts its stored paths by it too, so both take Entries in one order and agree on which claim wins.
    """
    return tuple((p.casefold(), p) for p in parts)


def path_of(root: Path, type_: str, id_: str) -> Path:
    """Return where the Entry of type_ with id_ is stored."""
    return root / KNOWLEDGE / FOLDERS[type_] / f"{id_}.md"


def id_of(path: str | Path) -> str:
    """Return the id the Entry file at path must have."""
    return Path(path).stem


def date_of(entry: Entry) -> str | None:
    """Return a Decision's creation date from its id, or None for other types."""
    match = DECISION_ID.fullmatch(entry.id)
    return match.group(1) if match and entry.type == "decision" else None


def fingerprint(digests: Iterable[tuple[str, str]]) -> str:
    """Return a short hash of (relative path, content digest) pairs, taken in path order."""
    sha = hashlib.sha256()
    for rel, digest in sorted(digests):
        sha.update(f"{rel}|{digest};".encode())
    return sha.hexdigest()[:16]


def scan(root: Path, paths: Iterable[Path]) -> Snapshot:
    """Read the Entry files at paths in one pass; index.Index.snapshot passes every Entry file.

    Validity and Replacement depend on the Entry files alone, exactly as the index derives them;
    missing Evidence is only a warning on a valid Entry and changes neither. The version is taken
    from the bytes read, so it always describes the Snapshot it comes with.
    """
    parsed: list[Entry] = []
    invalid: dict[Path, list[str]] = {}
    digests: list[tuple[str, str]] = []
    for path in sorted(paths, key=lambda p: path_order(p.parts)):
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            continue  # deleted since it was listed
        # paths are root/...: joining the parts past root is relative_to without its cost per file.
        digests.append(("/".join(path.parts[len(root.parts):]), hashlib.sha256(data).hexdigest()))
        entry, reasons = parse(root, path, data)
        if entry and not reasons:
            parsed.append(entry)
        else:
            invalid[path] = reasons
    cross, replaced_by = cross_check(parsed)
    for problem in cross:
        invalid.setdefault(problem.path, []).append(problem.reason)
    valid = [e for e in parsed if e.path not in invalid]
    missing = _missing(root, valid)
    return Snapshot(valid, dict(sorted(invalid.items())), missing, replaced_by, fingerprint(digests))


def parse(root: Path, path: Path, data: bytes | None = None) -> tuple[Entry | None, list[str]]:
    """Return the Entry in path, or in data already read from it, and the reasons it is invalid on its own.

    Evidence is not looked up.
    """
    try:
        text = _decode(path.read_bytes() if data is None else data)
    except UnicodeDecodeError:
        return None, ["not valid UTF-8"]
    return parse_text(root, path, text)


def read_text(path: Path) -> str:
    """Return an Entry file as text with LF line endings, accepting a UTF-8 BOM and CRLF."""
    return _decode(path.read_bytes())


def _decode(data: bytes) -> str:
    return data.decode("utf-8-sig").replace("\r\n", "\n")


def render(type_: str, id_: str, title: str, body: str = "", *, tags: list[str] = (),
           evidence: list[str] = (), replaces: str | None = None, aliases: list[str] = ()) -> str:
    """Return the file text of an Entry: front matter one field per line, lists inline, then the body."""
    meta = {"id": id_, "type": type_, "title": title}
    if tags:
        meta["tags"] = list(tags)
    if aliases:
        meta["aliases"] = list(aliases)
    if evidence:
        meta["evidence"] = list(evidence)
    if replaces:
        meta["replaces"] = replaces
    front = yaml.dump(meta, Dumper=_Dumper, sort_keys=False, allow_unicode=True, width=10**6)
    return f"---\n{front}---\n" + (f"{body.strip()}\n" if body.strip() else "")


def with_aliases(text: str, aliases: list[str]) -> str:
    """Return Entry file text with its aliases line set to aliases; every other line is kept byte for byte."""
    match = FRONT_MATTER.match(text)
    front = match.group(1)
    line = yaml.dump({"aliases": list(aliases)}, Dumper=_Dumper, allow_unicode=True, width=10**6).rstrip("\n")
    lines = front.split("\n")
    old = [i for i, l in enumerate(lines) if l.startswith("aliases:")]
    if old:
        lines[old[0]] = line
    else:
        after = max(i for i, l in enumerate(lines) if l.startswith(("title:", "tags:")))
        lines.insert(after + 1, line)
    return text[:match.start(1)] + "\n".join(lines) + text[match.end(1):]


class _Dumper(yaml.SafeDumper):
    """Block mapping with inline lists: the documented Entry layout."""


_Dumper.add_representer(list, lambda d, v: d.represent_sequence("tag:yaml.org,2002:seq", v, flow_style=True))


def parse_text(root: Path, path: Path, text: str) -> tuple[Entry | None, list[str]]:
    """Validate text as if it were stored at path, without touching the file."""
    secret = SECRETS.search(text) or ("=" in text and ASSIGNED_SECRET.search(text))
    reasons = ["contains secret-like content"] if secret else []

    match = FRONT_MATTER.match(text)
    if not match:
        return None, reasons + ["missing front matter"]
    try:
        meta = yaml.load(match.group(1), Loader=_Loader)
    except yaml.YAMLError:
        meta = None
    if not isinstance(meta, dict):
        return None, reasons + ["invalid YAML front matter"]

    type_ = meta.get("type")
    if not isinstance(type_, str) or type_ not in FOLDERS:
        return None, reasons + (["missing field: type"] if type_ is None else [f"unknown type: {type_}"])
    reasons += [f"missing field: {f}" for f in sorted(REQUIRED[type_] - meta.keys())]
    reasons += [f"unknown field: {f}" for f in sorted(meta.keys() - REQUIRED[type_] - OPTIONAL[type_])]
    reasons += [f"{f} must be a non-empty string" for f in STRINGS if f in meta and not _text(meta[f])]
    reasons += [f"{f} must be a list of non-empty strings" for f in LISTS
                if meta.get(f) is not None and not (isinstance(meta[f], list) and all(map(_text, meta[f])))]
    # path is always root/knowledge/...: indexing its parts is relative_to without its cost per file.
    if path.parts[len(root.parts) + 1] != FOLDERS[type_]:
        reasons.append(f"type {type_} does not belong in {path.parent.name}/")

    id_ = meta.get("id", "")
    if not isinstance(id_, str):
        id_ = str(id_)  # already reported as not a string
    elif not _valid_id(type_, id_):
        reasons.append(f"invalid {type_} id: {id_}")
    elif id_ != id_of(path):
        reasons.append(f"id {id_} does not match file name")

    evidence = _items(meta, "evidence")
    if type_ == "decision" and "evidence" in meta and not evidence:
        reasons.append("decision needs at least one evidence item")

    entry = Entry(
        id=id_,
        type=type_,
        title=str(meta.get("title", "")),
        path=path,
        body=match.group(2).strip(),
        tags=_items(meta, "tags"),
        evidence=evidence,
        replaces=str(meta["replaces"]) if meta.get("replaces") else None,
        aliases=_items(meta, "aliases"),
    )
    return entry, reasons


def _text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _items(meta: dict, field: str) -> tuple[str, ...]:
    value = meta.get(field)
    return tuple(str(v) for v in value) if isinstance(value, list) else ()


def _valid_id(type_: str, id_: str) -> bool:
    if type_ == "status":
        return id_ == STATUS_ID
    if type_ == "term":
        return bool(TERM_ID.fullmatch(id_))
    match = DECISION_ID.fullmatch(id_)
    if not match:
        return False
    try:
        date.fromisoformat(match.group(1))
    except ValueError:
        return False
    return True


def missing_evidence(root: Path, entry: Entry) -> tuple[str, ...]:
    """Return the Evidence items that are not a Jira key, a file inside root or a commit."""
    return _missing(root, [entry]).get(entry.id, ())


def _missing(root: Path, valid: list[Entry]) -> dict[str, tuple[str, ...]]:
    """Return {id: Evidence items not found}, looking up each distinct item once and every commit in one git call."""
    items = {i for e in valid for i in e.evidence}
    top = root.resolve()
    found = {i for i in items if JIRA_KEY.fullmatch(i) or _is_file(root, top, i)}
    found |= git.commits(root, sorted(i for i in items - found if COMMIT.fullmatch(i)))
    return {e.id: m for e in valid if (m := tuple(i for i in e.evidence if i not in found))}


def _is_file(root: Path, top: Path, item: str) -> bool:
    """Return whether item names a file inside the project; top is root resolved."""
    path = (root / item).resolve()
    return not Path(item).is_absolute() and path.is_relative_to(top) and path.is_file()


def cross_check(entries: list[Entry]) -> tuple[list[Problem], dict[str, str]]:
    """Return cross-Entry problems and {Replaced id: id of the valid Entry that replaces it}.

    Entries are taken in the order given, so the earlier claim on an id or a replacement wins.
    """
    problems: list[Problem] = []
    seen: dict[str, Entry] = {}
    for entry in entries:
        key = entry.id.casefold()
        if key in seen:
            problems.append(Problem(entry.path, f"duplicate id: {entry.id}"))
        else:
            seen[key] = entry

    unique = list(seen.values())
    decisions = {e.id for e in unique if e.type == "decision"}
    replaced_by: dict[str, str] = {}
    for entry in unique:
        target = entry.replaces
        if target is None:
            continue
        if target not in decisions:
            problems.append(Problem(entry.path, f"replaces unknown decision: {target}"))
        elif target in replaced_by:
            problems.append(Problem(entry.path, f"{target} is already replaced by {replaced_by[target]}"))
        else:
            replaced_by[target] = entry.id

    # Each Decision has at most one outgoing replacement link. Track the current path
    # so a chain that enters a cycle from outside it also terminates.
    replaces = {by: target for target, by in replaced_by.items()}
    cycle = set()
    checked = set()
    by_id = {entry.id: entry for entry in unique}
    for entry in unique:
        if entry.id in checked:
            continue
        path = []
        positions = {}
        current = entry.id
        while current in replaces and current not in checked and current not in positions:
            positions[current] = len(path)
            path.append(current)
            current = replaces[current]
        if current in positions:
            for id_ in path[positions[current]:]:
                cycle.add(id_)
                problems.append(Problem(by_id[id_].path, f"replacement cycle: {id_}"))
        checked.update(path)
    return problems, {t: by for t, by in replaced_by.items() if t not in cycle}
