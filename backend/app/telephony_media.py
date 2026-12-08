"""Twilio Media Streams bridge for real carrier audio.

Twilio streams 8 kHz mono G.711 µ-law audio over a WebSocket. The local Pipecat
pipeline works in 16 kHz mono PCM16, so this module owns the codec/resampling
boundary and the Twilio JSON protocol. No audio is synthesized here: every byte
sent back to the carrier comes from the existing TTS pipeline.

Telnyx is intentionally not implemented. Telnyx media streaming requires a
Call Control ``streaming_start`` command against an active ``call_control_id``
and uses a separate media protocol; the existing Telnyx integration in
``app.carrier`` only places calls and reports status events, so there is no
existing hook that could start a Telnyx stream.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hmac
import json
import logging
import math
import sys
from array import array
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect
from sqlalchemy.engine import Engine
from sqlmodel import Session, select
from starlette.concurrency import run_in_threadpool

from app.audio import audio_available
from app.core.config import Settings, get_settings
from app.core.db import TenantSession
from app.models import Call, Conversation, PhoneNumber, RuntimeSession, utcnow
from app.runtime import as_utc, end_session

logger = logging.getLogger("oneone.telephony.media")

TWILIO_SAMPLE_RATE = 8000
TWILIO_ENCODING = "audio/x-mulaw"
TWILIO_CHUNK_BYTES = 160  # 20 ms of 8 kHz µ-law.
TERMINAL_CALL_STATUSES = frozenset({"completed", "missed", "voicemail", "failed"})

CLOSE_INVALID_PROTOCOL = 4400
CLOSE_AUDIO_UNAVAILABLE = 4403
CLOSE_FORBIDDEN = 4403
CLOSE_UNKNOWN_TARGET = 4404
CLOSE_CONFLICT = 4409
CLOSE_PIPELINE_FAILED = 1011

EmitEvent = Callable[[dict[str, Any]], Awaitable[None]]
SendAudio = Callable[[bytes], Awaitable[None]]

_ULAW_BIAS = 0x84
_ULAW_CLIP = 32635


def _decode_ulaw_sample(value: int) -> int:
    """Decode one G.711 µ-law byte to a signed 16-bit PCM sample."""
    inverted = ~value & 0xFF
    sample = ((inverted & 0x0F) << 3) + _ULAW_BIAS
    sample <<= (inverted & 0x70) >> 4
    return (_ULAW_BIAS - sample) if inverted & 0x80 else (sample - _ULAW_BIAS)


def _encode_ulaw_sample(sample: int) -> int:
    """Encode one signed 16-bit PCM sample as a G.711 µ-law byte."""
    sign = 0x80 if sample < 0 else 0
    if sample < 0:
        sample = -sample
    if sample > _ULAW_CLIP:
        sample = _ULAW_CLIP
    sample += _ULAW_BIAS
    exponent = 7
    mask = 0x4000
    while exponent > 0 and not sample & mask:
        exponent -= 1
        mask >>= 1
    mantissa = (sample >> (exponent + 3)) & 0x0F
    return ~(sign | (exponent << 4) | mantissa) & 0xFF


_ULAW_DECODE = tuple(_decode_ulaw_sample(value) for value in range(256))
_ULAW_ENCODE = tuple(_encode_ulaw_sample(value) for value in range(-32768, 32768))


def _samples_from_pcm16(audio: bytes) -> array:
    usable = len(audio) - (len(audio) % 2)
    samples = array("h")
    samples.frombytes(audio[:usable])
    if sys.byteorder != "little":
        samples.byteswap()
    return samples


def _pcm16_from_samples(samples: array) -> bytes:
    if sys.byteorder != "little":
        samples = array("h", samples)
        samples.byteswap()
    return samples.tobytes()


def resample_pcm16(audio: bytes, source_rate: int, target_rate: int) -> bytes:
    """Resample mono PCM16 between telephony and pipeline sample rates."""
    if source_rate <= 0 or target_rate <= 0:
        raise ValueError("Sample rates must be positive")
    if source_rate == target_rate:
        return audio[: len(audio) - (len(audio) % 2)]

    samples = _samples_from_pcm16(audio)
    if not samples:
        return b""

    if target_rate > source_rate:
        count = max(1, round(len(samples) * target_rate / source_rate))
        output = array("h")
        last = len(samples) - 1
        for index in range(count):
            position = index * source_rate / target_rate
            left = int(position)
            if left >= last:
                output.append(samples[last])
                continue
            fraction = position - left
            value = samples[left] + (samples[left + 1] - samples[left]) * fraction
            output.append(int(round(value)))
        return _pcm16_from_samples(output)

    ratio = source_rate / target_rate
    count = max(1, int(len(samples) / ratio))
    output = array("h")
    for index in range(count):
        start = int(index * ratio)
        end = min(len(samples), max(start + 1, int((index + 1) * ratio)))
        window = samples[start:end]
        output.append(int(round(sum(window) / len(window))))
    return _pcm16_from_samples(output)


def mulaw_to_pcm16(payload: bytes, *, sample_rate: int = 16000) -> bytes:
    """Decode Twilio µ-law audio into mono PCM16 at ``sample_rate``."""
    if not payload:
        return b""
    decoded = array("h", (_ULAW_DECODE[value] for value in payload))
    return resample_pcm16(_pcm16_from_samples(decoded), TWILIO_SAMPLE_RATE, sample_rate)


def pcm16_to_mulaw(audio: bytes, *, sample_rate: int = 16000) -> bytes:
    """Encode mono PCM16 pipeline audio into Twilio µ-law."""
    resampled = resample_pcm16(audio, sample_rate, TWILIO_SAMPLE_RATE)
    samples = _samples_from_pcm16(resampled)
    return bytes(_ULAW_ENCODE[sample + 32768] for sample in samples)


def _phone_low_pass(taps: int = 63) -> tuple[float, ...]:
    # A Blackman-windowed sinc at 3.4 kHz limits foldover into the phone band
    # before the 2:1 decimation.  63 taps (rather than 31) keep the passband
    # flat to ~3 kHz and push foldover from just above 4 kHz below the 16-bit
    # noise floor, at a small, fixed CPU cost.
    cutoff = 3400 / 16000
    half = taps // 2
    values = []
    for index in range(taps):
        distance = index - half
        sinc = (
            math.sin(2 * math.pi * cutoff * distance) / (math.pi * distance)
            if distance
            else 2 * cutoff
        )
        angle = 2 * math.pi * index / (taps - 1)
        values.append(sinc * (0.42 - 0.5 * math.cos(angle) + 0.08 * math.cos(2 * angle)))
    gain = sum(values)
    return tuple(value / gain for value in values)


_PHONE_LOW_PASS = _phone_low_pass()


class PhoneAudioEncoder:
    """Keep the anti-alias filter and decimation phase across PCM packets.

    The input contract is mono PCM16 at 16 kHz (the pipeline wire format).  The
    carrier never feeds browser device audio here: it is the pipeline that owns
    the reply rate, so the phone output is independent of the browser's output
    rate.  ``flush`` drains the filter's group delay at the end of a reply;
    ``reset`` discards it so a stopped reply leaves nothing for the next one.
    """

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._history = deque([0] * len(_PHONE_LOW_PASS), maxlen=len(_PHONE_LOW_PASS))
        self._emit_next = False
        self._fed = False
        self._flushed = False

    def _filter(self) -> int:
        value = round(sum(map(float.__mul__, _PHONE_LOW_PASS, self._history)))
        return _ULAW_ENCODE[max(-32768, min(32767, value)) + 32768]

    def encode(self, audio: bytes, *, sample_rate: int) -> bytes:
        if sample_rate != 16000:
            return pcm16_to_mulaw(audio, sample_rate=sample_rate)
        samples = _samples_from_pcm16(audio)
        if not samples:
            return b""
        self._fed = True
        self._flushed = False
        history = self._history
        emit_next = self._emit_next
        output = bytearray()
        for sample in samples:
            history.append(sample)
            if emit_next:
                output.append(self._filter())
            emit_next = not emit_next
        self._emit_next = emit_next
        return bytes(output)

    def flush(self) -> bytes:
        """Emit the filter's remaining group delay as silence-padded tail."""
        if not self._fed or self._flushed:
            return b""
        self._flushed = True
        history = self._history
        emit_next = self._emit_next
        output = bytearray()
        for _ in range(len(_PHONE_LOW_PASS)):
            history.append(0)
            if emit_next:
                output.append(self._filter())
            emit_next = not emit_next
        self._emit_next = emit_next
        return bytes(output)


