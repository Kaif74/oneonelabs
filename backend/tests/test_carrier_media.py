"""Deterministic carrier-media tests: authorization, framing, and cleanup.

These exercise the production Twilio Media Streams path used by inbound and
individual outbound calls. They use synthetic call/session state, deterministic
provider adapters and the shared test fixtures; no real Twilio, AI or network
request is made.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import re
import threading
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from xml.etree import ElementTree

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.engine import Engine
from sqlmodel import Session, select
from starlette.websockets import WebSocketDisconnect

from app import carrier_media, telemetry
from app.call_control import VerifiedInboundNumber, create_inbound_call
from app.carrier import TwilioCredentials, twilio_signature
from app.carrier_media import (
    MediaAuthorizationError,
    mint_media_token,
    verify_media_token,
)
from app.compliance import normalize_phone
from app.core.config import get_settings
from app.core.db import TenantSession
from app.models import (
    Call,
    CarrierConnection,
    CarrierNumber,
    InstallationDiagnosticAttempt,
    PhoneNumber,
    RuntimeSession,
)
from app.publication import AgentPublication, AgentRelease, capture_config
from app.security import encrypt_secret
from app.session_lifecycle import as_utc

try:
    from opentelemetry.sdk.metrics.export import InMemoryMetricReader
except ImportError:  # pragma: no cover - SDK absent
    InMemoryMetricReader = None  # type: ignore[assignment,misc]

WORKSPACE_ID = "ws_demo"
AGENT_ID = "hotel-reservation-agent"


def _metrics_by_name(reader) -> dict:
    metrics: dict = {}
    data = reader.get_metrics_data()
    if data is None:
        return metrics
    for resource_metrics in data.resource_metrics:
        for scope_metrics in resource_metrics.scope_metrics:
            for metric in scope_metrics.metrics:
                if metric.data is not None:
                    metrics[metric.name] = metric.data
    return metrics
ACCOUNT_SID = "AC" + "0" * 32
AUTH_TOKEN = "carrier-media-auth-token"
BASE_URL = "https://gateway.example.com"
STREAM_PATH = "/api/v1/telephony/twilio/stream"


def _media_headers():
    signature = base64.b64encode(
        hmac.new(AUTH_TOKEN.encode(), (BASE_URL + STREAM_PATH).encode(), hashlib.sha1).digest()
    ).decode()
    return {"x-twilio-signature": signature}


MEDIA_TOKEN_RE = re.compile(r'name="token" value="([^"]+)"')


def _inbound_params(call_sid: str) -> dict[str, str]:
    return {
        "CallSid": call_sid,
        "AccountSid": ACCOUNT_SID,
        "From": "+14155550100",
        "To": "+1 (415) 555-0138",
        "CallStatus": "ringing",
    }


@pytest.fixture()
def media_settings(monkeypatch, engine):
    monkeypatch.setenv("ONEONE_TELEPHONY_PUBLIC_BASE_URL", BASE_URL)
    monkeypatch.setenv("ONEONE_AUDIO_ENABLED", "true")
    monkeypatch.setenv("ONEONE_VOICE_WORKER_SECRET", "media-test-service-secret")
    monkeypatch.setenv("ONEONE_TELEPHONY_SILENCE_TIMEOUT_SECONDS", "0")
    get_settings.cache_clear()
    from app.models import Workspace
    with TenantSession(engine, workspace_id=WORKSPACE_ID) as session:
        workspace = session.get(Workspace, WORKSPACE_ID)
        workspace.recording_enabled = False
        session.add(workspace)
        session.commit()
    yield get_settings()
    get_settings.cache_clear()


@pytest.fixture()
def twilio_number(engine: Engine) -> dict[str, Any]:
    with Session(engine) as session:
        number = session.get(PhoneNumber, "pn_01")
        assert number is not None
        connection = CarrierConnection(
            id="cc_media",
            workspace_id=WORKSPACE_ID,
            provider="Twilio",
            name="Media Twilio",
            account_ref=ACCOUNT_SID,
            credentials_encrypted=encrypt_secret(AUTH_TOKEN),
            status="verified",
        )
        registration = CarrierNumber(
            id="cn_media",
            workspace_id=WORKSPACE_ID,
            carrier_connection_id=connection.id,
            phone_number_id=number.id,
            provider="Twilio",
            account_sid=ACCOUNT_SID,
            number_sid="PN" + "0" * 32,
            normalized_number=normalize_phone(number.number),
            status="verified",
        )
        session.add(connection)
        session.add(registration)
        session.commit()
        session.refresh(connection)
        session.refresh(registration)
        credentials = TwilioCredentials(
            account_sid=ACCOUNT_SID,
            auth_token=AUTH_TOKEN,
            source="workspace",
            connection_id=connection.id,
            workspace_id=WORKSPACE_ID,
        )
        return {
            "credentials": credentials,
            "registration": registration,
            "verified": VerifiedInboundNumber(
                connection=connection,
                registration=registration,
                workspace_id=WORKSPACE_ID,
            ),
        }


@pytest.fixture()
def published_media_agent(engine: Engine) -> None:
    from app.models import Agent

    with TenantSession(engine, workspace_id=WORKSPACE_ID) as session:
        agent = session.get(Agent, AGENT_ID)
        assert agent is not None
        snapshot = capture_config(session, agent)
        session.add(
            AgentRelease(
                id="rel_media",
                workspace_id=WORKSPACE_ID,
                agent_id=AGENT_ID,
                label="media",
                digest="0" * 64,
                snapshot=snapshot,
                created_by="usr_inni",
            )
        )
        session.commit()
        session.add(
            AgentPublication(agent_id=AGENT_ID, workspace_id=WORKSPACE_ID, release_id="rel_media")
        )
        session.commit()


def _create_bound_call(
    engine: Engine, twilio_number: dict[str, Any], *, call_sid: str = "CA_media_1"
):
    result = create_inbound_call(
        engine,
        account_sid=ACCOUNT_SID,
        credentials=twilio_number["credentials"],
        registration=twilio_number["verified"],
        params=_inbound_params(call_sid),
    )
    assert result.created is True
    assert result.routing_reason == "Agent"
    match = MEDIA_TOKEN_RE.search(result.twiml)
    assert match is not None, result.twiml
    return result, match.group(1)


# ---------------------------------------------------------------------------
# Authorization token
# ---------------------------------------------------------------------------


def test_media_token_round_trip_and_tamper():
    secret = "unit-test-media-secret"
    token = mint_media_token(
        secret,
        call_id="call_1",
        session_id="rt_1",
        workspace_id="ws_demo",
        account_sid=ACCOUNT_SID,
        call_sid="CA_1",
        phone_number_id="pn_01",
        release_id="rel_1",
        generation=3,
        ttl_seconds=120,
    )
    claims = verify_media_token(secret, token)
    assert claims.call_id == "call_1"
    assert claims.generation == 3
    with pytest.raises(MediaAuthorizationError):
        verify_media_token(secret + "x", token)
    body, _, signature = token.partition(".")
    tampered = ("B" if signature[0] == "A" else "A") + signature[1:]
    with pytest.raises(MediaAuthorizationError):
        verify_media_token(secret, f"{body}.{tampered}")


def test_expired_media_token_is_rejected():
    secret = "unit-test-media-secret"
    token = mint_media_token(
        secret,
        call_id="call_1",
        session_id="rt_1",
        workspace_id="ws_demo",
        account_sid=ACCOUNT_SID,
        call_sid="CA_1",
        phone_number_id="pn_01",
        release_id="",
        generation=0,
        ttl_seconds=1,
    )
    import time

    with pytest.raises(MediaAuthorizationError):
        verify_media_token(secret, token, now=int(time.time()) + 10)


def test_media_authorization_is_single_use(monkeypatch):
    from app import voice_registry

    voice_registry.reset_local_voice_registry()
    secret = "unit-test-media-secret"
    token = mint_media_token(
        secret,
        call_id="call_1",
        session_id="rt_1",
        workspace_id="ws_demo",
        account_sid=ACCOUNT_SID,
        call_sid="CA_1",
        phone_number_id="pn_01",
        release_id="",
        generation=0,
        ttl_seconds=120,
    )
    claims = verify_media_token(secret, token)
    assert carrier_media.consume_media_authorization(claims) is True
    assert carrier_media.consume_media_authorization(claims) is False


# ---------------------------------------------------------------------------
# Target resolution
# ---------------------------------------------------------------------------


def test_resolve_media_target_binds_call_and_session(
    engine, twilio_number, published_media_agent, media_settings
):
    result, token = _create_bound_call(engine, twilio_number)
    secret = media_settings.voice_worker_secret or media_settings.secret_key
    claims = verify_media_token(secret, token)
    target = carrier_media.resolve_media_target(engine, claims, stream_sid="MZ_1")
    assert target.call_id == result.call.id
    assert target.session_id == result.call.runtime_session_id
    assert target.workspace_id == WORKSPACE_ID


def test_resolve_media_target_rejects_mismatches(
    engine, twilio_number, published_media_agent, media_settings
):
    secret = media_settings.voice_worker_secret or media_settings.secret_key
    result, token = _create_bound_call(engine, twilio_number, call_sid="CA_media_mismatch")
    claims = verify_media_token(secret, token)

    def forged(**overrides):
        data = {
            "call_id": claims.call_id,
            "session_id": claims.session_id,
            "workspace_id": claims.workspace_id,
            "account_sid": claims.account_sid,
            "call_sid": claims.call_sid,
            "phone_number_id": claims.phone_number_id,
            "release_id": claims.release_id,
            "generation": claims.generation,
        }
        data.update(overrides)
        return carrier_media.MediaClaims(
            jti="x", issued_at=claims.issued_at, expires_at=claims.expires_at, **data
        )

    with pytest.raises(MediaAuthorizationError):
        carrier_media.resolve_media_target(engine, forged(session_id="rt_other"), stream_sid="M")
    with pytest.raises(MediaAuthorizationError):
        carrier_media.resolve_media_target(engine, forged(call_sid="CA_wrong"), stream_sid="M")
    with pytest.raises(MediaAuthorizationError):
        carrier_media.resolve_media_target(
            engine, forged(phone_number_id="pn_other"), stream_sid="M"
        )
    with pytest.raises(MediaAuthorizationError):
        carrier_media.resolve_media_target(engine, forged(workspace_id="ws_other"), stream_sid="M")

    # A terminal call is rejected explicitly.
    with Session(engine) as session:
        call = session.get(Call, result.call.id)
        call.status = "completed"
        session.add(call)
        session.commit()
    with pytest.raises(MediaAuthorizationError):
        carrier_media.resolve_media_target(engine, claims, stream_sid="M")


def test_resolve_media_target_rejects_deadline_and_missing_evidence(
    engine, twilio_number, published_media_agent, media_settings, monkeypatch
):
    secret = media_settings.voice_worker_secret or media_settings.secret_key
    result, token = _create_bound_call(engine, twilio_number, call_sid="CA_media_deadline")
    claims = verify_media_token(secret, token)
    with Session(engine) as session:
        runtime = session.get(RuntimeSession, result.call.runtime_session_id)
        runtime.session_deadline_at = datetime.now(UTC) - timedelta(seconds=1)
        session.add(runtime)
        session.commit()
    with pytest.raises(MediaAuthorizationError):
        carrier_media.resolve_media_target(engine, claims, stream_sid="M")

    # Missing admission evidence is rejected outside development mode. Create the
    # call first while development admission is still permitted, then remove the
    # persisted evidence and disable the development fallback.
    result2, token2 = _create_bound_call(engine, twilio_number, call_sid="CA_media_evidence")
    claims2 = verify_media_token(secret, token2)
    with Session(engine) as session:
        runtime = session.get(RuntimeSession, result2.call.runtime_session_id)
        runtime.admission_checked_at = None
        runtime.session_deadline_at = datetime.now(UTC) + timedelta(seconds=600)
        session.add(runtime)
        session.commit()
    monkeypatch.setenv("ONEONE_LICENSE_DEV_MODE", "false")
    get_settings.cache_clear()
    with pytest.raises(MediaAuthorizationError):
        carrier_media.resolve_media_target(engine, claims2, stream_sid="M")


# ---------------------------------------------------------------------------
# Codec and TwiML
# ---------------------------------------------------------------------------


def test_stream_twiml_contains_signed_parameters(media_settings):
    token = mint_media_token(
        "secret",
        call_id="call_1",
        session_id="rt_1",
        workspace_id="ws_demo",
        account_sid=ACCOUNT_SID,
        call_sid="CA_1",
        phone_number_id="pn_01",
        release_id="",
        generation=0,
        ttl_seconds=60,
    )
    twiml = carrier_media.build_stream_twiml(media_settings, token=token, call_id="call_1")
    assert "wss://gateway.example.com" + STREAM_PATH in twiml
    assert "<Connect><Stream" in twiml
    assert 'name="token"' in twiml


def test_media_codec_round_trip():
    from app.telephony_media import mulaw_to_pcm16, pcm16_to_mulaw

    pcm = b"\x00\x10" * 320
    mulaw = pcm16_to_mulaw(pcm, sample_rate=16000)
    assert mulaw
    restored = mulaw_to_pcm16(mulaw, sample_rate=16000)
    assert len(restored) == len(pcm)


# ---------------------------------------------------------------------------
# Websocket transport (deterministic adapters)
# ---------------------------------------------------------------------------


def _start_message(
    token: str,
    *,
    call_sid: str,
    call_id: str,
    encoding="audio/x-mulaw",
    rate=8000,
):
    return {
        "event": "start",
        "sequenceNumber": "1",
        "start": {
            "streamSid": "MZ_media_1",
            "accountSid": ACCOUNT_SID,
            "callSid": call_sid,
            "tracks": ["inbound"],
            "mediaFormat": {"encoding": encoding, "sampleRate": rate, "channels": 1},
            "customParameters": {"token": token, "call_id": call_id},
        },
    }


def test_carrier_stream_bridges_audio_and_clears_on_interrupt(
    client: TestClient, engine, twilio_number, published_media_agent, media_settings, monkeypatch
):
    result, token = _create_bound_call(engine, twilio_number, call_sid="CA_stream_1")
    captured: dict[str, Any] = {}

    def fake_speech_config(*_args, **_kwargs):
        return {"key": "k", "voice": "v"}

    async def fake_stream(io, _engine, _session_id, _workspace_id, _config, **kwargs):
        captured["channel"] = kwargs.get("channel")
        message = await io.receive()
        captured["inbound"] = message.get("bytes")
        await io.send_json({"type": "audio.ready", "format": "pcm16", "sample_rate": 16000})
        first_ready = io.voice_agent_ready_at
        await io.send_json({"type": "audio.ready", "format": "pcm16", "sample_rate": 16000})
        assert io.voice_agent_ready_at == first_ready
        captured["first_ready"] = first_ready
        await io.send_bytes(b"\x00\x10" * 160)
        await io.send_json({"type": "audio.interrupted"})
        # A second inbound frame forces the adapter to process the queued DTMF
        # event, exactly as a continuously driven carrier receive loop would.
        await io.receive()
        await io.send_json({"type": "session.ended", "session": {"status": "ended"}})

    monkeypatch.setattr(carrier_media, "speech_config", fake_speech_config)
    monkeypatch.setattr(carrier_media, "stream_deepgram", fake_stream)

    inbound = base64.b64encode(b"\xff" * 160).decode("ascii")
    with client.websocket_connect(STREAM_PATH, headers=_media_headers()) as ws:
        ws.send_json({"event": "connected", "protocol": "Call", "version": "1.0.0"})
        ws.send_json(_start_message(token, call_sid="CA_stream_1", call_id=result.call.id))
        ws.send_json({"event": "media", "media": {"track": "inbound", "payload": inbound}})
        ws.send_json({"event": "dtmf", "dtmf": {"digit": "5"}})
        ws.send_json({"event": "media", "media": {"track": "inbound", "payload": inbound}})
        outbound: list[dict[str, Any]] = []
        while True:
            try:
                outbound.append(ws.receive_json())
            except Exception:
                break

    assert captured.get("inbound"), outbound
    assert captured["channel"] == "carrier"
    events = [item.get("event") for item in outbound]
    assert "media" in events
    assert "clear" in events
    # The call and its runtime session are finalized exactly once.
    with Session(engine) as session:
        call = session.get(Call, result.call.id)
        runtime = session.get(RuntimeSession, result.call.runtime_session_id)
    assert call.status == "completed"
    assert call.outcome == "Completed"
    assert runtime.status == "ended"
    assert call.carrier_answered_at is not None
    assert call.carrier_unanswered_at is None
    assert as_utc(call.voice_agent_ready_at) == captured["first_ready"]
    assert as_utc(call.carrier_answered_at) <= as_utc(call.voice_agent_ready_at)
    report = client.get(f"/api/v1/telephony/calls/{call.id}").json()["voice_startup"]
    assert report["state"] == "agent_ready"
    assert report["carrier_answered_at"] and report["voice_agent_ready_at"]
    # DTMF was recorded as a bounded typed event.
    with TenantSession(engine, workspace_id=WORKSPACE_ID) as session:
        from app.models import Conversation

        conversation = session.get(Conversation, result.call.conversation_id)
    assert any(item.get("role") == "dtmf" for item in conversation.transcript)


@pytest.mark.parametrize("reply_played", [False, True])
def test_diagnostic_requires_a_carrier_acknowledged_reply(
    client: TestClient, engine, twilio_number, published_media_agent, media_settings, monkeypatch,
    reply_played,
):
    from app.installation_diagnostics import start_attempt

    with TenantSession(engine, workspace_id=WORKSPACE_ID) as session:
        attempt = start_attempt(
            session, workspace_id=WORKSPACE_ID, number_id="pn_01", agent_id=AGENT_ID,
            release_id="rel_media",
        )
        keypad_code = f"#{attempt.challenge}#"
    call_sid = "CA_diagnostic_media"
    result, token = _create_bound_call(engine, twilio_number, call_sid=call_sid)

    async def fake_stream(io, _engine, session_id, workspace_id, _config, **kwargs):
        assert (await io.receive())["bytes"]
        with TenantSession(engine, workspace_id=workspace_id) as session:
            runtime = session.get(RuntimeSession, session_id)
            runtime.turn_count = 1
            session.commit()
        await io.send_json({"type": "audio.started"})
        await io.send_bytes(b"\x00\x10" * 320)
        if reply_played:
            await io.send_json({"type": "transcript.user", "text": "Hello", "final": True})
            await io.send_json({"type": "assistant.completed"})
        await io.send_json({"type": "audio.completed"})
        await io.receive()

    monkeypatch.setattr(carrier_media, "speech_config", lambda *_: {"key": "k", "voice": "v"})
    monkeypatch.setattr(carrier_media, "stream_deepgram", fake_stream)

    with client.websocket_connect(STREAM_PATH, headers=_media_headers()) as ws:
        ws.send_json(_start_message(token, call_sid=call_sid, call_id=result.call.id))
        for digit in keypad_code:
            ws.send_json({"event": "dtmf", "dtmf": {"digit": digit}})
        inbound = base64.b64encode(b"\xaf" * 160).decode("ascii")
        ws.send_json({"event": "media", "media": {"track": "inbound", "payload": inbound}})
        assert ws.receive_json()["event"] == "media"
        # The encoder flushes its filter tail ahead of the carrier mark.
        assert ws.receive_json()["event"] == "media"
        mark = ws.receive_json()
        assert mark["event"] == "mark"
        ws.send_json(mark)
        ws.send_json({"event": "stop"})
        assert ws.receive()["type"] == "websocket.close"

    with TenantSession(engine, workspace_id=WORKSPACE_ID) as session:
        attempt = session.get(InstallationDiagnosticAttempt, WORKSPACE_ID)
        assert attempt.call_id == result.call.id
        assert attempt.result == ("passed" if reply_played else "media_incomplete")


def test_carrier_stream_rejects_bad_authorization(
    client: TestClient, engine, twilio_number, published_media_agent, media_settings
):
    result, token = _create_bound_call(engine, twilio_number, call_sid="CA_stream_bad")
    with client.websocket_connect(STREAM_PATH, headers=_media_headers()) as ws:
        ws.send_json(
            _start_message(token[:-2] + "zz", call_sid="CA_stream_bad", call_id=result.call.id)
        )
        payload = ws.receive_json()
        assert payload["type"] == "error"


def test_carrier_stream_rejects_unsupported_format(
    client: TestClient, engine, twilio_number, published_media_agent, media_settings
):
    result, token = _create_bound_call(engine, twilio_number, call_sid="CA_stream_fmt")
    with client.websocket_connect(STREAM_PATH, headers=_media_headers()) as ws:
        ws.send_json(
            _start_message(
                token,
                call_sid="CA_stream_fmt",
                call_id=result.call.id,
                encoding="audio/pcm",
                rate=16000,
            )
        )
        payload = ws.receive_json()
        assert payload["type"] == "error"


def test_carrier_stream_replay_is_rejected(
    client: TestClient, engine, twilio_number, published_media_agent, media_settings, monkeypatch
):
    from app import voice_registry

    voice_registry.reset_local_voice_registry()
    result, token = _create_bound_call(engine, twilio_number, call_sid="CA_stream_replay")

    def fake_speech_config(*_args, **_kwargs):
        return {"key": "k", "voice": "v"}

    async def fake_stream(io, _engine, _session_id, _workspace_id, _config, **kwargs):
        await io.send_json({"type": "session.ended", "session": {"status": "ended"}})

    monkeypatch.setattr(carrier_media, "speech_config", fake_speech_config)
    monkeypatch.setattr(carrier_media, "stream_deepgram", fake_stream)
    with client.websocket_connect(STREAM_PATH, headers=_media_headers()) as ws:
        ws.send_json(_start_message(token, call_sid="CA_stream_replay", call_id=result.call.id))
        while True:
            try:
                ws.receive_json()
            except Exception:
                break
    # A second connection with the same authorization is rejected.
    with client.websocket_connect(STREAM_PATH, headers=_media_headers()) as ws:
        ws.send_json(_start_message(token, call_sid="CA_stream_replay", call_id=result.call.id))
        payload = ws.receive_json()
        assert payload["type"] == "error"


# ---------------------------------------------------------------------------
# DTMF bounds
# ---------------------------------------------------------------------------


def test_dtmf_is_bounded_and_ignores_unsupported_digits(
    engine, twilio_number, published_media_agent, media_settings
):
    from app.models import Conversation

    result, _token = _create_bound_call(engine, twilio_number, call_sid="CA_dtmf")
    target = carrier_media.MediaTarget(
        call_id=result.call.id,
        session_id=result.call.runtime_session_id,
        conversation_id=result.call.conversation_id,
        workspace_id=WORKSPACE_ID,
        call_sid="CA_dtmf",
        stream_sid="MZ",
        release_id="rel_media",
        generation=0,
        deadline=None,
    )
    for digit in "1234567890" * 5:  # exceeds MAX_DTMF_DIGITS
        carrier_media.record_dtmf(engine, target, digit)
    carrier_media.record_dtmf(engine, target, "Z")  # unsupported
    with TenantSession(engine, workspace_id=WORKSPACE_ID) as session:
        conversation = session.get(Conversation, result.call.conversation_id)
    digits = [item for item in conversation.transcript if item.get("role") == "dtmf"]
    assert len(digits) == carrier_media.MAX_DTMF_DIGITS


# ---------------------------------------------------------------------------
# Silence monitor
# ---------------------------------------------------------------------------


def test_silence_monitor_closes_idle_session(monkeypatch):
    import asyncio

    class FakeSocket:
        def __init__(self):
            self.closed = False

        async def close(self, code=1000):
            self.closed = True

    io = carrier_media.TwilioMediaStreamIO(
        FakeSocket(),
        stream_sid="MZ",
        engine=None,
        target=carrier_media.MediaTarget(
            call_id="call_1",
            session_id="rt_1",
            conversation_id="conv_1",
            workspace_id="ws_demo",
            call_sid="CA_1",
            stream_sid="MZ",
            release_id="",
            generation=0,
            deadline=None,
        ),
        sample_rate=16000,
        silence_timeout_seconds=1,
    )
    io.last_inbound_at -= 5
    asyncio.run(carrier_media._monitor(io))
    assert io.silence_exceeded is True
    assert io.closed is True


def _media_io(socket, *, silence_timeout_seconds=1):
    return carrier_media.TwilioMediaStreamIO(
        socket,
        stream_sid="MZ",
        engine=None,
        target=carrier_media.MediaTarget(
            call_id="call_1",
            session_id="rt_1",
            conversation_id="conv_1",
            workspace_id="ws_demo",
            call_sid="CA_1",
            stream_sid="MZ",
            release_id="",
            generation=0,
            deadline=None,
        ),
        sample_rate=16000,
        silence_timeout_seconds=silence_timeout_seconds,
    )


class _MarkSocket:
    def __init__(self):
        self.sent: list[dict[str, Any]] = []
        self.incoming: asyncio.Queue = asyncio.Queue()
        self.closed = False

    async def send_text(self, data):
        self.sent.append(json.loads(data))

    async def receive(self):
        return await self.incoming.get()

    async def close(self, code=1000):
        self.closed = True


def test_playback_completion_waits_for_the_carrier_mark():
    import asyncio
    import time

    async def run():
        socket = _MarkSocket()
        io = _media_io(socket)
        await io.send_json({"type": "audio.started"})
        await io.send_bytes(b"\x00\x10" * 16000)
        io.last_inbound_at -= 30
        await io.send_json({"type": "audio.completed"})

        mark = socket.sent[-1]
        assert mark["event"] == "mark"
        # Synthesis is finished, but Twilio still has the reply queued.
        assert io.playing is True
        assert time.monotonic() - io.last_inbound_at > 30

        reader = asyncio.create_task(io.receive())
        await socket.incoming.put(
            {
                "type": "websocket.receive",
                "text": json.dumps(
                    {"event": "mark", "mark": {"name": mark["mark"]["name"]}}
                ),
            }
        )
        await asyncio.sleep(0.01)
        reader.cancel()
        await asyncio.gather(reader, return_exceptions=True)

        assert io.playing is False
        assert time.monotonic() - io.last_inbound_at < 1

    asyncio.run(run())


def test_terminal_hangup_waits_for_the_final_playback_mark():
    import asyncio

    async def run():
        socket = _MarkSocket()
        io = _media_io(socket)
        await io.send_json({"type": "audio.started"})
        await io.send_bytes(b"\x00\x10" * 1600)
        await io.send_json({"type": "audio.completed"})
        mark_name = socket.sent[-1]["mark"]["name"]
        reader = asyncio.create_task(io.receive())

        ended = asyncio.create_task(
            io.send_json({"type": "session.ended", "session": {"status": "ended"}})
        )
        await asyncio.sleep(0.05)
        assert not ended.done()
        assert socket.closed is False

        await socket.incoming.put(
            {
                "type": "websocket.receive",
                "text": json.dumps({"event": "mark", "mark": {"name": mark_name}}),
            }
        )
        await asyncio.wait_for(ended, timeout=2)
        reader.cancel()
        await asyncio.gather(reader, return_exceptions=True)
        assert socket.closed is True

    asyncio.run(run())


@pytest.mark.parametrize("worker_enabled", [False, True])
def test_terminal_hangup_preserves_the_tail_after_a_confirmed_mark(monkeypatch, worker_enabled):
    async def run():
        now = 100.0
        sleeps = []
        socket = _MarkSocket()
        io = _media_io(socket)

        async def sleep(delay):
            nonlocal now
            assert not socket.closed
            sleeps.append(delay)
            now += delay

        monkeypatch.setattr(carrier_media, "time", SimpleNamespace(monotonic=lambda: now))
        monkeypatch.setattr(carrier_media.asyncio, "sleep", sleep)
        await io.send_json({"type": "audio.started", "playback_id": "pb1"})
        await io.send_bytes(b"\x00\x10" * 1600)
        await io.send_json({"type": "audio.completed", "playback_id": "pb1"})
        io._confirm_playback_mark(socket.sent[-1]["mark"])
        assert io._drain_mark is None
        now += 0.05  # Time already spent relaying the playback acknowledgment.

        if worker_enabled:
            await io.send_json({"type": "session.ended"})
        await io.finish_playback(pump_receive=True)
        if not worker_enabled:
            await io.close()
        assert sleeps == pytest.approx([0.1])
        assert socket.closed

    asyncio.run(run())


def test_barge_in_clear_releases_the_terminal_playback_drain():
    import asyncio
    import time

    async def run():
        socket = _MarkSocket()
        io = _media_io(socket)
        await io.send_json({"type": "audio.started"})
        await io.send_bytes(b"\x00\x10" * 1600)
        await io.send_json({"type": "audio.completed"})
        await io.send_json({"type": "audio.interrupted"})
        assert io._drain_mark is None
        events = [event["event"] for event in socket.sent]
        assert "clear" in events

        started = time.monotonic()
        await asyncio.wait_for(
            io.send_json({"type": "session.ended", "session": {"status": "ended"}}),
            timeout=2,
        )
        assert time.monotonic() - started < 1
        assert socket.closed is True

    asyncio.run(run())


def test_carrier_mark_acknowledges_the_reply_id_that_finished():
    import asyncio

    async def run():
        socket = _MarkSocket()
        io = _media_io(socket)
        await io.send_json({"type": "audio.started", "playback_id": "pb4"})
        await io.send_bytes(b"\x00\x10" * 1600)  # 100 ms at 16 kHz mono PCM16.
        await io.send_json({"type": "audio.completed", "playback_id": "pb4"})

        mark = socket.sent[-1]
        assert mark["event"] == "mark"
        assert io._drain_mark is not None
        assert io._drain_mark.playback_id == "pb4"

        reader = asyncio.create_task(io.receive())
        await socket.incoming.put(
            {
                "type": "websocket.receive",
                "text": json.dumps(
                    {"event": "mark", "mark": {"name": mark["mark"]["name"]}}
                ),
            }
        )
        message = await asyncio.wait_for(reader, timeout=2)
        ack = json.loads(message["text"])
        media_samples = sum(
            len(base64.b64decode(event["media"]["payload"]))
            for event in socket.sent
            if event["event"] == "media"
        )
        assert ack == {
            "type": "playback",
            "playback_id": "pb4",
            "status": "finished",
            "played_ms": round(media_samples / 8),
        }

    asyncio.run(run())


def test_carrier_clear_acknowledges_the_interrupted_reply(monkeypatch):
    import asyncio

    async def run():
        now = 100.0
        monkeypatch.setattr(carrier_media, "time", SimpleNamespace(monotonic=lambda: now))

        class ClearEchoSocket(_MarkSocket):
            async def send_text(self, data):
                await super().send_text(data)
                if self.sent[-1]["event"] == "clear":
                    mark = next(event["mark"] for event in self.sent if event["event"] == "mark")
                    io._confirm_playback_mark(mark)

        socket = ClearEchoSocket()
        io = _media_io(socket)
        await io.send_json({"type": "audio.started", "playback_id": "pb5"})
        await io.send_bytes(b"\x00\x10" * 1600)
        now += 0.4  # A synthesis gap leaves the carrier's queue empty.
        await io.send_bytes(b"\x00\x10" * 1600)
        await io.send_json({"type": "audio.completed", "playback_id": "pb5"})
        now += 0.01
        await io.send_json({"type": "audio.interrupted", "playback_id": "pb5"})

        message = await asyncio.wait_for(io.receive(), timeout=2)
        ack = json.loads(message["text"])
        assert ack["type"] == "playback"
        assert ack["playback_id"] == "pb5"
        assert ack["status"] == "cleared"
        assert ack["played_ms"] == 110
        assert "position_ms" not in ack
        assert "clear" in [event["event"] for event in socket.sent]

    asyncio.run(run())


def test_delayed_carrier_mark_preserves_newer_playback(monkeypatch):
    async def run():
        now = 100.0
        monkeypatch.setattr(carrier_media, "time", SimpleNamespace(monotonic=lambda: now))
        socket = _MarkSocket()
        io = _media_io(socket)
        await io.send_json({"type": "audio.started", "playback_id": "old"})
        await io.send_bytes(b"\x00\x10" * 16000)
        await io.send_json({"type": "audio.completed", "playback_id": "old"})
        old_mark = socket.sent[-1]["mark"]

        await io.send_json({"type": "audio.started", "playback_id": "new"})
        assert io._estimated_played_ms() == 0
        await io.send_bytes(b"\x00\x10" * 16000)
        now += 0.05
        io._confirm_playback_mark(old_mark)
        finished = json.loads((await asyncio.wait_for(io.receive(), timeout=2))["text"])
        assert finished["playback_id"] == "old"
        assert finished["status"] == "finished"
        assert io.playing

        await io.send_json({"type": "audio.interrupted", "playback_id": "new"})
        cleared = json.loads((await asyncio.wait_for(io.receive(), timeout=2))["text"])
        assert cleared["playback_id"] == "new"
        assert cleared["status"] == "cleared"
        assert cleared["played_ms"] == 50
        assert "position_ms" not in cleared

    asyncio.run(run())


def test_carrier_clear_ack_wakes_a_blocked_receive():
    import asyncio

    async def run():
        socket = _MarkSocket()
        io = _media_io(socket)
        await io.send_json({"type": "audio.started", "playback_id": "pb7"})

        reader = asyncio.create_task(io.receive())
        await asyncio.sleep(0)
        await io.send_json({"type": "audio.interrupted", "playback_id": "pb7"})
        message = await asyncio.wait_for(reader, timeout=2)
        ack = json.loads(message["text"])
        assert ack["playback_id"] == "pb7"
        assert ack["status"] == "cleared"

        # The in-flight websocket read survives the ack wake-up.
        await socket.incoming.put(
            {
                "type": "websocket.receive",
                "text": json.dumps({"event": "stop"}),
            }
        )
        message = await asyncio.wait_for(io.receive(), timeout=2)
        assert json.loads(message["text"]) == {"type": "end"}

    asyncio.run(run())


def test_carrier_ignores_a_mark_for_an_unknown_reply():
    import asyncio

    async def run():
        socket = _MarkSocket()
        io = _media_io(socket)
        await io.send_json({"type": "audio.started", "playback_id": "pb6"})
        await io.send_bytes(b"\x00\x10" * 1600)
        await io.send_json({"type": "audio.completed", "playback_id": "pb6"})
        assert io._drain_mark is not None

        io._confirm_playback_mark({"name": "oneone.playback.999"})
        assert io._drain_mark is not None
        assert len(io._pending_acks) == 0

        pending = io._drain_mark
        io._confirm_playback_mark({"name": pending.name})
        assert io._drain_mark is None
        assert io._pending_acks[-1]["playback_id"] == "pb6"

    asyncio.run(run())


def test_playback_drain_timeout_tracks_queued_audio():
    import asyncio

    async def run():
        socket = _MarkSocket()
        io = _media_io(socket)
        await io.send_json({"type": "audio.started"})
        await io.send_bytes(b"\x00\x10" * 32000)  # Two seconds at 16 kHz mono PCM16.
        await io.send_json({"type": "audio.completed"})
        assert io.playback_drain_timeout_seconds >= 7

    asyncio.run(run())


def test_carrier_records_send_to_mark_for_a_normal_drain():
    import asyncio

    async def run():
        socket = _MarkSocket()
        io = _media_io(socket)
        await io.send_json({"type": "audio.started", "playback_id": "pb4"})
        await io.send_bytes(b"\x00\x10" * 1600)
        await io.send_json({"type": "audio.completed", "playback_id": "pb4"})
        mark = socket.sent[-1]
        io._confirm_playback_mark(mark["mark"])
        assert io.last_mark_outcome == "drained"
        assert io.last_send_to_mark_ms is not None and io.last_send_to_mark_ms >= 0

    asyncio.run(run())


def test_carrier_marks_a_post_clear_release_as_after_clear():
    import asyncio

    async def run():
        socket = _MarkSocket()
        io = _media_io(socket)
        await io.send_json({"type": "audio.started", "playback_id": "pb5"})
        await io.send_bytes(b"\x00\x10" * 1600)
        await io.send_json({"type": "audio.completed", "playback_id": "pb5"})
        await io.send_json({"type": "audio.interrupted", "playback_id": "pb5"})
        assert io.last_mark_outcome == "after_clear"
        assert io._drain_mark is None

    asyncio.run(run())


def test_carrier_marks_a_drain_timeout(monkeypatch):
    import asyncio

    monkeypatch.setattr(carrier_media, "PLAYBACK_DRAIN_MARGIN_SECONDS", 0.1)

    async def run():
        socket = _MarkSocket()
        io = _media_io(socket)
        await io.send_json({"type": "audio.started", "playback_id": "pb6"})
        await io.send_bytes(b"\x00\x10" * 1600)
        await io.send_json({"type": "audio.completed", "playback_id": "pb6"})
        # No mark echo arrives: the bounded drain wait records a timeout.
        await asyncio.wait_for(io._await_playback_drain(), timeout=2)
        assert io.last_mark_outcome == "timeout"

    asyncio.run(run())


def test_carrier_mark_records_outcome_counter_and_duration():
    import asyncio

    from app import voice_playback_metrics

    reader = InMemoryMetricReader()
    telemetry.reset_telemetry_for_tests()
    telemetry.configure_telemetry(
        service_name="oneone-api",
        environment="test",
        version="1",
        instance_id="pid-1",
        settings=get_settings(),
        metric_reader=reader,
    )
    voice_playback_metrics._reset_for_tests()

    async def run():
        socket = _MarkSocket()
        io = _media_io(socket)
        await io.send_json({"type": "audio.started", "playback_id": "pb7"})
        await io.send_bytes(b"\x00\x10" * 1600)
        await io.send_json({"type": "audio.completed", "playback_id": "pb7"})
        mark = socket.sent[-1]
        io._confirm_playback_mark(mark["mark"])

    asyncio.run(run())

    metrics = _metrics_by_name(reader)
    marks = metrics["voice.carrier.marks"]
    mark_outcomes = {dict(point.attributes).get("outcome") for point in marks.data_points}
    assert "drained" in mark_outcomes
    duration = metrics["voice.carrier.mark.duration"]
    assert duration.data_points[0].sum >= 0


# ---------------------------------------------------------------------------
# Transfer
# ---------------------------------------------------------------------------


def _mock_transfer_redirect(monkeypatch, *, http_status=200, before_response=None, timeout=False):
    sent = []

    class FakeClient:
        def __init__(self, **_kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def post(self, url, data=None, auth=None):
            assert url.startswith("https://api.twilio.com/")
            assert auth == (ACCOUNT_SID, AUTH_TOKEN)
            dial = ElementTree.fromstring(data["Twiml"]).find("Dial")
            assert dial is not None and dial.get("method") == "POST"
            assert dial.findtext("Number") == "+14155550111"
            action = dial.get("action")
            assert action.startswith(f"{BASE_URL}/api/v1/telephony/twilio/transfer-result/xfer_")
            sent.append(action)
            if before_response is not None:
                before_response(action)
            if timeout:
                raise httpx.ReadTimeout("fixture timeout")
            return SimpleNamespace(status_code=http_status)

    monkeypatch.setattr("httpx.Client", FakeClient)
    return sent


def _request_transfer(client, call_id):
    return client.post(
        f"/api/v1/telephony/calls/{call_id}/transfer",
        json={"to_number": "+14155550111", "fallback_message": "Sorry <support> & team.\u0000"},
    )


def _transfer_callback(client, action_url, *, parent="CA_transfer", valid_signature=True, **facts):
    form = {
        "AccountSid": ACCOUNT_SID,
        "CallSid": parent,
        "DialCallSid": "CA_child",
        **facts,
    }
    signature = twilio_signature(AUTH_TOKEN, action_url, form) if valid_signature else "bad"
    return client.post(
        action_url.removeprefix(BASE_URL), data=form, headers={"X-Twilio-Signature": signature}
    )


def test_transfer_acknowledgement_is_pending_and_operator_retry_does_not_redial(
    client, engine, twilio_number, published_media_agent, media_settings, monkeypatch
):
    result, _ = _create_bound_call(engine, twilio_number, call_sid="CA_transfer")
    sent = _mock_transfer_redirect(monkeypatch)

    response = _request_transfer(client, result.call.id)
    assert response.status_code == 200, response.text
    call = response.json()
    assert call["status"] == "in_progress" and call["ended_at"] is None
    assert call["outcome"] != "Transferred"
    assert call["transfer"]["status"] == "pending"
    assert not call["transfer"]["callback_received"]
    assert call["transfer"]["id"] == sent[0].rsplit("/", 1)[-1]
    assert "fallback_message" not in call["transfer"]
    rejected = _request_transfer(client, result.call.id)
    assert rejected.status_code == 409 and len(sent) == 1


@pytest.mark.parametrize(
    ("provider_status", "dial_bridged", "outcome", "fallback"),
    [
        ("completed", "true", "bridged", False),
        ("completed", "false", "unknown", False),
        ("no-answer", "false", "no_answer", True),
        ("busy", "false", "busy", True),
        ("failed", "false", "failed", True),
        ("canceled", "false", "unknown", False),
    ],
)
def test_signed_transfer_result_and_replay(
    client, engine, twilio_number, published_media_agent, media_settings, monkeypatch,
    provider_status, dial_bridged, outcome, fallback,
):
    result, _ = _create_bound_call(engine, twilio_number, call_sid="CA_transfer")
    sent = _mock_transfer_redirect(monkeypatch)
    assert _request_transfer(client, result.call.id).status_code == 200
    reply = _transfer_callback(
        client, sent[0], DialCallStatus=provider_status, DialBridged=dial_bridged
    )
    assert reply.status_code == 200, reply.text
    twiml = ElementTree.fromstring(reply.content)
    assert twiml.find("Hangup") is not None
    assert twiml.findtext("Say") == ("Sorry <support> & team." if fallback else None)

    # Duplicates and contradictory late data for this attempt cannot rewrite the
    # first signed result or choose a different response.
    replay = _transfer_callback(
        client, sent[0], DialCallStatus="busy" if provider_status == "completed" else "completed"
    )
    assert replay.content == reply.content and len(sent) == 1
    detail = client.get(f"/api/v1/telephony/calls/{result.call.id}").json()
    assert detail["transfer"]["status"] == outcome
    assert detail["transfer"]["callback_received"] is True
    assert detail["status"] == "in_progress"


def test_transfer_result_rejects_bad_signature_and_unbound_call_or_attempt(
    client, engine, twilio_number, published_media_agent, media_settings, monkeypatch
):
    result, _ = _create_bound_call(engine, twilio_number, call_sid="CA_transfer")
    _create_bound_call(engine, twilio_number, call_sid="CA_different")
    sent = _mock_transfer_redirect(monkeypatch)
    assert _request_transfer(client, result.call.id).status_code == 200
    assert _transfer_callback(
        client, sent[0], valid_signature=False, DialCallStatus="completed"
    ).status_code == 403
    assert _transfer_callback(
        client, sent[0], parent="CA_different", DialCallStatus="completed"
    ).status_code == 403
    other_account = "AC" + "8" * 32
    other_token = "synthetic-other-workspace-secret"
    with Session(engine) as session:
        session.add(CarrierConnection(
            id="cc_other_transfer",
            workspace_id="ws_acme",
            provider="Twilio",
            name="Other Twilio",
            account_ref=other_account,
            credentials_encrypted=encrypt_secret(other_token),
            status="verified",
        ))
        session.commit()
    foreign_params = {
        "AccountSid": other_account, "CallSid": "CA_transfer", "DialCallStatus": "completed",
    }
    other_signature = twilio_signature(other_token, sent[0], foreign_params)
    assert client.post(
        sent[0].removeprefix(BASE_URL),
        data=foreign_params,
        headers={"X-Twilio-Signature": other_signature},
    ).status_code == 403
    wrong_attempt = sent[0].rsplit("/", 1)[0] + "/xfer_" + "0" * 32
    assert _transfer_callback(client, wrong_attempt, DialCallStatus="completed").status_code == 403
    call = client.get(f"/api/v1/telephony/calls/{result.call.id}").json()
    assert call["transfer"]["status"] == "pending"


@pytest.mark.parametrize(("http_status", "timeout", "status"), [
    (400, False, "failed"), (500, False, "unknown"), (200, True, "unknown"),
])
def test_transfer_outbound_failure_does_not_hang_up_or_retry(
    client, engine, twilio_number, published_media_agent, media_settings, monkeypatch,
    http_status, timeout, status,
):
    result, _ = _create_bound_call(engine, twilio_number, call_sid="CA_transfer")
    sent = _mock_transfer_redirect(monkeypatch, http_status=http_status, timeout=timeout)
    response = _request_transfer(client, result.call.id)
    assert response.status_code == 200, response.text
    assert response.json()["transfer"]["status"] == status
    assert response.json()["status"] == "in_progress"
    assert len(sent) == 1


def test_transfer_callback_can_win_race_with_ambiguous_api_response(
    client, engine, twilio_number, published_media_agent, media_settings, monkeypatch,
):
    result, _ = _create_bound_call(engine, twilio_number, call_sid="CA_transfer")

    def on_early_event(action):
        assert _transfer_callback(
            client, action, DialCallStatus="completed", DialBridged="true"
        ).status_code == 200

    sent = _mock_transfer_redirect(monkeypatch, http_status=500, before_response=on_early_event)
    response = _request_transfer(client, result.call.id)
    assert response.status_code == 200, response.text
    assert response.json()["transfer"]["status"] == "bridged"
    assert response.json()["transfer"]["callback_received"] is True
    assert len(sent) == 1


def test_parent_end_leaves_unknown_until_signed_destination_result(
    client, engine, twilio_number, published_media_agent, media_settings, monkeypatch,
):
    result, _ = _create_bound_call(engine, twilio_number, call_sid="CA_transfer")
    sent = _mock_transfer_redirect(monkeypatch)
    assert _request_transfer(client, result.call.id).status_code == 200
    status_path = "/api/v1/telephony/twilio/status"
    form = {"CallSid": "CA_transfer", "AccountSid": ACCOUNT_SID, "CallStatus": "completed"}
    signature = twilio_signature(AUTH_TOKEN, BASE_URL + status_path, form)
    ended = client.post(status_path, data=form, headers={"X-Twilio-Signature": signature})
    assert ended.status_code == 204
    path = f"/api/v1/telephony/calls/{result.call.id}"
    assert client.get(path).json()["transfer"]["status"] == "unknown"
    assert _transfer_callback(client, sent[0], DialCallStatus="completed").status_code == 200
    completed = client.get(path).json()
    assert completed["transfer"]["status"] == "bridged"
    assert completed["status"] == "completed"


def test_old_pending_transfer_is_unknown_and_can_only_resolve_from_evidence(
    client, engine, twilio_number, published_media_agent, media_settings, monkeypatch,
):
    result, _ = _create_bound_call(engine, twilio_number, call_sid="CA_transfer")
    sent = _mock_transfer_redirect(monkeypatch)
    assert _request_transfer(client, result.call.id).status_code == 200
    with Session(engine) as session:
        call = session.get(Call, result.call.id)
        call.transfer_state = {
            **call.transfer_state,
            "requested_at": (datetime.now(UTC) - timedelta(minutes=6)).isoformat(),
        }
        session.add(call)
        session.commit()
    path = f"/api/v1/telephony/calls/{result.call.id}"
    assert client.get(path).json()["transfer"]["status"] == "unknown"
    assert _request_transfer(client, result.call.id).status_code == 409 and len(sent) == 1
    assert _transfer_callback(
        client, sent[0], DialCallStatus="completed", DialBridged="true"
    ).status_code == 200
    assert client.get(path).json()["transfer"]["status"] == "bridged"


def _active_transfer_target(engine, media_settings, token):
    claims = verify_media_token(carrier_media.media_secret(media_settings), token)
    return carrier_media.resolve_media_target(engine, claims, stream_sid="MZ_transfer")


def test_transfer_media_detach_does_not_end_parent_before_signed_status(
    client, engine, twilio_number, published_media_agent, media_settings, monkeypatch,
):
    result, token = _create_bound_call(engine, twilio_number, call_sid="CA_transfer")
    target = _active_transfer_target(engine, media_settings, token)

    def detach(_action):
        carrier_media.finalize_carrier_call(engine, target, outcome="disconnected")

    sent = _mock_transfer_redirect(monkeypatch, before_response=detach)
    response = _request_transfer(client, result.call.id)
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "in_progress"
    assert response.json()["ended_at"] is None
    with Session(engine) as session:
        runtime = session.get(RuntimeSession, target.session_id)
        assert runtime.status == "ended"

    path = f"/api/v1/telephony/calls/{result.call.id}"
    assert _transfer_callback(
        client, sent[0], DialCallStatus="completed", DialBridged="true"
    ).status_code == 200
    bridged = client.get(path).json()
    assert bridged["transfer"]["status"] == "bridged"
    assert bridged["status"] == "in_progress"

    status_path = "/api/v1/telephony/twilio/status"
    form = {
        "CallSid": "CA_transfer", "AccountSid": ACCOUNT_SID, "CallStatus": "completed",
        "CallDuration": "93",
    }
    signature = twilio_signature(AUTH_TOKEN, BASE_URL + status_path, form)
    assert client.post(
        status_path, data=form, headers={"X-Twilio-Signature": signature}
    ).status_code == 204
    finished = client.get(path).json()
    assert finished["status"] == "completed"
    assert finished["duration_sec"] == 93
    assert finished["outcome"] == "Completed"
    assert finished["transfer"]["status"] == "bridged"


@pytest.mark.parametrize("detach_before_response", [True, False])
def test_rejected_transfer_preserves_normal_media_finalization(
    client, engine, twilio_number, published_media_agent, media_settings, monkeypatch,
    detach_before_response,
):
    result, token = _create_bound_call(engine, twilio_number, call_sid="CA_transfer")
    target = _active_transfer_target(engine, media_settings, token)

    def detach(_action=None):
        carrier_media.finalize_carrier_call(engine, target, outcome="disconnected")

    _mock_transfer_redirect(
        monkeypatch, http_status=400, before_response=detach if detach_before_response else None
    )
    response = _request_transfer(client, result.call.id)
    assert response.status_code == 200, response.text
    if not detach_before_response:
        assert response.json()["status"] == "in_progress"
        detach()
    finished = client.get(f"/api/v1/telephony/calls/{result.call.id}").json()
    assert finished["status"] == "completed"
    assert finished["ended_at"] is not None
    assert finished["outcome"] == "disconnected"
    assert finished["transfer"]["status"] == "failed"


# ---------------------------------------------------------------------------
# License admission, capacity and single-session linkage
# ---------------------------------------------------------------------------


def test_license_expiry_after_admission_does_not_block_media(
    engine, twilio_number, published_media_agent, media_settings, monkeypatch
):
    """A call admitted while licensed may connect after entitlement expiry."""

    secret = media_settings.voice_worker_secret or media_settings.secret_key
    result, token = _create_bound_call(engine, twilio_number, call_sid="CA_expiry")
    claims = verify_media_token(secret, token)
    deadline = datetime.now(UTC) + timedelta(seconds=900)
    with Session(engine) as session:
        runtime = session.get(RuntimeSession, result.call.runtime_session_id)
        runtime.admission_expires_at = datetime.now(UTC) - timedelta(hours=1)
        runtime.session_deadline_at = deadline
        session.add(runtime)
        session.commit()
        session.refresh(runtime)

    # Entitlement expiry is not re-evaluated for an already admitted session.
    monkeypatch.setenv("ONEONE_LICENSE_DEV_MODE", "false")
    get_settings.cache_clear()
    target = carrier_media.resolve_media_target(engine, claims, stream_sid="M_after_expiry")
    assert target.session_id == result.call.runtime_session_id
    with Session(engine) as session:
        runtime = session.get(RuntimeSession, result.call.runtime_session_id)
        assert runtime.status == "active"
        assert runtime.session_deadline_at is not None
        assert int(as_utc(runtime.session_deadline_at).timestamp()) == int(deadline.timestamp())


def test_media_connection_does_not_create_a_session(
    client: TestClient, engine, twilio_number, published_media_agent, media_settings, monkeypatch
):
    result, token = _create_bound_call(engine, twilio_number, call_sid="CA_no_new_session")

    def fake_speech_config(*_args, **_kwargs):
        return {"key": "k", "voice": "v"}

    async def fake_stream(io, _engine, _session_id, _workspace_id, _config, **kwargs):
        await io.receive()
        await io.send_json({"type": "session.ended", "session": {"status": "ended"}})

    monkeypatch.setattr(carrier_media, "speech_config", fake_speech_config)
    monkeypatch.setattr(carrier_media, "stream_deepgram", fake_stream)
    with Session(engine) as session:
        before = len(session.exec(select(RuntimeSession)).all())
    with client.websocket_connect(STREAM_PATH, headers=_media_headers()) as ws:
        ws.send_json(_start_message(token, call_sid="CA_no_new_session", call_id=result.call.id))
        ws.send_json(
            {
                "event": "media",
                "media": {"track": "inbound", "payload": base64.b64encode(b"\xff" * 160).decode()},
            }
        )
        while True:
            try:
                ws.receive_json()
            except Exception:
                break
    with Session(engine) as session:
        after = len(session.exec(select(RuntimeSession)).all())
        call = session.get(Call, result.call.id)
    assert after == before
    assert call.runtime_session_id == result.call.runtime_session_id


def test_carrier_sessions_share_workspace_and_installation_capacity():
    from app.voice_registry import (
        VoiceAdmissionError,
        admit_voice_session,
        register_worker,
        reset_local_voice_registry,
    )

    reset_local_voice_registry()
    try:
        register_worker("worker_a", "ws://worker-a/internal/voice", 10)
        # One browser session and one carrier session share the workspace limit.
        admit_voice_session(
            "rt_browser", WORKSPACE_ID, workspace_limit=2, installation_limit=10, lease_seconds=20
        )
        admit_voice_session(
            "rt_carrier", WORKSPACE_ID, workspace_limit=2, installation_limit=10, lease_seconds=20
        )
        with pytest.raises(VoiceAdmissionError, match="workspace_capacity"):
            admit_voice_session(
                "rt_carrier_2",
                WORKSPACE_ID,
                workspace_limit=2,
                installation_limit=10,
                lease_seconds=20,
            )
        # A duplicate owner for the same runtime session is rejected outright.
        with pytest.raises(VoiceAdmissionError, match="already_owned"):
            admit_voice_session(
                "rt_carrier",
                WORKSPACE_ID,
                workspace_limit=2,
                installation_limit=10,
                lease_seconds=20,
            )
        # The installation ceiling also spans workspaces.
        admit_voice_session(
            "rt_other_1", "ws_acme", workspace_limit=2, installation_limit=3, lease_seconds=20
        )
        with pytest.raises(VoiceAdmissionError, match="installation_capacity"):
            admit_voice_session(
                "rt_other_2", "ws_other", workspace_limit=2, installation_limit=3, lease_seconds=20
            )
    finally:
        reset_local_voice_registry()


def test_outbound_dial_binds_one_runtime_session(
    client: TestClient, engine, twilio_number, published_media_agent, media_settings, monkeypatch
):
    from app.carrier import DialResult
    from app.models import Agent

    monkeypatch.setattr(
        "app.api.routes.telephony.place_outbound_call",
        lambda number, to_number, agent_id=None, credentials=None, call_id=None: DialResult(
            provider_call_id="CA_outbound_media",
            from_number=number.number,
            to_number=to_number,
            account_sid=ACCOUNT_SID,
        ),
    )
    response = client.post(
        "/api/v1/telephony/numbers/pn_01/test-call",
        json={"to_number": "+14155550188"},
    )
    assert response.status_code == 201, response.text
    call_id = response.json()["id"]
    with TenantSession(engine, workspace_id=WORKSPACE_ID) as session:
        call = session.get(Call, call_id)
        assert call is not None
        assert call.runtime_session_id
        runtime = session.get(RuntimeSession, call.runtime_session_id)
        assert runtime is not None
        assert runtime.status == "active"
        assert runtime.channel == "Phone"
        assert runtime.conversation_id == call.conversation_id
        agent = session.get(Agent, runtime.agent_id)
        # The conversation inherits the same agent and its persisted release.
        assert agent is not None
        assert runtime.release_id


def test_outbound_twilio_dial_defaults_to_carrier_voice_url(
    engine, twilio_number, media_settings, monkeypatch
):
    from app.carrier import _twilio_dial
    from app.models import PhoneNumber

    captured: dict[str, Any] = {}

    class FakeResponse:
        status_code = 201

        @staticmethod
        def json():
            return {"sid": "CA_outbound_default", "account_sid": ACCOUNT_SID}

    class FakeClient:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def post(self, url, data=None, auth=None):
            captured["url"] = url
            captured["data"] = data or []
            return FakeResponse()

    monkeypatch.setattr("app.carrier._twilio_client", lambda *a, **k: FakeClient())
    with Session(engine) as session:
        number = session.get(PhoneNumber, "pn_01")
        assert number is not None
        result = _twilio_dial(
            number,
            "+14155550188",
            twilio_number["credentials"],
            call_id="call_outbound_default",
        )
    assert result.provider_call_id == "CA_outbound_default"
    url = dict(captured["data"])["Url"]
    assert url == f"{BASE_URL}/api/v1/telephony/twilio/voice?call_id=call_outbound_default"


# ---------------------------------------------------------------------------
# Conversation execution through the shared engine
# ---------------------------------------------------------------------------


def test_carrier_conversation_pins_release_and_executes_tools(
    client: TestClient, engine, twilio_number, published_media_agent, media_settings, monkeypatch
):
    """The call's single session runs the pinned release, knowledge and tools."""

    from app.models import Agent, AgentWorkflow
    from app.publication import capture_config

    workflow = {
        "nodes": [
            {"id": "trigger_1", "kind": "trigger", "title": "Start", "config": {}},
            {
                "id": "agent_1",
                "kind": "agent",
                "title": "Collect stay dates",
                "config": {"instructions": "Ask for check-in and check-out dates."},
            },
            {
                "id": "agent_2",
                "kind": "agent",
                "title": "Confirm booking",
                "config": {"instructions": "Read the booking back to the caller."},
            },
            {
                "id": "end_1",
                "kind": "end",
                "title": "Close",
                "config": {"message": "Thank you for calling."},
            },
        ],
        "edges": [
            {"id": "e1", "from": "trigger_1", "to": "agent_1"},
            {"id": "e2", "from": "agent_1", "to": "agent_2"},
            {"id": "e3", "from": "agent_2", "to": "end_1"},
        ],
    }
    with TenantSession(engine, workspace_id=WORKSPACE_ID) as session:
        agent = session.get(Agent, AGENT_ID)
        assert agent is not None
        session.add(
            AgentWorkflow(
                id="wf_media",
                workspace_id=WORKSPACE_ID,
                agent_id=AGENT_ID,
                nodes=workflow["nodes"],
                edges=workflow["edges"],
                updated_by="usr_inni",
            )
        )
        session.commit()
        snapshot = capture_config(session, agent)
        session.add(
            AgentRelease(
                id="rel_media_wf",
                workspace_id=WORKSPACE_ID,
                agent_id=AGENT_ID,
                label="media workflow",
                digest="1" * 64,
                snapshot=snapshot,
                created_by="usr_inni",
            )
        )
        session.commit()
        publication = session.exec(
            select(AgentPublication).where(AgentPublication.agent_id == AGENT_ID)
        ).first()
        assert publication is not None
        publication.release_id = "rel_media_wf"
        session.add(publication)
        session.commit()

    prompts: list[str] = []

    def fake_completion(payload, settings=None, on_delta=None):
        prompts.append(payload["messages"][0]["content"])
        last = payload["messages"][-1]
        role = last.get("role")
        text = str(last.get("content", "")).lower()
        if role == "user" and "human" in text:
            return {
                "content": "",
                "tool_calls": [
                    {
                        "id": "tc_media",
                        "type": "function",
                        "function": {"name": "transfer_to_human", "arguments": "{}"},
                    }
                ],
            }
        if role == "tool":
            return {"content": "I'm connecting you with a human teammate now."}
        if on_delta:
            on_delta("The cancellation ")
            on_delta("policy allows 48 hours.")
        return {"content": "The cancellation policy allows 48 hours."}

    monkeypatch.setattr("app.runtime._post_completion", fake_completion)
    result, _token = _create_bound_call(engine, twilio_number, call_sid="CA_conversation")
    with TenantSession(engine, workspace_id=WORKSPACE_ID) as session:
        runtime = session.get(RuntimeSession, result.call.runtime_session_id)
        conversation_id = runtime.conversation_id
        assert runtime.release_id == "rel_media_wf"
        assert runtime.execution_snapshot["workflow"]["nodes"]
        assert runtime.agent_id == AGENT_ID
    assert result.call.conversation_id == conversation_id

    from app.core.config import Settings

    provider_settings = Settings(
        llm_base_url="http://127.0.0.1:1",
        llm_model="oneone-test-model",
        llm_api_key="provider-key",
        allow_installation_llm=True,
    )
    monkeypatch.setattr("app.runtime.get_settings", lambda: provider_settings)

    first = client.post(
        f"/api/v1/runtime/sessions/{result.call.runtime_session_id}/messages",
        json={"text": "Can I cancel my reservation inside 48 hours?"},
    )
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["citations"]
    assert body["citations"][0]["document_id"] == "doc_cancellation"
    assert "Collect stay dates" in prompts[0]
    assert "Ask for check-in and check-out dates." in prompts[0]

    second = client.post(
        f"/api/v1/runtime/sessions/{result.call.runtime_session_id}/messages",
        json={"text": "I need to speak with a human, please."},
    )
    assert second.status_code == 200, second.text
    assert second.json()["tool_calls"][0]["name"] == "transfer_to_human"
    assert "Confirm booking" in prompts[-1]

    with TenantSession(engine, workspace_id=WORKSPACE_ID) as session:
        from app.models import Conversation

        conversation = session.get(Conversation, conversation_id)
        assert conversation is not None
        roles = [item.get("role") for item in conversation.transcript]
        assert "user" in roles and "agent" in roles and "tool" in roles
        call = session.get(Call, result.call.id)
        assert call.conversation_id == conversation.id
        assert call.runtime_session_id == result.call.runtime_session_id


