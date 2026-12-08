"""Barge-in qualification and local-playback interruption.

Interim transcripts stop a reply only when they are deliberate; short filler and
backchannel acknowledgments are ignored. The local Flite path stops emitting
audio as soon as an interrupt arrives mid-synthesis.
"""

from __future__ import annotations

import asyncio

import pytest

from app.voice_barge_in import is_deliberate_interim as _is_deliberate_interim


@pytest.mark.parametrize("text", ["wait", "stop please", "hold on a second", "what did"])
def test_deliberate_interims_barge_in(text: str) -> None:
    assert _is_deliberate_interim(text) is True


@pytest.mark.parametrize("text", ["", "um", "ok", "okay", "yeah", "mm", "hmm", "uh", "no"])
def test_short_or_backchannel_interims_are_ignored(text: str) -> None:
    assert _is_deliberate_interim(text) is False


def test_interrupt_stops_local_reply_waiting_for_model(monkeypatch) -> None:
    audio_pipeline = pytest.importorskip("app.audio_pipeline", exc_type=ImportError)
    import threading

    generating = threading.Event()
    release = threading.Event()
    output = []
    rendered = []

    async def emit(event):
        output.append(event["type"])

    async def send_audio(data):
        output.append(data)

    def fake_reply(*args):
        generating.set()
        assert release.wait(3)
        return {"message": {"text": "**reply** 😊"}}

    def fake_synthesize(text, *_args):
        rendered.append(text)
        return b"\x00\x01" * 512

    monkeypatch.setattr(audio_pipeline, "run_runtime_turn", fake_reply)
    monkeypatch.setattr(audio_pipeline, "synthesize_pcm", fake_synthesize)

    async def run():
        pipeline = audio_pipeline.LocalAudioPipeline(
            engine=None, session_id="session", emit=emit, send_audio=send_audio
        )
        await pipeline.start()
        try:
            await pipeline.push_text("first reply")
            assert await asyncio.to_thread(generating.wait, 2)
            await pipeline.interrupt()
            release.set()
            await pipeline.push_text("follow-up")
        finally:
            release.set()
            await pipeline.stop()

    asyncio.run(run())

    assert rendered == ["reply"]
    assert output.count("audio.started") == 1
    assert output.count("audio.completed") == 1
    assert output.count(b"\x00\x01" * 512) == 1


def test_local_sink_discards_audio_already_queued_when_stopped() -> None:
    audio_pipeline = pytest.importorskip("app.audio_pipeline", exc_type=ImportError)
    from pipecat.processors.frame_processor import FrameDirection

    output = []

    async def emit(event):
        output.append(event["type"])

    async def send_audio(data):
        output.append(data)

    async def run():
        playback = audio_pipeline.LocalPlayback()
        sink = audio_pipeline.WebSocketAudioSink(
            emit=emit, send_audio=send_audio, playback=playback
        )
        await sink.interrupt()
        await sink.process_frame(
            audio_pipeline.LocalAudioBoundary(generation=0, started=True, sample_rate=16000),
            FrameDirection.DOWNSTREAM,
        )
        await sink.process_frame(
            audio_pipeline.LocalAudioFrame(
                generation=0, audio=b"\0\1", sample_rate=16000, num_channels=1
            ),
            FrameDirection.DOWNSTREAM,
        )

    asyncio.run(run())
    assert output == ["audio.interrupted"]
