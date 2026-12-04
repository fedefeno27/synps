"""The synps command: hooks run without the CLI library, whose import costs each hook about 160 ms."""

import json
import sys
from collections.abc import Callable

# synps arguments of each hook synps start installs (host.HOOKS) -> handler name in synps.hooks.
HOOKS = {("status", "--hook"): "session_start", ("hook", "prompt"): "prompt", ("hook", "stop"): "stop"}


def main() -> None:
    """Run a hook directly when the arguments name one; otherwise hand over to the CLI."""
    name = HOOKS.get(tuple(sys.argv[1:]))
    if name is None:
        from synps.cli import app

        app()
        return
    from synps import hooks

    run_hook(getattr(hooks, name))


def run_hook(handler: Callable[[dict], str]) -> None:
    """Feed the hook JSON on stdin to handler and print its text; always exit 0."""
    utf8_stdout()
    # Rule 5: a hook never blocks the session, so any error becomes one warning line.
    try:
        text = handler(json.loads(sys.stdin.buffer.read().decode("utf-8-sig")))
    except Exception as error:  # noqa: BLE001
        text = "synps: " + (str(error).strip().splitlines() or [type(error).__name__])[0] + "\n"
    sys.stdout.write(text)


def utf8_stdout() -> None:
    """Write UTF-8 with LF: Windows consoles and hook pipes default to cp1252 and CRLF; Entries are UTF-8 with LF."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", newline="\n")
