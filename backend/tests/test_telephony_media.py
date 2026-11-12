from __future__ import annotations

import base64
from typing import Any

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.telephony_media import mulaw_to_pcm16, pcm16_to_mulaw

MEDIA_URL = "/api/v1/telephony/twilio/media"
STREAM_SID = "MZ_test_stream"
LEGACY_TOKEN = "media-test-token"


@pytest.fixture(autouse=True)
def legacy_media_enabled(monkeypatch: pytest.MonkeyPatch):
    """Enable the gated legacy bridge for the media-protocol tests.

    The bridge is disabled by default in production, so these tests opt in with
    the explicit flag and a shared token. ``test_twilio_media_disabled_by_default``
    overrides this to prove the default-deny behavior.
    """

    from app.core.config import get_settings

    settings = get_settings().model_copy(
        update={
            "telephony_legacy_media_enabled": True,
            "telephony_media_token": LEGACY_TOKEN,
        }
    )
    monkeypatch.setattr("app.telephony_media.get_settings", lambda: settings)
    return settings


class FakePipeline:
    """Test double for LocalAudioPipeline; no audio is synthesized here."""

    instances: list[FakePipeline] = []

    def __init__(
        self,
        *,
        engine: Any,
        session_id: str,
        emit: Any,
        send_audio: Any,
    ) -> None:
        self.engine = engine
        self.session_id = session_id
        self.emit = emit
        self.send_audio = send_audio
        self.sample_rate = 16000
        self.pushed: list[bytes] = []
        self.said: list[str] = []
        self.started = False
        self.stop_calls = 0
        type(self).instances.append(self)

    async def start(self) -> None:
        self.started = True

    async def push_audio(self, audio: bytes) -> None:
        self.pushed.append(audio)

    async def push_text(self, text: str) -> None:
        pass

    async def say(self, text: str) -> None:
        self.said.append(text)

    async def stop(self) -> None:
        self.stop_calls += 1


@pytest.fixture()
def media_pipeline(monkeypatch: pytest.MonkeyPatch) -> type[FakePipeline]:
    FakePipeline.instances = []

    def factory(**kwargs: Any) -> FakePipeline:
        return FakePipeline(**kwargs)

    monkeypatch.setattr(
        "app.telephony_media.audio_available", lambda settings=None: True
    )
    monkeypatch.setattr("app.telephony_media.create_audio_pipeline", factory)
    return FakePipeline


def _create_runtime(client: TestClient) -> dict[str, Any]:
    runtime = client.post(
        "/api/v1/runtime/sessions",
        json={"agent_id": "hotel-reservation-agent", "channel": "Phone"},
    )
    assert runtime.status_code == 201, runtime.text
    return runtime.json()


def _create_call(
    client: TestClient,
    runtime: dict[str, Any],
    *,
    provider_call_id: str,
    status: str = "in_progress",
) -> dict[str, Any]:
    call = client.post(
        "/api/v1/telephony/calls",
        json={
            "phone_number_id": "pn_01",
            "direction": "inbound",
            "from_number": "+1 (415) 555-0100",
            "status": status,
            "outcome": "Connected",
            "conversation_id": runtime["conversation_id"],
            "provider_call_id": provider_call_id,
        },
    )
    assert call.status_code == 201, call.text
    return call.json()


