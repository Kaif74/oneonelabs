"""Production Twilio carrier media: authorization, framing, and worker bridge.

An inbound or individual outbound Twilio call fetches TwiML that starts a Media
Streams WebSocket. The stream URL carries a short-lived, HMAC-signed,
single-use authorization bound to the verified account, call SID, workspace,
number, call, runtime session, pinned release and ownership generation. After
validation the carrier audio is bridged to the shared worker execution path via
``voice_gateway.relay_voice_session`` (dedicated worker pool) or
``deepgram_audio.stream_deepgram`` (single-process fallback), reusing admission,
ownership fencing, capacity, interruption and finalization.

Twilio speaks base64 µ-law 8 kHz; the worker path speaks raw little-endian
PCM16 mono 16 kHz. The adapter in this module owns the conversion, Twilio
sequencing (``mark``/``clear``), bounded DTMF handling and bounded silence.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import hmac
import json
import logging
import secrets
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any
from xml.sax.saxutils import escape, quoteattr

from fastapi import WebSocket, WebSocketDisconnect
from sqlalchemy.engine import Engine
from sqlmodel import Session, select

from app import telemetry, voice_playback_metrics
from app.carrier import CarrierAuthenticationError
from app.core.config import Settings, get_settings
from app.core.db import TenantSession
from app.deepgram_audio import speech_config, stream_deepgram
from app.limits import acquire_socket, release_socket
from app.models import Call, Conversation, PhoneNumber, RuntimeSession, utcnow
from app.publication import AgentRelease
from app.session_lifecycle import as_utc, session_deadline_expired
from app.telemetry import session_ref
from app.telephony_media import (
    TWILIO_CHUNK_BYTES,
    TWILIO_SAMPLE_RATE,
    PhoneAudioEncoder,
    mulaw_to_pcm16,
)
from app.voice_gateway import relay_voice_session

logger = logging.getLogger("oneone.carrier_media")

STREAM_PATH = "/api/v1/telephony/twilio/stream"
TOKEN_FORMAT_VERSION = 1
ALLOWED_DTMF = frozenset("0123456789*#ABCD")
MAX_DTMF_DIGITS = 32
TERMINAL_CALL_STATUSES = frozenset({"completed", "missed", "failed", "voicemail"})
# A mark is echoed when Twilio reaches it in the playback buffer. Wait for the
# final mark before closing the stream so the last word is not discarded.
PLAYBACK_TAIL_SECONDS = 0.15
PLAYBACK_DRAIN_MARGIN_SECONDS = 5.0

CLOSE_INVALID_PROTOCOL = 4400
CLOSE_FORBIDDEN = 4403
CLOSE_UNKNOWN_TARGET = 4404
CLOSE_CONFLICT = 4409
CLOSE_MEDIA_FAILED = 1011


class MediaAuthorizationError(Exception):
    """A carrier media request is not authorized; carries a websocket close code."""

    def __init__(self, detail: str, *, close_code: int = CLOSE_FORBIDDEN) -> None:
        super().__init__(detail)
        self.detail = detail
        self.close_code = close_code


class CarrierTransferError(Exception):
    """A human transfer could not be completed; detail is operator-safe."""


# ---------------------------------------------------------------------------
# Media authorization token
# ---------------------------------------------------------------------------


def _b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


def _canonical(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


def media_secret(settings: Settings) -> str:
    secret = (settings.voice_worker_secret or settings.secret_key or "").strip()
    if not secret:
        raise MediaAuthorizationError(
            "Carrier media signing secret is not configured", close_code=CLOSE_FORBIDDEN
        )
    return secret


@dataclass(frozen=True)
class MediaClaims:
    jti: str
    call_id: str
    session_id: str
    workspace_id: str
    account_sid: str
    call_sid: str
    phone_number_id: str
    release_id: str
    generation: int
    issued_at: int
    expires_at: int


def mint_media_token(
    secret: str,
    *,
    call_id: str,
    session_id: str,
    workspace_id: str,
    account_sid: str,
    call_sid: str,
    phone_number_id: str,
    release_id: str | None,
    generation: int,
    ttl_seconds: int,
) -> str:
    issued_at = int(time.time())
    claims = {
        "v": TOKEN_FORMAT_VERSION,
        "jti": secrets.token_urlsafe(18),
        "call_id": call_id,
        "session_id": session_id,
        "workspace_id": workspace_id,
        "account_sid": account_sid,
        "call_sid": call_sid,
        "phone_number_id": phone_number_id,
        "release_id": release_id or "",
        "generation": int(generation),
        "issued_at": issued_at,
        "expires_at": issued_at + max(1, int(ttl_seconds)),
    }
    body = _b64encode(_canonical(claims))
    signature = _b64encode(
        hmac.new(secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest()
    )
    return f"{body}.{signature}"


def verify_media_token(secret: str, token: str, *, now: int | None = None) -> MediaClaims:
    if not token or "." not in token:
        raise MediaAuthorizationError("Media authorization is missing", close_code=CLOSE_FORBIDDEN)
    body, _, signature = token.partition(".")
    expected = _b64encode(
        hmac.new(secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest()
    )
    if not hmac.compare_digest(expected, signature):
        raise MediaAuthorizationError("Media authorization is invalid", close_code=CLOSE_FORBIDDEN)
    try:
        claims = json.loads(_b64decode(body).decode("utf-8"))
    except (binascii.Error, ValueError, UnicodeDecodeError) as exc:
        raise MediaAuthorizationError(
            "Media authorization is malformed", close_code=CLOSE_FORBIDDEN
        ) from exc
    if not isinstance(claims, dict) or claims.get("v") != TOKEN_FORMAT_VERSION:
        raise MediaAuthorizationError(
            "Media authorization has an unsupported format", close_code=CLOSE_FORBIDDEN
        )
    reference = int(now if now is not None else time.time())
    try:
        issued_at = int(claims["issued_at"])
        expires_at = int(claims["expires_at"])
        generation = int(claims.get("generation", 0))
    except (KeyError, TypeError, ValueError) as exc:
        raise MediaAuthorizationError(
            "Media authorization is malformed", close_code=CLOSE_FORBIDDEN
        ) from exc
    if reference > expires_at:
        raise MediaAuthorizationError("Media authorization expired", close_code=CLOSE_CONFLICT)
    if issued_at > reference + 5:
        raise MediaAuthorizationError(
            "Media authorization is not valid yet", close_code=CLOSE_FORBIDDEN
        )
    return MediaClaims(
        jti=str(claims.get("jti", "")),
        call_id=str(claims.get("call_id", "")),
        session_id=str(claims.get("session_id", "")),
        workspace_id=str(claims.get("workspace_id", "")),
        account_sid=str(claims.get("account_sid", "")),
        call_sid=str(claims.get("call_sid", "")),
        phone_number_id=str(claims.get("phone_number_id", "")),
        release_id=str(claims.get("release_id", "")),
        generation=generation,
        issued_at=issued_at,
        expires_at=expires_at,
    )


def public_media_stream_url(settings: Settings) -> str:
    override = settings.telephony_media_url.strip()
    if override:
        if override.startswith(("wss://", "ws://")):
            return override
        raise MediaAuthorizationError(
            "ONEONE_TELEPHONY_MEDIA_URL must be a ws(s) URL", close_code=CLOSE_FORBIDDEN
        )
    base = settings.telephony_canonical_base_url
    if not base:
        raise MediaAuthorizationError(
            "Set ONEONE_TELEPHONY_PUBLIC_BASE_URL to the externally visible carrier media base URL",
            close_code=CLOSE_FORBIDDEN,
        )
    if base.startswith("https://"):
        return "wss://" + base[len("https://") :] + STREAM_PATH
    if base.startswith("http://"):
        return "ws://" + base[len("http://") :] + STREAM_PATH
    raise MediaAuthorizationError(
        "The configured carrier media base URL must be an http(s) URL",
        close_code=CLOSE_FORBIDDEN,
    )


def build_stream_twiml(
    settings: Settings, *, token: str, call_id: str, prefix: str = ""
) -> str:
    url = public_media_stream_url(settings)
    opening = "<Response>"
    if prefix:
        opening += f'<Say voice="alice">{escape(prefix)}</Say>'
    return (
        opening
        + "<Connect><Stream url="
        + quoteattr(url)
        + ">"
        + f"<Parameter name={quoteattr('token')} value={quoteattr(token)}/>"
        + f"<Parameter name={quoteattr('call_id')} value={quoteattr(call_id)}/>"
        + "</Stream></Connect></Response>"
    )


def media_twiml_for_session(
    settings: Settings, *, call: Call, runtime: RuntimeSession, prefix: str = ""
) -> str:
    """Mint a short-lived media authorization and return the stream TwiML.

    ``prefix`` optionally prepends a spoken disclosure. Twilio plays it fully
    before connecting the stream, so disclosure-mode recording can start on the
    same response that announces it.
    """

    secret = media_secret(settings)
    token = mint_media_token(
        secret,
        call_id=call.id,
        session_id=runtime.id,
        workspace_id=runtime.workspace_id,
        account_sid=call.carrier_account_sid or "",
        call_sid=call.provider_call_id or "",
        phone_number_id=call.phone_number_id,
        release_id=runtime.release_id,
        generation=runtime.voice_generation,
        ttl_seconds=settings.telephony_media_token_ttl_seconds,
    )
    return build_stream_twiml(settings, token=token, call_id=call.id, prefix=prefix)


# ---------------------------------------------------------------------------
# Target resolution
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class MediaTarget:
    call_id: str
    session_id: str
    conversation_id: str
    workspace_id: str
    call_sid: str
    stream_sid: str
    release_id: str
    generation: int
    deadline: datetime | None


def resolve_media_target(engine: Engine, claims: MediaClaims, *, stream_sid: str) -> MediaTarget:
    """Validate every binding before any provider execution."""

    settings = get_settings()
    with TenantSession(engine, workspace_id=claims.workspace_id) as session:
        call = session.get(Call, claims.call_id)
        if call is None or call.workspace_id != claims.workspace_id:
            raise MediaAuthorizationError("Call not found", close_code=CLOSE_UNKNOWN_TARGET)
        if call.status in TERMINAL_CALL_STATUSES:
            raise MediaAuthorizationError("Call has ended", close_code=CLOSE_CONFLICT)
        if call.provider_call_id and call.provider_call_id != claims.call_sid:
            raise MediaAuthorizationError(
                "Media call does not match the carrier call", close_code=CLOSE_CONFLICT
            )
        if call.runtime_session_id != claims.session_id:
            raise MediaAuthorizationError(
                "Media session is not bound to this call", close_code=CLOSE_CONFLICT
            )
        runtime = session.get(RuntimeSession, claims.session_id)
        if runtime is None or runtime.workspace_id != claims.workspace_id:
            raise MediaAuthorizationError(
                "Runtime session not found", close_code=CLOSE_UNKNOWN_TARGET
            )
        if runtime.status != "active":
            raise MediaAuthorizationError("Runtime session has ended", close_code=CLOSE_CONFLICT)
        if runtime.agent_id != call.agent_id:
            raise MediaAuthorizationError(
                "Media call agent does not match the session", close_code=CLOSE_CONFLICT
            )
        if session_deadline_expired(runtime, settings):
            raise MediaAuthorizationError(
                "The session reached its maximum duration", close_code=CLOSE_CONFLICT
            )
        if call.phone_number_id != claims.phone_number_id:
            raise MediaAuthorizationError(
                "Media call number does not match", close_code=CLOSE_CONFLICT
            )
        number = session.get(PhoneNumber, claims.phone_number_id)
        if number is None or number.workspace_id != claims.workspace_id:
            raise MediaAuthorizationError("Phone number not found", close_code=CLOSE_UNKNOWN_TARGET)
        if claims.account_sid and not _account_matches(call, claims.account_sid):
            raise MediaAuthorizationError(
                "Media call does not belong to this carrier account", close_code=CLOSE_CONFLICT
            )
        if runtime.release_id and runtime.release_id != claims.release_id:
            raise MediaAuthorizationError(
                "Media session release does not match", close_code=CLOSE_CONFLICT
            )
        if runtime.release_id:
            release = session.get(AgentRelease, runtime.release_id)
            if release is None or release.agent_id != runtime.agent_id:
                raise MediaAuthorizationError(
                    "Pinned release is unavailable", close_code=CLOSE_CONFLICT
                )
        if runtime.admission_checked_at is None and not settings.license_dev_mode:
            # Explicit compatibility rule: media may only attach to a session
            # that was admitted through the runtime admission path. Legacy calls
            # without persisted admission evidence are rejected here.
            raise MediaAuthorizationError(
                "Media session has no persisted admission evidence",
                close_code=CLOSE_CONFLICT,
            )
        if runtime.voice_generation != claims.generation:
            raise MediaAuthorizationError(
                "Media authorization is stale for the current owner",
                close_code=CLOSE_CONFLICT,
            )
        return MediaTarget(
            call_id=call.id,
            session_id=runtime.id,
            conversation_id=runtime.conversation_id,
            workspace_id=runtime.workspace_id,
            call_sid=claims.call_sid,
            stream_sid=stream_sid,
            release_id=runtime.release_id or "",
            generation=claims.generation,
            deadline=as_utc(runtime.session_deadline_at)
            if runtime.session_deadline_at is not None
            else None,
        )


def _account_matches(call: Call, account_sid: str) -> bool:
    stored = (call.carrier_account_sid or "").strip().lower()
    if not stored:
        return True
    return stored == account_sid.strip().lower()


def consume_media_authorization(claims: MediaClaims) -> bool:
    """Consume the single-use authorization so a replay cannot reconnect."""

    from app.voice_registry import consume_assignment_proof

    ttl = max(1, claims.expires_at - int(time.time()))
    return bool(consume_assignment_proof(claims.jti, ttl_seconds=ttl))


# ---------------------------------------------------------------------------
# DTMF
# ---------------------------------------------------------------------------


def record_dtmf(engine: Engine, target: MediaTarget, digit: str) -> None:
    """Record a bounded, typed DTMF digit; unsupported digits are ignored."""

    normalized = (digit or "").strip().upper()
    if normalized not in ALLOWED_DTMF:
        return
    try:
        with TenantSession(engine, workspace_id=target.workspace_id) as session:
            conversation = session.get(Conversation, target.conversation_id)
            if conversation is None:
                return
            transcript = [dict(item) for item in conversation.transcript]
            digits = sum(1 for item in transcript if item.get("role") == "dtmf")
            if digits >= MAX_DTMF_DIGITS:
                return
            transcript.append({"role": "dtmf", "text": normalized})
            conversation.transcript = transcript
            session.add(conversation)
            session.commit()
    except Exception as exc:  # noqa: BLE001 - DTMF is best effort
        logger.info("DTMF recording failed call=%s error=%s", target.call_id, type(exc).__name__)


# ---------------------------------------------------------------------------
# Twilio Media Streams adapter
# ---------------------------------------------------------------------------


def _parse_start(payload: dict[str, Any]) -> dict[str, Any]:
    if payload.get("event") != "start":
        raise MediaAuthorizationError(
            "Expected a media start event", close_code=CLOSE_INVALID_PROTOCOL
        )
    start = payload.get("start") or {}
    media_format = start.get("mediaFormat") or {}
    encoding = str(media_format.get("encoding", "")).lower()
    if encoding not in {"audio/x-mulaw", "audio/mulaw", "mulaw", "pcmu"}:
        raise MediaAuthorizationError(
            "Unsupported carrier audio encoding", close_code=CLOSE_INVALID_PROTOCOL
        )
    if int(media_format.get("sampleRate", 0) or 0) != 8000:
        raise MediaAuthorizationError(
            "Unsupported carrier sample rate", close_code=CLOSE_INVALID_PROTOCOL
        )
    if int(media_format.get("channels", 1) or 1) != 1:
        raise MediaAuthorizationError(
            "Unsupported carrier channel count", close_code=CLOSE_INVALID_PROTOCOL
        )
    stream_sid = str(start.get("streamSid", "")).strip()
    call_sid = str(start.get("callSid", "")).strip()
    account_sid = str(start.get("accountSid", "")).strip()
    custom = start.get("customParameters") or {}
    token = str(custom.get("token", "")).strip()
    call_id = str(custom.get("call_id", "")).strip()
    if not stream_sid or not call_sid or not token or not call_id:
        raise MediaAuthorizationError(
            "Media start is missing required parameters", close_code=CLOSE_INVALID_PROTOCOL
        )
    return {
        "stream_sid": stream_sid,
        "call_sid": call_sid,
        "account_sid": account_sid,
        "token": token,
        "call_id": call_id,
    }


async def _await_start(websocket: WebSocket, *, timeout_seconds: float = 20.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_seconds
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise MediaAuthorizationError(
                "Media handshake timed out", close_code=CLOSE_INVALID_PROTOCOL
            )
        try:
            message = await asyncio.wait_for(websocket.receive(), timeout=remaining)
        except TimeoutError as exc:
            raise MediaAuthorizationError(
                "Media handshake timed out", close_code=CLOSE_INVALID_PROTOCOL
            ) from exc
        if message.get("type") == "websocket.disconnect":
            raise WebSocketDisconnect(code=1000)
        text = message.get("text")
        if text is None:
            continue
        try:
            payload = json.loads(text)
        except ValueError as exc:
            raise MediaAuthorizationError(
                "Malformed media control message", close_code=CLOSE_INVALID_PROTOCOL
            ) from exc
        if not isinstance(payload, dict):
            raise MediaAuthorizationError(
                "Malformed media control message", close_code=CLOSE_INVALID_PROTOCOL
            )
        event = payload.get("event")
        if event == "connected":
            continue
        if event == "start":
            return _parse_start(payload)
        if event == "stop":
            raise WebSocketDisconnect(code=1000)
        raise MediaAuthorizationError(
            "Expected a media start event", close_code=CLOSE_INVALID_PROTOCOL
        )


@dataclass(frozen=True)
class _DrainMark:
    """A carrier playback mark plus the send timestamp it measures from.

    ``sent_at`` is the monotonic time of the final outbound PCM chunk the mark
    follows; the echo latency is ``now - sent_at``. ``cleared`` distinguishes a
    mark released by a clear (barge-in) from a normal drain.
    """

    name: str
    playback_id: str | None
    event: asyncio.Event
    sent_at: float | None
    cleared: bool = False


class TwilioMediaStreamIO:
    """Presents the browser ``VoiceIO`` interface over a Twilio Media Stream."""
    expects_playback_ack = True

    def __init__(
        self,
        websocket: WebSocket,
        *,
        stream_sid: str,
        engine: Engine,
        target: MediaTarget,
        sample_rate: int,
        silence_timeout_seconds: int,
        on_dtmf: Callable[[str], None] | None = None,
    ) -> None:
        self._websocket = websocket
        self.stream_sid = stream_sid
        self.engine = engine
        self.target = target
        self.sample_rate = sample_rate
        self._encoder = PhoneAudioEncoder()
        self.silence_timeout_seconds = silence_timeout_seconds
        self.on_dtmf = on_dtmf
        self.last_inbound_at = time.monotonic()
        self.playing = False
        self.closed = False
        self.silence_exceeded = False
        self.outcome: str | None = None
        self.assignment_generation: int | None = None
        self.received_speech = False
        self.confirmed_reply = False
        self.diagnostic_digits = ""
        self._recognized_turn = False
        self._completed_reply = False
        self._pending_reply = False
        self._mark_counter = 0
        self._send_lock = asyncio.Lock()
        # Twilio queues outbound media, so synthesis completion is not playback
        # completion. A mark placed after the final chunk is echoed once the
        # carrier reaches it; only then is it safe to close the media socket.
        # The mark carries the reply's playback id so a delayed echo cannot be
        # mistaken for a later reply.
        self._drain_mark: _DrainMark | None = None
        self._queued_audio_seconds = 0.0
        self._pending_playback_seconds = 0.0
        self._current_playback_id: str | None = None
        self._estimated_playback_end: float | None = None
        self._playback_finished_at: float | None = None
        # Carrier mark evidence: the outcome and send-to-mark latency of the
        # most recent drain (``drained`` | ``after_clear`` | ``timeout``).
        self._last_outbound_at: float | None = None
        self.last_mark_outcome: str | None = None
        self.last_send_to_mark_ms: float | None = None
        # Browser-shaped playback acknowledgments generated from Twilio marks.
        # ``receive`` returns them to the gateway like a browser would.
        self._pending_acks: deque[dict[str, Any]] = deque()
        # Wake ``receive`` when an ack is queued outside the reader path without
        # cancelling an in-flight websocket read (which could drop a frame).
        self._ack_event = asyncio.Event()
        self._receive_task: asyncio.Task | None = None

    @property
    def playback_drain_timeout_seconds(self) -> float:
        """Upper bound for waiting on the carrier's final playback mark."""
        return max(
            PLAYBACK_DRAIN_MARGIN_SECONDS,
            self._pending_playback_seconds + PLAYBACK_DRAIN_MARGIN_SECONDS,
        )

    def voice_assignment_started(self, generation: int) -> None:
        self.assignment_generation = generation

    async def receive(self) -> dict[str, Any]:
        while True:
            self._ack_event.clear()
            if self._pending_acks:
                return {
                    "type": "websocket.receive",
                    "text": json.dumps(self._pending_acks.popleft()),
                }
            if self._receive_task is None:
                self._receive_task = asyncio.create_task(self._websocket.receive())
            task = self._receive_task
            ack_wait = asyncio.create_task(self._ack_event.wait())
            try:
                done, _ = await asyncio.wait(
                    {task, ack_wait}, return_when=asyncio.FIRST_COMPLETED
                )
            finally:
                ack_wait.cancel()
            if task not in done:
                # An acknowledgment was queued while the carrier was silent;
                # return it without cancelling the pending websocket read.
                continue
            self._receive_task = None
            if task.cancelled():
                return {"type": "websocket.disconnect"}
            message = task.result()
            if message.get("type") == "websocket.disconnect":
                self.outcome = self.outcome or "disconnect"
                return {"type": "websocket.disconnect"}
            text = message.get("text")
            if text is None:
                continue
            try:
                payload = json.loads(text)
            except ValueError:
                continue
            if not isinstance(payload, dict):
                continue
            event = payload.get("event")
            if event == "media":
                pcm = self._decode_media(payload.get("media") or {})
                if pcm is not None:
                    # PCM transport remains active during caller silence. A small
                    # energy gate tracks audible input separately from packet arrival.
                    samples = memoryview(pcm).cast("h")
                    if samples and sum(value * value for value in samples) / len(samples) > 250**2:
                        self.received_speech = True
                        self.last_inbound_at = time.monotonic()
                    return {"type": "websocket.receive", "bytes": pcm}
                continue
            if event == "dtmf":
                digit = str((payload.get("dtmf") or {}).get("digit", ""))
                if digit in ALLOWED_DTMF and len(self.diagnostic_digits) < MAX_DTMF_DIGITS:
                    self.diagnostic_digits += digit
                if self.on_dtmf is not None:
                    self.on_dtmf(digit)
                continue
            if event == "stop":
                self.outcome = self.outcome or "ended"
                return {
                    "type": "websocket.receive",
                    "text": json.dumps({"type": "end"}),
                }
            if event == "mark":
                self._confirm_playback_mark(payload.get("mark") or {})
                continue
            # ``connected`` and any unknown event are absorbed.

    def _decode_media(self, media: dict[str, Any]) -> bytes | None:
        track = media.get("track")
        if track not in (None, "", "inbound", "inbound_track"):
            return None
        payload = media.get("payload") or ""
        if not payload:
            return None
        try:
            raw = base64.b64decode(payload, validate=True)
        except (binascii.Error, ValueError):
            return None
        if not raw:
            return None
        return mulaw_to_pcm16(raw, sample_rate=self.sample_rate)

    async def send_bytes(self, data: bytes) -> None:
        if self.closed or not data:
            return
        await self._send_mulaw(self._encoder.encode(data, sample_rate=self.sample_rate))

    async def _send_mulaw(self, payload: bytes) -> None:
        if not payload:
            return
        for offset in range(0, len(payload), TWILIO_CHUNK_BYTES):
            chunk = payload[offset : offset + TWILIO_CHUNK_BYTES]
            await self._send(
                {
                    "event": "media",
                    "streamSid": self.stream_sid,
                    "media": {"payload": base64.b64encode(chunk).decode("ascii")},
                }
            )
            if self.closed:
                return
            duration = len(chunk) / TWILIO_SAMPLE_RATE
            now = time.monotonic()
            self._last_outbound_at = now
            self._queued_audio_seconds += duration
            self._estimated_playback_end = max(now, self._estimated_playback_end or now) + duration

    async def send_json(self, event: dict[str, Any]) -> None:
        event_type = event.get("type")
        if event_type == "transcript.user" and event.get("final") and event.get("text"):
            self._recognized_turn = True
        elif event_type == "assistant.completed" and self._recognized_turn:
            self._completed_reply = True
            self._recognized_turn = False
        elif event_type == "audio.interrupted":
            self._encoder.reset()
            # Stop any audio Twilio has queued for playback so stale audio
            # cannot resume after a caller barge-in or ownership loss.
            playback_id = event.get("playback_id") or self._current_playback_id
            played_ms = self._estimated_played_ms()
            self.playing = False
            self._queued_audio_seconds = 0.0
            self._pending_playback_seconds = 0.0
            self._estimated_playback_end = None
            self._playback_finished_at = None
            self._recognized_turn = False
            self._completed_reply = False
            self._pending_reply = False
            # A clear releases a pending mark without a normal drain.
            if self._drain_mark is not None:
                now = time.monotonic()
                self._drain_mark = replace(self._drain_mark, cleared=True)
                self.last_mark_outcome = "after_clear"
                # The clear still measures real elapsed time from the final
                # outbound chunk, so the duration histogram is not fed a
                # misleading zero.
                sent_at = self._drain_mark.sent_at
                self.last_send_to_mark_ms = (
                    max(0.0, (now - sent_at) * 1000) if sent_at is not None else None
                )
                voice_playback_metrics.record_carrier_mark(
                    outcome="after_clear",
                    send_to_mark_ms=self.last_send_to_mark_ms,
                    playback_id=self._drain_mark.playback_id,
                    session_ref=session_ref(self.target.session_id),
                )
            self._release_playback_mark()
            await self._send({"event": "clear", "streamSid": self.stream_sid})
            self._queue_ack(playback_id, "cleared", played_ms)
            self._current_playback_id = None
        elif event_type == "audio.started":
            self._encoder.reset()
            self.playing = True
            self._queued_audio_seconds = 0.0
            self._estimated_playback_end = None
            self._playback_finished_at = None
            playback_id = event.get("playback_id")
            self._current_playback_id = (
                playback_id if isinstance(playback_id, str) and playback_id else None
            )
        elif event_type == "audio.completed":
            # Synthesis is complete, but Twilio still has queued media. Drain
            # the encoder's group delay first so the final syllable is not
            # clipped, then place a mark after the final chunk; the mark echo is
            # the carrier's playback completion signal.
            tail = self._encoder.flush()
            if tail:
                await self._send_mulaw(tail)
            self._pending_playback_seconds = self._queued_audio_seconds
            self._queued_audio_seconds = 0.0
            self._pending_reply = self._completed_reply
            self._completed_reply = False
            self._mark_counter += 1
            name = f"oneone.playback.{self._mark_counter}"
            playback_id = event.get("playback_id") or self._current_playback_id
            self._drain_mark = _DrainMark(
                name=name,
                playback_id=playback_id,
                event=asyncio.Event(),
                sent_at=self._last_outbound_at,
            )
            await self._send(
                {
                    "event": "mark",
                    "streamSid": self.stream_sid,
                    "mark": {"name": name},
                }
            )
        elif event_type == "session.ended":
            self.outcome = self.outcome or "ended"
            # Do not close the carrier socket while the final reply is still
            # playing; a close can discard Twilio's queued media.
            await self.finish_playback()
            await self.close(code=1000)
        elif event_type == "error":
            self.outcome = self.outcome or "error"
            logger.info(
                "Carrier media error call=%s detail=%s",
                self.target.call_id,
                str(event.get("detail", ""))[:200],
            )
        # transcript/assistant events are not sent to Twilio.

    def _queue_ack(
        self, playback_id: str | None, status: str, played_ms: int
    ) -> None:
        if not playback_id:
            return
        ack: dict[str, Any] = {
            "type": "playback",
            "playback_id": playback_id,
            "status": status,
            "played_ms": max(0, played_ms),
        }
        # The carrier confirms completion with a mark. Clear only gives us
        # a local estimate of how much audio reached the caller.
        self._pending_acks.append(ack)
        self._ack_event.set()

    def _estimated_played_ms(self) -> int:
        if self._estimated_playback_end is None:
            return 0
        remaining = max(0.0, self._estimated_playback_end - time.monotonic())
        pending = self._drain_mark
        total = (
            self._pending_playback_seconds
            if pending is not None and pending.playback_id == self._current_playback_id
            else self._queued_audio_seconds
        )
        return round(max(0.0, total - remaining) * 1000)

    def _confirm_playback_mark(self, mark: dict[str, Any]) -> None:
        pending = self._drain_mark
        if pending is None or str(mark.get("name", "")) != pending.name:
            return
        if self._pending_playback_seconds > 0 and self._pending_reply:
            self.confirmed_reply = True
        self._pending_reply = False
        self._drain_mark = None
        played_ms = round(self._pending_playback_seconds * 1000)
        self._pending_playback_seconds = 0.0
        self.last_mark_outcome = "drained"
        latency_ms = (
            max(0.0, (time.monotonic() - pending.sent_at) * 1000)
            if pending.sent_at is not None
            else None
        )
        self.last_send_to_mark_ms = latency_ms
        if pending.playback_id == self._current_playback_id:
            self.playing = False
            self._playback_finished_at = time.monotonic()
            self.last_inbound_at = self._playback_finished_at
            self._current_playback_id = None
            self._estimated_playback_end = None
        self._queue_ack(pending.playback_id, "finished", played_ms)
        voice_playback_metrics.record_carrier_mark(
            outcome="drained",
            send_to_mark_ms=latency_ms,
            playback_id=pending.playback_id,
            session_ref=session_ref(self.target.session_id),
        )
        pending.event.set()

    def _release_playback_mark(self) -> None:
        pending = self._drain_mark
        if pending is None:
            return
        self._drain_mark = None
        pending.event.set()

    async def _await_playback_drain(self) -> None:
        pending = self._drain_mark
        if pending is None:
            return
        with telemetry.span(
            "voice.carrier.playback",
            playback_id=pending.playback_id,
            session_ref=session_ref(self.target.session_id),
        ) as carrier_span:
            try:
                await asyncio.wait_for(
                    pending.event.wait(), timeout=self.playback_drain_timeout_seconds
                )
            except TimeoutError:
                self.last_mark_outcome = "timeout"
                # No mark echo means no meaningful send-to-mark latency; skip
                # the duration histogram rather than recording a false zero.
                self.last_send_to_mark_ms = None
                voice_playback_metrics.record_carrier_mark(
                    outcome="timeout",
                    send_to_mark_ms=None,
                    playback_id=pending.playback_id,
                    session_ref=session_ref(self.target.session_id),
                )
                logger.info(
                    "Carrier playback drain timed out call=%s queued_ms=%s",
                    self.target.call_id,
                    round(self._pending_playback_seconds * 1000),
                )
            finally:
                if self._drain_mark is pending:
                    self._drain_mark = None
            carrier_span.set_attribute("outcome", self.last_mark_outcome or "unknown")

    async def _pump_playback_marks(self) -> None:
        """Read mark echoes when no other relay reader owns the socket."""
        try:
            while self._drain_mark is not None and not self.closed:
                message = await self.receive()
                if message.get("type") == "websocket.disconnect":
                    return
        except Exception:  # noqa: BLE001 - a closed carrier socket ends playback
            return
        finally:
            # No reader remains, so a missing echo must not hold cleanup open.
            self._release_playback_mark()

    async def finish_playback(self, *, pump_receive: bool = False) -> None:
        """Wait for the final mark and its acoustic tail."""
        pump = (
            asyncio.create_task(self._pump_playback_marks())
            if pump_receive and self._drain_mark is not None
            else None
        )
        try:
            await self._await_playback_drain()
        finally:
            if pump is not None:
                pump.cancel()
                await asyncio.gather(pump, return_exceptions=True)
        if self._playback_finished_at is not None and not self.closed:
            remaining = self._playback_finished_at + PLAYBACK_TAIL_SECONDS - time.monotonic()
            if remaining > 0:
                await asyncio.sleep(remaining)

    async def _send(self, payload: dict[str, Any]) -> None:
        if self.closed:
            return
        try:
            async with self._send_lock:
                await asyncio.wait_for(self._websocket.send_text(json.dumps(payload)), timeout=5)
        except Exception as exc:  # noqa: BLE001 - a closed carrier socket ends media
            logger.debug("Carrier media send failed: %s", type(exc).__name__)
            self.closed = True

    async def close(self, code: int = 1000) -> None:
        if self.closed:
            return
        self.closed = True
        if self._receive_task is not None:
            self._receive_task.cancel()
            self._receive_task = None
        try:
            await self._websocket.close(code=code)
        except Exception:  # noqa: BLE001 - closing an already-closed socket is fine
            pass


