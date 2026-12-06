import asyncio
import json
import socket
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import text
from sqlmodel import Session, select
from starlette.websockets import WebSocketDisconnect

from app.deepgram_audio import speech_config, stream_deepgram
from app.models import ConnectionTicket, ProviderConnection, ProviderEvent, utcnow
from app.provider_connections import validate_endpoint
from app.schemas import VoiceRead
from app.security import decrypt_secret, encrypt_secret

AGENT = "hotel-reservation-agent"
BASE = "/api/v1/provider-connections"
ORIGIN = {"origin": "http://localhost:3000"}


@pytest.fixture
def provider_http(client, monkeypatch):
    calls = []
    original = httpx.Client

    def handle(request):
        calls.append(request)
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "test-model"}]})
        payload = json.loads(request.content)
        if "messages" not in payload:
            return httpx.Response(200, json={"accepted": True})  # Workspace event webhook.
        last = payload["messages"][-1]
        formatting_probe = "Format the pool answer" in last["content"]
        if formatting_probe:
            formatted_reply = ["- *", "*The pool closes** at 10 ", "PM [", "1]. 😊"]
            message = {"content": "".join(formatted_reply)}
        elif last["role"] == "user" and "goodbye" in last["content"].lower():
            message = {
                "content": "",
                "tool_calls": [
                    {
                        "id": "tool-1",
                        "type": "function",
                        "function": {"name": "end_call", "arguments": "{}"},
                    }
                ],
            }
        else:
            message = {"content": "The pool closes at 10 PM [1]."}
        if payload.get("stream"):
            if message.get("tool_calls"):
                pieces = [{"tool_calls": [{"index": 0, **message["tool_calls"][0]}]}]
            elif formatting_probe:
                pieces = [{"content": chunk} for chunk in formatted_reply]
            else:
                pieces = [{"content": "The pool closes "}, {"content": "at 10 PM [1]."}]
            events = [{"choices": [{"delta": piece, "finish_reason": None}]} for piece in pieces]
            events.append({"choices": [{"delta": {}, "finish_reason": "stop"}]})
            data = "".join("data: " + json.dumps(event) + "\n\n" for event in events)
            return httpx.Response(
                200, text=data + "data: [DONE]\n\n", headers={"content-type": "text/event-stream"}
            )
        return httpx.Response(200, json={"choices": [{"message": message}]})

    def factory(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handle)
        return original(*args, **kwargs)

    monkeypatch.setattr("app.provider_connections.httpx.Client", factory)
    monkeypatch.setattr(
        "app.runtime._voice_http_client",
        lambda _: httpx.AsyncClient(transport=httpx.MockTransport(handle)),
    )
    monkeypatch.setattr("app.provider_connections.public_address", lambda _: "93.184.216.34")
    monkeypatch.setattr("app.deepgram_audio.public_address", lambda _: "93.184.216.34")
    return calls


def create_connection(client, kind="llm", key="customer-private-key"):
    result = client.post(
        BASE,
        json={
            "name": f"My {kind}",
            "kind": kind,
            "endpoint": "https://api.openai.com/v1"
            if kind == "llm"
            else "https://api.deepgram.com",
            "model": "test-model" if kind == "llm" else "nova-3",
            "api_key": key,
        },
    )
    assert result.status_code == 201, result.text
    assert key not in result.text
    return result.json()


def start(client):
    response = client.post("/api/v1/runtime/sessions", json={"agent_id": AGENT, "preview": True})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def ticket(client, session_id, transport="stream"):
    result = client.post(
        f"/api/v1/runtime/sessions/{session_id}/connection-ticket?transport={transport}",
    )
    assert result.status_code == 200, result.text
    value = result.json()
    return [value["protocol"], f"ticket.{value['ticket']}"]


def test_connections_are_encrypted_rotatable_audited_and_scoped(client, engine, provider_http):
    record = create_connection(client)
    with Session(engine) as session:
        stored = session.get(ProviderConnection, record["id"])
        assert stored.credentials_encrypted != "customer-private-key"
        assert decrypt_secret(stored.credentials_encrypted) == "customer-private-key"
    tested = client.post(f"{BASE}/{record['id']}/test")
    assert tested.json()["status"] == "connected"
    assert provider_http[-1].headers["Authorization"] == "Bearer customer-private-key"
    rotated = client.post(f"{BASE}/{record['id']}/rotate", json={"api_key": "new-private-key"})
    assert rotated.status_code == 200
    assert rotated.json()["status"] == "untested"
    assert "new-private-key" not in rotated.text
    archive = client.get("/api/v1/data/export").text
    assert "customer-private-key" not in archive and "new-private-key" not in archive
    with Session(engine) as session:
        assert [e.action for e in session.exec(select(ProviderEvent)).all()] == [
            "created",
            "tested:connected",
            "rotated",
        ]
    client.post("/api/v1/auth/workspace", json={"workspace_id": "ws_acme"})
    assert client.get(BASE).json() == []
    assert (
        client.post(f"{BASE}/{record['id']}/rotate", json={"api_key": "foreign"}).status_code == 404
    )
    agent = client.post("/api/v1/agents", json={"name": "Acme"}).json()
    assert (
        client.put(
            f"{BASE}/agents/{agent['id']}", json={"llm_connection_id": record["id"]}
        ).status_code
        == 404
    )


def test_rotation_resets_status_when_a_provider_test_commits_first(
    client,
    engine,
    monkeypatch,
    provider_http,
):
    record = create_connection(client)
    connection_url = f"{BASE}/{record['id']}"
    rotation_started, finish_rotation = Event(), Event()

    def pause_encryption(value):
        rotation_started.set()
        assert finish_rotation.wait(timeout=15), "The provider test did not finish"
        return encrypt_secret(value)

    monkeypatch.setattr("app.provider_connections.encrypt_secret", pause_encryption)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(client.post, f"{connection_url}/rotate", json={"api_key": "new-key"})
        try:
            assert rotation_started.wait(timeout=15), "The provider rotation did not start"
            tested = client.post(f"{connection_url}/test")
            assert tested.status_code == 200, tested.text
            assert tested.json()["status"] == "connected"
            assert provider_http[-1].headers["authorization"] == "Bearer customer-private-key"
        finally:
            finish_rotation.set()
        rotated = pending.result(timeout=15)

    assert rotated.status_code == 200, rotated.text
    assert rotated.json()["status"] == "untested"
    with Session(engine) as session:
        stored = session.get(ProviderConnection, record["id"])
        assert stored.status == "untested"
        assert decrypt_secret(stored.credentials_encrypted) == "new-key"


