"""Reliability guards for the /tui control panel callback path (bug B follow-up).

The panel was reported as "presses don't pass through / it hangs". Two root
causes, both fixed in `handlers/tail.py::handle_tail_callback`:

1. No subprocess timeout — a wedged tmux server pinned the executor thread, the
   callback never returned, and Telegram span the button ~30s. Every tmux call
   now carries `_TMUX_CMD_TIMEOUT_SEC` and treats `TimeoutExpired` as a clean
   "stale" answer instead of an unhandled crash.
2. No per-channel lock — a button press could interleave with the modal
   watchdog's auto-Escape (or the user's own double-tap) on the same pane, and
   the keypress silently vanished. send-keys + settle + re-render now run under
   `tmux_manager.channel_lock(key)`; the watchdog already yields its tick while
   that lock is held.

These tests pin both properties so a refactor can't regress them.
"""

from __future__ import annotations

import asyncio
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram.types import Message

from telegram_bot.core.handlers import tail as tail_mod
from telegram_bot.core.handlers.tail import handle_tail_callback

CHAT_ID = 1
THREAD = 2
EPOCH = "abcdef01"


class FakeCallback:
    def __init__(self, data: str, message: object) -> None:
        self.data = data
        self.message = message
        self.answers: list[tuple[str | None, bool]] = []

    async def answer(self, text: str | None = None, show_alert: bool = False) -> None:
        self.answers.append((text, show_alert))


def _make_message() -> MagicMock:
    # spec=Message makes isinstance(message, Message) True (the handler's first
    # guard) while letting us stub the async I/O methods.
    msg = MagicMock(spec=Message)
    msg.chat = SimpleNamespace(id=CHAT_ID)
    msg.message_thread_id = THREAD
    msg.edit_text = AsyncMock()
    msg.delete = AsyncMock()
    return msg


def _make_mgr() -> tuple[MagicMock, asyncio.Lock]:
    mgr = MagicMock()
    mgr.is_active.return_value = True
    mgr.get_session_name.return_value = "cc-1-2"
    mgr.get_expected_epoch.return_value = EPOCH
    lock = asyncio.Lock()
    mgr.channel_lock.return_value = lock
    mgr.ensure_recovery_tail = AsyncMock()
    return mgr, lock


def _cb(action: str) -> str:
    return f"ttui:{action}:{CHAT_ID}:{THREAD}:{EPOCH}"


@pytest.mark.asyncio
async def test_send_keys_carries_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[list[str], dict]] = []

    def fake_run(argv: list[str], *a: object, **k: object) -> object:
        calls.append((argv, k))
        return SimpleNamespace(returncode=0, stdout="pane\n", stderr="")

    monkeypatch.setattr(tail_mod.subprocess, "run", fake_run)
    mgr, _lock = _make_mgr()
    cb = FakeCallback(_cb("up"), _make_message())

    await handle_tail_callback(cb, mgr)  # type: ignore[arg-type]

    send_calls = [c for c in calls if "send-keys" in c[0]]
    capture_calls = [c for c in calls if "capture-pane" in c[0]]
    assert send_calls, "send-keys never issued"
    assert send_calls[0][1].get("timeout") == tail_mod._TMUX_CMD_TIMEOUT_SEC
    # The re-render capture must be bounded too — it runs in the same callback.
    assert capture_calls and capture_calls[0][1].get("timeout") == tail_mod._TMUX_CMD_TIMEOUT_SEC
    assert cb.answers, "callback left unanswered (spinner)"


@pytest.mark.asyncio
async def test_lock_held_during_send_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    mgr, lock = _make_mgr()
    observed: dict[str, bool] = {}

    def fake_run(argv: list[str], *a: object, **k: object) -> object:
        if "send-keys" in argv:
            observed["locked_during_send"] = lock.locked()
        return SimpleNamespace(returncode=0, stdout="pane\n", stderr="")

    monkeypatch.setattr(tail_mod.subprocess, "run", fake_run)
    cb = FakeCallback(_cb("up"), _make_message())

    await handle_tail_callback(cb, mgr)  # type: ignore[arg-type]

    mgr.channel_lock.assert_called_with((CHAT_ID, THREAD))
    assert observed.get("locked_during_send") is True, "send-keys ran outside the channel lock"
    assert not lock.locked(), "lock leaked after the callback returned"