async def _reject(websocket: WebSocket, exc: MediaAuthorizationError) -> None:
    try:
        await websocket.send_text(json.dumps({"type": "error", "detail": exc.detail}))
    except Exception:  # noqa: BLE001
        pass
    try:
        await websocket.close(code=exc.close_code)
    except Exception:  # noqa: BLE001
        pass


async def _monitor(io: TwilioMediaStreamIO) -> None:
    while not io.closed:
        await asyncio.sleep(1.0)
        if io.closed:
            return
        if io.target.deadline is not None and datetime.now(UTC) >= io.target.deadline:
            io.outcome = io.outcome or "deadline"
            await io.close(code=1000)
            return
        if (
            io.silence_timeout_seconds
            and not io.playing
            and (time.monotonic() - io.last_inbound_at) > io.silence_timeout_seconds
        ):
            io.silence_exceeded = True
            io.outcome = "silence"
            await io.close(code=1000)
            return


# ---------------------------------------------------------------------------
# Finalization and transfer
# ---------------------------------------------------------------------------


def finalize_carrier_call(
    engine: Engine,
    target: MediaTarget,
    *,
    outcome: str,
    generation: int | None = None,
    diagnostic_digits: str = "",
    audio_exchanged: bool = False,
) -> None:
    """Persist the final carrier-call state and end the runtime session once."""

    from app.runtime import end_session

    try:
        with TenantSession(engine, workspace_id=target.workspace_id) as session:
            runtime = session.exec(
                select(RuntimeSession)
                .where(RuntimeSession.id == target.session_id)
                .with_for_update()
            ).first()
            expected = target.generation if generation is None else generation
            if runtime is None or runtime.voice_generation != expected:
                return
            if generation is None and runtime.voice_worker_id is not None:
                return
            call = session.get(Call, target.call_id)
            if call is not None and call.status not in TERMINAL_CALL_STATUSES:
                ended = utcnow()
                call.status = "completed"
                call.outcome = (outcome or "Completed")[:40]
                if call.started_at is not None:
                    call.duration_sec = max(
                        0, int((as_utc(ended) - as_utc(call.started_at)).total_seconds())
                    )
                call.ended_at = ended
                session.add(call)
            if call is not None and diagnostic_digits:
                from app.installation_diagnostics import record_result

                record_result(
                    session, call=call, runtime=runtime, digits=diagnostic_digits,
                    audio_exchanged=audio_exchanged, outcome=outcome,
                )
            if runtime is not None and runtime.status == "active":
                end_session(session, runtime, outcome=outcome)
            session.commit()
    except Exception as exc:  # noqa: BLE001 - cleanup is best effort
        logger.info("Carrier media finalize failed: %s", type(exc).__name__)