def test_voice_catalog_uses_active_replacement_connection(client, monkeypatch, provider_http):
    path = "/api/v1/voices"
    assert client.get(path).json() == {"items": [], "total": 0}
    old = create_connection(client, "speech", "old-speech-key")
    assert client.post(f"{BASE}/{old['id']}/revoke").is_success
    create_connection(client, "speech", "replacement-speech-key")
    voice = VoiceRead(
        id="aura-2-asteria-en",
        name="Asteria",
        provider="Deepgram",
        language="English",
        gender="female",
        description="Test voice",
    )

    def fetch(_endpoint, key):
        assert key == "replacement-speech-key"
        return (voice,)

    monkeypatch.setattr("app.voices.fetch_deepgram_voices", fetch)
    assert client.get(path).json() == {"items": [voice.model_dump()], "total": 1}


def test_viewer_cannot_configure_or_open_sockets(client, provider_http):
    record = create_connection(client)
    session_id = start(client)
    client.post(
        "/api/v1/auth/login",
        json={"email": "viewer@oneonelabs.dev", "password": "Test-Password-123"},
    )
    assert (
        client.post(f"{BASE}/{record['id']}/rotate", json={"api_key": "forbidden"}).status_code
        == 403
    )
    assert (
        client.post(f"/api/v1/runtime/sessions/{session_id}/connection-ticket").status_code == 403
    )


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://api.openai.com/v1",
        "https://key@api.openai.com/v1",
        "https://api.openai.com/v1?key=x",
        "https://api.openai.com:444/v1",
        "https://127.0.0.1",
        "https://169.254.169.254",
        "https://unapproved.example/v1",
        "https://api.openai.com/v1#fragment",
    ],
)
def test_unsafe_endpoints_rejected(endpoint):
    with pytest.raises(ValueError):
        validate_endpoint(endpoint, "llm")


def test_private_and_mixed_dns_are_rejected(monkeypatch):
    for addresses in (["127.0.0.1"], ["93.184.216.34", "169.254.169.254"]):
        monkeypatch.setattr(
            socket,
            "getaddrinfo",
            lambda *args, addresses=addresses, **kwargs: [
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443)) for ip in addresses
            ],
        )
        with pytest.raises(ValueError):
            validate_endpoint("https://api.openai.com/v1", "llm")


def test_secret_validation_does_not_echo_input(client):
    secret = "private-value-" * 500
    result = client.post(
        BASE,
        json={
            "name": "Key",
            "kind": "llm",
            "endpoint": "https://api.openai.com/v1",
            "model": "x",
            "api_key": secret,
        },
    )
    assert result.status_code == 422
    assert "private-value" not in result.text


def test_socket_requires_origin_session_ticket_and_workspace(client, engine):
    session_id = start(client)
    path = f"/api/v1/runtime/sessions/{session_id}/stream"
    protocols = ticket(client, session_id)
    for headers, offered in (
        ({}, protocols),
        ({"origin": "https://evil.example"}, protocols),
        (ORIGIN, []),
    ):
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect(path, headers=headers.copy(), subprotocols=offered):
                pass
    # Wrong transport must fail without consuming a valid ticket.
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(
            path.replace("/stream", "/audio"), headers=ORIGIN.copy(), subprotocols=protocols
        ):
            pass
    with client.websocket_connect(
        path, headers=ORIGIN.copy(), subprotocols=protocols
    ) as socket_client:
        assert socket_client.receive_json()["type"] == "session.ready"
        # Replay while the original session is still active.
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect(path, headers=ORIGIN.copy(), subprotocols=protocols):
                pass
    second = start(client)
    expired = ticket(client, second)
    with Session(engine) as session:
        for row in session.exec(
            select(ConnectionTicket).where(ConnectionTicket.session_id == second)
        ).all():
            row.expires_at = utcnow() - timedelta(seconds=1)
            session.add(row)
        session.commit()
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(
            path.replace(session_id, second), headers=ORIGIN.copy(), subprotocols=expired
        ):
            pass
    third = start(client)
    foreign = ticket(client, third)
    client.post("/api/v1/auth/workspace", json={"workspace_id": "ws_acme"})
    assert client.post(f"/api/v1/runtime/sessions/{third}/connection-ticket").status_code == 404
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(
            path.replace(session_id, third), headers=ORIGIN.copy(), subprotocols=foreign
        ):
            pass


def test_byok_streaming_knowledge_and_tools(client, provider_http):
    connection = create_connection(client)
    assert (
        client.put(
            f"{BASE}/agents/{AGENT}", json={"llm_connection_id": connection["id"]}
        ).status_code
        == 200
    )
    session_id = start(client)
    with client.websocket_connect(
        f"/api/v1/runtime/sessions/{session_id}/stream",
        headers=ORIGIN.copy(),
        subprotocols=ticket(client, session_id),
    ) as ws:
        assert ws.receive_json()["type"] == "session.ready"
        ws.send_json({"type": "user_message", "text": "When does the pool close?"})
        deltas = []
        while True:
            event = ws.receive_json()
            assert event["type"] != "error", event
            if event["type"] == "assistant.delta":
                deltas.append(event["text"])
            if event["type"] == "assistant.completed":
                assert event["citations"]
                assert "".join(deltas) == event["message"]["text"]
                break
        assert len(deltas) == 2  # Actual provider events, with no simulated splitting.
        ws.send_json({"type": "user_message", "text": "Goodbye"})
        while True:
            event = ws.receive_json()
            assert event["type"] != "error", event
            if event["type"] == "assistant.completed":
                assert event["tool_calls"][0]["name"] == "end_call"
                assert event["session_status"] == "ended"
                break
        assert ws.receive_json()["type"] == "session.ended"
    detail = client.get(f"/api/v1/runtime/sessions/{session_id}").json()
    assert detail["turn_count"] == 2 and detail["status"] == "ended"
    assert all(
        request.headers["authorization"] == "Bearer customer-private-key"
        for request in provider_http
    )


