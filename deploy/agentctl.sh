#!/usr/bin/env bash
# deploy/agentctl.sh — read-only operations over deployed tg-agent instances.
#
# A companion to deploy.sh (which PROVISIONS). agentctl only OBSERVES — it never
# starts, stops, or mutates a bot, so it is safe to run against live agents.
#
# Usage:
#   agentctl.sh list                 # every instance dir + its systemd/tmux state
#   agentctl.sh status <name>        # one agent: systemd, tmux sessions, .env sanity
#   agentctl.sh logs   <name> [N]    # last N journal lines for tg-agent@<name>
#   agentctl.sh health <name>        # one-line OK/DEGRADED verdict (scriptable exit code)
#   agentctl.sh doctor <name>        # full self-diagnosis + actionable hints (for students)
#
# Env overrides (match deploy.sh): TG_AGENTS_BASE, TG_RUN_USER, TG_RUNTIME.
set -euo pipefail

# Host autodetect — MUST match deploy.sh, otherwise a student who deployed under
# their own user would see "(no instances)" because the old hardcoded
# /home/cosmos/agents doesn't exist on their box.
if [ -n "${TG_RUN_USER:-}" ]; then
  RUN_USER="$TG_RUN_USER"
elif id cosmos >/dev/null 2>&1; then
  RUN_USER="cosmos"
elif [ -n "${SUDO_USER:-}" ] && [ "$SUDO_USER" != "root" ]; then
  RUN_USER="$SUDO_USER"
else
  RUN_USER="$(id -un)"
fi
RUN_HOME=""
if command -v getent >/dev/null 2>&1; then
  RUN_HOME="$(getent passwd "$RUN_USER" 2>/dev/null | cut -d: -f6)"
fi
RUN_HOME="${RUN_HOME:-/home/$RUN_USER}"

AGENTS_BASE="${TG_AGENTS_BASE:-$RUN_HOME/agents}"
RUNTIME="${TG_RUNTIME:-/opt/tg-agent-runtime}"

_unit() { printf 'tg-agent@%s' "$1"; }

# Runtime health marker written by the bot (agent_health.py) when it detects a
# non-transient fault (401 / login modal). Lives in the instance's
# tmux_sessions_dir. Echoes "ok" or "unhealthy:<reason>". Best-effort: a
# missing file / missing jq is treated as "ok" (the bot only writes on fault).
_health_marker() {
  local name="$1" envf="$AGENTS_BASE/$1/.env" sdir=""
  [ -f "$envf" ] && sdir="$(grep -E '^TMUX_SESSIONS_DIR=' "$envf" | head -1 | cut -d= -f2- | tr -d '"'"'"'' || true)"
  [ -n "$sdir" ] || sdir="tmux_sessions"
  case "$sdir" in /*) : ;; *) sdir="$AGENTS_BASE/$name/$sdir" ;; esac
  local f="$sdir/health.json"
  [ -f "$f" ] || { echo "ok"; return 0; }
  if command -v jq >/dev/null 2>&1; then
    local status reason
    status="$(jq -r '.status // "ok"' "$f" 2>/dev/null || echo ok)"
    reason="$(jq -r '.reason // ""' "$f" 2>/dev/null || echo "")"
    [ "$status" = "unhealthy" ] && echo "unhealthy:${reason:-unknown}" || echo "ok"
  else
    # No jq: stay robust to compact OR pretty-printed JSON (status and value may
    # land on separate lines). Fail toward DEGRADED — a missed "unhealthy" would
    # let a 401'd bot read as OK to any monitor shelling out to `agentctl health`.
    if grep -q '"status"' "$f" && grep -q '"unhealthy"' "$f"; then
      echo "unhealthy:marker"
    else
      echo "ok"
    fi
  fi
}

# systemd ActiveState for a unit, or "absent" if not installed.
_svc_state() {
  local u; u="$(_unit "$1")"
  if systemctl list-unit-files 'tg-agent@*' >/dev/null 2>&1 && \
     systemctl cat "$u" >/dev/null 2>&1; then
    systemctl is-active "$u" 2>/dev/null || true
  else
    echo "absent"
  fi
}

# Count live tmux sessions whose name starts with the agent's prefix (from .env).
_tmux_sessions() {
  local name="$1" envf="$AGENTS_BASE/$1/.env" prefix=""
  [ -f "$envf" ] && prefix="$(grep -E '^TMUX_SESSION_PREFIX=' "$envf" | head -1 | cut -d= -f2- | tr -d '"'"'"'' || true)"
  [ -n "$prefix" ] || prefix="${name}-"
  sudo -u "$RUN_USER" tmux list-sessions -F '#{session_name}' 2>/dev/null \
    | grep -cF "$prefix" || true
}

cmd_list() {
  printf '%-20s %-10s %-8s %s\n' "AGENT" "SYSTEMD" "TMUX" "INSTANCE"
  if [ ! -d "$AGENTS_BASE" ]; then echo "(no instances at $AGENTS_BASE)"; return 0; fi
  local d name svc sess
  for d in "$AGENTS_BASE"/*/; do
    [ -d "$d" ] || continue
    name="$(basename "$d")"
    svc="$(_svc_state "$name")"
    sess="$(_tmux_sessions "$name")"
    printf '%-20s %-10s %-8s %s\n' "$name" "$svc" "$sess" "$d"
  done
}

