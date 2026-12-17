"""Pipecat pipeline used by the local audio WebSocket.

Pipeline shape::

    caller PCM -> energy VAD -> whisper STT -> runtime reply -> flite TTS -> WS sink

The runtime reply processor is the seam to the existing text runtime, so audio
sessions mirror conversations, cite knowledge, and run tools exactly like the
text control plane.
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from pipecat.frames.frames import (
    EndFrame,
    Frame,
    InputAudioRawFrame,
    TranscriptionFrame,
    TTSAudioRawFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.runner import WorkerRunner
from pipecat.pipeline.worker import PipelineParams, PipelineWorker
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from sqlalchemy.engine import Engine
from sqlmodel import Session

from app.audio import synthesize_pcm, transcribe_pcm
from app.core.config import get_settings
from app.core.db import TenantSession
from app.runtime import process_message, resolve_agent, resolve_runtime, stream_chunks
from app.speech_text import speech_text

EmitEvent = Callable[[dict], Awaitable[None]]
SendAudio = Callable[[bytes], Awaitable[None]]

_TTS_CHUNK_BYTES = 3200  # 100 ms of mono PCM16 at 16 kHz.


@dataclass
class UtteranceFrame(Frame):
    """A complete caller utterance emitted by the VAD."""

    audio: bytes = b""
    sample_rate: int = 16000


@dataclass
class CallerTextFrame(Frame):
    """Typed text injected into an audio session."""

    text: str = ""


@dataclass
class SessionEndedFrame(Frame):
    """Deliver the terminal event after the reply's PCM reaches the sink."""

    session_id: str = ""


@dataclass
class LocalReplyFrame(Frame):
    text: str = ""
    generation: int = 0


@dataclass
class LocalAudioFrame(TTSAudioRawFrame):
    generation: int = 0


@dataclass
class LocalAudioBoundary(Frame):
    generation: int = 0
    started: bool = False
    sample_rate: int = 0


@dataclass
class LocalPlayback:
    generation: int = 0
    counter: int = 0
    playback_id: str | None = None


def pcm_level(audio: bytes) -> float:
    """Return the mean absolute amplitude of PCM16 audio, normalised to 0..1."""
    usable = len(audio) - (len(audio) % 2)
    if usable <= 0:
        return 0.0
    total = 0
    count = usable // 2
    for index in range(0, usable, 2):
        sample = int.from_bytes(audio[index : index + 2], "little", signed=True)
        total += abs(sample)
    return total / count / 32768.0


class EnergyVADProcessor(FrameProcessor):
    """Energy-based voice activity detection with pre-roll and max utterance."""

    def __init__(
        self,
        *,
        threshold: float,
        silence_ms: int,
        min_speech_ms: int,
        max_utterance_ms: int,
        preroll_ms: int = 240,
        **kwargs,
    ) -> None:
        super().__init__(**kwargs)
        self._threshold = threshold
        self._silence_ms = silence_ms
        self._min_speech_ms = min_speech_ms
        self._max_utterance_ms = max_utterance_ms
        self._preroll_ms = preroll_ms
        # Pre-roll entries carry their own loudness so the voiced-duration gate
        # is not satisfied by buffered silence or trailing quiet.
        self._preroll: deque[tuple[bytes, float, bool]] = deque()
        self._speech = bytearray()
        self._speech_ms = 0.0
        self._voiced_ms = 0.0
        self._quiet_ms = 0.0
        self._talking = False

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if not isinstance(frame, InputAudioRawFrame):
            await self.push_frame(frame, direction)
            return

        audio = frame.audio
        if len(audio) < 2:
            return
        duration_ms = len(audio) / 2 / max(1, frame.sample_rate) * 1000
        loud = pcm_level(audio) >= self._threshold

        if not self._talking:
            self._preroll.append((audio, duration_ms, loud))
            preroll_total = sum(item[1] for item in self._preroll)
            while self._preroll and preroll_total - self._preroll[0][1] >= self._preroll_ms:
                preroll_total -= self._preroll.popleft()[1]
            if loud:
                self._talking = True
                self._speech = bytearray()
                self._speech_ms = 0.0
                self._voiced_ms = 0.0
                for chunk, chunk_ms, chunk_loud in self._preroll:
                    self._speech.extend(chunk)
                    self._speech_ms += chunk_ms
                    if chunk_loud:
                        self._voiced_ms += chunk_ms
                self._preroll.clear()
                self._quiet_ms = 0.0
            return

        self._speech.extend(audio)
        self._speech_ms += duration_ms
        if loud:
            self._voiced_ms += duration_ms
        self._quiet_ms = 0.0 if loud else self._quiet_ms + duration_ms

        if self._speech_ms >= self._max_utterance_ms or self._quiet_ms >= self._silence_ms:
            # Only actual voiced frames count toward the minimum; pre-roll and
            # trailing silence are recognition context, not speech evidence.
            should_emit = self._voiced_ms >= self._min_speech_ms
            utterance = bytes(self._speech)
            self._talking = False
            self._speech = bytearray()
            self._speech_ms = 0.0
            self._voiced_ms = 0.0
            self._quiet_ms = 0.0
            self._preroll.clear()
            if should_emit and utterance:
                await self.push_frame(
                    UtteranceFrame(audio=utterance, sample_rate=frame.sample_rate),
                    direction,
                )