class MediaStreamRejected(Exception):
    """A media stream cannot be served and should be closed with a clear error."""

    def __init__(self, detail: str, *, close_code: int) -> None:
        super().__init__(detail)
        self.detail = detail
        self.close_code = close_code


@dataclass(frozen=True)
class MediaStreamTarget:
    call_id: str
    session_id: str
    workspace_id: str
    stream_sid: str
    greeting: str
    turn_count: int


def _custom_parameter(parameters: dict[str, Any], name: str) -> str:
    value = parameters.get(name)
    return "" if value is None else str(value).strip()


def resolve_media_stream_target(
    engine: Engine,
    *,
    call_sid: str,
    stream_sid: str,
    account_sid: str,
    custom_parameters: dict[str, Any],
) -> MediaStreamTarget:
    """Resolve and validate the call/session pair behind a Twilio stream.

    ``call_id`` and ``session_id`` arrive through ``start.customParameters``.
    The lookup is intentionally explicit: unknown, ended, cross-workspace, and
    mismatched calls or runtime sessions are rejected rather than guessed.
    """
    settings = get_settings()
    call_sid = call_sid.strip()
    stream_sid = stream_sid.strip()
    account_sid = account_sid.strip()
    if not call_sid:
        raise MediaStreamRejected(
            "Twilio start event is missing start.callSid",
            close_code=CLOSE_INVALID_PROTOCOL,
        )
    if not stream_sid:
        raise MediaStreamRejected(
            "Twilio start event is missing start.streamSid",
            close_code=CLOSE_INVALID_PROTOCOL,
        )
    call_id = _custom_parameter(custom_parameters, "call_id")
    session_id = _custom_parameter(custom_parameters, "session_id")
    if not session_id:
        raise MediaStreamRejected(
            "Twilio customParameters must include session_id",
            close_code=CLOSE_INVALID_PROTOCOL,
        )

    expected_token = settings.telephony_media_token
    if expected_token:
        provided_token = _custom_parameter(custom_parameters, "token")
        if not hmac.compare_digest(provided_token, expected_token):
            raise MediaStreamRejected(
                "Twilio media token is missing or invalid",
                close_code=CLOSE_CONFLICT,
            )

    with Session(engine) as session:
        if call_id:
            call = session.get(Call, call_id)
            if call is None:
                raise MediaStreamRejected(
                    f"Unknown call '{call_id}'",
                    close_code=CLOSE_UNKNOWN_TARGET,
                )
        else:
            call = session.exec(
                select(Call).where(Call.provider_call_id == call_sid)
            ).first()
            if call is None:
                raise MediaStreamRejected(
                    f"Unknown Twilio call '{call_sid}'",
                    close_code=CLOSE_UNKNOWN_TARGET,
                )

        if call.status in TERMINAL_CALL_STATUSES or call.ended_at is not None:
            raise MediaStreamRejected(
                f"Call '{call.id}' has already ended",
                close_code=CLOSE_CONFLICT,
            )
        if not call.agent_id:
            raise MediaStreamRejected(
                f"Call '{call.id}' has no assigned agent",
                close_code=CLOSE_CONFLICT,
            )
        if call.provider_call_id and call.provider_call_id != call_sid:
            raise MediaStreamRejected(
                "Twilio CallSid does not match the stored call",
                close_code=CLOSE_CONFLICT,
            )

        workspace_id = call.workspace_id
        with TenantSession(engine, workspace_id=workspace_id) as tenant:
            runtime = tenant.get(RuntimeSession, session_id)
            if runtime is None:
                raise MediaStreamRejected(
                    f"Unknown runtime session '{session_id}'",
                    close_code=CLOSE_UNKNOWN_TARGET,
                )
            if runtime.status != "active" or runtime.ended_at is not None:
                raise MediaStreamRejected(
                    f"Runtime session '{session_id}' has ended",
                    close_code=CLOSE_CONFLICT,
                )
            if runtime.agent_id != call.agent_id:
                raise MediaStreamRejected(
                    "Runtime session agent does not match the call",
                    close_code=CLOSE_CONFLICT,
                )
            if call.conversation_id and runtime.conversation_id != call.conversation_id:
                raise MediaStreamRejected(
                    "Runtime session conversation does not match the call",
                    close_code=CLOSE_CONFLICT,
                )
            if tenant.get(PhoneNumber, call.phone_number_id) is None:
                raise MediaStreamRejected(
                    "Call phone number is not in this workspace",
                    close_code=CLOSE_UNKNOWN_TARGET,
                )
            conversation = tenant.get(Conversation, runtime.conversation_id)
            greeting = ""
            if conversation is not None:
                greeting = next(
                    (
                        str(item.get("text", ""))
                        for item in conversation.transcript
                        if item.get("role") == "agent"
                    ),
                    "",
                )
            turn_count = runtime.turn_count
            runtime_conversation_id = runtime.conversation_id

        if not call.provider_call_id:
            call.provider_call_id = call_sid
        if call.conversation_id is None:
            call.conversation_id = runtime_conversation_id
        if call.status != "in_progress":
            call.status = "in_progress"
            call.outcome = "Connected"
        resolved_call_id = call.id
        session.add(call)
        session.commit()

    return MediaStreamTarget(
        call_id=resolved_call_id,
        session_id=session_id,
        workspace_id=workspace_id,
        stream_sid=stream_sid,
        greeting=greeting,
        turn_count=turn_count,
    )


