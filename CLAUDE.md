# НейроШтаб — agent instructions

НейроШтаб is a reusable Telegram bot runtime that bridges chat to Claude Code
and Codex. This repository is the bot runtime, not a personal assistant repo.

Before editing, inspect the relevant files and keep changes scoped. Do not copy
private prompts, private project knowledge, local runtime configs, secrets, or
machine-specific deployment files into this repository.

**Auth invariant (do not break).** This engine authenticates Claude Code via a
Pro/Max **subscription** token only — `CLAUDE_CODE_OAUTH_TOKEN` from
`claude setup-token`. Never add, document, suggest, or wire up Anthropic
API-key (`ANTHROPIC_API_KEY`, pay-per-token) authentication anywhere — code,
docs, env templates, deploy scripts, or onboarding. API-key auth is
intentionally unsupported; a stray key must be ignored, never forwarded.

Use the public project knowledge skill when you need architecture or release
context:

- `.claude/skills/project-knowledge/SKILL.md`

Use `.claude/skills/bot-setup/SKILL.md` for installation, systemd autostart,
language, commands, and operator troubleshooting. Use
`.claude/skills/topic-setup/SKILL.md` for Telegram forum topic wiring.

Run the standard checks before final handoff:

```bash
uv run ruff check .
uv run ruff format --check .
uv run mypy src/ mcp-servers/bot/server.py
uv run pytest
```