# ---------------------------------------------------------------------------
# Diagnostics
# ---------------------------------------------------------------------------


def test_diagnostics_validate_carrier_media_configuration(media_settings):
    from app.core.config import Settings
    from app.diagnostics.checks import DiagnosticContext, check_optional_integrations
    from app.diagnostics.redaction import SecretRedactor

    settings = Settings(
        telephony_media_url="https://not-a-websocket-url",
        telephony_public_base_url=BASE_URL,
        voice_worker_secret="diagnostics-media-secret",
    )
    context = DiagnosticContext(
        settings=settings,
        redactor=SecretRedactor.from_settings(settings),
        timeout=1,
    )
    result = check_optional_integrations(context)
    assert result.status == "failed"
    assert "ws(s)" in result.summary
    assert result.details["telephony_media_signing_secret_present"] is True
    assert result.details["telephony_media_token_ttl_seconds"] > 0
    assert "diagnostics-media-secret" not in str(result.details)


# ---------------------------------------------------------------------------
# Failure cleanup and cross-workspace rejection
# ---------------------------------------------------------------------------


def test_carrier_stream_relay_failure_finalizes_state(
    client: TestClient, engine, twilio_number, published_media_agent, media_settings, monkeypatch
):
    result, token = _create_bound_call(engine, twilio_number, call_sid="CA_relay_fail")
    monkeypatch.setenv("ONEONE_VOICE_WORKER_ENABLED", "true")
    get_settings.cache_clear()

    async def broken_relay(*_args, **_kwargs):
        raise RuntimeError("gateway lost")

    monkeypatch.setattr(carrier_media, "relay_voice_session", broken_relay)
    with client.websocket_connect(STREAM_PATH, headers=_media_headers()) as ws:
        ws.send_json(_start_message(token, call_sid="CA_relay_fail", call_id=result.call.id))
        while True:
            try:
                ws.receive_json()
            except Exception:
                break
    with Session(engine) as session:
        call = session.get(Call, result.call.id)
        runtime = session.get(RuntimeSession, result.call.runtime_session_id)
    assert call.status == "completed"
    assert call.ended_at is not None
    assert runtime.status == "ended"
    evidence = client.get(f"/api/v1/telephony/calls/{call.id}").json()["voice_startup"]
    assert evidence["state"] == "answered"
    assert evidence["carrier_answered_at"]
    assert evidence["voice_agent_ready_at"] is None


