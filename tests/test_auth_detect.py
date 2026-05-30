"""Tests for `tui.auth_detect` — 401 / login-modal pane detection (bug A)."""

from __future__ import annotations

from telegram_bot.core.tui.auth_detect import is_auth_error, is_login_modal

# Real prod coach pane, 2026-05-29 (verbatim error line CC emitted).
PROD_401_PANE = (
    "● знакомое ощущение — куча всего.\n"
    "❯ Доброе утро1\n"
    '  ⎿  Please run /login · API Error: 401 {"type":"error","error":'
    '{"type":"authentication_error","message":"Invalid authentication '
    'credentials"},"request_id":"req_011CbWVG7xydptEMi8rN9aHH"}\n'
    "❯ \n"
)

LOGIN_MODAL_PANE = (
    "  Login\n\n"
    "   Select login method:\n\n"
    "   ❯ 1. Claude account with subscription · Pro, Max, Team, or Enterprise\n"
    "     2. Anthropic Console account · API usage billing\n"
    "     3. 3rd-party platform · Amazon Bedrock, Microsoft Foundry, or Vertex AI\n\n"
    "  Esc to cancel\n"
)

IDLE_PANE = (
    "● Записал: сон, метрики, state.\n"
    "❯ давай теперь тестовый прогон утреннего чека\n"
    "────────────────────────────────────────\n"
)


class TestIsAuthError:
    def test_prod_401_pane(self) -> None:
        assert is_auth_error(PROD_401_PANE)

    def test_api_error_401(self) -> None:
        assert is_auth_error("something\n  API Error: 401 unauthorized\n")

    def test_invalid_credentials_message(self) -> None:
        assert is_auth_error("Error: Invalid authentication credentials")

    def test_quoted_json_key(self) -> None:
        assert is_auth_error('{"type":"authentication_error"}')

    def test_bare_login_hint_is_not_a_trigger(self) -> None:
        # The /login hint alone (no 401 / authentication_error) must NOT trip —
        # it can appear in prose or an echoed user message.
        assert not is_auth_error("tip: Please run /login if you get logged out")

    def test_false_on_idle(self) -> None:
        assert not is_auth_error(IDLE_PANE)

    def test_false_on_empty(self) -> None:
        assert not is_auth_error("")

    def test_false_on_plain_prose(self) -> None:
        # The bare word "authentication" must NOT trip the detector.
        assert not is_auth_error("let's discuss authentication and 401k plans")


class TestIsLoginModal:
    def test_login_modal_pane(self) -> None:
        assert is_login_modal(LOGIN_MODAL_PANE)

    def test_subscription_row(self) -> None:
        assert is_login_modal("   ❯ 1. Claude account with subscription · Max")

    def test_false_on_idle(self) -> None:
        assert not is_login_modal(IDLE_PANE)

    def test_false_on_empty(self) -> None:
        assert not is_login_modal("")

    def test_401_pane_is_not_login_modal(self) -> None:
        # A 401 in output is a different signal from the open dialog.
        assert not is_login_modal(PROD_401_PANE)
