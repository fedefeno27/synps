"""Claude Code hooks: recall on each user message, plus background recording after a task that changed files."""

from pathlib import Path

from synps import budget, entries, index, recorder, turn

TOP = 3


def root(payload: dict) -> Path:
    """Return the Host Project root for the cwd Claude Code sent."""
    found = entries.find_root(Path(payload.get("cwd") or Path.cwd()))
    if found is None:
        raise LookupError("no knowledge/ folder found here or above; run synps start")
    return found


def prompt(payload: dict) -> str:
    """Begin the turn; return what the previous task recorded, then the top matching Entries, one line each."""
    limit = budget.chars("SYNPS_PROMPT_MAX", 250)
    base = root(payload)
    outcome = turn.begin(base, payload.get("session_id"))
    with index.session(base) as kb:
        # One spare hit: Project Status is already injected at session start.
        hits = kb.search(payload.get("prompt", ""), limit=TOP + 1)
    return outcome + _prompt_lines([h for h in hits if h.id != entries.STATUS_ID][:TOP], limit)


def stop(payload: dict) -> str:
    """End the turn; if it changed files, record its Decisions in the background; print nothing."""
    base = root(payload)
    changed = turn.end(base, payload.get("session_id"))
    if changed and payload.get("transcript_path"):
        recorder.start(base, Path(payload["transcript_path"]), changed)
    return ""


def session_start(payload: dict) -> str:
    """Return Project Status plus a count of active Decisions, cut at SYNPS_HOOK_MAX tokens."""
    cap = budget.chars("SYNPS_HOOK_MAX", 2000)
    base = root(payload)
    with index.session(base) as kb:
        count = len(kb.active_decisions())
    # The prompt hook names the relevant Decisions; listing all of them here costs tokens on every API call.
    noun = "Decision" if count == 1 else "Decisions"
    line = f"\n\n{count} active {noun}: synps search <words> before a design choice.\n" if count else "\n"
    return (budget.truncate(status_text(base), max(cap - len(line), 0)) + line)[:cap]


def status_text(base: Path) -> str:
    """Return the Project Status body, or how to create one; raise ValueError if it is invalid."""
    body = entries.read_status(base)
    return "no Project Status yet; run synps status set" if body is None else body


def _prompt_lines(hits: list[index.Hit], limit: int) -> str:
    """Return one 'id | title' line per hit, shortening titles so the total stays within limit characters."""
    lines: list[str] = []
    used = 0
    for hit in hits:
        prefix = f"{hit.id} | "
        room = limit - used - len(prefix) - 1
        if room < 1:
            break
        title = budget.truncate(" ".join(hit.title.split()), room)
        lines.append(f"{prefix}{title}\n")
        used += len(lines[-1])
    return "".join(lines)
