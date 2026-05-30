#!/usr/bin/env bash
# deploy/deploy.sh — provision one Telegram agent on this host from the shared
# tg-agent-runtime engine. ONE idempotent script: re-running syncs, never breaks.
#
# It does NOT copy the engine per agent — every agent runs the same code via
# `uv run --project <runtime>`. Per-agent config (.env + topic_config.json +
# action_buttons.json + brain) lives in a separate instance dir.
#
# Usage:
#   deploy.sh --name <agent> --token <BOT_TOKEN> --users <id,id> \
#             --brain-repo <git-url|local-path> --topics <thread:persona,...> \
#             [--prefix <p->] [--proactivity] [--tz <TZ>] [--cc-token <OAUTH_TOKEN>] \
#             [--create-user] [--lang en|ru] [--brand "<name>"] [--dry-run] \
#             [--skip-preflight]
#
# AUTH IS SUBSCRIPTION-ONLY. This engine runs Claude Code on a Pro/Max
#   subscription token (CLAUDE_CODE_OAUTH_TOKEN from `claude setup-token`).
#   An Anthropic API key (ANTHROPIC_API_KEY, pay-per-token) is never used,
#   never offered, and never written by this script.
#
# --cc-token: long-lived Claude Code token from `claude setup-token` (Max/Pro
#   subscription). Run `claude setup-token` once on this box, copy the printed
#   token, pass it here. Written to the instance .env as CLAUDE_CODE_OAUTH_TOKEN
#   and forwarded into the CC tmux session, so the bot does NOT depend on the
#   ambient ~/.claude OAuth file (whose access token expires → 401). Strongly
#   recommended; without it the agent uses ambient auth and will 401 when it
#   lapses.
#
# --create-user: provision a DEDICATED OS account for the agent with FULL
#   passwordless sudo (the canonical VPS model — a `cosmos` agent user), then
#   run the agent as it. Creates the account if missing (useradd + sudoers
#   drop-in), idempotent on re-run. Needs root (run via sudo). Target account
#   is `cosmos` unless TG_RUN_USER names another. Without this flag the script
#   never creates accounts — it uses an existing run-user as before.
#
# Host autodetect (no need to be `cosmos`): run-user defaults to `cosmos` if that
#   account exists, else the current user; instance/brain dirs anchor to that
#   user's home; uv is found on PATH. Override with TG_RUN_USER / TG_AGENTS_BASE /
#   TG_BRAINS_BASE / TG_UV_BIN.
#
# Steps:
#   0. Preflight: check git, tmux>=3.0, uv, python, run-user, sudo, token. Aborts
#      on a blocker with an actionable message. Bypass with --skip-preflight.
#   1. Prepare the shared engine (clone once / git pull --ff-only) + uv sync.
#   2. Clone/pull the agent's brain (git URL) or copy a local folder in.
#   3. Create the instance dir + render .env from template (chmod 600, NOT
#      overwritten if it already exists).
#   4. Render topic_config.json + action_buttons.json (NOT overwritten if present).
#   5. (--proactivity) install morning/evening cron under the run user,
#      idempotent by a unique marker comment (no duplicate lines on re-run).
#   6. Register systemd templated unit tg-agent@<name>.service (autostart on
#      reboot, Restart=on-failure) and enable --now.
#
# A UNIQUE --prefix per agent is REQUIRED (else tmux sessions collide). The
# engine also warns at startup, but deploy.sh refuses the neutral default.
set -euo pipefail

# Pre-scan for --create-user before RUN_USER is resolved (the flag steers the
# resolution toward the dedicated `cosmos` account). Also honoured via the
# TG_CREATE_USER env var. The real flag is consumed again in the parse loop.
CREATE_USER="${TG_CREATE_USER:-false}"
for _a in "$@"; do [ "$_a" = "--create-user" ] && CREATE_USER="true"; done

