#!/usr/bin/env bash
# proactivity/lib.sh — shared, agent-agnostic helpers for the proactivity layer.
#
# Sourced by morning.sh / evening.sh (and any future cron entrypoint). Provides:
#   - load_agent_env <instance-dir>   : load .env of an agent instance
#   - tg_send <text>                  : send HTML message via Bot API
#   - tg_typing                       : show "typing…" indicator
#   - tmux_inject <text>              : type TEXT (not slash) into agent's tmux session
#   - in_quiet_hours                  : true if now is within QUIET_HOURS (no proactivity)
#   - nudge_budget_ok                 : true if today's nudge count < PROACTIVITY_MAX_PER_DAY
#   - nudge_count_bump                : increment today's nudge counter
#   - loop_guard <peer> <depth>       : loop-breaker for bot-to-bot (dedup + depth cap)
#
# Config comes from the agent's .env (NEVER hardcoded). Nothing here is
# agent-specific. Secrets are never echoed.
set -euo pipefail

# ---- config defaults (overridable via .env) --------------------------------
: "${PROACTIVITY_TZ:=Asia/Novosibirsk}"
: "${PROACTIVITY_MAX_PER_DAY:=3}"
: "${PROACTIVITY_QUIET_START:=23}"   # hour [0-23] quiet window start (inclusive)
: "${PROACTIVITY_QUIET_END:=8}"      # hour [0-23] quiet window end (exclusive)
: "${PROACTIVITY_STATE_DIR:=}"       # where counters/dedup live; set by load_agent_env
: "${LOOP_MAX_DEPTH:=3}"             # bot-to-bot: max chained auto-replies
: "${LOOP_DEDUP_WINDOW_SEC:=300}"    # bot-to-bot: ignore identical msg within window

# ---- env loading -----------------------------------------------------------
load_agent_env() {
  # $1 = instance dir holding .env (e.g. /home/cosmos/agents/<name>)
  local inst="${1:?instance dir required}"
  local envf="$inst/.env"
  [ -f "$envf" ] || { echo "lib.sh: no .env at $envf" >&2; return 1; }
  set -a
  # shellcheck disable=SC1090
  . "$envf"
  set +a
  : "${PROACTIVITY_STATE_DIR:=$inst/proactivity-state}"
  mkdir -p "$PROACTIVITY_STATE_DIR"
}

# ---- resolve chat id --------------------------------------------------------
_chat_id() {
  # PROACTIVITY_CHAT_ID > NOTIFICATION_CHAT_ID > first of ALLOWED_USER_IDS
  if [ -n "${PROACTIVITY_CHAT_ID:-}" ]; then printf '%s' "$PROACTIVITY_CHAT_ID"; return 0; fi
  if [ -n "${NOTIFICATION_CHAT_ID:-}" ]; then printf '%s' "$NOTIFICATION_CHAT_ID"; return 0; fi
  if [ -n "${ALLOWED_USER_IDS:-}" ]; then
    printf '%s' "$ALLOWED_USER_IDS" | python3 -c 'import sys,re; s=sys.stdin.read(); m=re.findall(r"-?\d+",s); print(m[0] if m else "")'
    return 0
  fi
  return 1
}

# ---- Telegram Bot API -------------------------------------------------------
tg_send() {
  # $1 = HTML text. parse_mode=HTML (more robust than markdown).
  local text="${1:?text required}"
  local tok="${TELEGRAM_BOT_TOKEN:?TELEGRAM_BOT_TOKEN missing}"
  local chat; chat="$(_chat_id)" || { echo "lib.sh: no chat id" >&2; return 1; }
  local thread_arg=()
  [ -n "${PROACTIVITY_THREAD_ID:-}" ] && thread_arg=(--data-urlencode "message_thread_id=${PROACTIVITY_THREAD_ID}")
  curl -s -m 20 "https://api.telegram.org/bot${tok}/sendMessage" \
    --data-urlencode "chat_id=${chat}" \
    --data-urlencode "text=${text}" \
    --data-urlencode "parse_mode=HTML" \
    "${thread_arg[@]}" >/dev/null
}