def test_deepgram_pcm_conversation_persists(client, monkeypatch, provider_http):
    from app.runtime_stream import turn_events

    llm = create_connection(client)
    speech = create_connection(client, "speech", "speech-private-key")
    client.put(
        f"{BASE}/agents/{AGENT}",
        json={"llm_connection_id": llm["id"], "speech_connection_id": speech["id"]},
    )
    client.patch(
        f"/api/v1/agents/{AGENT}", json={"first_message": "**Welcome!** 😊"}
    ).raise_for_status()
    seen = []
    commands = []
    both_connecting = asyncio.Event()
    connecting = []

    class SpeechSocket:
        def __init__(self, uri, **kwargs):
            self.uri = uri
            self.queue = asyncio.Queue()
            self.first_flush = True
            seen.append((uri, kwargs))

        async def __aenter__(self):
            connecting.append(self.uri)
            if len(connecting) == 2:
                both_connecting.set()
            await asyncio.wait_for(both_connecting.wait(), timeout=2)
            return self

        async def __aexit__(self, *args):
            return False

        def __aiter__(self):
            return self

        async def __anext__(self):
            return await self.queue.get()

        async def send(self, data):
            if isinstance(data, bytes):
                return
            command = json.loads(data)
            commands.append(command)
            if command["type"] == "Finalize":
                await self.queue.put(
                    json.dumps(
                        {
                            "type": "Results",
                            "is_final": True,
                            "from_finalize": True,
                            "channel": {
                                "alternatives": [
                                    {"transcript": "Format the pool answer. When does it close?"}
                                ]
                            },
                        }
                    )
                )
            elif command["type"] == "Speak":
                await self.queue.put(b"\x00\x01" * 17000)
            elif command["type"] == "Flush":
                if self.first_flush:
                    self.first_flush = False  # Hold the greeting so interruption is testable.
                else:
                    await self.queue.put(json.dumps({"type": "Flushed"}))
            elif command["type"] == "Clear":
                await self.queue.put(b"\x03\x04")  # Old PCM already in flight.
                await self.queue.put(json.dumps({"type": "Cleared"}))

    class EndOfSpeech:
        def push(self, _audio):
            return "end"

    async def events(engine, session_id, workspace_id, text, **options):
        if text == "Simulate a turn failure":
            yield {"type": "assistant.delta", "text": "Partial reply. "}
            yield {"type": "error", "detail": "Test error"}
        else:
            async for event in turn_events(engine, session_id, workspace_id, text, **options):
                yield event

    monkeypatch.setattr("app.deepgram_audio.connect", SpeechSocket)
    monkeypatch.setattr("app.deepgram_audio.build_silero_gate", EndOfSpeech)
    monkeypatch.setattr("app.deepgram_audio.turn_events", events)
    session_id = start(client)
    with client.websocket_connect(
        f"/api/v1/runtime/sessions/{session_id}/audio?output_rate=48000",
        headers=ORIGIN.copy(),
        subprotocols=ticket(client, session_id, "audio"),
    ) as ws:
        ready = ws.receive_json()
        assert ready["type"] == "audio.ready" and ready["sample_rate"] == 16000
        while True:
            greeting_event = ws.receive()
            if greeting_event.get("text"):
                greeting_payload = json.loads(greeting_event["text"])
                if greeting_payload["type"] == "audio.started":
                    assert greeting_payload["playback_id"] == "pb1"
                    assert greeting_payload["turn_id"] == "greeting"
                    assert greeting_payload["sample_rate"] == 48000
                    break
        ws.send_json({"type": "interrupt"})
        while True:
            interrupted = ws.receive()
            if interrupted.get("text"):
                if json.loads(interrupted["text"])["type"] == "audio.interrupted":
                    break
        ws.send_bytes(b"\x00\x01" * 160)
        heard_audio = False
        assistant_completed = False
        while True:
            raw = ws.receive()
            if raw.get("bytes"):
                assert len(raw["bytes"]) <= 32000
                assert raw["bytes"] != b"\x03\x04"
                heard_audio = True
            elif raw.get("text"):
                event = json.loads(raw["text"])
                assert event["type"] != "error", event
                if event["type"] == "assistant.completed":
                    assert event["citations"]
                    assert "**The pool closes**" in event["message"]["text"]
                    assert "😊" in event["message"]["text"]
                    assistant_completed = True
                if event["type"] == "audio.started":
                    assert event["playback_id"] == "pb2"
                    assert event["turn_id"] == "t1"
                if event["type"] == "audio.completed" and assistant_completed:
                    assert event["playback_id"] == "pb2"
                    assert event["turn_id"] == "t1"
                    break
        assert heard_audio
        ws.send_json({"type": "user_message", "text": "Simulate a turn failure"})
        saw_error = False
        while True:
            raw = ws.receive()
            assert raw.get("bytes") != b"\x03\x04"
            if raw.get("text"):
                event = json.loads(raw["text"])
                if event["type"] == "error":
                    assert event["detail"] == "Test error"
                    saw_error = True
                if event["type"] == "audio.completed" and saw_error:
                    break
        ws.send_json({"type": "end"})
        with pytest.raises(WebSocketDisconnect) as ended:
            ws.receive_json()
        assert ended.value.code == 1000
    detail = client.get(f"/api/v1/runtime/sessions/{session_id}").json()
    assert detail["status"] == "ended" and detail["turn_count"] == 1
    assert all(
        kwargs["additional_headers"]["Authorization"] == "Token speech-private-key"
        for _, kwargs in seen
    )
    assert "/v1/speak?" in seen[1][0]
    assert "sample_rate=16000" in seen[0][0]
    assert "sample_rate=48000" in seen[1][0]
    assert sum(command["type"] == "Clear" for command in commands) == 2
    assert all(command["type"] != "Interrupt" for command in commands)
    assert sum(command["type"] == "Finalize" for command in commands) == 1
    assert sum(command["type"] == "Flush" for command in commands) == 2
    spoken = "".join(command["text"] for command in commands if command["type"] == "Speak")
    assert "Welcome!" in spoken and "The pool closes at 10 PM" in spoken
    assert all(markup not in spoken for markup in ("*", "😊", "[1]", "-"))
    model_request = next(req for req in provider_http if req.url.path.endswith("/chat/completions"))
    assert (
        "Write for someone listening" in json.loads(model_request.content)["messages"][0]["content"]
    )
    assert "speech-private-key" not in json.dumps(detail)