class WhisperSTTProcessor(FrameProcessor):
    """Transcribe complete utterances with the local ffmpeg whisper filter."""

    def __init__(self, *, on_error: Callable[[str], Awaitable[None]] | None = None, **kwargs):
        super().__init__(**kwargs)
        self._on_error = on_error

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if not isinstance(frame, UtteranceFrame):
            await self.push_frame(frame, direction)
            return
        try:
            text = await asyncio.to_thread(transcribe_pcm, frame.audio, frame.sample_rate)
        except Exception:  # noqa: BLE001 - do not publish local processor errors
            if self._on_error is not None:
                await self._on_error("Speech recognition failed")
            return
        if not text.strip():
            return
        await self.push_frame(
            TranscriptionFrame(
                text=text.strip(),
                user_id="caller",
                timestamp=datetime.now(UTC).isoformat(),
                finalized=True,
            ),
            direction,
        )


def run_runtime_turn(engine: Engine, session_id: str, text: str) -> dict:
    # The transport has authorized this target. Resolve the tenant once, then scope all work.
    with Session(engine) as session:
        runtime = resolve_runtime(session, session_id)
        workspace_id = runtime.workspace_id
    with TenantSession(engine, workspace_id=workspace_id) as session:
        session.info["voice_output"] = True
        runtime = resolve_runtime(session, session_id)
        agent = resolve_agent(session, runtime.agent_id)
        return process_message(session, runtime, agent, text).model_dump(mode="json")


class RuntimeReplyProcessor(FrameProcessor):
    """Send caller turns through the runtime and stream the reply downstream."""

    def __init__(
        self,
        *,
        engine: Engine,
        session_id: str,
        emit: EmitEvent,
        playback: LocalPlayback,
        **kwargs,
    ) -> None:
        super().__init__(**kwargs)
        self._engine = engine
        self._session_id = session_id
        self._playback = playback
        self._emit = emit

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, TranscriptionFrame):
            await self._emit(
                {
                    "type": "transcript.user",
                    "text": frame.text,
                    "final": True,
                }
            )
            await self._reply(frame.text, direction)
            return
        if isinstance(frame, CallerTextFrame):
            text = frame.text.strip()
            if not text:
                return
            await self._emit({"type": "transcript.user", "text": text, "final": True})
            await self._reply(text, direction)
            return
        await self.push_frame(frame, direction)

    async def _reply(self, text: str, direction: FrameDirection) -> None:
        generation = self._playback.generation
        await self._emit({"type": "assistant.started"})
        try:
            reply = await asyncio.to_thread(run_runtime_turn, self._engine, self._session_id, text)
        except Exception:  # noqa: BLE001 - send only a bounded stage diagnostic
            await self._emit(
                {"type": "error", "code": "turn_failed", "detail": "Agent turn failed"}
            )
            return

        for chunk in stream_chunks(reply["message"]["text"]):
            await self._emit({"type": "assistant.delta", "text": chunk})

        await self._emit({"type": "assistant.completed", **reply})
        await self.push_frame(
            LocalReplyFrame(text=reply["message"]["text"], generation=generation), direction
        )
        if reply.get("session_status") == "ended":
            await self.push_frame(SessionEndedFrame(session_id=self._session_id), direction)


