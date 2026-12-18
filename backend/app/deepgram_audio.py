"""BYOK Nova-3 / Flux browser PCM transport; no credentials leave the server.

The transport is deliberately independent of FastAPI. ``BrowserVoiceIO`` is the
same-process preview adapter; ``voice_worker.InternalVoiceIO`` is the private
worker adapter. This keeps one speech implementation behind both boundaries.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
import uuid
from collections import deque
from collections.abc import Sequence
from contextlib import AsyncExitStack, aclosing, contextmanager
from dataclasses import dataclass
from enum import StrEnum
from functools import partial
from hashlib import sha256
from typing import Protocol
from urllib.parse import urlencode

from anyio import CancelScope
from fastapi import WebSocket
from sqlalchemy.exc import SQLAlchemyError
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from app import telemetry, voice_metrics, voice_playback_metrics
from app.core.config import get_settings
from app.core.db import TenantSession
from app.elevenlabs_tts import ELEVENLABS_ENDPOINT, ELEVENLABS_SAMPLE_RATE, ElevenLabsPreviewTTS
from app.execution_config import execution_config
from app.models import ProviderConnection
from app.provider_connections import runtime_connection
from app.provider_models import FLUX_STT_MODELS, NOVA_STT_LANGUAGES
from app.provider_network import public_address
from app.runtime import end_session, resolve_agent, resolve_runtime, session_payload
from app.runtime_stream import TurnCancelled, turn_events
from app.security import decrypt_secret
from app.silero_vad import build_silero_gate
from app.speech_text import StreamingSpeechText, speech_text
from app.telemetry import Context, Link, session_ref
from app.voice_barge_in import delivery_note, interruption_decision_label
from app.voice_ownership import VoiceOwnershipLost
from app.voice_protocol import VoiceProtocolError, playback_summary_from_command
from app.voice_readiness import preview_readiness
from app.voice_turns import VoiceTurn, VoiceTurnQueue

logger = logging.getLogger("oneone.deepgram")


class _RecognitionFailure(RuntimeError):
    """The receive loop observed a recognition-side failure."""


class _SynthesisFailure(RuntimeError):
    """The receive loop observed a synthesis-side failure."""


class _FailureStage(StrEnum):
    BROWSER_RECEIVE = "browser.receive"
    BROWSER_PCM = "browser.pcm"
    BROWSER_CONTROL = "browser.control"
    PROVIDER_RESOLVE = "provider.resolve"
    STT_CONNECT = "stt.connect"
    STT_READ = "stt.read"
    STT_WRITE = "stt.write"
    STT_KEEPALIVE = "stt.keepalive"
    TTS_CONNECT = "tts.connect"
    TTS_READ = "tts.read"
    TTS_WRITE = "tts.write"
    GREETING_SPEAK = "greeting.speak"
    GREETING_FLUSH = "greeting.flush"
    SESSION = "session"


@dataclass(frozen=True)
class _SessionFailure:
    stage: _FailureStage
    category: str
    provider_close_code: int | None = None


def _failure_details(stage: _FailureStage, exc: Exception) -> _SessionFailure:
    # Never format the exception. Provider reason strings and HTTP responses
    # can contain customer data; only fixed categories and a close number pass.
    if isinstance(exc, ConnectionClosed):
        upstream = stage.value.startswith(("stt.", "tts.", "greeting."))
        code = exc.rcvd.code if upstream and exc.rcvd is not None else None
        return _SessionFailure(
            stage,
            "socket_closed",
            int(code) if isinstance(code, int) and 1000 <= code <= 4999 else None,
        )
    if isinstance(exc, InvalidStatus):
        return _SessionFailure(stage, "handshake_rejected")
    if isinstance(exc, TimeoutError):
        return _SessionFailure(stage, "timeout")
    if isinstance(exc, ValueError):
        return _SessionFailure(stage, "invalid_data")
    if isinstance(exc, OSError):
        return _SessionFailure(stage, "io_error")
    return _SessionFailure(stage, "unexpected")


#: Terminal outcome -> counter suffix and structured event suffix. Exactly one
#: is recorded per turn, in ``finally``.
_OUTCOME_COUNTER = {
    "completion": "completions",
    "cancellation": "cancellations",
    "timeout": "timeouts",
    "failure": "failures",
}
_OUTCOME_EVENT = {
    "completion": "completed",
    "cancellation": "cancelled",
    "timeout": "timeout",
    "failure": "failed",
}
_AURA_FLUSH_LIMIT = 20
_AURA_FLUSH_WINDOW_SECONDS = 60

# A barge-in fires on a stable, non-empty interim transcript so the caller does
# not have to wait for the final segment. Very short fragments and backchannel
# acknowledgments are ignored so the agent's own audio or a stray "mm-hm" does
# not routinely cut the reply off.
_MIN_BARGE_IN_CHARS = 3
_BACKCHANNELS = frozenset(
    {
        "ok",
        "okay",
        "k",
        "yeah",
        "yep",
        "yes",
        "yup",
        "no",
        "nope",
        "mm",
        "mhm",
        "hmm",
        "uh",
        "uhhuh",
        "mmhm",
        "right",
        "sure",
        "thanks",
        "thank you",
        "hi",
        "hello",
    }
)


def _is_deliberate_interim(text: str) -> bool:
    """Whether an interim transcript is deliberate enough to stop the reply."""

    cleaned = text.strip().strip(".!?,").lower()
    return len(cleaned) >= _MIN_BARGE_IN_CHARS and cleaned not in _BACKCHANNELS


# A reply owns one opaque playback identity. The browser echoes render progress
# for that identity so the server can tell the agent's own audio (from the
# speakers back through the microphone) apart from a caller who is interrupting.
_ECHO_MIN_WORDS = 2
_ECHO_MATCH_RATIO = 0.7
_ECHO_MAX_AGE_SECONDS = 2.5
_ECHO_TAIL_MARGIN_WORDS = 3
_ECHO_FRONTIER_GAP_WORDS = 2
_CALLER_LEAD_SECONDS = 0.15
# Bounded fallback when a client never acknowledges playback: assume the queued
# audio finishes within its own duration plus this margin.
_PLAYBACK_TAIL_MARGIN_SECONDS = 0.75
_PLAYBACK_ACK_TIMEOUT_SECONDS = 5.0
#: Bounded wait for a terminal reply's summary before recording it as missing.
#: Must stay under the playback-ack timeout so teardown is never delayed longer.
_PLAYBACK_SUMMARY_WAIT_SECONDS = 4.0
_STT_CLOCK_TOLERANCE_SECONDS = 0.000001
# Acknowledged counts may not regress and may not grow faster than this multiple
# of real time; impossible counts are dropped instead of corrupting turn state.
_PROGRESS_RATE_SLACK = 3.0

_WORD_RE = re.compile(r"[a-z0-9']+")


def _words(text: str) -> list[str]:
    return _WORD_RE.findall(text.lower())


def _nova_result_end(event: dict, alternative: dict) -> float | None:
    """Use the speech clock shared by Nova results and UtteranceEnd events."""
    words = alternative.get("words") or []
    word_end = words[-1].get("end") if words else None
    if isinstance(word_end, (int, float)):
        return word_end
    start, duration = event.get("start"), event.get("duration")
    if isinstance(start, (int, float)) and isinstance(duration, (int, float)):
        return start + duration
    return None


@dataclass
class _ReplyState:
    """Per-reply playback identity and render accounting."""

    playback_id: str
    generation: int
    created_at: float
    turn_id: str | None = None
    started_at: float | None = None
    estimated_end_at: float | None = None
    completed_at: float | None = None
    drained_at: float | None = None
    sent_samples: int = 0
    played_samples: int = 0
    progress_at: float | None = None
    saw_progress: bool = False
    position_confirmed: bool = False
    completed: bool = False
    drained: bool = False
    stopped: bool = False
    spoken_text: str = ""
    # A browser playback.summary is accepted once for a known reply.
    summary_recorded: bool = False
    summary_status: str | None = None
    summary_turn_id: str | None = None
    # A per-reply event so a terminal reply's bounded summary wait is
    # request-scoped: an earlier reply's summary must never satisfy it. Created
    # in ``begin_reply``.
    summary_event: asyncio.Event | None = None
    tts_request_at: float | None = None
    first_pcm_at: float | None = None
    first_pcm_recorded: bool = False
    first_send_at: float | None = None
    provider_eos_at: float | None = None

    def note_speech_started(self, now: float) -> None:
        if self.started_at is None:
            self.started_at = now

    def expected_end(self, sample_rate: int) -> float:
        if self.estimated_end_at is not None:
            return self.estimated_end_at
        base = self.started_at if self.started_at is not None else self.created_at
        return base + self.sent_samples / max(sample_rate, 1)


def _new_playback_id() -> str:
    return uuid.uuid4().hex


def _reply_outstanding(
    reply: _ReplyState | None, now: float, sample_rate: int, *, ack_expected: bool = False
) -> bool:
    """Whether the browser is still expected to be rendering this reply."""

    if reply is None or reply.started_at is None or reply.drained or reply.stopped:
        return False
    expected = reply.expected_end(sample_rate)
    if ack_expected and reply.completed_at is not None and now < (
        max(expected, reply.completed_at) + _PLAYBACK_ACK_TIMEOUT_SECONDS
    ):
        return True
    reference = (
        reply.progress_at
        if reply.saw_progress and reply.progress_at is not None
        else reply.started_at
    )
    return now < max(expected, reference) + _PLAYBACK_TAIL_MARGIN_SECONDS


def _rendered_samples(reply: _ReplyState, now: float, sample_rate: int) -> float:
    if reply.saw_progress:
        return float(max(reply.played_samples, 0))
    remaining = max(reply.expected_end(sample_rate) - now, 0.0) * sample_rate
    return max(0.0, reply.sent_samples - remaining)


def _transcript_is_echo(
    text: str,
    *,
    reply: _ReplyState | None,
    previous_reply: _ReplyState | None,
    now: float,
    sample_rate: int,
    speech_started_at: float | None,
) -> bool:
    """Whether a transcript is most likely the microphone re-hearing the agent.

    The decision uses the words the client has *already rendered* (its
    ``played_samples`` when available, otherwise a bounded time estimate), the
    render frontier timing and local caller-speech evidence. A short window
    after a drain covers recognition results that were still in flight.
    """

    transcript_words = _words(text)
    if len(transcript_words) < _ECHO_MIN_WORDS:
        return False
    for candidate in (reply, previous_reply):
        if candidate is None or candidate.started_at is None:
            continue
        just_drained = (
            candidate.drained_at is not None
            and now - candidate.drained_at <= _PLAYBACK_TAIL_MARGIN_SECONDS
            and (speech_started_at is None or speech_started_at < candidate.drained_at)
        )
        if not just_drained and not _reply_outstanding(candidate, now, sample_rate):
            continue
        if (
            speech_started_at is not None
            and speech_started_at < candidate.started_at - _CALLER_LEAD_SECONDS
        ):
            # Caller speech began before this reply, so it cannot be its echo.
            continue
        words = _words(candidate.spoken_text)
        if len(words) < _ECHO_MIN_WORDS or candidate.sent_samples <= 0:
            continue
        played = _rendered_samples(candidate, now, sample_rate)
        fraction = min(max(played / candidate.sent_samples, 0.0), 1.0)
        rendered_count = int(len(words) * fraction + 0.5)
        if rendered_count < _ECHO_MIN_WORDS:
            continue
        tail_start = max(0, rendered_count - len(transcript_words) - _ECHO_TAIL_MARGIN_WORDS)
        tail = words[tail_start:rendered_count]
        if not tail:
            continue
        matched_indices = [
            index
            for index in range(tail_start, rendered_count)
            if words[index] in transcript_words
        ]
        matched = sum(1 for word in transcript_words if word in tail)
        if matched / len(transcript_words) < _ECHO_MATCH_RATIO:
            continue
        # The echoed phrase is the words being spoken now, so the newest matched
        # word must sit near the render frontier. A caller quoting an earlier
        # phrase sits well behind it.
        if rendered_count - 1 - max(matched_indices) > _ECHO_FRONTIER_GAP_WORDS:
            continue
        if candidate.saw_progress and candidate.progress_at is not None:
            # The client last confirmed this render frontier at progress_at; a
            # transcript arriving long after it is a caller, not an echo.
            age = now - candidate.progress_at
        else:
            duration = candidate.sent_samples / max(sample_rate, 1)
            age = now - (candidate.started_at + duration * (rendered_count / len(words)))
        if age < 0:
            age = 0.0
        if age > _ECHO_MAX_AGE_SECONDS:
            continue
        return True
    return False


def _accept_played_samples(
    reply: _ReplyState, value: object, *, sample_rate: int, now: float
) -> int | None:
    """Validate an acknowledged render count, rejecting impossible values."""

    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    if reply.sent_samples <= 0:
        return None
    # Allow one second of slack for a final chunk in flight.
    if value > reply.sent_samples + sample_rate:
        return None
    if reply.saw_progress and value < reply.played_samples:
        return None
    if reply.progress_at is not None:
        growth = int((now - reply.progress_at) * sample_rate * _PROGRESS_RATE_SLACK) + sample_rate
        if value - reply.played_samples > growth:
            return None
    return value


class VoiceIO(Protocol):
    async def send_json(self, event: dict) -> None: ...

    async def send_bytes(self, data: bytes) -> None: ...

    async def receive(self) -> dict: ...


@dataclass(frozen=True)
class VoiceClose:
    reason: str
    outcome: str | None = None


class BrowserVoiceIO:
    expects_playback_ack = True
    # The same-origin browser player reports render evidence, so a terminal
    # reply may legitimately own a bounded playback.summary.
    expects_playback_summary = True

    """Adapter for the public same-origin browser WebSocket."""

    def __init__(self, websocket: WebSocket):
        self.websocket = websocket
        self._lock = asyncio.Lock()

    async def send_json(self, event: dict) -> None:
        async with self._lock:
            await asyncio.wait_for(self.websocket.send_json(event), timeout=5)

    async def send_bytes(self, data: bytes) -> None:
        async with self._lock:
            await asyncio.wait_for(self.websocket.send_bytes(data), timeout=5)

    async def receive(self) -> dict:
        return await self.websocket.receive()


def _preview_tts_key(
    engine, workspace_id: str, connection_id: str, credential_fingerprint: str
) -> str:
    # Release/preview metadata is pinned, but a workspace can withdraw access
    # while a preview is open. Never swap in a rotated key mid-preview.
    try:
        with TenantSession(engine, workspace_id=workspace_id) as session:
            row = session.get(ProviderConnection, connection_id)
            if (
                row is None
                or row.kind != "tts"
                or row.endpoint != ELEVENLABS_ENDPOINT
                or row.status != "connected"
                or not row.credentials_encrypted
                or sha256(row.credentials_encrypted.encode()).hexdigest() != credential_fingerprint
            ):
                raise ValueError("The assigned preview synthesis connection changed")
            return decrypt_secret(row.credentials_encrypted)
    except (SQLAlchemyError, RuntimeError):
        raise ValueError("The assigned preview synthesis connection is unavailable") from None


def speech_config(
    engine, session_id: str, workspace_id: str, *, browser_preview: bool = False
) -> dict | None:
    with TenantSession(engine, workspace_id=workspace_id) as session:
        runtime = resolve_runtime(session, session_id)
        with execution_config(runtime.execution_snapshot):
            settings = get_settings()
            if runtime_connection(session, runtime.agent_id, "llm") is None and not (
                settings.allow_installation_llm and settings.llm_configured
            ):
                raise ValueError("Assign an LLM connection before starting a voice preview")
            record = runtime_connection(session, runtime.agent_id, "speech")
            tts = (
                runtime_connection(session, runtime.agent_id, "tts")
                if browser_preview and runtime.preview
                else None
            )
        if record is None:
            if tts is not None:
                raise ValueError("ElevenLabs preview speech requires Deepgram recognition")
            return None
        config = {
            "key": decrypt_secret(record.credentials_encrypted),
            "model": record.model,
            "voice": record.voice,
            "agent_voice": (runtime.execution_snapshot or {}).get("agent", {}).get("voice_id", ""),
        }
        if tts is not None:
            config["browser_tts"] = {
                "read_api_key": partial(
                    _preview_tts_key,
                    engine,
                    workspace_id,
                    tts.id,
                    sha256(tts.credentials_encrypted.encode()).hexdigest(),
                ),
                "model": tts.model,
                "voice": tts.voice,
            }
        return config


def session_voice_readiness(engine, session_id: str, workspace_id: str):
    with TenantSession(engine, workspace_id=workspace_id) as session:
        runtime = resolve_runtime(session, session_id)
        with execution_config(runtime.execution_snapshot):
            return preview_readiness(session, runtime.agent_id, include_browser_tts=runtime.preview)


def finish_audio(engine, session_id, workspace_id, outcome: str | None = None):
    with TenantSession(engine, workspace_id=workspace_id) as session:
        runtime = resolve_runtime(session, session_id)
        end_session(session, runtime, outcome=outcome)


def load_payload(engine, session_id, workspace_id):
    with TenantSession(engine, workspace_id=workspace_id) as session:
        runtime = resolve_runtime(session, session_id)
        return session_payload(
            session, runtime, resolve_agent(session, runtime.agent_id)
        ).model_dump(
            mode="json",
        )


async def stream_deepgram(
    io: VoiceIO,
    engine,
    session_id: str,
    workspace_id: str,
    config: dict,
    *,
    guard=None,
    worker_id: str | None = None,
    turn_runner=None,
    idle_timeout_seconds: float | None = None,
    channel: str = "browser",
    execution_mode: str = "local",
    admission_links: Sequence[Link] | None = None,
) -> VoiceClose:
    """Run one Deepgram speech session.

    Returns a close reason: ``ended``, ``disconnected``, ``timeout``, ``error``
    or ``cancelled``. The caller owns database finalization and WebSocket close.
    """
    lock = asyncio.Lock()
    turn_task: asyncio.Task | None = None
    tasks: list[asyncio.Task] = []
    suppress_audio = False
    terminal_playback_stopped = False
    speaking = False
    pending_flushes = 0
    unflushed_tts = False
    turn_started_at: float | None = None
    interrupt_done = asyncio.Event()
    interrupt_done.set()
    close_reason = "disconnected"
    end_outcome: str | None = None
    terminal_reply = asyncio.Event()
    terminal_flush_sent = asyncio.Event()
    audio_drained = asyncio.Event()
    terminal_playback_done = asyncio.Event()
    expects_playback_ack = getattr(io, "expects_playback_ack", False)
    # Only a transport that renders audio in a player (browser, or a worker
    # forwarding a browser's player) can ever produce a playback.summary. A
    # carrier stream or a legacy client cannot, so waiting for one there would
    # delay every close and mislabel the reply as `missing`.
    expects_playback_summary = getattr(io, "expects_playback_summary", False)
    interrupted_reply: _ReplyState | None = None
    interruption_time = 0.0
    interruption_feedback = asyncio.Event()
    turn_counter = 0
    active_turn_id: str | None = None
    # Set when an STT/TTS socket reports an error or disconnects while a turn is
    # running; the cancellation that follows is a failure, not a barge-in.
    provider_failure = False
    session_ref_value = telemetry.session_ref(session_id)
    # Every stage metric carries the transport it came from, so the dashboard's
    # channel/execution_mode selectors can slice one transport at a time.
    metric_labels = {"channel": channel, "execution_mode": execution_mode}
    run_events = turn_runner or partial(
        turn_events,
        cancellable_llm=True,
        channel=channel,
        execution_mode=execution_mode,
    )
    # Replies are tagged with a generation so a client can drop packets from a
    # stopped reply; the counter advances on every interruption. Every spoken
    # reply (including the greeting) also owns an opaque playback_id used to
    # correlate the browser's render feedback with the reply it belongs to.
    reply_generation = 0
    current_reply: _ReplyState | None = None
    previous_reply: _ReplyState | None = None
    speech_active = False
    speech_started_at: float | None = None
    # PCM can queue while Silero and the provider connections initialize.
    transport_started = time.monotonic()
    settings = get_settings()
    turns = VoiceTurnQueue(maxsize=settings.voice_turn_queue_size)
    stt_model = config.get("model", "nova-3")
    flux_stt = stt_model in FLUX_STT_MODELS
    gate = None if flux_stt else await asyncio.to_thread(build_silero_gate)
    if gate is not None:
        endpointing_ms = settings.deepgram_endpointing_ms
        utterance_end_ms = settings.deepgram_utterance_end_ms
    else:
        endpointing_ms = (
            settings.deepgram_fallback_endpointing_ms
            if "deepgram_fallback_endpointing_ms" in settings.model_fields_set
            else settings.voice_endpointing_ms
        )
        utterance_end_ms = settings.deepgram_fallback_utterance_end_ms
    receive_timeout = (
        idle_timeout_seconds
        if idle_timeout_seconds is not None
        else settings.voice_worker_idle_timeout_seconds
    )

    first_failure: _SessionFailure | None = None

    def remember_failure(failure: _SessionFailure) -> None:
        nonlocal first_failure
        # Capture at the failing operation, not when iterating the unordered
        # set of completed tasks or when cancelled siblings unwind.
        if first_failure is None:
            first_failure = failure

    @contextmanager
    def observe_failure(stage: _FailureStage):
        try:
            yield
        except (TurnCancelled, VoiceOwnershipLost):
            raise
        except Exception as exc:
            remember_failure(_failure_details(stage, exc))
            raise

    async def send_provider(socket, message, stage: _FailureStage):
        with observe_failure(stage):
            async with asyncio.timeout(5):
                await socket.send(message)

    async def provider_messages(socket, stage: _FailureStage):
        with observe_failure(stage):
            async for message in socket:
                yield message

    def provider_event(raw, stage: _FailureStage):
        with observe_failure(stage):
            event = json.loads(raw)
            if not isinstance(event, dict):
                raise ValueError("Provider control frame must be an object")
            return event

    async def check_provider_access():
        if guard is not None:
            await asyncio.to_thread(guard)

    # InternalVoiceIO fences each outgoing frame at the actual worker send.
    async def emit(event):
        async with lock:
            await asyncio.wait_for(io.send_json(event), timeout=5)

    def begin_reply(
        turn_id: str | None = None, *, provider_eos_at: float | None = None
    ) -> _ReplyState:
        nonlocal current_reply, previous_reply
        if current_reply is not None and not current_reply.stopped:
            previous_reply = current_reply
        current_reply = _ReplyState(
            playback_id=_new_playback_id(),
            generation=reply_generation,
            created_at=time.monotonic(),
            turn_id=turn_id,
            summary_event=asyncio.Event(),
            provider_eos_at=provider_eos_at,
        )
        return current_reply

    def note_spoken(text: str) -> None:
        if current_reply is not None and text:
            current_reply.spoken_text += text

    def reply_for(playback_id: str | None) -> _ReplyState | None:
        if not playback_id:
            return None
        for reply in (current_reply, previous_reply):
            if reply is not None and reply.playback_id == playback_id:
                return reply
        return None

    def note_speech_start() -> None:
        nonlocal speech_active, speech_started_at
        if not speech_active:
            speech_started_at = time.monotonic()
        speech_active = True

    def note_speech_end() -> None:
        nonlocal speech_active, speech_started_at
        speech_active = False
        speech_started_at = None

    def transcript_is_echo(text: str) -> bool:
        return _transcript_is_echo(
            text,
            reply=current_reply,
            previous_reply=previous_reply,
            now=time.monotonic(),
            sample_rate=output_rate,
            speech_started_at=speech_started_at,
        )

    def suppress_echo(text: str) -> bool:
        """Count the suppression when ``text`` is the agent's own audio.

        One bounded ``reason`` label keeps the echoy transcript out of the
        interruption counters without widening the metric vocabulary.
        """

        if transcript_is_echo(text):
            voice_metrics.increment(
                "voice.echo.suppressed", reason="reply_echo", **metric_labels
            )
            return True
        return False

    async def send_audio(data: bytes):
        async with lock:
            if not suppress_audio and not terminal_playback_stopped:
                if current_reply is not None:
                    now = time.monotonic()
                    current_reply.estimated_end_at = (
                        max(now, current_reply.estimated_end_at or now)
                        + len(data) / (2 * output_rate)
                    )
                    current_reply.sent_samples += len(data) // 2
                reply = current_reply
                first_send = reply is not None and reply.first_send_at is None
                sent_at = time.monotonic()
                # Open the span once per reply, not once per 32 KB chunk.
                if first_send:
                    with telemetry.span(
                        "voice.media.send",
                        playback_id=reply.playback_id,
                        channel=channel,
                        execution_mode=execution_mode,
                    ):
                        await asyncio.wait_for(io.send_bytes(data), timeout=5)
                else:
                    await asyncio.wait_for(io.send_bytes(data), timeout=5)
                if first_send:
                    reply.first_send_at = sent_at
                    if reply.first_pcm_at is not None:
                        voice_metrics.record_duration(
                            "voice.media.first_send.duration",
                            sent_at - reply.first_pcm_at,
                            **metric_labels,
                        )
                    if reply.provider_eos_at is not None:
                        # Proxy: provider end-of-turn -> first audio sent. Its
                        # offset from the acoustic gate is documented on the
                        # dashboard; it is never the 1,200 ms release gate.
                        voice_metrics.record_duration(
                            "voice.turn.provider_eos_to_first_audio.duration",
                            sent_at - reply.provider_eos_at,
                            **metric_labels,
                        )

    headers = {"Authorization": f"Token {config['key']}"}
    stt_parameters = {"model": stt_model, "encoding": "linear16", "sample_rate": 16000}
    if not flux_stt:
        stt_parameters.update(
            {
                "language": NOVA_STT_LANGUAGES[stt_model],
                "channels": 1,
                "interim_results": "true",
                "endpointing": endpointing_ms,
                "vad_events": "true",
                "utterance_end_ms": utterance_end_ms,
            }
        )
    stt_version = "v2" if flux_stt else "v1"
    stt_url = f"wss://api.deepgram.com/{stt_version}/listen?" + urlencode(stt_parameters)
    # Prefer the agent's selected Deepgram voice; fall back to the speech
    # connection's voice. Aura uses the v1 TTS socket; Flux-shaped voices keep
    # the v2 socket.
    requested = str(config.get("agent_voice") or "").strip()
    connection_voice = str(config.get("voice") or "").strip()
    voice = (
        requested
        if requested.startswith("aura-") or requested.startswith("flux-")
        else (connection_voice or "aura-2-asteria-en")
    )
    browser_tts = config.get("browser_tts") if channel != "carrier" else None
    # The adapter emits the shared Aura-style PCM, flush and clear events.
    aura = bool(browser_tts) or voice.startswith("aura-")
    tts_provider = "elevenlabs" if browser_tts else ("deepgram-aura-2" if aura else "deepgram-flux")
    interrupt_message = {"type": "Clear"} if aura else {"type": "Interrupt"}
    interrupt_ack = "Cleared" if aura else "SpeechInterrupted"
    completion_message = "Flushed" if aura else "SpeechMetadata"
    aura_flushes: deque[float] = deque()
    output_rate = config.get("output_rate", 16000)
    if browser_tts:
        output_rate = ELEVENLABS_SAMPLE_RATE
    elif not aura:
        output_rate = min(output_rate, 24000)
    tts_url = (
        "wss://api.deepgram.com/v1/speak?" if aura else "wss://api.deepgram.com/v2/speak?"
    ) + urlencode(
        {
            "model": voice,
            "encoding": "linear16",
            "sample_rate": output_rate,
        }
    )
    try:
        with observe_failure(_FailureStage.PROVIDER_RESOLVE):
            address = await asyncio.to_thread(public_address, "api.deepgram.com")
        async with AsyncExitStack() as sockets:

            async def open_socket(url, stage: _FailureStage):
                with observe_failure(stage):
                    return await sockets.enter_async_context(
                        connect(
                            url,
                            additional_headers=headers,
                            open_timeout=10,
                            max_size=128_000,
                            max_queue=8,
                            proxy=None,
                            host=address,
                            compression=None,
                        )
                    )

            async def open_synthesis():
                if browser_tts is not None:
                    with observe_failure(_FailureStage.TTS_CONNECT):
                        return await sockets.enter_async_context(
                            ElevenLabsPreviewTTS(**browser_tts)
                        )
                return await open_socket(tts_url, _FailureStage.TTS_CONNECT)

            # STT and synthesis preparation run in parallel. This is an STT-first proxy
            # for the combined connect stage (spec lists it under the shared open).
            connect_started = time.monotonic()
            with telemetry.span(
                "voice.stt",
                session_ref=session_ref_value,
                channel=channel,
                execution_mode=execution_mode,
            ):
                async with asyncio.TaskGroup() as setup:
                    recognition = setup.create_task(open_socket(stt_url, _FailureStage.STT_CONNECT))
                    synthesis = setup.create_task(open_synthesis())
                    session_data = setup.create_task(
                        asyncio.to_thread(load_payload, engine, session_id, workspace_id)
                    )
                stt, tts, payload = (
                    recognition.result(),
                    synthesis.result(),
                    session_data.result(),
                )
                voice_metrics.record_duration(
                    "voice.stt.connect.duration",
                    time.monotonic() - connect_started,
                    **metric_labels,
                )
            ready_event = {
                "type": "audio.ready",
                "protocol": "oneone.runtime.v1",
                "session": payload,
                "format": "pcm16",
                "sample_rate": 16000,
                "channels": 1,
                "stt_provider": f"deepgram-{stt_model}",
                "tts_provider": tts_provider,
                # Modern browsers echo render progress so the server can tell
                # speaker echo from a deliberate interruption. Older clients
                # simply ignore the flag and fall back to time estimates.
                "playback_feedback": True,
                # The reply path can consume a bounded playback.summary.
                "playback_summary": True,
            }
            if worker_id is not None:
                ready_event["worker_id"] = worker_id
                ready_event["worker_pid"] = os.getpid()
            await emit(ready_event)

            async def announce_audio_completed(*, cancelled: bool = False):
                nonlocal speaking
                speaking = False
                if current_reply is not None and not cancelled:
                    current_reply.completed = True
                    current_reply.completed_at = time.monotonic()
                event: dict = {"type": "audio.completed", "generation": reply_generation}
                if current_reply is not None:
                    event["playback_id"] = current_reply.playback_id
                    event["turn_id"] = current_reply.turn_id
                await emit(event)
                if terminal_reply.is_set():
                    audio_drained.set()

            async def flush_tts(*, terminal=False, stage: _FailureStage = _FailureStage.TTS_WRITE):
                nonlocal pending_flushes, unflushed_tts
                if unflushed_tts and aura and not browser_tts:
                    while aura_flushes:
                        remaining = aura_flushes[0] + _AURA_FLUSH_WINDOW_SECONDS - time.monotonic()
                        if remaining <= 0:
                            aura_flushes.popleft()
                        elif len(aura_flushes) >= _AURA_FLUSH_LIMIT:
                            await asyncio.sleep(remaining)
                        else:
                            break
                    aura_flushes.append(time.monotonic())
                if unflushed_tts:
                    unflushed_tts = False
                    pending_flushes += 1
                    await send_provider(tts, json.dumps({"type": "Flush"}), stage)
                elif pending_flushes == 0:
                    await announce_audio_completed()
                if terminal:
                    terminal_flush_sent.set()

            async def interrupt(
                request_id: str | None = None, *, source: str | None = None
            ) -> bool:
                nonlocal suppress_audio, speaking, reply_generation
                nonlocal terminal_playback_stopped
                nonlocal interrupted_reply, interruption_time
                now = time.monotonic()
                target = current_reply
                if not _reply_outstanding(
                    target, now, output_rate, ack_expected=expects_playback_ack
                ) and _reply_outstanding(
                    previous_reply, now, output_rate, ack_expected=expects_playback_ack
                ):
                    target = previous_reply
                event = {"type": "audio.interrupted", "generation": reply_generation}
                if target is not None:
                    event["playback_id"] = target.playback_id
                    event["turn_id"] = target.turn_id
                if request_id is not None:
                    event["request_id"] = request_id
                if terminal_reply.is_set():
                    if request_id is not None:
                        # The result has already ended the session. Drop its audio
                        # and let the normal synthesis drain finish the transport.
                        terminal_playback_stopped = True
                        await emit(event)
                    return False
                if not interrupt_done.is_set():
                    if request_id is not None:
                        await emit(event)
                    return False
                synthesizing = speaking or pending_flushes > 0 or unflushed_tts
                turn_running = turn_task is not None and not turn_task.done()
                outstanding = _reply_outstanding(
                    target, now, output_rate, ack_expected=expects_playback_ack
                )
                if not (synthesizing or outstanding or turn_running):
                    if request_id is not None:
                        await emit(event)
                    return False
                if synthesizing:
                    interrupt_done.clear()
                    suppress_audio = True
                    speaking = False
                if target is not None:
                    if target.spoken_text and not target.drained and not target.stopped:
                        interrupted_reply = target
                        interruption_time = now
                        interruption_feedback.clear()
                    target.stopped = True
                # Advance the generation so packets from the stopped reply no
                # longer belong to the active one.
                reply_generation += 1
                if (
                    turn_running
                    and turn_task is not asyncio.current_task()
                    and not turn_task.cancelling()
                ):
                    turn_task.cancel()
                # Playback can outlast synthesis on the browser and carrier.
                event["generation"] = reply_generation
                await emit(event)
                if synthesizing:
                    await send_provider(tts, json.dumps(interrupt_message), _FailureStage.TTS_WRITE)
                if source is not None:
                    voice_metrics.increment(
                        "voice.interruptions",
                        decision=interruption_decision_label(source),
                        **metric_labels,
                    )
                return True

            async def handle_playback_progress(
                command: dict, *, exact_position: bool = True
            ) -> None:
                """Consume the browser's render feedback for one reply.

                Unknown, stale and impossible reports are ignored so a
                malfunctioning or older client cannot corrupt turn ownership.
                """

                playback_id = command.get("playback_id")
                if not isinstance(playback_id, str) or not playback_id or len(playback_id) > 64:
                    return
                reply = reply_for(playback_id)
                if reply is None:
                    return
                state = command.get("state")
                if state not in {"playing", "drained", "stopped"}:
                    return
                now = time.monotonic()
                accepted = _accept_played_samples(
                    reply, command.get("played_samples"), sample_rate=output_rate, now=now
                )
                if accepted is None:
                    return
                reply.played_samples = accepted
                reply.saw_progress = True
                reply.progress_at = now
                if state in {"drained", "stopped"}:
                    reply.drained = True
                    reply.position_confirmed = exact_position
                    if state == "stopped":
                        reply.stopped = True
                    else:
                        reply.drained_at = now
                    if reply is interrupted_reply:
                        interruption_feedback.set()
                    if terminal_reply.is_set() and reply is current_reply:
                        terminal_playback_done.set()

            async def handle_playback_summary(command: dict) -> None:
                """Consume the browser's bounded terminal summary for one reply.

                Validated in-process; unknown, duplicate and turn-mismatched
                summaries are ignored so a malfunctioning or older client cannot
                corrupt turn ownership. A valid summary is recorded exactly once.
                """
                try:
                    summary = playback_summary_from_command(
                        command, generation=max(1, reply_generation)
                    )
                except VoiceProtocolError:
                    return
                reply = reply_for(summary.playback_id)
                if reply is None or reply.summary_recorded:
                    return
                if (
                    summary.turn_id is not None
                    and reply.turn_id is not None
                    and summary.turn_id != reply.turn_id
                ):
                    return
                reply.summary_recorded = True
                reply.summary_status = summary.status
                reply.summary_turn_id = summary.turn_id
                if reply.summary_event is not None:
                    reply.summary_event.set()
                voice_playback_metrics.record_playback_summary(
                    summary=summary, session_ref=session_ref(session_id)
                )

            async def receive_browser():
                nonlocal close_reason, end_outcome
                audio_bytes = 0
                flux_pcm = bytearray()
                while True:
                    with observe_failure(_FailureStage.BROWSER_RECEIVE):
                        message = await asyncio.wait_for(io.receive(), timeout=receive_timeout)
                    if message["type"] == "websocket.disconnect":
                        close_reason = "disconnected"
                        return
                    if message.get("bytes") is not None:
                        audio = message["bytes"]
                        with observe_failure(_FailureStage.BROWSER_PCM):
                            if not audio or len(audio) % 2 or len(audio) > 32_000:
                                raise ValueError("Invalid PCM frame")
                            audio_bytes += len(audio)
                            if audio_bytes > 32_000 * (time.monotonic() - transport_started + 2):
                                raise ValueError("Audio frames exceed real-time input rate")
                        await check_provider_access()
                        if flux_stt:
                            flux_pcm.extend(audio)
                            while len(flux_pcm) >= 2560:  # 80 ms of 16 kHz mono PCM16.
                                await send_provider(
                                    stt, bytes(flux_pcm[:2560]), _FailureStage.STT_WRITE
                                )
                                del flux_pcm[:2560]
                        else:
                            await send_provider(stt, audio, _FailureStage.STT_WRITE)
                        if gate is not None:
                            transition = await asyncio.to_thread(gate.push, audio)
                            if transition == "start":
                                note_speech_start()
                            elif transition == "end":
                                # Local Silero end-of-speech: force the final
                                # transcript now instead of waiting for
                                # Deepgram's slower fallback endpointing.
                                await send_provider(
                                    stt, json.dumps({"type": "Finalize"}), _FailureStage.STT_WRITE
                                )
                        continue
                    with observe_failure(_FailureStage.BROWSER_CONTROL):
                        raw = message.get("text") or ""
                        if len(raw) > 16_000:
                            raise ValueError("Control frame too large")
                        command = json.loads(raw)
                        if not isinstance(command, dict):
                            raise ValueError("Control frame must be an object")
                    kind = command.get("type")
                    if kind == "end":
                        close_reason = "ended"
                        outcome = command.get("outcome")
                        end_outcome = str(outcome)[:200] if outcome else None
                        return
                    if kind == "ping":
                        await emit({"type": "pong"})
                    elif kind == "interrupt":
                        request_id = command.get("request_id")
                        await interrupt(
                            request_id
                            if isinstance(request_id, str) and len(request_id) <= 64
                            else None,
                            source="interrupt_request",
                        )
                    elif kind == "playback.progress":
                        await handle_playback_progress(command)
                    elif kind == "playback.summary":
                        await handle_playback_summary(command)
                    elif kind == "playback":
                        # Carrier marks and pre-progress browser clients report milliseconds.
                        status = command.get("status")
                        if status in {"finished", "cleared"}:
                            ms = command.get("position_ms", command.get("played_ms"))
                            if type(ms) is int and 0 <= ms <= 86_400_000:
                                await handle_playback_progress(
                                    {
                                        "playback_id": command.get("playback_id"),
                                        "state": "drained" if status == "finished" else "stopped",
                                        "played_samples": ms * output_rate // 1000,
                                    },
                                    exact_position=(
                                        status == "finished" or "position_ms" in command
                                    ),
                                )
                    elif kind == "user_message":
                        text = command.get("text", "")
                        with observe_failure(_FailureStage.BROWSER_CONTROL):
                            if not isinstance(text, str) or not 1 <= len(text.strip()) <= 4000:
                                raise ValueError("Invalid caller text")
                        await interrupt(source="user_message")
                        turns.admit(text, new_utterance=True)

            async def receive_stt():
                nonlocal provider_failure
                segments: list[str] = []
                previous_words: list[str] = []
                interim_barge_in = False
                nova_onset = -1.0
                nova_pending_end = -1.0
                nova_closed_end = -1.0
                last_word_seen_at: float | None = None

                async def admit_final(
                    text: str, *, eos_event_at: float | None = None
                ) -> None:
                    nonlocal last_word_seen_at
                    word_seen_at = last_word_seen_at
                    last_word_seen_at = None
                    new_utterance = speech_active
                    note_speech_end()
                    # Provider replays must have no playback side effects.
                    if not text or turns.is_duplicate(text, new_utterance=new_utterance):
                        return
                    admitted_at = time.monotonic()
                    if eos_event_at is not None:
                        if word_seen_at is not None:
                            # Proxy: last locally observed word -> final transcript.
                            voice_metrics.record_duration(
                                "voice.stt.endpoint.duration",
                                admitted_at - word_seen_at,
                                **metric_labels,
                            )
                        # Proxy: provider end-of-turn event -> turn admitted.
                        voice_metrics.record_duration(
                            "voice.stt.utterance_end.delay",
                            admitted_at - eos_event_at,
                            **metric_labels,
                        )
                    if not interim_barge_in:
                        await interrupt(source="caller_final")
                    turns.admit(
                        text, new_utterance=new_utterance, provider_eos_at=eos_event_at
                    )

                async def finish_nova_utterance(*, eos_event_at: float | None = None) -> None:
                    nonlocal nova_pending_end, nova_closed_end, interim_barge_in
                    nova_closed_end = max(nova_closed_end, nova_pending_end)
                    nova_pending_end = -1.0
                    await admit_final(" ".join(segments), eos_event_at=eos_event_at)
                    segments.clear()
                    previous_words.clear()
                    interim_barge_in = False

                async for raw in provider_messages(stt, _FailureStage.STT_READ):
                    event = provider_event(raw, _FailureStage.STT_READ)
                    kind = event.get("type")
                    if flux_stt:
                        if kind in {"Error", "FatalError"}:
                            voice_metrics.increment(
                                "voice.provider.errors",
                                provider="deepgram",
                                stage="stt",
                                **metric_labels,
                            )
                            provider_failure = True
                            remember_failure(
                                _SessionFailure(_FailureStage.STT_READ, "provider_error")
                            )
                            raise _RecognitionFailure("Speech recognition failed")
                        if kind == "TurnInfo":
                            text = event.get("transcript")
                            text = text.strip() if isinstance(text, str) else ""
                            if len(text) > 4000:
                                raise ValueError("Caller utterance too large")
                            if event.get("event") == "StartOfTurn":
                                note_speech_start()
                                interim_barge_in = False
                                if text and not suppress_echo(text):
                                    last_word_seen_at = time.monotonic()
                                    interim_barge_in = await interrupt(source="caller_interim")
                            elif event.get("event") == "EndOfTurn":
                                await admit_final(
                                    text if not suppress_echo(text) else "",
                                    eos_event_at=time.monotonic(),
                                )
                                interim_barge_in = False
                        continue
                    if kind == "SpeechStarted":
                        timestamp = event.get("timestamp")
                        if isinstance(timestamp, (int, float)):
                            if timestamp <= max(nova_closed_end, nova_onset):
                                continue
                            nova_onset = timestamp
                        note_speech_start()
                    elif kind == "Results":
                        alternatives = event.get("channel", {}).get("alternatives", [])
                        best = alternatives[0] if alternatives else {}
                        text = best.get("transcript")
                        text = text.strip() if isinstance(text, str) else ""
                        result_end = _nova_result_end(event, best)
                        if (
                            result_end is not None
                            and result_end <= max(nova_closed_end, nova_onset)
                        ):
                            # A delayed result belongs to earlier audio even if
                            # the browser has already detected new speech.
                            continue
                        if text and speech_active and not event.get("is_final"):
                            # The last locally observed word before the final
                            # transcript is the endpoint-duration boundary.
                            last_word_seen_at = time.monotonic()
                        if not event.get("is_final"):
                            words = text.lower().strip(".!?,").split()
                            if (
                                speech_active
                                and not segments
                                and not interim_barge_in
                                and previous_words
                                and words[: len(previous_words)] == previous_words
                                and _is_deliberate_interim(" ".join(previous_words))
                                and not suppress_echo(" ".join(previous_words))
                            ):
                                interim_barge_in = await interrupt(source="caller_interim")
                            previous_words = words
                            continue
                        if text and result_end is not None and result_end <= nova_pending_end:
                            continue
                        if result_end is not None:
                            nova_pending_end = max(nova_pending_end, result_end)
                        previous_words = []
                        if text and not suppress_echo(text):
                            segments.append(text)
                        if sum(map(len, segments)) > 4000:
                            raise ValueError("Caller utterance too large")
                        if event.get("speech_final") or event.get("from_finalize"):
                            await finish_nova_utterance(eos_event_at=time.monotonic())
                    elif kind == "UtteranceEnd":
                        last_word_end = event.get("last_word_end")
                        if isinstance(last_word_end, (int, float)) and last_word_end <= max(
                            nova_onset,
                            nova_closed_end,
                            nova_pending_end - _STT_CLOCK_TOLERANCE_SECONDS,
                        ):
                            continue
                        if segments or nova_pending_end >= 0:
                            await finish_nova_utterance(eos_event_at=time.monotonic())
                    elif kind == "Error":
                        voice_metrics.increment(
                            "voice.provider.errors",
                            provider="deepgram",
                            stage="stt",
                            **metric_labels,
                        )
                        provider_failure = True
                        remember_failure(_SessionFailure(_FailureStage.STT_READ, "provider_error"))
                        raise _RecognitionFailure("Speech recognition failed")
                provider_failure = True
                remember_failure(_SessionFailure(_FailureStage.STT_READ, "stream_ended"))
                raise _RecognitionFailure("Speech recognition disconnected")

            async def receive_tts():
                nonlocal suppress_audio, speaking, pending_flushes, unflushed_tts
                nonlocal provider_failure
                partial_sample = b""
                async for raw in provider_messages(tts, _FailureStage.TTS_READ):
                    if isinstance(raw, bytes):
                        if not suppress_audio and not terminal_playback_stopped:
                            # WebSocket messages can split a little-endian PCM16 sample.
                            raw = partial_sample + raw
                            aligned = len(raw) & ~1
                            raw, partial_sample = raw[:aligned], raw[aligned:]
                            if not raw:
                                continue
                            if current_reply is None:
                                begin_reply()
                            if current_reply is None or current_reply.stopped:
                                # A stopped reply's trailing packets must never
                                # reopen playback or look like a new turn.
                                continue
                            if not current_reply.first_pcm_recorded:
                                first_pcm_at = time.monotonic()
                                if current_reply.tts_request_at is not None:
                                    voice_metrics.record_duration(
                                        "voice.tts.first_pcm.duration",
                                        first_pcm_at - current_reply.tts_request_at,
                                        **metric_labels,
                                    )
                                current_reply.first_pcm_at = first_pcm_at
                                current_reply.first_pcm_recorded = True
                            if not speaking:
                                speaking = True
                                current_reply.note_speech_started(time.monotonic())
                                if turn_started_at is not None:
                                    start_seconds = time.monotonic() - turn_started_at
                                    telemetry.log_event(
                                        "voice.turn.start_to_first_audio",
                                        duration_ms=round(start_seconds * 1000),
                                    )
                                    voice_metrics.record_duration(
                                        "voice.turn.start_to_first_audio",
                                        start_seconds,
                                        **metric_labels,
                                    )
                                started = {
                                    "type": "audio.started",
                                    "sample_rate": output_rate,
                                    "generation": reply_generation,
                                }
                                if current_reply is not None:
                                    started["playback_id"] = current_reply.playback_id
                                    started["turn_id"] = current_reply.turn_id
                                await emit(started)
                            for offset in range(0, len(raw), 32_000):
                                await send_audio(raw[offset : offset + 32_000])
                        continue
                    event = provider_event(raw, _FailureStage.TTS_READ)
                    kind = event.get("type")
                    if (
                        kind == "SpeechStarted"
                        and not speaking
                        and not suppress_audio
                        and not terminal_playback_stopped
                    ):
                        if current_reply is None:
                            begin_reply()
                        if current_reply is None or current_reply.stopped:
                            continue
                        speaking = True
                        current_reply.note_speech_started(time.monotonic())
                        started = {
                            "type": "audio.started",
                            "sample_rate": output_rate,
                            "generation": reply_generation,
                        }
                        started["playback_id"] = current_reply.playback_id
                        started["turn_id"] = current_reply.turn_id
                        await emit(started)
                    elif kind == completion_message and pending_flushes and not suppress_audio:
                        partial_sample = b""
                        pending_flushes -= 1
                        if pending_flushes == 0 and not unflushed_tts:
                            await announce_audio_completed()
                    elif suppress_audio and (
                        kind == interrupt_ack
                        or (
                            not aura
                            and kind == "Warning"
                            and event.get("code") == "NO_AUDIO_GENERATED"
                        )
                    ):
                        partial_sample = b""
                        suppress_audio = False
                        pending_flushes = 0
                        unflushed_tts = False
                        await announce_audio_completed(cancelled=True)
                        interrupt_done.set()
                    elif kind == "Error":
                        voice_metrics.increment(
                            "voice.provider.errors",
                            provider="elevenlabs" if browser_tts else "deepgram",
                            stage="tts",
                            **metric_labels,
                        )
                        provider_failure = True
                        remember_failure(_SessionFailure(_FailureStage.TTS_READ, "provider_error"))
                        raise _SynthesisFailure("Speech synthesis failed")
                    elif kind == "Warning" and aura and not browser_tts and "flush" in raw.lower():
                        voice_metrics.increment(
                            "voice.provider.errors",
                            provider="deepgram",
                            stage="tts",
                            **metric_labels,
                        )
                        provider_failure = True
                        remember_failure(_SessionFailure(_FailureStage.TTS_READ, "provider_error"))
                        raise _SynthesisFailure("Speech synthesis flush rejected")
                provider_failure = True
                remember_failure(_SessionFailure(_FailureStage.TTS_READ, "stream_ended"))
                raise _SynthesisFailure("Speech synthesis disconnected")

            async def run_turn_body(turn: VoiceTurn):
                nonlocal turn_started_at, turn_counter, interrupted_reply, active_turn_id
                nonlocal provider_failure
                await asyncio.wait_for(interrupt_done.wait(), timeout=5)
                note = None
                if interrupted_reply is not None:
                    clipped = interrupted_reply
                    if not clipped.drained and expects_playback_ack:
                        try:
                            await asyncio.wait_for(interruption_feedback.wait(), timeout=0.12)
                        except TimeoutError:
                            pass
                    heard_samples = min(
                        clipped.sent_samples,
                        _rendered_samples(clipped, interruption_time, output_rate),
                    )
                    note = delivery_note(
                        clipped.spoken_text,
                        played_ms=round(heard_samples * 1000 / output_rate),
                        total_ms=round(clipped.sent_samples * 1000 / output_rate),
                        uncertain=not clipped.position_confirmed,
                        synthesis_complete=clipped.completed,
                    )
                    interrupted_reply = None
                turn_counter += 1
                turn_id = f"t{turn_counter}"
                active_turn_id = turn_id
                provider_failure = False
                begin_reply(turn_id, provider_eos_at=turn.provider_eos_at)
                text = turn.text
                started_at = time.monotonic()
                turn_started_at = started_at
                first_delta_at: float | None = None
                spoken_reply = StreamingSpeechText()

                async def speak(piece: str) -> None:
                    nonlocal unflushed_tts
                    if piece.strip() and not suppress_audio and not terminal_playback_stopped:
                        await check_provider_access()
                        note_spoken(piece)
                        unflushed_tts = True
                        if current_reply is not None and current_reply.tts_request_at is None:
                            # First ``Speak`` marks the synthesis request boundary.
                            current_reply.tts_request_at = time.monotonic()
                        await send_provider(
                            tts,
                            json.dumps({"type": "Speak", "text": piece}),
                            _FailureStage.TTS_WRITE,
                        )

                await emit({
                    "type": "transcript.user", "text": text, "final": True, "turn_id": turn_id,
                })
                await emit({"type": "assistant.started", "turn_id": turn_id})
                with telemetry.span(
                    "voice.llm",
                    session_ref=session_ref_value,
                    turn_id=turn_id,
                    channel=channel,
                    execution_mode=execution_mode,
                ):
                    async with aclosing(
                        run_events(
                            engine,
                            session_id,
                            workspace_id,
                            text,
                            guard=guard,
                            delivery_note=note,
                        )
                    ) as events:
                        # Keep exactly one model read pending. While the model stalls,
                        # release safe phrases once Track D's deadline for the current
                        # hold expires so the caller hears useful speech before the
                        # reply completes. Request the next read only after processing
                        # the current event so the loop matches ``async for`` timing.
                        stream = events.__aiter__()
                        pending = asyncio.ensure_future(stream.__anext__())
                        try:
                            while True:
                                deadline = spoken_reply.deadline
                                timeout = (
                                    None
                                    if deadline is None
                                    else max(0.0, deadline - time.monotonic())
                                )
                                done, _ = await asyncio.wait({pending}, timeout=timeout)
                                if pending not in done:
                                    phrase = spoken_reply.release_due()
                                    if phrase:
                                        await speak(phrase)
                                    continue
                                try:
                                    event = pending.result()
                                except StopAsyncIteration:
                                    break
                                if event["type"] in {"assistant.delta", "assistant.completed"}:
                                    event = {**event, "turn_id": turn_id}
                                if event["type"] == "assistant.delta" and not suppress_audio:
                                    piece = str(event.get("text", ""))
                                    if first_delta_at is None:
                                        first_delta_at = time.monotonic()
                                        delta_seconds = first_delta_at - started_at
                                        telemetry.log_event(
                                            "voice.llm.first_delta",
                                            duration_ms=round(delta_seconds * 1000),
                                            session_ref=session_ref_value,
                                            turn_id=turn_id,
                                        )
                                        voice_metrics.record_duration(
                                            "voice.llm.first_delta.duration",
                                            delta_seconds,
                                            **metric_labels,
                                        )
                                    await speak(spoken_reply.push(piece))
                                terminal = (
                                    event["type"] == "assistant.completed"
                                    and event.get("session_status") == "ended"
                                )
                                if terminal:
                                    terminal_reply.set()
                                if event["type"] == "assistant.completed":
                                    await speak(spoken_reply.finish())
                                await emit(event)
                                if event["type"] == "assistant.completed":
                                    took_ms = event.get("took_ms")
                                    if isinstance(took_ms, bool) or not isinstance(
                                        took_ms, (int, float)
                                    ):
                                        took_ms = (time.monotonic() - started_at) * 1000
                                    telemetry.log_event(
                                        "voice.llm.complete",
                                        duration_ms=round(float(took_ms)),
                                        session_ref=session_ref_value,
                                        turn_id=turn_id,
                                    )
                                    voice_metrics.record_duration(
                                        "voice.llm.complete.duration",
                                        float(took_ms) / 1000.0,
                                        **metric_labels,
                                    )
                                    # One TTS stage span per reply: the flush
                                    # covers the remaining synthesis and the
                                    # terminal boundary, closing on every path.
                                    with telemetry.span(
                                        "voice.tts",
                                        session_ref=session_ref_value,
                                        turn_id=turn_id,
                                        channel=channel,
                                        execution_mode=execution_mode,
                                    ):
                                        await flush_tts(terminal=terminal)
                                    # The model stream is finished; end the turn now
                                    # so a later caller turn never sees it running.
                                    break
                                if event["type"] == "error":
                                    # The runtime bridge counts the provider
                                    # error; the turn must not then be recorded
                                    # as a completion.
                                    await interrupt()
                                    return False
                                pending = asyncio.ensure_future(stream.__anext__())
                        finally:
                            if not pending.done():
                                pending.cancel()
                            await asyncio.gather(pending, return_exceptions=True)
                return True

            async def run_turn(turn: VoiceTurn):
                # One root trace per turn, linked to the gateway admission
                # context; ``playback_id`` stays on the reply it was created for.
                with telemetry.span(
                    "voice.turn",
                    context=Context(),
                    links=admission_links,
                    session_ref=session_ref_value,
                    channel=channel,
                    execution_mode=execution_mode,
                ) as turn_span:
                    # Export a zero completion point even if the worker's first
                    # turns all fail. A missing series would suppress the alert.
                    voice_metrics.increment("voice.turn.completions", amount=0, **metric_labels)
                    voice_metrics.increment("voice.turn.attempts", **metric_labels)
                    outcome = None
                    try:
                        if not await run_turn_body(turn):
                            outcome = "failure"
                        else:
                            outcome = "completion"
                    except (asyncio.CancelledError, TurnCancelled):
                        # A provider socket failure cancels the turn too; that is
                        # a failed turn, not a caller barge-in.
                        outcome = "failure" if provider_failure else "cancellation"
                        raise
                    except TimeoutError:
                        outcome = "timeout"
                        raise
                    except VoiceOwnershipLost:
                        outcome = "cancellation"
                        raise
                    except Exception:
                        outcome = "failure"
                        raise
                    finally:
                        outcome = outcome or "failure"
                        turn_span.set_attribute("turn_id", active_turn_id)
                        turn_span.set_attribute("outcome", outcome)
                        voice_metrics.increment(
                            f"voice.turn.{_OUTCOME_COUNTER[outcome]}", **metric_labels
                        )
                        telemetry.log_event(
                            f"voice.turn.{_OUTCOME_EVENT[outcome]}",
                            turn_id=active_turn_id,
                            session_ref=session_ref_value,
                            channel=channel,
                            execution_mode=execution_mode,
                        )

            async def dispatch():
                nonlocal turn_task
                while True:
                    pending = asyncio.create_task(turns.get())
                    try:
                        if turn_task:
                            done, _ = await asyncio.wait(
                                {pending, turn_task},
                                return_when=asyncio.FIRST_COMPLETED,
                            )
                            if turn_task in done and not turn_task.cancelled():
                                turn_task.result()
                        turn = await pending
                        if turn_task:
                            # Cancellation closes the model request, then releases the
                            # runtime lock before the follow-up tries to acquire it.
                            await asyncio.wait({turn_task})
                            if not turn_task.cancelled():
                                turn_task.result()
                    finally:
                        if not pending.done():
                            pending.cancel()
                    if not terminal_reply.is_set():
                        turn_task = asyncio.create_task(run_turn(turn))

            async def keepalive():
                while True:
                    await asyncio.sleep(5)
                    await send_provider(
                        stt, json.dumps({"type": "KeepAlive"}), _FailureStage.STT_KEEPALIVE
                    )

            async def finish_terminal_reply():
                nonlocal close_reason
                await terminal_flush_sent.wait()
                try:
                    await asyncio.wait_for(audio_drained.wait(), timeout=10)
                except TimeoutError:
                    pass
                if (
                    expects_playback_ack
                    and current_reply is not None
                    and current_reply.sent_samples
                ):
                    try:
                        await asyncio.wait_for(
                            terminal_playback_done.wait(), timeout=_PLAYBACK_ACK_TIMEOUT_SECONDS
                        )
                    except TimeoutError:
                        pass
                # Record an absent summary exactly once, after a bounded wait
                # that stays under the playback-ack timeout. A slow or missing
                # summary never turns a completed reply into a failure. Only a
                # player-backed transport expects a summary at all, so a carrier
                # or legacy client closes without a wait and records nothing.
                terminal = current_reply
                if (
                    expects_playback_summary
                    and terminal is not None
                    and terminal.playback_id
                    and terminal.sent_samples
                    and not terminal.summary_recorded
                ):
                    event = terminal.summary_event
                    if event is not None:
                        try:
                            await asyncio.wait_for(
                                event.wait(),
                                timeout=_PLAYBACK_SUMMARY_WAIT_SECONDS,
                            )
                        except TimeoutError:
                            pass
                    if not terminal.summary_recorded:
                        terminal.summary_recorded = True
                        voice_playback_metrics.record_missing_summary(
                            playback_id=terminal.playback_id,
                            turn_id=terminal.turn_id,
                            session_ref=session_ref(session_id),
                        )
                close_reason = "ended"

            greeting = next((m["text"] for m in payload["transcript"] if m["role"] == "agent"), "")
            greeting = speech_text(greeting).strip()
            if greeting and payload["turn_count"] == 0:
                begin_reply("greeting")
                note_spoken(greeting)
                unflushed_tts = True
                await send_provider(
                    tts,
                    json.dumps({"type": "Speak", "text": greeting}),
                    _FailureStage.GREETING_SPEAK,
                )
                await flush_tts(stage=_FailureStage.GREETING_FLUSH)
            tasks = [
                asyncio.create_task(f())
                for f in (
                    receive_browser,
                    receive_stt,
                    receive_tts,
                    dispatch,
                    finish_terminal_reply,
                )
            ]
            if not flux_stt:
                tasks.append(asyncio.create_task(keepalive()))
            # The browser preview is bounded to the planned default 15 minutes.
            done, _pending = await asyncio.wait(
                tasks, timeout=900, return_when=asyncio.FIRST_COMPLETED
            )
            if not done:
                close_reason = "timeout"
            for task in done:
                task.result()
    except TurnCancelled:
        close_reason = "cancelled"
    except asyncio.CancelledError:
        close_reason = "cancelled"
        raise
    except Exception as exc:
        close_reason = "error"
        # Keep provider exceptions, request URLs and assignment IDs out of
        # diagnostics. Older worker relays only forward the fixed detail.
        if isinstance(exc, _RecognitionFailure):
            code, detail = "stt_failed", "Speech recognition failed"
        elif isinstance(exc, _SynthesisFailure):
            code, detail = "tts_failed", "Speech synthesis failed"
        else:
            code = "speech_connection_failed"
            detail = "Voice connection failed; check the assigned providers"
        failure = first_failure or _failure_details(_FailureStage.SESSION, exc)
        provider_close = (
            f" provider_close_code={failure.provider_close_code}"
            if failure.provider_close_code is not None
            else ""
        )
        logger.warning(
            "Speech session failed: %s stage=%s category=%s%s",
            code, failure.stage, failure.category, provider_close,
        )
        try:
            await emit({"type": "error", "code": code, "detail": detail})
        except Exception:
            pass
    finally:
        with CancelScope(shield=True):
            for task in tasks:
                task.cancel()
            if turn_task and not turn_task.cancelling():
                turn_task.cancel()
            await asyncio.gather(
                *tasks, *([turn_task] if turn_task else []), return_exceptions=True
            )
    return VoiceClose(reason=close_reason, outcome=end_outcome)
