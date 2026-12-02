import json
import re
import os
import subprocess
import sys
from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner

from synps.cli import app

runner = CliRunner()
CREATED = [
    "created knowledge/.gitignore",
    "created knowledge/status/project-status.md",
    "created .claude/skills/syn/SKILL.md",
    "created .claude/settings.json",
    "created AGENTS.md",
    "created CLAUDE.md",
]


@pytest.fixture
def root(tmp_path: Path, monkeypatch) -> Path:
    # The project's own synps executable sits next to the venv's Python.
    monkeypatch.setenv("PATH", str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"])
    monkeypatch.chdir(tmp_path)
    return tmp_path


def start():
    return runner.invoke(app, ["start"])


def snapshot(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def test_start_sets_up_an_empty_folder(root):
    result = start()

    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == CREATED
    assert runner.invoke(app, ["check"]).output == "ok: 1 entries\n"
    assert (root / "knowledge" / ".gitignore").read_text(encoding="utf-8") == ".index.sqlite*\n.misses.log\n"
    assert (root / "CLAUDE.md").read_text(encoding="utf-8") == "@AGENTS.md\n"
    assert "syn Skill" in (root / "AGENTS.md").read_text(encoding="utf-8")
    assert (root / ".claude" / "skills" / "syn" / "SKILL.md").read_text(encoding="utf-8").startswith("---\nname: syn\n")


def test_start_registers_exec_form_hooks(root):
    start()

    hooks = json.loads((root / ".claude" / "settings.json").read_text(encoding="utf-8"))["hooks"]
    assert hooks == {
        "SessionStart": [{"matcher": "startup|clear|compact",
                          "hooks": [{"type": "command", "command": "synps", "args": ["status", "--hook"]}]}],
        "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "synps", "args": ["hook", "prompt"]}]}],
        "Stop": [{"hooks": [{"type": "command", "command": "synps", "args": ["hook", "stop"]}]}],
    }


def test_registered_hooks_run(root):
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    start()
    hooks = json.loads((root / ".claude" / "settings.json").read_text(encoding="utf-8"))["hooks"]
    payload = json.dumps({"cwd": str(root), "session_id": "s1", "prompt": "hello"})

    for groups in hooks.values():
        result = runner.invoke(app, groups[0]["hooks"][0]["args"], input=payload)
        assert result.exit_code == 0
        assert not result.output.startswith("synps:"), result.output


def test_second_run_changes_nothing(root):
    start()
    before = snapshot(root)

    result = start()

    assert result.exit_code == 0
    assert result.output == "already set up\n"
    assert snapshot(root) == before


def test_start_preserves_existing_content(root):
    settings = {"permissions": {"allow": ["Bash(ls)"]},
                "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "notify"}]}]}}
    (root / ".claude").mkdir()
    (root / ".claude" / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
    (root / "knowledge").mkdir()
    (root / "knowledge" / ".gitignore").write_text("scratch/\n.misses.log", encoding="utf-8")
    (root / "AGENTS.md").write_bytes(b"# Rules\r\n\r\n- Be brief.")
    (root / "CLAUDE.md").write_text("Project notes.\n", encoding="utf-8")

    result = start()

    assert result.output.splitlines() == [
        "updated knowledge/.gitignore",
        "created knowledge/status/project-status.md",
        "created .claude/skills/syn/SKILL.md",
        "updated .claude/settings.json",
        "updated AGENTS.md",
        "updated CLAUDE.md",
    ]
    data = json.loads((root / ".claude" / "settings.json").read_text(encoding="utf-8"))
    assert data["permissions"] == settings["permissions"]
    assert data["hooks"]["Stop"][0] == settings["hooks"]["Stop"][0]
    assert len(data["hooks"]["Stop"]) == 2
    assert (root / "knowledge" / ".gitignore").read_text(encoding="utf-8") == "scratch/\n.misses.log\n.index.sqlite*\n"
    assert (root / "AGENTS.md").read_bytes().startswith(b"# Rules\r\n\r\n- Be brief.\r\n- Knowledge Base:")
    assert (root / "AGENTS.md").read_bytes().endswith(b"\r\n")
    assert (root / "CLAUDE.md").read_text(encoding="utf-8") == "Project notes.\n@AGENTS.md\n"
    assert start().output == "already set up\n"


def test_start_adds_the_pointer_even_if_agents_md_names_synps(root):
    (root / "AGENTS.md").write_text("# SYNPS rules\n", encoding="utf-8")

    start()

    assert (root / "AGENTS.md").read_text(encoding="utf-8").startswith("# SYNPS rules\n- Knowledge Base: use the syn Skill")


def test_start_keeps_an_existing_project_status(root):
    status = root / "knowledge" / "status" / "project-status.md"
    status.parent.mkdir(parents=True)
    status.write_text("---\nid: project-status\ntype: status\ntitle: Project Status\n---\nGoal: ship.\n", encoding="utf-8")

    start()

    assert status.read_text(encoding="utf-8").endswith("Goal: ship.\n")


def test_start_treats_crlf_checkout_as_unchanged(root):
    start()
    skill = root / ".claude" / "skills" / "syn" / "SKILL.md"
    skill.write_bytes(skill.read_bytes().replace(b"\n", b"\r\n"))

    assert start().output == "already set up\n"


def test_start_refreshes_an_outdated_skill(root):
    start()
    skill = root / ".claude" / "skills" / "syn" / "SKILL.md"
    skill.write_text("old", encoding="utf-8")

    assert start().output == "updated .claude/skills/syn/SKILL.md\n"


def test_start_rejects_invalid_settings(root):
    (root / ".claude").mkdir()
    (root / ".claude" / "settings.json").write_text("{not json", encoding="utf-8")

    result = start()

    assert result.exit_code == 1
    assert result.output.startswith("rejected: .claude/settings.json is not valid JSON")
    assert (root / ".claude" / "settings.json").read_text(encoding="utf-8") == "{not json"


@pytest.mark.parametrize("text", ["[]", '{"hooks": []}', '{"hooks": {"Stop": {}}}', '{"hooks": {"Stop": [{"hooks": "x"}]}}'])
def test_start_and_end_reject_misshapen_settings(root, text):
    (root / ".claude").mkdir()
    (root / ".claude" / "settings.json").write_text(text, encoding="utf-8")

    for result in (start(), end()):
        assert result.exit_code == 1
        assert result.output.startswith("rejected: .claude/settings.json")
    assert (root / ".claude" / "settings.json").read_text(encoding="utf-8") == text


def test_skill_documents_every_command(root):
    start()
    skill = (root / ".claude" / "skills" / "syn" / "SKILL.md").read_text(encoding="utf-8")
    group = typer.main.get_group(app)

    for name, command in group.commands.items():
        subs = getattr(command, "commands", {})
        if name == "hook":
            continue  # run by Claude Code, never by the agent
        assert re.search(rf"`synps {name}\b", skill), name
        for sub in subs:
            assert f"synps {name} {sub}" in skill, f"{name} {sub}"


def test_start_warns_when_synps_is_not_on_path(root, monkeypatch):
    monkeypatch.setenv("PATH", str(root))

    result = start()

    assert result.exit_code == 0
    assert result.output.splitlines()[-1] == (
        "warning: synps is not on PATH, so the hooks will fail; install it with uv tool install")


def end():
    return runner.invoke(app, ["end"])


def test_start_replaces_the_old_synps_skill_and_pointer(root):
    old_skill = root / ".claude" / "skills" / "synps" / "SKILL.md"
    old_skill.parent.mkdir(parents=True)
    old_skill.write_text("old", encoding="utf-8")
    (root / "AGENTS.md").write_text(
        "# Rules\n- Knowledge Base: use the synps Skill to recall and record Decisions, Glossary Terms and Project Status.\n",
        encoding="utf-8")

    result = start()

    assert "removed .claude/skills/synps/SKILL.md" in result.output.splitlines()
    assert not old_skill.parent.exists()
    agents = (root / "AGENTS.md").read_text(encoding="utf-8")
    assert "synps Skill" not in agents
    assert agents.count("syn Skill") == 1


def test_end_undoes_start_in_an_empty_folder_but_keeps_knowledge(root):
    start()
    status = (root / "knowledge" / "status" / "project-status.md").read_bytes()

    result = end()

    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [
        "removed .claude/skills/syn/SKILL.md",
        "removed .claude/settings.json",
        "removed AGENTS.md",
        "removed CLAUDE.md",
    ]
    assert sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()) == [
        "knowledge/.gitignore", "knowledge/status/project-status.md"]
    assert not (root / ".claude").exists()
    assert (root / "knowledge" / "status" / "project-status.md").read_bytes() == status


def test_end_keeps_content_it_did_not_write(root):
    settings = {"permissions": {"allow": ["Bash(ls)"]},
                "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "notify"}]}]}}
    (root / ".claude").mkdir()
    (root / ".claude" / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
    (root / "AGENTS.md").write_bytes(b"# Rules\r\n\r\n- Be brief.\r\n")
    (root / "CLAUDE.md").write_text("Project notes.\n", encoding="utf-8")
    start()

    result = end()

    assert result.output.splitlines() == [
        "removed .claude/skills/syn/SKILL.md",
        "updated .claude/settings.json",
        "updated AGENTS.md",
    ]
    assert json.loads((root / ".claude" / "settings.json").read_text(encoding="utf-8")) == settings
    assert (root / "AGENTS.md").read_bytes() == b"# Rules\r\n\r\n- Be brief.\r\n"
    assert (root / "CLAUDE.md").read_text(encoding="utf-8") == "Project notes.\n@AGENTS.md\n"


def test_end_twice_changes_nothing(root):
    start()
    end()

    assert end().output == "nothing to remove\n"


def test_start_renames_supersedes_in_old_decisions(root):
    decisions = root / "knowledge" / "decisions"
    decisions.mkdir(parents=True)
    (decisions / "2026-11-01-old.md").write_text(
        "---\nid: 2026-11-01-old\ntype: decision\ntitle: Old\nevidence: [README.md]\n---\nOld.\n", encoding="utf-8")
    (root / "README.md").write_text("x\n", encoding="utf-8")
    new = decisions / "2026-11-02-new.md"
    new.write_bytes(b"---\r\nid: 2026-11-02-new\r\ntype: decision\r\ntitle: New\r\nevidence: [README.md]\r\n"
                    b"supersedes: 2026-11-01-old\r\n---\r\nsupersedes: stays in the body.\r\n")

    result = start()

    assert "updated knowledge/decisions/2026-11-02-new.md" in result.output.splitlines()
    assert new.read_bytes().endswith(b"replaces: 2026-11-01-old\r\n---\r\nsupersedes: stays in the body.\r\n")
    assert runner.invoke(app, ["check"]).output == "ok: 3 entries\n"
    assert "[replaced by 2026-11-02-new]" in runner.invoke(app, ["search", "old", "--history"]).output
    assert start().output == "already set up\n"
