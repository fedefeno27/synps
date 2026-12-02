"""Command-line entry point for SYNPS."""

import json
import shutil
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from enum import Enum
from pathlib import Path
from typing import Annotated

import typer

from synps import entries, git, hooks, index, record

# brief, host, review and view are imported by the commands that use them: every hook starts a new
# process, and their imports (http.server, importlib.metadata) would cost each prompt about 40 ms.

app = typer.Typer(
    help="Query and record the Host Project's Knowledge Base in small slices.",
    no_args_is_help=True,
)


@app.callback()
def main() -> None:
    """Query and record the Host Project's Knowledge Base in small slices."""
    # Windows consoles and hook pipes default to cp1252 and CRLF; Entries are UTF-8 with LF.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", newline="\n")


def _root() -> Path:
    root = entries.find_root(Path.cwd())
    if root is None:
        typer.echo("no knowledge/ folder found here or above; run synps start")
        raise typer.Exit(1)
    return root


@contextmanager
def _rejecting() -> Iterator[None]:
    """Turn a refused command into its reasons, one per line, and exit 1."""
    try:
        yield
    except record.Rejected as rejected:
        typer.echo("\n".join(rejected.args))
        raise typer.Exit(1)
    except (ValueError, git.GitError) as error:  # a bad SYNPS_* limit, an invalid Project Status, git failing
        typer.echo(f"rejected: {error}")
        raise typer.Exit(1)


Kind = Enum("Kind", {type_: type_ for type_ in entries.FOLDERS}, type=str)


@app.command()
def search(
    words: Annotated[list[str], typer.Argument(help="Words to look for; any word may match; a phrase in double quotes must match exactly.")],
    kind: Annotated[Kind | None, typer.Option("--type", help="Only this Entry type.")] = None,
    tag: Annotated[str | None, typer.Option(help="Only Entries with this tag.")] = None,
    history: Annotated[bool, typer.Option(help="Include Replaced Decisions.")] = False,
    limit: Annotated[int, typer.Option(help="Maximum number of hits.")] = 10,
) -> None:
    """Print one line per matching Entry: id | title | snippet."""
    root = _root()
    query = " ".join(words)
    with index.session(root) as kb:
        hits, closest = kb.search_or_closest(query, kind.value if kind else None, tag, history, limit, log=True)
    if hits and closest:
        typer.echo(f"no matches for {query}; closest indexed word: {', '.join(c + '*' for c in closest)}")
    for hit in hits:
        line = f"{hit.id} | {hit.title} | {hit.snippet}"
        typer.echo(f"{line} [replaced by {hit.replaced_by}]" if hit.replaced_by else line)
    if not hits:
        typer.echo("no matches")


@app.command()
def show(id_: Annotated[str, typer.Argument(metavar="ID", help="Entry id.")]) -> None:
    """Print one full Entry, plus the Decision that replaced it if any."""
    root = _root()
    with index.session(root) as kb:
        found, entry = kb.find(id_), kb.entry(id_)
    if entry is None:
        typer.echo(f"unknown id: {id_}")
        raise typer.Exit(1)
    text = entries.read_text(entry.path)
    typer.echo(text, nl=not text.endswith("\n"))
    if found.replaced_by:
        typer.echo(f"replaced_by: {found.replaced_by}")


@app.command()
def viewer(
    port: Annotated[int, typer.Option(help="Port; 0 lets the OS choose.")] = 0,
    no_open: Annotated[bool, typer.Option("--no-open", help="Do not open the browser.")] = False,
) -> None:
    """Start the Viewer, a read-only page over the Knowledge Base."""
    from synps import view

    view.serve(_root(), port, not no_open)


@app.command()
def add(
    title: Annotated[str, typer.Argument(help="One-line title of the Entry.")],
    kind: Annotated[Kind, typer.Option("--type", help="decision or term.")] = Kind.decision,
    slug: Annotated[str | None, typer.Option(help="1-3 lowercase words for the id; default from the title.")] = None,
    tag: Annotated[list[str] | None, typer.Option(help="Tag; repeat for more.")] = None,
    alias: Annotated[list[str] | None, typer.Option(
        help="Other word or likely question that should find this Entry; repeat for more.")] = None,
    evidence: Annotated[list[str] | None, typer.Option(help="File path, commit or Jira key; repeat for more.")] = None,
    body: Annotated[str, typer.Option(help="Context, choice, alternatives, why. '-' reads stdin.")] = "",
    replaces: Annotated[str | None, typer.Option(help="Decision id this one replaces; ask the user first.")] = None,
) -> None:
    """Validate, write and git-commit one new Entry."""
    if kind is Kind.status:
        typer.echo("use synps status set to change Project Status")
        raise typer.Exit(1)
    if body == "-":
        body = sys.stdin.buffer.read().decode("utf-8-sig")
    with _rejecting():
        id_ = record.add(_root(), kind.value, title, slug=slug, tags=tag or [], evidence=evidence or [],
                         body=body, replaces=replaces, aliases=alias or [])
    typer.echo(f"added {id_}")