async def run_carrier_media_stream(websocket: WebSocket, engine: Engine) -> None:
    """Twilio Media Streams endpoint: authorize, then bridge to the worker pool."""

    await websocket.accept()
    settings = get_settings()
    try:
        start = await _await_start(websocket)
    except WebSocketDisconnect:
        return
    except MediaAuthorizationError as exc:
        await _reject(websocket, exc)
        return

    try:
        if not settings.audio_enabled:
            raise MediaAuthorizationError("Audio is disabled", close_code=CLOSE_FORBIDDEN)
        secret = media_secret(settings)
        claims = verify_media_token(secret, start["token"])
        if claims.call_id != start["call_id"] or claims.call_sid != start["call_sid"]:
            raise MediaAuthorizationError(
                "Media authorization does not match the carrier call",
                close_code=CLOSE_CONFLICT,
            )
        from app.call_control import resolve_carrier_account
        from app.carrier import validate_twilio_signature

        if start["account_sid"] != claims.account_sid:
            raise MediaAuthorizationError("Carrier account does not match authorization")
        try:
            with Session(engine) as session:
                account = resolve_carrier_account(session, claims.account_sid)
        except CarrierAuthenticationError as exc:
            raise MediaAuthorizationError("Carrier account is unavailable") from exc
        url = (
            public_media_stream_url(settings)
            .replace("wss://", "https://", 1)
            .replace("ws://", "http://", 1)
        )
        if account is None or not validate_twilio_signature(
            account.credentials.auth_token, url, {}, websocket.headers.get("x-twilio-signature", "")
        ):
            raise MediaAuthorizationError("Invalid carrier handshake signature")
        target = resolve_media_target(engine, claims, stream_sid=start["stream_sid"])
        if not consume_media_authorization(claims):
            raise MediaAuthorizationError(
                "Media authorization was already used", close_code=CLOSE_CONFLICT
            )
        if not acquire_socket(
            target.session_id, claims.jti, ttl_seconds=settings.runtime_session_max_seconds + 30
        ):
            raise MediaAuthorizationError(
                "Media session is already connected", close_code=CLOSE_CONFLICT
            )
    except MediaAuthorizationError as exc:
        await _reject(websocket, exc)
        return

    io = TwilioMediaStreamIO(
        websocket,
        stream_sid=start["stream_sid"],
        engine=engine,
        target=target,
        sample_rate=16000,  # Shared Deepgram transport wire format.
        silence_timeout_seconds=settings.telephony_silence_timeout_seconds,
        on_dtmf=lambda digit: record_dtmf(engine, target, digit),
    )
    monitor = asyncio.create_task(_monitor(io))
    try:
        if settings.voice_worker_enabled:
            await relay_voice_session(io, engine, target.session_id, target.workspace_id)
        else:
            config = await asyncio.to_thread(
                speech_config, engine, target.session_id, target.workspace_id
            )
            if config is None:
                raise MediaAuthorizationError(
                    "Speech provider is not configured", close_code=CLOSE_FORBIDDEN
                )
            close = await stream_deepgram(
                io,
                engine,
                target.session_id,
                target.workspace_id,
                config,
                channel="carrier",
            )
            if close and close.reason == "error":
                io.outcome = "error"
    except MediaAuthorizationError as exc:
        io.outcome = io.outcome or "error"
        logger.info("Carrier media rejected call=%s: %s", target.call_id, exc.detail)
    except Exception as exc:  # noqa: BLE001 - never leak carrier/provider internals
        io.outcome = io.outcome or "error"
        logger.warning("Carrier media failed call=%s error=%s", target.call_id, type(exc).__name__)
    finally:
        monitor.cancel()
        # The worker path normally drains in the relay sender before it sends
        # ``session.ended``. The in-process fallback has no relay reader left,
        # so keep consuming marks here until Twilio confirms the last chunk.
        await io.finish_playback(pump_receive=True)
        await io.close()
        if io.silence_exceeded:
            outcome = "Silence timeout"
        elif io.outcome == "deadline":
            outcome = "Session deadline reached"
        elif io.outcome == "disconnect":
            outcome = "Caller disconnected"
        elif io.outcome == "error":
            outcome = "Media error"
        else:
            outcome = "Completed"
        try:
            finalize_carrier_call(
                engine, target, outcome=outcome, generation=io.assignment_generation,
                diagnostic_digits=io.diagnostic_digits,
                audio_exchanged=io.received_speech and io.confirmed_reply,
            )
        finally:
            release_socket(target.session_id, claims.jti)


