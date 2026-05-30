"""Inline action buttons — cosmetics priority #1.

Problem this solves
-------------------
Slash commands typed by the user (``/evening``, ``/morning`` …) are swallowed
by the Claude-Code TUI running inside tmux and break the chat. So instead of
asking the user to type a slash, we render **inline buttons** under bot
messages. Pressing a button fires a ``callback_query`` whose ``callback_data``
points at a configured entry; the handler then injects the entry's **TEXT**
(e.g. ``"вечерний чек"``) into the session through the *exact same path a real
text message uses* — ``send_to_tmux_if_active`` first, then ``enqueue_prompt``.
No slash ever reaches the TUI. This is the "button -> callback -> TEXT" mechanic
from the cosmetics doc.

Config (per agent, NOT hardcoded)
---------------------------------
Buttons are declared in a JSON file (default ``action_buttons.json`` next to
the agent's ``topic_config.json``; path overridable via env
``ACTION_BUTTONS_PATH``). Shape::

    {
      "buttons": [
        {"label": "🌅 утро",   "text": "доброе утро, давай утреннее шоу"},
        {"label": "🌙 вечер",  "text": "вечерний чек, подведём итоги"},
        {"label": "🧠 глубже", "text": "давай глубокую сессию"},
        {"label": "📝 capture","text": "запиши это"}
      ],
      "columns": 2
    }

``label`` is what the user sees; ``text`` is what gets injected verbatim. The
callback_data carries only a stable index (``act:<n>``) so it stays well under
Telegram's 64-byte limit regardless of label/text length.

Integration (one line, documented — not auto-wired)
----------------------------------------------------
This module is self-contained and does NOT modify existing handlers, so the
48-test surface is untouched. To activate, add in ``__main__.py`` next to the
other ``include_router`` calls::

    from telegram_bot.core.handlers.action_buttons import router as action_buttons_router
    dp.include_router(action_buttons_router)

and (optionally) attach ``action_buttons_keyboard(load_action_buttons(path))``
to outgoing proactive/welcome messages. ``path`` resolves from
``ACTION_BUTTONS_PATH`` or ``<dir of topic_config.json>/action_buttons.json``.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path

from aiogram import F, Router
from aiogram.types import (
    CallbackQuery,
    InaccessibleMessage,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from telegram_bot.core.types import ChannelKey

logger = logging.getLogger(__name__)

router = Router(name="action_buttons")

CALLBACK_PREFIX = "act:"
_TELEGRAM_BUTTON_TEXT_LIMIT = 64
_MAX_BUTTONS = 16  # sanity cap; Telegram allows more but a coach needs a few


@dataclass(frozen=True)
class ActionButton:
    """One configured button: visible label + text injected on press."""

    label: str
    text: str


@dataclass(frozen=True)
class ActionButtonConfig:
    """Parsed button config for one agent."""

    buttons: tuple[ActionButton, ...]
    columns: int = 2

    def get(self, index: int) -> ActionButton | None:
        if 0 <= index < len(self.buttons):
            return self.buttons[index]
        return None


def parse_action_buttons(raw: object) -> ActionButtonConfig:
    """Pure parser: dict/JSON-shaped object -> ActionButtonConfig.

    Tolerant: ignores malformed entries (missing label/text, wrong types),
    truncates over-long labels, clamps columns to 1..4, caps button count.
    Never raises on bad input — returns an empty config instead, so a typo in
    the agent's JSON can't crash the bot.
    """
    if not isinstance(raw, dict):
        return ActionButtonConfig(buttons=())
    items = raw.get("buttons")
    if not isinstance(items, list):
        return ActionButtonConfig(buttons=())

    parsed: list[ActionButton] = []
    for entry in items:
        if not isinstance(entry, dict):
            continue
        label = entry.get("label")
        text = entry.get("text")
        if not isinstance(label, str) or not isinstance(text, str):
            continue
        label = label.strip()
        text = text.strip()
        if not label or not text:
            continue
        if len(label) > _TELEGRAM_BUTTON_TEXT_LIMIT:
            label = label[: _TELEGRAM_BUTTON_TEXT_LIMIT - 1].rstrip() + "…"
        parsed.append(ActionButton(label=label, text=text))
        if len(parsed) >= _MAX_BUTTONS:
            break

    columns = raw.get("columns", 2)
    if not isinstance(columns, int) or columns < 1:
        columns = 2
    columns = min(columns, 4)
    return ActionButtonConfig(buttons=tuple(parsed), columns=columns)


def load_action_buttons(path: str | os.PathLike[str] | None) -> ActionButtonConfig:
    """Load + parse the agent's button config file. Missing file -> empty."""
    if path is None:
        path = os.environ.get("ACTION_BUTTONS_PATH")
    if not path:
        return ActionButtonConfig(buttons=())
    p = Path(path)
    if not p.is_file():
        return ActionButtonConfig(buttons=())
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        logger.warning("action_buttons: failed to read/parse %s", p, exc_info=True)
        return ActionButtonConfig(buttons=())
    return parse_action_buttons(raw)