# ---- defaults --------------------------------------------------------------
# RUN_USER resolution (order matters):
#   1. explicit TG_RUN_USER always wins;
#   2. `cosmos` if that account exists (our VPS);
#   3. with --create-user: the dedicated `cosmos` account (created below);
#   4. SUDO_USER — the human who ran `sudo deploy.sh`. CRITICAL: without this,
#      `sudo deploy.sh` on a fresh box (no cosmos) makes `id -un` return root,
#      so the agent would run as root AND land in /root/agents where a non-sudo
#      `agentctl` can't see it. SUDO_USER gives the real invoking user instead;
#   5. the current user as a last resort.
if [ -n "${TG_RUN_USER:-}" ]; then
  RUN_USER="$TG_RUN_USER"
elif id cosmos >/dev/null 2>&1; then
  RUN_USER="cosmos"
elif [ "$CREATE_USER" = "true" ]; then
  RUN_USER="cosmos"
elif [ -n "${SUDO_USER:-}" ] && [ "$SUDO_USER" != "root" ]; then
  RUN_USER="$SUDO_USER"
else
  RUN_USER="$(id -un)"
fi
# Home of RUN_USER — anchors the default instance/brain dirs to whoever runs the
# agent, instead of a hardcoded /home/cosmos that a student doesn't own.
# `getent` is the Linux way; guard it so a host without it (e.g. macOS) falls
# back instead of aborting under `set -e`.
RUN_HOME=""
if command -v getent >/dev/null 2>&1; then
  RUN_HOME="$(getent passwd "$RUN_USER" 2>/dev/null | cut -d: -f6)"
fi
RUN_HOME="${RUN_HOME:-/home/$RUN_USER}"

RUNTIME="${TG_RUNTIME:-/opt/tg-agent-runtime}"
RUNTIME_URL="${TG_RUNTIME_URL:-}"          # set when engine not yet cloned
AGENTS_BASE="${TG_AGENTS_BASE:-$RUN_HOME/agents}"
BRAINS_BASE="${TG_BRAINS_BASE:-$RUN_HOME/brains}"
# uv: explicit path wins, else whatever is on PATH, else the conventional
# per-user install location. Preflight verifies the final choice is runnable —
# the old hardcoded /home/cosmos/.local/bin/uv broke every non-cosmos host.
if [ -n "${TG_UV_BIN:-}" ]; then
  UV_BIN="$TG_UV_BIN"
elif command -v uv >/dev/null 2>&1; then
  UV_BIN="$(command -v uv)"
else
  UV_BIN="$RUN_HOME/.local/bin/uv"
fi

NAME="" TOKEN="" USERS="" BRAIN_REPO="" TOPICS=""
PREFIX="" PROACT="false" TZ_VAL="Asia/Novosibirsk"
LANG_VAL="ru" BRAND="" DRY_RUN="false" CC_TOKEN="" SKIP_PREFLIGHT="false"

usage() { sed -n '2,55p' "$0"; exit "${1:-0}"; }

# ---- parse flags -----------------------------------------------------------
while [ $# -gt 0 ]; do
  case "$1" in
    --name)        NAME="$2"; shift 2 ;;
    --token)       TOKEN="$2"; shift 2 ;;
    --users)       USERS="$2"; shift 2 ;;
    --brain-repo)  BRAIN_REPO="$2"; shift 2 ;;
    --topics)      TOPICS="$2"; shift 2 ;;
    --prefix)      PREFIX="$2"; shift 2 ;;
    --proactivity) PROACT="true"; shift ;;
    --tz)          TZ_VAL="$2"; shift 2 ;;
    --lang)        LANG_VAL="$2"; shift 2 ;;
    --brand)       BRAND="$2"; shift 2 ;;
    --cc-token)    CC_TOKEN="$2"; shift 2 ;;
    --create-user) CREATE_USER="true"; shift ;;
    --dry-run)     DRY_RUN="true"; shift ;;
    --skip-preflight) SKIP_PREFLIGHT="true"; shift ;;
    -h|--help)     usage 0 ;;
    *) echo "Unknown flag: $1" >&2; usage 1 ;;
  esac
done

