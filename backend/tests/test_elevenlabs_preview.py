"""Exercise the real settings and Browser Voice endpoint with synthetic providers."""

import asyncio
import json

import httpx
import pytest
from anyio import CancelScope
from sqlmodel import Session

from app import elevenlabs_tts
from app.deepgram_audio import speech_config
from app.models import ProviderConnection
from app.security import decrypt_secret
from tests.test_byok import AGENT, BASE, ORIGIN, create_connection, start, ticket

_KEY = "synthetic-elevenlabs-test-key"
_PCM = b"\x10\x20" * 320
_VOICE = elevenlabs_tts.ELEVENLABS_DEFAULT_VOICE
_MODEL = elevenlabs_tts.ELEVENLABS_MODEL


def _wire(monkeypatch, handle):
    monkeypatch.setattr(
        elevenlabs_tts,
        "_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handle), trust_env=False),
    )
    monkeypatch.setattr("app.provider_connections.public_address", lambda _: "93.184.216.34")
    monkeypatch.setattr("app.deepgram_audio.public_address", lambda _: "93.184.216.34")


def _connect(client, **options):
    return client.post(
        f"{BASE}/verify-and-connect",
        json={"provider": "elevenlabs", "api_key": _KEY, **options},
    )


def test_elevenlabs_voice_probe_does_not_synthesize_and_saves_encrypted_key(
    client, engine, monkeypatch,
):
    captured = []

    def handle(request):
        captured.append(request)
        return httpx.Response(200, json={"voice_id": _VOICE})

    _wire(monkeypatch, handle)
    catalog = client.get(f"{BASE}/catalog").json()
    preset = next(row for row in catalog["providers"] if row["id"] == "elevenlabs")
    assert preset["kind"] == "tts" and preset["verify_and_connect"]
    response = _connect(client)
    assert response.status_code == 201, response.text
    assert response.headers["cache-control"] == "no-store"
    assert _KEY not in response.text
    data = response.json()
    assert data["verification"] == {
        "state": "verified",
        "capability": "tts",
        "mode": "voice_metadata",
        "model": _MODEL,
        "voice": _VOICE,
    }
    [request] = captured
    assert (request.method, request.url.host, request.url.path) == (
        "GET", "api.elevenlabs.io", f"/v1/voices/{_VOICE}",
    )
    assert request.headers["xi-api-key"] == _KEY
    with Session(engine) as session:
        row = session.get(ProviderConnection, data["connection"]["id"])
        assert row.credentials_encrypted != _KEY
        assert decrypt_secret(row.credentials_encrypted) == _KEY


def test_bad_voice_metadata_does_not_save_or_expose_provider_response(client, monkeypatch):
    _wire(monkeypatch, lambda request: httpx.Response(404, text=f"reject {_KEY}"))
    previous = client.get(BASE).json()
    response = _connect(client)
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "provider_voice_unavailable"
    assert _KEY not in response.text
    assert client.get(BASE).json() == previous


def test_preview_assignment_is_pinned_and_unavailable_tts_does_not_fall_back(
    client, engine, monkeypatch,
):
    _wire(monkeypatch, lambda _: httpx.Response(200, json={"voice_id": _VOICE}))
    llm = create_connection(client)
    stt = create_connection(client, "speech")
    tts = _connect(client).json()["connection"]
    path = f"{BASE}/agents/{AGENT}"
    baseline = {"llm_connection_id": llm["id"], "speech_connection_id": stt["id"]}
    client.put(path, json=baseline).raise_for_status()
    old_session = start(client)
    assert client.put(path, json={**baseline, "tts_connection_id": stt["id"]}).status_code == 422
    client.put(path, json={**baseline, "tts_connection_id": tts["id"]}).raise_for_status()
    # An old client which omits the new field does not clear it.
    assert client.put(path, json=baseline).json()["tts_connection_id"] == tts["id"]
    new_session = start(client)
    assert "browser_tts" not in speech_config(engine, old_session, "ws_demo", browser_preview=True)
    assert "browser_tts" not in speech_config(engine, new_session, "ws_demo")
    config = speech_config(engine, new_session, "ws_demo", browser_preview=True)["browser_tts"]
    assert config["voice"] == _VOICE and config["model"] == _MODEL
    assert _KEY not in repr(config) and config["read_api_key"]() == _KEY
    client.post(f"{BASE}/{tts['id']}/revoke").raise_for_status()
    with pytest.raises(ValueError, match="assigned preview synthesis connection"):
        config["read_api_key"]()
    with pytest.raises(RuntimeError, match="Assigned provider connection is unavailable"):
        speech_config(engine, new_session, "ws_demo", browser_preview=True)
    # Preview-only unavailability does not change the existing carrier config.
    assert "browser_tts" not in speech_config(engine, new_session, "ws_demo")
    status = client.get(f"/api/v1/runtime/voice-readiness?agent_id={AGENT}").json()
    assert not status["ready"] and status["code"] == "tts_unavailable"


