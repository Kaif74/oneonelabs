"""Every audio hangup path finalizes, releases the socket lease, and closes cleanly.

Client disconnect, End call, and a server-driven terminal reply all funnel
through the same guarded close path. A peer that already closed must not surface
as an uncaught ``WebSocketDisconnect``.
"""

from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace

import pytest
from anyio import CancelScope
from starlette.websockets import WebSocketDisconnect

from app import limits
from app.api.routes.runtime import _close_browser_socket, stream_audio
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


def _install(monkeypatch, *, terminal: bool, hold_terminal_audio: bool = False) -> None:
    from app.deepgram_audio import BrowserVoiceIO

    held_socket = None
    terminal_flushed = False
    stop_acknowledged = False
    original_send_json = BrowserVoiceIO.send_json

    async def release_terminal_audio():
        if terminal_flushed and stop_acknowledged:
            assert held_socket is not None
            await held_socket.queue.put(b"\xfe\x01" * 512)
            await held_socket.queue.put(
                json.dumps({"type": "Flushed" if held_socket.aura else "SpeechMetadata"})
            )

    async def send_json(io, event):
        nonlocal stop_acknowledged
        await original_send_json(io, event)
        if hold_terminal_audio and event.get("request_id") == "stop-final":
            stop_acknowledged = True
            await release_terminal_audio()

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
            nonlocal held_socket, terminal_flushed
            if isinstance(data, bytes):
                return
            command = json.loads(data)
            kind = command["type"]
            if kind == "Speak":
                if hold_terminal_audio and command["text"].strip() == "Final reply":
                    held_socket = self
                else:
                    pcm = b"\x00\x01" * 512
                    await self.queue.put(pcm[:3])
                    await self.queue.put(pcm[3:])
            elif kind == "Flush":
                if held_socket is self:
                    terminal_flushed = True
                    await release_terminal_audio()
                    return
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
        if hold_terminal_audio:
            yield {"type": "assistant.delta", "text": "Final reply "}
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
    if hold_terminal_audio:
        monkeypatch.setattr(BrowserVoiceIO, "send_json", send_json)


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
        assert ws.receive_json()["type"] == "audio.started"
        assert ws.receive_bytes() == b"\x00\x01"
        assert ws.receive_bytes() == b"\x00\x01" * 511
        ws.send_json({"type": "end", "outcome": "Preview ended"})
        _drain_until_close(ws)
    _assert_finalized(client, session_id)
    session = client.get(f"/api/v1/runtime/sessions/{session_id}").json()
    review = client.get(f"/api/v1/conversations/{session['conversation_id']}")
    assert review.status_code == 200, review.text
    # This path normal-closes without a JSON ack. The explicit outcome must
    # be persisted before disconnect cleanup can apply a default.
    assert review.json()["outcome"] == "Preview ended"


def test_client_disconnect_finalizes_and_releases_lease(client, monkeypatch, provider_http):
    _bind(client)
    _install(monkeypatch, terminal=False)
    session_id = start(client)
    with _open(client, session_id) as ws:
        assert ws.receive_json()["type"] == "audio.ready"
        ws.close()
        _drain_until_close(ws)
    _assert_finalized(client, session_id)


def test_handler_cancellation_still_finalizes_and_releases_lease(client, engine, monkeypatch):
    session_id = start(client)

    class Socket:
        app = SimpleNamespace(state=SimpleNamespace(engine=engine))
        scope = {}
        closed = False

        async def close(self, code=1000):
            self.closed = True

    def authorize(websocket, target, transport):
        assert transport == "audio"
        assert limits.acquire_socket(target, "test-lease")
        websocket.scope["oneone_socket_lease"] = "test-lease"
        return "ws_demo"

    async def run():
        socket = Socket()
        with CancelScope() as disconnect:

            async def cancel_handler(*_args):
                disconnect.cancel()
                await asyncio.sleep(0)

            monkeypatch.setattr("app.api.routes.runtime.authorize_socket", authorize)
            monkeypatch.setattr("app.api.routes.runtime._stream_audio", cancel_handler)
            await stream_audio(socket, session_id)
        assert disconnect.cancelled_caught
        assert socket.closed

    asyncio.run(run())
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


def test_manual_stop_discards_delayed_terminal_audio(client, monkeypatch, provider_http):
    _bind(client)
    _install(monkeypatch, terminal=True, hold_terminal_audio=True)
    session_id = start(client)

    with _open(client, session_id) as ws:
        assert ws.receive_json()["type"] == "audio.ready"
        while True:
            message = ws.receive()
            if message.get("text") and json.loads(message["text"])["type"] == "audio.completed":
                break
        ws.send_json({"type": "user_message", "text": "Bye"})
        while ws.receive_json()["type"] != "assistant.completed":
            pass
        ws.send_json({"type": "interrupt", "request_id": "stop-final"})
        event = ws.receive_json()
        assert event["type"] == "audio.interrupted"
        assert event["request_id"] == "stop-final"
        assert ws.receive_json()["type"] == "audio.completed"
        assert ws.receive()["type"] == "websocket.close"

    _assert_finalized(client, session_id)


def test_outer_cleanup_finalizes_only_authorized_sessions(client, monkeypatch):
    async def skip_transport_cleanup(websocket, _session_id, _workspace_id):
        await websocket.accept(subprotocol="oneone.runtime.v1")

    monkeypatch.setattr("app.api.routes.runtime._stream_audio", skip_transport_cleanup)
    session_id = start(client)
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f"/api/v1/runtime/sessions/{session_id}/audio"):
            pass
    assert client.get(f"/api/v1/runtime/sessions/{session_id}").json()["status"] == "active"

    with _open(client, session_id) as ws:
        _drain_until_close(ws)
    _assert_finalized(client, session_id)
