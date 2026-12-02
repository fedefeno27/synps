import subprocess
from datetime import date
from pathlib import Path

import pytest
from typer.testing import CliRunner

from synps.cli import app

runner = CliRunner()
TODAY = date.today().isoformat()


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def root(tmp_path: Path, monkeypatch) -> Path:
    for key, value in {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}.items():
        monkeypatch.setenv(key, value)
    (tmp_path / "knowledge").mkdir()
    (tmp_path / "README.md").write_text("x", encoding="utf-8")
    git(tmp_path, "init", "-q")
    git(tmp_path, "add", "README.md")
    git(tmp_path, "commit", "-q", "-m", "init")
    monkeypatch.chdir(tmp_path)
    return tmp_path


def add(*args: str, input: str | None = None):
    return runner.invoke(app, ["add", *args], input=input)


def files(root: Path) -> list[str]:
    return sorted(p.relative_to(root).as_posix() for p in (root / "knowledge").rglob("*.md"))


def commits(root: Path) -> int:
    return int(git(root, "rev-list", "--count", "HEAD"))


def test_add_decision_writes_and_commits_only_that_file(root):
    (root / "other.txt").write_text("staged", encoding="utf-8")
    git(root, "add", "other.txt")

    result = add("Use Markdown as the source of truth", "--evidence", "README.md", "--tag", "storage",
                 "--body", "Files are diffable.")

    id_ = f"{TODAY}-markdown-source-truth"
    path = root / "knowledge" / "decisions" / f"{id_}.md"
    assert result.exit_code == 0, result.output
    assert result.output == f"added {id_}\n"
    assert path.read_text(encoding="utf-8") == (
        f"---\nid: {id_}\ntype: decision\ntitle: Use Markdown as the source of truth\n"
        "tags: [storage]\nevidence: [README.md]\n---\nFiles are diffable.\n"
    )
    assert git(root, "show", "--name-only", "--format=%s", "HEAD").split() == [
        "Record", "decision", f"{id_}:", "Use", "Markdown", "as", "the", "source", "of", "truth",
        f"knowledge/decisions/{id_}.md",
    ]
    assert git(root, "diff", "--cached", "--name-only").split() == ["other.txt"]


def test_add_writes_aliases(root):
    result = add("License under MIT", "--evidence", "README.md", "--alias", "licence",
                 "--alias", "can others reuse the code?", "--body", "MIT.")

    id_ = f"{TODAY}-license-under-mit"
    assert result.exit_code == 0, result.output
    text = (root / "knowledge" / "decisions" / f"{id_}.md").read_text(encoding="utf-8")
    assert "aliases: [licence, 'can others reuse the code?']\n" in text
    assert runner.invoke(app, ["search", "licence"]).output.startswith(f"{id_} | ")


def test_entry_is_searchable_after_add(root):
    add("Cache the index", "--evidence", "README.md", "--body", "Rebuild on demand.")
    assert runner.invoke(app, ["search", "cache"]).output.startswith(f"{TODAY}-cache-index | ")


@pytest.mark.parametrize(("title", "slug"), [
    ("Caffè: the café tracker", "caffe-cafe-tracker"),
    ("A Brief is size-capped for sub-agents", "brief-size-capped"),
])
def test_slug_from_title(root, title, slug):
    assert add(title, "--evidence", "README.md").output == f"added {TODAY}-{slug}\n"


def test_explicit_slug(root):
    assert add("Anything at all", "--slug", "markdown-truth", "--evidence", "README.md").output == f"added {TODAY}-markdown-truth\n"


def test_title_without_words_needs_slug(root):
    result = add("The: a an", "--evidence", "README.md")
    assert result.exit_code == 1
    assert result.output == "cannot make an id from the title; pass --slug\n"


def test_add_term(root):
    result = add("Brief", "--type", "term", "--body", "Size-capped context.")

    assert result.output == "added brief\n"
    assert (root / "knowledge" / "glossary" / "brief.md").read_text(encoding="utf-8") == (
        "---\nid: brief\ntype: term\ntitle: Brief\n---\nSize-capped context.\n")


def test_status_is_not_added(root):
    result = add("Status", "--type", "status")
    assert result.exit_code == 1
    assert result.output == "use synps status set to change Project Status\n"


def test_body_from_stdin_is_utf8(root):
    add("Brief", "--type", "term", "--body", "-", input="Contesto ridotto, caffè.\n")
    assert (root / "knowledge" / "glossary" / "brief.md").read_text(encoding="utf-8").endswith("---\nContesto ridotto, caffè.\n")


@pytest.mark.parametrize(("args", "reason"), [
    (["No evidence here"], "missing field: evidence"),
    (["Missing file", "--evidence", "src/nope.py"], "evidence not found: src/nope.py"),
    (["Leaky", "--evidence", "README.md", "--body", "password: hunter2"], "contains secret-like content"),
    (["Bad slug", "--slug", "Not_Valid", "--evidence", "README.md"], "invalid decision id"),
])
def test_invalid_entry_writes_and_commits_nothing(root, args, reason):
    result = add(*args)

    assert result.exit_code == 1
    assert reason in result.output
    assert files(root) == []
    assert commits(root) == 1


