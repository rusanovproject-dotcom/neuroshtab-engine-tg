#!/usr/bin/env bash
# proactivity/evening.sh — cron entrypoint for the evening reflection nudge.
#
# Usage (from crontab):  evening.sh <instance-dir>
#   e.g.  0 23 * * *  /opt/tg-agent-runtime/proactivity/evening.sh /home/cosmos/agents/coach
#
# Same contract as morning.sh: quiet-hours + daily-budget guarded, injects a
# TEXT trigger (no slash), Bot-API fallback if no live session.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
. "$HERE/lib.sh"

INST="${1:?usage: evening.sh <instance-dir>}"
load_agent_env "$INST"

[ "${PROACTIVITY_ENABLED:-false}" = "true" ] || exit 0
in_quiet_hours && exit 0
nudge_budget_ok || exit 0

TRIGGER="${PROACTIVITY_EVENING_TRIGGER:-вечерний чек, давай подведём итоги дня}"

if mux_inject "$TRIGGER" 2>/dev/null; then
  tg_typing
  nudge_count_bump
else
  tg_send "${PROACTIVITY_EVENING_PING:-как прошёл день? готов послушать когда будешь 🌙}" && nudge_count_bump
fi
