"""Headless result streamer for recovery tails.

``send_streaming_response`` builds a per-call ``on_event`` bound to an incoming
aiogram ``Message`` (it calls ``message.answer`` and records reply-to-resume
ids against that message). Recovery tails have NO incoming message — they are
started by ``ensure_recovery_tail`` (the ``/tui`` path and the branch→branch
handoff bridge) and by the transcript watchdog. Without a wired
``_recovery_on_event_factory`` those tails are no-ops in production: the
factory is only ever set by ``resume_tails``, which the entrypoint does not
call.

This module provides the missing factory. Given a ``ChannelKey`` it returns an
``on_event`` that:

  * posts the agent's answer to the channel's ``(chat_id, thread_id)`` via
    ``Bot.send_message`` with the same HTML→plain fallback + chunking the live
    path uses (``send_html_with_fallback`` / ``split_html_message``). The
    answer is ``text`` events for claude (CC TUI emits no ``result_message``)
    and ``result_message`` for codex / Agent-Team — both are posted, matching
    ``streaming.py``'s ``_handle_text_event`` / ``_handle_result_message_event``;
  * records ``message_id → session_id`` via ``SessionManager.record_message``
    so a human reply to the agent's answer resolves back to its session
    (reply-to-resume parity with the live path's ``_record_tmux_message``);
  * clears ``_is_processing`` on the terminal event, mirroring
    ``send_stream``'s ``_on_event_with_processing`` — a recovery tail does not
    install that wrapper, so without this the flag set by ``send_direct``
    would stay True forever and the channel would read as "busy" indefinitely;
  * drops ``status`` / ``text`` events — recovery tails run headless and a
    topic must not be flooded with mid-run tool chatter.

It deliberately does NOT reuse ``LiveStatusBuffer`` or the ``_StreamCtx``
machinery: those assume an editable thinking-placeholder message that only
exists on the live request path.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, Protocol

from aiogram.enums import ParseMode

from telegram_bot.core.services.cc_events import StreamEvent
from telegram_bot.core.services.telegram_utils import send_html_with_fallback
from telegram_bot.core.types import ChannelKey
from telegram_bot.core.utils.telegram_html import split_html_message

if TYPE_CHECKING:
    from telegram_bot.core.services.claude import SessionManager
    from telegram_bot.core.services.tmux_manager import TmuxManager

logger = logging.getLogger(__name__)


class _BotLike(Protocol):
    """Minimal slice of aiogram ``Bot`` the streamer needs.

    Typed as a Protocol so tests can pass a lightweight fake without
    constructing a real ``Bot`` (which requires a token + network)."""

    async def send_message(
        self,
        chat_id: int,
        text: str,
        *,
        message_thread_id: int | None = ...,
        parse_mode: Any = ...,
    ) -> Any: ...


def build_recovery_on_event(
    *,
    bot: _BotLike,
    tmux_manager: TmuxManager,
    session_manager: SessionManager,
) -> Callable[[ChannelKey], Callable[[StreamEvent], Awaitable[None]]]:
    """Build the recovery ``on_event`` factory wired at startup.

    The returned factory matches the signature
    ``_recovery_on_event_factory`` expects:
    ``(ChannelKey) -> (StreamEvent) -> Awaitable[None]``.
    """

    def factory(channel_key: ChannelKey) -> Callable[[StreamEvent], Awaitable[None]]:
        chat_id, thread_id = channel_key

        async def _post(content: str) -> None:
            """Post `content` to the topic with HTML→plain fallback + chunking,
            recording each chunk's message_id for reply-to-resume."""
            # Snapshot once for reply-to-resume registration. Read from live
            # tmux state (authoritative for which engine produced the answer),
            # same source as the live path's _record_tmux_message.
            snapshot = tmux_manager.get_session_snapshot(channel_key)
            for chunk in split_html_message(content):

                async def _send_html(c: str = chunk) -> Any:
                    return await bot.send_message(
                        chat_id,
                        c,
                        message_thread_id=thread_id,
                        parse_mode=ParseMode.HTML,
                    )

                async def _send_plain(c: str = chunk) -> Any:
                    return await bot.send_message(chat_id, c, message_thread_id=thread_id)

                outcome = await send_html_with_fallback(
                    send_html=_send_html,
                    send_plain=_send_plain,
                    label=f"recovery_post {channel_key}",
                )
                if outcome.message_id is not None and snapshot is not None:
                    sid, provider, model = snapshot
                    session_manager.record_message(
                        outcome.message_id,
                        sid,
                        channel_key,
                        provider=provider,
                        model=model,
                    )
                if outcome.fatal:
                    # Bot blocked / removed from chat — stop, don't cascade.
                    break

        async def on_event(event: StreamEvent) -> None:
            # CRITICAL — what counts as "the answer" differs by engine, exactly
            # as the live path documents (streaming.py:_handle_text_event):
            #   * claude CC TUI transcript has NO result_message; the agent's
            #     answer arrives as `text` events (transcript.py:176-180).
            #   * codex / Agent-Team emit `result_message`.
            # The recovery streamer must post BOTH, or a claude cabinet (every
            # cabinet in this office) would receive the task and answer but the
            # answer would never reach the topic — a silent half-delivery.
            # `status` (tool-progress) is dropped so a headless tail does not
            # flood the topic; the bare `result` sentinel just clears the flag.
            if event.type == "result":
                tmux_manager.mark_idle(channel_key)
                return
            if event.type not in ("text", "result_message"):
                return  # status / unknown — drop

            content = event.content
            if not content.strip():
                if event.type == "result_message":
                    # Empty result_message is a terminal marker (codex): clear.
                    tmux_manager.mark_idle(channel_key)
                return

            await _post(content)

            # Clear the busy flag only on result_message (codex's terminal
            # event). For claude, `text` blocks stream with no end-of-response
            # marker (CC TUI emits none), so clearing per-text would flicker
            # the flag mid-answer; the run_recovery_tail finally backstop
            # clears it when the tail ends (idle-kill / tmux death / cancel).
            if event.type == "result_message":
                tmux_manager.mark_idle(channel_key)

        return on_event

    return factory
