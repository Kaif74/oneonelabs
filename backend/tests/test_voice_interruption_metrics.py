import asyncio

from test_voice_turn_state import _finished_reply, _start_turn, voice_session
from voice_metrics_fixture import counter_value, enable_voice_telemetry


def test_manual_stop_counts_an_explicit_request_interruption(monkeypatch):
    _exporter, reader = enable_voice_telemetry()

    async def run():
        async with voice_session(monkeypatch, stt_model="nova-3") as (fake, io):
            await _start_turn(io)
            started = await _finished_reply(io, 0)
            assert started["playback_id"]
            io.send_control({"type": "interrupt", "request_id": "stop-1"})
            await io.wait_until(lambda: io.typed("audio.interrupted"), label="interrupt")

    asyncio.run(run())
    assert counter_value(reader, "voice.interruptions", decision="explicit_request") >= 1


def test_echo_final_counts_a_suppression_not_an_interruption(monkeypatch):
    _exporter, reader = enable_voice_telemetry()

    async def run():
        async with voice_session(monkeypatch, stt_model="nova-3") as (fake, io):
            await _start_turn(io)
            started = await _finished_reply(io, 0)
            io.send_control({"type": "playback.progress", "playback_id": started["playback_id"],
                             "state": "playing", "played_samples": len(io.audio) // 2})
            fake.push_stt({"type": "SpeechStarted"})
            fake.push_stt({"type": "Results", "is_final": True, "speech_final": True,
                           "channel": {"alternatives": [{"transcript": "in the evening"}]}})
            await asyncio.sleep(0.25)
            assert counter_value(reader, "voice.echo.suppressed", reason="reply_echo") == 1

    asyncio.run(run())
    assert counter_value(reader, "voice.interruptions", decision="caller_final") == 0
