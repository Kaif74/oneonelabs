"""Every audio hangup path finalizes, releases the socket lease, and closes cleanly.

Client disconnect, End call, and a server-driven terminal reply all funnel
through the same guarded close path. A peer that already closed must not surface
as an uncaught ``WebSocketDisconnect``.
"""

from __future__ import annotations

import asyncio
import json
import time

import pytest
from starlette.websockets import WebSocketDisconnect

from app import limits
from app.api.routes.runtime import _close_browser_socket
from tests.test_byok import AGENT, BASE, ORIGIN, create_connection, start, ticket


@pytest.fixture
def provider_http(monkeypatch):
    monkeypatch.setattr("app.provider_connections.public_address", lambda _: "93.184.216.34")
    monkeypatch.setattr("app.deepgram_audio.public_address", lambda _: "93.184.216.34")
    return []


def _bind(client) -> None:
    llm = create_connection(client)
    speech = create_connection(client, "speech", "speech-private-key")
    response = client.put(
        f"{BASE}/agents/{AGENT}",
        json={"llm_connection_id": llm["id"], "speech_connection_id": speech["id"]},
    )
    assert response.status_code == 200, response.text


def _install(monkeypatch, *, terminal: bool) -> None:
    class SpeechSocket:
        def __init__(self, uri, **kwargs):
            self.uri = uri
            self.queue: asyncio.Queue = asyncio.Queue()
            self.aura = "/v1/speak?" in uri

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
            kind = command["type"]
            if kind == "Speak":
                await self.queue.put(b"\x00\x01" * 512)
            elif kind == "Flush":
                await self.queue.put(
                    json.dumps({"type": "Flushed" if self.aura else "SpeechMetadata"})
                )
            elif kind in {"Clear", "Interrupt"}:
                await self.queue.put(
                    json.dumps({"type": "Cleared" if self.aura else "SpeechInterrupted"})
                )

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
            "session_status": "ended" if terminal else "active",
            "workflow_state": {},
        }

    monkeypatch.setattr("app.deepgram_audio.connect", SpeechSocket)
    monkeypatch.setattr("app.deepgram_audio.build_silero_gate", Gate)
    monkeypatch.setattr("app.deepgram_audio.turn_events", events)


def _open(client, session_id):
    return client.websocket_connect(
        f"/api/v1/runtime/sessions/{session_id}/audio",
        headers=ORIGIN.copy(),
        subprotocols=ticket(client, session_id, "audio"),
    )


def _drain_until_close(ws) -> None:
    while True:
        message = ws.receive()
        if message["type"] == "websocket.close":
            return


def _wait(predicate, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


def _assert_finalized(client, session_id: str) -> None:
    def ended() -> bool:
        detail = client.get(f"/api/v1/runtime/sessions/{session_id}").json()
        return detail["status"] == "ended" and detail["ended_at"] is not None

    assert _wait(ended), "session was not finalized"
    assert _wait(lambda: session_id not in limits._local_sockets), "socket lease was not released"


def test_close_helper_swallows_peer_disconnect() -> None:
    class Gone:
        async def close(self, code: int = 1000):
            raise WebSocketDisconnect(code)

    class AlreadyClosed:
        async def close(self, code: int = 1000):
            raise RuntimeError("close frame already sent")

    # Neither path may raise.
    asyncio.run(_close_browser_socket(Gone()))
    asyncio.run(_close_browser_socket(AlreadyClosed()))


def test_end_call_finalizes_and_releases_lease(client, monkeypatch, provider_http):
    _bind(client)
    _install(monkeypatch, terminal=False)
    session_id = start(client)
    with _open(client, session_id) as ws:
        assert ws.receive_json()["type"] == "audio.ready"
        ws.send_json({"type": "end", "outcome": "Preview ended"})
        _drain_until_close(ws)
    _assert_finalized(client, session_id)


def test_client_disconnect_finalizes_and_releases_lease(client, monkeypatch, provider_http):
    _bind(client)
    _install(monkeypatch, terminal=False)
    session_id = start(client)
    with _open(client, session_id) as ws:
        assert ws.receive_json()["type"] == "audio.ready"
    _assert_finalized(client, session_id)


def test_server_driven_end_finalizes_and_releases_lease(client, monkeypatch, provider_http):
    _bind(client)
    _install(monkeypatch, terminal=True)
    session_id = start(client)
    with _open(client, session_id) as ws:
        assert ws.receive_json()["type"] == "audio.ready"
        ws.send_json({"type": "user_message", "text": "Bye"})
        _drain_until_close(ws)
    _assert_finalized(client, session_id)