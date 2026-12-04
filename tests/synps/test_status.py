import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from synps.cli import app

runner = CliRunner()
STATUS = "---\nid: project-status\ntype: status\ntitle: Project Status\n---\n"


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


def write_status(root: Path, body: str) -> None:
    path = root / "knowledge" / "status" / "project-status.md"
    path.parent.mkdir(exist_ok=True)
    path.write_text(STATUS + body, encoding="utf-8")


def write_decision(root: Path, id_: str, title: str, replaces: str | None = None) -> None:
    path = root / "knowledge" / "decisions" / f"{id_}.md"
    path.parent.mkdir(exist_ok=True)
    extra = f"replaces: {replaces}\n" if replaces else ""
    path.write_text(f"---\nid: {id_}\ntype: decision\ntitle: {title}\nevidence: [README.md]\n{extra}---\nWhy.\n",
                    encoding="utf-8")


def hook(root: Path, payload: str | None = None):
    payload = payload if payload is not None else json.dumps({"hook_event_name": "SessionStart", "cwd": str(root)})
    return runner.invoke(app, ["status", "--hook"], input=payload)


def test_hook_prints_status_and_counts_active_decisions(root, tmp_path_factory, monkeypatch):
    write_status(root, "Goal: ship v1.\n")
    write_decision(root, "2026-11-01-sqlite-truth", "Store in SQLite")
    write_decision(root, "2026-11-02-markdown-source", "Store in Markdown", replaces="2026-11-01-sqlite-truth")
    write_decision(root, "2026-11-03-fts5-index", "Index with FTS5")
    monkeypatch.chdir(tmp_path_factory.mktemp("elsewhere"))

    result = hook(root)

    assert result.exit_code == 0, result.output
    assert result.output == (
        "Goal: ship v1.\n\n2 active Decisions: synps search <words> before a design choice.\n"
    )


def test_hook_keeps_the_count_line_when_status_is_cut(root, monkeypatch):
    monkeypatch.setenv("SYNPS_HOOK_MAX", "25")
    write_status(root, "x" * 400 + "\n")
    write_decision(root, "2026-11-01-dec", "Title")

    result = hook(root)

    assert len(result.output) <= 100
    assert result.output.endswith("\n\n1 active Decision: synps search <words> before a design choice.\n")


def test_hook_caps_large_project_status(root, monkeypatch):
    monkeypatch.setenv("SYNPS_HOOK_MAX", "2000")
    write_status(root, "\n".join("x" * 500 for _ in range(20)) + "\n")

    result = hook(root)

    assert len(result.output) <= 8000


def test_hook_with_bad_input_warns_in_one_line(root):
    result = hook(root, "not json")

    assert result.exit_code == 0
    assert result.output.startswith("synps: ")
    assert result.output.count("\n") == 1


def test_hook_without_knowledge_base_warns_in_one_line(tmp_path):
    result = hook(tmp_path)

    assert result.exit_code == 0
    assert result.output == "synps: no knowledge/ folder found here or above; run synps start\n"


def test_hook_writes_utf8_through_a_real_pipe(root):
    write_status(root, "Goal: caffè per tutti.\n")
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONIOENCODING", "PYTHONUTF8")}

    result = subprocess.run(
        [sys.executable, "-c", "from synps.cli import app; app()", "status", "--hook"],
        input=json.dumps({"cwd": str(root)}).encode("utf-8"), capture_output=True, env=env,
    )

    assert result.returncode == 0
    assert result.stdout == "Goal: caffè per tutti.\n".encode("utf-8")


def test_status_prints_project_status(root):
    write_status(root, "Goal: ship v1.\nNext: synps brief.\n")

    result = runner.invoke(app, ["status"])

    assert result.exit_code == 0, result.output
    assert result.output == "Goal: ship v1.\nNext: synps brief.\n"


