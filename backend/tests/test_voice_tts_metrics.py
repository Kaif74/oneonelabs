"""TTS first-PCM, media send, and the relabeled turn-start boundary."""

import asyncio
import json

from test_voice_turn_state import _finished_reply, _start_turn, voice_session
from voice_metrics_fixture import enable_voice_telemetry, histogram_count, histogram_sum

from app import telemetry


def test_tts_first_pcm_is_measured_from_the_speak_request(monkeypatch):
    exporter, reader = enable_voice_telemetry()

    # auto_audio=False lets us delay the first PCM chunk after the Speak send.
    async def run():
        async with voice_session(monkeypatch, stt_model="nova-3", auto_audio=False) as (fake, io):
            await _start_turn(io)
            await io.wait_until(lambda: any(c["type"] == "Speak" for c in fake.commands))
            await asyncio.sleep(0.05)
            fake.push_tts(b"\x01\x02" * 512)
            await io.wait_until(lambda: any(c["type"] == "Flush" for c in fake.commands))
            fake.push_tts(json.dumps({"type": "Flushed"}))
            await _finished_reply(io, 0)

    asyncio.run(run())
    assert histogram_count(reader, "voice.tts.first_pcm.duration") == 1
    assert histogram_sum(reader, "voice.tts.first_pcm.duration") >= 0.04
    assert histogram_count(reader, "voice.media.first_send.duration") == 1
    assert histogram_count(reader, "voice.turn.start_to_first_audio") == 1
    telemetry.shutdown_telemetry(timeout_seconds=1)
    assert any(s.name == "voice.media.send" for s in exporter.get_finished_spans())
