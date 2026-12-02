"""Build a Brief: a deterministic, size-capped selection of Entries for one task."""

from pathlib import Path

from synps import budget, entries, index

INSTRUCTION = "Keep tool outputs small: use synps search/show, read only the lines you need, and filter command output.\n"
DECISIONS = 5


def build(root: Path, kb: index.Index, task: str) -> str:
    """Return Project Status, top Decisions and the Glossary Terms they use, within SYNPS_BRIEF_MAX tokens.

    Raise budget.InvalidLimit if SYNPS_BRIEF_MAX cannot even hold the closing instruction, ValueError if Project Status is invalid.
    """
    room = budget.chars("SYNPS_BRIEF_MAX", 1500, len(INSTRUCTION)) - len(INSTRUCTION)
    out = ""

    def section(header: str, items: list[str]) -> list[int]:
        """Append the items that fit, whole, under header; return the indexes taken."""
        nonlocal room, out
        head, taken, text = f"## {header}\n", [], ""
        for i, item in enumerate(items):
            cost = len(item) + (0 if taken else len(head) + 1)
            if cost <= room:
                room -= cost
                taken.append(i)
                text += item
        if taken:
            out += head + text + "\n"
        return taken

    status = entries.read_status(root)
    if status:
        section("Project Status", [status + "\n"])

    found = [(h, kb.entry(h.id)) for h in kb.search(task, type_="decision", limit=DECISIONS)]
    found = [(h, e) for h, e in found if e]
    taken = section("Decisions", [f"### {h.id} | {h.title}\n" + (f"{e.body}\n" if e.body else "") for h, e in found])

    used = " ".join([task] + [f"{found[i][0].title} {found[i][1].body}" for i in taken])
    section("Glossary Terms", [f"**{t.title}**: {t.body}\n" for t in kb.terms(mentioned_in=used)])
    return out + INSTRUCTION
