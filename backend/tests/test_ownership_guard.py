"""Ownership guard instrumentation and the throttled input check."""

from __future__ import annotations

import time

import pytest

from app.runtime_stream import TurnCancelled
from app.voice_worker import OwnershipGuard


def test_input_check_is_cached_but_outbound_still_verifies(monkeypatch):
    calls: list[int] = []

    def verify(session_id, worker_id, generation):
        calls.append(generation)
        return True

    monkeypatch.setattr("app.voice_worker.verify_voice_session", verify)
    guard = OwnershipGuard(time.time() + 60, "s", "w", 1, input_cache_seconds=5.0)

    guard()
    assert len(calls) == 1

    guard.check_input()
    guard.check_input()
    guard.check_input()
    assert len(calls) == 1  # high-rate input frames reuse the cached owner

    guard()  # outbound send and commit always re-verify
    assert len(calls) == 2

    stats = guard.stats()
    assert stats["calls"] == 2
    assert stats["input_cached"] == 3
    assert stats["lookup_ms"] >= 0


def test_input_check_rejects_an_expired_lease(monkeypatch):
    monkeypatch.setattr(
        "app.voice_worker.verify_voice_session", lambda *args: True
    )
    guard = OwnershipGuard(time.time() - 1, "s", "w", 1)
    with pytest.raises(TurnCancelled):
        guard.check_input()
    assert guard.lost is True


def test_lost_ownership_is_not_cached(monkeypatch):
    monkeypatch.setattr(
        "app.voice_worker.verify_voice_session", lambda *args: False
    )
    guard = OwnershipGuard(time.time() + 60, "s", "w", 1)
    with pytest.raises(TurnCancelled):
        guard()
    with pytest.raises(TurnCancelled):
        guard.check_input()


def test_stale_generation_rejections_are_counted():
    guard = OwnershipGuard(time.time() + 60, "s", "w", 1)
    guard.note_stale_generation()
    guard.note_stale_generation()
    assert guard.stats()["stale_generation_rejections"] == 2