def action_buttons_keyboard(config: ActionButtonConfig) -> InlineKeyboardMarkup | None:
    """Build the inline keyboard. None if no buttons configured."""
    if not config.buttons:
        return None
    rows: list[list[InlineKeyboardButton]] = []
    row: list[InlineKeyboardButton] = []
    for idx, btn in enumerate(config.buttons):
        row.append(
            InlineKeyboardButton(text=btn.label, callback_data=f"{CALLBACK_PREFIX}{idx}")
        )
        if len(row) >= config.columns:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    return InlineKeyboardMarkup(inline_keyboard=rows)


def parse_callback_index(data: str | None) -> int | None:
    """``act:3`` -> 3. Anything malformed -> None."""
    if not data or not data.startswith(CALLBACK_PREFIX):
        return None
    tail = data[len(CALLBACK_PREFIX) :]
    if not tail.isdigit():
        return None
    return int(tail)


def _callback_channel_key(message: Message | InaccessibleMessage) -> ChannelKey:
    thread_id = getattr(message, "message_thread_id", None)
    return (message.chat.id, thread_id)


@router.callback_query(F.data.startswith(CALLBACK_PREFIX))
async def handle_action_button(callback: CallbackQuery, **data: object) -> None:
    """Button press -> inject the configured TEXT into the session.

    Reuses the engine's text path so the agent reacts to a button exactly as
    if the user had typed the text: try the live tmux session first
    (send_to_tmux_if_active), otherwise enqueue. Never sends a slash.

    Dependencies are pulled from aiogram's workflow_data (``**data``) so this
    handler stays decoupled from __main__'s explicit signatures.
    """
    # Imported lazily to avoid import cycles and keep this module test-friendly
    # (the pure parsing functions above import nothing heavy).
    from telegram_bot.core.handlers._dispatch import enqueue_prompt
    from telegram_bot.core.handlers.streaming import (
        ensure_exec_mode_ready,
        send_to_tmux_if_active,
    )

    message = callback.message
    if message is None:
        await callback.answer()
        return

    index = parse_callback_index(callback.data)
    settings = data.get("settings")
    abuttons_path = os.environ.get("ACTION_BUTTONS_PATH")
    if not abuttons_path and settings is not None:
        topic_path = getattr(settings, "topic_config_path", None)
        if topic_path:
            abuttons_path = str(Path(topic_path).with_name("action_buttons.json"))
    config = load_action_buttons(abuttons_path)
    btn = config.get(index) if index is not None else None
    if btn is None:
        await callback.answer()
        return

    key = _callback_channel_key(message)
    tmux_manager = data["tmux_manager"]
    topic_config = data["topic_config"]
    session_manager = data["session_manager"]
    message_queue = data["message_queue"]

    await callback.answer(btn.label)

    # Mirror text.py: make sure the exec mode is ready, then prefer the live
    # tmux session, else enqueue. We pass the bot message as the source.
    if not await ensure_exec_mode_ready(  # type: ignore[arg-type]
        key, topic_config, tmux_manager, session_manager, message
    ):
        return
    if await send_to_tmux_if_active(key, btn.text, message, tmux_manager):  # type: ignore[arg-type]
        return
    enqueue_prompt(
        key,
        btn.text,
        message,  # type: ignore[arg-type]
        message_queue,
        tmux_manager,
        target_session_id=None,
        inject_reply_if_no_target=False,
    )
