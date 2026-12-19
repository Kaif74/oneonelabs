import asyncio
import importlib.util
import json
import logging
from typing import Annotated

from anyio import CancelScope
from fastapi import (
    APIRouter,
    HTTPException,
    Query,
    Request,
    Response,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from sqlalchemy import func
from sqlalchemy.engine import Engine
from sqlmodel import Session, select
from starlette.concurrency import run_in_threadpool

from app import voice_metrics
from app.api.deps import PaginationDep, PrincipalDep, WorkspaceSessionDep
from app.audio import audio_status
from app.core.config import get_settings
from app.core.db import TenantSession
from app.limits import release_socket
from app.models import Agent, ProviderConnection, RuntimeSession
from app.runtime import (
    RuntimeProviderError,
    RuntimeSessionError,
    end_session,
    process_message,
    resolve_agent,
    resolve_runtime,
    session_payload,
    start_session,
)
from app.runtime_stream import turn_events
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
from app.session_access import PROTOCOL, TicketRead, authorize_socket, issue_ticket
from app.telemetry import span

router = APIRouter(tags=["runtime"], prefix="/runtime")
logger = logging.getLogger(__name__)


async def _close_browser_socket(websocket: WebSocket, code: int = 1000) -> None:
    """Close the browser WebSocket through one guarded path.

    Starlette raises ``WebSocketDisconnect`` (or ``RuntimeError`` when a close
    frame was already sent) if the peer has gone away. Funnelling every close
    here keeps an ordinary hangup from surfacing as an uncaught ASGI exception
    and never lets a close failure mask session finalization.
    """

    try:
        await websocket.close(code=code)
    except (RuntimeError, WebSocketDisconnect):
        pass
    except Exception:  # noqa: BLE001 - cleanup must never mask finalization
        pass


def _finalize_audio_session(engine: Engine, session_id: str, workspace_id: str) -> None:
    with TenantSession(engine, workspace_id=workspace_id) as session:
        runtime = session.exec(
            select(RuntimeSession).where(RuntimeSession.id == session_id).with_for_update()
        ).first()
        # Worker sessions are finalized by the gateway, worker or lease recovery.
        if runtime is not None and runtime.voice_worker_id is None:
            end_session(session, runtime)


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
        agent_name=runtime.execution_snapshot.get("agent", {}).get("name", agent.name),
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
    from app.licensing.admission import evaluate_admission
    from app.licensing.verify import decision_allows_admission

    admission = evaluate_admission(session)
    total = session.exec(select(func.count()).select_from(RuntimeSession)).one()
    active = session.exec(
        select(func.count()).select_from(RuntimeSession).where(RuntimeSession.status == "active")
    ).one()
    audio = audio_status(settings)
    connections = session.exec(select(ProviderConnection)).all()
    llm = next(
        (row for row in connections if row.kind == "llm" and row.credentials_encrypted), None
    )
    speech = next(
        (row for row in connections if row.kind == "speech" and row.credentials_encrypted), None
    )
    configured = bool(llm or (settings.allow_installation_llm and settings.llm_configured))
    if speech and settings.audio_enabled:
        audio = {
            "audio_available": True,
            "audio_transport": "deepgram-websocket",
            "stt_provider": "deepgram-nova-3",
            "tts_provider": "deepgram-flux",
        }
    elif not settings.allow_local_audio:
        audio = {
            "audio_available": False,
            "audio_transport": None,
            "stt_provider": "none",
            "tts_provider": "none",
        }
    return RuntimeStatus(
        engine="text",
        llm_provider="openai-compatible" if configured else "none",
        llm_model=llm.model if llm else (settings.llm_model or None) if configured else None,
        llm_configured=configured,
        pipecat_available=importlib.util.find_spec("pipecat") is not None,
        media_transport=("text+audio-websocket" if audio["audio_available"] else "text-websocket"),
        audio_available=bool(audio["audio_available"]),
        audio_transport=audio["audio_transport"],
        stt_provider=str(audio["stt_provider"]),
        tts_provider=str(audio["tts_provider"]),
        active_sessions=active,
        total_sessions=total,
        license_admitted=decision_allows_admission(admission),
        license_reason=admission.reason,
        license_message=admission.message,
    )


@router.get("/voice-readiness")
def voice_readiness(
    response: Response,
    session: WorkspaceSessionDep,
    agent_id: Annotated[str, Query(min_length=1, max_length=64)],
):
    """Report whether a draft can start a voice preview and the first reason it cannot.

    Uses the same provider resolution the runtime uses, so the preview can
    explain a missing LLM, a missing speech connection, or an unusable assigned
    connection before requesting microphone permission. The audio WebSocket
    re-validates on connect, so a binding changed after this check is still
    handled correctly.
    """

    response.headers["Cache-Control"] = "private, no-store"
    get_agent_or_404(session, agent_id)
    from app.voice_readiness import preview_readiness

    return preview_readiness(session, agent_id)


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
    if runtime.voice_worker_id:
        from app.voice_registry import VoiceRegistryUnavailable, release_voice_session

        try:
            release_voice_session(session_id, runtime.voice_worker_id, runtime.voice_generation)
        except VoiceRegistryUnavailable:
            pass  # Workers fail closed and recovery handles the expired lease.
    return session_payload(session, runtime, agent)


@router.post("/sessions/{session_id}/connection-ticket", response_model=TicketRead)
def connection_ticket(
    session_id: str,
    request: Request,
    session: WorkspaceSessionDep,
    principal: PrincipalDep,
    transport: Annotated[str, Query(pattern="^(stream|audio)$")] = "stream",
) -> TicketRead:
    return issue_ticket(session, principal, request, session_id, transport)


def _load_for_websocket(engine: Engine, session_id: str, workspace_id: str) -> dict:
    with TenantSession(engine, workspace_id=workspace_id) as session:
        runtime = resolve_runtime(session, session_id)
        session.workspace_id = runtime.workspace_id
        agent = resolve_agent(session, runtime.agent_id)
        return session_payload(session, runtime, agent).model_dump(mode="json")


def _process_for_websocket(engine: Engine, session_id: str, text: str, workspace_id: str) -> dict:
    with TenantSession(engine, workspace_id=workspace_id) as session:
        runtime = resolve_runtime(session, session_id)
        session.workspace_id = runtime.workspace_id
        agent = resolve_agent(session, runtime.agent_id)
        return process_message(session, runtime, agent, text).model_dump(mode="json")


def _end_for_websocket(
    engine: Engine,
    session_id: str,
    workspace_id: str,
    outcome: str | None = None,
) -> dict:
    with TenantSession(engine, workspace_id=workspace_id) as session:
        runtime = resolve_runtime(session, session_id)
        session.workspace_id = runtime.workspace_id
        agent = resolve_agent(session, runtime.agent_id)
        end_session(session, runtime, outcome=outcome)
        return session_payload(session, runtime, agent).model_dump(mode="json")


@router.websocket("/sessions/{session_id}/stream")
async def stream_session(websocket: WebSocket, session_id: str) -> None:
    try:
        async with asyncio.timeout(900):
            await _stream_session(websocket, session_id)
    finally:
        token = websocket.scope.get("oneone_socket_lease")
        if token:
            await run_in_threadpool(release_socket, session_id, token)


async def _stream_session(websocket: WebSocket, session_id: str) -> None:
    engine = websocket.app.state.engine
    workspace_id = await run_in_threadpool(authorize_socket, websocket, session_id, "stream")
    if workspace_id is None:
        await _close_browser_socket(websocket, 4403)
        return
    await websocket.accept(subprotocol=PROTOCOL)
    try:
        payload = await run_in_threadpool(_load_for_websocket, engine, session_id, workspace_id)
    except LookupError as exc:
        await websocket.send_json({"type": "error", "detail": str(exc)})
        await _close_browser_socket(websocket, 4404)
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
                reply = None
                async for event in turn_events(engine, session_id, workspace_id, text):
                    await asyncio.wait_for(websocket.send_json(event), timeout=5)
                    if event["type"] == "assistant.completed":
                        reply = event
                if reply and reply["session_status"] == "ended":
                    ended = await run_in_threadpool(
                        _end_for_websocket, engine, session_id, workspace_id
                    )
                    await websocket.send_json({"type": "session.ended", "session": ended})
                    break

            elif message_type == "end":
                ended = await run_in_threadpool(
                    _end_for_websocket, engine, session_id, workspace_id, message.get("outcome")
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
            await run_in_threadpool(_end_for_websocket, engine, session_id, workspace_id)
        except LookupError:
            pass
    except Exception:
        try:
            await run_in_threadpool(_end_for_websocket, engine, session_id, workspace_id)
        except LookupError:
            pass
        await _close_browser_socket(websocket, 1011)
        raise


@router.websocket("/sessions/{session_id}/audio")
async def stream_audio(websocket: WebSocket, session_id: str) -> None:
    engine = websocket.app.state.engine
    workspace_id = None
    try:
        async with asyncio.timeout(900):
            workspace_id = await run_in_threadpool(authorize_socket, websocket, session_id, "audio")
            if workspace_id is None:
                await _close_browser_socket(websocket, 4403)
                return
            await _stream_audio(websocket, session_id, workspace_id)
    except WebSocketDisconnect:
        pass
    finally:
        with CancelScope(shield=True):
            try:
                if workspace_id is not None:
                    await run_in_threadpool(
                        _finalize_audio_session, engine, session_id, workspace_id
                    )
            except Exception:  # noqa: BLE001 - releasing the socket lease must still run
                logger.exception("Audio session finalization failed for %s", session_id)
            finally:
                try:
                    token = websocket.scope.get("oneone_socket_lease")
                    if token:
                        await run_in_threadpool(release_socket, session_id, token)
                finally:
                    await _close_browser_socket(websocket)


async def _stream_audio(websocket: WebSocket, session_id: str, workspace_id: str) -> None:
    """Bidirectional PCM16 audio for the live preview.

    Client -> server: raw little-endian PCM16, mono, 16 kHz binary frames, plus
    JSON control messages (``ping``, ``user_message``, ``interrupt``, ``end``).
    Server -> client: JSON runtime events and binary PCM16 reply audio.

    With ``voice_worker_enabled`` and a pinned speech connection, the gateway
    relays this browser socket to a dedicated worker. Otherwise the existing
    in-process BYOK transport (or explicit local Pipecat audio) is used.
    """
    engine = websocket.app.state.engine
    settings = get_settings()
    await websocket.accept(subprotocol=PROTOCOL)

    from app.deepgram_audio import (
        BrowserVoiceIO,
        finish_audio,
        session_voice_readiness,
        speech_config,
        stream_deepgram,
    )

    try:
        readiness = await run_in_threadpool(
            session_voice_readiness, engine, session_id, workspace_id
        )
    except LookupError:
        await websocket.send_json({"type": "error", "detail": "Runtime session not found"})
        await _close_browser_socket(websocket, 4404)
        return
    if not readiness.ready:
        await websocket.send_json(
            {"type": "error", "code": readiness.code, "detail": readiness.detail}
        )
        await _close_browser_socket(websocket, 4403)
        return

    if readiness.speech_connection_id is not None:
        # Older players assume 16 kHz for every reply. Only send higher-rate
        # PCM to clients that explicitly request it.
        requested_rate = websocket.query_params.get("output_rate")
        output_rate = {"24000": 24000, "48000": 48000}.get(requested_rate or "", 16000)
        if settings.voice_worker_enabled:
            from app.voice_gateway import relay_voice_session

            await relay_voice_session(
                websocket, engine, session_id, workspace_id, output_rate=output_rate
            )
            return

        try:
            config = await run_in_threadpool(speech_config, engine, session_id, workspace_id)
        except (ValueError, RuntimeError):
            config = None
        if config is None:
            await websocket.send_json(
                {
                    "type": "error",
                    "code": "speech_unavailable",
                    "detail": "The assigned speech connection is unavailable",
                }
            )
            await _close_browser_socket(websocket, 4403)
            return
        config["output_rate"] = output_rate
        close = await stream_deepgram(
            BrowserVoiceIO(websocket),
            engine,
            session_id,
            workspace_id,
            config,
            channel="browser",
            execution_mode="local",
        )
        try:
            await run_in_threadpool(finish_audio, engine, session_id, workspace_id, close.outcome)
        except LookupError:
            pass
        return

    try:
        payload = await run_in_threadpool(_load_for_websocket, engine, session_id, workspace_id)
    except LookupError:
        await websocket.send_json({"type": "error", "detail": "Runtime session not found"})
        await _close_browser_socket(websocket, 4404)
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

    # Boundary proxies: ffmpeg-whisper/flite work happens inside
    # ``LocalAudioPipeline``, so these spans carry the shared stage names and
    # wall time without claiming exact provider internals.
    async def _stage(name: str, awaitable) -> None:
        with span(
            name,
            channel="browser",
            execution_mode="local",
        ):
            await awaitable

    async def _stt(audio: bytes) -> None:
        await _stage("voice.stt", pipeline.push_audio(audio))

    async def _llm(text: str) -> None:
        await _stage("voice.llm", pipeline.push_text(text))

    async def _tts(text: str) -> None:
        await _stage("voice.tts", pipeline.say(text))

    try:
        await pipeline.start()
    except Exception:  # noqa: BLE001 - keep internal error details off the browser socket
        voice_metrics.increment(
            "voice.provider.errors",
            provider="local",
            stage="stt",
            channel="browser",
            execution_mode="local",
        )
        await emit({
            "type": "error",
            "code": "audio_pipeline_failed",
            "detail": "Audio pipeline failed to start",
        })
        await _close_browser_socket(websocket, 1011)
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
        await _tts(greeting)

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
                    await _stt(audio)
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
                    await _llm(text)
            elif command_type == "ping":
                await emit({"type": "pong"})
            elif command_type == "interrupt":
                request_id = command.get("request_id")
                await pipeline.interrupt(
                    request_id if isinstance(request_id, str) and len(request_id) <= 64 else None
                )
            elif command_type == "playback":
                # Per-reply playback completion from the browser. The local
                # pipeline does not gate teardown on these acknowledgments, but
                # accepting them keeps the protocol identical to the worker path.
                pass
            elif command_type == "end":
                ended = await run_in_threadpool(
                    _end_for_websocket, engine, session_id, workspace_id, command.get("outcome")
                )
                await emit({"type": "session.ended", "session": ended})
                break
            else:
                await emit(
                    {
                        "type": "error",
                        "detail": (
                            "Unknown audio message type. Send PCM16 bytes, 'user_message', "
                            "'interrupt', 'playback', 'end', or 'ping'."
                        ),
                    }
                )
    except WebSocketDisconnect:
        pass
    except Exception:  # noqa: BLE001 - close cleanly and finalize the session
        pass
    finally:
        with CancelScope(shield=True):
            await pipeline.stop()