# ---- validate --------------------------------------------------------------
[ -n "$NAME" ]       || { echo "--name is required" >&2; exit 2; }
[ -n "$TOKEN" ]      || { echo "--token is required" >&2; exit 2; }
[ -n "$USERS" ]      || { echo "--users is required" >&2; exit 2; }
[ -n "$BRAIN_REPO" ] || { echo "--brain-repo is required" >&2; exit 2; }
[ -n "$TOPICS" ]     || { echo "--topics is required" >&2; exit 2; }
[ -n "$BRAND" ]      || BRAND="$NAME"
# ALLOWED_USER_IDS must be a JSON list (pydantic-settings parses the env value
# as JSON). A student naturally passes `--users 111` or `--users 111,222`;
# wrap a bare value in [...] so the bot doesn't crash on startup with
# "Input should be a valid list" (caught live deploying the first agent).
case "$USERS" in
  \[*\]) : ;;                 # already a JSON list, leave as-is
  *)     USERS="[$USERS]" ;;  # 111 -> [111] ; 111,222 -> [111,222]
esac
[ -n "$PREFIX" ]     || PREFIX="${NAME}-"
case "$PREFIX" in
  tga-|"") echo "Refusing neutral/empty prefix '$PREFIX' — pass a UNIQUE --prefix per agent." >&2; exit 2 ;;
esac

INST="$AGENTS_BASE/$NAME"
BRAIN="$BRAINS_BASE/$NAME"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

run() { if [ "$DRY_RUN" = "true" ]; then echo "[dry-run] $*"; else eval "$@"; fi; }
asuser() { if [ "$DRY_RUN" = "true" ]; then echo "[dry-run] (as $RUN_USER) $*"; else sudo -u "$RUN_USER" -H bash -c "$*"; fi; }

# ---- preflight: fail EARLY and LEGIBLY, before any provisioning ------------
# A new student's box rarely has every prerequisite. Catch the common gaps with
# actionable messages up front, instead of a cryptic failure halfway through
# (the old script assumed cosmos + a fixed uv path + git/tmux present and died
# mid-run with raw tool errors). ✗ = blocker (abort), ! = warning (continue).
preflight() {
  local errs=0 warns=0
  echo "==> preflight checks (run-user=$RUN_USER, uv=$UV_BIN)"

  command -v git >/dev/null 2>&1 \
    || { echo "  ✗ git not found — install it (apt install git / dnf install git)"; errs=$((errs+1)); }

  if ! command -v tmux >/dev/null 2>&1; then
    echo "  ✗ tmux not found — install it (apt install tmux)"; errs=$((errs+1))
  else
    # Named send-keys into CC modals (the control panel) relies on tmux 3.x.
    local tv; tv="$(tmux -V | sed -E 's/[^0-9]*([0-9]+\.[0-9]+).*/\1/')"
    if [ -n "$tv" ] && awk "BEGIN{exit !($tv < 3.0)}"; then
      echo "  ✗ tmux $tv too old — need >= 3.0 (panel send-keys into modals)"; errs=$((errs+1))
    fi
  fi

  "$UV_BIN" --version >/dev/null 2>&1 || {
    echo "  ✗ uv not runnable at '$UV_BIN'"
    echo "      install: curl -LsSf https://astral.sh/uv/install.sh | sh   (or set TG_UV_BIN=/path/to/uv)"
    errs=$((errs+1))
  }

  if command -v python3 >/dev/null 2>&1; then
    local pv; pv="$(python3 -c 'import sys;print("%d.%d"%sys.version_info[:2])' 2>/dev/null || echo 0.0)"
    awk "BEGIN{exit !($pv < 3.12)}" \
      && { echo "  ! system python3 is $pv (<3.12) — uv fetches 3.12 for the venv, fine"; warns=$((warns+1)); }
  fi

  id "$RUN_USER" >/dev/null 2>&1 \
    || { echo "  ✗ run-user '$RUN_USER' does not exist — pass --create-user to have deploy.sh make it (with full sudo), create it yourself, or pass TG_RUN_USER=<you>"; errs=$((errs+1)); }

  # Running the agent as root is dangerous: it executes arbitrary Claude/Bash on
  # incoming chat. This only happens when invoked as literal root with no cosmos
  # and no SUDO_USER — surface it loudly rather than silently proceed.
  if [ "$RUN_USER" = "root" ]; then
    echo "  ! run-user resolved to ROOT — the agent would run with full root rights."
    echo "      pass TG_RUN_USER=<unprivileged-user> (or run via 'sudo' from that user so SUDO_USER is set)."
    warns=$((warns+1))
  fi

  # systemd unit install + enable needs root or passwordless sudo; otherwise the
  # step blocks on a hidden password prompt that reads as a hang.
  if [ "$(id -u)" -ne 0 ] && ! sudo -n true 2>/dev/null; then
    echo "  ! not root and no passwordless sudo — the systemd step and 'as $RUN_USER' actions"
    echo "      will prompt for a password (can look like a hang). Run with sudo to avoid it."
    warns=$((warns+1))
  fi

  # Durable auth: without a token the agent rides ambient ~/.claude and 401s when
  # it lapses. Skip the nag if a prior .env already carries one.
  if [ -z "$CC_TOKEN" ] && [ ! -f "$INST/.env" ]; then
    echo "  ! no --cc-token: agent uses ambient ~/.claude auth and will 401 when it expires."
    echo "      get a durable token: run 'claude setup-token' (Max/Pro), then pass --cc-token <TOKEN>."
    warns=$((warns+1))
  fi

  # Brain source sanity: a local path that is neither a git repo nor a readable
  # dir will fail the clone with a cryptic message.
  case "$BRAIN_REPO" in
    *://*|*@*:*) : ;;  # looks like a remote URL (scheme:// or user@host:path) — defer to git
    *)
      if [ ! -e "$BRAIN_REPO" ] && [ ! -d "$BRAIN/.git" ]; then
        echo "  ! --brain-repo '$BRAIN_REPO' is not a URL and not an existing local path."
        echo "      pass a git URL, or a folder of agent files (it will be copied in)."
        warns=$((warns+1))
      fi
      ;;
  esac

  if [ "$errs" -gt 0 ]; then
    echo "==> preflight FAILED: $errs blocker(s), $warns warning(s). Fix the ✗ lines, or re-run with --skip-preflight to override."
    exit 3
  fi
  echo "    preflight ok — $warns warning(s)"
}

