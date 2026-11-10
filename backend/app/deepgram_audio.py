"""BYOK Nova-3 / Flux browser PCM transport; no credentials leave the server."""

import asyncio
import json
import time
from urllib.parse import urlencode

from fastapi import WebSocket
from websockets.asyncio.client import connect

from app.core.db import TenantSession
from app.execution_config import execution_config
from app.provider_connections import runtime_connection
from app.provider_network import public_address
from app.runtime import end_session, resolve_agent, resolve_runtime, session_payload
from app.runtime_stream import turn_events
from app.security import decrypt_secret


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


def finish_audio(engine, session_id, workspace_id):
    with TenantSession(engine, workspace_id=workspace_id) as session:
        runtime = resolve_runtime(session, session_id)
        end_session(session, runtime)


def load_payload(engine, session_id, workspace_id):
    with TenantSession(engine, workspace_id=workspace_id) as session:
        runtime = resolve_runtime(session, session_id)
        return session_payload(
            session, runtime, resolve_agent(session, runtime.agent_id)
        ).model_dump(
            mode="json",
        )


async def stream_deepgram(
    websocket: WebSocket,
    session_id: str,
    workspace_id: str,
    config: dict,
) -> None:
    engine = websocket.app.state.engine
    lock = asyncio.Lock()
    turns: asyncio.Queue[str] = asyncio.Queue(maxsize=2)
    turn_task: asyncio.Task | None = None
    tasks: list[asyncio.Task] = []
    suppress_audio = False
    speaking = False
    interrupt_done = asyncio.Event()
    interrupt_done.set()

    async def emit(event):
        async with lock:
            await asyncio.wait_for(websocket.send_json(event), timeout=5)

    headers = {"Authorization": f"Token {config['key']}"}
    stt_url = "wss://api.deepgram.com/v1/listen?" + urlencode(
        {
            "model": "nova-3",
            "language": "multi",
            "encoding": "linear16",
            "sample_rate": 16000,
            "channels": 1,
            "interim_results": "true",
            "endpointing": 300,
            "vad_events": "true",
            "utterance_end_ms": 1000,
        }
    )
    tts_url = "wss://api.deepgram.com/v2/speak?" + urlencode(
        {
            "model": config["voice"],
            "encoding": "linear16",
            "sample_rate": 16000,
        }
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
            await emit(
                {
                    "type": "audio.ready",
                    "protocol": "oneone.runtime.v1",
                    "session": payload,
                    "format": "pcm16",
                    "sample_rate": 16000,
                    "channels": 1,
                    "stt_provider": "deepgram-nova-3",
                    "tts_provider": "deepgram-flux",
                }
            )

            async def interrupt():
                nonlocal suppress_audio, speaking
                if speaking or (turn_task and not turn_task.done()):
                    interrupt_done.clear()
                    suppress_audio = True
                    speaking = False
                    await emit({"type": "audio.interrupted"})
                    await tts.send(json.dumps({"type": "Interrupt"}))
                    if turn_task and not turn_task.done():
                        turn_task.cancel()

            async def receive_browser():
                started = time.monotonic()
                audio_bytes = 0
                while True:
                    message = await asyncio.wait_for(websocket.receive(), timeout=120)
                    if message["type"] == "websocket.disconnect":
                        return
                    if message.get("bytes") is not None:
                        audio = message["bytes"]
                        if not audio or len(audio) % 2 or len(audio) > 32_000:
                            raise ValueError("Invalid PCM frame")
                        audio_bytes += len(audio)
                        if audio_bytes > 32_000 * (time.monotonic() - started + 1):
                            raise ValueError("Audio frames exceed real-time input rate")
                        await stt.send(audio)
                        continue
                    raw = message.get("text") or ""
                    if len(raw) > 16_000:
                        raise ValueError("Control frame too large")
                    command = json.loads(raw)
                    if not isinstance(command, dict):
                        raise ValueError("Control frame must be an object")
                    kind = command.get("type")
                    if kind == "end":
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
                            turns.put_nowait(" ".join(segments))
                            segments.clear()
                    elif kind == "UtteranceEnd" and segments:
                        turns.put_nowait(" ".join(segments))
                        segments.clear()
                    elif kind == "Error":
                        raise RuntimeError("Speech recognition failed")

            async def receive_tts():
                nonlocal suppress_audio, speaking
                async for raw in tts:
                    if isinstance(raw, bytes):
                        if not suppress_audio:
                            async with lock:
                                await asyncio.wait_for(websocket.send_bytes(raw), timeout=5)
                        continue
                    event = json.loads(raw)
                    kind = event.get("type")
                    if kind == "SpeechStarted":
                        speaking = True
                        if not suppress_audio:
                            await emit({"type": "audio.started", "sample_rate": 16000})
                    elif kind in {"SpeechMetadata", "SpeechInterrupted"}:
                        speaking = False
                        if kind == "SpeechInterrupted":
                            suppress_audio = False
                            interrupt_done.set()
                        await emit({"type": "audio.completed"})
                    elif kind == "Error":
                        raise RuntimeError("Speech synthesis failed")
                    elif kind == "Warning" and suppress_audio:
                        # Interrupt can be a no-op if synthesis hadn't produced audio yet.
                        if event.get("code") == "NO_AUDIO_GENERATED":
                            suppress_audio = False
                            interrupt_done.set()

            async def run_turn(text):
                nonlocal suppress_audio
                await asyncio.wait_for(interrupt_done.wait(), timeout=5)
                await emit({"type": "transcript.user", "text": text, "final": True})
                await emit({"type": "assistant.started"})
                async for event in turn_events(engine, session_id, workspace_id, text):
                    await emit(event)
                    if event["type"] == "assistant.delta" and not suppress_audio:
                        await tts.send(json.dumps({"type": "Speak", "text": event["text"]}))
                    elif event["type"] == "assistant.completed":
                        await tts.send(json.dumps({"type": "Flush"}))
                    elif event["type"] == "error":
                        await tts.send(json.dumps({"type": "Interrupt"}))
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

            greeting = next((m["text"] for m in payload["transcript"] if m["role"] == "agent"), "")
            if greeting and payload["turn_count"] == 0:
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
                )
            ]
            # The browser preview is bounded to the planned default 15 minutes.
            done, _ = await asyncio.wait(tasks, timeout=900, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
    except Exception:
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
        try:
            await asyncio.to_thread(finish_audio, engine, session_id, workspace_id)
        finally:
            try:
                await websocket.close()
            except RuntimeError:
                pass
