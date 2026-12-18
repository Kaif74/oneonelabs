"""A deliberate interim transcript stops the reply before the final segment."""

from __future__ import annotations

import asyncio
import json
import time

import pytest
from starlette.websockets import WebSocketDisconnect

from tests.test_byok import AGENT, BASE, ORIGIN, create_connection, start, ticket


@pytest.fixture
def provider_http(monkeypatch):
    """Pin provider host resolution so endpoint validation is deterministic."""

    monkeypatch.setattr("app.provider_connections.public_address", lambda _: "93.184.216.34")
    monkeypatch.setattr("app.deepgram_audio.public_address", lambda _: "93.184.216.34")
    return []


def test_interim_transcript_stops_the_reply(client, monkeypatch, provider_http):
    llm = create_connection(client)
    speech = create_connection(client, "speech", "speech-private-key")
    client.put(
        f"{BASE}/agents/{AGENT}",
        json={"llm_connection_id": llm["id"], "speech_connection_id": speech["id"]},
    )

    sockets: dict[str, object] = {"stt": None, "tts": None}

    class SpeechSocket:
        def __init__(self, uri, **kwargs):
            self.uri = uri
            self.queue: asyncio.Queue = asyncio.Queue()
            self.first_flush = True
            sockets["stt" if "/listen?" in uri else "tts"] = self

        async def __aenter__(self):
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
            if command["type"] == "Speak":
                await self.queue.put(b"\x00\x01" * 17000)
            elif command["type"] == "Flush":
                if not self.first_flush:
                    await self.queue.put(json.dumps({"type": "Flushed"}))
                self.first_flush = False
            elif command["type"] == "Clear":
                await self.queue.put(json.dumps({"type": "Cleared"}))

    class Gate:
        def push(self, _audio):
            return None

    async def events(engine, session_id, workspace_id, text, **options):
        yield {
            "type": "assistant.completed",
            "message": {
                "id": "m",
                "role": "agent",
                "text": text,
                "time": "",
                "tool_name": None,
                "tool_status": None,
                "latency_ms": None,
            },
            "citations": [],
            "tool_calls": [],
            "guardrails": [],
            "provider": "openai-compatible",
            "provider_error": None,
            "took_ms": 1,
            "session_status": "active",
            "workflow_state": {},
        }

    monkeypatch.setattr("app.deepgram_audio.connect", SpeechSocket)
    monkeypatch.setattr("app.deepgram_audio.build_silero_gate", Gate)
    monkeypatch.setattr("app.deepgram_audio.turn_events", events)

    session_id = start(client)
    with client.websocket_connect(
        f"/api/v1/runtime/sessions/{session_id}/audio",
        headers=ORIGIN.copy(),
        subprotocols=ticket(client, session_id, "audio"),
    ) as ws:
        assert ws.receive_json()["type"] == "audio.ready"
        while True:
            event = ws.receive()
            if event.get("text") and json.loads(event["text"])["type"] == "audio.started":
                break
        stt = sockets["stt"].queue
        stt.put_nowait(json.dumps({"type": "SpeechStarted"}))
        # One tentative hypothesis is superseded. Only the later repeated
        # prefix is stable enough to interrupt before a final transcript.
        for text in ("echo", "", "wait", "wait please"):
            stt.put_nowait(
                json.dumps(
                    {
                        "type": "Results",
                        "is_final": False,
                        "channel": {"alternatives": [{"transcript": text}]},
                    }
                )
            )
        interrupted_generation = None
        while interrupted_generation is None:
            raw = ws.receive()
            if raw.get("text"):
                event = json.loads(raw["text"])
                if event["type"] == "audio.interrupted":
                    interrupted_generation = event.get("generation")
        assert interrupted_generation >= 1
        assert stt.empty()
        ws.send_json({"type": "end"})
        with pytest.raises(WebSocketDisconnect):
            while True:
                ws.receive_json()


