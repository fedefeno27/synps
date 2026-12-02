---
name: syn
argument-hint: "[start | end | show | <synps command>]"
description: Recall and record the Host Project's Knowledge Base (Decisions, Glossary Terms, Project Status) with the synps CLI. Use before a design choice, when a hook line names an Entry, when briefing a sub-agent, and after a task that changed files.
---

# SYNPS

`knowledge/` is the source of truth for what was decided and where the project stands. Read it in slices through `synps`; `synps <command> --help` lists every option.

## /syn

The user types `/syn <command> [arguments]` to run any SYNPS command: run `synps <command> [arguments]` from the project root and report its output. With no command, run `synps status`.

- `/syn start`: `synps start` sets up this folder as a Host Project; rerun after upgrading SYNPS, it refreshes this Skill and the hooks. It never commits.
- `/syn end`: `synps end` removes this Skill, the hooks and the AGENTS.md line; `knowledge/` stays, so `/syn start` brings everything back. It never commits.
- `/syn viewer`: `synps viewer` starts the Viewer, a read-only page over the Knowledge Base; it runs until the user stops it, so start it in the background.

## Recall

- Lines shaped `id | title` injected with the user's message are the top matches for it. Run `synps show <id>` for those that bear on the task.
- Before a design choice: `synps search <words>`, narrowed with `--type decision|term` or `--tag <tag>`. Follow active Decisions.
- For exact words, quote them inside the argument: `synps search '"source of truth"'`.
- To learn why something changed: `synps search <words> --history` includes Replaced Decisions, which are history only.
- `synps show <id>` prints one full Entry; `synps status` prints Project Status.

## Briefing a sub-agent

Run `synps brief <task words>` and hand its output to the sub-agent as its whole context, in place of a hand-written one.

## Recording

Decisions record themselves: when a turn changed files, the Stop hook has a separate model read the turn in the background and commit its Decisions. A later user message starts with `synps: recorded <ids>`. Do not record those Decisions yourself. Without asking the user, record:

- Each new domain word: `synps add "<Term>" --type term --alias "<other word>" --body "<definition>"`.
- Aliases let search find an Entry whose own words differ from the user's. Give 8-15 `--alias` values not already in the Entry: synonyms, plain everyday wording, other spellings (licence, color), and 2-3 short questions it answers ("can the agent save without asking?").
- When a search missed an Entry or ranked it low and you then found it, teach search the words that failed: `synps alias <id> "<the words searched>"`. Aliases are the only field added after recording; they never change what an Entry says.
- Project Status, when it moved: `synps status set --body -` with goal, done, next and blockers on stdin, at most 20 lines. It replaces the previous one whole.

Every write is validated and committed alone. On `rejected:` fix the stated reason and rerun. Create and change Entries only through these commands.

## Reversal

Replacing an active Decision changes what is true, so ask the user first. Once approved: `synps add "<title>" --replaces <old id> --evidence <path|commit|JIRA-KEY> --tag <tag> --alias "<other word>" --body "<context, choice, alternatives, why>"`. Evidence is required and must exist, so commit code before citing its commit.

## Maintenance

- `synps check` validates every Entry; run it when a command reports an invalid Entry.
- `synps review` is for the user: it lists Entries recorded since their last review.
