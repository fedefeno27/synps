# Security policy

## Reporting a vulnerability

Report security problems privately: on this repository's **Security** tab, choose **Report a vulnerability**. Please do not open a public issue.

Include what you found, how to reproduce it, and what an attacker could do with it. You will get a reply within 14 days.

## Supported versions

Only the latest release receives security fixes.

## Scope

SYNPS runs on your machine. These are in scope:

- The Viewer's local web server (`synps viewer`): it must serve only to this machine and refuse requests from other websites.
- The Claude Code hooks: they read your prompts and run on every message.
- Secrets reaching the Knowledge Base: SYNPS rejects Entries that contain common secret patterns.
- The installers, `install.ps1` and `install.sh`.