def finalize_media_stream(engine: Engine, target: MediaStreamTarget) -> None:
    """End the runtime session and close the call exactly once per stream."""
    with TenantSession(engine, workspace_id=target.workspace_id) as session:
        runtime = session.get(RuntimeSession, target.session_id)
        if runtime is not None and runtime.status != "ended":
            try:
                end_session(session, runtime)
            except Exception:  # noqa: BLE001 - call cleanup must still run
                logger.exception(
                    "Failed to end runtime session %s for media stream",
                    target.session_id,
                )

        call = session.get(Call, target.call_id)
        if call is None or call.ended_at is not None:
            return
        if call.status in TERMINAL_CALL_STATUSES:
            return

        now = utcnow()
        call.status = "completed"
        call.outcome = "Completed"
        call.duration_sec = max(
            0, int((now - as_utc(call.started_at)).total_seconds())
        )
        call.ended_at = now
        session.add(call)
        session.commit()


def create_audio_pipeline(
    *,
    engine: Engine,
    session_id: str,
    emit: EmitEvent,
    send_audio: SendAudio,
) -> Any:
    """Build the existing Pipecat pipeline lazily so the API runs without it."""
    from app.audio_pipeline import LocalAudioPipeline

    return LocalAudioPipeline(
        engine=engine,
        session_id=session_id,
        emit=emit,
        send_audio=send_audio,
    )