def _create_live_call(
    client: TestClient, *, provider_call_id: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    runtime = _create_runtime(client)
    return runtime, _create_call(
        client, runtime, provider_call_id=provider_call_id
    )


def _connected_message() -> dict[str, Any]:
    return {"event": "connected", "protocol": "Call", "version": "1.0.0"}


def _start_message(
    *,
    call_sid: str,
    call_id: str,
    session_id: str,
    account_sid: str = "AC_test",
    token: str | None = LEGACY_TOKEN,
) -> dict[str, Any]:
    custom_parameters: dict[str, str] = {
        "call_id": call_id,
        "session_id": session_id,
    }
    if token is not None:
        custom_parameters["token"] = token
    return {
        "event": "start",
        "sequenceNumber": "1",
        "streamSid": STREAM_SID,
        "start": {
            "streamSid": STREAM_SID,
            "accountSid": account_sid,
            "callSid": call_sid,
            "tracks": ["inbound"],
            "mediaFormat": {
                "encoding": "audio/x-mulaw",
                "sampleRate": 8000,
                "channels": 1,
            },
            "customParameters": custom_parameters,
        },
    }


def _stop_message(call_sid: str) -> dict[str, Any]:
    return {
        "event": "stop",
        "streamSid": STREAM_SID,
        "stop": {"accountSid": "AC_test", "callSid": call_sid},
    }


def _media_message(payload: bytes, *, track: str = "inbound") -> dict[str, Any]:
    return {
        "event": "media",
        "sequenceNumber": "2",
        "streamSid": STREAM_SID,
        "media": {
            "track": track,
            "chunk": "1",
            "timestamp": "0",
            "payload": base64.b64encode(payload).decode("ascii"),
        },
    }


def test_twilio_media_closes_when_audio_is_unavailable(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "app.telephony_media.audio_available", lambda settings=None: False
    )

    with client.websocket_connect(MEDIA_URL) as websocket:
        error = websocket.receive_json()
        assert error["type"] == "error"
        assert "Local audio is unavailable" in error["detail"]

        with pytest.raises(WebSocketDisconnect) as exc_info:
            websocket.receive_json()
        assert exc_info.value.code == 4403


def test_twilio_media_rejects_unknown_call(
    client: TestClient, media_pipeline: type[FakePipeline]
) -> None:
    with client.websocket_connect(MEDIA_URL) as websocket:
        websocket.send_json(_connected_message())
        websocket.send_json(
            _start_message(
                call_sid="CA_unknown",
                call_id="call_missing",
                session_id="rt_missing",
            )
        )
        error = websocket.receive_json()
        assert error["type"] == "error"
        assert "Unknown call" in error["detail"]

        with pytest.raises(WebSocketDisconnect) as exc_info:
            websocket.receive_json()
        assert exc_info.value.code == 4404

    assert media_pipeline.instances == []


def test_twilio_media_rejects_ended_call(
    client: TestClient, media_pipeline: type[FakePipeline]
) -> None:
    runtime = _create_runtime(client)
    call = _create_call(
        client,
        runtime,
        provider_call_id="CA_media_ended",
        status="completed",
    )

    with client.websocket_connect(MEDIA_URL) as websocket:
        websocket.send_json(_connected_message())
        websocket.send_json(
            _start_message(
                call_sid="CA_media_ended",
                call_id=call["id"],
                session_id=runtime["id"],
            )
        )
        error = websocket.receive_json()
        assert error["type"] == "error"
        assert "already ended" in error["detail"]

        with pytest.raises(WebSocketDisconnect) as exc_info:
            websocket.receive_json()
        assert exc_info.value.code == 4409

    assert media_pipeline.instances == []


def test_twilio_media_rejects_mismatched_session(
    client: TestClient, media_pipeline: type[FakePipeline]
) -> None:
    runtime, call = _create_live_call(client, provider_call_id="CA_media_mismatch")
    other_runtime = _create_runtime(client)

    with client.websocket_connect(MEDIA_URL) as websocket:
        websocket.send_json(_connected_message())
        websocket.send_json(
            _start_message(
                call_sid="CA_media_mismatch",
                call_id=call["id"],
                session_id=other_runtime["id"],
            )
        )
        error = websocket.receive_json()
        assert error["type"] == "error"
        assert "conversation does not match" in error["detail"]

        with pytest.raises(WebSocketDisconnect) as exc_info:
            websocket.receive_json()
        assert exc_info.value.code == 4409

    assert media_pipeline.instances == []


def test_twilio_media_valid_start_handshake(
    client: TestClient, media_pipeline: type[FakePipeline]
) -> None:
    runtime, call = _create_live_call(client, provider_call_id="CA_media_handshake")

    with client.websocket_connect(MEDIA_URL) as websocket:
        websocket.send_json(_connected_message())
        websocket.send_json(
            _start_message(
                call_sid="CA_media_handshake",
                call_id=call["id"],
                session_id=runtime["id"],
            )
        )
        ready = websocket.receive_json()
        assert ready["event"] == "mark"
        assert ready["streamSid"] == STREAM_SID
        assert ready["mark"]["name"] == "oneone.media.ready"

        websocket.send_json(_stop_message("CA_media_handshake"))

    assert len(media_pipeline.instances) == 1
    pipeline = media_pipeline.instances[0]
    assert pipeline.started is True
    assert pipeline.session_id == runtime["id"]
    assert pipeline.said == [
        "Thanks for calling Innl's Boutique Hotel. I'm Aria. How can I help you today?"
    ]
    assert pipeline.stop_calls == 1

    ended = client.get(f"/api/v1/runtime/sessions/{runtime['id']}").json()
    assert ended["status"] == "ended"
    assert ended["ended_at"] is not None

    call_after = client.get(f"/api/v1/telephony/calls/{call['id']}").json()
    assert call_after["status"] == "completed"
    assert call_after["ended_at"] is not None


def test_twilio_media_decodes_base64_ulaw(
    client: TestClient, media_pipeline: type[FakePipeline]
) -> None:
    runtime, call = _create_live_call(client, provider_call_id="CA_media_decode")
    ulaw = bytes([0xFF, 0x00, 0x7F, 0x80])

    with client.websocket_connect(MEDIA_URL) as websocket:
        websocket.send_json(_connected_message())
        websocket.send_json(
            _start_message(
                call_sid="CA_media_decode",
                call_id=call["id"],
                session_id=runtime["id"],
            )
        )
        assert websocket.receive_json()["event"] == "mark"

        websocket.send_json(_media_message(ulaw))
        websocket.send_json(_stop_message("CA_media_decode"))

    pipeline = media_pipeline.instances[0]
    expected = mulaw_to_pcm16(ulaw, sample_rate=16000)
    assert pipeline.pushed == [expected]
    assert len(expected) == len(ulaw) * 2 * 2
    assert expected[:2] == b"\x00\x00"


def test_twilio_media_stop_finalizes_exactly_once(
    client: TestClient,
    media_pipeline: type[FakePipeline],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.telephony_media as media_module

    real_end_session = media_module.end_session
    finalized: list[str] = []

    def counting_end_session(session, runtime, *, outcome=None):  # type: ignore[no-untyped-def]
        finalized.append(runtime.id)
        return real_end_session(session, runtime, outcome=outcome)

    monkeypatch.setattr(media_module, "end_session", counting_end_session)
    runtime, call = _create_live_call(client, provider_call_id="CA_media_stop")

    with client.websocket_connect(MEDIA_URL) as websocket:
        websocket.send_json(_connected_message())
        websocket.send_json(
            _start_message(
                call_sid="CA_media_stop",
                call_id=call["id"],
                session_id=runtime["id"],
            )
        )
        assert websocket.receive_json()["event"] == "mark"
        websocket.send_json(_stop_message("CA_media_stop"))

    assert finalized == [runtime["id"]]
    assert media_pipeline.instances[0].stop_calls == 1

    ended = client.get(f"/api/v1/runtime/sessions/{runtime['id']}").json()
    assert ended["status"] == "ended"


def test_twilio_media_token_is_enforced_when_configured(
    client: TestClient,
    media_pipeline: type[FakePipeline],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.core.config import get_settings

    settings = get_settings().model_copy(
        update={
            "telephony_media_token": "media-secret",
            "telephony_legacy_media_enabled": True,
        }
    )
    monkeypatch.setattr("app.telephony_media.get_settings", lambda: settings)
    runtime, call = _create_live_call(client, provider_call_id="CA_media_token")

    with client.websocket_connect(MEDIA_URL) as websocket:
        websocket.send_json(_connected_message())
        websocket.send_json(
            _start_message(
                call_sid="CA_media_token",
                call_id=call["id"],
                session_id=runtime["id"],
            )
        )
        error = websocket.receive_json()
        assert error["type"] == "error"
        assert "token" in error["detail"].lower()
        with pytest.raises(WebSocketDisconnect) as exc_info:
            websocket.receive_json()
        assert exc_info.value.code == 4409

    with client.websocket_connect(MEDIA_URL) as websocket:
        websocket.send_json(_connected_message())
        websocket.send_json(
            _start_message(
                call_sid="CA_media_token",
                call_id=call["id"],
                session_id=runtime["id"],
                token="media-secret",
            )
        )
        assert websocket.receive_json()["event"] == "mark"
        websocket.send_json(_stop_message("CA_media_token"))


def test_twilio_media_disabled_by_default(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The legacy bridge is default-deny and also requires a shared token."""

    from app.core.config import get_settings

    settings = get_settings().model_copy(
        update={"telephony_legacy_media_enabled": False, "telephony_media_token": ""}
    )
    monkeypatch.setattr("app.telephony_media.get_settings", lambda: settings)

    with client.websocket_connect(MEDIA_URL) as websocket:
        error = websocket.receive_json()
        assert error["type"] == "error"
        assert "disabled" in error["detail"].lower()
        with pytest.raises(WebSocketDisconnect) as exc_info:
            websocket.receive_json()
        assert exc_info.value.code == 4403


def test_ulaw_codec_known_values() -> None:
    assert mulaw_to_pcm16(b"\xff", sample_rate=8000) == b"\x00\x00"
    assert pcm16_to_mulaw(b"\x00\x00", sample_rate=8000) == b"\xff"

    most_negative = mulaw_to_pcm16(b"\x00", sample_rate=8000)
    assert int.from_bytes(most_negative, "little", signed=True) == -32124