# ---- ensure the dedicated run-user exists with full privileges --------------
# --create-user (or TG_CREATE_USER=true): provision a dedicated OS account for
# the agent with FULL passwordless sudo — the canonical VPS model (a `cosmos`
# agent user). Idempotent: re-running never duplicates the account or the
# sudoers entry. Runs BEFORE preflight so its `id "$RUN_USER"` check passes.
ensure_privileged_user() {
  [ "$CREATE_USER" = "true" ] || return 0
  # Never provision sudo for root — it already has everything, and a root
  # drop-in is pure noise. Catch it before any mutation (preflight only warns).
  if [ "$RUN_USER" = "root" ]; then
    echo "  ✗ --create-user refuses to provision sudo for root — pass a non-root TG_RUN_USER, or omit it to use the dedicated 'cosmos' account." >&2
    exit 3
  fi
  # Validate the name before it reaches useradd/usermod/sudoers, so a bad value
  # fails legibly here instead of as a raw useradd error mid-run. (Only enforced
  # on the create path — existing-user autodetect must not impose naming rules.)
  case "$RUN_USER" in
    ''|*[!a-z0-9_-]*|[!a-z_]*)
      echo "  ✗ invalid run-user name '$RUN_USER' for --create-user — use lowercase letters/digits/_/- starting with a letter or _." >&2
      exit 3 ;;
  esac
  if [ "$DRY_RUN" != "true" ] && [ "$(id -u)" -ne 0 ]; then
    echo "  ✗ --create-user needs root — re-run with sudo." >&2; exit 3
  fi
  if id "$RUN_USER" >/dev/null 2>&1; then
    # Footgun guard: --create-user is meant to stand up a DEDICATED agent
    # account. If RUN_USER already exists and is NOT the canonical `cosmos`,
    # refuse to silently hand it passwordless root — demand explicit intent.
    if [ "$RUN_USER" != "cosmos" ] && [ "${TG_GRANT_SUDO_TO_EXISTING:-false}" != "true" ]; then
      echo "  ✗ --create-user: user '$RUN_USER' already exists and is not the dedicated 'cosmos' account." >&2
      echo "      Refusing to silently grant it full passwordless sudo. To do it deliberately," >&2
      echo "      re-run with TG_GRANT_SUDO_TO_EXISTING=true, or omit TG_RUN_USER to use 'cosmos'." >&2
      exit 3
    fi
    echo "==> run-user '$RUN_USER' exists — ensuring full sudo (idempotent)"
  else
    echo "==> creating dedicated run-user '$RUN_USER' (home + bash shell)"
    run "useradd -m -s /bin/bash '$RUN_USER'"
  fi
  # Group membership: sudo (Debian/Ubuntu) or wheel (RHEL), whichever exists.
  getent group sudo  >/dev/null 2>&1 && run "usermod -aG sudo  '$RUN_USER'" || true
  getent group wheel >/dev/null 2>&1 && run "usermod -aG wheel '$RUN_USER'" || true
  # Full passwordless sudo — "maximum access" per the deploy contract. Written
  # to a dedicated 0440 drop-in and syntax-checked with `visudo -c` BEFORE
  # install, so a malformed line can never lock sudo out of the box.
  local sudoers="/etc/sudoers.d/90-tg-agent-$RUN_USER"
  if [ "$DRY_RUN" = "true" ]; then
    echo "[dry-run] would grant $RUN_USER full NOPASSWD sudo via $sudoers"
  else
    local tmp; tmp="$(mktemp)"
    printf '%s ALL=(ALL) NOPASSWD:ALL\n' "$RUN_USER" > "$tmp"
    if visudo -cf "$tmp" >/dev/null 2>&1; then
      install -m 0440 -o root -g root "$tmp" "$sudoers"
      echo "    granted full passwordless sudo ($sudoers)"
    else
      rm -f "$tmp"
      echo "  ✗ refusing to install a malformed sudoers entry for $RUN_USER" >&2
      exit 3
    fi
    rm -f "$tmp"
  fi
  # The account now exists; re-anchor its real home and recompute the
  # home-derived dirs (they were set earlier from the /home/$RUN_USER fallback,
  # which is right on Debian/Ubuntu but can differ if /etc/default/useradd
  # overrides HOME). Only the defaults are recomputed — explicit TG_* overrides
  # win untouched.
  RUN_HOME="$(getent passwd "$RUN_USER" 2>/dev/null | cut -d: -f6)"
  RUN_HOME="${RUN_HOME:-/home/$RUN_USER}"
  [ -z "${TG_AGENTS_BASE:-}" ] && AGENTS_BASE="$RUN_HOME/agents"
  [ -z "${TG_BRAINS_BASE:-}" ] && BRAINS_BASE="$RUN_HOME/brains"
  INST="$AGENTS_BASE/$NAME"
  BRAIN="$BRAINS_BASE/$NAME"
}

