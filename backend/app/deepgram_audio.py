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
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlencode

from fastapi import WebSocket
from websockets.asyncio.client import connect

from app.core.config import get_settings
from app.core.db import TenantSession
from app.execution_config import execution_config
from app.provider_connections import runtime_connection
from app.provider_network import public_address
from app.runtime import end_session, resolve_agent, resolve_runtime, session_payload
from app.runtime_stream import TurnCancelled, turn_events
from app.security import decrypt_secret
from app.silero_vad import build_silero_gate

logger = logging.getLogger("oneone.deepgram")
_SENTENCE = re.compile(r"[.!?](?:\s|$)")


def _flush_due(text: str) -> bool:
    """Flush TTS at a sentence boundary (or a bounded chunk) for low latency."""

    return len(text) >= 160 or bool(_SENTENCE.search(text))


class VoiceIO(Protocol):
    async def send_json(self, event: dict) -> None: ...

    async def send_bytes(self, data: bytes) -> None: ...

    async def receive(self) -> dict: ...


@dataclass(frozen=True)
class VoiceClose:
    reason: str
    outcome: str | None = None


class BrowserVoiceIO:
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


def speech_config(engine, session_id: str, workspace_id: str) -> dict | None:
    with TenantSession(engine, workspace_id=workspace_id) as session:
        runtime = resolve_runtime(session, session_id)
        with execution_config(runtime.execution_snapshot):
            if runtime_connection(session, runtime.agent_id, "llm") is None:
                raise ValueError("Assign an LLM connection before starting a voice preview")
            record = runtime_connection(session, runtime.agent_id, "speech")
        if record is None:
            return None
        agent = resolve_agent(session, runtime.agent_id)
        return {
            "key": decrypt_secret(record.credentials_encrypted),
            "voice": record.voice,
            "agent_voice": agent.voice_id if agent is not None else "",
        }