@pytest.mark.parametrize(
    "prior_reply",
    [
        "none", "greeting", "generating", "pending_greeting", "delayed_ack",
        "overdue_ack", "expired_ack", "duplicate", "echo_ack", "long_gap_long_reply",
    ],
)
def test_flux_terminal_reply_waits_for_speech_metadata(monkeypatch, prior_reply):
    async def exercise():
        echo_ack = prior_reply == "echo_ack"
        overdue_ack = prior_reply == "overdue_ack"
        expired_ack = prior_reply == "expired_ack"
        interrupt_greeting = echo_ack or prior_reply in {
            "greeting", "pending_greeting", "delayed_ack", "overdue_ack", "expired_ack",
        }
        delayed_ack = prior_reply == "delayed_ack"
        duplicate = prior_reply == "duplicate"
        long_gap = prior_reply == "long_gap_long_reply"
        incoming = asyncio.Queue()
        played = []
        flushes = 0
        stt = asyncio.Queue()
        note = None
        audio = b"\x01\x02" * (16000 if delayed_ack or overdue_ack or long_gap else 1)
        first_sentence = "The first sentence marks the start."
        last_sentence = "The final sentence must stay unheard."
        now = 100.0

        def report(event, status, played_ms, *, exact=True):
            ack = {
                "type": "playback",
                "playback_id": event["playback_id"],
                "status": status,
                "played_ms": played_ms,
            }
            if exact:
                ack["position_ms"] = played_ms
            incoming.put_nowait({
                "type": "websocket.receive",
                "text": json.dumps(ack),
            })

        def final_transcript(text):
            stt.put_nowait(json.dumps({
                "type": "Results",
                "is_final": True,
                "speech_final": True,
                "channel": {"alternatives": [{"transcript": text}]},
            }))

        class IO:
            expects_playback_ack = delayed_ack or echo_ack or overdue_ack or expired_ack or long_gap

            async def send_json(self, event):
                nonlocal now
                if event["type"] == "audio.completed":
                    played.append("completed")
                    if flushes == 1 and prior_reply in {"greeting", "delayed_ack", "duplicate"}:
                        final_transcript("Bye")
                    elif flushes == 1 and (overdue_ack or expired_ack):
                        now += 10 if expired_ack else 2
                        final_transcript("Bye")
                    elif flushes == 1 and long_gap:
                        # The first second played at t=100 and the remaining eight
                        # start at t=108. The old deadline was t=114.
                        now += 7
                        final_transcript("Bye")
                    elif echo_ack and flushes == 1:
                        report(event, "finished", 1)
                        incoming.put_nowait(
                            {"type": "websocket.receive", "text": '{"type":"ping"}'}
                        )
                    elif self.expects_playback_ack and flushes == 2:
                        report(event, "finished", 1000)
                elif event["type"] == "audio.interrupted":
                    played.append("interrupted")
                    if delayed_ack:
                        asyncio.get_running_loop().call_later(
                            0.02, report, event, "cleared", 400
                        )
                    elif overdue_ack:
                        report(event, "cleared", 1000, exact=False)
                    elif long_gap:
                        report(event, "cleared", 8000)
                elif event["type"] == "audio.started" and duplicate and flushes == 1:
                    final_transcript("First request")
                    await asyncio.sleep(0.01)  # Let recognition process the replay mid-synthesis.
                elif event["type"] == "pong" and echo_ack:
                    # The acknowledgment was processed before recognition delivers the echo.
                    final_transcript("Second phrase")
                    final_transcript("Bye")

            async def send_bytes(self, data):
                nonlocal now
                if long_gap and not played:
                    now += 8
                played.append(data)

            async def receive(self):
                return await incoming.get()

        class Socket:
            def __init__(self, url, **_options):
                self.queue = stt if "/v1/listen?" in url else asyncio.Queue()
                if "/v2/speak?" in url and not interrupt_greeting:
                    incoming.put_nowait(
                        {
                            "type": "websocket.receive",
                            "text": json.dumps({
                                "type": "user_message",
                                "text": "First request"
                                if prior_reply in {"generating", "duplicate", "long_gap_long_reply"}
                                else "Bye",
                            }),
                        }
                    )

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                pass

            def __aiter__(self):
                return self

            async def __anext__(self):
                return await self.queue.get()

            async def send(self, raw):
                nonlocal flushes
                kind = json.loads(raw)["type"]
                if kind == "Interrupt":
                    assert prior_reply == "pending_greeting"
                    self.queue.put_nowait('{"type":"SpeechInterrupted"}')
                if kind == "Flush":
                    flushes += 1
                    if prior_reply == "pending_greeting" and flushes == 1:
                        final_transcript("Bye")
                        return  # The greeting is buffered in TTS. No audio has arrived yet.
                    if interrupt_greeting and flushes == 1:
                        stt.put_nowait('{"type":"SpeechStarted"}')
                    self.queue.put_nowait('{"type":"Flushed"}')
                    # Give the receive task a chance to process Flushed before audio arrives.
                    await asyncio.sleep(0.01)
                    self.queue.put_nowait(audio)
                    if long_gap and flushes == 1:
                        self.queue.put_nowait(audio * 8)
                    self.queue.put_nowait('{"type":"SpeechMetadata"}')

        async def events(_engine, _session_id, _workspace_id, text, **kwargs):
            nonlocal note
            if text == "First request":
                if long_gap:
                    for piece in [first_sentence, "A middle sentence. " * 130, last_sentence]:
                        yield {"type": "assistant.delta", "text": piece + " "}
                    yield {"type": "assistant.completed", "session_status": "active"}
                    return
                if duplicate:
                    yield {"type": "assistant.delta", "text": "The first answer."}
                    yield {"type": "assistant.completed", "session_status": "active"}
                    return
                final_transcript("Bye")
                await asyncio.Future()  # Simulate generation that has produced no audio yet.
                pytest.fail("The caller's correction must cancel this turn")
            assert text == "Bye"
            note = kwargs["delivery_note"]
            yield {"type": "assistant.delta", "text": "Thanks. "}
            yield {"type": "assistant.delta", "text": "Goodbye."}
            yield {"type": "assistant.completed", "session_status": "ended"}

        monkeypatch.setattr("app.deepgram_audio.connect", Socket)
        monkeypatch.setattr("app.deepgram_audio.public_address", lambda _: "93.184.216.34")
        monkeypatch.setattr("app.deepgram_audio.build_silero_gate", lambda: None)
        if overdue_ack or expired_ack or long_gap:
            monkeypatch.setattr("app.deepgram_audio.time", SimpleNamespace(monotonic=lambda: now))
        transcript = (
            [{"role": "agent", "text": "Hello. Second phrase."}] if interrupt_greeting else []
        )
        monkeypatch.setattr(
            "app.deepgram_audio.load_payload",
            lambda *_: {"transcript": transcript, "turn_count": 0},
        )
        close = await asyncio.wait_for(
            stream_deepgram(
                IO(), None, "session", "workspace", {"key": "test", "voice": "flux-haley-en"},
                turn_runner=events,
            ),
            timeout=2,
        )
        assert close.reason == "ended"
        expected = [audio, "completed"]
        if prior_reply == "pending_greeting":
            assert flushes == 2
            assert played == ["interrupted", "completed", *expected]
            assert "before any complete phrase played" in note
        elif long_gap:
            assert flushes == 2
            assert played == [*([audio] * 9), "completed", "interrupted", *expected]
            assert f'heard up to: "{first_sentence}' in note
            assert last_sentence not in note
        elif echo_ack or expired_ack:
            assert flushes == 2
            assert played == [*expected, *expected]
        elif interrupt_greeting or duplicate:
            assert flushes == 2
            assert played == [*expected, "interrupted", *expected]
            if delayed_ack:
                assert 'heard up to: "Hello."' in note
                assert "Second phrase" not in note
            elif overdue_ack:
                assert "The portion heard is unknown" in note
        elif prior_reply == "generating":
            assert flushes == 1
            assert played == ["interrupted", *expected]
        else:
            assert flushes == 1
            assert played == expected

    asyncio.run(exercise())


