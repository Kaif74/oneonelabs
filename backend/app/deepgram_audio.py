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
from contextlib import AsyncExitStack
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

logger = logging.getLogger("oneone.voice")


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
        return {"key": decrypt_secret(record.credentials_encrypted), "voice": record.voice}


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
    interrupt_done = asyncio.Event()
    interrupt_done.set()
    close_reason = "disconnected"
    end_outcome: str | None = None
    played_audio = 0
    skipped_audio = 0
    terminal_reply = asyncio.Event()
    audio_drained = asyncio.Event()
    run_events = turn_runner or turn_events
    # The caller starts streaming as soon as the socket opens, before the
    # provider handshake below completes. Measure the real-time audio budget
    # from here so the queued handshake backlog is not mistaken for a burst.
    transport_started = time.monotonic()
    receive_timeout = (
        idle_timeout_seconds
        if idle_timeout_seconds is not None
        else get_settings().voice_worker_idle_timeout_seconds
    )

    async def send_provider(socket, message):
        async with asyncio.timeout(5):
            await socket.send(message)

    async def check_provider_access():
        if guard is not None:
            await asyncio.to_thread(guard)

    # InternalVoiceIO fences each outgoing frame at the actual worker send.
    async def emit(event):
        async with lock:
            await asyncio.wait_for(io.send_json(event), timeout=5)

    async def send_audio(data: bytes):
        async with lock:
            if not suppress_audio:
                await asyncio.wait_for(io.send_bytes(data), timeout=5)

    headers = {"Authorization": f"Token {config['key']}"}
    voice = config["voice"]
    # Deepgram serves its low-latency Flux voices on /v2/speak and its natural
    # Aura voices on /v1/speak. The two endpoints also use different control
    # and event vocabulary.
    aura_tts = voice.startswith("aura")
    barge_in_message = {"type": "Clear"} if aura_tts else {"type": "Interrupt"}
    stt_url = "wss://api.deepgram.com/v1/listen?" + urlencode(
        {
            "model": "nova-3",
            "language": "multi",
            "encoding": "linear16",
            "sample_rate": 16000,
            "channels": 1,
            "interim_results": "true",
            "endpointing": get_settings().voice_endpointing_ms,
            "vad_events": "true",
            "utterance_end_ms": 1000,
        }
    )
    tts_url = f"wss://api.deepgram.com/{'v1' if aura_tts else 'v2'}/speak?" + urlencode(
        {
            "model": voice,
            "encoding": "linear16",
            "sample_rate": 16000,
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
                "stt_provider": "deepgram-nova-3",
                "tts_provider": "deepgram-aura" if aura_tts else "deepgram-flux",
            }
            if worker_id is not None:
                ready_event["worker_id"] = worker_id
                ready_event["worker_pid"] = os.getpid()
            await emit(ready_event)

            async def interrupt():
                nonlocal suppress_audio, speaking
                if interrupt_done.is_set() and (speaking or (turn_task and not turn_task.done())):
                    logger.info(
                        "voice %s barge-in: speaking=%s turn_running=%s",
                        session_id,
                        speaking,
                        bool(turn_task and not turn_task.done()),
                    )
                    interrupt_done.clear()
                    suppress_audio = True
                    speaking = False
                    if turn_task and not turn_task.done():
                        turn_task.cancel()
                    await emit({"type": "audio.interrupted"})
                    await send_provider(tts, json.dumps(barge_in_message))
                    if aura_tts:
                        # Aura confirms the clear with ``Cleared`` but does not
                        # stream ``SpeechInterrupted``; allow the next turn to
                        # speak immediately.
                        suppress_audio = False
                        interrupt_done.set()

            async def receive_browser():
                nonlocal close_reason, end_outcome
                audio_bytes = 0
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
                        if audio_bytes > 32_000 * (time.monotonic() - transport_started + 1):
                            raise ValueError("Audio frames exceed real-time input rate")
                        await check_provider_access()
                        await send_provider(stt, audio)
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
                    if kind == "Results":
                        alternatives = event.get("channel", {}).get("alternatives", [])
                        text = alternatives[0].get("transcript", "") if alternatives else ""
                        if event.get("is_final") and text:
                            # Barge in only on transcribed caller speech. Raw
                            # voice activity (``SpeechStarted``) also fires for
                            # the agent's own audio leaking into the microphone,
                            # which would cut every reply off after its first word.
                            await interrupt()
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
                raise RuntimeError("Speech recognition disconnected")

            async def receive_tts():
                nonlocal suppress_audio, speaking, played_audio, skipped_audio
                async for raw in tts:
                    if isinstance(raw, bytes):
                        if not suppress_audio:
                            if not speaking:
                                # Aura has no ``SpeechStarted`` event, so the
                                # first audio frame opens playback.
                                speaking = True
                                await emit({"type": "audio.started", "sample_rate": 16000})
                            played_audio += len(raw)
                            for offset in range(0, len(raw), 32_000):
                                await send_audio(raw[offset : offset + 32_000])
                        else:
                            skipped_audio += len(raw)
                        continue
                    event = json.loads(raw)
                    kind = event.get("type")
                    if kind == "SpeechStarted":
                        speaking = True
                        if not suppress_audio:
                            await emit({"type": "audio.started", "sample_rate": 16000})
                    elif kind in {"SpeechMetadata", "SpeechInterrupted"} or kind in {
                        "Flushed",
                        "Cleared",
                    }:
                        speaking = False
                        if kind in {"SpeechInterrupted", "Cleared"}:
                            suppress_audio = False
                            interrupt_done.set()
                        await emit({"type": "audio.completed"})
                        if terminal_reply.is_set():
                            audio_drained.set()
                    elif kind == "Error":
                        raise RuntimeError("Speech synthesis failed")
                    elif kind == "Warning" and suppress_audio:
                        # Interrupt can be a no-op if synthesis hadn't produced audio yet.
                        if event.get("code") == "NO_AUDIO_GENERATED":
                            suppress_audio = False
                            interrupt_done.set()
                raise RuntimeError("Speech synthesis disconnected")

            async def run_turn(text):
                nonlocal suppress_audio
                await asyncio.wait_for(interrupt_done.wait(), timeout=5)
                await emit({"type": "transcript.user", "text": text, "final": True})
                await emit({"type": "assistant.started"})
                async for event in run_events(
                    engine,
                    session_id,
                    workspace_id,
                    text,
                    guard=guard,
                ):
                    if event["type"] == "assistant.delta" and not suppress_audio:
                        await check_provider_access()
                        await send_provider(
                            tts, json.dumps({"type": "Speak", "text": event["text"]})
                        )
                    await emit(event)
                    if event["type"] == "assistant.completed":
                        if event.get("session_status") == "ended":
                            terminal_reply.set()
                        await send_provider(tts, json.dumps({"type": "Flush"}))
                    elif event["type"] == "error":
                        await send_provider(tts, json.dumps({"type": "Interrupt"}))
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
                    await send_provider(stt, json.dumps({"type": "KeepAlive"}))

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
                await send_provider(tts, json.dumps({"type": "Speak", "text": greeting}))
                await send_provider(tts, json.dumps({"type": "Flush"}))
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
    except Exception as exc:
        close_reason = "error"
        logger.exception("Deepgram voice stream failed")
        detail = "Voice connection failed; check the assigned providers"
        if not get_settings().is_production:
            # Development keeps the underlying cause visible in the preview UI.
            detail = f"{detail} ({type(exc).__name__}: {exc})"[:300]
        try:
            await emit({"type": "error", "detail": detail})
        except Exception:
            pass
    finally:
        for task in tasks:
            task.cancel()
        if turn_task:
            turn_task.cancel()
        await asyncio.gather(*tasks, *([turn_task] if turn_task else []), return_exceptions=True)
    logger.info(
        "voice %s closed: reason=%s played=%d bytes suppressed=%d bytes",
        session_id,
        close_reason,
        played_audio,
        skipped_audio,
    )
    return VoiceClose(reason=close_reason, outcome=end_outcome)