def test_media_handshake_timeout_keeps_startup_unobserved(
    client, engine, twilio_number, published_media_agent, media_settings, monkeypatch
):
    result, _ = _create_bound_call(engine, twilio_number, call_sid="CA_no_start")
    original_start = carrier_media._await_start

    async def quick_fixture_timeout(socket):
        return await original_start(socket, timeout_seconds=0.01)

    def unexpected_provider(*_args):
        raise AssertionError("No provider should be invoked without media Start")

    monkeypatch.setattr(carrier_media, "_await_start", quick_fixture_timeout)
    monkeypatch.setattr(carrier_media, "speech_config", unexpected_provider)
    with client.websocket_connect(STREAM_PATH, headers=_media_headers()) as ws:
        assert "timed out" in ws.receive_json()["detail"]
    evidence = client.get(f"/api/v1/telephony/calls/{result.call.id}").json()["voice_startup"]
    assert evidence["state"] == "unobserved"
    assert all(evidence[key] is None for key in (
        "carrier_answered_at", "carrier_unanswered_at", "voice_agent_ready_at"
    ))


def test_late_audio_ready_cannot_add_agent_startup_after_carrier_terminal(
    client, engine, twilio_number, published_media_agent, media_settings, monkeypatch
):
    sid = "CA_late_ready"
    result, token = _create_bound_call(engine, twilio_number, call_sid=sid)
    started = threading.Event()

    async def fake_stream(io, *_args, **_kwargs):
        started.set()
        assert (await io.receive())["bytes"]
        await io.send_json({"type": "audio.ready", "format": "pcm16", "sample_rate": 16000})

    monkeypatch.setattr(carrier_media, "speech_config", lambda *_args: {"key": "test"})
    monkeypatch.setattr(carrier_media, "stream_deepgram", fake_stream)
    carrier_path = "/api/v1/telephony/twilio/status"
    terminal = {"AccountSid": ACCOUNT_SID, "CallSid": sid, "CallStatus": "completed"}
    signature = twilio_signature(AUTH_TOKEN, BASE_URL + carrier_path, terminal)
    inbound = base64.b64encode(b"\xff" * 160).decode("ascii")
    with client.websocket_connect(STREAM_PATH, headers=_media_headers()) as ws:
        ws.send_json(_start_message(token, call_sid=sid, call_id=result.call.id))
        assert started.wait(3), "did not reach authorized voice stream"
        response = client.post(
            carrier_path, data=terminal, headers={"X-Twilio-Signature": signature}
        )
        assert response.status_code == 204
        ws.send_json({"event": "media", "media": {"track": "inbound", "payload": inbound}})
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
        assert closed.value.code == 1000

    summary = client.get(f"/api/v1/telephony/calls/{result.call.id}").json()
    assert summary["status"] == "completed"
    assert summary["voice_startup"]["state"] == "answered"
    assert summary["voice_startup"]["voice_agent_ready_at"] is None


