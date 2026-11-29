"""Local fallback voice-activity gate: voiced duration drives the minimum.

The energy VAD buffers pre-roll and trailing silence as recognition context; the
minimum-speech threshold must count only frames that were actually loud, so a
brief click never reaches Whisper.
"""

from __future__ import annotations

import asyncio
import struct

import pytest

pytest.importorskip("app.audio_pipeline", exc_type=ImportError)

from pipecat.frames.frames import InputAudioRawFrame  # noqa: E402
from pipecat.processors.frame_processor import FrameDirection  # noqa: E402

from app.audio_pipeline import EnergyVADProcessor, UtteranceFrame  # noqa: E402

SAMPLE_RATE = 16000
FRAME_MS = 32


def _silence(ms: int) -> bytes:
    return b"\x00\x00" * int(SAMPLE_RATE * ms / 1000)


def _tone(ms: int, amplitude: int = 8000) -> bytes:
    samples = int(SAMPLE_RATE * ms / 1000)
    return struct.pack(f"<{samples}h", *([amplitude] * samples))


def _feed(processor: EnergyVADProcessor, frames: list[bytes]) -> list[object]:
    captured: list[object] = []

    async def record(frame, direction=None):  # noqa: ANN001 - test double
        captured.append(frame)

    processor.push_frame = record  # type: ignore[assignment]

    async def run() -> None:
        for audio in frames:
            await processor.process_frame(
                InputAudioRawFrame(audio=audio, sample_rate=SAMPLE_RATE, num_channels=1),
                FrameDirection.DOWNSTREAM,
            )

    asyncio.run(run())
    return captured


def _frames(*, loud_ms: int) -> list[bytes]:
    frames = [_silence(FRAME_MS) for _ in range(8)]  # ~240 ms pre-roll
    frames += [_tone(FRAME_MS) for _ in range(loud_ms // FRAME_MS)]
    frames += [_silence(FRAME_MS) for _ in range(30)]  # > silence_ms
    return frames


def _processor() -> EnergyVADProcessor:
    return EnergyVADProcessor(
        threshold=0.02,
        silence_ms=700,
        min_speech_ms=250,
        max_utterance_ms=20000,
    )


def test_short_click_below_min_speech_is_not_emitted() -> None:
    captured = _feed(_processor(), _frames(loud_ms=32))
    assert [frame for frame in captured if isinstance(frame, UtteranceFrame)] == []


def test_valid_short_utterance_keeps_opening_audio_and_emits() -> None:
    captured = _feed(_processor(), _frames(loud_ms=320))
    utterances = [frame for frame in captured if isinstance(frame, UtteranceFrame)]
    assert len(utterances) == 1
    utterance = utterances[0]
    # Pre-roll silence and the voiced frames are both preserved in the utterance
    # sent for recognition (followed by the trailing silence that closed it).
    assert len(utterance.audio) >= len(_tone(320))
    assert _tone(FRAME_MS) in utterance.audio