tg_typing() {
  local tok="${TELEGRAM_BOT_TOKEN:?TELEGRAM_BOT_TOKEN missing}"
  local chat; chat="$(_chat_id)" || return 1
  curl -s -m 10 "https://api.telegram.org/bot${tok}/sendChatAction" \
    --data-urlencode "chat_id=${chat}" \
    --data-urlencode "action=typing" >/dev/null || true
}

# ---- inject TEXT into the agent's tmux session (NOT a slash) -----------------
mux_inject() {
  # $1 = text to type into the live CC session. Mirrors the engine's
  # send-keys path: literal text + Enter. Used so cron can hand a textual
  # trigger to the agent without going through a /slash (which breaks the TUI).
  local text="${1:?text required}"
  local prefix="${TMUX_SESSION_PREFIX:?TMUX_SESSION_PREFIX missing}"
  # Find the agent's live session(s) by prefix; inject into the most recent.
  local sess
  sess="$(tmux list-sessions -F '#{session_name}' 2>/dev/null | grep -F "$prefix" | head -1 || true)"
  if [ -z "$sess" ]; then
    echo "mux_inject: no live tmux session with prefix '$prefix'" >&2
    return 1
  fi
  tmux send-keys -t "$sess" -l -- "$text"
  tmux send-keys -t "$sess" Enter
}

# ---- quiet hours / daily budget --------------------------------------------
_now_hour() { TZ="$PROACTIVITY_TZ" date +%H | sed 's/^0//'; }
_today()    { TZ="$PROACTIVITY_TZ" date +%Y-%m-%d; }

in_quiet_hours() {
  local h; h="$(_now_hour)"; : "${h:=0}"
  local s="$PROACTIVITY_QUIET_START" e="$PROACTIVITY_QUIET_END"
  if [ "$s" -le "$e" ]; then
    [ "$h" -ge "$s" ] && [ "$h" -lt "$e" ]
  else
    # window wraps midnight (e.g. 23..8)
    [ "$h" -ge "$s" ] || [ "$h" -lt "$e" ]
  fi
}

_counter_file() { printf '%s/nudges-%s.count' "$PROACTIVITY_STATE_DIR" "$(_today)"; }

nudge_budget_ok() {
  local f; f="$(_counter_file)"
  local n=0; [ -f "$f" ] && n="$(cat "$f" 2>/dev/null || echo 0)"
  [ "${n:-0}" -lt "$PROACTIVITY_MAX_PER_DAY" ]
}

nudge_count_bump() {
  local f; f="$(_counter_file)"
  local n=0; [ -f "$f" ] && n="$(cat "$f" 2>/dev/null || echo 0)"
  echo $(( n + 1 )) > "$f"
  # opportunistic cleanup of yesterday's counters
  find "$PROACTIVITY_STATE_DIR" -name 'nudges-*.count' -mtime +2 -delete 2>/dev/null || true
}

# ---- loop-breaker (future bot-to-bot) --------------------------------------
loop_guard() {
  # $1 = peer id (who we're about to reply to), $2 = incoming chain depth.
  # Returns 0 (proceed) only if depth < LOOP_MAX_DEPTH AND this exact
  # (peer,payload) wasn't seen within LOOP_DEDUP_WINDOW_SEC. $3 = payload hash key.
  local peer="${1:?peer required}" depth="${2:-0}" key="${3:-}"
  if [ "$depth" -ge "$LOOP_MAX_DEPTH" ]; then
    echo "loop_guard: depth $depth >= $LOOP_MAX_DEPTH, breaking" >&2
    return 1
  fi
  [ -z "$key" ] && return 0
  local seen="$PROACTIVITY_STATE_DIR/loop-${peer}-${key}.seen"
  local now; now="$(date +%s)"
  if [ -f "$seen" ]; then
    local last; last="$(cat "$seen" 2>/dev/null || echo 0)"
    if [ $(( now - last )) -lt "$LOOP_DEDUP_WINDOW_SEC" ]; then
      echo "loop_guard: duplicate within ${LOOP_DEDUP_WINDOW_SEC}s, breaking" >&2
      return 1
    fi
  fi
  echo "$now" > "$seen"
  find "$PROACTIVITY_STATE_DIR" -name 'loop-*.seen' -mmin +60 -delete 2>/dev/null || true
  return 0
}
