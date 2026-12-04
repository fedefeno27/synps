import json
import os
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest
from typer.testing import CliRunner

from synps.cli import app
from synps.index import IGNORE

runner = CliRunner()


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


def write_decision(root: Path, id_: str, title: str) -> None:
    path = root / "knowledge" / "decisions" / f"{id_}.md"
    path.parent.mkdir(exist_ok=True)
    path.write_text(f"---\nid: {id_}\ntype: decision\ntitle: {title}\nevidence: [README.md]\n---\nWhy.\n",
                    encoding="utf-8")


def prompt(root: Path, text: str, session: str = "s1"):
    payload = {"hook_event_name": "UserPromptSubmit", "cwd": str(root), "session_id": session, "prompt": text}
    return runner.invoke(app, ["hook", "prompt"], input=json.dumps(payload))


def stop(root: Path, session: str = "s1"):
    payload = {"hook_event_name": "Stop", "cwd": str(root), "session_id": session,
               "transcript_path": str(root / f"{session}.jsonl")}
    return runner.invoke(app, ["hook", "stop"], input=json.dumps(payload))


@pytest.fixture(autouse=True)
def started(monkeypatch) -> list[list[str]]:
    """Collect the changed paths of each background recording the Stop hook starts, instead of starting it."""
    calls: list[list[str]] = []
    monkeypatch.setattr("synps.recorder.start", lambda root, transcript, files: calls.append(files))
    return calls


def commit_gitignore(root: Path) -> None:
    """Commit knowledge/.gitignore as synps start will, so git status shows only real changes."""
    (root / "knowledge" / ".gitignore").write_text(IGNORE, encoding="utf-8")
    git(root, "add", "knowledge/.gitignore")
    git(root, "commit", "-q", "-m", "ignore index")


def test_prompt_prints_top_three_matches(root):
    for n in range(1, 6):
        write_decision(root, f"2026-11-0{n}-index", f"Index choice {n}")
    write_decision(root, "2026-11-06-unrelated", "Something else")

    result = prompt(root, "How should the index work?")

    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    assert len(lines) == 3
    assert all(" | Index choice " in line for line in lines)


def test_prompt_skips_project_status(root):
    status = root / "knowledge" / "status" / "project-status.md"
    status.parent.mkdir()
    status.write_text("---\nid: project-status\ntype: status\ntitle: Project Status\n---\nIndex next.\n",
                      encoding="utf-8")
    write_decision(root, "2026-11-01-fts5-index", "Index with FTS5")

    result = prompt(root, "index")

    assert result.output == "2026-11-01-fts5-index | Index with FTS5\n"


@pytest.mark.parametrize("text", ["nothing matches here", "the a of", "", "indexx"])
def test_prompt_without_matches_prints_nothing(root, text):
    write_decision(root, "2026-11-01-fts5-index", "Index with FTS5")

    result = prompt(root, text)

    assert result.exit_code == 0
    assert result.output == ""


def test_prompt_with_bad_input_warns_in_one_line(root):
    result = runner.invoke(app, ["hook", "prompt"], input="not json")

    assert result.exit_code == 0
    assert result.output.startswith("synps: ")
    assert result.output.count("\n") == 1


def test_prompt_without_knowledge_base_warns_in_one_line(tmp_path):
    result = prompt(tmp_path, "index")

    assert result.exit_code == 0
    assert result.output == "synps: no knowledge/ folder found here or above; run synps start\n"


def test_prompt_writes_utf8_through_a_real_pipe(root):
    write_decision(root, "2026-11-01-caffe-index", "Caffè index")
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONIOENCODING", "PYTHONUTF8")}
    payload = {"cwd": str(root), "session_id": "s1", "prompt": "caffè"}

    result = subprocess.run(
        [sys.executable, "-c", "from synps.cli import app; app()", "hook", "prompt"],
        input=json.dumps(payload).encode("utf-8"), capture_output=True, env=env,
    )

    assert result.returncode == 0
    assert result.stdout == "2026-11-01-caffe-index | Caffè index\n".encode("utf-8")


def test_stop_is_silent_when_nothing_changed(root, started):
    (root / "dirty.txt").write_text("before the task", encoding="utf-8")
    prompt(root, "read only question")

    result = stop(root)

    assert result.exit_code == 0
    assert result.output == ""
    assert started == []


@pytest.mark.parametrize("change, path", [("edit", "README.md"), ("new", "src.py"), ("delete", "README.md"),
                                          ("edit-dirty", "dirty.txt"), ("commit", "README.md")])
