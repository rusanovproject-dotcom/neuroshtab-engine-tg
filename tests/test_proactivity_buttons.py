"""Tests for the proactivity layer: inline action buttons, brain.sh args,
and the bash loop-breaker. Pure-logic where possible; shell pieces are
exercised via subprocess against the real scripts in the repo."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from telegram_bot.core.handlers.action_buttons import (
    CALLBACK_PREFIX,
    ActionButtonConfig,
    action_buttons_keyboard,
    load_action_buttons,
    parse_action_buttons,
    parse_callback_index,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
BRAIN_SH = REPO_ROOT / "brain-tools" / "brain.sh"
LIB_SH = REPO_ROOT / "proactivity" / "lib.sh"


# --------------------------------------------------------------------------- #
# Action-button config parsing (pure)
# --------------------------------------------------------------------------- #
class TestParseActionButtons:
    def test_basic(self) -> None:
        cfg = parse_action_buttons(
            {
                "buttons": [
                    {"label": "🌅 утро", "text": "доброе утро"},
                    {"label": "🌙 вечер", "text": "вечерний чек"},
                ],
                "columns": 2,
            }
        )
        assert len(cfg.buttons) == 2
        assert cfg.buttons[0].label == "🌅 утро"
        assert cfg.buttons[0].text == "доброе утро"
        assert cfg.columns == 2

    def test_drops_malformed_entries(self) -> None:
        cfg = parse_action_buttons(
            {
                "buttons": [
                    {"label": "ok", "text": "fine"},
                    {"label": "no text"},
                    {"text": "no label"},
                    {"label": "", "text": "empty label"},
                    {"label": "blank", "text": "   "},
                    "not a dict",
                    {"label": 123, "text": "wrong type"},
                ]
            }
        )
        assert len(cfg.buttons) == 1
        assert cfg.buttons[0].label == "ok"

    def test_not_a_dict_returns_empty(self) -> None:
        assert parse_action_buttons("nope").buttons == ()
        assert parse_action_buttons(None).buttons == ()
        assert parse_action_buttons([1, 2]).buttons == ()

    def test_columns_clamped(self) -> None:
        assert parse_action_buttons({"buttons": [], "columns": 99}).columns == 4
        assert parse_action_buttons({"buttons": [], "columns": 0}).columns == 2
        assert parse_action_buttons({"buttons": [], "columns": "x"}).columns == 2

    def test_button_cap(self) -> None:
        many = {"buttons": [{"label": f"b{i}", "text": f"t{i}"} for i in range(50)]}
        assert len(parse_action_buttons(many).buttons) == 16

    def test_long_label_truncated(self) -> None:
        cfg = parse_action_buttons({"buttons": [{"label": "x" * 200, "text": "t"}]})
        assert len(cfg.buttons[0].label) <= 64
        assert cfg.buttons[0].label.endswith("…")


class TestKeyboard:
    def test_none_when_empty(self) -> None:
        assert action_buttons_keyboard(ActionButtonConfig(buttons=())) is None

    def test_callback_data_is_index(self) -> None:
        cfg = parse_action_buttons(
            {"buttons": [{"label": "a", "text": "x"}, {"label": "b", "text": "y"}], "columns": 1}
        )
        kb = action_buttons_keyboard(cfg)
        assert kb is not None
        # columns=1 -> two rows
        assert len(kb.inline_keyboard) == 2
        assert kb.inline_keyboard[0][0].callback_data == f"{CALLBACK_PREFIX}0"
        assert kb.inline_keyboard[1][0].callback_data == f"{CALLBACK_PREFIX}1"

    def test_columns_layout(self) -> None:
        cfg = parse_action_buttons(
            {"buttons": [{"label": str(i), "text": str(i)} for i in range(4)], "columns": 2}
        )
        kb = action_buttons_keyboard(cfg)
        assert kb is not None
        assert [len(r) for r in kb.inline_keyboard] == [2, 2]


class TestCallbackIndex:
    def test_valid(self) -> None:
        assert parse_callback_index("act:0") == 0
        assert parse_callback_index("act:12") == 12

    def test_invalid(self) -> None:
        assert parse_callback_index(None) is None
        assert parse_callback_index("") is None
        assert parse_callback_index("foo:1") is None
        assert parse_callback_index("act:") is None
        assert parse_callback_index("act:x") is None
        assert parse_callback_index("act:-1") is None  # isdigit() rejects sign


class TestLoadActionButtons:
    def test_missing_path_is_empty(self) -> None:
        assert load_action_buttons(None).buttons == ()
        assert load_action_buttons("/nonexistent/abc.json").buttons == ()

    def test_loads_file(self, tmp_path: Path) -> None:
        p = tmp_path / "action_buttons.json"
        p.write_text(
            json.dumps({"buttons": [{"label": "go", "text": "поехали"}]}, ensure_ascii=False),
            encoding="utf-8",
        )
        cfg = load_action_buttons(p)
        assert len(cfg.buttons) == 1
        assert cfg.buttons[0].text == "поехали"

    def test_bad_json_is_empty(self, tmp_path: Path) -> None:
        p = tmp_path / "broken.json"
        p.write_text("{not json", encoding="utf-8")
        assert load_action_buttons(p).buttons == ()


# --------------------------------------------------------------------------- #
# brain.sh argument handling (subprocess, no real graph traffic)
# --------------------------------------------------------------------------- #
@pytest.mark.skipif(not BRAIN_SH.exists(), reason="brain.sh not present")
class TestBrainShArgs:
    def _run(self, *args: str):
        return subprocess.run(
            ["bash", str(BRAIN_SH), *args],
            capture_output=True,
            text=True,
            timeout=20,
            env={"LIGHTRAG_URL": "http://127.0.0.1:1", "PATH": "/usr/bin:/bin"},
        )

    def test_help_lists_query_and_insert(self) -> None:
        r = self._run("--help")
        assert r.returncode == 0
        assert "query" in r.stdout
        assert "insert" in r.stdout
        assert "X-API-Key" in r.stdout

    def test_short_query_rejected(self) -> None:
        r = self._run("query", "ab")
        assert r.returncode == 1
        assert "3 characters" in r.stderr

    def test_unknown_command(self) -> None:
        r = self._run("frobnicate")
        assert r.returncode == 1

    def test_unreachable_graph_is_soft(self) -> None:
        # URL points at a dead port -> curl fails -> script exits 0 with a
        # human message, never crashing the calling agent.
        r = self._run("query", "valid question here", "hybrid")
        assert r.returncode == 0
        assert "unreachable" in r.stdout.lower() or "unexpected" in r.stdout.lower()


# --------------------------------------------------------------------------- #
# Bash loop-breaker (subprocess against proactivity/lib.sh)
# --------------------------------------------------------------------------- #
@pytest.mark.skipif(not LIB_SH.exists(), reason="lib.sh not present")
class TestLoopGuard:
    def _guard(self, tmp_path: Path, peer: str, depth: str, key: str):
        script = f"""
        set -euo pipefail
        export PROACTIVITY_STATE_DIR='{tmp_path}'
        export LOOP_MAX_DEPTH=3
        export LOOP_DEDUP_WINDOW_SEC=300
        . '{LIB_SH}'
        if loop_guard '{peer}' '{depth}' '{key}'; then echo PROCEED; else echo BREAK; fi
        """
        return subprocess.run(
            ["bash", "-c", script], capture_output=True, text=True, timeout=15
        )

    def test_depth_cap_breaks(self, tmp_path: Path) -> None:
        r = self._guard(tmp_path, "bot1", "3", "k1")
        assert "BREAK" in r.stdout

    def test_under_depth_proceeds(self, tmp_path: Path) -> None:
        r = self._guard(tmp_path, "bot1", "0", "k1")
        assert "PROCEED" in r.stdout

    def test_dedup_second_identical_breaks(self, tmp_path: Path) -> None:
        first = self._guard(tmp_path, "bot1", "0", "samekey")
        assert "PROCEED" in first.stdout
        second = self._guard(tmp_path, "bot1", "0", "samekey")
        assert "BREAK" in second.stdout


# --------------------------------------------------------------------------- #
# Router wiring: action_buttons_router must be imported AND registered in
# __main__, and the router must actually carry a callback handler for "act:".
# These guard against the wiring silently regressing (the handler is useless
# if the router is never included in the dispatcher).
# --------------------------------------------------------------------------- #
class TestRouterWiring:
    def test_main_imports_and_registers_router(self) -> None:
        source = (REPO_ROOT / "src" / "telegram_bot" / "__main__.py").read_text(
            encoding="utf-8"
        )
        assert "action_buttons import router as action_buttons_router" in source, (
            "action_buttons_router must be imported in __main__"
        )
        assert "include_router(action_buttons_router)" in source, (
            "action_buttons_router must be registered on the dispatcher"
        )

    def test_router_has_callback_handler(self) -> None:
        from telegram_bot.core.handlers.action_buttons import router

        # The router must expose at least one callback_query observer handler.
        handlers = router.callback_query.handlers
        assert handlers, "action_buttons router has no callback_query handler"