# ---------------------------------------------------------------------------
# Human transfer
# ---------------------------------------------------------------------------


def transfer_carrier_call(
    session: Session,
    call: Call,
    *,
    to_number: str | None,
    fallback_message: str | None = None,
) -> str:
    """Transfer an active Twilio call to a human destination.

    The carrier call update is attempted first; when it is rejected the configured
    spoken fallback is played. The persisted outcome is ``Transferred`` or
    ``Transfer failed`` and never contains the raw carrier response. Raises
    ``CarrierTransferError`` with an operator-safe message when the call, account
    or destination cannot be used at all (the caller still hears the provider's
    own error handling in that case).
    """

    import httpx

    from app.call_control import resolve_carrier_account
    from app.carrier import _TWILIO_API, canonical_twilio_number

    settings = get_settings()
    number = session.get(PhoneNumber, call.phone_number_id)
    if number is None:
        raise CarrierTransferError("The call's phone number is unavailable")
    if number.provider != "Twilio":
        raise CarrierTransferError("Transfers are only supported for Twilio calls")
    account_sid = (call.carrier_account_sid or "").strip()
    if not account_sid:
        raise CarrierTransferError("The call has no carrier account to transfer with")
    account = resolve_carrier_account(session, account_sid)
    if account is None:
        raise CarrierTransferError("The call's carrier account is unavailable")
    config = number.carrier_config if isinstance(number.carrier_config, dict) else {}
    destination = canonical_twilio_number(to_number or str(config.get("human_destination", "")))
    if not destination:
        raise CarrierTransferError("A human destination number is required")
    if not call.provider_call_id:
        raise CarrierTransferError("The call has no carrier call id yet")
    caller_id = canonical_twilio_number(number.number)
    caller_attr = f" callerId={quoteattr(caller_id)}" if caller_id else ""
    twiml = f"<Response><Dial{caller_attr}>{destination}</Dial></Response>"
    message = str(
        fallback_message
        or config.get("unavailable_message")
        or settings.telephony_unavailable_message
    ).strip()[:500]
    fallback_twiml = f'<Response><Say voice="alice">{message}</Say><Hangup/></Response>'
    endpoint = f"{_TWILIO_API}/Accounts/{account_sid}/Calls/{call.provider_call_id}.json"
    try:
        with httpx.Client(
            trust_env=False,
            follow_redirects=False,
            timeout=settings.twilio_request_timeout_seconds,
        ) as client:
            response = client.post(
                endpoint,
                data={"Twiml": twiml},
                auth=(account_sid, account.credentials.auth_token),
            )
            transferred = response.status_code < 400
            if not transferred:
                client.post(
                    endpoint,
                    data={"Twiml": fallback_twiml},
                    auth=(account_sid, account.credentials.auth_token),
                )
    except (httpx.HTTPError, ValueError) as exc:
        raise CarrierTransferError("The carrier transfer request failed") from exc
    ended = utcnow()
    if call.started_at is not None:
        call.duration_sec = max(0, int((as_utc(ended) - as_utc(call.started_at)).total_seconds()))
    call.status = "completed"
    call.outcome = ("Transferred" if transferred else "Transfer failed")[:40]
    call.ended_at = ended
    session.add(call)
    return call.outcome


__all__ = [
    "ALLOWED_DTMF",
    "CLOSE_CONFLICT",
    "CLOSE_FORBIDDEN",
    "CLOSE_INVALID_PROTOCOL",
    "CLOSE_UNKNOWN_TARGET",
    "CarrierTransferError",
    "MediaAuthorizationError",
    "MediaClaims",
    "MediaTarget",
    "STREAM_PATH",
    "TwilioMediaStreamIO",
    "build_stream_twiml",
    "consume_media_authorization",
    "finalize_carrier_call",
    "media_secret",
    "media_twiml_for_session",
    "mint_media_token",
    "public_media_stream_url",
    "record_dtmf",
    "resolve_media_target",
    "run_carrier_media_stream",
    "transfer_carrier_call",
    "verify_media_token",
]
