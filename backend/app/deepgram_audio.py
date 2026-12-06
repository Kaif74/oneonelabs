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
import time
from collections import deque
from contextlib import AsyncExitStack, aclosing
from dataclasses import dataclass
from functools import partial
from typing import Protocol
from urllib.parse import urlencode

from anyio import CancelScope
from fastapi import WebSocket
from websockets.asyncio.client import connect

from app.core.config import get_settings
from app.core.db import TenantSession
from app.execution_config import execution_config
from app.playback import FINISHED, PlaybackTracker
from app.provider_connections import runtime_connection
from app.provider_models import FLUX_STT_MODELS, NOVA_STT_LANGUAGES
from app.provider_network import public_address
from app.runtime import end_session, resolve_agent, resolve_runtime, session_payload
from app.runtime_stream import TurnCancelled, turn_events
from app.security import decrypt_secret
from app.silero_vad import build_silero_gate
from app.speech_text import StreamingSpeechText, speech_text
from app.voice_barge_in import CallerSpeechPolicy, delivery_note, is_stop_request
from app.voice_readiness import preview_readiness
from app.voice_turns import DUPLICATE, EMPTY, VoiceTurnQueue

logger = logging.getLogger("oneone.deepgram")
_PLAYBACK_ACK_TIMEOUT_SECONDS = 5.0
_INTERRUPTION_ACK_TIMEOUT_SECONDS = 0.2
_AURA_FLUSH_LIMIT = 20
_AURA_FLUSH_WINDOW_SECONDS = 60


class VoiceIO(Protocol):
    async def send_json(self, event: dict) -> None: ...

    async def send_bytes(self, data: bytes) -> None: ...

    async def receive(self) -> dict: ...


@dataclass(frozen=True)
class VoiceClose:
    reason: str
    outcome: str | None = None


@dataclass(frozen=True)
class InterruptedReply:
    text: str
    total_ms: int
    estimated_ms: int
    playback_id: str | None
    synthesis_complete: bool


class BrowserVoiceIO:
    """Adapter for the public same-origin browser WebSocket."""

    # The browser reports finished/cleared playback for the terminal reply.
    expects_playback_ack = True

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


def speech_config(engine, session_id: str, workspace_id: str) -> dict | None:
    with TenantSession(engine, workspace_id=workspace_id) as session:
        runtime = resolve_runtime(session, session_id)
        with execution_config(runtime.execution_snapshot):
            settings = get_settings()
            if runtime_connection(session, runtime.agent_id, "llm") is None and not (
                settings.allow_installation_llm and settings.llm_configured
            ):
                raise ValueError("Assign an LLM connection before starting a voice preview")
            record = runtime_connection(session, runtime.agent_id, "speech")
        if record is None:
            return None
        return {
            "key": decrypt_secret(record.credentials_encrypted),
            "model": record.model,
            "voice": record.voice,
            "agent_voice": (runtime.execution_snapshot or {}).get("agent", {}).get("voice_id", ""),
        }


