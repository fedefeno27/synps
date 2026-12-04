import subprocess
from pathlib import Path

import pytest

from synps import index
from synps.entries import mentions_term


def snapshot(root: Path):
    with index.session(root) as kb:
        return kb.snapshot()


def check(root: Path):
    return snapshot(root).problems()


def load(root: Path):
    return snapshot(root).valid


def write(root: Path, rel: str, text: str) -> Path:
    path = root / "knowledge" / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def decision(id_: str, *, evidence: str = "[README.md]", extra: str = "") -> str:
    return f"---\nid: {id_}\ntype: decision\ntitle: A title\nevidence: {evidence}\n{extra}---\nBody.\n"


@pytest.fixture
def root(tmp_path: Path) -> Path:
    (tmp_path / "README.md").write_text("x", encoding="utf-8")
    return tmp_path


def reasons(root: Path) -> list[str]:
    return [p.reason for p in check(root)]


def test_valid_entries_have_no_problems(root):
    write(root, "decisions/2026-11-02-markdown-source.md", decision("2026-11-02-markdown-source"))
    write(root, "glossary/brief.md", "---\nid: brief\ntype: term\ntitle: Brief\n---\nA Brief.\n")
    write(root, "status/project-status.md", "---\nid: project-status\ntype: status\ntitle: Status\n---\nGoal.\n")

    assert check(root) == []
    assert [e.id for e in load(root)] == ["2026-11-02-markdown-source", "brief", "project-status"]


def test_missing_front_matter(root):
    write(root, "decisions/2026-11-02-x.md", "Just text.\n")
    assert reasons(root) == ["missing front matter"]


def test_invalid_yaml(root):
    write(root, "decisions/2026-11-02-x.md", "---\nid: [unclosed\n---\n")
    assert reasons(root) == ["invalid YAML front matter"]


def test_missing_required_field(root):
    write(root, "decisions/2026-11-02-x.md", "---\nid: 2026-11-02-x\ntype: decision\nevidence: [README.md]\n---\n")
    assert reasons(root) == ["missing field: title"]


def test_unknown_field(root):
    write(root, "decisions/2026-11-02-x.md", decision("2026-11-02-x", extra="owner: me\n"))
    assert reasons(root) == ["unknown field: owner"]


@pytest.mark.parametrize("bad_id", ["2026-11-02-too-many-words-here", "2026-13-02-x", "markdown-truth", "2026-11-02-Upper"])
def test_decision_id_format(root, bad_id):
    write(root, f"decisions/{bad_id}.md", decision(bad_id))
    assert reasons(root) == [f"invalid decision id: {bad_id}"]


def test_id_must_match_file_name(root):
    write(root, "decisions/2026-11-02-x.md", decision("2026-11-02-y"))
    assert reasons(root) == ["id 2026-11-02-y does not match file name"]


def test_type_must_match_folder(root):
    write(root, "glossary/2026-11-02-x.md", decision("2026-11-02-x"))
    assert reasons(root) == ["type decision does not belong in glossary/"]


def test_decision_requires_evidence(root):
    write(root, "decisions/2026-11-02-x.md", decision("2026-11-02-x", evidence="[]"))
    assert reasons(root) == ["decision needs at least one evidence item"]


def test_evidence_must_exist(root):
    write(root, "decisions/2026-11-02-x.md", decision("2026-11-02-x", evidence="[src/missing.py]"))
    assert reasons(root) == ["evidence not found: src/missing.py"]


def test_evidence_accepts_jira_key_and_commit(root):
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "x"], cwd=root, check=True)
    sha = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=root, check=True, capture_output=True, text=True).stdout.strip()
    write(root, "decisions/2026-11-02-x.md", decision("2026-11-02-x", evidence=f"[SYN-42, '{sha}']"))
    assert check(root) == []


