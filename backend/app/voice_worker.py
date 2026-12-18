"""Dedicated BYOK voice worker service.

Run with::

    uvicorn app.voice_worker:app --host 0.0.0.0 --port 8100

The worker is private: the gateway authenticates the browser, admits the session
against shared capacity, then opens an authenticated WebSocket carrying the
typed ``oneone.voice.v1`` protocol. Provider keys are resolved and decrypted only
inside this process.
"""

from __future__ import annotations

import asyncio
import hmac
import logging
import os
import socket
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from functools import partial
from typing import Any

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app import voice_metrics
from app.core.config import get_settings
from app.core.db import TenantSession, get_engine
from app.deepgram_audio import speech_config, stream_deepgram
from app.limits import redis_client
from app.logging_setup import configure_logging
from app.runtime import resolve_agent, resolve_runtime
from app.runtime_stream import TurnCancelled
from app.telemetry import (
    Link,
    configure_telemetry,
    extract_trace_context,
    log_event,
    session_ref,
    shutdown_telemetry,
    span,
)
from app.voice_auth import VoiceAuthError, verify_assignment
from app.voice_ownership import finish_assignment, lock_assignment, renew_deadline
from app.voice_protocol import (
    VOICE_PROTOCOL,
    End,
    Interrupt,
    Ping,
    PlaybackAck,
    PlaybackProgress,
    PlaybackSummary,
    SessionAccepted,
    SessionStart,
    UserMessage,
    VoiceError,
    VoiceProtocolError,
    command_payload,
    decode_audio,
    encode_audio,
    event_to_message,
    parse_message,
)
from app.voice_registry import (
    VoiceRegistryUnavailable,
    consume_assignment_proof,
    register_worker,
    release_voice_session,
    renew_voice_session,
    unregister_worker,
    verify_voice_session,
)

logger = logging.getLogger("oneone.voice_worker")

#: Maps the free-text failure reason passed to ``_fail_active`` onto the bounded
#: code carried by the ``voice.worker.session.cancelled`` event.
_CANCEL_REASONS = {
    "registry unavailable": "registry_unavailable",
    "heartbeat failed": "heartbeat_failed",
}

#: Spec channel enum. The gateway-supplied header is untrusted input, so any
#: other value falls back to the preview channel instead of a new label.
_CHANNELS = frozenset({"browser", "worker_preview", "carrier"})


def _bounded_channel(value: str | None) -> str:
    return value if value in _CHANNELS else "worker_preview"


class OwnershipGuard:
    """Local lease + Redis ownership check used before events, audio and commits.

    Input frames arrive about 31 times a second, so the input path uses a short
    ownership cache; commits and outbound sends always re-verify.
    """

    def __init__(
        self,
        lease_until: float,
        session_id: str,
        worker_id: str,
        generation: int,
        *,
        input_cache_seconds: float = 1.0,
    ):
        self.lease_until = lease_until
        self.session_id = session_id
        self.worker_id = worker_id
        self.generation = generation
        self.lost = False
        self._input_cache_seconds = max(0.0, input_cache_seconds)
        self._last_verified = 0.0
        self._calls = 0
        self._input_cached = 0
        self._lookup_seconds = 0.0
        self._stale_generation_rejections = 0

    def __call__(self) -> None:
        started = time.perf_counter()
        try:
            owned = not self.lost and verify_voice_session(
                self.session_id, self.worker_id, self.generation
            )
        except VoiceRegistryUnavailable:
            owned = False
        self._calls += 1
        self._lookup_seconds += time.perf_counter() - started
        if not owned or time.time() >= self.lease_until:
            self.lost = True
            raise TurnCancelled("Voice ownership lost")
        self._last_verified = time.monotonic()

    def check_input(self) -> None:
        """Throttled ownership check for high-rate input frames."""

        if time.time() >= self.lease_until:
            self.lost = True
            raise TurnCancelled("Voice ownership lost")
        if not self.lost and time.monotonic() - self._last_verified <= self._input_cache_seconds:
            self._input_cached += 1
            return
        self()

    def note_stale_generation(self) -> None:
        self._stale_generation_rejections += 1

    def stats(self) -> dict[str, float | int]:
        return {
            "calls": self._calls,
            "input_cached": self._input_cached,
            "lookup_ms": round(self._lookup_seconds * 1000, 2),
            "stale_generation_rejections": self._stale_generation_rejections,
        }

    def check_commit(self, session, runtime):
        if runtime.id != self.session_id:
            raise TurnCancelled("Voice session does not match assignment")
        lock_assignment(session, runtime, self.worker_id, self.generation)
        self()

    def extend(self, lease_until: float) -> None:
        self.lease_until = max(self.lease_until, lease_until)

    def mark_lost(self) -> None:
        self.lost = True


