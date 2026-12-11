"""The shared Deepgram transport records one STT connect duration per session."""

import asyncio

from test_voice_turn_state import voice_session
from voice_metrics_fixture import enable_voice_telemetry, histogram_count

from app import telemetry


def test_stt_connect_duration_is_recorded_and_the_span_closes(monkeypatch):
    exporter, reader = enable_voice_telemetry()

    async def run():
        async with voice_session(monkeypatch, stt_model="nova-3"):
            pass

    asyncio.run(run())
    assert histogram_count(reader, "voice.stt.connect.duration") == 1
    # Span exports are batched; flush before asserting the span closed.
    telemetry.shutdown_telemetry(timeout_seconds=1)
    names = [s.name for s in exporter.get_finished_spans()]
    assert names.count("voice.stt") == 1