@app.command()
def alias(
    id_: Annotated[str, typer.Argument(metavar="ID", help="Decision or Glossary Term to add aliases to.")],
    aliases: Annotated[list[str], typer.Argument(metavar="ALIAS...", help="Other word or likely question that should find it.")],
) -> None:
    """Add aliases to an existing Entry and git-commit it alone."""
    with _rejecting():
        count = record.add_aliases(_root(), id_, aliases)
    typer.echo(f"added {count} alias{'es' if count > 1 else ''} to {id_}")


status_app = typer.Typer(help="Read or replace Project Status.")
app.add_typer(status_app, name="status")


@status_app.callback(invoke_without_command=True)
def status(
    ctx: typer.Context,
    hook: Annotated[bool, typer.Option(help="Read SessionStart JSON on stdin; also count active Decisions.")] = False,
) -> None:
    """Print Project Status."""
    if ctx.invoked_subcommand:
        return
    if not hook:
        with _rejecting():
            typer.echo(hooks.status_text(_root()))
        return
    _run_hook(hooks.session_start)


def _run_hook(handler: Callable[[dict], str]) -> None:
    """Feed the hook JSON on stdin to handler and print its text; always exit 0."""
    # Rule 5: a hook never blocks the session, so any error becomes one warning line.
    try:
        text = handler(json.loads(sys.stdin.buffer.read().decode("utf-8-sig")))
    except Exception as error:  # noqa: BLE001
        text = "synps: " + (str(error).strip().splitlines() or [type(error).__name__])[0] + "\n"
    typer.echo(text, nl=False)


@app.command("brief")
def brief_(task: Annotated[list[str], typer.Argument(help="Words describing the task.")]) -> None:
    """Print a size-capped Brief for one task: Project Status, top Decisions, their Glossary Terms."""
    from synps import brief

    root = _root()
    with _rejecting(), index.session(root) as kb:
        text = brief.build(root, kb, " ".join(task))
    typer.echo(text, nl=False)


@status_app.command("set")
def status_set(
    body: Annotated[str, typer.Option(help="Goal, done, next, blockers. '-' reads stdin.")],
) -> None:
    """Validate, write and git-commit a new Project Status."""
    if body == "-":
        body = sys.stdin.buffer.read().decode("utf-8-sig")
    with _rejecting():
        record.set_status(_root(), body)
    typer.echo("updated Project Status")


hook_app = typer.Typer(help="Claude Code hooks: read the hook JSON on stdin, always exit 0.")
app.add_typer(hook_app, name="hook")


@hook_app.command("prompt")
def hook_prompt() -> None:
    """UserPromptSubmit: print the top 3 Entries matching the user's message, one line each."""
    _run_hook(hooks.prompt)


@hook_app.command("stop")
def hook_stop() -> None:
    """Stop: remind the agent to record Decisions and update Project Status if the task changed files."""
    _run_hook(hooks.stop)


@app.command("review")
def review_() -> None:
    """List Entries recorded since the last review, then mark them reviewed."""
    from synps import review

    with _rejecting():
        lines = review.review(_root())
    typer.echo("\n".join(lines) if lines else "no new Entries since the last review")


@app.command()
def start() -> None:
    """Set up this folder as a Host Project: Knowledge Base, Skill, hooks, AGENTS.md line. Safe to rerun."""
    from synps import host

    _report(host.start, "already set up")
    if shutil.which("synps") is None:
        typer.echo("warning: synps is not on PATH, so the hooks will fail; install it with uv tool install")


@app.command()
def end() -> None:
    """Remove the Skill, hooks and AGENTS.md line from this folder; knowledge/ stays. Safe to rerun."""
    from synps import host

    _report(host.end, "nothing to remove")


def _report(change: Callable[[Path], list[str]], unchanged: str) -> None:
    with _rejecting():
        changes = change(Path.cwd())
    typer.echo("\n".join(changes) if changes else unchanged)


@app.command()
def check() -> None:
    """Validate every Entry; exit 1 if any problem is found."""
    root = _root()
    with index.session(root) as session:
        kb = session.snapshot()
    problems = kb.problems()
    for problem in problems:
        typer.echo(f"{problem.path.relative_to(root).as_posix()}: {problem.reason}")
    if problems:
        raise typer.Exit(1)
    typer.echo(f"ok: {len(kb.valid)} entries")