@pytest.mark.parametrize("mutation", [None, "revoke", "rotate"])
def test_authenticated_preview_streams_pcm_and_checks_the_same_key_between_requests(
    client, monkeypatch, mutation,
):
    spoken = []
    keys = []
    connected = []

    def handle(request):
        if request.method == "GET":
            return httpx.Response(200, json={"voice_id": _VOICE})
        assert request.url.path == f"/v1/text-to-speech/{_VOICE}/stream"
        assert request.url.params["output_format"] == "pcm_16000"
        keys.append(request.headers["xi-api-key"])
        body = json.loads(request.content)
        assert body["model_id"] == _MODEL
        spoken.append(body["text"])
        return httpx.Response(200, content=_PCM, headers={"content-type": "audio/pcm"})

    class FakeRecognition:
        def __init__(self, url, **_kwargs):
            assert "/listen?" in url
            connected.append(url)
            self.frames = asyncio.Queue()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return None

        def __aiter__(self):
            return self

        async def __anext__(self):
            return await self.frames.get()

        async def send(self, _value):
            pass

    async def reply(*_args, **_kwargs):
        yield {"type": "assistant.delta", "text": "We open tomorrow at nine."}
        yield {"type": "assistant.completed", "session_status": "active"}

    _wire(monkeypatch, handle)
    monkeypatch.setattr("app.deepgram_audio.connect", FakeRecognition)
    monkeypatch.setattr("app.deepgram_audio.turn_events", reply)
    llm = create_connection(client)
    stt = create_connection(client, "speech")
    tts = _connect(client).json()["connection"]
    client.put(
        f"{BASE}/agents/{AGENT}",
        json={
            "llm_connection_id": llm["id"],
            "speech_connection_id": stt["id"],
            "tts_connection_id": tts["id"],
        },
    ).raise_for_status()
    client.patch(
        f"/api/v1/agents/{AGENT}", json={"first_message": "Welcome to OneOne."},
    ).raise_for_status()
    sid = start(client)
    with client.websocket_connect(
        f"/api/v1/runtime/sessions/{sid}/audio?output_rate=48000",
        headers=ORIGIN.copy(),
        subprotocols=ticket(client, sid, "audio"),
    ) as ws:
        ready = ws.receive_json()
        assert ready["type"] == "audio.ready"
        assert ready["stt_provider"] == "deepgram-nova-3"
        assert ready["tts_provider"] == "elevenlabs"
        def read_reply(*, blocked=False):
            started = None
            heard = False
            for _ in range(14):
                frame = ws.receive()
                assert frame["type"] != "websocket.close", frame
                if frame.get("bytes") == _PCM:
                    heard = True
                if frame.get("text"):
                    event = json.loads(frame["text"])
                    if event["type"] == "error":
                        assert blocked and not heard, event
                        assert event["code"] == "tts_failed"
                        assert _KEY not in frame["text"]
                        return
                    if event["type"] == "audio.started":
                        started = event
                    if event["type"] == "audio.completed":
                        break
            assert not blocked and heard and started and started["sample_rate"] == 16000

        read_reply()
        if mutation == "revoke":
            client.post(f"{BASE}/{tts['id']}/revoke").raise_for_status()
        if mutation == "rotate":
            client.post(
                f"{BASE}/{tts['id']}/rotate", json={"api_key": "synthetic-rotated-key"},
            ).raise_for_status()
            # Re-verification alone must not silently rebind the old preview.
            checked = client.post(f"{BASE}/{tts['id']}/test")
            assert checked.status_code == 200 and checked.json()["status"] == "connected"
        ws.send_json({"type": "user_message", "text": "When do you open?"})
        read_reply(blocked=mutation is not None)
        if mutation is None:
            ws.send_json({"type": "end"})
    assert len(connected) == 1  # Never open the Deepgram TTS socket.
    assert spoken == (["Welcome to OneOne."] if mutation else [
        "Welcome to OneOne.", "We open tomorrow at nine.",
    ])
    assert keys == [_KEY] * len(spoken)