def _parse_start(
    payload: dict[str, Any],
) -> tuple[str, str, str, dict[str, Any]]:
    start = payload.get("start")
    if not isinstance(start, dict):
        raise MediaStreamRejected(
            "Twilio start event is missing start",
            close_code=CLOSE_INVALID_PROTOCOL,
        )
    call_sid = str(start.get("callSid", "")).strip()
    stream_sid = str(start.get("streamSid") or payload.get("streamSid") or "").strip()
    account_sid = str(start.get("accountSid", "")).strip()
    custom = start.get("customParameters") or {}
    if not isinstance(custom, dict):
        raise MediaStreamRejected(
            "Twilio start.customParameters must be an object",
            close_code=CLOSE_INVALID_PROTOCOL,
        )
    media_format = start.get("mediaFormat") or {}
    if not isinstance(media_format, dict):
        raise MediaStreamRejected(
            "Twilio start.mediaFormat must be an object",
            close_code=CLOSE_INVALID_PROTOCOL,
        )
    encoding = str(media_format.get("encoding", TWILIO_ENCODING)).strip().lower()
    try:
        sample_rate = int(media_format.get("sampleRate", TWILIO_SAMPLE_RATE))
        channels = int(media_format.get("channels", 1))
    except (TypeError, ValueError) as exc:
        raise MediaStreamRejected(
            "Twilio media format is invalid",
            close_code=CLOSE_INVALID_PROTOCOL,
        ) from exc
    if encoding not in {TWILIO_ENCODING, "audio/mulaw", "mulaw", "pcmu"}:
        raise MediaStreamRejected(
            f"Unsupported Twilio media encoding '{encoding}'",
            close_code=CLOSE_INVALID_PROTOCOL,
        )
    if sample_rate != TWILIO_SAMPLE_RATE or channels != 1:
        raise MediaStreamRejected(
            "Twilio media must be 8 kHz mono",
            close_code=CLOSE_INVALID_PROTOCOL,
        )
    return call_sid, stream_sid, account_sid, custom