class FliteTTSProcessor(FrameProcessor):
    """Synthesize reply text locally and push PCM16 frames downstream."""

    def __init__(
        self,
        *,
        emit: EmitEvent,
        voice: str,
        sample_rate: int,
        playback: LocalPlayback,
        **kwargs,
    ) -> None:
        super().__init__(**kwargs)
        self._emit = emit
        self._voice = voice
        self._sample_rate = sample_rate
        self._playback = playback

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if not isinstance(frame, LocalReplyFrame):
            await self.push_frame(frame, direction)
            return

        text = speech_text(frame.text).strip()
        if not text or frame.generation != self._playback.generation:
            return
        try:
            audio = await asyncio.to_thread(synthesize_pcm, text, self._voice, self._sample_rate)
        except Exception:  # noqa: BLE001 - send only a bounded stage diagnostic
            await self._emit(
                {"type": "error", "code": "tts_failed", "detail": "Speech synthesis failed"}
            )
            return
        if not audio or frame.generation != self._playback.generation:
            return

        await self.push_frame(
            LocalAudioBoundary(
                generation=frame.generation, started=True, sample_rate=self._sample_rate
            ),
            direction,
        )
        for index in range(0, len(audio), _TTS_CHUNK_BYTES):
            if frame.generation != self._playback.generation:
                break
            await self.push_frame(
                LocalAudioFrame(
                    generation=frame.generation,
                    audio=audio[index : index + _TTS_CHUNK_BYTES],
                    sample_rate=self._sample_rate,
                    num_channels=1,
                ),
                direction,
            )
        await self.push_frame(LocalAudioBoundary(generation=frame.generation), direction)


class WebSocketAudioSink(FrameProcessor):
    """Forward synthesized audio to the WebSocket and signal end of playback."""

    def __init__(
        self, *, emit: EmitEvent, send_audio: SendAudio, playback: LocalPlayback, **kwargs
    ) -> None:
        super().__init__(**kwargs)
        self._emit = emit
        self._send_audio = send_audio
        self._playback = playback
        self._send_lock = asyncio.Lock()

    async def interrupt(self, request_id: str | None = None) -> None:
        self._playback.generation += 1
        async with self._send_lock:
            event = {"type": "audio.interrupted"}
            if self._playback.playback_id is not None:
                event["playback_id"] = self._playback.playback_id
                self._playback.playback_id = None
            if request_id is not None:
                event["request_id"] = request_id
            await self._emit(event)

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, (LocalAudioFrame, LocalAudioBoundary)):
            async with self._send_lock:
                if frame.generation != self._playback.generation:
                    return
                if isinstance(frame, LocalAudioFrame):
                    await self._send_audio(frame.audio)
                elif frame.started:
                    self._playback.counter += 1
                    self._playback.playback_id = f"pb{self._playback.counter}"
                    await self._emit(
                        {
                            "type": "audio.started",
                            "sample_rate": frame.sample_rate,
                            "playback_id": self._playback.playback_id,
                        }
                    )
                else:
                    event = {"type": "audio.completed"}
                    if self._playback.playback_id is not None:
                        event["playback_id"] = self._playback.playback_id
                        self._playback.playback_id = None
                    await self._emit(event)
            return
        if isinstance(frame, SessionEndedFrame):
            await self._emit(
                {
                    "type": "session.ended",
                    "session": {"id": frame.session_id, "status": "ended"},
                }
            )
            return
        await self.push_frame(frame, direction)