def test_clear_cancels_the_stream_drops_old_audio_and_accepts_next_reply(monkeypatch):
    async def exercise():
        release_old = asyncio.Event()
        closed_old = asyncio.Event()
        old, new = b"\x10\x10" * 320, b"\x20\x20" * 320

        class OldStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield old
                await release_old.wait()
                yield old

            async def aclose(self):
                closed_old.set()

        def handle(request):
            first = json.loads(request.content)["text"] == "Old."
            kwargs = {"stream": OldStream()} if first else {"content": new}
            return httpx.Response(200, headers={"content-type": "audio/pcm"}, **kwargs)

        _wire(monkeypatch, handle)
        async with elevenlabs_tts.ElevenLabsPreviewTTS(
            read_api_key=lambda: _KEY, voice=_VOICE, model=_MODEL,
        ) as tts:
            await tts.send('{"type":"Speak","text":"Old."}')
            assert await asyncio.wait_for(anext(tts), 1) == old
            await tts.send('{"type":"Clear"}')
            assert await asyncio.wait_for(anext(tts), 1) == '{"type":"Cleared"}'
            await asyncio.wait_for(closed_old.wait(), 1)
            await tts.send('{"type":"Speak","text":"New."}')
            await tts.send('{"type":"Flush"}')
            assert await asyncio.wait_for(anext(tts), 1) == new
            assert await asyncio.wait_for(anext(tts), 1) == '{"type":"Flushed"}'

    asyncio.run(exercise())


@pytest.mark.parametrize("status,mime", [(401, "application/json"), (200, "audio/mpeg")])
def test_provider_error_is_sanitized_and_stops_the_generation(monkeypatch, status, mime):
    async def exercise():
        captured = []

        def handle(request):
            captured.append(request)
            return httpx.Response(status, headers={"content-type": mime}, text=_KEY)

        _wire(monkeypatch, handle)
        async with elevenlabs_tts.ElevenLabsPreviewTTS(
            read_api_key=lambda: _KEY, voice=_VOICE, model=_MODEL,
        ) as tts:
            await tts.send('{"type":"Speak","text":"First."}')
            await tts.send('{"type":"Speak","text":"Second."}')
            await tts.send('{"type":"Flush"}')
            assert await asyncio.wait_for(anext(tts), 1) == '{"type":"Error"}'
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(anext(tts), 0.05)
        assert len(captured) == 1

    asyncio.run(exercise())



def test_cancelled_preview_shields_transport_cleanup(monkeypatch):
    async def exercise():
        request_started = asyncio.Event()
        stream_closed = asyncio.Event()
        client_closed = asyncio.Event()
        never = asyncio.Event()

        class WaitingStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                request_started.set()
                await never.wait()
                yield _PCM

            async def aclose(self):
                await asyncio.sleep(0)
                stream_closed.set()

        class Client(httpx.AsyncClient):
            async def aclose(self):
                await asyncio.sleep(0)
                await super().aclose()
                client_closed.set()

        def handle(_request):
            return httpx.Response(
                200, headers={"content-type": "audio/pcm"}, stream=WaitingStream()
            )

        monkeypatch.setattr(
            elevenlabs_tts, "_client", lambda: Client(transport=httpx.MockTransport(handle))
        )
        with CancelScope() as scope:
            async with elevenlabs_tts.ElevenLabsPreviewTTS(
                read_api_key=lambda: _KEY, voice=_VOICE, model=_MODEL,
            ) as tts:
                await tts.send('{"type":"Speak","text":"Cancel this preview."}')
                await asyncio.wait_for(request_started.wait(), 1)
                scope.cancel()
                await never.wait()
        assert stream_closed.is_set()
        assert client_closed.is_set()

    asyncio.run(exercise())


def test_transport_cleanup_has_a_deadline(monkeypatch):
    async def exercise():
        close_started = asyncio.Event()
        close_cancelled = asyncio.Event()

        class HangingClient:
            async def aclose(self):
                close_started.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    close_cancelled.set()

        async def session():
            async with elevenlabs_tts.ElevenLabsPreviewTTS(
                read_api_key=lambda: _KEY, voice=_VOICE, model=_MODEL,
            ):
                pass

        monkeypatch.setattr(elevenlabs_tts, "_client", HangingClient)
        monkeypatch.setattr(elevenlabs_tts, "_TEARDOWN_SECONDS", 0.01)
        await asyncio.wait_for(session(), 1)
        assert close_started.is_set() and close_cancelled.is_set()

    asyncio.run(exercise())