def session_voice_readiness(engine, session_id: str, workspace_id: str):
    with TenantSession(engine, workspace_id=workspace_id) as session:
        runtime = resolve_runtime(session, session_id)
        with execution_config(runtime.execution_snapshot):
            return preview_readiness(session, runtime.agent_id)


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
    playback_pending = False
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
    run_events = turn_runner or partial(turn_events, cancellable_llm=True)
    # Replies are tagged with a generation so a client can drop packets from a
    # stopped reply; the counter advances on every interruption.
    reply_generation = 0
    # One unique playback id per spoken reply, plus bounded acknowledgment state.
    playback = PlaybackTracker()
    turn_counter = 0
    current_turn_id: str | None = None
    speech_active = False
    # One policy decides barge-in and turn admission for both Nova and Flux.
    speech_policy = CallerSpeechPolicy()
    assistant_echo_text = ""
    assistant_spoken_parts: list[str] = []
    estimated_playback_end: float | None = None
    playback_completed_at: float | None = None
    playback_audio_seconds = 0.0
    expects_playback_ack = getattr(io, "expects_playback_ack", False)
    # What the caller actually heard of an interrupted reply, forwarded to the
    # next turn so it does not assume undelivered words were heard.
    interrupted_reply: InterruptedReply | None = None
    interruption_ack = asyncio.Event()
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

    async def send_provider(socket, message):
        async with asyncio.timeout(5):
            await socket.send(message)

    async def check_provider_access():
        if guard is not None:
            # Input frames arrive about 31 times a second; use the guard's
            # throttled input check when it has one. Commits and outbound sends
            # still take the full ownership path.
            check = getattr(guard, "check_input", None)
            await asyncio.to_thread(check or guard)

    # InternalVoiceIO fences each outgoing frame at the actual worker send.
    async def emit(event):
        async with lock:
            await asyncio.wait_for(io.send_json(event), timeout=5)

    async def send_audio(data: bytes):
        nonlocal playback_pending, playback_audio_seconds, estimated_playback_end
        async with lock:
            if not suppress_audio and not terminal_playback_stopped:
                playback_pending = True
                duration = len(data) / (output_rate * 2)
                playback_audio_seconds += duration
                now = time.monotonic()
                # A new chunk extends the queue or starts after a synthesis gap.
                estimated_playback_end = max(now, estimated_playback_end or now) + duration
                await asyncio.wait_for(io.send_bytes(data), timeout=5)

    def playback_state(now: float) -> tuple[bool, float | None]:
        """Whether a reply may still be audible, plus its estimated end."""

        if not suppress_audio and (
            playback.current is not None or pending_flushes or unflushed_tts
        ):
            return True, None
        last = playback.last
        if last is None:
            return False, None
        report = playback.report(last)
        if report is not None:
            return False, report.confirmed_at if report.status == FINISHED else None
        if estimated_playback_end is None or not playback_pending:
            return False, None
        if now < estimated_playback_end:
            return True, None
        if expects_playback_ack and playback_completed_at is not None:
            ack_deadline = (
                max(estimated_playback_end, playback_completed_at) + _PLAYBACK_ACK_TIMEOUT_SECONDS
            )
            if now < ack_deadline:
                return True, None
        return False, estimated_playback_end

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
    aura = voice.startswith("aura-")
    interrupt_message = {"type": "Clear"} if aura else {"type": "Interrupt"}
    interrupt_ack = "Cleared" if aura else "SpeechInterrupted"
    completion_message = "Flushed" if aura else "SpeechMetadata"
    aura_flushes: deque[float] = deque()
    output_rate = config.get("output_rate", 16000)
    if not aura:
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
        address = await asyncio.to_thread(public_address, "api.deepgram.com")
        async with AsyncExitStack() as sockets:

            def open_socket(url):
                return sockets.enter_async_context(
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

            async with asyncio.TaskGroup() as setup:
                recognition = setup.create_task(open_socket(stt_url))
                synthesis = setup.create_task(open_socket(tts_url))
                session_data = setup.create_task(
                    asyncio.to_thread(load_payload, engine, session_id, workspace_id)
                )
            stt, tts, payload = recognition.result(), synthesis.result(), session_data.result()
            ready_event = {
                "type": "audio.ready",
                "protocol": "oneone.runtime.v1",
                "session": payload,
                "format": "pcm16",
                "sample_rate": 16000,
                "channels": 1,
                "stt_provider": f"deepgram-{stt_model}",
                "tts_provider": "deepgram-aura-2" if aura else "deepgram-flux",
            }
            if worker_id is not None:
                ready_event["worker_id"] = worker_id
                ready_event["worker_pid"] = os.getpid()
            await emit(ready_event)

            async def announce_audio_completed():
                nonlocal speaking, playback_completed_at
                speaking = False
                playback_id = playback.current
                playback.finish_current()
                event: dict = {
                    "type": "audio.completed",
                    "generation": reply_generation,
                }
                if playback_id is not None:
                    playback_completed_at = time.monotonic()
                    event["playback_id"] = playback_id
                if current_turn_id is not None:
                    event["turn_id"] = current_turn_id
                await emit(event)
                if terminal_reply.is_set():
                    playback.expect_terminal(playback_id)
                    audio_drained.set()

            async def flush_tts(*, terminal=False):
                nonlocal pending_flushes, unflushed_tts
                if unflushed_tts and aura:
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
                    await send_provider(tts, json.dumps({"type": "Flush"}))
                elif pending_flushes == 0:
                    await announce_audio_completed()
                if terminal:
                    terminal_flush_sent.set()

            async def interrupt(request_id: str | None = None) -> bool:
                nonlocal suppress_audio, speaking, playback_pending, reply_generation
                nonlocal terminal_playback_stopped, interrupted_reply
                event = {"type": "audio.interrupted", "generation": reply_generation}
                if playback.last is not None:
                    event["playback_id"] = playback.last
                if current_turn_id is not None:
                    event["turn_id"] = current_turn_id
                if request_id is not None:
                    event["request_id"] = request_id
                if terminal_reply.is_set():
                    if request_id is not None:
                        # The result has already ended the session. Drop its audio
                        # and let the normal synthesis drain finish the transport.
                        terminal_playback_stopped = True
                        playback.expect_terminal(playback.last)
                        audio_drained.set()
                        await emit(event)
                    return False
                if not interrupt_done.is_set():
                    if request_id is not None:
                        await emit(event)
                    return False
                synthesizing = speaking or pending_flushes > 0 or unflushed_tts
                turn_running = turn_task is not None and not turn_task.done()
                if synthesizing or playback_pending:
                    # Record what the caller had heard when the reply stopped.
                    # The acknowledgment below refines the position if it
                    # arrives. The queue estimate covers clients that never
                    # acknowledge playback.
                    total_ms = round(playback_audio_seconds * 1000)
                    if assistant_spoken_parts:
                        remaining_seconds = (
                            max(0.0, estimated_playback_end - time.monotonic())
                            if estimated_playback_end is not None
                            else 0.0
                        )
                        interruption_ack.clear()
                        interrupted_reply = InterruptedReply(
                            text=" ".join(assistant_spoken_parts),
                            total_ms=total_ms,
                            estimated_ms=round(
                                max(0.0, playback_audio_seconds - remaining_seconds) * 1000
                            ),
                            playback_id=(
                                playback.last if estimated_playback_end is not None else None
                            ),
                            synthesis_complete=not synthesizing,
                        )
                if not (synthesizing or playback_pending or turn_running):
                    if request_id is not None:
                        await emit(event)
                    return False
                if synthesizing:
                    interrupt_done.clear()
                    suppress_audio = True
                    speaking = False
                playback_pending = False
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
                    await send_provider(tts, json.dumps(interrupt_message))
                return True

            async def receive_browser():
                nonlocal close_reason, end_outcome, speech_active, playback_pending
                audio_bytes = 0
                flux_pcm = bytearray()
                while True:
                    message = await asyncio.wait_for(io.receive(), timeout=receive_timeout)
                    if message["type"] == "websocket.disconnect":
                        close_reason = "disconnected"
                        return
                    if message.get("bytes") is not None:
                        audio = message["bytes"]
                        if not audio or len(audio) % 2 or len(audio) > 32_000:
                            raise ValueError("Invalid PCM frame")
                        audio_bytes += len(audio)
                        if audio_bytes > 32_000 * (time.monotonic() - transport_started + 2):
                            raise ValueError("Audio frames exceed real-time input rate")
                        await check_provider_access()
                        if flux_stt:
                            flux_pcm.extend(audio)
                            while len(flux_pcm) >= 2560:  # 80 ms of 16 kHz mono PCM16.
                                await send_provider(stt, bytes(flux_pcm[:2560]))
                                del flux_pcm[:2560]
                        else:
                            await send_provider(stt, audio)
                        if gate is not None:
                            transition = await asyncio.to_thread(gate.push, audio)
                            if transition == "start":
                                speech_active = True
                            elif transition == "end":
                                # Local Silero end-of-speech: force the final
                                # transcript now instead of waiting for
                                # Deepgram's slower fallback endpointing.
                                await send_provider(stt, json.dumps({"type": "Finalize"}))
                        continue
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
                            else None
                        )
                    elif kind == "playback":
                        playback_id = command.get("playback_id")
                        status = command.get("status")
                        if (
                            isinstance(playback_id, str)
                            and 1 <= len(playback_id) <= 64
                            and isinstance(status, str)
                        ):
                            played_ms = command.get("played_ms")
                            position_ms = command.get("position_ms")
                            played = (
                                played_ms
                                if isinstance(played_ms, int)
                                and 0 <= played_ms <= 86_400_000
                                else 0
                            )
                            position = (
                                position_ms
                                if isinstance(position_ms, int)
                                and 0 <= position_ms <= 86_400_000
                                else None
                            )
                            accepted = playback.confirm(
                                playback_id,
                                status,
                                played_ms=played,
                                position_ms=position,
                            )
                            if accepted and playback_id == playback.last:
                                playback_pending = False
                            if (
                                accepted
                                and interrupted_reply is not None
                                and playback_id == interrupted_reply.playback_id
                            ):
                                interruption_ack.set()
                            logger.info(
                                "voice playback ack session=%s playback=%s status=%s played_ms=%s",
                                session_id,
                                playback_id,
                                status,
                                played,
                            )
                    elif kind == "user_message":
                        text = command.get("text", "")
                        if not isinstance(text, str) or not 1 <= len(text.strip()) <= 4000:
                            raise ValueError("Invalid caller text")
                        await interrupt()
                        outcome = turns.admit(text, new_utterance=True)
                        logger.info(
                            "voice turn admitted source=user_message outcome=%s queued=%d "
                            "session=%s",
                            outcome,
                            len(turns),
                            session_id,
                        )

            async def receive_stt():
                nonlocal speech_active
                segments: list[str] = []
                interim_barge_in = False
                new_utterance = False

                def decide(text: str, *, final: bool, end: bool):
                    now = time.monotonic()
                    active, ended_at = playback_state(now)
                    return speech_policy.observe(
                        text,
                        final=final,
                        end_of_utterance=end,
                        playback_active=active,
                        playback_ended_at=ended_at,
                        assistant_text=assistant_echo_text,
                        now=now,
                    )

                async def handle_final(text: str, source: str, *, end: bool) -> None:
                    nonlocal interim_barge_in
                    if turns.is_duplicate(text, new_utterance=new_utterance):
                        return
                    decision = decide(text, final=True, end=end)
                    if decision.enqueue:
                        outcome = turns.admit(text, new_utterance=new_utterance)
                        if outcome in {DUPLICATE, EMPTY}:
                            return
                        logger.info(
                            "voice turn admitted source=%s outcome=%s queued=%d session=%s",
                            source,
                            outcome,
                            len(turns),
                            session_id,
                        )
                    # A real follow-up can arrive before the LLM or TTS produces audio.
                    turn_running = turn_task is not None and not turn_task.done()
                    if not interim_barge_in and (
                        decision.interrupt
                        or (decision.enqueue and (turn_running or pending_flushes or unflushed_tts))
                    ):
                        interim_barge_in = await interrupt()

                async for raw in stt:
                    event = json.loads(raw)
                    kind = event.get("type")
                    if flux_stt:
                        if kind in {"Error", "FatalError"}:
                            raise RuntimeError("Speech recognition failed")
                        if kind == "TurnInfo":
                            text = event.get("transcript")
                            text = text.strip() if isinstance(text, str) else ""
                            if len(text) > 4000:
                                raise ValueError("Caller utterance too large")
                            turn_event = event.get("event")
                            if turn_event == "StartOfTurn":
                                new_utterance = True
                                if text:
                                    decision = decide(text, final=False, end=False)
                                    if decision.interrupt and not interim_barge_in:
                                        interim_barge_in = await interrupt()
                            elif turn_event == "EndOfTurn":
                                if text:
                                    await handle_final(text, "flux", end=True)
                                interim_barge_in = False
                                new_utterance = False
                                speech_policy.reset()
                        continue
                    if kind == "SpeechStarted":
                        speech_active = True
                        new_utterance = True
                    elif kind == "Results":
                        alternatives = event.get("channel", {}).get("alternatives", [])
                        text = alternatives[0].get("transcript") if alternatives else None
                        text = text.strip() if isinstance(text, str) else ""
                        if not event.get("is_final"):
                            if text and (speech_active or is_stop_request(text)):
                                decision = decide(text, final=False, end=False)
                                if decision.interrupt and not interim_barge_in:
                                    interim_barge_in = await interrupt()
                            continue
                        if text:
                            segments.append(text)
                        if sum(map(len, segments)) > 4000:
                            raise ValueError("Caller utterance too large")
                        end = bool(
                            event.get("speech_final") or event.get("from_finalize")
                        )
                        utterance = " ".join(segments)
                        if utterance:
                            await handle_final(utterance, "nova_final", end=end)
                        if end:
                            segments.clear()
                            speech_active = False
                            interim_barge_in = False
                            new_utterance = False
                            speech_policy.reset()
                    elif kind == "UtteranceEnd":
                        utterance = " ".join(segments)
                        if utterance:
                            await handle_final(utterance, "nova_utterance_end", end=True)
                            segments.clear()
                        speech_active = False
                        interim_barge_in = False
                        new_utterance = False
                        speech_policy.reset()
                    elif kind == "Error":
                        raise RuntimeError("Speech recognition failed")
                raise RuntimeError("Speech recognition disconnected")

            async def receive_tts():
                nonlocal suppress_audio, speaking, pending_flushes, unflushed_tts
                nonlocal estimated_playback_end, playback_audio_seconds
                partial_sample = b""
                async for raw in tts:
                    if isinstance(raw, bytes):
                        if not suppress_audio and not terminal_playback_stopped:
                            # WebSocket messages can split a little-endian PCM16 sample.
                            raw = partial_sample + raw
                            aligned = len(raw) & ~1
                            raw, partial_sample = raw[:aligned], raw[aligned:]
                            if not raw:
                                continue
                            if not speaking:
                                speaking = True
                                playback_id = playback.begin()
                                estimated_playback_end = time.monotonic()
                                playback_audio_seconds = 0.0
                                if turn_started_at is not None:
                                    logger.info(
                                        "voice tts first audio ms=%.0f session=%s turn_playback=%s",
                                        (time.monotonic() - turn_started_at) * 1000,
                                        session_id,
                                        playback_id,
                                    )
                                started_event: dict = {
                                    "type": "audio.started",
                                    "sample_rate": output_rate,
                                    "generation": reply_generation,
                                    "playback_id": playback_id,
                                }
                                if current_turn_id is not None:
                                    started_event["turn_id"] = current_turn_id
                                await emit(started_event)
                            for offset in range(0, len(raw), 32_000):
                                await send_audio(raw[offset : offset + 32_000])
                        continue
                    event = json.loads(raw)
                    kind = event.get("type")
                    if (
                        kind == "SpeechStarted"
                        and not speaking
                        and not suppress_audio
                        and not terminal_playback_stopped
                    ):
                        speaking = True
                        playback_id = playback.begin()
                        estimated_playback_end = time.monotonic()
                        playback_audio_seconds = 0.0
                        started_event: dict = {
                            "type": "audio.started",
                            "sample_rate": output_rate,
                            "generation": reply_generation,
                            "playback_id": playback_id,
                        }
                        if current_turn_id is not None:
                            started_event["turn_id"] = current_turn_id
                        await emit(started_event)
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
                        await announce_audio_completed()
                        interrupt_done.set()
                    elif kind == "Error":
                        raise RuntimeError("Speech synthesis failed")
                    elif kind == "Warning" and aura and "flush" in raw.lower():
                        raise RuntimeError("Speech synthesis flush rejected")
                raise RuntimeError("Speech synthesis disconnected")

            async def run_turn(text):
                nonlocal turn_started_at, turn_counter, current_turn_id
                nonlocal assistant_echo_text, estimated_playback_end, playback_completed_at
                nonlocal playback_audio_seconds
                nonlocal interrupted_reply
                await asyncio.wait_for(interrupt_done.wait(), timeout=5)
                note = None
                if interrupted_reply is not None:
                    clipped = interrupted_reply
                    report = None
                    if clipped.playback_id is not None:
                        report = playback.report(clipped.playback_id)
                        if report is None and expects_playback_ack:
                            try:
                                await asyncio.wait_for(
                                    interruption_ack.wait(), _INTERRUPTION_ACK_TIMEOUT_SECONDS
                                )
                            except TimeoutError:
                                pass
                            report = playback.report(clipped.playback_id)
                    heard_ms = clipped.estimated_ms
                    if report is not None:
                        heard_ms = (
                            report.position_ms
                            if report.position_ms is not None
                            else report.played_ms
                        )
                    note = delivery_note(
                        clipped.text,
                        played_ms=min(heard_ms, clipped.total_ms),
                        total_ms=clipped.total_ms,
                        uncertain=report is None or (
                            report.status != FINISHED and report.position_ms is None
                        ),
                        synthesis_complete=clipped.synthesis_complete,
                    )
                    interrupted_reply = None
                turn_counter += 1
                turn_id = f"t{turn_counter}"
                current_turn_id = turn_id
                assistant_echo_text = ""
                assistant_spoken_parts.clear()
                estimated_playback_end = None
                playback_completed_at = None
                playback_audio_seconds = 0.0
                started_at = time.monotonic()
                turn_started_at = started_at
                first_delta_at: float | None = None
                spoken_reply = StreamingSpeechText()

                async def speak(piece: str) -> None:
                    nonlocal unflushed_tts, assistant_echo_text
                    spoken_piece = piece.strip()
                    if spoken_piece and not suppress_audio and not terminal_playback_stopped:
                        await check_provider_access()
                        assistant_spoken_parts.append(spoken_piece)
                        assistant_echo_text = f"{assistant_echo_text} {spoken_piece}"[-2000:]
                        unflushed_tts = True
                        await send_provider(tts, json.dumps({"type": "Speak", "text": piece}))

                await emit(
                    {"type": "transcript.user", "text": text, "final": True, "turn_id": turn_id}
                )
                await emit({"type": "assistant.started", "turn_id": turn_id})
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
                    async for event in events:
                        if event["type"] in {"assistant.delta", "assistant.completed"}:
                            event = {**event, "turn_id": turn_id}
                        if event["type"] == "assistant.delta" and not suppress_audio:
                            piece = str(event.get("text", ""))
                            if first_delta_at is None:
                                first_delta_at = time.monotonic()
                                logger.info(
                                    "voice turn first delta ms=%.0f session=%s turn=%s",
                                    (first_delta_at - started_at) * 1000,
                                    session_id,
                                    turn_id,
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
                            logger.info(
                                "voice turn llm complete ms=%.0f session=%s turn=%s",
                                (time.monotonic() - started_at) * 1000,
                                session_id,
                                turn_id,
                            )
                            await flush_tts(terminal=terminal)
                        elif event["type"] == "error":
                            await interrupt()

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
                        text = await pending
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
                        logger.info(
                            "voice turn start queue_age_ms=%.0f queued=%d session=%s",
                            turns.last_wait_seconds * 1000,
                            len(turns),
                            session_id,
                        )
                        turn_task = asyncio.create_task(run_turn(text))

            async def keepalive():
                while True:
                    await asyncio.sleep(5)
                    await send_provider(stt, json.dumps({"type": "KeepAlive"}))

            async def finish_terminal_reply():
                nonlocal close_reason
                await terminal_flush_sent.wait()
                try:
                    await asyncio.wait_for(audio_drained.wait(), timeout=10)
                except TimeoutError:
                    pass
                if expects_playback_ack:
                    await playback.wait_terminal(_PLAYBACK_ACK_TIMEOUT_SECONDS)
                close_reason = "ended"

            greeting = next((m["text"] for m in payload["transcript"] if m["role"] == "agent"), "")
            greeting = speech_text(greeting).strip()
            if greeting and payload["turn_count"] == 0:
                current_turn_id = "greeting"
                assistant_spoken_parts.append(greeting)
                assistant_echo_text = greeting[-2000:]
                unflushed_tts = True
                await send_provider(tts, json.dumps({"type": "Speak", "text": greeting}))
                await flush_tts()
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
    except Exception:
        close_reason = "error"
        logger.exception(
            "Deepgram speech connection failed session=%s workspace=%s voice=%s",
            session_id,
            workspace_id,
            locals().get("voice", ""),
        )
        try:
            await emit(
                {"type": "error", "detail": "Voice connection failed; check the assigned providers"}
            )
        except Exception:
            pass
    finally:
        with CancelScope(shield=True):
            for task in tasks:
                task.cancel()
            if turn_task and not turn_task.cancelling():
                turn_task.cancel()
            guard_stats = getattr(guard, "stats", None)
            if callable(guard_stats):
                logger.info("voice guard stats %s session=%s", guard_stats(), session_id)
            await asyncio.gather(
                *tasks, *([turn_task] if turn_task else []), return_exceptions=True
            )
    return VoiceClose(reason=close_reason, outcome=end_outcome)
