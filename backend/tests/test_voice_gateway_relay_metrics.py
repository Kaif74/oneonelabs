"""Gateway handshake carries a bounded channel and counts relay outcomes."""

import asyncio

from test_voice_gateway_tracing import FakeBrowser
from voice_metrics_fixture import counter_value, enable_voice_telemetry

from app.core.config import get_settings


def test_handshake_header_carries_a_bounded_channel(monkeypatch):
    monkeypatch.setenv("ONEONE_VOICE_WORKER_SECRET", "test-voice-secret")
    get_settings.cache_clear()
    from app.voice_gateway import _handshake_headers

    headers = _handshake_headers(
        get_settings(), proof="p", output_rate=16000, context=None, channel="carrier"
    )
    assert headers["X-OneOne-Channel"] == "carrier"
    # Default stays compatible with older callers.
    default = _handshake_headers(
        get_settings(), proof="p", output_rate=16000, context=None
    )
    assert default["X-OneOne-Channel"] == "worker_preview"
    # An unknown channel is never allowed to grow the label set.
    unknown = _handshake_headers(
        get_settings(), proof="p", output_rate=16000, context=None, channel="bogus"
    )
    assert unknown["X-OneOne-Channel"] == "worker_preview"


class _Worker:
    worker_id = "w1"
    draining = False
    active = 0
    capacity = 1


class _Second(_Worker):
    worker_id = "w2"


class _Admission:
    worker_id = "w1"
    generation = 1
    url = "ws://unused"


def _install_failing_relay(monkeypatch):
    monkeypatch.setenv("ONEONE_VOICE_WORKER_SECRET", "test-voice-secret")
    get_settings.cache_clear()
    monkeypatch.setattr(
        "app.voice_gateway.list_workers", lambda **kw: [_Worker(), _Second()]
    )
    monkeypatch.setattr(
        "app.voice_gateway.admit_voice_session", lambda *a, **k: _Admission()
    )
    monkeypatch.setattr("app.voice_gateway.sign_assignment", lambda *a, **k: "proof")
    monkeypatch.setattr("app.voice_gateway.bind_assignment", lambda *a, **k: None)
    monkeypatch.setattr("app.voice_gateway.generation_floor", lambda *a, **k: 1)
    monkeypatch.setattr("app.voice_gateway.release_voice_session", lambda *a, **k: None)

    def connect(*_args, **_kwargs):
        raise OSError("down")

    monkeypatch.setattr("app.voice_gateway.connect", connect)


async def _drive_failing_relay(monkeypatch):
    from app.voice_gateway import relay_voice_session

    _install_failing_relay(monkeypatch)
    await relay_voice_session(FakeBrowser(), None, "s1", "ws1")


def test_retried_relay_attempts_count_reconnects(monkeypatch):
    _exporter, reader = enable_voice_telemetry()
    asyncio.run(_drive_failing_relay(monkeypatch))
    assert (
        counter_value(reader, "voice.relay.reconnects", outcome="connect_failed") >= 1
    )
    # Retries reuse the admitted assignment; the outcome is counted once.
    assert counter_value(reader, "voice.worker.admissions", outcome="admitted") == 1
