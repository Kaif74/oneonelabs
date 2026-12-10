import pytest

from app import telemetry, voice_metrics
from app.core.config import Settings
from voice_metrics_fixture import enable_voice_telemetry, histogram_count, histogram_sum, counter_value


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
