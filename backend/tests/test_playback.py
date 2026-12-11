"""Playback identity and acknowledgment tests.

Each spoken reply gets a distinct playback id. The browser (or carrier adapter)
reports ``finished`` when the last scheduled source ended and ``cleared`` when
playback stopped early. Acknowledgments are accepted once; duplicates, unknown
ids and stale ids are ignored so a delayed report cannot affect a later reply.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from pydantic import ValidationError

from app.playback import CLEARED, FINISHED, PlaybackTracker
from app.voice_protocol import (
    AudioCompleted,
    AudioInterrupted,
    AudioReady,
    AudioStarted,
    PlaybackAck,
    VoiceProtocolError,
    command_payload,
    event_to_message,
    message_to_event,
    parse_message,
    playback_summary_from_command,
)

# Spec §5 example, reused by the round-trip and rejection tests.
_SUMMARY = {
    "playback_id": "reply-1",
    "turn_id": "t3",
    "status": "drained",
    "engine": "worklet",
    "sample_rate": 48000,
    "first_render_ms": 128.4,
    "engine_seconds": 4.21,
    "underruns": 2,
    "underrun_ms": 140,
    "dropped_samples": 0,
    "queue_depth_samples": 0,
    "timing_source": "aligned",
    "capture_end_ms": 4120.5,
}


def test_successive_replies_get_distinct_playback_ids():
    tracker = PlaybackTracker()
    first = tracker.begin()
    assert first == "pb1"
    tracker.finish_current()
    second = tracker.begin()
    assert second == "pb2"
    assert first != second


def test_duplicate_unknown_and_invalid_acks_are_ignored():
    tracker = PlaybackTracker()
    playback_id = tracker.begin()

    assert tracker.confirm(playback_id, FINISHED) is True
    assert tracker.confirm(playback_id, CLEARED) is False
    assert tracker.confirm(playback_id, FINISHED) is False
    assert tracker.confirm("pb999", FINISHED) is False
    assert tracker.confirm(playback_id, "bogus") is False


def test_ack_report_keeps_played_and_interruption_position():
    tracker = PlaybackTracker()
    playback_id = tracker.begin()
    assert tracker.confirm(
        playback_id,
        CLEARED,
        played_ms=1450,
        position_ms=1400,
    )
    report = tracker.report(playback_id)
    assert report is not None
    assert report.status == CLEARED
    assert report.played_ms == 1450
    assert report.position_ms == 1400
    assert tracker.report("pb404") is None


def test_terminal_wait_accepts_finished_or_cleared():
    async def run():
        tracker = PlaybackTracker()
        playback_id = tracker.begin()
        tracker.finish_current()
        tracker.expect_terminal(playback_id)
        assert tracker.confirm(playback_id, CLEARED) is True
        assert await tracker.wait_terminal(0.1) is True

    asyncio.run(run())


def test_terminal_wait_is_bounded():
    async def run():
        tracker = PlaybackTracker()
        playback_id = tracker.begin()
        tracker.finish_current()
        tracker.expect_terminal(playback_id)
        assert await tracker.wait_terminal(0.01) is False

    asyncio.run(run())


def test_terminal_wait_without_a_reply_returns_immediately():
    async def run():
        tracker = PlaybackTracker()
        tracker.expect_terminal(None)
        assert await tracker.wait_terminal(0.01) is True

    asyncio.run(run())


def test_bounded_recent_ids_reject_stale_acks():
    tracker = PlaybackTracker(max_recent=2)
    first = tracker.begin()
    tracker.finish_current()
    tracker.begin()
    tracker.finish_current()
    third = tracker.begin()

    assert tracker.confirm(first, FINISHED) is False
    assert tracker.confirm(third, FINISHED) is True


def test_playback_ack_round_trips_through_the_protocol():
    ack = PlaybackAck(
        generation=7,
        playback_id="pb3",
        status="cleared",
        played_ms=1200,
        position_ms=900,
    )
    command = json.loads(command_payload(ack))
    assert command == {
        "type": "playback",
        "playback_id": "pb3",
        "status": "cleared",
        "played_ms": 1200,
        "position_ms": 900,
    }

    parsed = parse_message(ack.model_dump_json())
    assert isinstance(parsed, PlaybackAck)
    assert parsed.generation == 7
    assert parsed.playback_id == "pb3"
    assert parsed.status == "cleared"
    assert parsed.played_ms == 1200
    assert parsed.position_ms == 900


def test_playback_ack_rejects_unknown_status_and_empty_id():
    with pytest.raises(ValidationError):
        PlaybackAck(generation=1, playback_id="", status="finished")
    with pytest.raises(ValidationError):
        PlaybackAck(generation=1, playback_id="pb1", status="paused")


def test_audio_events_keep_ownership_generation_and_carry_playback_id():
    started = event_to_message(
        {"type": "audio.started", "sample_rate": 16000, "playback_id": "pb2"},
        generation=9,
    )
    assert isinstance(started, AudioStarted)
    assert started.generation == 9
    assert started.playback_id == "pb2"
    assert message_to_event(started)["playback_id"] == "pb2"

    completed = event_to_message(
        {"type": "audio.completed", "playback_id": "pb2"}, generation=9
    )
    assert isinstance(completed, AudioCompleted)
    assert completed.generation == 9
    assert message_to_event(completed)["playback_id"] == "pb2"

    interrupted = event_to_message(
        {
            "type": "audio.interrupted",
            "request_id": "r1",
            "playback_id": "pb2",
        },
        generation=9,
    )
    assert isinstance(interrupted, AudioInterrupted)
    assert interrupted.generation == 9
    assert message_to_event(interrupted) == {
        "type": "audio.interrupted",
        "request_id": "r1",
        "playback_id": "pb2",
    }


# --- playback.summary protocol ----------------------------------------------


def test_playback_summary_round_trips_through_the_protocol():
    summary = playback_summary_from_command(_SUMMARY, generation=3)
    assert summary.playback_id == "reply-1" and summary.turn_id == "t3"
    assert summary.underruns == 2 and summary.timing_source == "aligned"
    assert json.loads(summary.model_dump_json())["type"] == "playback.summary"
    command = json.loads(command_payload(parse_message(summary.model_dump_json())))
    assert command["type"] == "playback.summary"
    assert command["capture_end_ms"] == 4120.5
    assert command["queue_depth_samples"] == 0


@pytest.mark.parametrize("bad", [
    {"playback_id": ""}, {"playback_id": "x" * 65}, {"turn_id": ""}, {"turn_id": "x" * 65},
    {"status": "paused"}, {"engine": "pending"}, {"sample_rate": 4000}, {"sample_rate": 100_000},
    {"first_render_ms": -1}, {"first_render_ms": float("inf")}, {"engine_seconds": -0.1},
    {"underruns": -1}, {"underruns": True}, {"underrun_ms": -1}, {"dropped_samples": -1},
    {"queue_depth_samples": 10**13}, {"timing_source": "guess"}, {"capture_end_ms": -1},
    {"extra": 1},
])
def test_playback_summary_rejects_bad_fields(bad):
    with pytest.raises(VoiceProtocolError):
        playback_summary_from_command({**_SUMMARY, **bad}, generation=1)


def test_audio_ready_advertises_playback_summary_without_breaking_legacy():
    capable = AudioReady(
        generation=1, session={}, sample_rate=16000, stt_provider="s",
        tts_provider="t", worker_id="w", worker_pid=1, playback_summary=True,
    )
    assert message_to_event(parse_message(capable.model_dump_json()))["playback_summary"] is True
    legacy = AudioReady(
        generation=1, session={}, sample_rate=16000, stt_provider="s",
        tts_provider="t", worker_id="w", worker_pid=1,
    )
    assert "playback_summary" not in message_to_event(parse_message(legacy.model_dump_json()))


def test_playback_summary_rejects_bool_and_nonfinite_numbers():
    for bad in (
        {"underruns": True},
        {"sample_rate": True},
        {"first_render_ms": float("nan")},
        {"engine_seconds": float("inf")},
    ):
        with pytest.raises(VoiceProtocolError):
            playback_summary_from_command({**_SUMMARY, **bad}, generation=1)
