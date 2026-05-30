"""Lightweight per-instance health marker.

The bot writes a small JSON file when it detects a non-transient fault
(currently: an authentication / login failure) and clears it on recovery.
``deploy/agentctl.sh health`` reads the file so an operator — or a deploy
script — gets a DEGRADED verdict *with a reason* instead of a green light on
a bot that is alive but cannot talk to the model.

The file lives inside ``tmux_sessions_dir`` so it shares the instance's
writable area and needs no extra config (the manager already owns that dir).

Best-effort by contract: a health-marker I/O failure must never take down the
bot, so every public function swallows ``OSError`` and logs at WARNING. No
secrets are written — ``detail`` is a short human string (e.g. a session
name), never a token.
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path

logger = logging.getLogger(__name__)

_HEALTH_FILENAME = "health.json"

STATUS_OK = "ok"
STATUS_UNHEALTHY = "unhealthy"

# Known reasons (free-form, but keep the set small so agentctl/greps stay
# predictable).
REASON_AUTH_ERROR = "auth_error"
REASON_LOGIN_MODAL = "login_modal"


def health_file(sessions_dir: Path) -> Path:
    """Path to the instance health marker."""
    return Path(sessions_dir) / _HEALTH_FILENAME


def mark_unhealthy(sessions_dir: Path, *, reason: str, detail: str = "") -> None:
    """Record a DEGRADED state. Idempotent and best-effort.

    ``detail`` must not contain secrets — it is surfaced verbatim by
    ``agentctl health`` and may land in logs.
    """
    payload = {
        "status": STATUS_UNHEALTHY,
        "reason": reason,
        "detail": detail,
        "ts": int(time.time()),
    }
    _write(sessions_dir, payload)


def mark_healthy(sessions_dir: Path) -> None:
    """Clear the marker (record OK). Best-effort; a missing file is fine."""
    path = health_file(sessions_dir)
    try:
        if path.exists():
            path.unlink()
    except OSError:
        logger.warning("agent_health: could not clear %s", path, exc_info=True)


def read_health(sessions_dir: Path) -> dict[str, object]:
    """Return the current health payload, or an OK default if no marker."""
    path = health_file(sessions_dir)
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {"status": STATUS_OK}
    except OSError:
        logger.warning("agent_health: could not read %s", path, exc_info=True)
        return {"status": STATUS_OK}
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return {"status": STATUS_OK}
    if not isinstance(data, dict):
        return {"status": STATUS_OK}
    return data


def _write(sessions_dir: Path, payload: dict[str, object]) -> None:
    path = health_file(sessions_dir)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload), encoding="utf-8")
    except OSError:
        logger.warning("agent_health: could not write %s", path, exc_info=True)