async def _await_start(websocket: WebSocket) -> dict[str, Any]:
    while True:
        message = await websocket.receive()
        if message["type"] == "websocket.disconnect":
            raise WebSocketDisconnect(code=message.get("code", 1000))
        raw = message.get("text")
        if raw is None:
            raise MediaStreamRejected(
                "Twilio media stream must send JSON text frames",
                close_code=CLOSE_INVALID_PROTOCOL,
            )
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise MediaStreamRejected(
                "Twilio media stream sent invalid JSON",
                close_code=CLOSE_INVALID_PROTOCOL,
            ) from exc
        if not isinstance(payload, dict):
            raise MediaStreamRejected(
                "Twilio media stream messages must be JSON objects",
                close_code=CLOSE_INVALID_PROTOCOL,
            )

        event = str(payload.get("event", ""))
        if event == "connected":
            continue
        if event == "start":
            return payload
        if event == "stop":
            raise WebSocketDisconnect(code=1000)
        if event == "media":
            raise MediaStreamRejected(
                "Twilio sent media before the start event",
                close_code=CLOSE_INVALID_PROTOCOL,
            )
        logger.debug("Ignoring Twilio event %r before start", event)


async def _send_error(websocket: WebSocket, detail: str) -> None:
    try:
        await websocket.send_json({"type": "error", "detail": detail})
    except Exception:  # noqa: BLE001 - the socket may already be closed
        pass


async def _close(websocket: WebSocket, code: int) -> None:
    try:
        await websocket.close(code=code)
    except Exception:  # noqa: BLE001 - the socket may already be closed
        pass


class TwilioMediaBridge:
    """Own the pipeline and Twilio JSON protocol for one media stream."""

    def __init__(
        self,
        *,
        websocket: WebSocket,
        engine: Engine,
        target: MediaStreamTarget,
        settings: Settings,
    ) -> None:
        self._websocket = websocket
        self._engine = engine
        self._target = target
        self._sample_rate = settings.audio_sample_rate
        self._encoder = PhoneAudioEncoder()
        self._send_lock = asyncio.Lock()
        self._pipeline: Any | None = None
        self._closed = False
        self._finalized = False

    async def start(self) -> None:
        try:
            self._pipeline = create_audio_pipeline(
                engine=self._engine,
                session_id=self._target.session_id,
                emit=self._emit,
                send_audio=self._send_audio,
            )
            await self._pipeline.start()
        except Exception as exc:  # noqa: BLE001 - report startup failures to Twilio
            raise MediaStreamRejected(
                f"Audio pipeline failed to start: {exc}",
                close_code=CLOSE_PIPELINE_FAILED,
            ) from exc

        self._sample_rate = int(
            getattr(self._pipeline, "sample_rate", self._sample_rate)
        )
        await self._send_json(
            {
                "event": "mark",
                "streamSid": self._target.stream_sid,
                "mark": {"name": "oneone.media.ready"},
            }
        )
        greeting = self._target.greeting.strip()
        if self._target.turn_count == 0 and greeting:
            await self._pipeline.say(greeting)

    async def run(self) -> None:
        if self._pipeline is None:
            raise MediaStreamRejected(
                "Audio pipeline is not started",
                close_code=CLOSE_PIPELINE_FAILED,
            )

        while True:
            message = await self._websocket.receive()
            if message["type"] == "websocket.disconnect":
                return
            raw = message.get("text")
            if raw is None:
                logger.debug("Ignoring binary frame on Twilio media stream")
                continue
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError:
                logger.warning("Ignoring invalid JSON on Twilio media stream")
                continue
            if not isinstance(payload, dict):
                logger.warning("Ignoring non-object message on Twilio media stream")
                continue

            event = str(payload.get("event", ""))
            if event == "media":
                await self._handle_media(payload)
            elif event == "stop":
                return
            elif event in {"connected", "mark", "dtmf"}:
                continue
            else:
                logger.debug("Ignoring Twilio media event %r", event)

    async def _handle_media(self, payload: dict[str, Any]) -> None:
        media = payload.get("media")
        if not isinstance(media, dict):
            return
        track = str(media.get("track", "inbound"))
        if track and track != "inbound":
            return
        encoded = media.get("payload")
        if not isinstance(encoded, str) or not encoded:
            return
        try:
            audio = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError):
            logger.warning("Ignoring invalid base64 media payload from Twilio")
            return
        pcm = mulaw_to_pcm16(audio, sample_rate=self._sample_rate)
        if pcm:
            await self._pipeline.push_audio(pcm)

    async def _emit(self, message: dict[str, Any]) -> None:
        """Runtime events are for local observability, not the Twilio protocol."""
        event_type = str(message.get("type", ""))
        if event_type in {"audio.started", "audio.interrupted"}:
            self._encoder.reset()
        if event_type == "audio.completed":
            # Drain the encoder's group delay before the reply is considered
            # finished so the final syllable is not clipped.
            await self._send_mulaw(self._encoder.flush())
        if event_type == "error":
            logger.warning(
                "Media session %s runtime error: %s",
                self._target.session_id,
                message.get("detail"),
            )
        else:
            logger.debug(
                "Media session %s runtime event: %s",
                self._target.session_id,
                event_type,
            )

    async def _send_audio(self, audio: bytes) -> None:
        if not audio or self._closed:
            return
        await self._send_mulaw(
            self._encoder.encode(audio, sample_rate=self._sample_rate)
        )

    async def _send_mulaw(self, payload: bytes) -> None:
        if not payload or self._closed:
            return
        for index in range(0, len(payload), TWILIO_CHUNK_BYTES):
            chunk = payload[index : index + TWILIO_CHUNK_BYTES]
            if not chunk:
                continue
            await self._send_json(
                {
                    "event": "media",
                    "streamSid": self._target.stream_sid,
                    "media": {"payload": base64.b64encode(chunk).decode("ascii")},
                }
            )

    async def _send_json(self, payload: dict[str, Any]) -> None:
        try:
            async with self._send_lock:
                await self._websocket.send_json(payload)
        except Exception:  # noqa: BLE001 - the socket may close mid-reply
            logger.debug(
                "Media session %s could not send a Twilio message",
                self._target.session_id,
                exc_info=True,
            )

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._pipeline is not None:
            try:
                await self._pipeline.stop()
            except Exception:  # noqa: BLE001 - shutdown must not mask disconnect
                logger.exception(
                    "Failed to stop media pipeline for session %s",
                    self._target.session_id,
                )
        if self._finalized:
            return
        self._finalized = True
        try:
            await run_in_threadpool(finalize_media_stream, self._engine, self._target)
        except Exception:  # noqa: BLE001 - cleanup is best effort on disconnect
            logger.exception(
                "Failed to finalize media stream for session %s",
                self._target.session_id,
            )