def test_carrier_stream_rejects_cross_workspace_token(
    client: TestClient, engine, twilio_number, published_media_agent, media_settings
):
    result, _token = _create_bound_call(engine, twilio_number, call_sid="CA_cross_ws")
    secret = media_settings.voice_worker_secret or media_settings.secret_key
    forged = mint_media_token(
        secret,
        call_id=result.call.id,
        session_id=result.call.runtime_session_id,
        workspace_id="ws_acme",
        account_sid=ACCOUNT_SID,
        call_sid="CA_cross_ws",
        phone_number_id="pn_01",
        release_id="",
        generation=0,
        ttl_seconds=120,
    )
    with client.websocket_connect(STREAM_PATH, headers=_media_headers()) as ws:
        ws.send_json(_start_message(forged, call_sid="CA_cross_ws", call_id=result.call.id))
        payload = ws.receive_json()
    assert payload["type"] == "error"
    report = client.get(f"/api/v1/telephony/calls/{result.call.id}").json()["voice_startup"]
    assert report["state"] == "unobserved"


def test_unsigned_twiml_cannot_issue_media_token(
    client, engine, twilio_number, published_media_agent, media_settings
):
    result, _ = _create_bound_call(engine, twilio_number, call_sid="CA_unsigned")
    response = client.get("/api/v1/telephony/twilio/voice", params={"call_id": result.call.id})
    assert response.status_code == 403
    assert "<Stream" not in response.text


