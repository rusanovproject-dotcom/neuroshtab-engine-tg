#!/usr/bin/env bash
# proactivity/morning.sh — cron entrypoint for the morning proactive nudge.
#
# Usage (from crontab):  morning.sh <instance-dir>
#   e.g.  0 9 * * *  /opt/tg-agent-runtime/proactivity/morning.sh /home/cosmos/agents/coach
#
# Behaviour: load agent .env -> respect quiet hours + daily budget ->
# inject a TEXT trigger into the agent's live tmux session (so the agent
# itself composes the morning message in its own voice), AND/OR send a
# fallback ping via Bot API if no live session exists. Never sends a slash.
# "Nothing to say -> say nothing": if PROACTIVITY_ENABLED!=true, exit quietly.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
. "$HERE/lib.sh"

INST="${1:?usage: morning.sh <instance-dir>}"
load_agent_env "$INST"

[ "${PROACTIVITY_ENABLED:-false}" = "true" ] || exit 0
in_quiet_hours && exit 0
nudge_budget_ok || exit 0

# The textual trigger the agent's router/skills recognise (configurable).
TRIGGER="${PROACTIVITY_MORNING_TRIGGER:-доброе утро, давай утреннее шоу}"

if mux_inject "$TRIGGER" 2>/dev/null; then
  tg_typing
  nudge_count_bump
else
  # No live session — soft ping via Bot API so the user can open the chat.
  tg_send "${PROACTIVITY_MORNING_PING:-доброе утро ☀️ готов разобрать день — напиши когда будешь}" && nudge_count_bump
fi
