"""Turn State: what changed and what was recorded between a user message and the next, kept inside .git/.

The state file holds HEAD, the paths outside knowledge/ with digests, and the ids recorded or updated since.
Only this module reads or writes it.
"""

import json
import re
from pathlib import Path
from typing import NamedTuple

from synps import entries, git

# Recorded ids named in the prompt line; the rest are counted, so a bulk change stays one short line.
NAMED = 5
# Changes under knowledge/ are recordings themselves, not work that needs recording.
OUTSIDE_KB = ["--", ".", f":(exclude){entries.KNOWLEDGE}"]


class Repo(NamedTuple):
    """Where a Host Project sits in git, from one git call: each git process costs about 20 ms on Windows."""

    state: Path  # the per-session state file inside .git/
    top: Path  # the git root, which git status paths are relative to
    prefix: str  # the Host Project's path below the git root: "" or ending in "/"


def begin(base: Path, session_id: object) -> str:
    """Start a turn at a user message: return what was recorded since the previous one, and take a snapshot.

    Recordings committed after the last Stop, by the background recorder, count too. Outside git return "".
    """
    repo = _repo(base, session_id)
    if repo is None:
        return ""
    path, now = repo.state, _snapshot(base, repo)
    outcome = ""
    if path.exists():
        last = json.loads(path.read_text(encoding="utf-8"))
        recorded, updated = _recorded(base, last, now)
        recorded = list(dict.fromkeys(last.get("recorded", []) + recorded))
        updated = [i for i in dict.fromkeys(last.get("updated", []) + updated) if i not in recorded]
        if recorded or updated:
            outcome = _outcome(recorded, updated)
    path.write_text(json.dumps(now), encoding="utf-8")
    return outcome


def end(base: Path, session_id: object) -> list[str]:
    """End a turn: note which Entries it committed; return the paths outside knowledge/ it changed."""
    repo = _repo(base, session_id)
    if repo is None:
        return []  # outside git nothing can be recorded
    path, now = repo.state, _snapshot(base, repo)
    changed = []
    if path.exists():
        before = json.loads(path.read_text(encoding="utf-8"))
        changed = _changed(base, repo.prefix, before, now)
        recorded, updated = _recorded(base, before, now)
        now["recorded"] = list(dict.fromkeys(before.get("recorded", []) + recorded))
        now["updated"] = [i for i in dict.fromkeys(before.get("updated", []) + updated) if i not in now["recorded"]]
    # Keep now as the baseline: turns without a user message (task notifications) get no prompt snapshot.
    path.write_text(json.dumps(now), encoding="utf-8")
    return changed


def _repo(base: Path, session_id: object) -> Repo | None:
    """Return where base sits in git, with its per-session state file inside .git/; None outside git."""
    session = re.sub(r"[^\w-]", "", str(session_id or "")) or "default"
    try:
        found = git.run(base, "rev-parse", "--show-toplevel", "--show-prefix", "--git-path", f"synps-turn-{session}.json")
    except git.GitMissing:
        raise
    except git.GitError:
        return None
    top, prefix, state = found.splitlines()
    return Repo(base / state, Path(top), prefix)


def _snapshot(base: Path, repo: Repo) -> dict:
    """Return HEAD plus every changed path outside knowledge/ with a content digest."""
    # git status trusts its index stat cache, so only changed files are read, not the whole tree. Porcelain paths
    # are relative to the git root; no optional locks, so the user's own git commands never wait on this one.
    # --branch adds HEAD as "# branch.oid <sha>", or "(initial)" before the first commit.
    listing = git.run(base, "--no-optional-locks", "status", "--porcelain=v2", "--branch", "-z",
                      "--untracked-files=all", "--no-renames", *OUTSIDE_KB)
    head, paths = "", []
    for item in filter(None, listing.split("\0")):
        if item.startswith("# branch.oid "):
            head = item.removeprefix("# branch.oid ").replace("(initial)", "")
        elif not item.startswith("#"):
            paths.append(_status_path(item))
    state = []
    for rel in sorted(paths):
        path = repo.top / rel
        state.append([rel, git.digest(path)] if path.exists() else [rel])
    return {"head": head, "state": state}


def _status_path(item: str) -> str:
    """Return the path of one porcelain v2 entry: changed (1), unmerged (u), untracked (?) or ignored (!)."""
    fields = {"1": 8, "u": 10}.get(item[0])
    return item.split(" ", fields)[fields] if fields else item[2:]


def _recorded(base: Path, before: dict, now: dict) -> tuple[list[str], list[str]]:
    """Return the ids of Entries committed between two snapshots: (added or Project Status, other changed ones).

    Recordings are always committed; an existing Entry changes only by synps alias.
    """
    if not before["head"] or before["head"] == now["head"]:
        return [], []
    lines = git.query(base, "diff", "--name-status", "--diff-filter=AM", before["head"], now["head"],
                      "--", entries.KNOWLEDGE) or ""
    recorded, updated = [], []
    for line in lines.splitlines():
        status, name = line.split("\t", 1)
        if name.endswith(".md"):
            id_ = entries.id_of(name)
            (recorded if status == "A" or id_ == entries.STATUS_ID else updated).append(id_)
    return recorded, updated


def _outcome(recorded: list[str], updated: list[str]) -> str:
    """Return the prompt line naming at most NAMED recorded ids and counting updated Entries."""
    parts = []
    if recorded:
        more = len(recorded) - NAMED
        parts.append("recorded " + ", ".join(recorded[:NAMED]) + (f" and {more} more" if more > 0 else ""))
    if updated:
        parts.append(f"updated {len(updated)} Entr{'ies' if len(updated) > 1 else 'y'}")
    return f"synps: {'; '.join(parts)}.\n"


def _changed(base: Path, prefix: str, before: dict, now: dict) -> list[str]:
    """Return the paths outside knowledge/ that changed between two snapshots, committed or not, sorted.

    Paths are relative to base, as Evidence is; git reports them relative to the git root.
    """
    old, new = ({tuple(item) for item in snap["state"]} for snap in (before, now))
    paths = {item[0] for item in old ^ new}
    if before["head"] and now["head"] != before["head"]:
        diff = git.query(base, "diff", "--name-only", before["head"], now["head"], *OUTSIDE_KB) or ""
        paths.update(diff.splitlines())
    return sorted(p.removeprefix(prefix) for p in paths)
