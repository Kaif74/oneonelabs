"""Scheduled text-to-Speak requests, not live synthesis or audible latency."""

import asyncio
from functools import partial
from types import SimpleNamespace

import pytest
from speech_text_fixtures import FakeClock
from test_voice_turn_state import _completed, _finished_reply, _start_turn, voice_session

from app import deepgram_audio
from app.speech_text import StreamingSpeechText


def test_ready_model_deltas_cannot_starve_the_speak_deadline(monkeypatch):
    # 31 deltas in 2250 ms, all shorter than a phrase budget. The whole
    # stream stays below the formatter's size cap.
    source = (
        "the desk can check your booking and find a free slot for the visit so you can "
        "pick a day that works best before we send the details to your phone"
    )
    words = [word + " " for word in source.split()]
    assert len(words) == 31
    clock = FakeClock(start=0.0)
    first_speak = []
    monkeypatch.setattr(deepgram_audio, "time", SimpleNamespace(monotonic=clock))
    monkeypatch.setattr(
        deepgram_audio, "StreamingSpeechText", partial(StreamingSpeechText, clock=clock)
    )

    async def run():
        async def model(*_args, **_kwargs):
            for i, word in enumerate(words):
                clock.now = i * 0.075
                yield {"type": "assistant.delta", "text": word}
                # The actual coordinator consumes the model event and sends Speak
                # before it requests the next event from this generator.
                if not first_speak and fake.speak_texts():
                    first_speak.append(clock.now)
            yield _completed("".join(words))

        async with voice_session(monkeypatch, turn_runner=model) as (fake, io):
            await _start_turn(io)
            await _finished_reply(io, 0)
            parts = fake.speak_texts()
            assert first_speak == pytest.approx([0.225])
            assert 1 < len(parts) < len(words)
            assert all(part.strip() for part in parts)
            assert "".join(parts) == "".join(words)

    asyncio.run(run())


def test_cancel_before_phrase_does_not_speak_buffered_text(monkeypatch):
    async def run():
        held = asyncio.Event()
        cancelled = asyncio.Event()

        async def model(_engine, _sid, _wid, text, **_kwargs):
            if text == "first":
                yield {"type": "assistant.delta", "text": "Old booking "}
                try:
                    held.set()
                    await asyncio.Event().wait()
                finally:
                    cancelled.set()
            else:
                yield {"type": "assistant.delta", "text": "Fresh reply."}
                yield _completed("Fresh reply.")

        async with voice_session(monkeypatch, turn_runner=model) as (fake, io):
            io.send_control({"type": "user_message", "text": "first"})
            await asyncio.wait_for(held.wait(), 2)
            io.send_control({"type": "interrupt", "request_id": "stop"})
            await asyncio.wait_for(cancelled.wait(), 2)
            await io.wait_until(lambda: io.typed("audio.interrupted"))
            io.send_control({"type": "user_message", "text": "second"})
            await _finished_reply(io)
            assert fake.speak_texts() == ["Fresh reply."]

    asyncio.run(run())