class InternalVoiceIO:
    """Adapter that frames browser-shaped events/audio for the private hop."""

    # The browser behind the gateway reports terminal playback acknowledgments.
    expects_playback_ack = True
    # ...and relays the browser's bounded playback.summary, so the worker may
    # wait for one before it closes an ended session.
    expects_playback_summary = True

    def __init__(
        self,
        websocket: WebSocket,
        *,
        generation: int,
        guard: OwnershipGuard,
        idle_timeout_seconds: float | None = None,
        playback_feedback: bool = False,
    ):
        self.websocket = websocket
        self.generation = generation
        self.guard = guard
        self.playback_feedback = playback_feedback
        self.idle_timeout_seconds = (
            idle_timeout_seconds
            if idle_timeout_seconds is not None
            else get_settings().voice_worker_idle_timeout_seconds
        )

    async def send_json(self, event: dict) -> None:
        await asyncio.to_thread(self.guard)
        if event.get("type") == "audio.ready" and not self.playback_feedback:
            event = {**event, "playback_feedback": False}
        message = event_to_message(event, generation=self.generation)
        await asyncio.wait_for(self.websocket.send_text(message.model_dump_json()), timeout=5)

    async def send_bytes(self, data: bytes) -> None:
        await asyncio.to_thread(self.guard)
        await asyncio.wait_for(
            self.websocket.send_bytes(encode_audio(self.generation, data)), timeout=5
        )

    async def receive(self) -> dict:
        while True:
            message = await asyncio.wait_for(
                self.websocket.receive(), timeout=self.idle_timeout_seconds
            )
            if message["type"] == "websocket.disconnect":
                return message
            if message.get("bytes") is not None:
                generation, pcm = decode_audio(message["bytes"])
                if generation != self.generation:
                    self.guard.note_stale_generation()
                    voice_metrics.increment(
                        "voice.stale_audio.discarded", reason="stale_generation"
                    )
                    raise VoiceProtocolError("Stale audio generation")
                return {"type": "websocket.receive", "bytes": pcm}
            raw = message.get("text") or ""
            parsed = parse_message(raw)
            if parsed.generation != self.generation:
                self.guard.note_stale_generation()
                voice_metrics.increment(
                    "voice.stale_audio.discarded", reason="stale_generation"
                )
                raise VoiceProtocolError("Stale control generation")
            if isinstance(
                parsed,
                (
                    UserMessage,
                    Interrupt,
                    End,
                    Ping,
                    PlaybackAck,
                    PlaybackProgress,
                    PlaybackSummary,
                ),
            ):
                return {"type": "websocket.receive", "text": command_payload(parsed)}
            raise VoiceProtocolError("Unexpected worker control message")

    async def close(self) -> None:
        try:
            await self.websocket.close()
        except RuntimeError:
            pass


@dataclass
class ActiveVoice:
    session_id: str
    workspace_id: str
    generation: int
    guard: OwnershipGuard
    task: asyncio.Task | None = None
    drain_requested: bool = False


