from pathlib import Path

from typer.testing import CliRunner

from synps import view
from synps.cli import app

runner = CliRunner()


def test_help_describes_synps():
    result = runner.invoke(app, ["--help"])

    assert result.exit_code == 0
    assert "Knowledge Base" in result.output


def test_check_reports_ok(tmp_path: Path, monkeypatch):
    term = tmp_path / "knowledge" / "glossary" / "brief.md"
    term.parent.mkdir(parents=True)
    term.write_text("---\nid: brief\ntype: term\ntitle: Brief\n---\n", encoding="utf-8")
    monkeypatch.chdir(term.parent)

    result = runner.invoke(app, ["check"])

    assert result.exit_code == 0
    assert result.output == "ok: 1 entries\n"


def test_check_reports_problems_with_relative_paths(tmp_path: Path, monkeypatch):
    bad = tmp_path / "knowledge" / "glossary" / "x.md"
    bad.parent.mkdir(parents=True)
    bad.write_text("no front matter\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["check"])

    assert result.exit_code == 1
    assert result.output == "knowledge/glossary/x.md: missing front matter\n"


def write_decision(root: Path, id_: str, body: str, extra: str = "") -> None:
    path = root / "knowledge" / "decisions" / f"{id_}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\nid: {id_}\ntype: decision\ntitle: T\nevidence: [README.md]\n{extra}---\n{body}\n", encoding="utf-8")


def test_check_reports_mentions_of_unknown_entries(tmp_path: Path, monkeypatch):
    (tmp_path / "README.md").write_text("x", encoding="utf-8")
    write_decision(tmp_path, "2026-11-01-a", "Builds on 2026-11-02-b and 2026-10-01-never-recorded.")
    write_decision(tmp_path, "2026-11-02-b", "Fine.")
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["check"])

    assert result.exit_code == 1
    assert result.output == "knowledge/decisions/2026-11-01-a.md: mentions unknown id: 2026-10-01-never-recorded\n"


def test_check_ignores_own_id_and_mentions_in_replaced_entries(tmp_path: Path, monkeypatch):
    (tmp_path / "README.md").write_text("x", encoding="utf-8")
    write_decision(tmp_path, "2026-11-01-old", "Example: 2026-10-01-never-recorded.")
    write_decision(tmp_path, "2026-11-02-new", "This is 2026-11-02-new.", extra="replaces: 2026-11-01-old\n")
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["check"])

    assert result.output == "ok: 2 entries\n"


def test_check_without_knowledge_folder(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["check"])

    assert result.exit_code == 1
    assert "no knowledge/ folder" in result.output


def test_viewer_starts_the_viewer(tmp_path: Path, monkeypatch):
    (tmp_path / "knowledge").mkdir()
    monkeypatch.chdir(tmp_path)
    calls = []
    monkeypatch.setattr(view, "serve", lambda root, port, open_browser: calls.append((root.name, port, open_browser)))

    result = runner.invoke(app, ["viewer", "--port", "8123", "--no-open"])

    assert result.exit_code == 0
    assert calls == [(tmp_path.name, 8123, False)]


def test_viewer_needs_a_knowledge_folder(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["viewer"])

    assert result.exit_code == 1
    assert "no knowledge/ folder" in result.output
