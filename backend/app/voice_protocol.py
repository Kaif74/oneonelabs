"""Typed, versioned gateway-to-worker voice protocol.

Browser PCM remains raw little-endian PCM16. The private gateway/worker hop
frames every audio chunk with a protocol magic and ownership generation so a
replaced worker cannot inject stale playback. Control/events are JSON objects
with an explicit protocol version and generation.
"""

from __future__ import annotations

import json
import struct
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

VOICE_PROTOCOL = "oneone.voice.v1"
AUDIO_MAGIC = b"O1V1"
AUDIO_HEADER = struct.Struct(">4sQ")
MAX_CONTROL_BYTES = 64_000
MAX_AUDIO_BYTES = 32_000

# Reply identity and browser playback feedback (frozen shared contract).
PLAYBACK_STATES = ("playing", "drained", "stopped")
MAX_PLAYBACK_ID_CHARS = 64
# A single reply longer than one hour of 48 kHz mono PCM16 is implausible; a
# larger count is a malformed or hostile frame rather than real playback.
MAX_PLAYBACK_SAMPLES = 48_000 * 3600
# Bounds for the browser playback summary's duration and count fields.
MAX_SUMMARY_MS = 86_400_000
MAX_SUMMARY_SECONDS = 3600.0
MAX_SUMMARY_UNDERRUNS = 1_000_000