def speech_connection_available(engine, session_id: str, workspace_id: str) -> bool:
    """Check the pinned speech reference without decrypting it in the gateway."""
    with TenantSession(engine, workspace_id=workspace_id) as session:
        runtime = resolve_runtime(session, session_id)
        with execution_config(runtime.execution_snapshot):
            return (
                runtime_connection(session, runtime.agent_id, "llm") is not None
                and runtime_connection(session, runtime.agent_id, "speech") is not None
            )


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
    turns: asyncio.Queue[str] = asyncio.Queue(maxsize=2)
    turn_task: asyncio.Task | None = None
    tasks: list[asyncio.Task] = []
    suppress_audio = False
    speaking = False
    pending_flushes = 0
    reply_done = False
    turn_started_at: float | None = None
    interrupt_done = asyncio.Event()
    interrupt_done.set()
    close_reason = "disconnected"
    end_outcome: str | None = None
    terminal_reply = asyncio.Event()
    audio_drained = asyncio.Event()
    run_events = turn_runner or turn_events
    settings = get_settings()
    gate = await asyncio.to_thread(build_silero_gate)
    if gate is not None:
        endpointing_ms = settings.deepgram_endpointing_ms
        utterance_end_ms = settings.deepgram_utterance_end_ms
    else:
        endpointing_ms = settings.deepgram_fallback_endpointing_ms
        utterance_end_ms = settings.deepgram_fallback_utterance_end_ms
    receive_timeout = (
        idle_timeout_seconds
        if idle_timeout_seconds is not None
        else settings.voice_worker_idle_timeout_seconds
    )

    def check_guard():
        if guard is not None:
            guard()

    async def emit(event):
        await asyncio.to_thread(check_guard)
        async with lock:
            await asyncio.wait_for(io.send_json(event), timeout=5)

    async def send_audio(data: bytes):
        await asyncio.to_thread(check_guard)
        async with lock:
            await asyncio.wait_for(io.send_bytes(data), timeout=5)

    headers = {"Authorization": f"Token {config['key']}"}
    stt_url = "wss://api.deepgram.com/v1/listen?" + urlencode(
        {
            "model": "nova-3",
            "language": "multi",
            "encoding": "linear16",
            "sample_rate": 16000,
            "channels": 1,
            "interim_results": "true",
            "endpointing": endpointing_ms,
            "vad_events": "true",
            "utterance_end_ms": utterance_end_ms,
        }
    )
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
    tts_url = (
        ("wss://api.deepgram.com/v1/speak?" if aura else "wss://api.deepgram.com/v2/speak?")
        + urlencode(
            {
                "model": voice,
                "encoding": "linear16",
                "sample_rate": 16000,
            }
        )
    )
    try:
        address = await asyncio.to_thread(public_address, "api.deepgram.com")
        async with (
            connect(
                stt_url,
                additional_headers=headers,
                open_timeout=10,
                max_size=128_000,
                max_queue=8,
                proxy=None,
                host=address,
            ) as stt,
            connect(
                tts_url,
                additional_headers=headers,
                open_timeout=10,
                max_size=128_000,
                max_queue=8,
                proxy=None,
                host=address,
            ) as tts,
        ):
            payload = await asyncio.to_thread(load_payload, engine, session_id, workspace_id)
            ready_event = {
                "type": "audio.ready",
                "protocol": "oneone.runtime.v1",
                "session": payload,
                "format": "pcm16",
                "sample_rate": 16000,
                "channels": 1,
                "stt_provider": "deepgram-nova-3",
                "tts_provider": "deepgram-aura-2" if aura else "deepgram-flux",
            }
            if worker_id is not None:
                ready_event["worker_id"] = worker_id
                ready_event["worker_pid"] = os.getpid()
            await emit(ready_event)

            async def interrupt():
                nonlocal suppress_audio, speaking
                if speaking or (turn_task and not turn_task.done()):
                    interrupt_done.clear()
                    suppress_audio = True
                    speaking = False
                    await emit({"type": "audio.interrupted"})
                    await tts.send(json.dumps(interrupt_message))
                    if turn_task and not turn_task.done():
                        turn_task.cancel()

            async def receive_browser():
                nonlocal close_reason, end_outcome
                started = time.monotonic()
                audio_bytes = 0
                while True:
                    message = await asyncio.wait_for(
                        io.receive(), timeout=receive_timeout
                    )
                    if message["type"] == "websocket.disconnect":
                        close_reason = "disconnected"
                        return
                    if message.get("bytes") is not None:
                        audio = message["bytes"]
                        if not audio or len(audio) % 2 or len(audio) > 32_000:
                            raise ValueError("Invalid PCM frame")
                        audio_bytes += len(audio)
                        if audio_bytes > 32_000 * (time.monotonic() - started + 2):
                            raise ValueError("Audio frames exceed real-time input rate")
                        await asyncio.to_thread(check_guard)
                        await stt.send(audio)
                        if gate is not None:
                            transition = await asyncio.to_thread(gate.push, audio)
                            if transition == "end":
                                # Local Silero end-of-speech: force the final
                                # transcript now instead of waiting for
                                # Deepgram's slower fallback endpointing.
                                await stt.send(json.dumps({"type": "Finalize"}))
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
                        await interrupt()
                    elif kind == "user_message":
                        text = command.get("text", "")
                        if not isinstance(text, str) or not 1 <= len(text.strip()) <= 4000:
                            raise ValueError("Invalid caller text")
                        await interrupt()
                        if turns.full():
                            raise ValueError("Voice turn queue is full")
                        turns.put_nowait(text.strip())

            async def receive_stt():
                segments: list[str] = []
                async for raw in stt:
                    event = json.loads(raw)
                    kind = event.get("type")
                    if kind == "SpeechStarted":
                        await interrupt()
                    elif kind == "Results":
                        alternatives = event.get("channel", {}).get("alternatives", [])
                        text = alternatives[0].get("transcript", "") if alternatives else ""
                        if event.get("is_final") and text:
                            segments.append(text)
                        if sum(map(len, segments)) > 4000:
                            raise ValueError("Caller utterance too large")
                        if event.get("speech_final") and segments:
                            if turns.full():
                                raise ValueError("Voice turn queue is full")
                            turns.put_nowait(" ".join(segments))
                            segments.clear()
                    elif kind == "UtteranceEnd" and segments:
                        if turns.full():
                            raise ValueError("Voice turn queue is full")
                        turns.put_nowait(" ".join(segments))
                        segments.clear()
                    elif kind == "Error":
                        raise RuntimeError("Speech recognition failed")

            async def receive_tts():
                nonlocal suppress_audio, speaking, pending_flushes, reply_done
                async for raw in tts:
                    if isinstance(raw, bytes):
                        if not suppress_audio:
                            if not speaking:
                                speaking = True
                                if turn_started_at is not None:
                                    logger.info(
                                        "voice tts first audio ms=%.0f session=%s",
                                        (time.monotonic() - turn_started_at) * 1000,
                                        session_id,
                                    )
                                await emit({"type": "audio.started", "sample_rate": 16000})
                            await send_audio(raw)
                        continue
                    event = json.loads(raw)
                    kind = event.get("type")
                    if kind == "SpeechStarted":
                        speaking = True
                        if not suppress_audio:
                            await emit({"type": "audio.started", "sample_rate": 16000})
                    elif kind == "Metadata":
                        # Aura sends connection metadata (request id); it is not
                        # an audio boundary.
                        continue
                    elif kind in {"SpeechMetadata", "Flushed"}:
                        # Intermediate sentence flushes keep the reply streaming;
                        # only the final flush after the LLM completes marks the
                        # reply as finished for the UI.
                        pending_flushes = max(0, pending_flushes - 1)
                        if reply_done and pending_flushes == 0:
                            speaking = False
                            reply_done = False
                            await emit({"type": "audio.completed"})
                            if terminal_reply.is_set():
                                audio_drained.set()
                    elif kind in {"SpeechInterrupted", "Cleared"}:
                        suppress_audio = False
                        interrupt_done.set()
                        speaking = False
                        pending_flushes = 0
                        reply_done = False
                        await emit({"type": "audio.completed"})
                    elif kind == "Error":
                        raise RuntimeError("Speech synthesis failed")
                    elif kind == "Warning" and suppress_audio:
                        # Interrupt can be a no-op if synthesis hadn't produced audio yet.
                        if event.get("code") == "NO_AUDIO_GENERATED":
                            suppress_audio = False
                            interrupt_done.set()

            async def run_turn(text):
                nonlocal suppress_audio, pending_flushes, reply_done, turn_started_at
                await asyncio.wait_for(interrupt_done.wait(), timeout=5)
                started_at = time.monotonic()
                turn_started_at = started_at
                first_delta_at: float | None = None
                await emit({"type": "transcript.user", "text": text, "final": True})
                await emit({"type": "assistant.started"})
                buffer = ""
                async for event in run_events(
                    engine,
                    session_id,
                    workspace_id,
                    text,
                    guard=guard,
                ):
                    await emit(event)
                    if event["type"] == "assistant.delta" and not suppress_audio:
                        await asyncio.to_thread(check_guard)
                        piece = str(event.get("text", ""))
                        if first_delta_at is None:
                            first_delta_at = time.monotonic()
                            logger.info(
                                "voice turn first delta ms=%.0f session=%s",
                                (first_delta_at - started_at) * 1000,
                                session_id,
                            )
                        buffer += piece
                        await tts.send(
                            json.dumps({"type": "Speak", "text": piece})
                        )
                        if _flush_due(buffer):
                            pending_flushes += 1
                            await tts.send(json.dumps({"type": "Flush"}))
                            buffer = ""
                    elif event["type"] == "assistant.completed":
                        reply_done = True
                        if event.get("session_status") == "ended":
                            terminal_reply.set()
                        # Always send a final flush so the UI gets a definite
                        # completion even if a sentence boundary just flushed.
                        pending_flushes += 1
                        await tts.send(json.dumps({"type": "Flush"}))
                        buffer = ""
                        logger.info(
                            "voice turn llm complete ms=%.0f session=%s",
                            (time.monotonic() - started_at) * 1000,
                            session_id,
                        )
                    elif event["type"] == "error":
                        await tts.send(json.dumps(interrupt_message))
                        await emit({"type": "audio.interrupted"})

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
                            results = await asyncio.gather(turn_task, return_exceptions=True)
                            if isinstance(results[0], Exception):
                                raise results[0]
                    finally:
                        if not pending.done():
                            pending.cancel()
                    turn_task = asyncio.create_task(run_turn(text))

            async def keepalive():
                while True:
                    await asyncio.sleep(5)
                    await stt.send(json.dumps({"type": "KeepAlive"}))

            async def finish_terminal_reply():
                nonlocal close_reason
                await terminal_reply.wait()
                try:
                    await asyncio.wait_for(audio_drained.wait(), timeout=10)
                except TimeoutError:
                    pass
                close_reason = "ended"

            greeting = next((m["text"] for m in payload["transcript"] if m["role"] == "agent"), "")
            if greeting and payload["turn_count"] == 0:
                pending_flushes += 1
                reply_done = True
                await tts.send(json.dumps({"type": "Speak", "text": greeting}))
                await tts.send(json.dumps({"type": "Flush"}))
            tasks = [
                asyncio.create_task(f())
                for f in (
                    receive_browser,
                    receive_stt,
                    receive_tts,
                    dispatch,
                    keepalive,
                    finish_terminal_reply,
                )
            ]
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
        for task in tasks:
            task.cancel()
        if turn_task:
            turn_task.cancel()
        await asyncio.gather(*tasks, *([turn_task] if turn_task else []), return_exceptions=True)
    return VoiceClose(reason=close_reason, outcome=end_outcome)