def test_speech_config_preserves_the_voice_pinned_to_a_release(client, engine, provider_http):
    llm = create_connection(client)
    speech = create_connection(client, "speech", "speech-private-key")
    configured = client.put(
        f"{BASE}/agents/{AGENT}",
        json={"llm_connection_id": llm["id"], "speech_connection_id": speech["id"]},
    )
    assert configured.is_success, configured.text
    agent_path = f"/api/v1/agents/{AGENT}"
    assert client.patch(agent_path, json={"voice_id": "aura-2-asteria-en"}).is_success
    assert client.post(f"{agent_path}/publish", json={"label": "Published voice"}).is_success
    assert client.patch(agent_path, json={"voice_id": "flux-haley-en"}).is_success
    live = client.post("/api/v1/runtime/sessions", json={"agent_id": AGENT})
    assert live.status_code == 201, live.text
    assert speech_config(engine, live.json()["id"], "ws_demo")["agent_voice"] == "aura-2-asteria-en"
    assert speech_config(engine, start(client), "ws_demo")["agent_voice"] == "flux-haley-en"


def test_speech_failure_is_redacted_and_finalizes_without_fallback(
    client,
    monkeypatch,
    provider_http,
):
    llm = create_connection(client)
    speech = create_connection(client, "speech", "speech-private-key")
    client.put(
        f"{BASE}/agents/{AGENT}",
        json={
            "llm_connection_id": llm["id"],
            "speech_connection_id": speech["id"],
        },
    )

    def failed(*args, **kwargs):
        raise OSError("upstream refused speech-private-key")

    monkeypatch.setattr("app.deepgram_audio.connect", failed)
    session_id = start(client)
    with client.websocket_connect(
        f"/api/v1/runtime/sessions/{session_id}/audio",
        headers=ORIGIN.copy(),
        subprotocols=ticket(client, session_id, "audio"),
    ) as ws:
        error = ws.receive_json()
        assert error["type"] == "error"
        assert "speech-private-key" not in json.dumps(error)
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()
    assert client.get(f"/api/v1/runtime/sessions/{session_id}").json()["status"] == "ended"


def test_tool_secret_migration_is_idempotent(client, engine):
    from app.tool_secrets import migrate_tool_secrets

    with engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE tools SET auth_secret = 'legacy-private-key' "
                "WHERE id = 'tool_check_availability'"
            )
        )
    assert migrate_tool_secrets(engine) == 1
    assert migrate_tool_secrets(engine) == 0
    with engine.connect() as conn:
        assert (
            "legacy-private-key"
            not in conn.execute(text("SELECT auth_secret FROM tools")).scalars().all()
        )