@pytest.mark.asyncio
async def test_send_keys_timeout_answers_stale_without_crash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_run(argv: list[str], *a: object, **k: object) -> object:
        if "send-keys" in argv:
            raise subprocess.TimeoutExpired(argv, tail_mod._TMUX_CMD_TIMEOUT_SEC)
        return SimpleNamespace(returncode=0, stdout="pane\n", stderr="")

    monkeypatch.setattr(tail_mod.subprocess, "run", fake_run)
    mgr, lock = _make_mgr()
    cb = FakeCallback(_cb("up"), _make_message())

    # Must not raise — a wedged tmux is a clean "stale" answer, not a crash.
    await handle_tail_callback(cb, mgr)  # type: ignore[arg-type]

    assert cb.answers and cb.answers[-1][1] is True, "timeout should show a stale alert"
    assert not lock.locked(), "lock must be released even on the timeout path"


@pytest.mark.asyncio
async def test_recovery_tail_runs_outside_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    mgr, lock = _make_mgr()

    def fake_run(argv: list[str], *a: object, **k: object) -> object:
        return SimpleNamespace(returncode=0, stdout="pane\n", stderr="")

    monkeypatch.setattr(tail_mod.subprocess, "run", fake_run)

    seen: dict[str, bool] = {}

    async def check_unlocked(_key: object) -> bool:
        # asyncio.Lock is not re-entrant: if the handler called this while still
        # holding the lock, a future lock-taking recovery path would self-wedge.
        seen["locked"] = lock.locked()
        return True

    mgr.ensure_recovery_tail = AsyncMock(side_effect=check_unlocked)

    # "ent" is in _RECOVERY_TAIL_ACTIONS, so the recovery tail fires.
    cb = FakeCallback(_cb("ent"), _make_message())
    await handle_tail_callback(cb, mgr)  # type: ignore[arg-type]

    mgr.ensure_recovery_tail.assert_awaited_once()
    assert seen.get("locked") is False, "recovery tail ran while the channel lock was held"


@pytest.mark.asyncio
async def test_edit_text_runs_outside_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    # The Telegram edit (a network round-trip with no timeout) must NOT run
    # under the channel lock — a stalled socket would otherwise pin the lock and
    # gag this channel's watchdog tick. Only the tmux I/O (send-keys + capture)
    # is serialised; the render happens after the lock releases.
    mgr, lock = _make_mgr()

    def fake_run(argv: list[str], *a: object, **k: object) -> object:
        return SimpleNamespace(returncode=0, stdout="pane\n", stderr="")

    monkeypatch.setattr(tail_mod.subprocess, "run", fake_run)

    seen: dict[str, bool] = {}
    msg = _make_message()

    async def fake_edit(*a: object, **k: object) -> None:
        seen["locked_during_edit"] = lock.locked()

    msg.edit_text = AsyncMock(side_effect=fake_edit)
    cb = FakeCallback(_cb("up"), msg)

    await handle_tail_callback(cb, mgr)  # type: ignore[arg-type]

    msg.edit_text.assert_awaited_once()
    assert seen.get("locked_during_edit") is False, "edit_text ran while holding the channel lock"


@pytest.mark.asyncio
async def test_nav_action_does_not_trigger_recovery_tail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mgr, _lock = _make_mgr()

    def fake_run(argv: list[str], *a: object, **k: object) -> object:
        return SimpleNamespace(returncode=0, stdout="pane\n", stderr="")

    monkeypatch.setattr(tail_mod.subprocess, "run", fake_run)

    # An arrow press is not a prompt submission — no recovery tail needed.
    cb = FakeCallback(_cb("up"), _make_message())
    await handle_tail_callback(cb, mgr)  # type: ignore[arg-type]

    mgr.ensure_recovery_tail.assert_not_awaited()
