from pathlib import Path

import pytest
from typer.testing import CliRunner

from synps.cli import app

runner = CliRunner()
INSTRUCTION = "Keep tool outputs small: use synps search/show, read only the lines you need, and filter command output.\n"


def write(root: Path, rel: str, text: str) -> None:
    path = root / "knowledge" / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def decision(root: Path, id_: str, title: str, body: str, replaces: str | None = None) -> None:
    extra = f"replaces: {replaces}\n" if replaces else ""
    write(root, f"decisions/{id_}.md",
          f"---\nid: {id_}\ntype: decision\ntitle: {title}\nevidence: [README.md]\n{extra}---\n{body}\n")


def term(root: Path, id_: str, title: str, body: str) -> None:
    write(root, f"glossary/{id_}.md", f"---\nid: {id_}\ntype: term\ntitle: {title}\n---\n{body}\n")


def status(root: Path, body: str) -> None:
    write(root, "status/project-status.md",
          f"---\nid: project-status\ntype: status\ntitle: Project Status\n---\n{body}\n")


@pytest.fixture
def root(tmp_path: Path, monkeypatch) -> Path:
    (tmp_path / "README.md").write_text("x", encoding="utf-8")
    (tmp_path / "knowledge").mkdir()
    monkeypatch.chdir(tmp_path)
    return tmp_path


def brief(*task: str):
    return runner.invoke(app, ["brief", *task])


def test_brief_has_status_matching_decisions_their_terms_and_the_instruction(root):
    status(root, "Goal: ship v1.")
    decision(root, "2026-11-01-fts5-index", "Index Entries with FTS5", "Each Entry is one row.")
    decision(root, "2026-11-02-uv-tool", "Install with uv", "One install per machine.")
    term(root, "entry", "Entry", "One retrievable unit.")
    term(root, "brief", "Brief", "A size-capped selection.")

    result = brief("index", "search")

    assert result.exit_code == 0, result.output
    assert result.output == (
        "## Project Status\nGoal: ship v1.\n\n"
        "## Decisions\n### 2026-11-01-fts5-index | Index Entries with FTS5\nEach Entry is one row.\n\n"
        "## Glossary Terms\n**Entry**: One retrievable unit.\n\n"
        + INSTRUCTION
    )


def decision_ids(output: str) -> list[str]:
    return [line[4:].split(" | ")[0] for line in output.splitlines() if line.startswith("### ")]


def test_brief_has_at_most_five_active_decisions(root):
    decision(root, "2026-11-01-old-cache", "Cache in Redis", "cache")
    decision(root, "2026-11-02-new-cache", "Cache in SQLite", "cache", replaces="2026-11-01-old-cache")
    for n in range(3, 9):
        decision(root, f"2026-11-0{n}-cache", f"Cache rule {n}", "cache")

    ids = decision_ids(brief("cache").output)

    assert len(ids) == 5
    assert "2026-11-01-old-cache" not in ids


def test_same_task_and_knowledge_base_give_the_same_brief(root):
    decision(root, "2026-11-02-cache-b", "Cache rule", "cache")
    decision(root, "2026-11-01-cache-a", "Cache rule", "cache")
    term(root, "cache", "Cache", "Derived copy.")

    first = brief("cache").output
    (root / "knowledge" / ".index.sqlite").unlink()

    assert brief("cache").output == first
    assert decision_ids(first) == ["2026-11-01-cache-a", "2026-11-02-cache-b"]


def test_terms_named_only_in_the_task_are_included(root):
    term(root, "brief", "Brief", "A size-capped selection.")
    term(root, "entry", "Entry", "One retrievable unit.")

    assert brief("write", "the", "BRIEF", "builder").output == (
        "## Glossary Terms\n**Brief**: A size-capped selection.\n\n" + INSTRUCTION)


def test_plural_forms_match_terms(root):
    decision(root, "2026-11-01-upload", "Upload Readings in batches", "Nothing else.")
    term(root, "reading", "Reading", "One GPS position.")
    term(root, "batch", "Batch", "Up to 50 Readings.")

    assert brief("upload").output.endswith(
        "## Glossary Terms\n**Batch**: Up to 50 Readings.\n**Reading**: One GPS position.\n\n" + INSTRUCTION)


def test_common_words_in_the_task_do_not_pick_decisions(root):
    decision(root, "2026-11-01-ble-wake", "Wake the radio every 30 seconds", "Saves battery.")
    decision(root, "2026-11-02-sqlite", "Store readings in SQLite", "Nothing is lost when the phone is away.")

    assert decision_ids(brief("make", "the", "battery", "last", "longer").output) == ["2026-11-01-ble-wake"]


def test_empty_knowledge_base_gives_only_the_instruction(root):
    result = brief("anything")

    assert result.exit_code == 0
    assert result.output == INSTRUCTION


def test_brief_skips_whole_items_that_do_not_fit(root, monkeypatch):
    monkeypatch.setenv("SYNPS_BRIEF_MAX", "60")
    status(root, "S.")
    decision(root, "2026-11-01-big-cache", "Big cache cache", "cache " * 40)
    decision(root, "2026-11-02-small", "Small cache", "Tiny.")

    result = brief("cache")

    assert result.output == (
        "## Project Status\nS.\n\n"
        "## Decisions\n### 2026-11-02-small | Small cache\nTiny.\n\n"
        + INSTRUCTION
    )
    assert len(result.output) <= 240


def test_room_for_the_instruction_is_kept_first(root, monkeypatch):
    monkeypatch.setenv("SYNPS_BRIEF_MAX", "50")
    status(root, "x" * 150)

    assert brief("cache").output == INSTRUCTION


@pytest.mark.parametrize("cap", ["30", "200", "1500"])
def test_brief_never_exceeds_the_cap_and_keeps_the_instruction(root, monkeypatch, cap):
    monkeypatch.setenv("SYNPS_BRIEF_MAX", cap)
    status(root, "\n".join(f"Next: step {n} of the cache work." for n in range(20)))
    for n in range(1, 8):
        decision(root, f"2026-11-0{n}-cache", f"Cache rule {n}", f"The cache Entry rule {n}. " * 30)
    term(root, "entry", "Entry", "One retrievable unit. " * 20)

    output = brief("cache").output

    assert len(output) <= int(cap) * 4
    assert output.endswith(INSTRUCTION)


@pytest.mark.parametrize("cap", ["1", "0", "bad"])
def test_brief_rejects_a_budget_that_cannot_contain_the_instruction(root, monkeypatch, cap):
    monkeypatch.setenv("SYNPS_BRIEF_MAX", cap)

    result = brief("anything")

    assert result.exit_code == 1
    assert "SYNPS_BRIEF_MAX" in result.output


def test_brief_skips_a_decision_deleted_after_the_search(root):
    from synps import brief, index

    decision(root, "2026-11-02-cache-keys", "Cache keys are hashed", "Hash the cache keys.")
    with index.session(root) as kb:
        (root / "knowledge" / "decisions" / "2026-11-02-cache-keys.md").unlink()
        text = brief.build(root, kb, "cache")

    assert "cache-keys" not in text


def test_brief_with_invalid_project_status_is_rejected(root):
    write(root, "status/project-status.md", "no front matter\n")

    result = runner.invoke(app, ["brief", "cache"])

    assert result.exit_code == 1
    assert result.output == "rejected: Project Status is invalid: missing front matter; run synps check\n"
