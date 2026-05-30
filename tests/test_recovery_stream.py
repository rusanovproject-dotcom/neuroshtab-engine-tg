"""Tests for the headless recovery result streamer (brick 2 of the handoff bridge).

Covers:
  - result_message → bot.send_message to the right (chat_id, thread_id)
  - reply-to-resume registration via session_manager.record_message
  - long content is chunked (split_html_message) into multiple sends
  - status / text events are dropped (no topic flooding)
  - _is_processing cleared on terminal events (result, result_message, empty)
  - HTML→plain fallback path on TelegramBadRequest
  - bot-blocked (fatal) stops further chunk sends
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError

from telegram_bot.core.handlers.recovery_stream import build_recovery_on_event
from telegram_bot.core.services.cc_events import StreamEvent

CHANNEL: tuple[int, int | None] = (-1003727003926, 6)


class FakeBot:
    """Records send_message calls; optionally fails per a scripted policy."""

    def __init__(self, fail: str | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self._fail = fail  # None | "badrequest_html" | "forbidden"
        self._next_id = 1000

    async def send_message(
        self,
        chat_id: int,
        text: str,
        *,
        message_thread_id: int | None = None,
        parse_mode: Any = None,
    ) -> Any:
        is_html = parse_mode is not None
        if self._fail == "forbidden":
            raise TelegramForbiddenError(method=None, message="bot was blocked")  # type: ignore[arg-type]
        if self._fail == "badrequest_html" and is_html:
            raise TelegramBadRequest(method=None, message="can't parse entities")  # type: ignore[arg-type]
        self.calls.append(
            {
                "chat_id": chat_id,
                "text": text,
                "thread_id": message_thread_id,
                "html": is_html,
            }
        )
        self._next_id += 1
        self.calls[-1]["message_id"] = self._next_id

        class _Sent:
            message_id = self._next_id

        return _Sent()


class FakeTmux:
    """Minimal stand-in: the busy-flag dict + the two read methods the
    factory calls."""

    def __init__(self, snapshot: tuple[str, str | None, str | None] | None) -> None:
        self._is_processing: dict[Any, bool] = {CHANNEL: True}
        self._snapshot = snapshot

    def mark_idle(self, channel_key: Any) -> None:
        self._is_processing[channel_key] = False

    def get_session_snapshot(self, channel_key: Any) -> tuple[str, str | None, str | None] | None:
        return self._snapshot


class FakeSessionManager:
    def __init__(self) -> None:
        self.recorded: list[dict[str, Any]] = []

    def record_message(
        self,
        message_id: int,
        session_id: str,
        channel_key: Any = None,
        *,
        provider: str | None = None,
        model: str | None = None,
        exec_mode: str | None = None,
    ) -> None:
        self.recorded.append(
            {
                "message_id": message_id,
                "session_id": session_id,
                "channel_key": channel_key,
                "provider": provider,
                "model": model,
            }
        )


def _build(fail: str | None = None, snapshot=("sess-abc", "claude", None)):
    bot = FakeBot(fail=fail)
    tmux = FakeTmux(snapshot=snapshot)
    sm = FakeSessionManager()
    factory = build_recovery_on_event(bot=bot, tmux_manager=tmux, session_manager=sm)
    on_event = factory(CHANNEL)
    return SimpleNamespace(bot=bot, tmux=tmux, sm=sm, on_event=on_event)


@pytest.mark.asyncio
async def test_result_message_posts_to_correct_topic() -> None:
    ctx = _build()
    await ctx.on_event(StreamEvent("result_message", "8 тем готовы"))
    assert len(ctx.bot.calls) == 1
    assert ctx.bot.calls[0]["chat_id"] == CHANNEL[0]
    assert ctx.bot.calls[0]["thread_id"] == CHANNEL[1]
    assert "8 тем готовы" in ctx.bot.calls[0]["text"]


@pytest.mark.asyncio
async def test_result_message_records_reply_to_resume() -> None:
    ctx = _build(snapshot=("sess-xyz", "claude", "opus"))
    await ctx.on_event(StreamEvent("result_message", "ответ"))
    assert len(ctx.sm.recorded) == 1
    rec = ctx.sm.recorded[0]
    assert rec["session_id"] == "sess-xyz"
    assert rec["channel_key"] == CHANNEL
    assert rec["provider"] == "claude"
    assert rec["model"] == "opus"
    assert rec["message_id"] == ctx.bot.calls[0]["message_id"]


@pytest.mark.asyncio
async def test_no_snapshot_skips_record_but_still_posts() -> None:
    ctx = _build(snapshot=None)
    await ctx.on_event(StreamEvent("result_message", "ответ без сессии"))
    assert len(ctx.bot.calls) == 1
    assert ctx.sm.recorded == []


@pytest.mark.asyncio
async def test_long_content_is_chunked() -> None:
    ctx = _build()
    # > 4096 chars forces split_html_message into multiple chunks.
    long_text = "строка контента " * 400
    await ctx.on_event(StreamEvent("result_message", long_text))
    assert len(ctx.bot.calls) >= 2
    # every chunk recorded for reply-to-resume
    assert len(ctx.sm.recorded) == len(ctx.bot.calls)


@pytest.mark.asyncio
async def test_status_event_dropped() -> None:
    ctx = _build()
    await ctx.on_event(StreamEvent("status", "🔧 Running tool…"))
    assert ctx.bot.calls == []
    # status is not terminal — busy flag untouched
    assert ctx.tmux._is_processing[CHANNEL] is True


@pytest.mark.asyncio
async def test_text_event_posts_the_claude_answer() -> None:
    """claude CC TUI emits its answer as `text` (no result_message), so the
    recovery streamer MUST post text events — else the answer never reaches
    the topic (the silent half-delivery the round-2 review caught)."""
    ctx = _build()
    await ctx.on_event(StreamEvent("text", "вот 8 тем для контента"))
    assert len(ctx.bot.calls) == 1
    assert ctx.bot.calls[0]["chat_id"] == CHANNEL[0]
    assert ctx.bot.calls[0]["thread_id"] == CHANNEL[1]
    assert "8 тем" in ctx.bot.calls[0]["text"]
    # records reply-to-resume just like result_message
    assert len(ctx.sm.recorded) == 1
    # text has no end-of-response marker → flag NOT cleared per-block (the
    # tail's finally backstop clears it when the tail ends).
    assert ctx.tmux._is_processing[CHANNEL] is True


@pytest.mark.asyncio
async def test_multiblock_text_all_posted_flag_untouched() -> None:
    ctx = _build()
    await ctx.on_event(StreamEvent("text", "блок 1"))
    await ctx.on_event(StreamEvent("text", "блок 2"))
    await ctx.on_event(StreamEvent("text", "блок 3"))
    assert len(ctx.bot.calls) == 3
    assert ctx.tmux._is_processing[CHANNEL] is True


@pytest.mark.asyncio
async def test_result_sentinel_clears_busy_flag() -> None:
    ctx = _build()
    await ctx.on_event(StreamEvent("result", ""))
    assert ctx.bot.calls == []
    assert ctx.tmux._is_processing[CHANNEL] is False


@pytest.mark.asyncio
async def test_result_message_clears_busy_flag() -> None:
    ctx = _build()
    await ctx.on_event(StreamEvent("result_message", "готово"))
    assert ctx.tmux._is_processing[CHANNEL] is False


@pytest.mark.asyncio
async def test_empty_result_message_clears_flag_no_post() -> None:
    ctx = _build()
    await ctx.on_event(StreamEvent("result_message", "   "))
    assert ctx.bot.calls == []
    assert ctx.tmux._is_processing[CHANNEL] is False


@pytest.mark.asyncio
async def test_html_badrequest_falls_back_to_plain() -> None:
    ctx = _build(fail="badrequest_html")
    await ctx.on_event(StreamEvent("result_message", "**bold** _ok_"))
    # one delivered call, via the plain fallback (html=False)
    assert len(ctx.bot.calls) == 1
    assert ctx.bot.calls[0]["html"] is False


@pytest.mark.asyncio
async def test_forbidden_stops_further_chunks() -> None:
    ctx = _build(fail="forbidden")
    long_text = "строка контента " * 400  # would be many chunks
    await ctx.on_event(StreamEvent("result_message", long_text))
    # bot blocked on first chunk → no recorded sends, loop broke, flag cleared
    assert ctx.bot.calls == []
    assert ctx.sm.recorded == []
    assert ctx.tmux._is_processing[CHANNEL] is False
