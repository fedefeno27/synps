"""Turn State: what changed and what was recorded between a user message and the next, kept inside .git/.

The state file holds HEAD, the paths outside knowledge/ with digests, and the ids recorded or updated since.
Only this module reads or writes it.
"""

import json
import re
from pathlib import Path

from synps import entries, git

# Recorded ids named in the prompt line; the rest are counted, so a bulk change stays one short line.
NAMED = 5
# Changes under knowledge/ are recordings themselves, not work that needs recording.
OUTSIDE_KB = ["--", ".", f":(exclude){entries.KNOWLEDGE}"]


def begin(base: Path, session_id: object) -> str:
    """Start a turn at a user message: return what was recorded since the previous one, and take a snapshot.

    Recordings committed after the last Stop, by the background recorder, count too. Outside git return "".
    """
    path = _state_file(base, session_id)
    if path is None:
        return ""
    now = _snapshot(base)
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
    path = _state_file(base, session_id)
    if path is None:
        return []  # outside git nothing can be recorded
    now = _snapshot(base)
    changed = []
    if path.exists():
        before = json.loads(path.read_text(encoding="utf-8"))
        changed = _changed(base, before, now)
        recorded, updated = _recorded(base, before, now)
        now["recorded"] = list(dict.fromkeys(before.get("recorded", []) + recorded))
        now["updated"] = [i for i in dict.fromkeys(before.get("updated", []) + updated) if i not in now["recorded"]]
    # Keep now as the baseline: turns without a user message (task notifications) get no prompt snapshot.
    path.write_text(json.dumps(now), encoding="utf-8")
    return changed


def _state_file(base: Path, session_id: object) -> Path | None:
    """Return the per-session state file inside .git/, so it is never committed; None outside git."""
    session = re.sub(r"[^\w-]", "", str(session_id or "")) or "default"
    try:
        found = git.run(base, "rev-parse", "--git-path", f"synps-turn-{session}.json")
    except git.GitMissing:
        raise
    except git.GitError:
        return None
    return base / found.strip()


def _snapshot(base: Path) -> dict:
    """Return HEAD plus every changed path outside knowledge/ with a content digest."""
    top = Path(git.run(base, "rev-parse", "--show-toplevel").strip())
    # git status trusts its index stat cache, so only changed files are read, not the whole tree. Porcelain paths
    # are relative to the git root; no optional locks, so the user's own git commands never wait on this one.
    listing = git.run(base, "--no-optional-locks", "status", "--porcelain", "-z", "--untracked-files=all",
                      "--no-renames", *OUTSIDE_KB)
    state = []
    for rel in sorted(item[3:] for item in listing.split("\0") if item):
        path = top / rel
        state.append([rel, git.digest(path)] if path.exists() else [rel])
    head = git.query(base, "rev-parse", "-q", "--verify", "HEAD") or ""
    return {"head": head.strip(), "state": state}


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


def _changed(base: Path, before: dict, now: dict) -> list[str]:
    """Return the paths outside knowledge/ that changed between two snapshots, committed or not, sorted.

    Paths are relative to base, as Evidence is; git reports them relative to the git root.
    """
    old, new = ({tuple(item) for item in snap["state"]} for snap in (before, now))
    paths = {item[0] for item in old ^ new}
    if before["head"] and now["head"] != before["head"]:
        diff = git.query(base, "diff", "--name-only", before["head"], now["head"], *OUTSIDE_KB) or ""
        paths.update(diff.splitlines())
    prefix = git.run(base, "rev-parse", "--show-prefix").strip()
    return sorted(p.removeprefix(prefix) for p in paths)
