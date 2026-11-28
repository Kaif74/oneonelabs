"""A deliberate interim transcript stops the reply before the final segment."""

from __future__ import annotations

import asyncio
import json

import pytest
from starlette.websockets import WebSocketDisconnect

from tests.test_byok import AGENT, BASE, ORIGIN, create_connection, start, ticket


@pytest.fixture
def provider_http(monkeypatch):
    """Pin provider host resolution so endpoint validation is deterministic."""

    monkeypatch.setattr("app.provider_connections.public_address", lambda _: "93.184.216.34")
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
            "message": {"id": "m", "role": "agent", "text": text, "time": "",
                        "tool_name": None, "tool_status": None, "latency_ms": None},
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
        # The caller starts speaking over the greeting; the interim transcript is
        # deliberate, so the reply stops now rather than at the final segment.
        sockets["stt"].queue.put_nowait(
            json.dumps(
                {
                    "type": "Results",
                    "is_final": False,
                    "channel": {"alternatives": [{"transcript": "wait"}]},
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
        ws.send_json({"type": "end"})
        with pytest.raises(WebSocketDisconnect):
            while True:
                ws.receive_json()