class LocalAudioPipeline:
    """Owns one Pipecat pipeline for the lifetime of an audio WebSocket."""

    def __init__(
        self,
        *,
        engine: Engine,
        session_id: str,
        emit: EmitEvent,
        send_audio: SendAudio,
    ) -> None:
        settings = get_settings()
        self._playback = LocalPlayback()
        self._sink = WebSocketAudioSink(emit=emit, send_audio=send_audio, playback=self._playback)
        self._worker = PipelineWorker(
            Pipeline(
                [
                    EnergyVADProcessor(
                        threshold=settings.vad_threshold,
                        silence_ms=settings.vad_silence_ms,
                        min_speech_ms=settings.vad_min_speech_ms,
                        max_utterance_ms=settings.vad_max_utterance_ms,
                    ),
                    WhisperSTTProcessor(
                        on_error=lambda detail: emit(
                            {"type": "error", "code": "stt_failed", "detail": detail}
                        )
                    ),
                    RuntimeReplyProcessor(
                        engine=engine,
                        session_id=session_id,
                        emit=emit,
                        playback=self._playback,
                    ),
                    FliteTTSProcessor(
                        emit=emit,
                        voice=settings.tts_voice,
                        sample_rate=settings.audio_sample_rate,
                        playback=self._playback,
                    ),
                    self._sink,
                ]
            ),
            params=PipelineParams(
                audio_in_sample_rate=settings.audio_sample_rate,
                audio_out_sample_rate=settings.audio_sample_rate,
            ),
            cancel_on_idle_timeout=False,
            enable_rtvi=False,
        )
        self._runner = WorkerRunner()
        self._task: asyncio.Task | None = None
        self._started = asyncio.Event()
        self._stopped = False
        self._sample_rate = settings.audio_sample_rate

        @self._worker.event_handler("on_pipeline_started")
        async def _on_started(worker, frame) -> None:  # noqa: ANN001 - Pipecat handler shape
            self._started.set()

    @property
    def sample_rate(self) -> int:
        return self._sample_rate

    async def start(self) -> None:
        await self._runner.add_workers(self._worker)
        self._task = asyncio.create_task(self._runner.run())
        await asyncio.wait_for(self._started.wait(), timeout=20)

    async def push_audio(self, audio: bytes) -> None:
        if not audio or self._stopped:
            return
        await self._worker.queue_frame(
            InputAudioRawFrame(
                audio=audio,
                sample_rate=self._sample_rate,
                num_channels=1,
            )
        )

    async def push_text(self, text: str) -> None:
        if not text.strip() or self._stopped:
            return
        await self._worker.queue_frame(CallerTextFrame(text=text.strip()))

    async def say(self, text: str) -> None:
        """Speak text without adding a runtime turn (used for the greeting)."""

        if not text.strip() or self._stopped:
            return
        await self._worker.queue_frame(
            LocalReplyFrame(text=text.strip(), generation=self._playback.generation)
        )

    async def interrupt(self, request_id: str | None = None) -> None:
        """Stop current and queued audio from replies already in progress."""
        await self._sink.interrupt(request_id)

    async def stop(self) -> None:
        if self._stopped:
            return
        self._stopped = True
        try:
            await self._worker.queue_frame(EndFrame())
            if self._task is not None:
                await asyncio.wait_for(asyncio.shield(self._task), timeout=10)
        except (TimeoutError, asyncio.CancelledError, RuntimeError):
            pass
        except Exception:  # noqa: BLE001 - shutdown must never mask disconnect handling
            pass
        finally:
            if self._task is not None and not self._task.done():
                self._task.cancel()
            try:
                await self._runner.cleanup()
            except Exception:  # noqa: BLE001
                pass
