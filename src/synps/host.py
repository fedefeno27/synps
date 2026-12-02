"""Start and end SYNPS in a Host Project: Skill, hooks and agent pointers; both safe to rerun."""

import json
import re
from importlib.resources import files
from pathlib import Path

from synps import entries, index

SKILL = ".claude/skills/syn/SKILL.md"
OLD_SKILL = ".claude/skills/synps/SKILL.md"
SETTINGS = ".claude/settings.json"
GITIGNORE = f"{entries.KNOWLEDGE}/.gitignore"
AGENTS_LINE = "- Knowledge Base: use the syn Skill (/syn) to recall and record Decisions, Glossary Terms and Project Status."
OLD_AGENTS_LINE = "- Knowledge Base: use the synps Skill to recall and record Decisions, Glossary Terms and Project Status."
IMPORT_LINE = "@AGENTS.md"
# Before the Replaced rename, Decisions named the Decision they replace with supersedes:.
OLD_FIELD = re.compile(r"^supersedes:", re.MULTILINE)
STATUS_STUB = entries.render("status", entries.STATUS_ID, entries.STATUS_TITLE, "Goal:\nDone:\nNext:\nBlockers:")
# event: (matcher, synps arguments); exec form, so no shell starts on every hook.
HOOKS = {
    "SessionStart": ("startup|clear|compact", ["status", "--hook"]),
    "UserPromptSubmit": (None, ["hook", "prompt"]),
    "Stop": (None, ["hook", "stop"]),
}


class _Files:
    """Writes and deletions under root, recording one 'created', 'updated' or 'removed' line per file changed."""

    def __init__(self, root: Path):
        self.root = root
        self.changes: list[str] = []

    def read(self, rel: str) -> str | None:
        path = self.root / rel
        return path.read_bytes().decode("utf-8-sig") if path.exists() else None

    def write(self, rel: str, text: str) -> None:
        old = self.read(rel)
        # A checkout with core.autocrlf turns LF into CRLF; that is not a change.
        if old is not None and text.replace("\r\n", "\n") == old.replace("\r\n", "\n"):
            return
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))
        self.changes.append(f"{'created' if old is None else 'updated'} {rel}")

    def remove(self, rel: str) -> None:
        path = self.root / rel
        if not path.exists():
            return
        path.unlink()
        self.changes.append(f"removed {rel}")
        # Drop folders left empty, up to the root.
        parent = path.parent
        while parent != self.root and not any(parent.iterdir()):
            parent.rmdir()
            parent = parent.parent

    def write_or_remove(self, rel: str, text: str | None) -> None:
        """Write text, or remove the file when nothing but whitespace is left."""
        if text is None:
            return
        if text.strip():
            self.write(rel, text)
        else:
            self.remove(rel)


def start(root: Path) -> list[str]:
    """Bring root up to date and return one line per file changed."""
    fs = _Files(root)
    settings = _with_hooks(fs.read(SETTINGS))  # first: invalid JSON must stop start before any write

    fs.write(GITIGNORE, _append(fs.read(GITIGNORE), index.IGNORE.splitlines()))
    if not (root / entries.STATUS_PATH).exists():
        fs.write(entries.STATUS_PATH, STATUS_STUB)
    for rel in _old_decisions(root):
        fs.write(rel, _rename_field(fs.read(rel)))
    fs.remove(OLD_SKILL)
    fs.write(SKILL, files("synps").joinpath("SKILL.md").read_text(encoding="utf-8"))
    if settings is not None:
        fs.write(SETTINGS, settings)

    agents = _drop(fs.read("AGENTS.md"), [OLD_AGENTS_LINE])
    fs.write("AGENTS.md", _append(agents, [AGENTS_LINE]))
    fs.write("CLAUDE.md", _append(fs.read("CLAUDE.md"), [IMPORT_LINE]))
    return fs.changes


def end(root: Path) -> list[str]:
    """Remove what start wrote outside knowledge/, keeping every other line; return one line per file changed."""
    fs = _Files(root)
    settings = _without_hooks(fs.read(SETTINGS))

    fs.remove(SKILL)
    fs.remove(OLD_SKILL)
    if settings is not None:
        fs.write_or_remove(SETTINGS, settings)
    fs.write_or_remove("AGENTS.md", _drop(fs.read("AGENTS.md"), [AGENTS_LINE, OLD_AGENTS_LINE]))
    if not (root / "AGENTS.md").exists():
        # The import points at nothing now.
        fs.write_or_remove("CLAUDE.md", _drop(fs.read("CLAUDE.md"), [IMPORT_LINE]))
    return fs.changes


