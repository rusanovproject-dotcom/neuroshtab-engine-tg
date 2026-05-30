"""Tests for `services.agent_health` — runtime health marker (bug A)."""

from __future__ import annotations

from pathlib import Path

from telegram_bot.core.services import agent_health


def test_default_ok_when_no_file(tmp_path: Path) -> None:
    assert agent_health.read_health(tmp_path)["status"] == agent_health.STATUS_OK


def test_mark_unhealthy_roundtrip(tmp_path: Path) -> None:
    agent_health.mark_unhealthy(tmp_path, reason=agent_health.REASON_AUTH_ERROR, detail="cc-1-2")
    h = agent_health.read_health(tmp_path)
    assert h["status"] == agent_health.STATUS_UNHEALTHY
    assert h["reason"] == "auth_error"
    assert h["detail"] == "cc-1-2"
    assert isinstance(h["ts"], int)


def test_mark_healthy_clears(tmp_path: Path) -> None:
    agent_health.mark_unhealthy(tmp_path, reason="x")
    agent_health.mark_healthy(tmp_path)
    assert agent_health.read_health(tmp_path)["status"] == agent_health.STATUS_OK
    assert not agent_health.health_file(tmp_path).exists()


def test_mark_healthy_idempotent_when_missing(tmp_path: Path) -> None:
    # Must not raise when there is no marker to clear.
    agent_health.mark_healthy(tmp_path)


def test_no_secret_written(tmp_path: Path) -> None:
    agent_health.mark_unhealthy(tmp_path, reason=agent_health.REASON_AUTH_ERROR, detail="cc-1-2")
    body = agent_health.health_file(tmp_path).read_text(encoding="utf-8").lower()
    assert "token" not in body
    assert "credential" not in body


def test_corrupt_marker_reads_ok(tmp_path: Path) -> None:
    agent_health.health_file(tmp_path).write_text("{not valid json", encoding="utf-8")
    assert agent_health.read_health(tmp_path)["status"] == agent_health.STATUS_OK
