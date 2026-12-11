import asyncio

import pytest
from voice_metrics_fixture import (
    counter_value,
    enable_voice_telemetry,
    gauge_value,
    histogram_count,
    histogram_sum,
)

from app import telemetry, voice_metrics


def test_histograms_are_seconds_with_the_1_2_bucket():
    assert isinstance(voice_metrics.SECONDS_BUCKETS, tuple)
    assert voice_metrics.SECONDS_BUCKETS[0] == 0.05
    assert 1.2 in voice_metrics.SECONDS_BUCKETS
    assert "voice.tts.first_pcm.duration" in voice_metrics.HISTOGRAM_NAMES


def test_record_and_read_a_histogram():
    _exporter, reader = enable_voice_telemetry()
    voice_metrics.record_duration("voice.tts.first_pcm.duration", 1.25)
    assert histogram_count(reader, "voice.tts.first_pcm.duration") == 1
    assert histogram_sum(reader, "voice.tts.first_pcm.duration") == pytest.approx(1.25)


def test_counter_labels_are_allowlisted_and_low_cardinality():
    _exporter, reader = enable_voice_telemetry()
    voice_metrics.increment("voice.provider.errors", provider="deepgram", stage="tts",
                            turn_id="t1", playback_id="p1")
    assert counter_value(reader, "voice.provider.errors", provider="deepgram", stage="tts") == 1
    # turn_id / playback_id are not metric labels and must never appear.
    data = reader.get_metrics_data()
    for rm in data.resource_metrics:
        for sm in rm.scope_metrics:
            for metric in sm.metrics:
                for dp in metric.data.data_points:
                    assert "turn_id" not in (dp.attributes or {})
                    assert "playback_id" not in (dp.attributes or {})


def test_disabled_telemetry_is_a_noop():
    telemetry.reset_telemetry_for_tests()
    voice_metrics.reset_voice_metrics_for_tests()
    voice_metrics.record_duration("voice.tts.first_pcm.duration", 0.5)  # must not raise
    voice_metrics.increment("voice.turn.completions")
    voice_metrics.set_gauge("voice.worker.active", 3)  # must not raise


def test_saturation_gauges_use_the_exact_dashboard_names():
    assert voice_metrics.GAUGE_NAMES == {
        "voice.worker.active",
        "voice.worker.capacity",
        "voice.sessions.active",
    }


def test_set_gauge_records_an_absolute_value():
    _exporter, reader = enable_voice_telemetry()
    voice_metrics.set_gauge("voice.worker.active", 2)
    assert gauge_value(reader, "voice.worker.active") == 2
    voice_metrics.set_gauge("voice.worker.active", 0)
    assert gauge_value(reader, "voice.worker.active") == 0


def test_unknown_gauge_name_is_dropped():
    _exporter, reader = enable_voice_telemetry()
    voice_metrics.set_gauge("voice.worker.sessions", 5)
    data = reader.get_metrics_data()
    names = {
        metric.name
        for rm in (data.resource_metrics if data else [])
        for sm in rm.scope_metrics
        for metric in sm.metrics
    }
    assert "voice.worker.sessions" not in names


def test_worker_publishes_active_and_capacity_gauges(monkeypatch):
    _exporter, reader = enable_voice_telemetry()
    from app.voice_worker import ActiveVoice, VoiceWorkerState

    state = VoiceWorkerState(engine=None)
    state.capacity = 2
    state._publish_saturation()
    assert gauge_value(reader, "voice.worker.capacity") == 2

    async def run():
        admitted = await state.admit(
            ActiveVoice(
                session_id="s1", workspace_id="w1", generation=1, guard=lambda: None
            )
        )
        assert admitted
        assert gauge_value(reader, "voice.worker.active") == 1
        assert gauge_value(reader, "voice.sessions.active") == 1
        await state.finish("s1")

    asyncio.run(run())
    assert gauge_value(reader, "voice.worker.active") == 0
    assert gauge_value(reader, "voice.sessions.active") == 0