def test_signed_twiml_requires_matching_call(
    client, engine, twilio_number, published_media_agent, media_settings
):
    result, _ = _create_bound_call(engine, twilio_number, call_sid="CA_signed")
    path = "/api/v1/telephony/twilio/voice?call_id=" + result.call.id
    params = {"AccountSid": ACCOUNT_SID, "CallSid": "CA_signed"}
    value = BASE_URL + path + "".join(key + params[key] for key in sorted(params))
    signature = base64.b64encode(
        hmac.new(AUTH_TOKEN.encode(), value.encode(), hashlib.sha1).digest()
    ).decode()
    response = client.post(path, data=params, headers={"x-twilio-signature": signature})
    assert response.status_code == 200
    assert "<Stream" in response.text


def test_unsigned_websocket_cannot_execute_providers(
    client, engine, twilio_number, published_media_agent, media_settings, monkeypatch
):
    result, token = _create_bound_call(engine, twilio_number, call_sid="CA_no_signature")

    def forbidden(*args, **kwargs):
        raise AssertionError("Provider execution must not start")

    monkeypatch.setattr(carrier_media, "speech_config", forbidden)
    with client.websocket_connect(STREAM_PATH) as ws:
        ws.send_json(_start_message(token, call_sid="CA_no_signature", call_id=result.call.id))
        assert "signature" in ws.receive_json()["detail"].lower()
    with Session(engine) as session:
        assert session.get(RuntimeSession, result.call.runtime_session_id).status == "active"