async def run_twilio_media_stream(websocket: WebSocket, engine: Engine) -> None:
    """Serve one Twilio Media Streams WebSocket connection."""
    settings = get_settings()
    await websocket.accept()

    if (
        not settings.telephony_legacy_media_enabled
        or not settings.telephony_media_token.strip()
    ):
        await _send_error(
            websocket,
            "Legacy Twilio media is disabled; use the dedicated voice-worker pipeline.",
        )
        await _close(websocket, CLOSE_FORBIDDEN)
        return

    if not audio_available(settings):
        await _send_error(
            websocket,
            (
                "Local audio is unavailable. Install the audio extra "
                "(uv sync --extra audio), ensure ffmpeg is on PATH, and download "
                "the Whisper model."
            ),
        )
        await _close(websocket, CLOSE_AUDIO_UNAVAILABLE)
        return

    bridge: TwilioMediaBridge | None = None
    try:
        start_payload = await _await_start(websocket)
        call_sid, stream_sid, account_sid, custom = _parse_start(start_payload)
        target = await run_in_threadpool(
            resolve_media_stream_target,
            engine,
            call_sid=call_sid,
            stream_sid=stream_sid,
            account_sid=account_sid,
            custom_parameters=custom,
        )
        bridge = TwilioMediaBridge(
            websocket=websocket,
            engine=engine,
            target=target,
            settings=settings,
        )
        await bridge.start()
        await bridge.run()
    except MediaStreamRejected as exc:
        logger.warning("Twilio media stream rejected: %s", exc.detail)
        await _send_error(websocket, exc.detail)
        await _close(websocket, exc.close_code)
    except WebSocketDisconnect:
        pass
    except Exception:  # noqa: BLE001 - never leak an unhandled stream failure
        logger.exception("Twilio media stream failed")
        await _close(websocket, CLOSE_PIPELINE_FAILED)
    finally:
        if bridge is not None:
            await bridge.close()
