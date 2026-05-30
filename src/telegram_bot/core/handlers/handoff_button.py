"""Inline-button trigger for the branch→branch handoff bridge (trigger "d").

The dispatcher cabinet posts a menu in its topic — one inline button per
candidate target cabinet — by attaching ``reply_markup`` to its Telegram
``sendMessage`` (the Mac pipeline can do this directly via the Bot API; no
engine-side menu-posting or IPC is needed). Each button's ``callback_data`` is
``ho:<target_thread>:<transcript_id>``.

When a whitelisted human taps a button, ``AuthMiddleware`` lets the callback
through (a real human action — the one thing the engine accepts), and this
handler runs the handoff: resolve the target cabinet's cwd, confirm the
transcript file is present in that cabinet's ``inbox/`` (the Mac pipeline
rsyncs it there alongside posting the menu), build a short prompt that points
at the file (never inline the transcript — that bloats context and risks an
auto-compact modal), and hand it to ``HandoffBridge.deliver``.

The transcript is referenced by file, so a human reply to the agent's answer
resolves back to its session (reply-to-resume), and a large transcript never
hits the TUI input directly.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

from aiogram import F, Router
from aiogram.types import CallbackQuery

from telegram_bot.core.services.handoff import HandoffResult
from telegram_bot.core.types import ChannelKey

logger = logging.getLogger(__name__)

router = Router(name="handoff_button")

CALLBACK_PREFIX = "ho:"

# transcript_id is interpolated into a filesystem path (inbox/<id>.txt); a
# strict charset blocks path traversal (../) and separators even though the
# callback_data is built by the trusted Mac pipeline and only a whitelisted
# user can tap — defence in depth on a value that originates outside the engine.
_TRANSCRIPT_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")

# Short, human-facing acknowledgements per outcome (shown in the tap toast).
_RESULT_TOAST = {
    HandoffResult.DELIVERED: "📤 Передано в кабинет",
    HandoffResult.DUPLICATE: "Уже передавали — повтор пропущен",
    HandoffResult.MODAL_BLOCKED: "Кабинет занят диалогом — попробуй ещё раз",
    HandoffResult.SPAWN_FAILED: "Не удалось поднять кабинет",  # noqa: RUF001
}


def parse_handoff_callback(data: str | None) -> tuple[int, str] | None:
    """Parse ``ho:<target_thread>:<transcript_id>`` → (target_thread, transcript_id).

    We split only on the first colon, so the id may contain dashes/dots.
    Returns None on any malformed input: wrong prefix, non-int thread, empty
    id, or an id failing the path-safe charset (blocks ``/`` and ``..``)."""
    if not data or not data.startswith(CALLBACK_PREFIX):
        return None
    rest = data[len(CALLBACK_PREFIX) :]
    thread_str, sep, transcript_id = rest.partition(":")
    if not sep or not transcript_id:
        return None
    if not _TRANSCRIPT_ID_RE.match(transcript_id):
        return None
    try:
        target_thread = int(thread_str)
    except ValueError:
        return None
    return target_thread, transcript_id


def build_handoff_prompt(transcript_rel: str) -> str:
    """Short prompt that points the target agent at the transcript file.

    Deliberately generic — what "your work" means is defined by the target
    cabinet's own role (the content cabinet turns it into themes, etc.). The
    transcript is read from disk, never inlined."""
    return (
        f"Прочитай файл {transcript_rel} — это входящий транскрипт. "
        "Выполни по нему свою работу и кратко отчитайся в этом топике."
    )


def transcript_relpath(transcript_id: str) -> str:
    """Path of the transcript inside a cabinet's cwd, relative to that cwd."""
    return f"inbox/{transcript_id}.txt"


@router.callback_query(F.data.startswith(CALLBACK_PREFIX))
async def handle_handoff_button(callback: CallbackQuery, **data: object) -> None:
    """A tap on a handoff button → deliver the transcript task to the target
    cabinet and stream its answer back there.

    Dependencies are pulled from aiogram's workflow_data so this handler stays
    decoupled from __main__'s explicit wiring."""
    message = callback.message
    if message is None:
        await callback.answer()
        return

    parsed = parse_handoff_callback(callback.data)
    if parsed is None:
        await callback.answer()
        return
    target_thread, transcript_id = parsed

    bridge = data.get("handoff_bridge")
    topic_config = data.get("topic_config")
    if bridge is None or topic_config is None:
        # Misconfiguration (handler wired but bridge not constructed). Fail
        # loud to the tapper rather than silently.
        await callback.answer("Мост не настроен", show_alert=True)
        return

    target_settings = topic_config.get_topic(target_thread)  # type: ignore[attr-defined]
    target_cwd = target_settings.cwd
    if not target_cwd:
        await callback.answer("У кабинета не настроен мозг (cwd)", show_alert=True)  # noqa: RUF001
        return

    transcript_rel = transcript_relpath(transcript_id)
    if not (Path(target_cwd) / transcript_rel).is_file():
        # The Mac pipeline rsyncs the transcript into the target cabinet's
        # inbox alongside posting the menu. Missing file = fail loud, not a
        # silent half-delivery.
        await callback.answer("Транскрипт не найден в кабинете", show_alert=True)
        logger.warning(
            "Handoff transcript missing target_thread=%s cwd=%s rel=%s",
            target_thread,
            target_cwd,
            transcript_rel,
        )
        return

    target_key: ChannelKey = (message.chat.id, target_thread)
    prompt = build_handoff_prompt(transcript_rel)
    idempotency_key = f"{transcript_id}:{target_thread}"

    try:
        result = await bridge.deliver(  # type: ignore[attr-defined]
            target_key,
            prompt,
            idempotency_key=idempotency_key,
            source_msg=message,
        )
    except Exception:
        # The bridge maps known failures to HandoffResult, but an unexpected
        # error must still ACK the callback — otherwise the inline button
        # spins forever and the human re-taps blindly.
        logger.warning(
            "Handoff deliver raised key=%s target=%s", idempotency_key, target_key, exc_info=True
        )
        await callback.answer("Сбой передачи — посмотри логи", show_alert=True)
        return

    await callback.answer(_RESULT_TOAST.get(result, "Готово"))
    logger.info(
        "Handoff button result=%s key=%s target=%s",
        getattr(result, "value", result),
        idempotency_key,
        target_key,
    )