def test_existing_id_is_refused(root):
    add("Cache the index", "--evidence", "README.md", "--body", "First.")
    result = add("Cache the index", "--evidence", "README.md", "--body", "Second.")

    assert result.exit_code == 1
    assert result.output == f"already exists: {TODAY}-cache-index\n"
    assert commits(root) == 2


def test_existing_invalid_file_is_not_overwritten(root):
    path = root / "knowledge" / "glossary" / "brief.md"
    path.parent.mkdir()
    path.write_text("hand-written, no front matter\n", encoding="utf-8")

    assert add("Brief", "--type", "term").output == "already exists: brief\n"
    assert path.read_text(encoding="utf-8") == "hand-written, no front matter\n"


def test_replace_keeps_old_file_unchanged(root):
    add("Store in SQLite", "--slug", "sqlite-truth", "--evidence", "README.md")
    old = root / "knowledge" / "decisions" / f"{TODAY}-sqlite-truth.md"
    before = old.read_bytes()

    result = add("Store in Markdown", "--slug", "markdown-truth", "--evidence", "README.md",
                 "--replaces", f"{TODAY}-sqlite-truth")

    assert result.output == f"added {TODAY}-markdown-truth\n"
    assert old.read_bytes() == before
    assert runner.invoke(app, ["show", f"{TODAY}-sqlite-truth"]).output.endswith(
        f"replaced_by: {TODAY}-markdown-truth\n")


def test_replace_unknown_or_already_replaced(root):
    assert add("X", "--slug", "x", "--evidence", "README.md", "--replaces", "2020-01-01-gone").output == (
        "rejected: replaces unknown decision: 2020-01-01-gone\n")

    add("Old", "--slug", "old", "--evidence", "README.md")
    add("New", "--slug", "new", "--evidence", "README.md", "--replaces", f"{TODAY}-old")
    result = add("Newer", "--slug", "newer", "--evidence", "README.md", "--replaces", f"{TODAY}-old")

    assert result.exit_code == 1
    assert result.output == f"rejected: {TODAY}-old is already replaced by {TODAY}-new\n"


def test_outside_git_repository_writes_nothing(tmp_path, monkeypatch):
    (tmp_path / "knowledge").mkdir()
    (tmp_path / "README.md").write_text("x", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    result = add("Cache the index", "--evidence", "README.md")

    assert result.exit_code == 1
    assert result.output.startswith("not committed, nothing written: ")
    assert files(tmp_path) == []


def alias(*args: str):
    return runner.invoke(app, ["alias", *args])


def test_alias_adds_to_an_existing_entry_and_commits_only_that_file(root):
    path = root / "knowledge" / "decisions" / "2026-11-01-cache.md"
    path.parent.mkdir(parents=True)
    path.write_text("---\nid: 2026-11-01-cache\ntype: decision\ntitle: Cache the index\ntags: [index]\n"
                    "evidence: [README.md]\n---\nRebuild on demand.\n\nKeep it small.\n", encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "hand-written")

    result = alias("2026-11-01-cache", "memoize", "is the index rebuilt?")

    assert result.exit_code == 0, result.output
    assert result.output == "added 2 aliases to 2026-11-01-cache\n"
    assert path.read_text(encoding="utf-8") == (
        "---\nid: 2026-11-01-cache\ntype: decision\ntitle: Cache the index\ntags: [index]\n"
        "aliases: [memoize, 'is the index rebuilt?']\nevidence: [README.md]\n---\nRebuild on demand.\n\nKeep it small.\n")
    assert git(root, "show", "--name-only", "--format=%s", "HEAD").split() == [
        "Add", "aliases", "to", "2026-11-01-cache", "knowledge/decisions/2026-11-01-cache.md"]
    assert runner.invoke(app, ["search", "memoize"]).output.startswith("2026-11-01-cache | ")


def test_alias_merges_with_existing_aliases_and_skips_known_ones(root):
    add("Use a term", "--slug", "term-use", "--type", "term", "--alias", "word", "--body", "A word.")

    result = alias("term-use", "Word", "phrase", "phrase")

    assert result.output == "added 1 alias to term-use\n"
    assert "aliases: [word, phrase]\n" in (root / "knowledge" / "glossary" / "term-use.md").read_text(encoding="utf-8")


@pytest.mark.parametrize(("args", "output"), [
    (("2020-01-01-gone", "x"), "rejected: unknown Entry: 2020-01-01-gone\n"),
    (("project-status", "x"), "rejected: Project Status takes no aliases\n"),
    (("term-use", "word"), "rejected: no new aliases\n"),
    (("term-use", "password=hunter22"), "rejected: contains secret-like content\n"),
])
def test_alias_rejections_write_and_commit_nothing(root, args, output):
    add("Use a term", "--slug", "term-use", "--type", "term", "--alias", "word", "--body", "A word.")
    runner.invoke(app, ["status", "set", "--body", "-"], input="Goal: x.\n")
    before, count = (root / "knowledge" / "glossary" / "term-use.md").read_bytes(), commits(root)

    result = alias(*args)

    assert result.exit_code == 1
    assert result.output == output
    assert (root / "knowledge" / "glossary" / "term-use.md").read_bytes() == before
    assert commits(root) == count