def test_published_release_pins_prompts_knowledge_and_connections(client, engine, provider_http):
    from app.core.config import get_settings
    from app.publication import AgentRelease

    connection = create_connection(client)
    client.put(f"{BASE}/agents/{AGENT}", json={"llm_connection_id": connection["id"]})
    client.patch(
        f"/api/v1/agents/{AGENT}", json={"system_prompt": "Original published instructions"}
    )
    published = client.post(f"/api/v1/agents/{AGENT}/publish", json={"label": "First release"})
    assert published.status_code == 201, published.text
    release_id = published.json()["id"]
    live = client.post("/api/v1/runtime/sessions", json={"agent_id": AGENT}).json()
    assert live["release_id"] == release_id
    preview_id = start(client)
    client.patch(f"/api/v1/agents/{AGENT}", json={"system_prompt": "New draft instructions"})
    other = create_connection(client, key="other-customer-key")
    client.put(f"{BASE}/agents/{AGENT}", json={"llm_connection_id": other["id"]})
    second = client.post(f"/api/v1/agents/{AGENT}/publish", json={"label": "Second release"}).json()
    assert second["id"] != release_id
    for session_id in (live["id"], preview_id):
        reply = client.post(
            f"/api/v1/runtime/sessions/{session_id}/messages",
            json={"text": "When does the pool close?"},
        )
        assert reply.status_code == 200, reply.text
        assert reply.json()["citations"]
        request = provider_http[-1]
        assert request.headers["authorization"] == "Bearer customer-private-key"
        assert (
            "Original published instructions"
            in json.loads(request.content)["messages"][0]["content"]
        )
    new_live = client.post("/api/v1/runtime/sessions", json={"agent_id": AGENT}).json()
    assert new_live["release_id"] == second["id"]
    reply = client.post(
        f"/api/v1/runtime/sessions/{new_live['id']}/messages", json={"text": "pool"}
    )
    assert reply.status_code == 200
    assert provider_http[-1].headers["authorization"] == "Bearer other-customer-key"
    # Release content has connection IDs and immutable provider metadata, never secret envelopes.
    with Session(engine) as session:
        frozen = session.get(AgentRelease, release_id)
        serialized = json.dumps(frozen.snapshot)
        assert (
            "customer-private-key" not in serialized and "credentials_encrypted" not in serialized
        )
        frozen.label = "mutated"
        with pytest.raises(RuntimeError, match="immutable"):
            session.commit()
        session.rollback()
    assert get_settings().allow_unpublished_agents  # Compatibility opt-in is test-only.


def test_workflow_edits_do_not_change_pinned_release_or_started_preview(
    client, provider_http
):
    connection = create_connection(client)
    client.put(f"{BASE}/agents/{AGENT}", json={"llm_connection_id": connection["id"]})

    def workflow(instruction: str) -> dict:
        return {
            "nodes": [
                {"id": "start", "kind": "trigger", "title": "Start", "config": {}},
                {
                    "id": "collect",
                    "kind": "agent",
                    "title": "Collect",
                    "config": {"instructions": instruction},
                },
                {"id": "close", "kind": "end", "title": "Close", "config": {}},
            ],
            "edges": [
                {"id": "e1", "from": "start", "to": "collect"},
                {"id": "e2", "from": "collect", "to": "close"},
            ],
        }

    published_workflow = client.put(
        f"/api/v1/agents/{AGENT}/workflow", json=workflow("Published workflow instructions.")
    )
    assert published_workflow.status_code == 200, published_workflow.text
    published = client.post(f"/api/v1/agents/{AGENT}/publish", json={"label": "Workflow A"})
    assert published.status_code == 201, published.text
    live = client.post("/api/v1/runtime/sessions", json={"agent_id": AGENT}).json()
    preview_id = start(client)

    edited_workflow = client.put(
        f"/api/v1/agents/{AGENT}/workflow", json=workflow("Edited workflow instructions.")
    )
    assert edited_workflow.status_code == 200, edited_workflow.text
    second = client.post(f"/api/v1/agents/{AGENT}/publish", json={"label": "Workflow B"})
    assert second.status_code == 201, second.text

    for session_id in (live["id"], preview_id):
        reply = client.post(
            f"/api/v1/runtime/sessions/{session_id}/messages", json={"text": "hello"}
        )
        assert reply.status_code == 200, reply.text
        system = json.loads(provider_http[-1].content)["messages"][0]["content"]
        assert "Published workflow instructions." in system
        assert "Edited workflow instructions." not in system

    edited_preview = start(client)
    reply = client.post(
        f"/api/v1/runtime/sessions/{edited_preview}/messages", json={"text": "hello"}
    )
    assert reply.status_code == 200, reply.text
    system = json.loads(provider_http[-1].content)["messages"][0]["content"]
    assert "Edited workflow instructions." in system
    assert "Published workflow instructions." not in system


def test_live_sessions_require_publication_and_publish_is_admin_only(
    client, monkeypatch, provider_http
):
    from app.core.config import get_settings

    settings = get_settings().model_copy(update={"allow_unpublished_agents": False})
    monkeypatch.setattr("app.runtime.get_settings", lambda: settings)
    blocked = client.post("/api/v1/runtime/sessions", json={"agent_id": AGENT})
    assert blocked.status_code == 409
    assert "Publish" in blocked.json()["detail"]
    assert start(client)
    assert client.post(f"/api/v1/agents/{AGENT}/publish", json={}).status_code == 409
    connection = create_connection(client)
    client.put(f"{BASE}/agents/{AGENT}", json={"llm_connection_id": connection["id"]})
    release = client.post(f"/api/v1/agents/{AGENT}/publish", json={}).json()
    client.post(
        "/api/v1/auth/login",
        json={"email": "viewer@oneonelabs.dev", "password": "Test-Password-123"},
    )
    assert client.post(f"/api/v1/agents/{AGENT}/publish", json={}).status_code == 403
    client.post(
        "/api/v1/auth/login", json={"email": "inni@oneonelabs.dev", "password": "Test-Password-123"}
    )
    client.post("/api/v1/auth/workspace", json={"workspace_id": "ws_acme"})
    assert client.get(f"/api/v1/agents/{AGENT}/releases").status_code == 404
    assert release["id"]


