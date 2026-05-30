"""Tests for the de-hardcoding refix (multi-agent runtime).

Covers the three reviewer findings closed on 2026-05-27:
  - (a) make_session_name uses the supplied tmux_session_prefix, not a hardcode
  - (b) brand_name() injects BOT_BRAND_NAME into the user-facing welcome string
  - (c) scan_orphan_tmux_sessions filters by the configured prefix, not "nsh-"
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

# ---------------------------------------------------------------------------
# (a) tmux session prefix is parameterized
# ---------------------------------------------------------------------------

class TestSessionNamePrefix:
    def test_make_session_name_uses_given_prefix(self) -> None:
        from telegram_bot.core.services.tmux_spawn import make_session_name

        assert make_session_name((123, 2), prefix="cc-") == "cc-123-2"

    def test_make_session_name_negative_chat(self) -> None:
        from telegram_bot.core.services.tmux_spawn import make_session_name

        # supergroup (negative chat_id) gets the `n` sign marker, prefix honored
        assert make_session_name((-100, 2), prefix="cc-") == "cc-n100-2"

    def test_neutral_default_prefix(self) -> None:
        from telegram_bot.core.services.tmux_spawn import make_session_name

        # default is the neutral tga-, never the old nsh-
        name = make_session_name((42, None))
        assert name.startswith("tga-")
        assert not name.startswith("nsh-")

    def test_tmux_manager_propagates_prefix(self) -> None:
        from telegram_bot.core.services.tmux_manager import TmuxManager

        tm = TmuxManager(sessions_dir=Path("/tmp/x"), session_name_prefix="cc-")
        assert tm._make_name((-100, 2)) == "cc-n100-2"

    def test_settings_has_prefix_field(self) -> None:
        from telegram_bot.core.config import Settings

        s = Settings(_env_file=None, telegram_bot_token="test-token")
        assert s.tmux_session_prefix == "tga-"


# ---------------------------------------------------------------------------
# (b) brand_name() drives the welcome string
# ---------------------------------------------------------------------------

class TestBrandName:
    def test_brand_name_reads_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from telegram_bot.core.messages import brand_name

        monkeypatch.setenv("BOT_BRAND_NAME", "Atlas")
        assert brand_name() == "Atlas"

    def test_brand_name_default(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from telegram_bot.core.messages import brand_name

        monkeypatch.delenv("BOT_BRAND_NAME", raising=False)
        assert brand_name() == "this bot"

    def test_welcome_injects_brand(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from telegram_bot.core.messages import brand_name, reset_lang_cache, t

        monkeypatch.setenv("BOT_LANG", "ru")
        monkeypatch.setenv("BOT_BRAND_NAME", "Атлас")
        reset_lang_cache()
        try:
            msg = t("ui.start_welcome", brand=brand_name())
            assert "Атлас" in msg
            assert "НейроШтаб" not in msg
            assert "{brand}" not in msg
        finally:
            reset_lang_cache()


# ---------------------------------------------------------------------------
# (c) orphan-scan filters by configured prefix, not nsh-
# ---------------------------------------------------------------------------

class TestOrphanScanPrefix:
    def test_orphan_scan_filters_by_given_prefix(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from telegram_bot.core.services import tmux_state

        state_path = tmp_path / "state.json"
        state_path.write_text(json.dumps({}))

        class _Result:
            returncode = 0
            # one cc- session (orphan, not in state), one nsh- session (other agent)
            stdout = "cc-100-2\nnsh-999-1\n"
            stderr = ""

        monkeypatch.setattr(
            tmux_state.subprocess, "run", lambda *a, **k: _Result()
        )

        # Scanning with prefix cc- must surface ONLY the cc- session,
        # never picking up the other agent's nsh- session.
        orphans = tmux_state.scan_orphan_tmux_sessions(state_path, prefix="cc-")
        assert orphans == ["cc-100-2"]

    def test_orphan_scan_no_hardcoded_nsh(self) -> None:
        # Guard against the mine creeping back: the hardcoded "nsh-" literal
        # must not appear in the orphan-scan filter line.
        import inspect

        from telegram_bot.core.services import tmux_state

        src = inspect.getsource(tmux_state.scan_orphan_tmux_sessions)
        assert 'startswith("nsh-")' not in src
        assert "startswith(prefix)" in src