def test_stop_records_in_background_when_files_changed(root, started, change, path):
    (root / "dirty.txt").write_text("before the task", encoding="utf-8")
    prompt(root, "change something")

    if change == "edit":
        (root / "README.md").write_text("changed", encoding="utf-8")
    elif change == "new":
        (root / "src.py").write_text("x = 1", encoding="utf-8")
    elif change == "delete":
        (root / "README.md").unlink()
    elif change == "edit-dirty":
        (root / "dirty.txt").write_text("changed during the task", encoding="utf-8")
    else:
        (root / "README.md").write_text("changed", encoding="utf-8")
        git(root, "commit", "-q", "-am", "work")

    result = stop(root)

    assert result.exit_code == 0
    assert result.output == ""  # never blocks, so Claude Code shows no error
    assert started == [[path]]
    assert prompt(root, "next message").output == ""


def test_stop_without_a_transcript_records_nothing(root, started):
    prompt(root, "change something")
    (root / "README.md").write_text("changed", encoding="utf-8")

    payload = {"hook_event_name": "Stop", "cwd": str(root), "session_id": "s1"}
    runner.invoke(app, ["hook", "stop"], input=json.dumps(payload))

    assert started == []


def test_stop_detects_same_size_edit_with_restored_mtime_in_git_racy_window(root, started):
    path = root / "README.md"
    # git re-reads only files not older than its index (in whole seconds); outside that window the edit is unseen.
    mtime = path.stat().st_mtime_ns
    # Make the file strictly newer than the index across filesystem timestamp rounding.
    index_mtime = mtime - 2_000_000_000
    os.utime(root / ".git" / "index", ns=(index_mtime, index_mtime))
    prompt(root, "change something")
    before = path.stat()
    path.write_text("y" * before.st_size, encoding="utf-8")
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))

    stop(root)

    assert started == [["README.md"]]


def test_stop_records_in_a_host_project_below_the_git_root(root, started):
    app_dir = root / "app"
    (app_dir / "knowledge").mkdir(parents=True)
    (app_dir / "main.py").write_text("x = 1", encoding="utf-8")
    git(root, "add", "app/main.py")
    git(root, "commit", "-q", "-m", "app")
    prompt(app_dir, "change something")

    (app_dir / "main.py").write_text("x = 2", encoding="utf-8")
    stop(app_dir)

    assert started == [["main.py"]]


def test_snapshot_holds_only_changed_paths(root):
    commit_gitignore(root)
    (root / "dirty.txt").write_text("new", encoding="utf-8")

    prompt(root, "anything")

    turn = root / ".git" / "synps-turn-s1.json"
    assert [item[0] for item in json.loads(turn.read_text(encoding="utf-8"))["state"]] == ["dirty.txt"]


def test_prompt_truncates_an_unusually_long_title(root):
    write_decision(root, "2026-11-01-long-title", "Long title " + "x" * 20000)

    result = prompt(root, "long title")

    assert result.exit_code == 0
    assert len(result.output) <= 1000
    assert result.output.startswith("2026-11-01-long-title | Long title ")


def test_prompt_reports_what_the_previous_task_recorded(root):
    prompt(root, "record only")
    runner.invoke(app, ["add", "Use Markdown", "--slug", "markdown", "--evidence", "README.md"])
    runner.invoke(app, ["status", "set", "--body", "Goal: ship."])

    stop(root)
    output = prompt(root, "next message").output

    assert output == f"synps: recorded {date.today()}-markdown, project-status.\n"


def test_entries_changed_after_recording_are_counted_not_listed(root):
    for slug in ("a", "b"):
        runner.invoke(app, ["add", f"Use {slug}", "--slug", slug, "--evidence", "README.md"])
    prompt(root, "add aliases and record one")
    for slug in ("a", "b"):
        runner.invoke(app, ["alias", f"{date.today()}-{slug}", "other words"])
    runner.invoke(app, ["add", "Use Markdown", "--slug", "markdown", "--evidence", "README.md"])

    stop(root)

    assert prompt(root, "next message").output == f"synps: recorded {date.today()}-markdown; updated 2 Entries.\n"


def test_only_updated_entries_are_reported_as_updated(root):
    runner.invoke(app, ["add", "Use a", "--slug", "a", "--evidence", "README.md"])
    prompt(root, "add an alias")
    runner.invoke(app, ["alias", f"{date.today()}-a", "other words"])

    stop(root)

    assert prompt(root, "next message").output == "synps: updated 1 Entry.\n"


def test_a_long_recorded_list_is_cut_to_five_ids(root):
    prompt(root, "record many")
    for slug in "abcdefg":
        runner.invoke(app, ["add", f"Use {slug}", "--slug", slug, "--evidence", "README.md"])

    stop(root)

    ids = ", ".join(f"{date.today()}-{s}" for s in "abcde")
    assert prompt(root, "next message").output == f"synps: recorded {ids} and 2 more.\n"


def test_recorded_line_is_shown_once(root):
    prompt(root, "change and record")
    (root / "README.md").write_text("changed", encoding="utf-8")
    runner.invoke(app, ["add", "Use Markdown", "--slug", "markdown", "--evidence", "README.md"])
    stop(root)
    stop(root)  # a notification turn keeps what was recorded

    assert prompt(root, "next message").output == f"synps: recorded {date.today()}-markdown.\n"
    stop(root)
    assert prompt(root, "next message").output == ""


