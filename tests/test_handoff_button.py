"""Tests for the handoff inline-button trigger (trigger "d").

Covers:
  - callback parsing (valid, wrong prefix, non-int thread, empty id, dashes)
  - prompt + relpath builders
  - handler: missing transcript file → fail-loud toast, no bridge call
  - handler: present file → bridge.deliver called with right key/prompt/idkey
  - handler: target cwd unset → fail-loud, no bridge call
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from telegram_bot.core.handlers.handoff_button import (
    build_handoff_prompt,
    handle_handoff_button,
    parse_handoff_callback,
    transcript_relpath,
)
from telegram_bot.core.services.handoff import HandoffResult

CHAT_ID = -1003727003926
CONTENT_THREAD = 6


# --------------------------------------------------------------------------
# Pure parsers
# --------------------------------------------------------------------------


def test_parse_valid() -> None:
    assert parse_handoff_callback("ho:6:abc123") == (6, "abc123")


def test_parse_transcript_id_with_dashes_and_dots() -> None:
    assert parse_handoff_callback("ho:6:2026-05-30.zoom-1") == (6, "2026-05-30.zoom-1")


def test_parse_wrong_prefix() -> None:
    assert parse_handoff_callback("act:3") is None


def test_parse_non_int_thread() -> None:
    assert parse_handoff_callback("ho:x:abc") is None


def test_parse_empty_id() -> None:
    assert parse_handoff_callback("ho:6:") is None


def test_parse_rejects_path_traversal() -> None:
    assert parse_handoff_callback("ho:6:../../../../etc/passwd") is None
    assert parse_handoff_callback("ho:6:a/b") is None


def test_parse_none() -> None:
    assert parse_handoff_callback(None) is None


def test_relpath_and_prompt() -> None:
    assert transcript_relpath("abc") == "inbox/abc.txt"
    p = build_handoff_prompt("inbox/abc.txt")
    assert "inbox/abc.txt" in p
    assert "транскрипт" in p.lower()


# --------------------------------------------------------------------------
# Handler — fakes
# --------------------------------------------------------------------------


class FakeBridge:
    def __init__(self, result: HandoffResult = HandoffResult.DELIVERED) -> None:
        self.calls: list[dict[str, Any]] = []
        self._result = result

    async def deliver(self, target_key, prompt, *, idempotency_key, source_msg) -> HandoffResult:
        self.calls.append(
            {
                "target_key": target_key,
                "prompt": prompt,
                "idempotency_key": idempotency_key,
            }
        )
        return self._result


class FakeTopicConfig:
    def __init__(self, cwd: str | None) -> None:
        self._cwd = cwd

    def get_topic(self, thread_id: int) -> Any:
        return SimpleNamespace(cwd=self._cwd)


class FakeCallback:
    def __init__(self, data: str, chat_id: int = CHAT_ID) -> None:
        self.data = data
        self.message = SimpleNamespace(chat=SimpleNamespace(id=chat_id))
        self.answers: list[tuple[str | None, bool]] = []

    async def answer(self, text: str | None = None, show_alert: bool = False) -> None:
        self.answers.append((text, show_alert))


@pytest.mark.asyncio
async def test_handler_delivers_when_file_present(tmp_path: Path) -> None:
    cwd = tmp_path / "copywriter"
    (cwd / "inbox").mkdir(parents=True)
    (cwd / "inbox" / "tr1.txt").write_text("transcript body", encoding="utf-8")

    bridge = FakeBridge(HandoffResult.DELIVERED)
    tc = FakeTopicConfig(str(cwd))
    cb = FakeCallback(f"ho:{CONTENT_THREAD}:tr1")

    await handle_handoff_button(cb, handoff_bridge=bridge, topic_config=tc)  # type: ignore[arg-type]

    assert len(bridge.calls) == 1
    call = bridge.calls[0]
    assert call["target_key"] == (CHAT_ID, CONTENT_THREAD)
    assert call["idempotency_key"] == f"tr1:{CONTENT_THREAD}"
    assert "inbox/tr1.txt" in call["prompt"]
    # the tap toast reflects DELIVERED
    assert cb.answers and "Передано" in (cb.answers[-1][0] or "")


@pytest.mark.asyncio
async def test_handler_missing_file_fails_loud(tmp_path: Path) -> None:
    cwd = tmp_path / "copywriter"
    (cwd / "inbox").mkdir(parents=True)
    # no transcript file written
    bridge = FakeBridge()
    tc = FakeTopicConfig(str(cwd))
    cb = FakeCallback(f"ho:{CONTENT_THREAD}:missing")

    await handle_handoff_button(cb, handoff_bridge=bridge, topic_config=tc)  # type: ignore[arg-type]

    assert bridge.calls == []  # never delivered
    assert cb.answers and cb.answers[-1][1] is True  # show_alert
    assert "не найден" in (cb.answers[-1][0] or "")


@pytest.mark.asyncio
async def test_handler_no_cwd_fails_loud(tmp_path: Path) -> None:
    bridge = FakeBridge()
    tc = FakeTopicConfig(None)
    cb = FakeCallback(f"ho:{CONTENT_THREAD}:tr1")

    await handle_handoff_button(cb, handoff_bridge=bridge, topic_config=tc)  # type: ignore[arg-type]

    assert bridge.calls == []
    assert cb.answers and cb.answers[-1][1] is True


@pytest.mark.asyncio
async def test_handler_bad_callback_no_crash() -> None:
    bridge = FakeBridge()
    tc = FakeTopicConfig("/tmp")
    cb = FakeCallback("ho:bad")
    await handle_handoff_button(cb, handoff_bridge=bridge, topic_config=tc)  # type: ignore[arg-type]
    assert bridge.calls == []


class RaisingBridge:
    async def deliver(self, target_key, prompt, *, idempotency_key, source_msg):
        raise RuntimeError("tmux exploded")


@pytest.mark.asyncio
async def test_handler_deliver_exception_still_acks(tmp_path: Path) -> None:
    """If deliver raises, the callback must still be answered so the inline
    button does not spin forever (round-2 review finding)."""
    cwd = tmp_path / "copywriter"
    (cwd / "inbox").mkdir(parents=True)
    (cwd / "inbox" / "tr1.txt").write_text("x", encoding="utf-8")
    tc = FakeTopicConfig(str(cwd))
    cb = FakeCallback(f"ho:{CONTENT_THREAD}:tr1")
    await handle_handoff_button(cb, handoff_bridge=RaisingBridge(), topic_config=tc)  # type: ignore[arg-type]
    assert cb.answers and cb.answers[-1][1] is True  # show_alert error toast


@pytest.mark.asyncio
async def test_handler_duplicate_toast(tmp_path: Path) -> None:
    cwd = tmp_path / "copywriter"
    (cwd / "inbox").mkdir(parents=True)
    (cwd / "inbox" / "tr1.txt").write_text("x", encoding="utf-8")
    bridge = FakeBridge(HandoffResult.DUPLICATE)
    tc = FakeTopicConfig(str(cwd))
    cb = FakeCallback(f"ho:{CONTENT_THREAD}:tr1")
    await handle_handoff_button(cb, handoff_bridge=bridge, topic_config=tc)  # type: ignore[arg-type]
    assert len(bridge.calls) == 1
    assert "повтор" in (cb.answers[-1][0] or "").lower()
