import os
import time
from pathlib import Path

import pytest
from typer.testing import CliRunner

from synps import index
from synps.cli import app

runner = CliRunner()


def write(root: Path, rel: str, text: str) -> Path:
    path = root / "knowledge" / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def decision(id_: str, title: str, body: str, extra: str = "") -> str:
    return f"---\nid: {id_}\ntype: decision\ntitle: {title}\nevidence: [README.md]\n{extra}---\n{body}\n"


def term(id_: str, title: str, body: str, tags: str = "[]") -> str:
    return f"---\nid: {id_}\ntype: term\ntitle: {title}\ntags: {tags}\n---\n{body}\n"


@pytest.fixture
def root(tmp_path: Path, monkeypatch) -> Path:
    (tmp_path / "README.md").write_text("x", encoding="utf-8")
    write(tmp_path, "decisions/2026-11-01-sqlite-truth.md",
          decision("2026-11-01-sqlite-truth", "SQLite is the source of truth", "Store Entries in SQLite."))
    write(tmp_path, "decisions/2026-11-02-markdown-source.md",
          decision("2026-11-02-markdown-source", "Markdown is the source of truth",
                   "Entries are Markdown files; the index is derived and calls fetchAll on refresh.",
                   extra="replaces: 2026-11-01-sqlite-truth\n"))
    write(tmp_path, "glossary/brief.md", term("brief", "Brief", "Size-capped context for a sub-agent.", "[agents]"))
    monkeypatch.chdir(tmp_path)
    return tmp_path


def run(*args: str):
    return runner.invoke(app, list(args))


def ids(output: str) -> list[str]:
    return [line.split(" | ")[0] for line in output.splitlines()]


def test_search_prints_one_compact_line_per_hit(root):
    result = run("search", "derived index")

    assert result.exit_code == 0
    assert result.output.splitlines() == [
        "2026-11-02-markdown-source | Markdown is the source of truth"
        " | Entries are Markdown files; the index is derived and calls fetchAll on refresh."
    ]


def test_replaced_decisions_are_hidden_unless_history(root):
    assert ids(run("search", "truth").output) == ["2026-11-02-markdown-source"]

    history = run("search", "truth", "--history").output
    assert "2026-11-01-sqlite-truth | SQLite is the source of truth | " in history
    assert "[replaced by 2026-11-02-markdown-source]" in history


def test_filter_by_type_and_tag(root):
    assert ids(run("search", "source sub-agent", "--type", "term").output) == ["brief"]
    assert ids(run("search", "source sub-agent", "--tag", "agents").output) == ["brief"]
    assert run("search", "brief", "--tag", "storage").output == "no matches\n"


def test_camel_case_identifier_found_by_its_parts(root):
    assert ids(run("search", "fetch").output) == ["2026-11-02-markdown-source"]


@pytest.mark.parametrize("query", ['synps-search', '"unbalanced', "a AND OR NOT (", "*", "--", "NEAR(a b)", "'"])
def test_punctuation_never_crashes(root, query):
    result = run("search", "--", query)
    assert result.exit_code == 0


def test_stemming_matches_plural(root):
    assert ids(run("search", "entry").output)[0] == "2026-11-02-markdown-source"


def test_no_matches_is_logged(root):
    result = run("search", "kubernetes")

    assert result.output == "no matches\n"
    assert (root / "knowledge" / ".misses.log").read_text(encoding="utf-8").endswith("\tkubernetes\n")


def test_no_matches_falls_back_to_the_closest_indexed_word(root):
    write(root, "decisions/2026-11-03-mit.md", decision("2026-11-03-mit", "License under MIT", "Ship the license file."))

    result = run("search", "licence")

    assert result.output.splitlines()[0] == "no matches for licence; closest indexed word: licens*"
    assert ids(result.output)[1:] == ["2026-11-03-mit"]
    assert (root / "knowledge" / ".misses.log").read_text(encoding="utf-8").endswith("\tlicence\n")


def test_fallback_skips_short_words(root):
    assert run("search", "brif").output == "no matches\n"