def _clean_playback_id(value: Any) -> str | None:
    """Return a bounded opaque reply id, or ``None`` when absent/invalid."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value or len(value) > MAX_PLAYBACK_ID_CHARS:
        return None
    return value


class VoiceProtocolError(ValueError):
    pass


class VoiceMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    protocol: Literal["oneone.voice.v1"] = VOICE_PROTOCOL
    generation: int = Field(ge=1)


class SessionStart(VoiceMessage):
    type: Literal["session.start"] = "session.start"
    session_id: str = Field(min_length=1, max_length=64)
    workspace_id: str = Field(min_length=1, max_length=64)


class UserMessage(VoiceMessage):
    type: Literal["user_message"] = "user_message"
    text: str = Field(min_length=1, max_length=4000)


class Interrupt(VoiceMessage):
    type: Literal["interrupt"] = "interrupt"
    request_id: str | None = Field(
        default=None, max_length=64, exclude_if=lambda value: value is None
    )


class End(VoiceMessage):
    type: Literal["end"] = "end"
    outcome: str | None = Field(default=None, max_length=200)


class Ping(VoiceMessage):
    type: Literal["ping"] = "ping"


class Pong(VoiceMessage):
    type: Literal["pong"] = "pong"


class SessionAccepted(VoiceMessage):
    type: Literal["session.accepted"] = "session.accepted"
    worker_id: str = Field(min_length=1, max_length=200)
    capacity: int = Field(ge=1)
    active: int = Field(ge=0)


class AudioReady(VoiceMessage):
    type: Literal["audio.ready"] = "audio.ready"
    session: dict[str, Any]
    format: Literal["pcm16"] = "pcm16"
    sample_rate: int = Field(gt=0)
    channels: int = Field(default=1, ge=1, le=2)
    stt_provider: str = Field(min_length=1, max_length=80)
    tts_provider: str = Field(min_length=1, max_length=80)
    worker_id: str = Field(min_length=1, max_length=200)
    worker_pid: int = Field(ge=1)
    # Server capability advertisement: the reply path can consume
    # ``playback.progress``. Absent on older workers means feedback is disabled.
    playback_feedback: bool = Field(default=False, exclude_if=lambda value: not value)
    # The reply path can also consume a bounded ``playback.summary``. Absent on
    # older workers means the message is never relayed.
    playback_summary: bool = Field(default=False, exclude_if=lambda value: not value)


class TranscriptUser(VoiceMessage):
    type: Literal["transcript.user"] = "transcript.user"
    text: str = Field(min_length=1, max_length=4000)
    final: bool = True
    turn_id: str | None = Field(
        default=None, max_length=64, exclude_if=lambda value: value is None
    )


class AssistantStarted(VoiceMessage):
    type: Literal["assistant.started"] = "assistant.started"
    turn_id: str | None = Field(
        default=None, max_length=64, exclude_if=lambda value: value is None
    )


class AssistantDelta(VoiceMessage):
    type: Literal["assistant.delta"] = "assistant.delta"
    text: str
    turn_id: str | None = Field(
        default=None, max_length=64, exclude_if=lambda value: value is None
    )


class AssistantCompleted(VoiceMessage):
    type: Literal["assistant.completed"] = "assistant.completed"
    reply: dict[str, Any]


class AudioStarted(VoiceMessage):
    type: Literal["audio.started"] = "audio.started"
    sample_rate: int | None = None
    playback_id: str | None = Field(
        default=None, max_length=64, exclude_if=lambda value: value is None
    )
    turn_id: str | None = Field(
        default=None, max_length=64, exclude_if=lambda value: value is None
    )


class AudioCompleted(VoiceMessage):
    type: Literal["audio.completed"] = "audio.completed"
    playback_id: str | None = Field(
        default=None, max_length=64, exclude_if=lambda value: value is None
    )
    turn_id: str | None = Field(
        default=None, max_length=64, exclude_if=lambda value: value is None
    )


class AudioInterrupted(VoiceMessage):
    turn_id: str | None = Field(default=None, exclude_if=lambda value: value is None)
    type: Literal["audio.interrupted"] = "audio.interrupted"
    request_id: str | None = Field(
        default=None, max_length=64, exclude_if=lambda value: value is None
    )
    playback_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=MAX_PLAYBACK_ID_CHARS,
        exclude_if=lambda value: value is None,
    )


class PlaybackProgress(VoiceMessage):
    """Browser playback feedback relayed from the browser to the worker.

    ``played_samples`` counts source samples rendered for one reply, excluding
    inserted silence. Progress is advisory: the relay never lets it displace
    control or audio, and the worker rejects stale ids and regressions.
    """

    model_config = ConfigDict(extra="forbid", strict=True)

    type: Literal["playback.progress"] = "playback.progress"
    playback_id: str = Field(min_length=1, max_length=MAX_PLAYBACK_ID_CHARS)
    state: Literal["playing", "drained", "stopped"]
    played_samples: int = Field(ge=0, le=MAX_PLAYBACK_SAMPLES)


class PlaybackSummary(VoiceMessage):
    """One bounded, terminal summary of browser playback for a single reply.

    Advisory only: it carries enumerated values, bounded ids and counts - never
    browser text - and can never displace a control message or audio. Unknown,
    stale and duplicate ids are dropped by the relay and never reassigned.
    """

    model_config = ConfigDict(extra="forbid", strict=True)

    type: Literal["playback.summary"] = "playback.summary"
    playback_id: str = Field(min_length=1, max_length=MAX_PLAYBACK_ID_CHARS)
    turn_id: str | None = Field(default=None, min_length=1, max_length=64)
    status: Literal["drained", "stopped"]
    engine: Literal["worklet", "buffer"]
    sample_rate: int = Field(ge=8000, le=96000)
    first_render_ms: float = Field(ge=0, le=MAX_SUMMARY_MS, allow_inf_nan=False)
    engine_seconds: float = Field(ge=0, le=MAX_SUMMARY_SECONDS, allow_inf_nan=False)
    underruns: int = Field(ge=0, le=MAX_SUMMARY_UNDERRUNS)
    underrun_ms: float = Field(ge=0, le=MAX_SUMMARY_MS, allow_inf_nan=False)
    dropped_samples: int = Field(ge=0, le=MAX_PLAYBACK_SAMPLES)
    queue_depth_samples: int = Field(ge=0, le=MAX_PLAYBACK_SAMPLES)
    timing_source: Literal["aligned", "proxy"]
    capture_end_ms: float | None = Field(
        default=None, ge=0, le=MAX_SUMMARY_MS, allow_inf_nan=False
    )


class PlaybackAck(VoiceMessage):
    """Browser playback acknowledgment for one spoken reply.

    ``finished`` means every scheduled source ended naturally; ``cleared``
    means playback was stopped or interrupted before it finished.
    """

    type: Literal["playback"] = "playback"
    playback_id: str = Field(min_length=1, max_length=64)
    status: Literal["finished", "cleared"]
    played_ms: int = Field(default=0, ge=0, le=86_400_000)
    position_ms: int | None = Field(default=None, ge=0, le=86_400_000)


class SessionEnded(VoiceMessage):
    type: Literal["session.ended"] = "session.ended"
    session: dict[str, Any]


class VoiceError(VoiceMessage):
    type: Literal["error"] = "error"
    detail: str = Field(min_length=1, max_length=1000)


class Heartbeat(VoiceMessage):
    type: Literal["heartbeat"] = "heartbeat"
    active: int = Field(ge=0)
    capacity: int = Field(ge=1)
    draining: bool


VoiceMessageUnion = Annotated[
    (
        SessionStart
        | UserMessage
        | Interrupt
        | End
        | Ping
        | Pong
        | SessionAccepted
        | AudioReady
        | TranscriptUser
        | AssistantStarted
        | AssistantDelta
        | AssistantCompleted
        | AudioStarted
        | AudioCompleted
        | AudioInterrupted
        | PlaybackProgress
        | PlaybackSummary
        | PlaybackAck
        | SessionEnded
        | VoiceError
        | Heartbeat
    ),
    Field(discriminator="type"),
]

_MESSAGE_ADAPTER: TypeAdapter[Any] = TypeAdapter(VoiceMessageUnion)


def parse_message(raw: str) -> VoiceMessage:
    if len(raw.encode("utf-8")) > MAX_CONTROL_BYTES:
        raise VoiceProtocolError("Control frame too large")
    try:
        return _MESSAGE_ADAPTER.validate_json(raw)
    except ValidationError:
        raise VoiceProtocolError("Invalid voice protocol message") from None


def playback_progress_from_command(
    command: dict[str, Any], *, generation: int
) -> PlaybackProgress:
    """Validate a browser ``playback.progress`` object for the private hop.

    Enforces size, type, state and count bounds. Ownership (whether the id is
    still the active reply) is checked by the relay, which knows the reply
    lifecycle, and again by the worker that consumes it.
    """
    try:
        return PlaybackProgress(
            generation=generation,
            playback_id=command.get("playback_id"),
            state=command.get("state"),
            played_samples=command.get("played_samples"),
        )
    except ValidationError:
        raise VoiceProtocolError("Invalid playback progress") from None


def playback_summary_from_command(
    command: dict[str, Any], *, generation: int
) -> PlaybackSummary:
    """Validate a browser ``playback.summary`` object for the private hop.

    Enforces size, enum, count and range bounds and rejects unknown keys. The
    relay still checks ownership (whether the id is a known reply) and the worker
    re-validates, so an observation is recorded exactly once.
    """
    try:
        return PlaybackSummary.model_validate({**command, "generation": generation})
    except ValidationError:
        raise VoiceProtocolError("Invalid playback summary") from None


def encode_audio(generation: int, pcm: bytes) -> bytes:
    if generation < 1:
        raise VoiceProtocolError("Invalid audio generation")
    if not pcm or len(pcm) % 2 or len(pcm) > MAX_AUDIO_BYTES:
        raise VoiceProtocolError("Invalid PCM frame")
    return AUDIO_HEADER.pack(AUDIO_MAGIC, generation) + pcm


def decode_audio(frame: bytes) -> tuple[int, bytes]:
    if len(frame) < AUDIO_HEADER.size:
        raise VoiceProtocolError("Audio frame is too short")
    magic, generation = AUDIO_HEADER.unpack(frame[: AUDIO_HEADER.size])
    if magic != AUDIO_MAGIC:
        raise VoiceProtocolError("Unknown audio frame magic")
    pcm = frame[AUDIO_HEADER.size :]
    if generation < 1 or not pcm or len(pcm) % 2 or len(pcm) > MAX_AUDIO_BYTES:
        raise VoiceProtocolError("Invalid PCM payload")
    return generation, pcm


def event_to_message(event: dict[str, Any], *, generation: int) -> VoiceMessage:
    """Convert a browser-shaped runtime event into the private protocol."""
    kind = event.get("type")
    base = {"generation": generation}
    if kind == "audio.ready":
        return AudioReady(
            **base,
            session=event["session"],
            format="pcm16",
            sample_rate=int(event.get("sample_rate", 16000)),
            channels=int(event.get("channels", 1)),
            stt_provider=str(event.get("stt_provider", "deepgram-nova-3")),
            tts_provider=str(event.get("tts_provider", "deepgram-flux")),
            worker_id=str(event["worker_id"]),
            worker_pid=int(event["worker_pid"]),
            playback_feedback=bool(event.get("playback_feedback", False)),
            playback_summary=bool(event.get("playback_summary", False)),
        )
    if kind == "transcript.user":
        return TranscriptUser(
            **base,
            text=str(event.get("text", "")),
            final=bool(event.get("final", True)),
            turn_id=event.get("turn_id"),
        )
    if kind == "assistant.started":
        return AssistantStarted(**base, turn_id=event.get("turn_id"))
    if kind == "assistant.delta":
        return AssistantDelta(
            **base,
            text=str(event.get("text", "")),
            turn_id=event.get("turn_id"),
        )
    if kind == "assistant.completed":
        return AssistantCompleted(
            **base,
            reply={key: value for key, value in event.items() if key != "type"},
        )
    if kind == "audio.started":
        sample_rate = event.get("sample_rate")
        return AudioStarted(
            **base,
            sample_rate=int(sample_rate) if sample_rate is not None else None,
            playback_id=event.get("playback_id"),
            turn_id=event.get("turn_id"),
        )
    if kind == "audio.completed":
        return AudioCompleted(
            **base,
            playback_id=event.get("playback_id"),
            turn_id=event.get("turn_id"),
        )
    if kind == "audio.interrupted":
        return AudioInterrupted(
            **base,
            request_id=event.get("request_id"),
            playback_id=event.get("playback_id"),
            turn_id=event.get("turn_id"),
        )
    if kind == "session.ended":
        return SessionEnded(**base, session=event["session"])
    if kind == "error":
        return VoiceError(**base, detail=str(event.get("detail", "Voice session failed")))
    if kind == "pong":
        return Pong(**base)
    raise VoiceProtocolError(f"Unsupported voice event type: {kind!r}")


def message_to_event(message: VoiceMessage) -> dict[str, Any] | None:
    """Convert a private worker message to the browser protocol.

    Internal-only messages return ``None``.
    """
    if isinstance(message, AudioReady):
        event: dict[str, Any] = {
            "type": "audio.ready",
            "protocol": "oneone.runtime.v1",
            "session": message.session,
            "format": message.format,
            "sample_rate": message.sample_rate,
            "channels": message.channels,
            "stt_provider": message.stt_provider,
            "tts_provider": message.tts_provider,
            "worker_id": message.worker_id,
            "worker_pid": message.worker_pid,
        }
        if message.playback_feedback:
            event["playback_feedback"] = True
        if message.playback_summary:
            event["playback_summary"] = True
        return event
    if isinstance(message, TranscriptUser):
        event = {"type": "transcript.user", "text": message.text, "final": message.final}
        if message.turn_id is not None:
            event["turn_id"] = message.turn_id
        return event
    if isinstance(message, AssistantStarted):
        event = {"type": "assistant.started"}
        if message.turn_id is not None:
            event["turn_id"] = message.turn_id
        return event
    if isinstance(message, AssistantDelta):
        event = {"type": "assistant.delta", "text": message.text}
        if message.turn_id is not None:
            event["turn_id"] = message.turn_id
        return event
    if isinstance(message, AssistantCompleted):
        return {"type": "assistant.completed", **message.reply}
    if isinstance(message, AudioStarted):
        event = {"type": "audio.started"}
        if message.sample_rate is not None:
            event["sample_rate"] = message.sample_rate
        if message.playback_id is not None:
            event["playback_id"] = message.playback_id
        if message.turn_id is not None:
            event["turn_id"] = message.turn_id
        return event
    if isinstance(message, AudioCompleted):
        event = {"type": "audio.completed"}
        if message.playback_id is not None:
            event["playback_id"] = message.playback_id
        if message.turn_id is not None:
            event["turn_id"] = message.turn_id
        return event
    if isinstance(message, AudioInterrupted):
        event = {"type": "audio.interrupted"}
        if message.request_id is not None:
            event["request_id"] = message.request_id
        if message.playback_id is not None:
            event["playback_id"] = message.playback_id
        if message.turn_id is not None:
            event["turn_id"] = message.turn_id
        return event
    if isinstance(message, SessionEnded):
        return {"type": "session.ended", "session": message.session}
    if isinstance(message, VoiceError):
        return {"type": "error", "detail": message.detail}
    if isinstance(message, Pong):
        return {"type": "pong"}
    return None


def command_payload(message: VoiceMessage) -> str:
    """Return the browser-shaped control JSON consumed by the speech transport."""
    if isinstance(message, UserMessage):
        return json.dumps({"type": "user_message", "text": message.text})
    if isinstance(message, Interrupt):
        command = {"type": "interrupt"}
        if message.request_id is not None:
            command["request_id"] = message.request_id
        return json.dumps(command)
    if isinstance(message, End):
        return json.dumps({"type": "end", "outcome": message.outcome})
    if isinstance(message, Ping):
        return json.dumps({"type": "ping"})
    if isinstance(message, PlaybackProgress):
        return json.dumps(
            {
                "type": "playback.progress",
                "playback_id": message.playback_id,
                "state": message.state,
                "played_samples": message.played_samples,
            }
        )
    if isinstance(message, PlaybackSummary):
        command = {
            "type": "playback.summary",
            "playback_id": message.playback_id,
            "status": message.status,
            "engine": message.engine,
            "sample_rate": message.sample_rate,
            "first_render_ms": message.first_render_ms,
            "engine_seconds": message.engine_seconds,
            "underruns": message.underruns,
            "underrun_ms": message.underrun_ms,
            "dropped_samples": message.dropped_samples,
            "queue_depth_samples": message.queue_depth_samples,
            "timing_source": message.timing_source,
        }
        if message.turn_id is not None:
            command["turn_id"] = message.turn_id
        if message.capture_end_ms is not None:
            command["capture_end_ms"] = message.capture_end_ms
        return json.dumps(command)
    if isinstance(message, PlaybackAck):
        command = {
            "type": "playback",
            "playback_id": message.playback_id,
            "status": message.status,
            "played_ms": message.played_ms,
        }
        if message.position_ms is not None:
            command["position_ms"] = message.position_ms
        return json.dumps(command)
    raise VoiceProtocolError("Message is not a browser control command")
