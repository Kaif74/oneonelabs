import asyncio
import time
import traceback
from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from starlette.websockets import WebSocketDisconnect

from app.core.config import Settings, get_settings
from app.core.db import TenantSession
from app.models import Conversation, RuntimeSession, utcnow
from app.runtime import _finalize_turn
from app.runtime_stream import TurnCancelled
from app.voice_auth import VoiceAuthError, sign_assignment, verify_assignment
from app.voice_ownership import VoiceOwnershipLost, bind_assignment, finish_assignment
from app.voice_protocol import (
    Ping,
    SessionAccepted,
    SessionStart,
    VoiceError,
    VoiceProtocolError,
    decode_audio,
    encode_audio,
    event_to_message,
    message_to_event,
    parse_message,
)
from app.voice_recovery import recover_voice_sessions
from app.voice_registry import (
    admit_voice_session,
    consume_assignment_proof,
    register_worker,
    release_voice_session,
    reset_local_voice_registry,
    verify_voice_session,
)
from app.voice_worker import (
    ActiveVoice,
    InternalVoiceIO,
    OwnershipGuard,
    VoiceWorkerState,
    create_voice_worker_app,
)

WORKSPACE = "ws_demo"


@pytest.fixture(autouse=True)
def voice_settings(monkeypatch):
    monkeypatch.setenv("ONEONE_VOICE_WORKER_SECRET", "unit-test-service-key")
    get_settings.cache_clear()
    reset_local_voice_registry()
    yield
    reset_local_voice_registry()


