"""Tests for token forwarding into tmux sessions (bug A — stable auth)."""

from __future__ import annotations

import inspect

from telegram_bot.core.services import tmux_manager, tmux_spawn
from telegram_bot.core.services.tmux_spawn import tmux_env_args


def test_empty_when_unset() -> None:
    assert tmux_env_args({}) == []


def test_token_forwarded() -> None:
    assert tmux_env_args({"CLAUDE_CODE_OAUTH_TOKEN": "abc"}) == [
        "-e",
        "CLAUDE_CODE_OAUTH_TOKEN=abc",
    ]


def test_empty_value_skipped() -> None:
    # A present-but-empty var must not emit `-e VAR=` (would clobber inherited).
    assert tmux_env_args({"CLAUDE_CODE_OAUTH_TOKEN": ""}) == []


def test_anthropic_api_key_never_forwarded() -> None:
    # Auth policy: subscription only. An API key in the env is IGNORED, never
    # forwarded — the engine must not silently switch the agent onto metered
    # pay-per-token billing.
    assert tmux_env_args({"ANTHROPIC_API_KEY": "k"}) == []


def test_oauth_forwarded_even_with_api_key_present() -> None:
    # A stray API key alongside the OAuth token is dropped; only the
    # subscription token is forwarded.
    out = tmux_env_args({"CLAUDE_CODE_OAUTH_TOKEN": "t", "ANTHROPIC_API_KEY": "k"})
    assert out == ["-e", "CLAUDE_CODE_OAUTH_TOKEN=t"]


def test_empty_oauth_does_not_fall_back_to_api_key() -> None:
    # An empty OAuth var falls through to ambient ~/.claude subscription auth,
    # NOT to the API key.
    assert tmux_env_args({"CLAUDE_CODE_OAUTH_TOKEN": "", "ANTHROPIC_API_KEY": "k"}) == []


def test_unrelated_vars_ignored() -> None:
    assert tmux_env_args({"PATH": "/x", "HOME": "/h"}) == []


def test_sync_spawn_uses_env_args() -> None:
    # Guard: the sync spawn path must inject the forwarded env.
    assert "tmux_env_args()" in inspect.getsource(tmux_spawn.spawn_tmux_sync)


def test_async_spawn_uses_env_args() -> None:
    # Guard: the async spawn path (manager) must inject the forwarded env.
    assert "tmux_env_args()" in inspect.getsource(tmux_manager.TmuxManager._spawn_tmux)
