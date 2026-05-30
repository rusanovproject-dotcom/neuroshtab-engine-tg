"""Tests for the branch→branch handoff bridge (brick 3).

Covers the adversarial-review gaps:
  - dedup: a repeated idempotency_key is skipped, no second delivery
  - modal-blocked: send_direct False → MODAL_BLOCKED, no tail, no dedup mark
    (so a retry after the human clears the modal can proceed)
  - spawn-failed: ensure_ready False → SPAWN_FAILED, no delivery
  - happy path: ensure_ready → send_direct → ensure_recovery_tail, dedup marked
  - race: two concurrent deliveries of the same key → exactly one DELIVERED,
    one DUPLICATE, send_direct called once
  - dedup persistence: a fresh bridge over the same file still dedups
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from telegram_bot.core.services.handoff import HandoffBridge, HandoffResult

TARGET: tuple[int, int | None] = (-1003727003926, 6)
KEY = "transcript-abc123:6"


class FakeTmux:
    def __init__(self, *, active: bool = True, delivered: bool = True) -> None:
        self._active = active
        self._delivered = delivered
        self.send_direct_calls: list[tuple[Any, str]] = []
        self.tail_calls: list[Any] = []

    def is_active(self, channel_key: Any) -> bool:
        return self._active

    async def send_direct_then_tail(self, channel_key: Any, prompt: str) -> bool:
        """Combined deliver + tail (real method holds the channel lock across
        both). Records the call; the tail is considered started only when the
        send actually delivered."""
        self.send_direct_calls.append((channel_key, prompt))
        self._active = True
        if self._delivered:
            self.tail_calls.append(channel_key)
        return self._delivered


def _ensure_ready_factory(
    result: bool = True, *, activates: FakeTmux | None = None, raises: bool = False
):
    async def ensure_ready(key, topic_config, tmux_manager, session_manager, source_msg) -> bool:
        if raises:
            raise OSError("tmux unavailable")
        if activates is not None and result:
            activates._active = True
        return result

    return ensure_ready


def _bridge(
    tmp_path: Path, tmux: FakeTmux, *, ready: bool = True, raises: bool = False
) -> HandoffBridge:
    return HandoffBridge(
        tmux_manager=tmux,
        topic_config=object(),
        session_manager=object(),
        ensure_ready=_ensure_ready_factory(ready, activates=tmux, raises=raises),
        dedup_path=tmp_path / "handoff_dedup.json",
    )


@pytest.mark.asyncio
async def test_happy_path_delivers_and_tails(tmp_path: Path) -> None:
    tmux = FakeTmux(active=True, delivered=True)
    bridge = _bridge(tmp_path, tmux)
    res = await bridge.deliver(
        TARGET, "прочитай файл inbox/x.txt", idempotency_key=KEY, source_msg=object()
    )
    assert res is HandoffResult.DELIVERED
    assert len(tmux.send_direct_calls) == 1
    assert tmux.send_direct_calls[0][0] == TARGET
    assert tmux.tail_calls == [TARGET]


@pytest.mark.asyncio
async def test_duplicate_key_skipped(tmp_path: Path) -> None:
    tmux = FakeTmux()
    bridge = _bridge(tmp_path, tmux)
    first = await bridge.deliver(TARGET, "p", idempotency_key=KEY, source_msg=object())
    second = await bridge.deliver(TARGET, "p", idempotency_key=KEY, source_msg=object())
    assert first is HandoffResult.DELIVERED
    assert second is HandoffResult.DUPLICATE
    # only the first actually delivered
    assert len(tmux.send_direct_calls) == 1


@pytest.mark.asyncio
async def test_modal_blocked_no_tail_no_dedup(tmp_path: Path) -> None:
    tmux = FakeTmux(active=True, delivered=False)
    bridge = _bridge(tmp_path, tmux)
    res = await bridge.deliver(TARGET, "p", idempotency_key=KEY, source_msg=object())
    assert res is HandoffResult.MODAL_BLOCKED
    assert tmux.tail_calls == []  # no visibility tail on a blocked send
    # not marked → a retry after the modal clears can proceed
    tmux2 = FakeTmux(active=True, delivered=True)
    # reuse the same dedup file
    bridge2 = _bridge(tmp_path, tmux2)
    retry = await bridge2.deliver(TARGET, "p", idempotency_key=KEY, source_msg=object())
    assert retry is HandoffResult.DELIVERED


@pytest.mark.asyncio
async def test_spawn_failed_no_delivery(tmp_path: Path) -> None:
    tmux = FakeTmux(active=False, delivered=True)
    bridge = _bridge(tmp_path, tmux, ready=False)
    res = await bridge.deliver(TARGET, "p", idempotency_key=KEY, source_msg=object())
    assert res is HandoffResult.SPAWN_FAILED
    assert tmux.send_direct_calls == []
    assert tmux.tail_calls == []


@pytest.mark.asyncio
async def test_ensure_ready_exception_maps_to_spawn_failed(tmp_path: Path) -> None:
    """A non-RuntimeError from the lazy-start must not escape the bridge; it
    becomes SPAWN_FAILED so the trigger layer can show a concrete error."""
    tmux = FakeTmux(active=False, delivered=True)
    bridge = _bridge(tmp_path, tmux, raises=True)
    res = await bridge.deliver(TARGET, "p", idempotency_key=KEY, source_msg=object())
    assert res is HandoffResult.SPAWN_FAILED
    assert tmux.send_direct_calls == []
    # not marked → a later retry can proceed
    assert not bridge._dedup.seen(KEY)


@pytest.mark.asyncio
async def test_concurrent_same_key_delivers_once(tmp_path: Path) -> None:
    tmux = FakeTmux(active=True, delivered=True)
    bridge = _bridge(tmp_path, tmux)
    results = await asyncio.gather(
        bridge.deliver(TARGET, "p", idempotency_key=KEY, source_msg=object()),
        bridge.deliver(TARGET, "p", idempotency_key=KEY, source_msg=object()),
    )
    assert sorted(r.value for r in results) == ["delivered", "duplicate"]
    assert len(tmux.send_direct_calls) == 1


@pytest.mark.asyncio
async def test_dedup_persists_across_bridges(tmp_path: Path) -> None:
    tmux = FakeTmux()
    bridge = _bridge(tmp_path, tmux)
    await bridge.deliver(TARGET, "p", idempotency_key=KEY, source_msg=object())
    # a brand-new bridge instance reading the same file must still dedup
    tmux2 = FakeTmux()
    bridge2 = _bridge(tmp_path, tmux2)
    res = await bridge2.deliver(TARGET, "p", idempotency_key=KEY, source_msg=object())
    assert res is HandoffResult.DUPLICATE
    assert tmux2.send_direct_calls == []