def test_rejected_competing_connection_preserves_owner(
    client, engine, twilio_number, published_media_agent, media_settings, monkeypatch
):
    from app.voice_registry import VoiceAdmissionError

    result, _ = _create_bound_call(engine, twilio_number, call_sid="CA_owned")
    with Session(engine) as session:
        runtime = session.get(RuntimeSession, result.call.runtime_session_id)
        runtime.voice_generation = 1
        runtime.voice_worker_id = "live_worker"
        session.add(runtime)
        session.commit()
        token = carrier_media.media_twiml_for_session(
            media_settings, call=result.call, runtime=runtime
        )
        token = MEDIA_TOKEN_RE.search(token).group(1)
    monkeypatch.setenv("ONEONE_VOICE_WORKER_ENABLED", "true")
    get_settings.cache_clear()
    monkeypatch.setattr("app.voice_gateway.list_workers", lambda **kwargs: [])

    def reject(*args, **kwargs):
        raise VoiceAdmissionError("already_owned")

    monkeypatch.setattr("app.voice_gateway.admit_voice_session", reject)
    with client.websocket_connect(STREAM_PATH, headers=_media_headers()) as ws:
        ws.send_json(_start_message(token, call_sid="CA_owned", call_id=result.call.id))
        while True:
            try:
                ws.receive_json()
            except Exception:
                break
    with Session(engine) as session:
        assert session.get(RuntimeSession, result.call.runtime_session_id).status == "active"
        assert session.get(Call, result.call.id).status == "in_progress"