def start(client):
    response = client.post(
        "/api/v1/runtime/sessions",
        json={
            "agent_id": "hotel-reservation-agent",
            "preview": True,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def assign(engine, session_id):
    register_worker("worker", "ws://localhost/internal/voice", 2)
    admission = admit_voice_session(
        session_id, WORKSPACE, workspace_limit=2, installation_limit=10, lease_seconds=20
    )
    bind_assignment(engine, session_id, WORKSPACE, admission)
    return admission


def guard_for(session_id, admission):
    return OwnershipGuard(
        admission.lease_until, session_id, admission.worker_id, admission.generation
    )


@pytest.mark.parametrize(
    "event",
    [
        {"type": "assistant.delta", "text": "Hello"},
        {"type": "assistant.started"},
        {"type": "audio.interrupted"},
        {"type": "audio.interrupted", "request_id": "stop-1"},
        {"type": "audio.completed"},
        {"type": "pong"},
        {"type": "session.ended", "session": {"id": "s", "status": "ended"}},
    ],
)
def test_protocol_messages_supply_discriminator_and_round_trip(event):
    message = event_to_message(event, generation=3)
    assert message_to_event(parse_message(message.model_dump_json())) == event
    assert SessionStart(generation=1, session_id="s", workspace_id="ws").type == "session.start"


def test_protocol_rejects_oversized_invalid_and_stale_frames():
    assert decode_audio(encode_audio(3, b"\0\1")) == (3, b"\0\1")
    for pcm in (b"", b"x", b"x" * 32002):
        with pytest.raises(VoiceProtocolError):
            encode_audio(1, pcm)
    with pytest.raises(VoiceProtocolError):
        parse_message('{"type":"ping","generation":1,"extra":true}')
    invalid_frame = '{"type":"ping","generation":1,"extra":"customer-private-key"}'
    with pytest.raises(VoiceProtocolError) as caught:
        parse_message(invalid_frame)
    assert "customer-private-key" not in "".join(traceback.format_exception(caught.value))


def test_assignment_signature_expiry_binding_and_replay():
    token = sign_assignment(
        "secret", worker_id="w", session_id="s", workspace_id="ws", generation=2
    )
    claims = verify_assignment("secret", token, worker_id="w")
    for kwargs in ({"worker_id": "other"}, {"now": claims.expires_at}):
        with pytest.raises(VoiceAuthError):
            verify_assignment("secret", token, **kwargs)
    with pytest.raises(VoiceAuthError):
        verify_assignment("wrong-secret", token)
    assert consume_assignment_proof(claims.jti)
    assert not consume_assignment_proof(claims.jti)


@pytest.mark.parametrize("binary", [True, False])
def test_internal_io_preserves_receive_envelope(binary):
    register_worker("w", "ws://local/voice", 2)
    admission = admit_voice_session(
        "s", "ws", workspace_limit=2, installation_limit=10, lease_seconds=20
    )

    class Socket:
        async def receive(self):
            if binary:
                return {
                    "type": "websocket.receive",
                    "bytes": encode_audio(admission.generation, b"\0\1"),
                }
            return {
                "type": "websocket.receive",
                "text": Ping(generation=admission.generation).model_dump_json(),
            }

    async def run():
        io = InternalVoiceIO(
            Socket(), generation=admission.generation, guard=guard_for("s", admission)
        )
        message = await io.receive()
        assert message["type"] == "websocket.receive"
        assert message.get("bytes") == b"\0\1" if binary else '"ping"' in message["text"]

    asyncio.run(run())


def test_old_owner_cannot_emit_or_commit_after_reassignment(client, engine):
    session_id = start(client)
    old = assign(engine, session_id)
    guard = guard_for(session_id, old)
    release_voice_session(session_id, old.worker_id, old.generation)
    new = assign(engine, session_id)
    with pytest.raises(TurnCancelled):
        guard()
    with TenantSession(engine, workspace_id=WORKSPACE) as session:
        runtime = session.get(RuntimeSession, session_id)
        conversation = session.get(Conversation, runtime.conversation_id)
        session.info["voice_fence"] = guard
        with pytest.raises(VoiceOwnershipLost):
            _finalize_turn(
                session,
                runtime,
                conversation,
                [{"role": "agent", "text": "stale"}],
                utcnow(),
                terminal=False,
            )
        session.rollback()
        assert session.get(RuntimeSession, session_id).turn_count == 0
    assert verify_voice_session(session_id, new.worker_id, new.generation)
    assert (
        finish_assignment(engine, session_id, WORKSPACE, old.worker_id, old.generation, "stale")
        is None
    )


def test_gateway_post_start_failure_finalizes_before_releasing(client, engine, monkeypatch):
    from app import voice_gateway as gateway

    session_id = start(client)
    register_worker("worker", "ws://local/internal/voice", 2)

    class Browser:
        async def send_json(self, event):
            pass

        async def close(self, **kwargs):
            pass

    class Worker:
        def __init__(self):
            self.generation = 0

        async def send(self, event):
            self.generation = SessionStart.model_validate_json(event).generation

        async def recv(self):
            return SessionAccepted(
                generation=self.generation, worker_id="worker", capacity=2, active=1
            ).model_dump_json()

    class Connection:
        async def __aenter__(self):
            return Worker()

        async def __aexit__(self, *args):
            return False

    async def broken(*args):
        raise OSError("socket dropped after start")

    monkeypatch.setattr(gateway, "connect", lambda *args, **kwargs: Connection())
    monkeypatch.setattr(gateway, "_relay_connected", broken)
    asyncio.run(gateway.relay_voice_session(Browser(), engine, session_id, WORKSPACE))
    assert client.get(f"/api/v1/runtime/sessions/{session_id}").json()["status"] == "ended"


def test_reaper_finishes_expired_assignment_but_preserves_current_owner(client, engine):
    session_id = start(client)
    admission = assign(engine, session_id)
    with TenantSession(engine, workspace_id=WORKSPACE) as session:
        runtime = session.get(RuntimeSession, session_id)
        runtime.voice_lease_until = utcnow() - timedelta(seconds=1)
        session.add(runtime)
        session.commit()
    assert recover_voice_sessions(engine) == 0
    release_voice_session(session_id, admission.worker_id, admission.generation)
    assert recover_voice_sessions(engine) == 1
    assert client.get(f"/api/v1/runtime/sessions/{session_id}").json()["status"] == "ended"


def test_slow_consumer_reaches_bounded_backpressure_and_finalizes(client, engine):
    from app.voice_gateway import _relay_connected
    from app.voice_protocol import AssistantDelta

    session_id = start(client)
    admission = assign(engine, session_id)

    class Browser:
        async def receive(self):
            await asyncio.Event().wait()

        async def send_json(self, event):
            await asyncio.Event().wait()

    class Worker:
        async def recv(self):
            return AssistantDelta(generation=admission.generation, text="delta").model_dump_json()

        async def send(self, payload):
            pass

    async def run():
        await asyncio.wait_for(
            _relay_connected(
                Browser(),
                Worker(),
                engine,
                session_id,
                WORKSPACE,
                admission.worker_id,
                admission.generation,
                get_settings().model_copy(update={"voice_worker_queue_size": 2}),
            ),
            timeout=30,
        )

    asyncio.run(run())
    assert client.get(f"/api/v1/runtime/sessions/{session_id}").json()["status"] == "ended"


def test_terminal_relay_keeps_reading_playback_marks():
    from app.voice_gateway import _relay_connected
    from app.voice_protocol import SessionEnded

    async def run():
        draining = asyncio.Event()
        mark_received = asyncio.Event()
        forwarded = []

        class Carrier:
            remaining = 5

            async def receive(self):
                await draining.wait()
                # The carrier keeps sending media before it echoes the mark.
                if self.remaining:
                    self.remaining -= 1
                    return {"type": "websocket.receive", "bytes": b"\0\1"}
                mark_received.set()
                await asyncio.Future()

            async def send_json(self, event):
                assert event["type"] == "session.ended"
                draining.set()
                await mark_received.wait()

        class Worker:
            async def recv(self):
                return SessionEnded(generation=1, session={"status": "ended"}).model_dump_json()

            async def send(self, payload):
                forwarded.append(payload)
                raise OSError("Worker socket closed")

        await asyncio.wait_for(
            _relay_connected(
                Carrier(),
                Worker(),
                None,
                "session",
                WORKSPACE,
                "worker",
                1,
                get_settings().model_copy(update={"voice_worker_queue_size": 2}),
            ),
            timeout=2,
        )
        assert mark_received.is_set()
        assert not forwarded

    asyncio.run(run())


@pytest.mark.parametrize("synthesizes", [True, False])
def test_local_pipeline_emits_terminal_event_after_synthesis(monkeypatch, synthesizes):
    audio_pipeline = pytest.importorskip("app.audio_pipeline", exc_type=ImportError)
    pcm = b"\0\1" * 3200
    monkeypatch.setattr(
        audio_pipeline,
        "run_runtime_turn",
        lambda *_: {"session_status": "ended", "message": {"text": "Goodbye."}},
    )
    monkeypatch.setattr(audio_pipeline, "synthesize_pcm", lambda *_: pcm if synthesizes else b"")

    async def run():
        output = []
        ended = asyncio.Event()

        async def emit(event):
            output.append(event["type"])
            if event["type"] == "session.ended":
                ended.set()

        async def send_audio(data):
            output.append(data)

        pipeline = audio_pipeline.LocalAudioPipeline(
            engine=None, session_id="session", emit=emit, send_audio=send_audio
        )
        try:
            await pipeline.start()
            await pipeline.push_text("Goodbye")
            await asyncio.wait_for(ended.wait(), timeout=5)
        finally:
            await pipeline.stop()

        expected = ["assistant.completed"]
        if synthesizes:
            expected += ["audio.started", pcm[:3200], pcm[3200:], "audio.completed"]
        assert output[output.index("assistant.completed") :] == [*expected, "session.ended"]

    asyncio.run(run())


def test_generation_floor_survives_registry_reset(client, engine):
    session_id = start(client)
    old = assign(engine, session_id)
    reset_local_voice_registry()
    register_worker("worker", "ws://local/voice", 2)
    new = admit_voice_session(
        session_id,
        WORKSPACE,
        workspace_limit=2,
        installation_limit=10,
        lease_seconds=20,
        generation_floor=old.generation,
    )
    bind_assignment(engine, session_id, WORKSPACE, new)
    assert new.generation > old.generation


def test_http_messages_cannot_bypass_voice_assignment(client, engine):
    session_id = start(client)
    assign(engine, session_id)
    response = client.post(
        f"/api/v1/runtime/sessions/{session_id}/messages", json={"text": "Bypass"}
    )
    assert response.status_code == 409


def test_http_end_releases_voice_ownership(client, engine):
    session_id = start(client)
    admission = assign(engine, session_id)
    response = client.post(f"/api/v1/runtime/sessions/{session_id}/end", json={})
    assert response.status_code == 200
    assert not verify_voice_session(session_id, admission.worker_id, admission.generation)


def test_health_routes_return_503_without_database(monkeypatch):
    class BrokenEngine:
        def connect(self):
            raise OSError("unavailable")

    app = create_voice_worker_app(BrokenEngine())
    app.state.voice = SimpleNamespace(
        worker_id="w", ready=True, capacity_payload=lambda: {"ready": True}
    )
    client = TestClient(app)
    assert client.get("/healthz").status_code == 503
    assert client.get("/readyz").status_code == 503


def test_private_worker_requires_service_auth(engine):
    app = create_voice_worker_app(engine)
    app.state.voice = VoiceWorkerState(engine)
    with pytest.raises(WebSocketDisconnect):
        with TestClient(app).websocket_connect("/internal/voice", subprotocols=["oneone.voice.v1"]):
            pass


def test_lease_configuration_rejects_infrequent_heartbeats():
    with pytest.raises(ValidationError):
        Settings(voice_ownership_lease_seconds=5, voice_worker_heartbeat_seconds=5)


def test_drain_keeps_heartbeat_running_until_active_work_finishes(engine, monkeypatch):
    state = VoiceWorkerState(engine)
    renewed = []

    async def register():
        pass

    monkeypatch.setattr(state, "_register", register)
    state.heartbeat_seconds = 0.01

    async def run():
        heartbeat = asyncio.create_task(state._heartbeat_loop())
        state._heartbeat_task = heartbeat
        item = ActiveVoice(
            "s", WORKSPACE, 1, OwnershipGuard(time.time() + 20, "s", state.worker_id, 1)
        )

        # Observe that draining does not set the heartbeat stop event prematurely.
        async def finish():
            await asyncio.sleep(0.05)
            renewed.append(not state._stopping.is_set())
            state.active.pop("s")

        state.active["s"] = item
        item.task = asyncio.create_task(finish())
        # Keep the heartbeat independent of a real assignment for this timing regression.
        monkeypatch.setattr("app.voice_worker.renew_voice_session", lambda *args, **kwargs: True)
        monkeypatch.setattr("app.voice_worker.renew_deadline", lambda *args, **kwargs: True)
        await state.shutdown()

    asyncio.run(run())
    assert renewed == [True]


def test_pipecat_turn_persists_shared_runtime_result(client, engine, llm_server, monkeypatch):
    pytest.importorskip(
        "pipecat", reason="the audio extra is only installed in the voice worker image"
    )
    from app.voice_pipeline import pipecat_turn_events

    def reply(payload, settings, on_delta=None):
        content = "Cancellation is allowed 48 hours before arrival."
        if on_delta:
            on_delta("Cancellation is allowed ")
            on_delta("48 hours before arrival.")
        return {"content": content}

    monkeypatch.setattr("app.runtime._post_completion", reply)

    session_id = start(client)
    admission = assign(engine, session_id)

    async def run():
        return [
            event
            async for event in pipecat_turn_events(
                engine,
                session_id,
                WORKSPACE,
                "What is the cancellation policy?",
                guard=guard_for(session_id, admission),
            )
        ]

    events = asyncio.run(run())
    assert any(event["type"] == "assistant.delta" for event in events)
    completed = next(event for event in events if event["type"] == "assistant.completed")
    assert "48" in completed["message"]["text"]
    assert client.get(f"/api/v1/runtime/sessions/{session_id}").json()["turn_count"] == 1


def test_renewal_failure_is_isolated_to_one_session(engine, monkeypatch):
    state = VoiceWorkerState(engine)
    guard_a = OwnershipGuard(time.time() + 20, "s_a", state.worker_id, 1)
    guard_b = OwnershipGuard(time.time() + 20, "s_b", state.worker_id, 2)

    async def run():
        task_a = asyncio.create_task(asyncio.sleep(3600))
        task_b = asyncio.create_task(asyncio.sleep(3600))
        state.active["s_a"] = ActiveVoice("s_a", WORKSPACE, 1, guard_a, task_a)
        state.active["s_b"] = ActiveVoice("s_b", WORKSPACE, 2, guard_b, task_b)
        monkeypatch.setattr("app.voice_worker.renew_voice_session", lambda *a, **k: True)

        def renew_deadline(_engine, session_id, *args, **kwargs):
            if session_id == "s_a":
                raise RuntimeError("database blip")
            return True

        monkeypatch.setattr("app.voice_worker.renew_deadline", renew_deadline)
        await state._renew_active(state.active["s_a"])
        await state._renew_active(state.active["s_b"])
        assert guard_a.lost is True
        assert task_a.cancelled()
        assert guard_b.lost is False
        assert not task_b.done() and not task_b.cancelled()
        task_b.cancel()
        await asyncio.gather(task_a, task_b, return_exceptions=True)

    asyncio.run(run())


def test_renew_deadline_ignores_ended_session(client, engine):
    from app.voice_ownership import renew_deadline

    session_id = start(client)
    admission = assign(engine, session_id)
    with TenantSession(engine, workspace_id=WORKSPACE) as session:
        runtime = session.get(RuntimeSession, session_id)
        runtime.status = "ended"
        session.add(runtime)
        session.commit()
    assert (
        renew_deadline(
            engine, session_id, WORKSPACE, admission.worker_id, admission.generation, 20
        )
        is False
    )


def test_non_ascii_assignment_signature_is_rejected():
    token = sign_assignment(
        "secret", worker_id="w", session_id="s", workspace_id="ws", generation=1
    )
    body, _signature = token.split(".", 1)
    with pytest.raises(VoiceAuthError):
        verify_assignment("secret", f"{body}.s\u00e9cret")


def test_ownership_probe_degrades_during_registry_outage(monkeypatch):
    from app import voice_gateway as gateway
    from app.voice_registry import VoiceRegistryUnavailable

    def unavailable(*_args, **_kwargs):
        raise VoiceRegistryUnavailable("registry down")

    monkeypatch.setattr(gateway, "verify_voice_session", unavailable)
    assert gateway._still_owner("s", "w", 1) is True


def test_gateway_retries_after_worker_rejects_before_accept(client, engine, monkeypatch):
    from app import voice_gateway as gateway

    register_worker("worker-a", "ws://local/a", 2)
    register_worker("worker-b", "ws://local/b", 2)
    session_id = start(client)
    attempts: list[str] = []

    class Browser:
        async def send_json(self, event):
            pass

        async def close(self, **kwargs):
            pass

    class Worker:
        def __init__(self, worker_id):
            self.worker_id = worker_id
            self.generation = 0

        async def send(self, event):
            self.generation = SessionStart.model_validate_json(event).generation

    class RejectingWorker(Worker):
        async def recv(self):
            return VoiceError(
                generation=self.generation, detail="Voice worker is at capacity"
            ).model_dump_json()

    class AcceptingWorker(Worker):
        async def recv(self):
            return SessionAccepted(
                generation=self.generation,
                worker_id=self.worker_id,
                capacity=2,
                active=1,
            ).model_dump_json()

    class Connection:
        def __init__(self, url):
            self.url = url

        async def __aenter__(self):
            attempts.append(self.url)
            if self.url.endswith("/a"):
                return RejectingWorker("worker-a")
            return AcceptingWorker("worker-b")

        async def __aexit__(self, *args):
            return False

    async def relayed(*_args, **_kwargs):
        return None

    monkeypatch.setattr(gateway, "connect", lambda url, **kwargs: Connection(url))
    monkeypatch.setattr(gateway, "_relay_connected", relayed)
    asyncio.run(gateway.relay_voice_session(Browser(), engine, session_id, WORKSPACE))
    assert attempts == ["ws://local/a", "ws://local/b"]