ensure_privileged_user

if [ "$SKIP_PREFLIGHT" = "true" ]; then
  echo "==> preflight skipped (--skip-preflight)"
else
  preflight
fi

echo "==> deploying agent '$NAME' (prefix=$PREFIX, proactivity=$PROACT, tz=$TZ_VAL)"
echo "    runtime=$RUNTIME  instance=$INST  brain=$BRAIN"

# ---- 1. shared engine ------------------------------------------------------
if [ -d "$RUNTIME/.git" ]; then
  asuser "git -C '$RUNTIME' pull --ff-only" || echo "warn: engine pull skipped"
elif [ -n "$RUNTIME_URL" ]; then
  asuser "git clone '$RUNTIME_URL' '$RUNTIME'"
else
  echo "warn: engine not at $RUNTIME and no TG_RUNTIME_URL set — assuming present"
fi
run "'$UV_BIN' sync --project '$RUNTIME'"

# ---- 2. brain repo ---------------------------------------------------------
# Three shapes of --brain-repo, in priority order:
#   1. already cloned (has .git)      -> pull
#   2. a local plain FOLDER (no .git) -> copy in (git clone would fail cryptically)
#   3. a git URL or local git repo    -> clone
if [ -d "$BRAIN/.git" ]; then
  asuser "git -C '$BRAIN' pull --rebase" || echo "warn: brain pull skipped"