def test_continuous_silent_packets_do_not_reset_speech_timer():
    import asyncio
    import time

    class SilentSocket:
        async def receive(self):
            return {
                "type": "websocket.receive",
                "text": json.dumps(
                    {
                        "event": "media",
                        "media": {"payload": base64.b64encode(b"\xff" * 160).decode()},
                    }
                ),
            }

        async def close(self, code=1000):
            pass

    io = carrier_media.TwilioMediaStreamIO(
        SilentSocket(),
        stream_sid="MZ",
        engine=None,
        target=carrier_media.MediaTarget(
            "call", "rt", "conv", WORKSPACE_ID, "CA", "MZ", "", 0, None
        ),
        sample_rate=16000,
        silence_timeout_seconds=1,
    )
    io.last_inbound_at = time.monotonic() - 5
    for _ in range(10):
        asyncio.run(io.receive())
    asyncio.run(carrier_media._monitor(io))
    assert io.silence_exceeded


def test_inbound_dedup_failure_rolls_back_runtime(
    engine, twilio_number, published_media_agent, media_settings
):
    from sqlalchemy import event
    from sqlalchemy.exc import IntegrityError

    from app.models import CarrierEvent, Conversation

    with Session(engine) as session:
        before = len(session.exec(select(RuntimeSession)).all())
        conversations = len(session.exec(select(Conversation)).all())

    def reject_event(session, *args):
        if any(isinstance(row, CarrierEvent) for row in session.new):
            raise IntegrityError("duplicate event", {}, Exception("duplicate"))

    event.listen(Session, "before_flush", reject_event)
    try:
        with pytest.raises(IntegrityError):
            _create_bound_call(engine, twilio_number, call_sid="CA_duplicate")
    finally:
        event.remove(Session, "before_flush", reject_event)
    with Session(engine) as session:
        assert len(session.exec(select(RuntimeSession)).all()) == before
        assert len(session.exec(select(Conversation)).all()) == conversations