def _old_decisions(root: Path) -> list[str]:
    folder = root / entries.KNOWLEDGE / entries.FOLDERS["decision"]
    paths = sorted(folder.glob("*.md")) if folder.is_dir() else []
    return [p.relative_to(root).as_posix() for p in paths if OLD_FIELD.search(_front_matter(p.read_bytes().decode("utf-8-sig")))]


def _front_matter(text: str) -> str:
    match = entries.FRONT_MATTER.match(text)
    return match.group(1) if match else ""


def _rename_field(text: str) -> str:
    """Return text with supersedes: renamed replaces: in the front matter only."""
    match = entries.FRONT_MATTER.match(text)
    return text[:match.start(1)] + OLD_FIELD.sub("replaces:", match.group(1)) + text[match.end(1):]


def _append(text: str | None, lines: list[str]) -> str:
    """Return text with each missing line added at the end, keeping its line endings."""
    text = text or ""
    eol = "\r\n" if "\r\n" in text else "\n"
    present = {line.strip() for line in text.splitlines()}
    missing = [line for line in lines if line not in present]
    if not missing:
        return text
    if text and not text.endswith("\n"):
        text += eol
    return text + eol.join(missing) + eol


def _drop(text: str | None, lines: list[str]) -> str | None:
    """Return text without the given lines, keeping its line endings."""
    if text is None:
        return None
    return "".join(line for line in text.splitlines(keepends=True) if line.strip() not in lines)


def _load(text: str | None) -> dict:
    """Return settings.json as a dict, or raise ValueError if it is not JSON or its hooks are misshapen."""
    try:
        data = json.loads(text) if text else {}
    except json.JSONDecodeError as error:
        raise ValueError(f"{SETTINGS} is not valid JSON: {error}") from error
    hooks = data.get("hooks", {}) if isinstance(data, dict) else None
    groups = list(hooks.values()) if isinstance(hooks, dict) else [None]
    if not all(isinstance(g, list) and all(_is_group(x) for x in g) for g in groups):
        raise ValueError(f"{SETTINGS} does not have the shape Claude Code expects: an object whose hooks map events to lists of groups")
    return data


def _is_group(group: object) -> bool:
    return isinstance(group, dict) and isinstance(group.get("hooks", []), list) and all(isinstance(h, dict) for h in group.get("hooks", []))


def _is_synps(handler: dict, args: list[str]) -> bool:
    return handler.get("command") == "synps" and handler.get("args") == args


def _with_hooks(text: str | None) -> str | None:
    """Return settings.json with every SYNPS hook registered once, or None if already there."""
    data = _load(text)
    hooks = data.setdefault("hooks", {})
    added = False
    for event, (matcher, args) in HOOKS.items():
        groups = hooks.setdefault(event, [])
        if any(_is_synps(h, args) for g in groups for h in g.get("hooks", [])):
            continue
        handler = {"type": "command", "command": "synps", "args": args}
        groups.append({"matcher": matcher, "hooks": [handler]} if matcher else {"hooks": [handler]})
        added = True
    return json.dumps(data, indent=2) + "\n" if added else None


def _without_hooks(text: str | None) -> str | None:
    """Return settings.json without SYNPS hooks or what they leave empty, or None if it has none."""
    if text is None:
        return None
    data = _load(text)
    hooks = data.get("hooks", {})
    removed = False
    for event, (_, args) in HOOKS.items():
        if event not in hooks:
            continue
        for group in hooks[event]:
            kept = [h for h in group.get("hooks", []) if not _is_synps(h, args)]
            removed |= len(kept) != len(group.get("hooks", []))
            group["hooks"] = kept
        hooks[event] = [g for g in hooks[event] if g["hooks"]]
        if not hooks[event]:
            del hooks[event]
    if not removed:
        return None
    if not hooks:
        data.pop("hooks", None)
    return json.dumps(data, indent=2) + "\n" if data else ""