def test_new_changed_and_deleted_files_are_reflected(root):
    run("search", "truth")
    write(root, "glossary/entry.md", term("entry", "Entry", "One file with front matter about kubernetes."))
    assert ids(run("search", "kubernetes").output) == ["entry"]

    path = root / "knowledge" / "glossary" / "brief.md"
    path.write_text(term("brief", "Brief", "Now about helm charts."), encoding="utf-8")
    os.utime(path, ns=(path.stat().st_mtime_ns + 10**9,) * 2)
    assert ids(run("search", "helm").output) == ["brief"]

    (root / "knowledge" / "glossary" / "entry.md").unlink()
    assert run("search", "kubernetes").output == "no matches\n"


def test_invalid_entries_are_not_indexed(root):
    write(root, "glossary/bad.md", "kubernetes without front matter\n")
    assert run("search", "kubernetes").output == "no matches\n"


def test_cross_entry_invalid_entries_are_not_indexed(root):
    write(root, "decisions/archive/2026-11-01-sqlite-truth.md",
          decision("2026-11-01-sqlite-truth", "SQLite is the source of truth", "Duplicate."))
    write(root, "decisions/2026-11-03-bad-link.md",
          decision("2026-11-03-bad-link", "Bad Link", "Broken.",
                   extra="replaces: does-not-exist\n"))

    assert ids(run("search", "truth", "--history").output) == [
        "2026-11-01-sqlite-truth", "2026-11-02-markdown-source"
    ]
    assert run("search", "bad").output == "no matches\n"


def test_same_stat_rewrite_is_reflected(root):
    path = write(root, "glossary/cache.md", term("cache", "Alpha", "Old body."))
    assert ids(run("search", "alpha").output) == ["cache"]

    stat = path.stat()
    path.write_text(term("cache", "Gamma", "New body."), encoding="utf-8")
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))

    assert run("search", "alpha").output == "no matches\n"
    assert ids(run("search", "gamma").output) == ["cache"]


@pytest.mark.parametrize("damage", [b"not a database at all" * 100, b""])
def test_corrupt_or_empty_index_is_rebuilt(root, damage):
    run("search", "truth")
    (root / "knowledge" / ".index.sqlite").write_bytes(damage)

    assert ids(run("search", "truth").output) == ["2026-11-02-markdown-source"]


def test_file_deleted_during_refresh_is_skipped(root, monkeypatch):
    from synps import index

    walk = index._walk
    monkeypatch.setattr(index, "_walk", lambda r: walk(r) | {"knowledge/glossary/vanished.md": (0, 1)})

    assert ids(run("search", "brief").output) == ["brief"]


def test_repeated_words_are_searched_once(root):
    for i in range(200):
        write(root, f"glossary/t{i}.md", term(f"t{i}", f"Term {i}", "truth " * 50))
    run("search", "warm")
    start = time.perf_counter()
    result = run("search", "truth " * 2000 + "TRUTH")

    assert result.exit_code == 0
    assert time.perf_counter() - start < 2


def test_show_prints_one_full_entry_with_replaced_by(root):
    result = run("show", "2026-11-01-sqlite-truth")

    assert result.exit_code == 0
    assert result.output == (
        decision("2026-11-01-sqlite-truth", "SQLite is the source of truth", "Store Entries in SQLite.")
        + "replaced_by: 2026-11-02-markdown-source\n"
    )


def test_show_unknown_id(root):
    result = run("show", "nope")

    assert result.exit_code == 1
    assert result.output == "unknown id: nope\n"


def test_check_and_search_agree_on_replacement_when_evidence_is_missing(root):
    """Missing Evidence is reported but does not change who replaces whom."""
    write(root, "decisions/2026-11-03-a.md", decision("2026-11-03-a", "Alpha", "Alpha body.",
                                                      extra="replaces: 2026-11-02-markdown-source\n")
          .replace("README.md", "missing.md"))
    write(root, "decisions/2026-11-04-b.md", decision("2026-11-04-b", "Beta", "Beta body.",
                                                      extra="replaces: 2026-11-02-markdown-source\n"))

    check = run("check").output
    assert "knowledge/decisions/2026-11-03-a.md: evidence not found: missing.md" in check
    assert "knowledge/decisions/2026-11-04-b.md: 2026-11-02-markdown-source is already replaced by 2026-11-03-a" in check

    history = run("search", "truth", "--history").output
    assert "[replaced by 2026-11-03-a]" in history


