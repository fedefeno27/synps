"""The one place SYNPS runs git; every failure surfaces as GitError."""

import hashlib
import subprocess
from pathlib import Path


class GitError(Exception):
    """git failed or is missing; the message is git's first line of output."""


class GitMissing(GitError):
    """git is not installed, so no answer from it means anything."""


def run(cwd: Path, *args: str) -> str:
    """Return stdout of git args run in cwd; raise GitError if it fails."""
    try:
        result = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8")
    except FileNotFoundError as error:
        raise GitMissing("git not found; install git") from error
    if result.returncode:
        # git's first line names the cause; later lines are advice meant for humans.
        lines = (result.stderr or result.stdout).strip().splitlines()
        raise GitError(lines[0] if lines else f"git {args[0]} failed")
    return result.stdout


def query(cwd: Path, *args: str) -> str | None:
    """Return stdout of git args run in cwd, or None if git answers no or fails."""
    try:
        return run(cwd, *args)
    except GitError:
        return None


def commits(cwd: Path, names: list[str]) -> set[str]:
    """Return the names that resolve to a commit, asking one git process; none outside git."""
    if not names:
        return set()
    try:
        result = subprocess.run(["git", "cat-file", "--batch-check"], cwd=cwd, capture_output=True, text=True,
                                encoding="utf-8", input="".join(f"{n}^{{commit}}\n" for n in names))
    except FileNotFoundError:
        return set()
    # One output line per input line: "<sha> commit <size>", or "<name> missing" (or ambiguous).
    lines = result.stdout.splitlines() if result.returncode == 0 else []
    return {n for n, line in zip(names, lines) if line.split()[1:2] == ["commit"]}


def digest(path: Path) -> str:
    """Return the SHA-256 of a file, read in chunks."""
    sha = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            sha.update(chunk)
    return sha.hexdigest()
