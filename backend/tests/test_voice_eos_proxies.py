"""The three labeled end-of-speech proxies are recorded once per utterance."""

import asyncio
from types import SimpleNamespace

import pytest
from test_voice_turn_state import _finished_reply, voice_session
from voice_metrics_fixture import enable_voice_telemetry, histogram_count, histogram_sum

from app import deepgram_audio, voice_metrics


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


@pytest.mark.parametrize("typed_first", [False, True])
def test_provider_eos_stays_with_its_own_turn_when_later_speech_is_admitted(
    monkeypatch, typed_first
):
    async def run():
        now = 50.0
        timings = []
        admitted = asyncio.Event()
        first_dequeued = asyncio.Event()
        release_first = asyncio.Event()
        release_second = asyncio.Event()
        admission_count = 0
        dequeue_count = 0
        admit = deepgram_audio.VoiceTurnQueue.admit
        get = deepgram_audio.VoiceTurnQueue.get

        def tracked_admit(queue, text, **kwargs):
            nonlocal admission_count
            result = admit(queue, text, **kwargs)
            admission_count += 1
            if admission_count == 2:
                admitted.set()
            return result

        async def gated_get(queue):
            nonlocal dequeue_count
            turn = await get(queue)
            dequeue_count += 1
            if dequeue_count == 1:
                first_dequeued.set()
                await release_first.wait()
            else:
                await release_second.wait()
            return turn

        def record(name, seconds, **_labels):
            if name == "voice.turn.provider_eos_to_first_audio.duration":
                timings.append(seconds)

        def speak(fake, text):
            fake.push_stt({"type": "SpeechStarted"})
            fake.push_stt({
                "type": "Results",
                "is_final": True,
                "speech_final": True,
                "channel": {"alternatives": [{"transcript": text}]},
            })

        monkeypatch.setattr(deepgram_audio, "time", SimpleNamespace(monotonic=lambda: now))
        monkeypatch.setattr(deepgram_audio.VoiceTurnQueue, "admit", tracked_admit)
        monkeypatch.setattr(deepgram_audio.VoiceTurnQueue, "get", gated_get)
        monkeypatch.setattr(voice_metrics, "record_duration", record)

        async with voice_session(monkeypatch, stt_model="nova-3") as (fake, io):
            if typed_first:
                io.send_control({"type": "user_message", "text": "first question"})
            else:
                speak(fake, "first question")
            await asyncio.wait_for(first_dequeued.wait(), timeout=3)
            now = 51.0
            speak(fake, "second question")
            await asyncio.wait_for(admitted.wait(), timeout=3)

            now = 52.0
            release_first.set()
            assert (await _finished_reply(io, 0))["turn_id"] == "t1"
            assert timings == ([] if typed_first else [2.0])

            now = 54.0
            release_second.set()
            assert (await _finished_reply(io, 1))["turn_id"] == "t2"
            assert timings == ([3.0] if typed_first else [2.0, 3.0])
            assert [event["text"] for event in io.typed("transcript.user")] == [
                "first question", "second question"
            ]

    asyncio.run(run())
