"""Barge-in qualification and local-playback interruption.

Interim transcripts stop a reply only when they are deliberate; short filler and
backchannel acknowledgments are ignored. The local Flite path stops emitting
audio as soon as an interrupt arrives mid-synthesis.
"""

from __future__ import annotations

import asyncio

import pytest

from app.deepgram_audio import _is_deliberate_interim


@pytest.mark.parametrize("text", ["wait", "stop please", "hold on a second", "what did"])
def test_deliberate_interims_barge_in(text: str) -> None:
    assert _is_deliberate_interim(text) is True


@pytest.mark.parametrize("text", ["", "um", "ok", "okay", "yeah", "mm", "hmm", "uh", "no"])
def test_short_or_backchannel_interims_are_ignored(text: str) -> None:
    assert _is_deliberate_interim(text) is False


def test_interrupt_stops_local_flite_synthesis(monkeypatch) -> None:
    audio_pipeline = pytest.importorskip("app.audio_pipeline", exc_type=ImportError)
    from pipecat.frames.frames import TextFrame
    from pipecat.processors.frame_processor import FrameDirection

    interrupted = asyncio.Event()
    pushed: list[object] = []
    emitted: list[str] = []

    async def emit(event):  # noqa: ANN001 - test double
        emitted.append(event["type"])

    processor = audio_pipeline.FliteTTSProcessor(
        emit=emit, voice="slt", sample_rate=16000, interrupted=interrupted
    )

    async def record(frame, direction=None):  # noqa: ANN001 - test double
        pushed.append(frame)

    processor.push_frame = record  # type: ignore[assignment]
    pcm = b"\x00\x01" * 16000  # ten 3200-byte chunks

    def fake_synthesize(*_args):  # noqa: ANN002 - test double
        # The interrupt lands while synthesis is still running.
        interrupted.set()
        return pcm

    monkeypatch.setattr(audio_pipeline, "synthesize_pcm", fake_synthesize)

    asyncio.run(processor.process_frame(TextFrame(text="hello"), FrameDirection.DOWNSTREAM))

    audio_frames = [f for f in pushed if isinstance(f, audio_pipeline.TTSAudioRawFrame)]
    assert audio_frames == []
    assert any(isinstance(f, audio_pipeline.TTSStoppedFrame) for f in pushed)
    assert "audio.started" in emitted
