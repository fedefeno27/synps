"""Record a turn's Decisions outside the main agent: Haiku reads the turn, Python validates and commits."""

import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

from synps import git, index, record

MODEL = "haiku"
TURN_MAX = 16000  # characters of turn text sent to the model
ITEM_MAX = 600  # characters per message, edit or command
RELATED = 5
FILES_MAX = 50  # changed paths passed on, to stay under the Windows command-line limit
LOG = "synps-recorder.log"  # inside .git/, so it is never committed
SYSTEM = """You record Decisions for a software project's Knowledge Base. You read one turn of a coding session \
(the user's request, the agent's messages, edits and commands, and the files it changed) and return the Decisions \
it made.

A Decision is a lasting choice a future agent must follow: a design, behaviour, interface, data format, naming, \
dependency or convention. It counts whether the user asked for it or the agent picked it. Not Decisions: routine \
edits, adding or fixing tests, refactors, renames, typo fixes, answering a question, anything already covered by \
one of the existing Decisions listed. Most turns contain none; return an empty list then.

For each Decision:
- title: one line stating the choice, in the present tense, at most 80 characters.
- slug: 1-3 lowercase words joined by hyphens.
- body: four short lines starting "Context:", "Choice:", "Alternatives:", "Why:". Use only facts from the turn; \
if the turn gives no reason, write "Why: requested by the user." or "Why: not stated in the turn."
- evidence: 1-3 paths from the changed files list that implement it.
- tags: 1-3 lowercase words.
- aliases: 4-8 other words or short questions someone might search with to find it."""
SCHEMA = {
    "type": "object",
    "properties": {"decisions": {"type": "array", "items": {
        "type": "object",
        "properties": {k: {"type": "string"} for k in ("title", "slug", "body")}
        | {k: {"type": "array", "items": {"type": "string"}} for k in ("evidence", "tags", "aliases")},
        "required": ["title", "slug", "body", "evidence", "tags", "aliases"],
    }}},
    "required": ["decisions"],
}


def last_turn(transcript: Path) -> str:
    """Return the last turn as text: the user's request, the agent's messages, its edits and commands."""
    events = [json.loads(line) for line in transcript.read_text(encoding="utf-8").splitlines() if line.strip()]
    starts = [i for i, e in enumerate(events) if e.get("type") == "user"
              and isinstance((e.get("message") or {}).get("content"), str)]
    if not starts:
        return ""
    parts = [f"User request: {events[starts[-1]]['message']['content'][:ITEM_MAX]}"]
    for event in events[starts[-1] + 1:]:
        if event.get("type") != "assistant":
            continue
        for block in event["message"].get("content", []):
            args = block.get("input", {})
            if block.get("type") == "text":
                parts.append(f"Agent: {block['text'][:ITEM_MAX]}")
            elif block.get("type") == "tool_use" and "file_path" in args and block["name"] != "Read":
                change = args.get("new_string") or args.get("content") or ""
                parts.append(f"{block['name']} {args['file_path']}:\n{change[:ITEM_MAX]}")
            elif block.get("type") == "tool_use" and "command" in args:
                parts.append(f"Ran: {args['command'][:ITEM_MAX]}")
    return "\n\n".join(parts)[-TURN_MAX:]


def propose(root: Path, turn: str, files: list[str]) -> tuple[list[dict], float]:
    """Ask the model for the turn's Decisions; return them as dicts, unvalidated, and the call's cost in USD."""
    with index.session(root) as kb:
        related = kb.search(turn[:2000], type_="decision", limit=RELATED)
    prompt = ("Existing Decisions:\n" + "".join(f"- {h.title}\n" for h in related)
              + "\nChanged files:\n" + "".join(f"- {f}\n" for f in files) + f"\nTurn:\n{turn}")
    # Run outside the project so its hooks do not fire for this session.
    with tempfile.TemporaryDirectory() as cwd:
        out = subprocess.run(
            ["claude", "-p", "--model", MODEL, "--tools", "", "--system-prompt", SYSTEM, "--json-schema",
             json.dumps(SCHEMA), "--output-format", "json", "--no-session-persistence"],
            input=prompt, cwd=cwd, capture_output=True, text=True, encoding="utf-8", check=True,
        )
    result = json.loads(out.stdout)
    return result.get("structured_output", {}).get("decisions", []), result.get("total_cost_usd", 0.0)


def record_turn(root: Path, transcript: Path, files: list[str]) -> list[str]:
    """Record the Decisions of the transcript's last turn, which changed files; return the cost, then one line per id
    or rejection."""
    proposed, cost = propose(root, last_turn(transcript), files)
    lines = [f"cost ${cost:.4f}"]
    for d in proposed:
        try:
            id_ = record.add(root, "decision", d["title"], slug=d["slug"], tags=d["tags"], evidence=d["evidence"],
                             body=d["body"], aliases=d["aliases"])
            lines.append(f"added {id_}")
        except record.Rejected as rejected:
            lines.append(f"{d['title']}: {'; '.join(rejected.args)}")
    return lines


def start(root: Path, transcript: Path, files: list[str]) -> None:
    """Run record_turn in a detached process that outlives the hook; its output is appended to the log in .git/."""
    log = open(root / git.run(root, "rev-parse", "--git-path", LOG).strip(), "a", encoding="utf-8")
    flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    subprocess.Popen([sys.executable, "-m", "synps.recorder", str(root), str(transcript), *files[:FILES_MAX]],
                     stdin=subprocess.DEVNULL, stdout=log, stderr=log, creationflags=flags,
                     start_new_session=os.name != "nt")
    log.close()


if __name__ == "__main__":
    root_, transcript_, *files_ = sys.argv[1:]
    print(f"{datetime.now().isoformat(timespec='seconds')} {transcript_}", flush=True)
    for line_ in record_turn(Path(root_), Path(transcript_), files_):
        print(line_, flush=True)
