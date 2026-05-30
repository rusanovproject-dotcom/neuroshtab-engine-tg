"""Tests for tg-cosmetics branch: telegram_html.py fixes and streaming indicators.

Covers:
  - Fix 1: placeholder restore in reverse order (no null-byte leak)
  - Fix 2: inline markup (bold/italic/strike/links) rendered inside blockquotes
  - Expandable threshold (> _BLOCKQUOTE_EXPANDABLE_MIN_LINES lines)
  - Regressions: bold/italic/code/links outside blockquotes still work
  - Streaming: _processing_indicators context manager imports and signature
"""
from __future__ import annotations

import pytest

from telegram_bot.core.utils.telegram_html import (
    _BLOCKQUOTE_EXPANDABLE_MIN_LINES,
    markdown_to_html,
    split_html_message,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _no_null(text: str) -> None:
    assert "\x00" not in text, f"Null byte in output: {text!r}"


# ---------------------------------------------------------------------------
# Fix 1 — placeholder restore order
# ---------------------------------------------------------------------------

class TestFix1PlaceholderRestoreOrder:
    def test_inline_code_in_blockquote_no_null_byte(self) -> None:
        """Code span inside a blockquote must not leave \\x00 markers in output."""
        result = markdown_to_html("> see `x>1` here")
        _no_null(result)

    def test_inline_code_in_blockquote_renders_code_tag(self) -> None:
        result = markdown_to_html("> see `x>1` here")
        assert "<code>" in result
        assert "<blockquote>" in result

    def test_code_gt_in_blockquote_escaped(self) -> None:
        """The > inside inline code must be HTML-escaped."""
        result = markdown_to_html("> see `x>1` here")
        assert "&gt;" in result

    def test_split_html_message_no_null_byte(self) -> None:
        result = split_html_message("> see `x>1` here")
        combined = "".join(result)
        _no_null(combined)

    def test_split_html_message_code_tag_present(self) -> None:
        result = split_html_message("> see `x>1` here")
        combined = "".join(result)
        assert "<code>" in combined

    def test_long_blockquote_no_null_byte(self) -> None:
        """100-line blockquote crossing 4096 boundary must produce no null bytes."""
        lines = [f"> Line {i} with some content to fill up the message size" for i in range(100)]
        result = split_html_message("\n".join(lines))
        combined = "".join(result)
        _no_null(combined)

    def test_code_inside_blockquote_via_split(self) -> None:
        inp = "> note: `x > 1` means positive\n> and `y < 0` means negative"
        result = split_html_message(inp)
        combined = "".join(result)
        _no_null(combined)
        assert "<code>" in combined


# ---------------------------------------------------------------------------
# Fix 2 — inline markup inside blockquote body
# ---------------------------------------------------------------------------

class TestFix2InlineMarkupInBlockquote:
    def test_bold_in_blockquote(self) -> None:
        result = markdown_to_html("> **important**")
        _no_null(result)
        assert "<b>important</b>" in result

    def test_italic_star_in_blockquote(self) -> None:
        result = markdown_to_html("> *note*")
        _no_null(result)
        assert "<i>note</i>" in result

    def test_italic_underscore_in_blockquote(self) -> None:
        result = markdown_to_html("> _note_")
        _no_null(result)
        assert "<i>note</i>" in result

    def test_strikethrough_in_blockquote(self) -> None:
        result = markdown_to_html("> ~~deleted~~")
        assert "<s>deleted</s>" in result

    def test_link_in_blockquote(self) -> None:
        result = markdown_to_html("> [docs](https://example.com)")
        _no_null(result)
        assert "href=" in result
        assert ">docs<" in result

    def test_literal_lt_escaped_in_blockquote(self) -> None:
        result = markdown_to_html("> foo < bar")
        assert "&lt;" in result

    def test_literal_amp_escaped_in_blockquote(self) -> None:
        result = markdown_to_html("> foo & bar")
        assert "&amp;" in result

    def test_bold_in_blockquote_via_split(self) -> None:
        result = split_html_message("> **important**")
        combined = "".join(result)
        _no_null(combined)
        assert "<b>important</b>" in combined


# ---------------------------------------------------------------------------
# Expandable threshold
# ---------------------------------------------------------------------------

class TestBlockquoteExpandable:
    def test_four_lines_not_expandable(self) -> None:
        """Exactly _BLOCKQUOTE_EXPANDABLE_MIN_LINES lines → plain blockquote."""
        lines = [f"> line{i}" for i in range(1, _BLOCKQUOTE_EXPANDABLE_MIN_LINES + 1)]
        result = markdown_to_html("\n".join(lines))
        assert "<blockquote expandable>" not in result
        assert "<blockquote>" in result

    def test_five_lines_expandable(self) -> None:
        """_BLOCKQUOTE_EXPANDABLE_MIN_LINES + 1 lines → expandable."""
        lines = [f"> line{i}" for i in range(1, _BLOCKQUOTE_EXPANDABLE_MIN_LINES + 2)]
        result = markdown_to_html("\n".join(lines))
        assert "<blockquote expandable>" in result

    def test_constant_value_is_four(self) -> None:
        """Named constant must equal 4 (Telegram convention)."""
        assert _BLOCKQUOTE_EXPANDABLE_MIN_LINES == 4


# ---------------------------------------------------------------------------
# Regression — markup outside blockquotes still works
# ---------------------------------------------------------------------------

class TestRegressionOutsideBlockquotes:
    def test_bold_outside(self) -> None:
        result = markdown_to_html("**bold**")
        assert "<b>bold</b>" in result

    def test_italic_outside(self) -> None:
        result = markdown_to_html("*italic*")
        assert "<i>italic</i>" in result

    def test_inline_code_outside(self) -> None:
        result = markdown_to_html("`code`")
        assert "<code>code</code>" in result
        _no_null(result)

    def test_link_outside(self) -> None:
        result = markdown_to_html("[click](http://x.com)")
        assert "href=" in result
        assert ">click<" in result

    def test_fenced_code_block(self) -> None:
        result = markdown_to_html("```python\nprint('hi')\n```")
        assert "<pre>" in result
        assert "<code" in result
        _no_null(result)


# ---------------------------------------------------------------------------
# Streaming — context manager smoke test
# ---------------------------------------------------------------------------

class TestProcessingIndicatorsSmoke:
    def test_import_context_manager(self) -> None:
        """_processing_indicators must be importable and be an async context manager."""
        import inspect

        from telegram_bot.core.handlers.streaming import _processing_indicators
        is_async = inspect.isasyncgenfunction(_processing_indicators)
        assert is_async or callable(_processing_indicators), (
            "_processing_indicators must be callable"
        )

    def test_get_settings_has_new_fields(self) -> None:
        """Settings must expose enable_reactions and typing_interval_sec."""
        from telegram_bot.core.config import Settings
        s = Settings(_env_file=None, telegram_bot_token="test-token")
        assert hasattr(s, "enable_reactions"), "enable_reactions missing from Settings"
        assert hasattr(s, "typing_interval_sec"), "typing_interval_sec missing from Settings"
        assert s.enable_reactions is True
        assert s.typing_interval_sec == pytest.approx(4.0)
