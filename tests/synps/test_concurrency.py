import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from synps.index import IGNORE

SYNPS = [sys.executable, "-c", "from synps.cli import app; app()"]


def synps(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([*SYNPS, *args], cwd=root, capture_output=True, text=True, encoding="utf-8")


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def root(tmp_path: Path, monkeypatch) -> Path:
    for key in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
        monkeypatch.setenv(key, "t")
    for key in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(key, "t@t")
    (tmp_path / "knowledge" / "glossary").mkdir(parents=True)
    (tmp_path / "knowledge" / "glossary" / "brief.md").write_text(
        "---\nid: brief\ntype: term\ntitle: Brief\n---\nSize-capped context.\n", encoding="utf-8")
    (tmp_path / "knowledge" / ".gitignore").write_text(IGNORE, encoding="utf-8")  # as synps start writes it
    (tmp_path / "README.md").write_text("x", encoding="utf-8")
    git(tmp_path, "init", "-q")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-q", "-m", "init")
    return tmp_path


def parallel(n: int, job) -> list[subprocess.CompletedProcess]:
    with ThreadPoolExecutor(n) as pool:
        return list(pool.map(job, range(n)))


def test_parallel_first_searches_all_succeed(root):
    results = parallel(8, lambda _: synps(root, "search", "brief"))

    assert [r.returncode for r in results] == [0] * 8, [r.stderr[-300:] for r in results if r.returncode]
    assert {r.stdout for r in results} == {"brief | Brief | Size-capped context.\n"}


def test_parallel_adds_all_commit(root):
    results = parallel(6, lambda i: synps(root, "add", f"Decision {i}", "--slug", f"race-{i}", "--evidence", "README.md"))

    assert [r.returncode for r in results] == [0] * 6, [r.stdout + r.stderr[-300:] for r in results if r.returncode]
    assert int(git(root, "rev-list", "--count", "HEAD")) == 7
    assert git(root, "status", "--porcelain") == ""


def test_higher_contention_adds_all_commit(root):
    results = parallel(32, lambda i: synps(root, "add", f"Decision {i}", "--slug", f"stress-{i}", "--evidence", "README.md"))

    assert [r.returncode for r in results] == [0] * 32, [r.stdout + r.stderr[-300:] for r in results if r.returncode]
    assert int(git(root, "rev-list", "--count", "HEAD")) == 33