def test_pinned_knowledge_survives_reindex_and_tools_do_not_overwrite_draft(
    client, engine, provider_http
):
    from app.models import KnowledgeChunk, Tool

    connection = create_connection(client)
    client.put(f"{BASE}/agents/{AGENT}", json={"llm_connection_id": connection["id"]})
    session_id = start(client)
    with Session(engine) as session:
        for chunk in session.exec(select(KnowledgeChunk)).all():
            session.delete(chunk)
        tool = session.exec(select(Tool).where(Tool.name == "end_call")).one()
        tool.description = "New draft tool description"
        session.add(tool)
        session.commit()
    reply = client.post(f"/api/v1/runtime/sessions/{session_id}/messages", json={"text": "pool"})
    assert reply.status_code == 200 and reply.json()["citations"]
    reply = client.post(f"/api/v1/runtime/sessions/{session_id}/messages", json={"text": "goodbye"})
    assert reply.status_code == 200 and reply.json()["tool_calls"]
    with Session(engine) as session:
        assert (
            session.exec(select(Tool).where(Tool.name == "end_call")).one().description
            == "New draft tool description"
        )


def test_guardrail_edits_affect_only_new_previews(client, provider_http):
    connection = create_connection(client)
    client.put(f"{BASE}/agents/{AGENT}", json={"llm_connection_id": connection["id"]})
    old = start(client)
    rule = client.post(
        "/api/v1/guardrails",
        json={
            "agent_id": AGENT,
            "name": "New pool restriction",
            "kind": "blocklist",
            "action": "block",
            "config": {"phrases": ["pool"]},
        },
    )
    assert rule.status_code == 201, rule.text
    new = start(client)
    old_reply = client.post(f"/api/v1/runtime/sessions/{old}/messages", json={"text": "pool"})
    assert old_reply.status_code == 200 and old_reply.json()["citations"]
    count = len(provider_http)
    new_reply = client.post(f"/api/v1/runtime/sessions/{new}/messages", json={"text": "pool"})
    assert new_reply.status_code == 200 and new_reply.json()["guardrails"]
    assert len(provider_http) == count  # The new input policy blocks before the LLM.


def _eval_test(client, **overrides):
    result = client.post(
        "/api/v1/tests",
        json={
            "agent_id": AGENT,
            "name": "Shared engine regression",
            "scenario": ["pool"],
            **overrides,
        },
    )
    assert result.status_code == 201, result.text
    return result.json()["id"]


def test_evaluation_uses_guardrails_and_persists_runtime(client, provider_http):

    client.post(
        "/api/v1/guardrails",
        json={
            "agent_id": AGENT,
            "name": "Eval safety",
            "kind": "blocklist",
            "action": "block",
            "config": {"phrases": ["pool"]},
        },
    )
    test_id = _eval_test(client)
    result = client.post(f"/api/v1/tests/{test_id}/run").json()
    assert result["status"] == "passed", result
    assert result["turn_events"][0]["guardrails"]
    assert len(provider_http) == 0
    runtime = client.get(f"/api/v1/runtime/sessions/{result['runtime_session_id']}").json()
    assert runtime["status"] == "ended"
    assert result["transcript"] == [
        {"role": item["role"], "text": item["text"]} for item in runtime["transcript"]
    ]
    assert len(result["configuration_digest"]) == 64


def test_evaluation_targets_published_release_or_current_draft(client, provider_http):
    connection = create_connection(client)
    client.put(f"{BASE}/agents/{AGENT}", json={"llm_connection_id": connection["id"]})
    client.patch(
        f"/api/v1/agents/{AGENT}", json={"system_prompt": "Published evaluation instructions"}
    )
    published = client.post(f"/api/v1/agents/{AGENT}/publish", json={}).json()
    client.patch(f"/api/v1/agents/{AGENT}", json={"system_prompt": "Draft evaluation instructions"})
    other = create_connection(client, key="draft-only-key")
    client.put(f"{BASE}/agents/{AGENT}", json={"llm_connection_id": other["id"]})
    test_id = _eval_test(client)
    run = client.post(f"/api/v1/tests/{test_id}/run", json={"target": "published"}).json()
    assert run["status"] == "passed", run
    assert (
        run["release_id"] == published["id"] and run["configuration_digest"] == published["digest"]
    )
    assert (
        "Published evaluation instructions"
        in json.loads(provider_http[-1].content)["messages"][0]["content"]
    )
    assert provider_http[-1].headers["authorization"] == "Bearer customer-private-key"
    draft = client.post(f"/api/v1/tests/{test_id}/run", json={"target": "draft"}).json()
    assert draft["status"] == "passed" and draft["release_id"] is None
    assert provider_http[-1].headers["authorization"] == "Bearer draft-only-key"
    assert draft["configuration_digest"] != run["configuration_digest"]
    rejected = client.post(
        f"/api/v1/tests/{test_id}/run", json={"target": "published", "release_id": "missing"}
    )
    assert rejected.status_code == 404
    rejected = client.post(
        f"/api/v1/tests/{test_id}/run", json={"target": "draft", "release_id": published["id"]}
    )
    assert rejected.status_code == 422