def test_interrupted_reply_note_reaches_the_next_turn(client, monkeypatch, provider_http):
    llm = create_connection(client)
    speech = create_connection(client, "speech", "speech-private-key")
    client.put(
        f"{BASE}/agents/{AGENT}",
        json={"llm_connection_id": llm["id"], "speech_connection_id": speech["id"]},
    )

    sockets: dict[str, object] = {"stt": None, "tts": None}
    notes: list[str | None] = []

    class SpeechSocket:
        def __init__(self, uri, **kwargs):
            self.uri = uri
            self.queue: asyncio.Queue = asyncio.Queue()
            self.first_flush = True
            sockets["stt" if "/listen?" in uri else "tts"] = self

        async def __aenter__(self):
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
            if command["type"] == "Speak":
                await self.queue.put(b"\x00\x01" * 17000)
            elif command["type"] == "Flush":
                if not self.first_flush:
                    await self.queue.put(json.dumps({"type": "Flushed"}))
                self.first_flush = False
            elif command["type"] == "Clear":
                await self.queue.put(json.dumps({"type": "Cleared"}))

    class Gate:
        def push(self, _audio):
            return None

    async def events(engine, session_id, workspace_id, text, **options):
        notes.append(options.get("delivery_note"))
        yield {
            "type": "assistant.completed",
            "message": {
                "id": "m",
                "role": "agent",
                "text": text,
                "time": "",
                "tool_name": None,
                "tool_status": None,
                "latency_ms": None,
            },
            "citations": [],
            "tool_calls": [],
            "guardrails": [],
            "provider": "openai-compatible",
            "provider_error": None,
            "took_ms": 1,
            "session_status": "active",
            "workflow_state": {},
        }

    monkeypatch.setattr("app.deepgram_audio.connect", SpeechSocket)
    monkeypatch.setattr("app.deepgram_audio.build_silero_gate", Gate)
    monkeypatch.setattr("app.deepgram_audio.turn_events", events)

    session_id = start(client)
    with client.websocket_connect(
        f"/api/v1/runtime/sessions/{session_id}/audio",
        headers=ORIGIN.copy(),
        subprotocols=ticket(client, session_id, "audio"),
    ) as ws:
        assert ws.receive_json()["type"] == "audio.ready"
        while True:
            event = ws.receive()
            if event.get("text") and json.loads(event["text"])["type"] == "audio.started":
                break
        stt = sockets["stt"].queue
        stt.put_nowait(json.dumps({"type": "SpeechStarted"}))
        for text in ("wait", "wait please"):
            stt.put_nowait(
                json.dumps(
                    {
                        "type": "Results",
                        "is_final": False,
                        "channel": {"alternatives": [{"transcript": text}]},
                    }
                )
            )
        while True:
            raw = ws.receive()
            if raw.get("text") and json.loads(raw["text"])["type"] == "audio.interrupted":
                break
        # The follow-up turn must be told what the caller heard before it cut in.
        stt.put_nowait(
            json.dumps(
                {
                    "type": "Results",
                    "is_final": True,
                    "speech_final": True,
                    "channel": {"alternatives": [{"transcript": "tell me again"}]},
                }
            )
        )
        deadline = time.monotonic() + 5
        while not notes and time.monotonic() < deadline:
            raw = ws.receive()
            if raw.get("type") == "websocket.disconnect":
                break
        ws.send_json({"type": "end"})
        with pytest.raises(WebSocketDisconnect):
            while True:
                ws.receive_json()

    assert notes
    assert notes[-1] is not None
    assert "interrupted" in notes[-1]


@pytest.mark.parametrize("use_worker_pipeline", [False, True])
def test_follow_up_waits_for_interrupted_runtime_to_release_lock(
    client, engine, monkeypatch, provider_http, use_worker_pipeline
):
    import httpx

    from app.deepgram_audio import stream_deepgram

    if use_worker_pipeline:
        pytest.importorskip("pipecat")
        from app.voice_pipeline import pipecat_turn_events

        turn_runner = pipecat_turn_events
    else:
        turn_runner = None

    llm = create_connection(client)
    speech = create_connection(client, "speech")
    client.put(
        f"{BASE}/agents/{AGENT}",
        json={"llm_connection_id": llm["id"], "speech_connection_id": speech["id"]},
    ).raise_for_status()
    session_id = start(client)

    async def run():
        incoming = asyncio.Queue()
        completed = asyncio.Event()
        read_started = asyncio.Event()
        read_cancelled = asyncio.Event()
        requested = []
        errors = []

        class BlockedResponse(httpx.AsyncByteStream):
            async def __aiter__(self):
                read_started.set()
                try:
                    await asyncio.Future()
                finally:
                    read_cancelled.set()
                yield b""

        async def provider(request):
            payload = json.loads(request.content)
            user = next(m["content"] for m in reversed(payload["messages"]) if m["role"] == "user")
            requested.append(user)
            if len(requested) == 1:
                return httpx.Response(200, stream=BlockedResponse())
            return httpx.Response(
                200,
                text='data: {"choices":[{"delta":{"content":"Follow-up answer."}}]}\n\n'
                "data: [DONE]\n\n",
            )

        class IO:
            async def receive(self):
                return await incoming.get()

            async def send_json(self, event):
                if event["type"] == "error":
                    errors.append(event)
                    completed.set()
                elif event["type"] == "assistant.completed":
                    completed.set()

            async def send_bytes(self, _data):
                pass

        class SpeechSocket:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                pass

            def __aiter__(self):
                return self

            async def __anext__(self):
                await asyncio.Future()

            async def send(self, _data):
                pass

        def send_text(text):
            incoming.put_nowait(
                {
                    "type": "websocket.receive",
                    "text": json.dumps({"type": "user_message", "text": text}),
                }
            )

        monkeypatch.setattr(
            "app.runtime._voice_http_client",
            lambda _: httpx.AsyncClient(transport=httpx.MockTransport(provider)),
        )
        monkeypatch.setattr("app.deepgram_audio.public_address", lambda _: "93.184.216.34")
        monkeypatch.setattr("app.deepgram_audio.connect", lambda *_a, **_k: SpeechSocket())
        monkeypatch.setattr("app.deepgram_audio.build_silero_gate", lambda: None)
        monkeypatch.setattr(
            "app.deepgram_audio.load_payload", lambda *_a: {"transcript": [], "turn_count": 0}
        )
        transport = asyncio.create_task(
            stream_deepgram(
                IO(),
                engine,
                session_id,
                "ws_demo",
                {"key": "test", "voice": "aura-2-asteria-en"},
                turn_runner=turn_runner,
            )
        )
        try:
            send_text("First request")
            await asyncio.wait_for(read_started.wait(), timeout=5)
            send_text("Follow-up")
            await asyncio.wait_for(completed.wait(), timeout=3)
            assert read_cancelled.is_set()
            assert requested == ["First request", "Follow-up"]
            assert errors == []
        finally:
            incoming.put_nowait({"type": "websocket.disconnect"})
            await asyncio.wait_for(transport, timeout=5)

    asyncio.run(run())
    detail = client.get(f"/api/v1/runtime/sessions/{session_id}").json()
    assert detail["turn_count"] == 1
    assert [item["text"] for item in detail["transcript"] if item["role"] == "user"] == [
        "Follow-up"
    ]