elif [ -d "$BRAIN_REPO" ] && [ ! -d "$BRAIN_REPO/.git" ]; then
  # Copy a local plain folder, but EXCLUDE secrets/VCS: a student's brain dir
  # often carries a stray .env or .git that must not land in the bot's cwd
  # (where Claude Code could read it). tar-pipe is portable and honours
  # --exclude; `cp -a` would drag everything in.
  echo "    brain-repo is a local non-git folder — copying into $BRAIN (excluding .git/.env*)"
  asuser "mkdir -p '$BRAIN' && tar -C '$BRAIN_REPO' --exclude='./.git' --exclude='./.env' --exclude='./.env.*' -cf - . | tar -C '$BRAIN' -xf -"
elif [ -d "$BRAIN" ] && [ -n "$(ls -A "$BRAIN" 2>/dev/null)" ]; then
  echo "    brain dir exists (non-git) — left untouched"
else
  asuser "git clone '$BRAIN_REPO' '$BRAIN'"
fi

# ---- 3. instance dir + .env (idempotent) -----------------------------------
asuser "mkdir -p '$INST/data' '$INST/tmux_sessions' '$INST/cache' '$INST/proactivity-state'"
if [ -f "$INST/.env" ]; then
  echo "    .env exists — left untouched (idempotent)"
  # ...EXCEPT a freshly-passed --cc-token, which we rotate in place. The whole
  # documented 401 recovery is "redeploy with --cc-token <new>"; without this
  # the re-run was a silent no-op and the bot kept 401'ing (doctor would send
  # the student in circles). `printf %s` keeps the token out of any process's
  # argv (builtin), so it isn't exposed in `ps` the way a flag would be.
  if [ -n "$CC_TOKEN" ]; then
    if [ "$DRY_RUN" = "true" ]; then
      echo "[dry-run] would rotate CLAUDE_CODE_OAUTH_TOKEN in $INST/.env"
    else
      TMP_ENV="$(mktemp)"
      grep -v '^CLAUDE_CODE_OAUTH_TOKEN=' "$INST/.env" > "$TMP_ENV" || true
      printf 'CLAUDE_CODE_OAUTH_TOKEN=%s\n' "$CC_TOKEN" >> "$TMP_ENV"
      install -m 600 -o "$RUN_USER" -g "$RUN_USER" "$TMP_ENV" "$INST/.env"; rm -f "$TMP_ENV"
      echo "    cc-token rotated in .env — restart to apply: sudo systemctl restart tg-agent@$NAME"
    fi
  fi
else
  TMP_ENV="$(mktemp)"
  sed -e "s|{{NAME}}|$NAME|g" -e "s|{{TOKEN}}|$TOKEN|g" -e "s|{{USERS}}|$USERS|g" \
      -e "s|{{LANG}}|$LANG_VAL|g" -e "s|{{BRAND}}|$BRAND|g" -e "s|{{PREFIX}}|$PREFIX|g" \
      -e "s|{{INSTANCE}}|$INST|g" -e "s|{{BRAIN}}|$BRAIN|g" \
      -e "s|{{PROACT}}|$PROACT|g" -e "s|{{TZ}}|$TZ_VAL|g" \
      "$HERE/templates/.env.template" > "$TMP_ENV"
  # Append the Claude Code OAuth token if provided. Appended (not a template
  # placeholder) so it never passes through sed's pattern space — relevant only
  # if someone runs this under `set -x`, where the bot --token DOES echo via the
  # sed above. Neither token is written to any log here, but BOTH are visible in
  # `ps`/`/proc/<pid>/cmdline` for the lifetime of the run since they arrive as
  # argv (see QUICKSTART security note). The value lands straight in the 0600
  # .env and is forwarded into the CC tmux session by tmux_spawn.tmux_env_args.
  if [ -n "$CC_TOKEN" ]; then
    printf 'CLAUDE_CODE_OAUTH_TOKEN=%s\n' "$CC_TOKEN" >> "$TMP_ENV"
  fi
  if [ "$DRY_RUN" = "true" ]; then echo "[dry-run] would write $INST/.env (chmod 600)$( [ -n "$CC_TOKEN" ] && echo ' + CLAUDE_CODE_OAUTH_TOKEN')"; rm -f "$TMP_ENV"; else
    install -m 600 -o "$RUN_USER" -g "$RUN_USER" "$TMP_ENV" "$INST/.env"; rm -f "$TMP_ENV"
  fi
fi

