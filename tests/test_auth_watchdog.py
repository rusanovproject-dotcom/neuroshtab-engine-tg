"""Tests for the watchdog auth/login handling in TmuxManager (bug A).

Covers: login-modal auto-Esc + one-shot nudge + unhealthy mark; 401 detection
→ unhealthy mark + one-shot nudge; recovery clears the marker; codex sessions
are skipped.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from telegram_bot.core.services import agent_health
from telegram_bot.core.services import tmux_manager as tm_mod
from telegram_bot.core.services.tmux_manager import TmuxManager

LOGIN_PANE = (
    "  Login\n   Select login method:\n"
    "   ❯ 1. Claude account with subscription · Max\n  Esc to cancel\n"
)
PANE_401 = (
    "❯ Доброе утро\n  ⎿  Please run /login · API Error: 401 "
    '{"type":"error","error":{"type":"authentication_error"}}\n❯ \n'
)
IDLE_PANE = "● done.\n❯ \n────────────────────────\n"


class FakeBot:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send_message(self, **kwargs: object) -> None:
        self.sent.append(kwargs)


def _mgr(tmp_path: Path) -> TmuxManager:
    mgr = TmuxManager(sessions_dir=tmp_path, session_name_prefix="cc-")
    mgr._bot = FakeBot()
    return mgr


def _register(mgr: TmuxManager, key: tuple[int, int | None], provider: str = "claude") -> None:
    mgr._sessions[key] = SimpleNamespace(provider=provider, session_name="cc-1-2")  # type: ignore[assignment]


def _patch_capture(monkeypatch: pytest.MonkeyPatch, pane: str) -> None:
    async def fake_capture(_name: str) -> str:
        return pane

    monkeypatch.setattr(tm_mod, "capture_pane", fake_capture)


def _patch_subprocess(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    calls: list[list[str]] = []

    def fake_run(argv: list[str], *a: object, **k: object) -> object:
        calls.append(argv)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(tm_mod.subprocess, "run", fake_run)
    return calls


async def test_login_modal_auto_esc_nudge_unhealthy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mgr = _mgr(tmp_path)
    key = (1, 2)
    _register(mgr, key)
    _patch_capture(monkeypatch, LOGIN_PANE)
    calls = _patch_subprocess(monkeypatch)

    await mgr._check_channel_modal(key)

    assert any("Escape" in c for c in calls), "must auto-Esc the login modal"
    assert len(mgr._bot.sent) == 1, "owner nudged exactly once"
    h = agent_health.read_health(tmp_path)
    assert h["status"] == "unhealthy"
    assert h["reason"] == agent_health.REASON_LOGIN_MODAL


async def test_login_modal_dedup_same_pane(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    mgr = _mgr(tmp_path)
    key = (1, 2)
    _register(mgr, key)
    _patch_capture(monkeypatch, LOGIN_PANE)
    calls = _patch_subprocess(monkeypatch)

    await mgr._check_channel_modal(key)
    await mgr._check_channel_modal(key)  # identical pane → no repeat

    esc = [c for c in calls if "Escape" in c]
    assert len(esc) == 1, "Esc sent once for the same pane snapshot"
    assert len(mgr._bot.sent) == 1, "no duplicate nudge"


async def test_auth_error_unhealthy_and_nudge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mgr = _mgr(tmp_path)
    key = (1, 2)
    _register(mgr, key)
    _patch_capture(monkeypatch, PANE_401)
    _patch_subprocess(monkeypatch)

    await mgr._check_channel_modal(key)

    assert len(mgr._bot.sent) == 1
    h = agent_health.read_health(tmp_path)
    assert h["status"] == "unhealthy"
    assert h["reason"] == agent_health.REASON_AUTH_ERROR


async def test_auth_error_nudges_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    mgr = _mgr(tmp_path)
    key = (1, 2)
    _register(mgr, key)
    _patch_capture(monkeypatch, PANE_401)
    _patch_subprocess(monkeypatch)

    await mgr._check_channel_modal(key)
    await mgr._check_channel_modal(key)

    assert len(mgr._bot.sent) == 1, "auth nudge latched to one per episode"


async def test_recovery_needs_consecutive_clean_ticks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from telegram_bot.core.services.tmux_manager import _AUTH_RECOVERY_CLEAN_TICKS

    mgr = _mgr(tmp_path)
    key = (1, 2)
    _register(mgr, key)
    _patch_subprocess(monkeypatch)

    _patch_capture(monkeypatch, PANE_401)
    await mgr._check_channel_modal(key)
    assert agent_health.read_health(tmp_path)["status"] == "unhealthy"

    # A single clean tick must NOT flip health (hysteresis against the 401
    # line scrolling off / partial captures).
    _patch_capture(monkeypatch, IDLE_PANE)
    await mgr._check_channel_modal(key)
    assert agent_health.read_health(tmp_path)["status"] == "unhealthy"

    # After the required consecutive clean ticks, it recovers.
    for _ in range(_AUTH_RECOVERY_CLEAN_TICKS - 1):
        await mgr._check_channel_modal(key)
    assert agent_health.read_health(tmp_path)["status"] == "ok"
    assert key not in mgr._auth_alerted


async def test_clean_streak_resets_on_relapse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mgr = _mgr(tmp_path)
    key = (1, 2)
    _register(mgr, key)
    _patch_subprocess(monkeypatch)

    _patch_capture(monkeypatch, PANE_401)
    await mgr._check_channel_modal(key)
    _patch_capture(monkeypatch, IDLE_PANE)
    await mgr._check_channel_modal(key)  # 1 clean
    _patch_capture(monkeypatch, PANE_401)
    await mgr._check_channel_modal(key)  # relapse → streak reset, no new nudge
    _patch_capture(monkeypatch, IDLE_PANE)
    await mgr._check_channel_modal(key)  # 1 clean again, not 2

    assert agent_health.read_health(tmp_path)["status"] == "unhealthy"
    assert len(mgr._bot.sent) == 1  # still one nudge for the whole episode


async def test_health_per_instance_survives_other_channel_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # B1 guard: a healthy channel recovering must NOT clear the instance-wide
    # unhealthy marker while another channel is still 401'd.
    from telegram_bot.core.services.tmux_manager import _AUTH_RECOVERY_CLEAN_TICKS

    mgr = _mgr(tmp_path)
    key_a, key_b = (1, 2), (1, 3)
    _register(mgr, key_a)
    mgr._sessions[key_b] = SimpleNamespace(provider="claude", session_name="cc-1-3")  # type: ignore[assignment]
    _patch_subprocess(monkeypatch)

    # Both channels hit 401.
    _patch_capture(monkeypatch, PANE_401)
    await mgr._check_channel_modal(key_a)
    await mgr._check_channel_modal(key_b)
    assert agent_health.read_health(tmp_path)["status"] == "unhealthy"

    # Channel B fully recovers; A is still failing → instance stays unhealthy.
    _patch_capture(monkeypatch, IDLE_PANE)
    for _ in range(_AUTH_RECOVERY_CLEAN_TICKS):
        await mgr._check_channel_modal(key_b)
    assert key_b not in mgr._auth_alerted
    assert key_a in mgr._auth_alerted
    assert agent_health.read_health(tmp_path)["status"] == "unhealthy", (
        "instance marker must stay red while channel A is still 401'd"
    )


async def test_login_esc_runs_under_channel_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The auto-Esc on a login modal must fire UNDER the per-channel lock so it
    can't collide with a user's /tui keypress on the same pane (TOCTOU: the
    watchdog's top-of-tick `lock.locked()` check is non-atomic). Guards the
    fix that re-acquires the lock inside `_handle_login_modal`."""
    mgr = _mgr(tmp_path)
    key = (1, 2)
    _register(mgr, key)
    _patch_capture(monkeypatch, LOGIN_PANE)

    lock = mgr._get_channel_lock(key)
    seen: dict[str, bool] = {}

    async def fake_escape(_name: str) -> None:
        seen["locked_during_esc"] = lock.locked()

    monkeypatch.setattr(mgr, "_send_escape", fake_escape)

    await mgr._check_channel_modal(key)

    assert seen.get("locked_during_esc") is True, "auto-Esc fired outside the channel lock"
    assert not lock.locked(), "channel lock leaked after the watchdog tick"


async def test_codex_provider_skips_auth(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    mgr = _mgr(tmp_path)
    key = (1, 2)
    _register(mgr, key, provider="codex")
    _patch_capture(monkeypatch, PANE_401)
    _patch_subprocess(monkeypatch)

    await mgr._check_channel_modal(key)

    # Auth handling is claude-only; codex 401 text must not nudge or mark.
    assert mgr._bot.sent == []
    assert agent_health.read_health(tmp_path)["status"] == "ok"