def test_prompt_reports_a_recording_committed_after_the_stop(root):
    prompt(root, "change something")
    (root / "README.md").write_text("changed", encoding="utf-8")
    stop(root)
    runner.invoke(app, ["add", "Use Markdown", "--slug", "markdown", "--evidence", "README.md"])  # the recorder

    assert prompt(root, "next message").output == f"synps: recorded {date.today()}-markdown.\n"
    assert prompt(root, "next message").output == ""


def test_a_recording_committed_during_the_next_turn_is_reported_after_it(root):
    prompt(root, "change something")
    (root / "README.md").write_text("changed", encoding="utf-8")
    stop(root)
    prompt(root, "next task")
    runner.invoke(app, ["add", "Use Markdown", "--slug", "markdown", "--evidence", "README.md"])  # the recorder
    stop(root)

    assert prompt(root, "next message").output == f"synps: recorded {date.today()}-markdown.\n"


def test_each_stop_records_only_its_own_changes(root, started):
    prompt(root, "change something")
    (root / "README.md").write_text("changed", encoding="utf-8")
    stop(root)
    stop(root)  # a notification turn that changed nothing

    assert started == [["README.md"]]


def test_stop_tracks_sessions_separately(root, started):
    prompt(root, "first", session="a")
    (root / "README.md").write_text("changed", encoding="utf-8")
    prompt(root, "second", session="b")

    stop(root, session="a")
    stop(root, session="b")

    assert started == [["README.md"]]


def test_turn_without_prompt_compares_with_the_last_stop(root, started):
    (root / "dirty.txt").write_text("before", encoding="utf-8")
    prompt(root, "first turn")
    stop(root)
    stop(root)  # a notification turn that changed nothing
    assert started == []

    (root / "README.md").write_text("changed", encoding="utf-8")
    stop(root)  # a notification turn that changed a file
    assert started == [["README.md"]]


def test_first_stop_ever_without_prompt_is_silent(root, started):
    (root / "README.md").write_text("changed before SYNPS knew", encoding="utf-8")

    assert stop(root).output == ""
    assert started == []


def test_prompt_outside_git_still_recalls(root):
    write_decision(root, "2026-11-01-fts5-index", "Index with FTS5")
    (root / ".git").rename(root / "not-git")

    assert prompt(root, "index").output == "2026-11-01-fts5-index | Index with FTS5\n"
    assert stop(root).output == ""


def test_snapshot_is_not_in_the_working_tree(root):
    commit_gitignore(root)
    prompt(root, "anything")

    assert git(root, "status", "--porcelain") == ""


def test_stop_with_bad_input_warns_in_one_line(root):
    result = runner.invoke(app, ["hook", "stop"], input="not json")

    assert result.exit_code == 0
    assert result.output.startswith("synps: ")
    assert result.output.count("\n") == 1


def test_prompt_without_matches_is_not_logged(root):
    write_decision(root, "2026-11-01-fts5-index", "Index with FTS5")

    prompt(root, "my password is hunter2")

    assert not (root / "knowledge" / ".misses.log").exists()


def test_hook_without_git_installed_warns_in_one_line(root, monkeypatch):
    import subprocess as sp

    real = sp.run
    def no_git(args, *rest, **kw):
        if args[0] == "git":
            raise FileNotFoundError("git")
        return real(args, *rest, **kw)
    monkeypatch.setattr(sp, "run", no_git)

    result = prompt(root, "anything")

    assert result.exit_code == 0
    assert result.output == "synps: git not found; install git\n"


def test_turn_end_returns_the_changed_paths(root):
    from synps import turn

    commit_gitignore(root)
    assert turn.begin(root, "t1") == ""
    (root / "README.md").write_text("changed", encoding="utf-8")
    (root / "knowledge" / "note.md").write_text("a recording, not work", encoding="utf-8")

    assert turn.end(root, "t1") == ["README.md"]
    assert turn.begin(root, "t1") == ""


def test_turn_outside_git_tracks_nothing(tmp_path):
    from synps import turn

    assert turn.begin(tmp_path, "t1") == ""
    turn.end(tmp_path, "t1")
    assert turn.begin(tmp_path, "t1") == ""


def test_each_hook_starts_git_twice(root, started, monkeypatch):
    # Each git process costs about 20 ms on Windows, paid on every message.
    calls = []
    real = subprocess.run
    monkeypatch.setattr(subprocess, "run", lambda cmd, *a, **k: (calls.append(cmd[0]), real(cmd, *a, **k))[1])
    prompt(root, "change something")
    assert calls.count("git") == 2

    calls.clear()
    (root / "README.md").write_text("changed", encoding="utf-8")
    stop(root)
    assert calls.count("git") == 2
    assert started == [["README.md"]]