def test_replaced_generation_cannot_finalize_live_call(
    engine, twilio_number, published_media_agent, media_settings
):
    result, token = _create_bound_call(engine, twilio_number, call_sid="CA_new_owner")
    claims = verify_media_token(carrier_media.media_secret(media_settings), token)
    target = carrier_media.resolve_media_target(engine, claims, stream_sid="MZ")
    with Session(engine) as session:
        runtime = session.get(RuntimeSession, target.session_id)
        runtime.voice_generation = 2
        runtime.voice_worker_id = "replacement"
        session.add(runtime)
        session.commit()
    observed = datetime.now(UTC)
    carrier_media.finalize_carrier_call(
        engine, target, outcome="stale", generation=1,
        carrier_connected_at=observed, voice_agent_ready_at=observed,
    )
    with Session(engine) as session:
        assert session.get(RuntimeSession, target.session_id).status == "active"
        call = session.get(Call, target.call_id)
        assert call.status == "in_progress"
        assert call.carrier_answered_at is None
        assert call.voice_agent_ready_at is None
    with pytest.raises(MediaAuthorizationError):
        carrier_media.resolve_media_target(engine, claims, stream_sid="MZ_old")


def test_signed_early_voice_request_reconciles_pending_sid(
    client, engine, twilio_number, published_media_agent, media_settings
):
    result, _ = _create_bound_call(engine, twilio_number, call_sid="CA_early")
    with Session(engine) as session:
        call = session.get(Call, result.call.id)
        call.provider_call_id = ""
        call.direction = "outbound"
        call.carrier_request_state = "pending"
        session.add(call)
        session.commit()
    path = "/api/v1/telephony/twilio/voice?call_id=" + result.call.id
    params = {"AccountSid": ACCOUNT_SID, "CallSid": "CA_early"}
    value = BASE_URL + path + "".join(key + params[key] for key in sorted(params))
    signature = base64.b64encode(
        hmac.new(AUTH_TOKEN.encode(), value.encode(), hashlib.sha1).digest()
    ).decode()
    response = client.post(path, data=params, headers={"x-twilio-signature": signature})
    assert response.status_code == 200
    assert "<Stream" in response.text
    with Session(engine) as session:
        assert session.get(Call, result.call.id).provider_call_id == "CA_early"


def test_phone_tail_is_flushed_before_the_playback_mark():
    import asyncio

    async def run():
        socket = _MarkSocket()
        io = _media_io(socket)
        await io.send_json({"type": "audio.started"})
        await io.send_bytes(b"\x00\x10" * 1600)
        media_before = [i for i, e in enumerate(socket.sent) if e["event"] == "media"]
        assert media_before, "reply audio was not queued"

        await io.send_json({"type": "audio.completed"})
        events = [e["event"] for e in socket.sent]
        # The encoder's group delay is drained as media, and only then the mark.
        assert events[-1] == "mark"
        last_media = max(i for i, e in enumerate(socket.sent) if e["event"] == "media")
        mark_index = next(i for i, e in enumerate(socket.sent) if e["event"] == "mark")
        assert last_media < mark_index
        assert io._pending_playback_seconds > 0

        # A stop discards the filter state so the next reply starts clean.
        await io.send_json({"type": "audio.interrupted"})
        assert io._encoder.flush() == b""

    asyncio.run(run())


def test_stopped_reply_leaves_no_residual_audio():
    import asyncio

    async def run():
        socket = _MarkSocket()
        io = _media_io(socket)
        await io.send_json({"type": "audio.started"})
        await io.send_bytes(b"\x00\x10" * 800)
        await io.send_json({"type": "audio.completed"})
        await io.send_json({"type": "audio.interrupted"})
        await io.send_json({"type": "audio.started"})
        await io.send_bytes(b"\x00\x10" * 800)
        # No tail from the interrupted reply can leak into the new one.
        assert io._encoder.flush() != b""

    asyncio.run(run())
