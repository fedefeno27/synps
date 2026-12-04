# SYNPS

Project memory for Claude Code: your AI agent remembers what you decided and why, across sessions, using fewer tokens.

Claude Code's built-in memory keeps notes, not the reasons behind your choices. SYNPS records each Decision with its reason as it is made, plus your Glossary Terms and Project Status, and Claude Code recalls only what each task needs instead of rereading whole files. Guide with examples: `docs/tutorial.html`.

Needs Claude Code and git.

## Installation

No tools needed: download this repo, then run its installer. It installs uv (which brings Python) if missing, then SYNPS.

- Windows: right-click `install.ps1` and choose "Run with PowerShell".
- macOS or Linux: in the repo folder, run `sh install.sh`.

With [uv](https://docs.astral.sh/uv/) already installed, in the repo folder:

```
uv tool install .
```

## Run

The first time, in a terminal at the root of a Host Project (this installs the `/syn` Skill):

```
synps start
```

Then commit the files it lists. From then on, type every command in Claude Code as `/syn <command>`, for example `/syn start` after upgrading SYNPS. To browse the Knowledge Base in your browser (read-only, stop with Ctrl+C):

```
/syn viewer
```

```
/syn --help
```

Tests, from this folder: `uv run pytest`.

## License

MIT, see `LICENSE`.