def test_status_without_project_status(root):
    result = runner.invoke(app, ["status"])

    assert result.exit_code == 0, result.output
    assert result.output == "no Project Status yet; run synps status set\n"


def test_status_set_writes_and_commits_only_that_file(root):
    write_status(root, "Old.\n")
    git(root, "add", "knowledge/status/project-status.md")
    git(root, "commit", "-q", "-m", "old status")
    (root / "other.txt").write_text("staged", encoding="utf-8")
    git(root, "add", "other.txt")

    result = runner.invoke(app, ["status", "set", "--body", "Goal: ship v1.\nNext: synps brief."])

    assert result.exit_code == 0, result.output
    assert result.output == "updated Project Status\n"
    assert (root / "knowledge" / "status" / "project-status.md").read_text(encoding="utf-8") == (
        STATUS + "Goal: ship v1.\nNext: synps brief.\n")
    assert git(root, "show", "--name-only", "--format=%s", "HEAD").split() == [
        "Update", "Project", "Status", "knowledge/status/project-status.md"]
    assert git(root, "diff", "--cached", "--name-only").split() == ["other.txt"]


@pytest.mark.parametrize(("body", "reason"), [
    ("\n".join(f"line {i}" for i in range(21)), "rejected: Project Status has 21 lines; the limit is 20"),
    ("Next: deploy with password: hunter2", "rejected: contains secret-like content"),
    ("", "rejected: Project Status is empty"),
    (" \n\n", "rejected: Project Status is empty"),
])
def test_invalid_status_changes_nothing(root, body, reason):
    write_status(root, "Old.\n")
    git(root, "add", "knowledge/status/project-status.md")
    git(root, "commit", "-q", "-m", "old status")

    result = runner.invoke(app, ["status", "set", "--body", body])

    assert result.exit_code == 1
    assert result.output == reason + "\n"
    assert (root / "knowledge" / "status" / "project-status.md").read_text(encoding="utf-8") == STATUS + "Old.\n"
    assert git(root, "log", "-1", "--format=%s").strip() == "old status"


def test_line_limit_from_environment(root, monkeypatch):
    monkeypatch.setenv("SYNPS_STATUS_LINES", "2")
    result = runner.invoke(app, ["status", "set", "--body", "a\nb\nc"])
    assert result.output == "rejected: Project Status has 3 lines; the limit is 2\n"


def test_status_set_outside_git_restores_old_file(root):
    write_status(root, "Old.\n")
    (root / ".git").rename(root / "not-git")

    result = runner.invoke(app, ["status", "set", "--body", "New."])

    assert result.exit_code == 1
    assert result.output.startswith("not committed, nothing written: ")
    assert (root / "knowledge" / "status" / "project-status.md").read_text(encoding="utf-8") == STATUS + "Old.\n"


def test_bad_line_limit_is_rejected_without_traceback(root, monkeypatch):
    monkeypatch.setenv("SYNPS_STATUS_LINES", "x")
    result = runner.invoke(app, ["status", "set", "--body", "a"])
    assert result.exit_code == 1
    assert result.output == "rejected: SYNPS_STATUS_LINES must be a positive integer\n"


@pytest.mark.parametrize("cap", ["bad", "0"])
def test_bad_hook_cap_warns_in_one_line(root, monkeypatch, cap):
    monkeypatch.setenv("SYNPS_HOOK_MAX", cap)
    write_status(root, "Goal: ship v1.\n")
    result = hook(root)
    assert result.exit_code == 0
    assert result.output == "synps: SYNPS_HOOK_MAX must be a positive integer\n"


def test_status_with_invalid_project_status_is_rejected(root):
    path = root / "knowledge" / "status" / "project-status.md"
    path.parent.mkdir(exist_ok=True)
    path.write_text("no front matter\n", encoding="utf-8")

    result = runner.invoke(app, ["status"])

    assert result.exit_code == 1
    assert result.output == "rejected: Project Status is invalid: missing front matter; run synps check\n"