class VoiceWorkerState:
    def __init__(self, engine):
        settings = get_settings()
        self.engine = engine
        self.worker_id = settings.voice_worker_id or f"{socket.gethostname()}:{os.getpid()}"
        self.url = settings.voice_worker_advertise_url or ("ws://127.0.0.1:8100/internal/voice")
        self.capacity = settings.voice_worker_max_sessions
        self.lease_seconds = settings.voice_ownership_lease_seconds
        self.heartbeat_seconds = settings.voice_worker_heartbeat_seconds
        self.drain_seconds = settings.voice_worker_drain_seconds
        self.draining = False
        self.registry_error = ""
        self.active: dict[str, ActiveVoice] = {}
        self._lock = asyncio.Lock()
        self._heartbeat_task: asyncio.Task | None = None
        self._drain_task: asyncio.Task | None = None
        self._stopping = asyncio.Event()

    async def start(self) -> None:
        if not get_settings().redis_url or not get_settings().voice_worker_secret:
            raise RuntimeError("Voice workers require Redis and a service secret")
        from app.voice_pipeline import pipecat_turn_events  # noqa: F401

        await self._register()
        self._heartbeat_task = asyncio.create_task(self._heartbeat_loop())
        # Publish the denominator even while the worker is idle, so the
        # saturation alert can evaluate before the first admission.
        self._publish_saturation()
        logger.info(
            "voice worker started worker_id=%s capacity=%s advertise=%s",
            self.worker_id,
            self.capacity,
            self.url,
        )

    async def _register(self) -> None:
        await asyncio.to_thread(
            register_worker,
            self.worker_id,
            self.url,
            self.capacity,
            draining=self.draining,
            ttl_seconds=max(self.heartbeat_seconds * 4, self.lease_seconds + 5),
        )
        self.registry_error = ""

    async def _heartbeat_loop(self) -> None:
        while not self._stopping.is_set():
            try:
                await self._register()
            except VoiceRegistryUnavailable as exc:
                self.registry_error = str(exc)
                log_event(
                    "voice.worker.registry.unavailable",
                    severity="ERROR",
                    reason="registry_unavailable",
                    worker_id=self.worker_id,
                )
                # Fail closed: without a renewable registry lease, stale output
                # and stale commits are no longer safe.
                self._fail_active("registry unavailable")
            except Exception:  # noqa: BLE001 - heartbeat must not kill the worker
                self.registry_error = "heartbeat failed"
                log_event(
                    "voice.worker.heartbeat.failed",
                    severity="ERROR",
                    reason="unexpected",
                    worker_id=self.worker_id,
                )
                self._fail_active("heartbeat failed")
            else:
                # The registry is healthy; a failure renewing one session must
                # never tear down the other live calls on this worker.
                self.registry_error = ""
                for item in list(self.active.values()):
                    await self._renew_active(item)
            await self._wait_heartbeat()

    async def _renew_active(self, item: ActiveVoice) -> None:
        try:
            renewed = await asyncio.to_thread(
                renew_voice_session,
                item.session_id,
                self.worker_id,
                item.generation,
                lease_seconds=self.lease_seconds,
            )
            if renewed:
                renewed = await asyncio.to_thread(
                    renew_deadline,
                    self.engine,
                    item.session_id,
                    item.workspace_id,
                    self.worker_id,
                    item.generation,
                    self.lease_seconds,
                )
        except Exception:  # noqa: BLE001 - isolate one session from the rest
            log_event(
                "voice.worker.renewal.failed",
                severity="ERROR",
                reason="unexpected",
                session_ref=session_ref(item.session_id),
                worker_id=self.worker_id,
            )
            renewed = False
        if renewed:
            item.guard.extend(time.time() + self.lease_seconds)
            return
        item.guard.mark_lost()
        if item.task and not item.task.done():
            item.task.cancel()

    def _fail_active(self, reason: str) -> None:
        code = _CANCEL_REASONS.get(reason, "unexpected")
        for item in list(self.active.values()):
            log_event(
                "voice.worker.session.cancelled",
                reason=code,
                session_ref=session_ref(item.session_id),
                worker_id=self.worker_id,
            )
            item.guard.mark_lost()
            if item.task and not item.task.done():
                item.task.cancel()

    async def _wait_heartbeat(self) -> None:
        try:
            await asyncio.wait_for(
                self._stopping.wait(), timeout=max(1, self.heartbeat_seconds)
            )
        except TimeoutError:
            pass

    def start_drain(self):
        self.draining = True
        if self._drain_task is None:
            self._drain_task = asyncio.create_task(self._drain_active())
        return self._drain_task

    async def _drain_active(self):
        self.draining = True
        try:
            await self._register()
        except VoiceRegistryUnavailable:
            pass
        deadline = time.monotonic() + max(0, self.drain_seconds)
        while self.active and time.monotonic() < deadline:
            await asyncio.sleep(0.1)
        for item in list(self.active.values()):
            item.drain_requested = True
            if item.task and not item.task.done():
                item.task.cancel()
        await asyncio.gather(
            *(item.task for item in list(self.active.values()) if item.task),
            return_exceptions=True,
        )

    async def shutdown(self) -> None:
        await self.start_drain()
        self._stopping.set()
        if self._heartbeat_task:
            self._heartbeat_task.cancel()
            await asyncio.gather(self._heartbeat_task, return_exceptions=True)
        for item in list(self.active.values()):
            await asyncio.to_thread(
                release_voice_session,
                item.session_id,
                self.worker_id,
                item.generation,
            )
        try:
            await asyncio.to_thread(unregister_worker, self.worker_id)
        except VoiceRegistryUnavailable:
            pass
        logger.info("voice worker stopped worker_id=%s", self.worker_id)

    async def admit(self, item: ActiveVoice) -> bool:
        async with self._lock:
            if self.draining or self.registry_error:
                return False
            if item.session_id in self.active:
                return False
            if len(self.active) >= self.capacity:
                return False
            self.active[item.session_id] = item
            self._publish_saturation()
            return True

    async def finish(self, session_id: str) -> None:
        async with self._lock:
            self.active.pop(session_id, None)
            self._publish_saturation()

    def _publish_saturation(self) -> None:
        """Publish the aggregate gauge values this worker is authoritative for.

        Called only under ``self._lock`` after ``self.active`` changes, so a
        scrape never sees a count that disagrees with capacity.
        """
        active = len(self.active)
        voice_metrics.set_gauge("voice.worker.active", active)
        voice_metrics.set_gauge("voice.sessions.active", active)
        voice_metrics.set_gauge("voice.worker.capacity", self.capacity)

    def capacity_payload(self) -> dict[str, Any]:
        return {
            "worker_id": self.worker_id,
            "capacity": self.capacity,
            "active": len(self.active),
            "draining": self.draining,
            "ready": self.ready,
            "registry_error": self.registry_error,
            "url": self.url,
        }

    @property
    def ready(self) -> bool:
        return not self.draining and not self.registry_error and len(self.active) < self.capacity


