"""Branch→branch handoff bridge (brick 3).

Delivers a task from one forum topic (e.g. the dispatcher cabinet) into the
LIVE Claude session of another topic (e.g. the content cabinet) AND makes the
agent's answer visible back in that target topic.

Delivery uses the engine's own ``send_direct`` (modal-guard + per-channel lock
+ Enter-retry) — NOT a raw tmux inject, which would bypass those guards and
risk confirming a 401/auto-compact/trust modal with a blind Enter. Visibility
reuses ``ensure_recovery_tail`` (brick 2 wired its factory at startup), so the
result_message streams into the target topic through the same path the live
handler uses.

What this module deliberately does NOT do:
  * place transcript files / build the prompt — the caller does that (a large
    transcript must be dropped as a file in the target brain's cwd and the
    prompt kept short, "read file X", to avoid context bloat + auto-compact);
  * decide WHO triggers a handoff — that is the trigger layer (an inline
    button in the dispatcher topic, an MCP tool, etc.).

It is a thin, deterministic orchestration over methods that already carry the
production safety guarantees, plus idempotency so a re-delivered transcript
does not duplicate the task.
"""

from __future__ import annotations

import asyncio
import enum
import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from telegram_bot.core.types import ChannelKey

if TYPE_CHECKING:
    from aiogram.types import Message

    from telegram_bot.core.services.claude import SessionManager
    from telegram_bot.core.services.tmux_manager import TmuxManager
    from telegram_bot.core.services.topic_config import TopicConfig

logger = logging.getLogger(__name__)


class HandoffResult(enum.Enum):
    """Outcome of a handoff delivery attempt."""

    DELIVERED = "delivered"
    DUPLICATE = "duplicate"  # idempotency_key already processed — skipped
    MODAL_BLOCKED = "modal_blocked"  # send_direct hit a modal; alert posted
    SPAWN_FAILED = "spawn_failed"  # target session could not be started


class _EnsureReady(Protocol):
    """The lazy-start used to bring a dormant target session up.

    Injected (rather than imported) so the bridge stays decoupled from the
    handlers layer and is trivially testable. In production this is
    ``handlers.streaming.ensure_exec_mode_ready``."""

    async def __call__(
        self,
        key: ChannelKey,
        topic_config: TopicConfig,
        tmux_manager: TmuxManager,
        session_manager: SessionManager,
        source_msg: Message,
    ) -> bool: ...


class _DedupStore:
    """Tiny JSON-backed set of processed idempotency keys, persisted on disk.

    A handoff must not re-run if the same transcript is delivered twice (watcher
    retry, double tap on the inline button, bot restart mid-flight). The set is
    loaded once and rewritten on every mark — the volume is small (one entry per
    handoff) and durability across restarts matters more than write cost."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._keys: set[str] = self._load()

    def _load(self) -> set[str]:
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return set()
        if isinstance(raw, list):
            return {str(k) for k in raw}
        return set()

    def seen(self, key: str) -> bool:
        return key in self._keys

    def mark(self, key: str) -> None:
        if key in self._keys:
            return
        self._keys.add(key)
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._path.write_text(
                json.dumps(sorted(self._keys), ensure_ascii=False),
                encoding="utf-8",
            )
        except OSError:
            # Persisting failed (disk full, perms): keep the in-memory guard so
            # this process still dedups; a restart may re-process, which the
            # caller's own logging will surface. Never fatal to a delivery.
            logger.warning("Handoff dedup persist failed path=%s", self._path, exc_info=True)


class HandoffBridge:
    """Orchestrates one branch→branch delivery."""

    def __init__(
        self,
        *,
        tmux_manager: TmuxManager,
        topic_config: TopicConfig,
        session_manager: SessionManager,
        ensure_ready: _EnsureReady,
        dedup_path: Path,
    ) -> None:
        self._tmux = tmux_manager
        self._topic_config = topic_config
        self._session_manager = session_manager
        self._ensure_ready = ensure_ready
        self._dedup = _DedupStore(dedup_path)
        # Per-key lock makes the dedup check-and-mark atomic. send_direct's
        # per-channel lock serializes delivery to a channel, but the dedup
        # check happens BEFORE it — without this, two rapid triggers (a
        # double-tapped inline button, a watcher retry) would both pass
        # seen()==False and inject the task twice.
        self._key_locks: dict[str, asyncio.Lock] = {}

    async def deliver(
        self,
        target_key: ChannelKey,
        prompt: str,
        *,
        idempotency_key: str,
        source_msg: Message,
    ) -> HandoffResult:
        """Deliver ``prompt`` to ``target_key``'s live session and stream the
        result back into that topic.

        ``source_msg`` is the message that triggered the handoff (e.g. the
        inline-button message in the dispatcher topic); the lazy-start uses it
        only to surface a spawn/engine error back to a human. ``idempotency_key``
        is typically ``f"{transcript_id}:{target_thread}"``.
        """
        lock = self._key_locks.setdefault(idempotency_key, asyncio.Lock())
        async with lock:
            return await self._deliver_locked(
                target_key, prompt, idempotency_key=idempotency_key, source_msg=source_msg
            )

    async def _deliver_locked(
        self,
        target_key: ChannelKey,
        prompt: str,
        *,
        idempotency_key: str,
        source_msg: Message,
    ) -> HandoffResult:
        if self._dedup.seen(idempotency_key):
            logger.info(
                "Handoff skipped (duplicate) key=%s target=%s",
                idempotency_key,
                target_key,
            )
            return HandoffResult.DUPLICATE

        # 1. Ensure the target session is alive. Internal call — it does not go
        #    through AuthMiddleware (which gates only inbound Telegram updates),
        #    so the bridge can raise a dormant session that a bot-authored
        #    message never could. start_session awaits TUI readiness (30s) and
        #    kills on timeout; a startup modal leaves it probe-blocked, which
        #    send_direct's modal-guard catches in step 2.
        #    Guarded: the lazy-start returns False on RuntimeError, but a
        #    non-RuntimeError (tmux missing, OSError on session_dir) would
        #    otherwise escape the bridge as an unhandled exception — the
        #    trigger layer would then show the human nothing. Map any failure
        #    to SPAWN_FAILED so the caller can surface a concrete error.
        try:
            ready = await self._ensure_ready(
                target_key,
                self._topic_config,
                self._tmux,
                self._session_manager,
                source_msg,
            )
        except Exception:
            logger.warning(
                "Handoff ensure-ready raised key=%s target=%s",
                idempotency_key,
                target_key,
                exc_info=True,
            )
            return HandoffResult.SPAWN_FAILED
        if not ready or not self._tmux.is_active(target_key):
            logger.warning("Handoff target not ready key=%s target=%s", idempotency_key, target_key)
            return HandoffResult.SPAWN_FAILED

        # 2. Deliver via the guarded path AND start the visibility tail under a
        #    single hold of the channel lock (send_direct_then_tail). Holding
        #    the lock across both closes the race where a human message on the
        #    target topic interleaves between delivery and tail-start and the
        #    answer is mis-attributed. On False the modal alert was already
        #    posted; do NOT mark dedup so a retry after the human clears the
        #    modal can proceed.
        delivered = await self._tmux.send_direct_then_tail(target_key, prompt)
        if not delivered:
            logger.warning(
                "Handoff delivery blocked (modal) key=%s target=%s",
                idempotency_key,
                target_key,
            )
            return HandoffResult.MODAL_BLOCKED

        # 3. Only now record the key — delivery succeeded.
        self._dedup.mark(idempotency_key)
        logger.info("Handoff delivered key=%s target=%s", idempotency_key, target_key)
        return HandoffResult.DELIVERED
