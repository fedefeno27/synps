import subprocess
from datetime import date
from pathlib import Path

import pytest
from typer.testing import CliRunner

from synps.cli import app
from synps.index import IGNORE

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


def invoke(*args: str):
    result = runner.invoke(app, list(args))
    assert result.exit_code == 0, result.output
    return result


def commit_gitignore(root: Path) -> None:
    """Commit knowledge/.gitignore as synps start will, so git status shows only real changes."""
    (root / "knowledge" / ".gitignore").write_text(IGNORE, encoding="utf-8")
    git(root, "add", "knowledge/.gitignore")
    git(root, "commit", "-q", "-m", "ignore index")


def test_first_review_lists_every_recorded_entry_oldest_first(root):
    invoke("add", "Use Markdown", "--evidence", "README.md")
    invoke("add", "Knowledge Base", "--type", "term", "--slug", "knowledge-base")
    invoke("status", "set", "--body", "Goal: ship.")

    result = invoke("review")

    assert result.output == (
        f"{TODAY}-markdown | Use Markdown\n"
        "knowledge-base | Knowledge Base\n"
        "project-status | Project Status\n"
    )


def test_review_lists_only_entries_since_the_last_review(root):
    invoke("add", "Use Markdown", "--evidence", "README.md")
    invoke("review")
    invoke("add", "Use SQLite index", "--evidence", "README.md")
    invoke("add", "Replace Markdown", "--slug", "replace-markdown", "--evidence", "README.md",
           "--replaces", f"{TODAY}-markdown")

    result = invoke("review")

    assert result.output == (
        f"{TODAY}-sqlite-index | Use SQLite index\n"
        f"{TODAY}-replace-markdown | Replace Markdown [replaces {TODAY}-markdown]\n"
    )
    assert invoke("review").output == "no new Entries since the last review\n"


def test_review_skips_reverted_entries_and_other_files(root):
    invoke("add", "Use Markdown", "--evidence", "README.md")
    git(root, "revert", "--no-edit", "HEAD")
    (root / "src.py").write_text("x = 1", encoding="utf-8")
    git(root, "add", "src.py")
    git(root, "commit", "-q", "-m", "code")

    assert invoke("review").output == "no new Entries since the last review\n"


def test_review_shows_invalid_entries(root):
    path = root / "knowledge" / "glossary" / "invalid.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("---\nid: invalid\ntype: term\n---\nBody.\n", encoding="utf-8")
    git(root, "add", "knowledge/glossary/invalid.md")
    git(root, "commit", "-q", "-m", "invalid entry")

    assert invoke("review").output == "knowledge/glossary/invalid.md | invalid: missing field: title\n"


def test_review_never_touches_entries_or_the_working_tree(root):
    commit_gitignore(root)
    invoke("add", "Use Markdown", "--evidence", "README.md")
    head = git(root, "rev-parse", "HEAD")

    invoke("review")

    assert git(root, "rev-parse", "HEAD") == head
    assert git(root, "status", "--porcelain") == ""
    assert git(root, "rev-parse", "refs/synps/reviewed") == head


def test_review_shows_entries_that_fail_cross_entry_validation(root):
    path = root / "knowledge" / "decisions" / "2026-11-02-x.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("---\nid: 2026-11-02-x\ntype: decision\ntitle: X\nevidence: [README.md]\n"
                    "replaces: 2026-11-01-gone\n---\nBody.\n", encoding="utf-8")
    git(root, "add", "knowledge/decisions/2026-11-02-x.md")
    git(root, "commit", "-q", "-m", "dangling replaces")

    assert invoke("review").output == (
        "knowledge/decisions/2026-11-02-x.md | invalid: replaces unknown decision: 2026-11-01-gone\n"
    )


def test_review_outside_git_is_rejected_without_traceback(tmp_path, monkeypatch):
    (tmp_path / "knowledge").mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))

    result = runner.invoke(app, ["review"])

    assert result.exit_code == 1
    assert result.output.startswith("rejected: fatal: not a git repository")


def test_review_lists_a_decision_with_missing_evidence_as_valid_with_a_warning(root):
    path = root / "knowledge" / "decisions" / "2026-11-02-x.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("---\nid: 2026-11-02-x\ntype: decision\ntitle: X\nevidence: [gone.md]\n---\nBody.\n", encoding="utf-8")
    git(root, "add", "knowledge/decisions/2026-11-02-x.md")
    git(root, "commit", "-q", "-m", "evidence gone")

    assert invoke("review").output == "2026-11-02-x | X [evidence not found: gone.md]\n"
