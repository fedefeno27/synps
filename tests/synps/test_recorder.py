import json
import subprocess
from datetime import date
from pathlib import Path

import pytest

from synps import recorder


@pytest.fixture
def root(tmp_path: Path, monkeypatch) -> Path:
    for key, value in {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}.items():
        monkeypatch.setenv(key, value)
    (tmp_path / "knowledge").mkdir()
    (tmp_path / "README.md").write_text("x", encoding="utf-8")
    for args in (["init", "-q"], ["add", "README.md"], ["commit", "-q", "-m", "init"]):
        subprocess.run(["git", *args], cwd=tmp_path, check=True)
    return tmp_path


def transcript(path: Path, events: list[dict]) -> Path:
    path.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
    return path


def assistant(*blocks: dict) -> dict:
    return {"type": "assistant", "message": {"content": list(blocks)}}


def test_last_turn_keeps_request_messages_edits_and_commands_of_the_last_turn(tmp_path):
    path = transcript(tmp_path / "t.jsonl", [
        {"type": "user", "message": {"content": "old request"}},
        assistant({"type": "text", "text": "old answer"}),
        {"type": "user", "message": {"content": "Use YAML for config"}},
        assistant({"type": "text", "text": "Switching to YAML."},
                  {"type": "tool_use", "name": "Read", "input": {"file_path": "a.py"}},
                  {"type": "tool_use", "name": "Edit", "input": {"file_path": "a.py", "new_string": "yaml.load"}}),
        {"type": "user", "message": {"content": [{"type": "tool_result", "content": "ok"}]}},
        assistant({"type": "tool_use", "name": "Bash", "input": {"command": "uv run pytest"}}),
    ])

    assert recorder.last_turn(path) == ("User request: Use YAML for config\n\nAgent: Switching to YAML.\n\n"
                                        "Edit a.py:\nyaml.load\n\nRan: uv run pytest")


def test_record_turn_commits_valid_decisions_and_reports_rejected_ones(root, monkeypatch):
    good = {"title": "Config is YAML", "slug": "config-yaml", "body": "Context: c\nChoice: c\nAlternatives: a\nWhy: w",
            "evidence": ["README.md"], "tags": ["config"], "aliases": ["settings format"]}
    bad = good | {"title": "Use TOML", "slug": "toml", "evidence": ["missing.py"]}
    monkeypatch.setattr(recorder, "propose", lambda root, turn, files: ([good, bad], 0.002))

    lines = recorder.record_turn(root, transcript(root / "t.jsonl", []), ["README.md"])

    assert lines == ["cost $0.0020", f"added {date.today()}-config-yaml", "Use TOML: rejected: evidence not found: missing.py"]
    log = subprocess.run(["git", "log", "--format=%s"], cwd=root, capture_output=True, text=True).stdout
    assert log.count("\n") == 2
