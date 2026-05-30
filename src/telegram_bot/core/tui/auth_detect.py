"""Detect Claude Code authentication failures in a captured tmux pane.

Two distinct signals, kept separate because they demand different responses:

- ``is_auth_error(pane)`` — CC printed a 401 / authentication_error line in
  its OUTPUT. The session is alive but every turn fails until re-auth.
  Response: nudge the owner to re-login and mark the instance unhealthy.
- ``is_login_modal(pane)`` — CC's interactive "Select login method" dialog is
  open and swallowing keyboard input. Nothing typed from chat reaches CC.
  Response: auto-Esc to un-wedge the session, then nudge the owner.

Both are substring predicates on ``tmux capture-pane -p`` output, matching the
exact strings CC emits — verified live on the prod coach pane 2026-05-29
(CC 2.1.x):

    ⎿  Please run /login · API Error: 401 {"type":"error","error":
       {"type":"authentication_error","message":"Invalid authentication
       credentials"},"request_id":"..."}

and the modal:

    Login
     Select login method:
     ❯ 1. Claude account with subscription · Pro, Max, Team, or Enterprise
       2. Anthropic Console account · API usage billing
       3. 3rd-party platform · ...
     Esc to cancel

False-positive guard: the auth-error patterns are CC's own error rendering
(`API Error: 401`, the quoted JSON key `"authentication_error"`, `Please run
/login`) — shapes that essentially never occur in human prose typed into the
chat. The bare word "authentication" alone is intentionally NOT matched.
"""

from __future__ import annotations

import re

# CC's auth-failure OUTPUT. Each alternative is a shape CC renders on a 401,
# not something a user would type as prose:
#   - `API Error: 401`                       — CC's error line
#   - `"authentication_error"`               — quoted JSON key from the payload
#   - `Invalid authentication credentials`   — CC's error message text
# Matching any one is enough; different CC versions phrase the line slightly
# differently but always carry at least one of these. The bare hint
# `Please run /login` is intentionally NOT a trigger on its own — it can show
# up in prose (a coach explaining auth, an echoed user message), and the real
# 401 always carries one of the three strong signals above alongside it.
_AUTH_ERROR_RE = re.compile(
    r"API Error:\s*401"
    r'|"authentication_error"'
    r"|Invalid authentication credentials",
)

# CC's interactive login picker. "Select login method" is the discriminating
# header line; "Claude account with subscription" is the first menu row.
# Either is sufficient — the caller additionally confirms a modal footer via
# ``is_modal_present`` for defence in depth.
_LOGIN_MODAL_RE = re.compile(
    r"Select login method|Claude account with subscription",
)


def is_auth_error(pane: str) -> bool:
    """True if the pane shows a Claude Code authentication failure (401)."""
    if not pane:
        return False
    return bool(_AUTH_ERROR_RE.search(pane))


def is_login_modal(pane: str) -> bool:
    """True if the pane shows CC's interactive 'Select login method' dialog."""
    if not pane:
        return False
    return bool(_LOGIN_MODAL_RE.search(pane))