def _worker_auth(request: Request | WebSocket) -> bool:
    secret = get_settings().voice_worker_secret
    if not secret:
        return False
    authorization = request.headers.get("authorization", "")
    return hmac.compare_digest(authorization, f"Bearer {secret}")


def _load_runtime(engine, session_id: str, workspace_id: str, worker_id: str, generation: int):
    with TenantSession(engine, workspace_id=workspace_id) as session:
        runtime = resolve_runtime(session, session_id)
        if runtime.workspace_id != workspace_id:
            raise LookupError("Voice session is outside this workspace")
        if runtime.status != "active":
            raise LookupError("Voice session has ended")
        if runtime.voice_worker_id != worker_id or runtime.voice_generation != generation:
            raise LookupError("Voice assignment is stale")
        resolve_agent(session, runtime.agent_id)
        return runtime.id


async def _voice_socket(websocket: WebSocket, state: VoiceWorkerState) -> None:
    settings = get_settings()
    if not _worker_auth(websocket):
        await websocket.close(code=4401)
        return
    offered = websocket.scope.get("subprotocols", [])
    if VOICE_PROTOCOL not in offered:
        await websocket.close(code=4400)
        return
    await websocket.accept(subprotocol=VOICE_PROTOCOL)

    generation = 0
    guard: OwnershipGuard | None = None
    active: ActiveVoice | None = None
    io: InternalVoiceIO | None = None
    admission_link: Link | None = None
    channel = _bounded_channel(websocket.headers.get("x-oneone-channel"))
    final_outcome = "Voice preview ended"
    try:
        try:
            start_raw = await asyncio.wait_for(websocket.receive_text(), timeout=10)
            start = parse_message(start_raw)
        except (TimeoutError, VoiceProtocolError, WebSocketDisconnect):
            await websocket.close(code=4400)
            return
        if not isinstance(start, SessionStart):
            await websocket.close(code=4400)
            return
        proof = websocket.headers.get("x-oneone-voice-proof", "")
        try:
            claims = verify_assignment(
                settings.voice_worker_secret,
                proof,
                worker_id=state.worker_id,
            )
        except VoiceAuthError:
            await websocket.close(code=4403)
            return
        # The proof is authenticated, so the handshake trace context may now be
        # trusted: extract it and open the admission span. A rejection before
        # this point emits no worker span at all.
        parent = extract_trace_context(websocket.headers)
        with span(
            "voice.worker.admission",
            context=parent,
            worker_id=state.worker_id,
            session_ref=session_ref(claims.session_id),
        ) as admission:
            # The admission span closes before ``stream_deepgram`` runs, so the
            # turn trace carries this link instead of a parent relationship.
            admission_link = Link(admission.get_span_context())
            if (
                claims.session_id != start.session_id
                or claims.workspace_id != start.workspace_id
                or claims.generation != start.generation
            ):
                admission.set_attribute("outcome", "invalid_proof")
                log_event(
                    "voice.worker.admission.rejected",
                    reason="invalid_proof",
                    session_ref=session_ref(claims.session_id),
                )
                await websocket.close(code=4403)
                return
            generation = claims.generation
            try:
                consumed = await asyncio.to_thread(
                    consume_assignment_proof,
                    claims.jti,
                    ttl_seconds=90,
                )
                owned = await asyncio.to_thread(
                    verify_voice_session,
                    claims.session_id,
                    state.worker_id,
                    claims.generation,
                )
            except VoiceRegistryUnavailable:
                admission.set_attribute("outcome", "stale_assignment")
                admission.set_attribute("reason", "registry_unavailable")
                log_event(
                    "voice.worker.admission.rejected",
                    reason="registry_unavailable",
                    session_ref=session_ref(claims.session_id),
                )
                await websocket.close(code=1013)
                return
            if not consumed:
                admission.set_attribute("outcome", "proof_replayed")
                log_event(
                    "voice.worker.admission.rejected",
                    reason="proof_replayed",
                    session_ref=session_ref(claims.session_id),
                )
                await websocket.close(code=4403)
                return
            if not owned:
                admission.set_attribute("outcome", "stale_assignment")
                log_event(
                    "voice.worker.admission.rejected",
                    reason="stale_assignment",
                    session_ref=session_ref(claims.session_id),
                )
                await websocket.close(code=4403)
                return
            try:
                await asyncio.to_thread(
                    _load_runtime,
                    state.engine,
                    claims.session_id,
                    claims.workspace_id,
                    state.worker_id,
                    claims.generation,
                )
            except LookupError:
                admission.set_attribute("outcome", "stale_assignment")
                log_event(
                    "voice.worker.admission.rejected",
                    reason="stale_assignment",
                    session_ref=session_ref(claims.session_id),
                )
                await asyncio.to_thread(
                    release_voice_session,
                    claims.session_id,
                    state.worker_id,
                    claims.generation,
                )
                await websocket.close(code=4404)
                return

            guard = OwnershipGuard(
                time.time() + state.lease_seconds,
                claims.session_id,
                state.worker_id,
                claims.generation,
            )
            active = ActiveVoice(
                session_id=claims.session_id,
                workspace_id=claims.workspace_id,
                generation=claims.generation,
                guard=guard,
                task=asyncio.current_task(),
            )
            if not await state.admit(active):
                admission.set_attribute("outcome", "worker_capacity")
                log_event(
                    "voice.worker.admission.rejected",
                    reason="worker_capacity",
                    session_ref=session_ref(claims.session_id),
                )
                await asyncio.to_thread(
                    release_voice_session,
                    claims.session_id,
                    state.worker_id,
                    claims.generation,
                )
                await websocket.send_text(
                    VoiceError(
                        generation=generation,
                        detail="Voice worker is at capacity",
                    ).model_dump_json()
                )
                await websocket.close(code=4429)
                return
            try:
                config = await asyncio.to_thread(
                    speech_config,
                    state.engine,
                    claims.session_id,
                    claims.workspace_id,
                    browser_preview=channel != "carrier",
                )
            except (ValueError, RuntimeError, LookupError):
                config = None
            if config is None:
                admission.set_attribute("outcome", "speech_config_unavailable")
                log_event(
                    "voice.worker.admission.rejected",
                    reason="speech_config_unavailable",
                    session_ref=session_ref(claims.session_id),
                )
                await asyncio.to_thread(
                    release_voice_session,
                    claims.session_id,
                    state.worker_id,
                    claims.generation,
                )
                await state.finish(claims.session_id)
                await websocket.send_text(
                    VoiceError(
                        generation=generation,
                        detail="Assigned speech connection is unavailable",
                    ).model_dump_json()
                )
                await websocket.close(code=4403)
                return

            admission.set_attribute("outcome", "admitted")
            await websocket.send_text(
                SessionAccepted(
                    generation=generation,
                    worker_id=state.worker_id,
                    capacity=state.capacity,
                    active=len(state.active),
                ).model_dump_json()
            )
        io = InternalVoiceIO(
            websocket,
            generation=generation,
            guard=guard,
            idle_timeout_seconds=settings.voice_worker_idle_timeout_seconds,
            playback_feedback=websocket.headers.get("x-oneone-playback-feedback") == "1",
        )
        from app.voice_pipeline import pipecat_turn_events

        requested_rate = websocket.headers.get("x-oneone-output-rate")
        config["output_rate"] = {"24000": 24000, "48000": 48000}.get(requested_rate or "", 16000)
        close = await stream_deepgram(
            io,
            state.engine,
            claims.session_id,
            claims.workspace_id,
            config,
            guard=guard,
            worker_id=state.worker_id,
            turn_runner=partial(
                pipecat_turn_events,
                channel=channel,
                execution_mode="worker",
            ),
            idle_timeout_seconds=settings.voice_worker_idle_timeout_seconds,
            channel=channel,
            execution_mode="worker",
            admission_links=[admission_link] if admission_link is not None else None,
        )
        if close.reason == "ended":
            final_outcome = close.outcome or "Voice preview ended"
        elif close.reason == "disconnected":
            final_outcome = "Voice gateway disconnected"
        elif close.reason == "timeout":
            final_outcome = "Voice session timed out"
        elif close.reason == "error":
            final_outcome = "Voice provider unavailable"
        elif active.drain_requested:
            final_outcome = "Voice worker drained"
        else:
            final_outcome = "Voice ownership lost"
    except asyncio.CancelledError:
        if active is not None and active.drain_requested:
            final_outcome = "Voice worker drained"
        else:
            final_outcome = "Voice worker cancelled"
        raise
    except Exception:  # noqa: BLE001 - keep the worker alive
        log_event(
            "voice.worker.session.failed",
            severity="ERROR",
            reason="unexpected",
            session_ref=session_ref(active.session_id) if active is not None else None,
            worker_id=state.worker_id,
        )
        final_outcome = "Voice worker failed"
    finally:
        if active is not None:
            still_owned = False
            if guard is not None and not guard.lost:
                try:
                    still_owned = await asyncio.to_thread(
                        verify_voice_session,
                        active.session_id,
                        state.worker_id,
                        active.generation,
                    )
                except VoiceRegistryUnavailable:
                    still_owned = False
            if still_owned:
                try:
                    payload = await asyncio.to_thread(
                        finish_assignment,
                        state.engine,
                        active.session_id,
                        active.workspace_id,
                        state.worker_id,
                        active.generation,
                        final_outcome,
                    )
                    if payload is not None and io is not None:
                        await io.send_json({"type": "session.ended", "session": payload})
                except Exception:  # noqa: BLE001 - cleanup is best effort
                    log_event(
                        "voice.worker.finalization.failed",
                        severity="ERROR",
                        reason="unexpected",
                        session_ref=session_ref(active.session_id),
                        worker_id=state.worker_id,
                    )
            try:
                await asyncio.to_thread(
                    release_voice_session,
                    active.session_id,
                    state.worker_id,
                    active.generation,
                )
            except VoiceRegistryUnavailable:
                pass
            await state.finish(active.session_id)
            if guard is not None and guard.lost:
                voice_metrics.increment("voice.ownership.losses")
        if io is not None:
            await io.close()
        else:
            try:
                await websocket.close()
            except RuntimeError:
                pass