cmd_status() {
  local name="${1:?usage: agentctl.sh status <name>}"
  local inst="$AGENTS_BASE/$name"
  echo "agent:    $name"
  echo "instance: $inst $( [ -d "$inst" ] && echo '(present)' || echo '(MISSING)')"
  echo "systemd:  $(_svc_state "$name")"
  echo "tmux:     $(_tmux_sessions "$name") live session(s)"
  if [ -f "$inst/.env" ]; then
    local perms; perms="$(stat -c '%a' "$inst/.env" 2>/dev/null || echo '?')"
    echo ".env:     present (perms $perms)$( [ "$perms" = "600" ] || echo '  ⚠ expected 600')"
  else
    echo ".env:     MISSING ⚠"
  fi
  [ -f "$inst/topic_config.json" ] && echo "topics:   present" || echo "topics:   MISSING ⚠"
  echo "auth:     $(_health_marker "$name")"
}

cmd_logs() {
  local name="${1:?usage: agentctl.sh logs <name> [N]}" n="${2:-50}"
  journalctl -u "$(_unit "$name")" -n "$n" --no-pager 2>/dev/null \
    || echo "no journal for $(_unit "$name")"
}

# Scriptable health: exit 0 = OK, 1 = DEGRADED. OK if systemd active OR a live
# tmux session exists, AND .env present.
cmd_health() {
  local name="${1:?usage: agentctl.sh health <name>}"
  local inst="$AGENTS_BASE/$name" svc sess ok=0 auth
  svc="$(_svc_state "$name")"; sess="$(_tmux_sessions "$name")"; auth="$(_health_marker "$name")"
  if [ -f "$inst/.env" ] && { [ "$svc" = "active" ] || [ "${sess:-0}" -gt 0 ]; }; then ok=1; fi
  # A live process that can't authenticate is still DEGRADED: the runtime
  # marker overrides the green light so a 401'd bot doesn't read as healthy.
  if [ "$auth" != "ok" ]; then ok=0; fi
  if [ "$ok" = 1 ]; then echo "$name: OK (systemd=$svc tmux=$sess auth=$auth)"; exit 0
  else echo "$name: DEGRADED (systemd=$svc tmux=$sess env=$( [ -f "$inst/.env" ] && echo yes || echo NO) auth=$auth)"; exit 1; fi
}

# Human-facing self-diagnosis for ONE agent: every check, an actionable hint per
# failure, recent logs, a final verdict. For a student whose bot is silent and
# who doesn't know whether to run status / health / logs.
cmd_doctor() {
  local name="${1:?usage: agentctl.sh doctor <name>}"
  local inst="$AGENTS_BASE/$name" issues=0
  echo "==> doctor: $name  (run-user=$RUN_USER, base=$AGENTS_BASE)"

  if [ ! -d "$inst" ]; then
    echo "  ✗ instance dir missing ($inst)"
    echo "      → not deployed here. Run deploy.sh --name $name ... (check TG_RUN_USER if you used a custom user)"
    echo "==> verdict: NOT DEPLOYED"; exit 1
  fi
  echo "  ✓ instance dir: $inst"

  if [ -f "$inst/.env" ]; then
    local perms; perms="$(stat -c '%a' "$inst/.env" 2>/dev/null || echo '?')"
    if [ "$perms" = "600" ]; then echo "  ✓ .env present (perms 600)"
    else echo "  ! .env perms $perms (expected 600)  → chmod 600 '$inst/.env'"; issues=$((issues+1)); fi
    if grep -q '^CLAUDE_CODE_OAUTH_TOKEN=' "$inst/.env"; then
      echo "  ✓ cc-token present in .env"
    else
      echo "  ! no CLAUDE_CODE_OAUTH_TOKEN in .env — will 401 when ambient auth lapses"
      echo "      → run 'claude setup-token', then redeploy with --cc-token <TOKEN>"
      issues=$((issues+1))
    fi
  else
    echo "  ✗ .env MISSING  → redeploy with deploy.sh"; issues=$((issues+1))
  fi

  local svc; svc="$(_svc_state "$name")"
  case "$svc" in
    active) echo "  ✓ systemd: active" ;;
    absent) echo "  ✗ systemd unit absent  → deploy.sh registers + enables it (needs sudo/root)"; issues=$((issues+1)) ;;
    *)      echo "  ! systemd: $svc  → sudo systemctl status tg-agent@$name (see logs below)"; issues=$((issues+1)) ;;
  esac

  local sess; sess="$(_tmux_sessions "$name")"
  if [ "${sess:-0}" -gt 0 ]; then echo "  ✓ tmux: $sess live session(s)"
  else echo "  · tmux: no live session yet (normal until the first message)"; fi

  local auth; auth="$(_health_marker "$name")"
  if [ "$auth" = "ok" ]; then echo "  ✓ auth: ok"
  else
    echo "  ✗ auth: $auth  → token expired: 'claude setup-token' + redeploy with --cc-token"
    issues=$((issues+1))
  fi

  echo "  --- recent logs (last 8 lines) ---"
  cmd_logs "$name" 8 | sed 's/^/      /'

  if [ "$issues" -eq 0 ]; then echo "==> verdict: HEALTHY"; exit 0
  else echo "==> verdict: $issues issue(s) — follow the → hints above"; exit 1; fi
}

case "${1:-}" in
  list)   shift; cmd_list "$@" ;;
  status) shift; cmd_status "$@" ;;
  logs)   shift; cmd_logs "$@" ;;
  health) shift; cmd_health "$@" ;;
  doctor) shift; cmd_doctor "$@" ;;
  -h|--help|"") sed -n '2,19p' "$0" ;;
  *) echo "unknown command: $1 (try --help)" >&2; exit 1 ;;
esac
