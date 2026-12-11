"""The three labeled end-of-speech proxies are recorded once per utterance."""

import asyncio

from test_voice_turn_state import _finished_reply, voice_session
from voice_metrics_fixture import enable_voice_telemetry, histogram_count, histogram_sum


def test_injected_endpoint_and_eos_delays_are_exposed(monkeypatch):
    _exporter, reader = enable_voice_telemetry()

    async def run():
        async with voice_session(monkeypatch, stt_model="nova-3") as (fake, io):
            # A word is recognized, then the provider's endpointing window
            # elapses before the final transcript arrives.
            fake.push_stt({"type": "SpeechStarted"})
            fake.push_stt({"type": "Results", "is_final": False,
                           "channel": {"alternatives": [{"transcript": "when does"}]}})
            await asyncio.sleep(0.05)
            fake.push_stt(
                {
                    "type": "Results",
                    "is_final": True,
                    "speech_final": True,
                    "channel": {
                        "alternatives": [{"transcript": "when does the pool close"}]
                    },
                }
            )
            await _finished_reply(io, 0)

    asyncio.run(run())
    assert histogram_sum(reader, "voice.stt.endpoint.duration") >= 0.04
    assert histogram_count(reader, "voice.stt.utterance_end.delay") >= 1
    assert histogram_count(reader, "voice.turn.provider_eos_to_first_audio.duration") == 1