def test_missing_commits_are_told_apart_from_real_ones(root):
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "x"], cwd=root, check=True)
    sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, check=True, capture_output=True, text=True).stdout.strip()
    write(root, "decisions/2026-11-02-x.md", decision("2026-11-02-x", evidence=f"['0000000', '{sha}', 'deadbeef']"))
    write(root, "decisions/2026-11-02-y.md", decision("2026-11-02-y", evidence=f"['{sha[:7]}']"))
    assert reasons(root) == ["evidence not found: 0000000", "evidence not found: deadbeef"]


def test_replaces_target_must_exist(root):
    write(root, "decisions/2026-11-02-x.md", decision("2026-11-02-x", extra="replaces: 2026-11-01-gone\n"))
    assert reasons(root) == ["replaces unknown decision: 2026-11-01-gone"]


def test_decision_replaced_twice(root):
    write(root, "decisions/2026-11-01-old.md", decision("2026-11-01-old"))
    write(root, "decisions/2026-11-02-a.md", decision("2026-11-02-a", extra="replaces: 2026-11-01-old\n"))
    write(root, "decisions/2026-11-02-b.md", decision("2026-11-02-b", extra="replaces: 2026-11-01-old\n"))
    assert reasons(root) == ["2026-11-01-old is already replaced by 2026-11-02-a"]


def test_duplicate_id_ignoring_case(root):
    write(root, "glossary/brief.md", "---\nid: brief\ntype: term\ntitle: Brief\n---\n")
    write(root, "glossary/sub/brief.md", "---\nid: brief\ntype: term\ntitle: Brief\n---\n")
    assert reasons(root) == ["duplicate id: brief"]


@pytest.mark.parametrize("secret", [
    "password: hunter2",
    "token = ghp_" + "a" * 36,
    "AKIA" + "A" * 16,
    "-----BEGIN RSA PRIVATE KEY-----",
    "JIRA_API_TOKEN=ATATT3xFfGF0abc",
])
def test_secrets_are_rejected(root, secret):
    write(root, "decisions/2026-11-02-x.md", decision("2026-11-02-x").replace("Body.", secret))
    assert reasons(root) == ["contains secret-like content"]


def test_prose_about_tokens_is_not_a_secret(root):
    body = "Cap the Brief at max_tokens = 1500.\nA token: the unit of text a model reads.\nSet SYNPS_BRIEF_MAX=1500."
    write(root, "decisions/2026-11-02-x.md", decision("2026-11-02-x").replace("Body.", body))
    assert check(root) == []


def test_utf8_bom_and_crlf_are_accepted(root):
    path = root / "knowledge" / "glossary" / "brief.md"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"\xef\xbb\xbf---\r\nid: brief\r\ntype: term\r\ntitle: Brief\r\n---\r\n")
    assert check(root) == []


def test_non_utf8_file(root):
    path = root / "knowledge" / "glossary" / "x.md"
    path.parent.mkdir(parents=True)
    path.write_bytes("---\nid: x\ntype: term\ntitle: caf\xe9\n---\n".encode("cp1252"))
    assert reasons(root) == ["not valid UTF-8"]


def test_render_round_trips_through_parse(root):
    from synps.entries import parse_text, render

    path = root / "knowledge" / "decisions" / "2026-11-02-x.md"
    text = render("decision", "2026-11-02-x", "Use: Markdown", " Body. ", tags=["a", "b"],
                  evidence=["README.md"], replaces="2026-11-01-y")
    entry, reasons = parse_text(root, path, text)

    assert reasons == []
    assert (entry.id, entry.title, entry.body, entry.tags, entry.evidence, entry.replaces) == (
        "2026-11-02-x", "Use: Markdown", "Body.", ("a", "b"), ("README.md",), "2026-11-01-y")
    assert text.startswith("---\nid: 2026-11-02-x\ntype: decision\n")


@pytest.mark.parametrize("type_, folder, id_, evidence", [
    ("decision", "decisions", "2026-11-02-x", ["README.md"]),
    ("term", "glossary", "x", []),
])
def test_aliases_round_trip(root, type_, folder, id_, evidence):
    from synps.entries import parse_text, render

    text = render(type_, id_, "X", "Body.", evidence=evidence, aliases=["licence", "who may edit it?"])
    entry, reasons = parse_text(root, root / "knowledge" / folder / f"{id_}.md", text)

    assert reasons == []
    assert entry.aliases == ("licence", "who may edit it?")
    assert "aliases: [licence, 'who may edit it?']\n" in text