def test_files_unchanged_since_well_before_indexing_are_not_read_again(root, monkeypatch):
    hour_ago = time.time_ns() - 3600 * 10**9
    for path in (root / "knowledge").rglob("*.md"):
        os.utime(path, ns=(hour_ago, hour_ago))
    run("search", "truth")
    reads = []
    read_bytes = Path.read_bytes
    monkeypatch.setattr(Path, "read_bytes", lambda self: reads.append(self) or read_bytes(self))

    assert ids(run("search", "truth").output) == ["2026-11-02-markdown-source"]
    assert reads == []


def test_refresh_and_snapshot_read_the_same_files(root):
    write(root, "decisions/archive/2026-11-03-old.md", decision("2026-11-03-old", "Old", "Archived."))
    write(root, "glossary/.draft.md", "hidden")
    (root / "knowledge" / "glossary" / "notes.txt").write_text("not an Entry", encoding="utf-8")

    with index.session(root) as kb:
        snap = kb.snapshot()
        indexed = kb.fingerprint()
    read = {e.path.relative_to(root).as_posix() for e in snap.valid} | {p.relative_to(root).as_posix() for p in snap.invalid}

    assert read == set(index._walk(root))
    assert "knowledge/decisions/archive/2026-11-03-old.md" in read
    assert snap.version == indexed


def test_a_quoted_phrase_matches_only_those_exact_words_in_that_order(root):
    write(root, "decisions/2026-11-03-truth-source.md",
          decision("2026-11-03-truth-source", "The truth has one source", "Keep a single source of the truth."))

    assert ids(run("search", '"source of truth"').output) == ["2026-11-02-markdown-source"]


def test_a_quoted_word_matches_neither_other_word_forms_nor_longer_words(root):
    assert ids(run("search", "entry").output)[0] == "2026-11-02-markdown-source"
    assert run("search", '"entry"').output == "no matches\n"
    assert run("search", '"fetch"').output == "no matches\n"
    assert ids(run("search", '"fetchAll"').output) == ["2026-11-02-markdown-source"]


def test_unquoted_words_still_rank_among_entries_with_the_phrase(root):
    assert ids(run("search", '"source of truth"', "sqlite", "--history").output) == ["2026-11-01-sqlite-truth", "2026-11-02-markdown-source"]


def test_a_quoted_search_with_no_match_is_logged_and_has_no_closest_word_fallback(root):
    write(root, "decisions/2026-11-03-mit.md", decision("2026-11-03-mit", "License under MIT", "Ship the license file."))

    assert run("search", '"licence"').output == "no matches\n"
    assert (root / "knowledge" / ".misses.log").read_text(encoding="utf-8").endswith('\t"licence"\n')


def test_the_hook_and_brief_search_ignore_quotes(root):
    with index.session(root) as kb:
        assert [h.id for h in kb.search('"entry"')] == ["2026-11-02-markdown-source"]


def test_an_alias_finds_its_entry(root):
    write(root, "decisions/2026-11-03-mit-license.md",
          decision("2026-11-03-mit-license", "License under MIT", "MIT for the public release.",
                   extra="aliases: [licence, can others reuse the code?]\n"))
    assert ids(run("search", "licence").output) == ["2026-11-03-mit-license"]
    assert ids(run("search", "reuse").output) == ["2026-11-03-mit-license"]


def test_aliases_rank_below_the_title(root):
    write(root, "decisions/2026-11-03-cache.md", decision("2026-11-03-cache", "Cache the index", "Rebuild on demand."))
    write(root, "decisions/2026-11-04-speed.md",
          decision("2026-11-04-speed", "Keep commands fast", "Read only changed files.", extra="aliases: [cache]\n"))
    assert ids(run("search", "cache").output) == ["2026-11-03-cache", "2026-11-04-speed"]


def test_a_quoted_phrase_ignores_aliases(root):
    write(root, "decisions/2026-11-03-mit-license.md",
          decision("2026-11-03-mit-license", "License under MIT", "MIT.", extra="aliases: [open source terms]\n"))
    assert run("search", '"open source terms"').output.startswith("no matches")
