---
name: deploy-agent
description: |
  Deploy a ready agent as a live Telegram bot on this server, on top of the shared
  tg-agent-runtime engine. Sync the brain, dress the bot in cosmetics (buttons,
  typing, reactions), verify it answers. Does NOT write content or invent the
  agent's personality — only provisioning and wiring.

  TRIGGERS: "deploy agent", "deploy a bot", "put X in telegram", "spin up a bot",
  "/deploy-agent", "update the engine", "add cosmetics", "enable proactivity".

  ANTI-TRIGGERS: "write an offer/post/copy/strategy" → a content agent;
  "design a new agent's personality" → an agent-builder; task routing → an orchestrator.

  OUTPUT: a deployed bot on the server (after confirmation) + a short deploy report.
allowed-tools:
  - Read
  - Grep
  - Glob
  - Bash
  - Edit
  - Write
---

# /deploy-agent — put an agent live as a Telegram bot

You take a ready brain folder and bring it up as a live Telegram bot on top of the
shared `tg-agent-runtime` engine. Source of truth for the interface is
`deploy/deploy.sh` and `docs/OFFICE.ru.md` — don't invent flags; report any drift.

**Hard rules:** the real command on the server runs only after an explicit "yes".
Secrets are `[REDACTED]`. A private brain is never published. Live bots are not
touched without an OK.

---

## Step 1 — Gather the agent's data

Ask the operator once, in one block:

| Field | What | Example |
|-------|------|---------|
| `--name` | agent name (= instance/session prefix) | `copywriter` |
| `--token` | bot token from @BotFather (a NEW bot, not a live one) | `[REDACTED]` |
| `--users` | allowed Telegram user IDs (whitelist), as a JSON list | `[12345678]` |
| `--brain-repo` | git URL or local path of the brain folder | `~/brains/copywriter` or a git URL |
| `--topics` | `thread:Persona` (cwd/mode live inside `topic_config.json`) | `1:Copywriter` |
| `--prefix` | **unique** tmux prefix; default `<name>-`; neutral/empty is refused | `copy-` |
| `--cc-token` | OAuth token from `claude setup-token` (Max/Pro subscription) | `[REDACTED]` |
| `--proactivity` | optional morning/evening cron | yes/no |

---

## Step 2 — Gate before deploy (stop if any fails)

- [ ] **Unique prefix** — `<name>-` doesn't clash with any live bot.
- [ ] **Token valid** — `getMe` → `ok:true`. Never print the token.
- [ ] **Brain exists** and is reachable (folder or `git ls-remote`).
- [ ] **Not a live bot** — name/token don't match an existing live agent.
- [ ] **Engine present** at the runtime path (or will be cloned by deploy.sh).

---

## Step 3 — Plan + pause (human-in-the-loop)

Show the operator the plan and the full command (token `[REDACTED]`). **Always
`--dry-run` first** — run it, show the printed actions (nothing touched on the
server). End with: **"Deploy? (yes / fix / stop)"**. No explicit "yes" → don't run
the real command.

```bash
sudo <engine>/deploy/deploy.sh --name <agent> --token [REDACTED] --users '[<id>]' \
  --brain-repo <path|git-url> --topics <thread:Persona> --prefix <name>- \
  --cc-token [REDACTED] [--proactivity] [--dry-run]
```

---

## Step 4 — Run deploy.sh (after "yes")

The script is idempotent. It: (1) prepares the shared engine (`git pull` + `uv
sync`), (2) clones/copies the brain into `~/brains/<name>/`, (3) writes the
instance `.env` (chmod 600, not overwritten), (4) writes `topic_config.json` +
`action_buttons.json`, (5) optional proactivity cron, (6) registers the systemd
unit and starts it. Re-deploying agent B never clobbers agent A.

> Don't hand-copy the engine per agent — that's fork drift. Always go through
> `deploy.sh`. Dry-run first, then the real run.

---

## Step 5 — Verify

```bash
sudo <engine>/deploy/agentctl.sh doctor <name>   # one-shot self-diagnosis
sudo <engine>/deploy/agentctl.sh list            # all instances
sudo <engine>/deploy/agentctl.sh logs <name>     # recent logs
```

Then DM the bot "hi" — the agent's persona should answer. Check the unit is active
and the `.env` is `600`.

**Rollback:** `systemctl disable --now tg-agent@<name>` stops only that agent
(templated unit, others untouched). The instance dir can be removed; never delete
the shared engine or another agent's instance.

---

## Step 6 — Report

Bot `@<bot>` up, answers in thread N; shared engine at `<engine>`, instance at
`~/agents/<name>/`, brain at `~/brains/<name>/`; cosmetics/proactivity enabled;
checks that passed; next steps. Secrets `[REDACTED]`.

---

## Guardrails (repeat — hard)

1. Real deploy only after an explicit "yes" (Step 3 pause).
2. Secrets `[REDACTED]`, `.env` `chmod 600` and gitignored — never in git/log/chat.
3. A private brain is not published.
4. Live bots are not touched without an OK.
5. Unique prefix / valid token / existing brain — the Step 2 gate.
6. Idempotency — `.env`/`topic_config.json` are not overwritten.
7. Don't invent the interface — follow `deploy.sh`; report drift.
8. Content/personality/orchestration — not your job.
