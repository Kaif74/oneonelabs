import asyncio
import importlib.util
import json
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, WebSocket, WebSocketDisconnect, status
from sqlalchemy import func
from sqlalchemy.engine import Engine
from sqlmodel import Session, select
from starlette.concurrency import run_in_threadpool

from app.api.deps import PaginationDep, WorkspaceSessionDep
from app.audio import audio_available, audio_status
from app.core.config import get_settings
from app.core.db import TenantSession
from app.models import Agent, RuntimeSession
from app.runtime import (
    RuntimeProviderError,
    RuntimeSessionError,
    end_session,
    process_message,
    resolve_agent,
    resolve_runtime,
    session_payload,
    start_session,
    stream_chunks,
)
from app.schemas import (
    RuntimeEndRequest,
    RuntimeMessageRequest,
    RuntimeReply,
    RuntimeSessionCreate,
    RuntimeSessionList,
    RuntimeSessionRead,
    RuntimeSessionStatus,
    RuntimeSessionSummary,
    RuntimeStatus,
)

router = APIRouter(tags=["runtime"], prefix="/runtime")


def get_runtime_or_404(session: Session, session_id: str) -> RuntimeSession:
    try:
        return resolve_runtime(session, session_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


def get_agent_or_404(session: Session, agent_id: str) -> Agent:
    try:
        return resolve_agent(session, agent_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


def summary_payload(runtime: RuntimeSession, agent: Agent) -> RuntimeSessionSummary:
    return RuntimeSessionSummary(
        id=runtime.id,
        agent_id=runtime.agent_id,
        agent_name=agent.name,
        conversation_id=runtime.conversation_id,
        channel=runtime.channel,
        status=runtime.status,
        preview=runtime.preview,
        user_name=runtime.user_name,
        user_email=runtime.user_email,
        turn_count=runtime.turn_count,
        created_at=runtime.created_at,
        updated_at=runtime.updated_at,
        ended_at=runtime.ended_at,
    )


@router.get("/status", response_model=RuntimeStatus)
def runtime_status(session: WorkspaceSessionDep) -> RuntimeStatus:
    settings = get_settings()
    total = session.exec(select(func.count()).select_from(RuntimeSession)).one()
    active = session.exec(
        select(func.count()).select_from(RuntimeSession).where(RuntimeSession.status == "active")
    ).one()
    audio = audio_status(settings)
    return RuntimeStatus(
        engine="text",
        llm_provider="openai-compatible" if settings.llm_configured else "none",
        llm_model=settings.llm_model or None,
        llm_configured=settings.llm_configured,
        pipecat_available=importlib.util.find_spec("pipecat") is not None,
        media_transport=(
            "text+audio-websocket" if audio["audio_available"] else "text-websocket"
        ),
        audio_available=bool(audio["audio_available"]),
        audio_transport=audio["audio_transport"],
        stt_provider=str(audio["stt_provider"]),
        tts_provider=str(audio["tts_provider"]),
        active_sessions=active,
        total_sessions=total,
    )


@router.post("/sessions", response_model=RuntimeSessionRead, status_code=status.HTTP_201_CREATED)
def create_session(
    payload: RuntimeSessionCreate, session: WorkspaceSessionDep
) -> RuntimeSessionRead:
    agent = get_agent_or_404(session, payload.agent_id)
    try:
        runtime, _ = start_session(session, agent, payload)
    except RuntimeSessionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return session_payload(session, runtime, agent)


@router.get("/sessions", response_model=RuntimeSessionList)
def list_sessions(
    session: WorkspaceSessionDep,
    pagination: PaginationDep,
    agent_id: Annotated[str | None, Query(max_length=64)] = None,
    session_status: Annotated[RuntimeSessionStatus | None, Query(alias="status")] = None,
) -> RuntimeSessionList:
    limit, offset = pagination
    filters = []
    if agent_id is not None:
        filters.append(RuntimeSession.agent_id == agent_id)
    if session_status is not None:
        filters.append(RuntimeSession.status == session_status)

    total = session.exec(select(func.count()).select_from(RuntimeSession).where(*filters)).one()
    runtimes = session.exec(
        select(RuntimeSession)
        .where(*filters)
        .order_by(RuntimeSession.updated_at.desc())
        .offset(offset)
        .limit(limit)
    ).all()
    agents = {agent.id: agent for agent in session.exec(select(Agent)).all()}
    items = [
        summary_payload(runtime, agents[runtime.agent_id])
        for runtime in runtimes
        if runtime.agent_id in agents
    ]
    return RuntimeSessionList(items=items, total=total, limit=limit, offset=offset)


@router.get("/sessions/{session_id}", response_model=RuntimeSessionRead)
def get_session(session_id: str, session: WorkspaceSessionDep) -> RuntimeSessionRead:
    runtime = get_runtime_or_404(session, session_id)
    agent = get_agent_or_404(session, runtime.agent_id)
    return session_payload(session, runtime, agent)


@router.post("/sessions/{session_id}/messages", response_model=RuntimeReply)
def send_message(
    session_id: str, payload: RuntimeMessageRequest, session: WorkspaceSessionDep
) -> RuntimeReply:
    runtime = get_runtime_or_404(session, session_id)
    agent = get_agent_or_404(session, runtime.agent_id)
    text = payload.text.strip()
    if not text:
        raise HTTPException(status_code=422, detail="Message text cannot be blank")
    try:
        return process_message(session, runtime, agent, text)
    except RuntimeSessionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except RuntimeProviderError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("/sessions/{session_id}/end", response_model=RuntimeSessionRead)
def finish_session(
    session_id: str, payload: RuntimeEndRequest, session: WorkspaceSessionDep
) -> RuntimeSessionRead:
    runtime = get_runtime_or_404(session, session_id)
    agent = get_agent_or_404(session, runtime.agent_id)
    end_session(session, runtime, outcome=payload.outcome)
    return session_payload(session, runtime, agent)


def _load_for_websocket(engine: Engine, session_id: str) -> dict:
    with TenantSession(engine) as session:
        runtime = resolve_runtime(session, session_id)
        session.workspace_id = runtime.workspace_id
        agent = resolve_agent(session, runtime.agent_id)
        return session_payload(session, runtime, agent).model_dump(mode="json")


def _process_for_websocket(engine: Engine, session_id: str, text: str) -> dict:
    with TenantSession(engine) as session:
        runtime = resolve_runtime(session, session_id)
        session.workspace_id = runtime.workspace_id
        agent = resolve_agent(session, runtime.agent_id)
        return process_message(session, runtime, agent, text).model_dump(mode="json")


def _end_for_websocket(engine: Engine, session_id: str, outcome: str | None = None) -> dict:
    with TenantSession(engine) as session:
        runtime = resolve_runtime(session, session_id)
        session.workspace_id = runtime.workspace_id
        agent = resolve_agent(session, runtime.agent_id)
        end_session(session, runtime, outcome=outcome)
        return session_payload(session, runtime, agent).model_dump(mode="json")


@router.websocket("/sessions/{session_id}/stream")
async def stream_session(websocket: WebSocket, session_id: str) -> None:
    engine = websocket.app.state.engine
    await websocket.accept()
    try:
        payload = await run_in_threadpool(_load_for_websocket, engine, session_id)
    except LookupError as exc:
        await websocket.send_json({"type": "error", "detail": str(exc)})
        await websocket.close(code=4404)
        return

    await websocket.send_json(
        {
            "type": "session.ready",
            "protocol": "oneone.runtime.v1",
            "session": payload,
        }
    )

    try:
        while True:
            message = await websocket.receive_json()
            message_type = message.get("type")

            if message_type == "user_message":
                text = str(message.get("text", "")).strip()
                if not text:
                    await websocket.send_json(
                        {"type": "error", "detail": "Message text cannot be blank"}
                    )
                    continue
                if len(text) > 4000:
                    await websocket.send_json(
                        {"type": "error", "detail": "Message exceeds 4000 characters"}
                    )
                    continue

                await websocket.send_json({"type": "assistant.started"})
                try:
                    reply = await run_in_threadpool(
                        _process_for_websocket, engine, session_id, text
                    )
                except RuntimeSessionError as exc:
                    await websocket.send_json({"type": "error", "detail": str(exc)})
                    continue
                except RuntimeProviderError as exc:
                    await websocket.send_json({"type": "error", "detail": str(exc)})
                    continue
                except LookupError as exc:
                    await websocket.send_json({"type": "error", "detail": str(exc)})
                    break

                for chunk in stream_chunks(reply["message"]["text"]):
                    await websocket.send_json({"type": "assistant.delta", "text": chunk})
                    await asyncio.sleep(0.012)

                await websocket.send_json({"type": "assistant.completed", **reply})
                if reply["session_status"] == "ended":
                    ended = await run_in_threadpool(_end_for_websocket, engine, session_id)
                    await websocket.send_json({"type": "session.ended", "session": ended})
                    break

            elif message_type == "end":
                ended = await run_in_threadpool(
                    _end_for_websocket, engine, session_id, message.get("outcome")
                )
                await websocket.send_json({"type": "session.ended", "session": ended})
                break

            elif message_type == "ping":
                await websocket.send_json({"type": "pong"})

            else:
                await websocket.send_json(
                    {
                        "type": "error",
                        "detail": ("Unknown message type. Send 'user_message', 'end', or 'ping'."),
                    }
                )

    except WebSocketDisconnect:
        try:
            await run_in_threadpool(_end_for_websocket, engine, session_id)
        except LookupError:
            pass
    except Exception:
        try:
            await run_in_threadpool(_end_for_websocket, engine, session_id)
        except LookupError:
            pass
        await websocket.close(code=1011)
        raise


@router.websocket("/sessions/{session_id}/audio")
async def stream_audio(websocket: WebSocket, session_id: str) -> None:
    """Bidirectional PCM16 audio for the live preview (Pipecat pipeline).

    Client -> server: raw little-endian PCM16, mono, 16 kHz binary frames, plus
    JSON control messages (``ping``, ``user_message``, ``end``).
    Server -> client: JSON runtime events and binary PCM16 reply audio.
    """
    engine = websocket.app.state.engine
    settings = get_settings()
    await websocket.accept()

    if not audio_available(settings):
        await websocket.send_json(
            {
                "type": "error",
                "detail": (
                    "Local audio is unavailable. Install the audio extra "
                    "(uv sync --extra audio), ensure ffmpeg is on PATH, and download "
                    "the Whisper model."
                ),
            }
        )
        await websocket.close(code=4403)
        return

    try:
        payload = await run_in_threadpool(_load_for_websocket, engine, session_id)
    except LookupError as exc:
        await websocket.send_json({"type": "error", "detail": str(exc)})
        await websocket.close(code=4404)
        return

    send_lock = asyncio.Lock()

    async def emit(message: dict) -> None:
        try:
            async with send_lock:
                await websocket.send_json(message)
        except Exception:  # noqa: BLE001 - the socket may close mid-reply
            pass

    async def send_audio(audio: bytes) -> None:
        try:
            async with send_lock:
                await websocket.send_bytes(audio)
        except Exception:  # noqa: BLE001 - the socket may close mid-reply
            pass

    # Imported lazily so the API runs without the optional Pipecat extra.
    from app.audio_pipeline import LocalAudioPipeline

    pipeline = LocalAudioPipeline(
        engine=engine,
        session_id=session_id,
        emit=emit,
        send_audio=send_audio,
    )
    try:
        await pipeline.start()
    except Exception as exc:  # noqa: BLE001 - startup failures are reported to the client
        await emit({"type": "error", "detail": f"Audio pipeline failed to start: {exc}"})
        await websocket.close(code=1011)
        return

    await emit(
        {
            "type": "audio.ready",
            "protocol": "oneone.runtime.v1",
            "session": payload,
            "format": "pcm16",
            "sample_rate": pipeline.sample_rate,
            "channels": 1,
            "stt_provider": "ffmpeg-whisper",
            "tts_provider": "ffmpeg-flite",
        }
    )

    greeting = next(
        (item["text"] for item in payload["transcript"] if item.get("role") == "agent"),
        "",
    )
    if payload["turn_count"] == 0 and greeting:
        await pipeline.say(greeting)

    try:
        while True:
            message = await websocket.receive()
            if message["type"] == "websocket.disconnect":
                break

            audio = message.get("bytes")
            if audio is not None:
                if len(audio) % 2:
                    audio = audio[:-1]
                if audio:
                    await pipeline.push_audio(audio)
                continue

            raw = message.get("text") or ""
            try:
                command = json.loads(raw)
            except json.JSONDecodeError:
                await emit({"type": "error", "detail": "Audio control messages must be JSON"})
                continue
            if not isinstance(command, dict):
                await emit({"type": "error", "detail": "Audio control messages must be objects"})
                continue

            command_type = command.get("type")
            if command_type == "user_message":
                text = str(command.get("text", "")).strip()
                if not text:
                    await emit({"type": "error", "detail": "Message text cannot be blank"})
                elif len(text) > 4000:
                    await emit({"type": "error", "detail": "Message exceeds 4000 characters"})
                else:
                    await pipeline.push_text(text)
            elif command_type == "ping":
                await emit({"type": "pong"})
            elif command_type == "end":
                ended = await run_in_threadpool(
                    _end_for_websocket, engine, session_id, command.get("outcome")
                )
                await emit({"type": "session.ended", "session": ended})
                break
            else:
                await emit(
                    {
                        "type": "error",
                        "detail": (
                            "Unknown audio message type. Send PCM16 bytes, 'user_message', "
                            "'end', or 'ping'."
                        ),
                    }
                )
    except WebSocketDisconnect:
        pass
    except Exception:  # noqa: BLE001 - close cleanly and finalize the session
        pass
    finally:
        await pipeline.stop()
        try:
            await run_in_threadpool(_end_for_websocket, engine, session_id)
        except LookupError:
            pass

