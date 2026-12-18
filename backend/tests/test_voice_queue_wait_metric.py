import asyncio

from voice_metrics_fixture import enable_voice_telemetry, histogram_count, histogram_sum

from app.voice_turns import VoiceTurnQueue


def test_queue_wait_is_recorded_once_from_the_existing_measurement():
    _exporter, reader = enable_voice_telemetry()
    queue = VoiceTurnQueue()

    async def run():
        queue.admit("hello")
        await asyncio.sleep(0.02)
        assert (await queue.get()).text == "hello"

    asyncio.run(run())
    assert histogram_count(reader, "voice.turn.queue_wait.duration") == 1
    assert histogram_sum(reader, "voice.turn.queue_wait.duration") >= 0.01
