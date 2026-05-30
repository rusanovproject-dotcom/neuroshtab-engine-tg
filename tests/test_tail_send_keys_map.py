"""Tests for the /tui control-panel send-keys mapping (bug B).

Root cause of bug B as observed on the coach: the live bot ran an OLD engine
copy with no panel. The engine's panel itself is correct — it uses NAMED tmux
keys (`Escape`, `Up`, `C-c`, digits), which DO reach modals, unlike
`send-keys -l <text>` which is a no-op inside a modal. These guards lock that
property so a future refactor can't regress the panel into literal text.
"""

from __future__ import annotations

from telegram_bot.core.handlers.tail import _SEND_KEYS_MAP


def test_escape_present() -> None:
    # Fallback "close the login modal from chat" depends on this.
    assert _SEND_KEYS_MAP["esc"] == ["Escape"]


def test_double_escape() -> None:
    assert _SEND_KEYS_MAP["esc2"] == ["Escape", "Escape"]


def test_arrows() -> None:
    assert _SEND_KEYS_MAP["up"] == ["Up"]
    assert _SEND_KEYS_MAP["dn"] == ["Down"]
    assert _SEND_KEYS_MAP["lt"] == ["Left"]
    assert _SEND_KEYS_MAP["rt"] == ["Right"]


def test_enter_and_digits() -> None:
    assert _SEND_KEYS_MAP["ent"] == ["Enter"]
    for i in range(4):
        assert _SEND_KEYS_MAP[f"num{i}"] == [str(i)]


def test_ctrl_keys() -> None:
    assert _SEND_KEYS_MAP["cC"] == ["C-c"]
    assert _SEND_KEYS_MAP["cU"] == ["C-u"]


def test_all_keys_are_named_tokens_not_literal_text() -> None:
    # Every mapped key must be a single tmux key token (no spaces) — i.e. a
    # NAMED key that reaches modals, never a literal-text payload.
    for action, keys in _SEND_KEYS_MAP.items():
        assert keys, f"{action} maps to empty"
        for k in keys:
            assert k and " " not in k, f"{action} -> {k!r} is not a single tmux key"