def test_evaluation_stubs_tools_checks_arguments_and_suppresses_webhooks(
    client, engine, monkeypatch, provider_http
):
    from app.models import Tool, ToolCall, WebhookDelivery

    connection = create_connection(client)
    client.put(f"{BASE}/agents/{AGENT}", json={"llm_connection_id": connection["id"]})
    created = client.post(
        "/api/v1/tools",
        json={
            "name": "book_room",
            "kind": "webhook",
            "method": "POST",
            "endpoint": "https://booking.example/reserve",
            "auth_type": "bearer",
            "auth_secret": "business-private-key",
            "agent_ids": [AGENT],
            "parameters": {
                "type": "object",
                "properties": {"room": {"type": "string"}},
                "required": ["room"],
            },
        },
    )
    assert created.status_code == 201, created.text
    tool_id = created.json()["id"]

    def reply(payload, *_):
        if payload["messages"][-1]["role"] == "tool":
            return {"content": "Booking confirmed"}
        return {
            "content": "",
            "tool_calls": [
                {
                    "id": "booking-call",
                    "type": "function",
                    "function": {"name": "book_room", "arguments": '{"room":"king"}'},
                }
            ],
        }

    monkeypatch.setattr("app.runtime._post_completion", reply)
    test_id = _eval_test(
        client,
        expected_tools=["book_room"],
        tool_fixtures={
            "book_room": {"result": {"confirmation": "QA-only"}},
        },
        turn_expectations=[
            {
                "turn": 0,
                "text_contains": ["confirmed"],
                "tools": [
                    {
                        "name": "book_room",
                        "arguments": {"room": "king"},
                    }
                ],
                "max_latency_ms": 300000,
            }
        ],
    )
    with Session(engine) as session:
        deliveries = len(session.exec(select(WebhookDelivery)).all())
    run = client.post(f"/api/v1/tests/{test_id}/run").json()
    assert run["status"] == "passed", run
    event = run["turn_events"][0]["tools"][0]
    assert event["arguments"] == {"room": "king"}
    assert event["result"] == {"confirmation": "QA-only"}
    assert run["tool_mode"] == "stubbed"
    assert "business-private-key" not in json.dumps(run)
    with Session(engine) as session:
        assert session.get(Tool, tool_id).usage_count == 0
        assert len(session.exec(select(WebhookDelivery)).all()) == deliveries
        call = session.get(ToolCall, event["call_id"])
        assert call.request_method == "EVAL" and call.attempts == 0
    assert provider_http == []  # No provider probe, tool request or webhook was sent.
    # Scope restoration: ordinary tool tests still use the real HTTP adapter.
    executed = client.post(f"/api/v1/tools/{tool_id}/test", json={"arguments": {"room": "king"}})
    assert executed.status_code == 200, executed.text
    assert any(request.url.host == "booking.example" for request in provider_http)


def test_evaluation_missing_fixture_and_argument_mismatch_fail(client, monkeypatch, provider_http):
    connection = create_connection(client)
    client.put(f"{BASE}/agents/{AGENT}", json={"llm_connection_id": connection["id"]})

    def reply(payload, *_):
        if payload["messages"][-1]["role"] == "tool":
            return {"content": "No transfer available"}
        return {
            "content": "",
            "tool_calls": [
                {
                    "id": "transfer",
                    "type": "function",
                    "function": {
                        "name": "transfer_to_human",
                        "arguments": '{"department":"front desk"}',
                    },
                }
            ],
        }

    monkeypatch.setattr("app.runtime._post_completion", reply)
    test_id = _eval_test(
        client,
        expected_tools=["transfer_to_human"],
        turn_expectations=[
            {
                "turn": 0,
                "tools": [{"name": "transfer_to_human", "arguments": {"department": "billing"}}],
            }
        ],
    )
    run = client.post(f"/api/v1/tests/{test_id}/run").json()
    assert run["status"] == "failed"
    assert run["turn_events"][0]["tools"][0]["status"] == "error"
    assert any(
        check["label"].endswith("tool transfer_to_human") and not check["passed"]
        for check in run["checks"]
    )
    assert provider_http == []


def test_eval_script_validation_and_viewer_permissions(client):
    rejected = client.post(
        "/api/v1/tests",
        json={
            "agent_id": AGENT,
            "name": "Bad script",
            "scenario": ["Hello"],
            "turn_expectations": [{"turn": 2}],
        },
    )
    assert rejected.status_code == 422
    test_id = _eval_test(client)
    client.post(
        "/api/v1/auth/login",
        json={"email": "viewer@oneonelabs.dev", "password": "Test-Password-123"},
    )
    assert client.post(f"/api/v1/tests/{test_id}/run").status_code == 403


def test_eval_errors_are_redacted_and_context_is_reset(client, monkeypatch, provider_http):
    from app.evaluation_policy import evaluation_policy

    connection = create_connection(client)
    client.put(f"{BASE}/agents/{AGENT}", json={"llm_connection_id": connection["id"]})

    def failure(*args):
        raise ValueError("customer-private-key upstream details")

    monkeypatch.setattr("app.runtime._post_completion", failure)
    test_id = _eval_test(client)
    run = client.post(f"/api/v1/tests/{test_id}/run").json()
    assert run["status"] == "failed" and run["error"]
    assert "customer-private-key" not in json.dumps(run)
    assert evaluation_policy.get() is None
    assert (
        client.get(f"/api/v1/runtime/sessions/{run['runtime_session_id']}").json()["status"]
        == "ended"
    )


def test_evaluation_obeys_early_workflow_termination(client, provider_http):
    connection = create_connection(client)
    client.put(f"{BASE}/agents/{AGENT}", json={"llm_connection_id": connection["id"]})
    response = client.put(
        f"/api/v1/agents/{AGENT}/workflow",
        json={
            "nodes": [
                {"id": "start", "kind": "trigger", "title": "Start", "config": {}},
                {"id": "finish", "kind": "end", "title": "Finish", "config": {}},
            ],
            "edges": [{"id": "done", "from": "start", "to": "finish"}],
        },
    )
    assert response.status_code == 200, response.text
    test_id = _eval_test(
        client, scenario=["pool", "Another question"], turn_expectations=[{"turn": 1}]
    )
    run = client.post(f"/api/v1/tests/{test_id}/run").json()
    assert run["status"] == "failed", run
    assert run["turns"] == 1
    assert run["turn_events"][0]["session_status"] == "ended"
    assert any(
        check["label"] == "Turn 2: completed" and not check["passed"] for check in run["checks"]
    )


def test_assertion_typos_are_rejected_instead_of_silently_passing(client):
    response = client.post(
        "/api/v1/tests",
        json={
            "agent_id": AGENT,
            "name": "Typo",
            "scenario": ["Hello"],
            "turn_expectations": [{"turn": 0, "text_contain": ["expected"]}],
        },
    )
    assert response.status_code == 422
