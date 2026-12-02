"""List Entries recorded since the last review; the marker is a git ref, never an Entry."""

from pathlib import Path

from synps import entries, git, index

MARKER = "refs/synps/reviewed"


def review(root: Path) -> list[str]:
    """Return one line per Entry committed since the marker, oldest first, then move the marker to HEAD.

    Raise git.GitError outside a git repository or before the first commit.
    """
    head = git.run(root, "rev-parse", "--verify", "HEAD").strip()
    marker = git.query(root, "rev-parse", "-q", "--verify", MARKER)
    span = f"{marker.strip()}..{head}" if marker else head
    log = git.run(root, "log", "--reverse", "--diff-filter=AM", "--name-only", "--relative", "--format=", span,
                  "--", entries.KNOWLEDGE)
    with index.session(root) as session:
        kb = session.snapshot()
    by_path = {e.path: e for e in kb.valid}
    lines = []
    for rel in dict.fromkeys(filter(None, log.splitlines())):
        path = root / rel
        if path in kb.invalid:
            # An audit must show broken recordings, not hide them.
            lines.append(f"{rel} | invalid: {kb.invalid[path][0]}")
        elif path in by_path:
            entry = by_path[path]
            extra = f" [replaces {entry.replaces}]" if entry.replaces else ""
            extra += "".join(f" [evidence not found: {m}]" for m in kb.missing_evidence.get(entry.id, ()))
            lines.append(f"{entry.id} | {entry.title}{extra}")
        # else: reverted since, or not an Entry file
    git.run(root, "update-ref", MARKER, head)
    return lines