def create_voice_worker_app(engine=None) -> FastAPI:
    settings = get_settings()
    version = settings.build_version or "0.1.0"
    configure_logging(
        service_name="oneone-voice-worker",
        level=settings.log_level,
        environment=settings.environment,
        version=version,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        from app.embeddings import warm_embedding_model

        if get_settings().embedding_warmup and warm_embedding_model():
            logger.info("Local embedding model loaded in voice worker")
        state = VoiceWorkerState(app.state.engine)
        app.state.voice = state
        configure_telemetry(
            service_name="oneone-voice-worker",
            environment=settings.environment,
            version=version,
            instance_id=state.worker_id,
            settings=settings,
        )
        await state.start()
        try:
            yield
        finally:
            await state.shutdown()
            shutdown_telemetry(timeout_seconds=settings.otel_export_timeout_seconds)

    app = FastAPI(
        title="OneOne Voice Worker",
        version="1.0.0",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.engine = engine or get_engine()

    @app.get("/healthz")
    def healthz():
        try:
            with app.state.engine.connect() as connection:
                connection.execute(text("SELECT 1"))
            redis_client(get_settings().redis_url).ping()
        except Exception:  # noqa: BLE001 - health response only
            return JSONResponse(status_code=503, content={"status": "unhealthy"})
        return {"status": "ok", "database": "ok", "worker_id": app.state.voice.worker_id}

    @app.get("/readyz")
    def readyz():
        state = app.state.voice
        if not state.ready or isinstance(healthz(), JSONResponse):
            raise HTTPException(503, "Voice worker is not ready")
        return state.capacity_payload()

    @app.get("/capacity")
    def capacity(request: Request):
        if not _worker_auth(request):
            raise HTTPException(401, "Unauthorized")
        return app.state.voice.capacity_payload()

    @app.post("/internal/drain")
    async def drain(request: Request):
        if not _worker_auth(request):
            raise HTTPException(401, "Unauthorized")
        state = app.state.voice
        state.start_drain()
        return state.capacity_payload()

    @app.websocket("/internal/voice")
    async def voice_socket(websocket: WebSocket):
        await _voice_socket(websocket, app.state.voice)

    return app


app = create_voice_worker_app()


def main():
    import uvicorn

    class DrainingServer(uvicorn.Server):
        drain_task = None

        def handle_exit(self, sig, frame):
            if self.drain_task is not None:
                super().handle_exit(sig, frame)
                return

            async def drain_then_exit():
                if hasattr(app.state, "voice"):
                    await app.state.voice.start_drain()
                super(DrainingServer, self).handle_exit(sig, frame)

            self.drain_task = asyncio.create_task(drain_then_exit())

    DrainingServer(
        uvicorn.Config(
            app,
            host="0.0.0.0",
            port=8100,
            timeout_graceful_shutdown=130,
            ws_max_size=128_000,
            ws_max_queue=get_settings().voice_worker_queue_size,
            access_log=False,
            log_config=None,
        )
    ).run()


if __name__ == "__main__":
    main()