# ---- 4. topic_config.json + action_buttons.json (idempotent) ---------------
# --topics is "thread:persona,thread:persona,..." — first pair seeds the template.
FIRST_THREAD="${TOPICS%%:*}"
if [ -f "$INST/topic_config.json" ]; then
  echo "    topic_config.json exists — left untouched"
else
  TMP_TC="$(mktemp)"
  sed -e "s|{{THREAD}}|$FIRST_THREAD|g" -e "s|{{NAME}}|$NAME|g" -e "s|{{BRAIN}}|$BRAIN|g" \
      "$HERE/templates/topic_config.template.json" > "$TMP_TC"
  if [ "$DRY_RUN" = "true" ]; then echo "[dry-run] would write $INST/topic_config.json"; rm -f "$TMP_TC"; else
    install -m 644 -o "$RUN_USER" -g "$RUN_USER" "$TMP_TC" "$INST/topic_config.json"; rm -f "$TMP_TC"
  fi
fi
if [ -f "$INST/action_buttons.json" ]; then
  echo "    action_buttons.json exists — left untouched"
elif [ "$DRY_RUN" = "true" ]; then
  echo "[dry-run] would write $INST/action_buttons.json"
else
  install -m 644 -o "$RUN_USER" -g "$RUN_USER" "$HERE/templates/action_buttons.template.json" "$INST/action_buttons.json"
fi

# ---- 5. proactivity cron (idempotent by marker) ----------------------------
if [ "$PROACT" = "true" ]; then
  BEGIN="# >>> tg-agent:$NAME:proactivity >>>"
  END="# <<< tg-agent:$NAME:proactivity <<<"
  CRON_BLOCK="$(cat <<CRON
$BEGIN
0 9 * * *  $HERE/morning.sh $INST
0 23 * * * $HERE/evening.sh $INST
$END
CRON
)"
  if [ "$DRY_RUN" = "true" ]; then
    echo "[dry-run] would install cron under $RUN_USER:"; echo "$CRON_BLOCK"
  else
    # Strip any previous block for THIS agent (between its begin/end markers),
    # then append the fresh block. Idempotent: re-run replaces, never duplicates.
    EXISTING="$(sudo -u "$RUN_USER" crontab -l 2>/dev/null | sed "\|$BEGIN|,\|$END|d" || true)"
    printf '%s\n%s\n' "$EXISTING" "$CRON_BLOCK" | sudo -u "$RUN_USER" crontab -
    echo "    cron installed (block: tg-agent:$NAME:proactivity)"
  fi
fi

# ---- 6. systemd templated unit + autostart ---------------------------------
UNIT_SRC="$RUNTIME/docs/systemd/tg-agent@.service"
UNIT_DST="/etc/systemd/system/tg-agent@.service"
if [ -f "$UNIT_SRC" ]; then
  TMP_UNIT="$(mktemp)"
  # NOTE: the unit is a TRUE template — per-agent paths use %i, so the rendered
  # file is identical for every agent. We substitute only HOST-GLOBAL values
  # (same for all agents on this host); re-deploying agent B never clobbers
  # agent A's WorkingDirectory/EnvironmentFile.
  sed -e "s|REPLACE_WITH_LINUX_USER|$RUN_USER|g" \
      -e "s|REPLACE_WITH_AGENTS_BASE|$AGENTS_BASE|g" \
      -e "s|REPLACE_WITH_UV_PATH|$UV_BIN|g" \
      -e "s|REPLACE_WITH_RUNTIME_PATH|$RUNTIME|g" \
      "$UNIT_SRC" > "$TMP_UNIT"
  if [ "$DRY_RUN" = "true" ]; then
    echo "[dry-run] would install $UNIT_DST and: systemctl enable --now tg-agent@$NAME"
    rm -f "$TMP_UNIT"
  else
    install -m 644 "$TMP_UNIT" "$UNIT_DST"; rm -f "$TMP_UNIT"
    systemctl daemon-reload
    systemctl enable --now "tg-agent@$NAME"
    echo "    systemd: tg-agent@$NAME enabled + started"
  fi
else
  echo "warn: systemd unit template not found at $UNIT_SRC"
fi

echo "==> done. engine=$RUNTIME (shared)  brain=$BRAIN  instance=$INST"