def test_replacement_cycle_is_rejected(root):
    write(root, "decisions/2026-11-01-a.md", decision("2026-11-01-a", extra="replaces: 2026-11-02-b\n"))
    write(root, "decisions/2026-11-02-b.md", decision("2026-11-02-b", extra="replaces: 2026-11-01-a\n"))
    assert reasons(root) == ["replacement cycle: 2026-11-01-a", "replacement cycle: 2026-11-02-b"]
    assert load(root) == []


def test_decision_cannot_replace_itself(root):
    write(root, "decisions/2026-11-01-a.md", decision("2026-11-01-a", extra="replaces: 2026-11-01-a\n"))
    assert reasons(root) == ["replacement cycle: 2026-11-01-a"]


@pytest.mark.parametrize("field, value, reason", [
    ("title", '""', "title must be a non-empty string"),
    ("title", "{a: 1}", "title must be a non-empty string"),
    ("tags", "abc", "tags must be a list of non-empty strings"),
    ("tags", "[a, '']", "tags must be a list of non-empty strings"),
    ("evidence", "README.md", "evidence must be a list of non-empty strings"),
    ("replaces", "[x]", "replaces must be a non-empty string"),
    ("aliases", "licence", "aliases must be a list of non-empty strings"),
])
def test_field_types_are_checked(root, field, value, reason):
    fields = {"id": "2026-11-02-x", "type": "decision", "title": "A title", "evidence": "[README.md]", field: value}
    text = "---\n" + "".join(f"{k}: {v}\n" for k, v in fields.items()) + "---\nBody.\n"
    write(root, "decisions/2026-11-02-x.md", text)
    assert reason in reasons(root)
    assert load(root) == []


def test_duplicate_yaml_key_is_rejected(root):
    write(root, "decisions/2026-11-02-x.md", decision("2026-11-02-x", extra="title: Other\n"))
    assert reasons(root) == ["invalid YAML front matter"]


@pytest.mark.parametrize("item", ["..", "knowledge", "../outside.md"])
def test_evidence_must_be_a_file_inside_the_project(root, item):
    (root.parent / "outside.md").write_text("x", encoding="utf-8")
    write(root, "decisions/2026-11-02-x.md", decision("2026-11-02-x", evidence=f"['{item}']"))
    assert reasons(root) == [f"evidence not found: {item}"]


def test_absolute_evidence_is_not_found(root):
    item = (root / "README.md").as_posix()
    write(root, "decisions/2026-11-02-x.md", decision("2026-11-02-x", evidence=f"['{item}']"))
    assert reasons(root) == [f"evidence not found: {item}"]


def test_scan_separates_invalid_files_from_evidence_warnings(root):
    write(root, "decisions/2026-11-01-old.md", decision("2026-11-01-old", evidence="[gone.md]"))
    write(root, "decisions/2026-11-02-new.md", decision("2026-11-02-new", extra="replaces: 2026-11-01-old\n"))
    broken = write(root, "glossary/x.md", "no front matter\n")

    kb = snapshot(root)

    assert [e.id for e in kb.valid] == ["2026-11-01-old", "2026-11-02-new"]
    assert kb.invalid == {broken: ["missing front matter"]}
    assert kb.missing_evidence == {"2026-11-01-old": ("gone.md",)}
    assert kb.replaced_by == {"2026-11-01-old": "2026-11-02-new"}


@pytest.mark.parametrize("text, found", [
    ("Write the Brief.", True),
    ("Two briefs and Briefes.", True),
    ("A briefcase and debriefing.", False),
    ("See 2026-11-01-brief-rules.", False),
    ("No mention.", False),
])
def test_mentions_term(text, found):
    assert mentions_term("Brief", text) is found
