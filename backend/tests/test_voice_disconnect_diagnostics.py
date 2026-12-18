"""Drive Browser Voice with synthetic input and fake Deepgram sockets."""

import asyncio
import json

import pytest
from test_voice_turn_state import IO, _FakeSocket, voice_session
from websockets.exceptions import ConnectionClosedError
from websockets.frames import Close

_PRIVATE = "PRIVATE_DETAIL_NEVER_LOG"
_PUBLIC_ERROR = {
    "type": "error",
    "code": "speech_connection_failed",
    "detail": "Voice connection failed; check the assigned providers",
}


def _failures(caplog):
    return [
        r.getMessage() for r in caplog.records
        if r.name == "oneone.deepgram" and r.getMessage().startswith("Speech session failed:")
    ]


def _assert_failure(caplog, stage, category, close_code=None):
    suffix = f" provider_close_code={close_code}" if close_code is not None else ""
    assert _failures(caplog) == [
        f"Speech session failed: speech_connection_failed stage={stage} category={category}{suffix}"
    ]
    assert _PRIVATE not in caplog.text


@pytest.mark.parametrize(("command", "stage"), [("Speak", "speak"), ("Flush", "flush")])
def test_greeting_write_failure_keeps_public_error(monkeypatch, caplog, command, stage):
    send = _FakeSocket.send

    async def fail_greeting(socket, data):
        if not socket.is_stt and isinstance(data, str) and json.loads(data)["type"] == command:
            raise OSError(_PRIVATE)
        await send(socket, data)

    monkeypatch.setattr(_FakeSocket, "send", fail_greeting)

    async def run():
        async with voice_session(monkeypatch, greeting="A synthetic greeting") as (_fake, io):
            result = await asyncio.wait_for(io.transport, 3)
            assert result.reason == "error"
            assert io.typed("error") == [_PUBLIC_ERROR]

    asyncio.run(run())
    _assert_failure(caplog, f"greeting.{stage}", "io_error")


@pytest.mark.parametrize(("lane", "close_code"), [("stt", 1011), ("tts", 1013)])
def test_upstream_read_close_after_greeting_pcm(monkeypatch, caplog, lane, close_code):
    receive = _FakeSocket.__anext__

    async def receive_or_fail(socket):
        event = await receive(socket)
        if isinstance(event, Exception):
            raise event
        return event

    monkeypatch.setattr(_FakeSocket, "__anext__", receive_or_fail)

    async def run():
        async with voice_session(monkeypatch, greeting="A synthetic greeting") as (fake, io):
            await io.wait_until(lambda: io.audio, label="synthetic greeting PCM")
            error = ConnectionClosedError(Close(close_code, _PRIVATE), None)
            getattr(fake, lane).put_nowait(error)
            result = await asyncio.wait_for(io.transport, 3)
            assert result.reason == "error"
            assert io.typed("error") == [_PUBLIC_ERROR]

    asyncio.run(run())
    _assert_failure(caplog, f"{lane}.read", "socket_closed", close_code)


def test_invalid_browser_pcm_is_not_an_upstream_error(monkeypatch, caplog):
    async def run():
        async with voice_session(monkeypatch) as (_fake, io):
            io.incoming.put_nowait({"type": "websocket.receive", "bytes": b"\x01"})
            result = await asyncio.wait_for(io.transport, 3)
            assert result.reason == "error"
            assert io.typed("error") == [_PUBLIC_ERROR]

    asyncio.run(run())
    _assert_failure(caplog, "browser.pcm", "invalid_data")


def test_browser_receive_timeout_is_not_an_upstream_error(monkeypatch, caplog):
    class TimeoutIO(IO):
        async def receive(self):
            raise TimeoutError(_PRIVATE)

    async def run():
        async with voice_session(monkeypatch, io_class=TimeoutIO) as (_fake, io):
            result = await asyncio.wait_for(io.transport, 3)
            assert result.reason == "error"
            assert io.typed("error") == [_PUBLIC_ERROR]

    asyncio.run(run())
    _assert_failure(caplog, "browser.receive", "timeout")


def test_pcm_upstream_write_failure_is_not_bad_browser_input(monkeypatch, caplog):
    send = _FakeSocket.send

    async def fail_stt(socket, data):
        if socket.is_stt and isinstance(data, bytes):
            raise OSError(_PRIVATE)
        await send(socket, data)

    monkeypatch.setattr(_FakeSocket, "send", fail_stt)

    async def run():
        async with voice_session(monkeypatch) as (_fake, io):
            io.incoming.put_nowait({"type": "websocket.receive", "bytes": b"\x00\x01"})
            result = await asyncio.wait_for(io.transport, 3)
            assert result.reason == "error"
            assert io.typed("error") == [_PUBLIC_ERROR]

    asyncio.run(run())
    _assert_failure(caplog, "stt.write", "io_error")


def test_first_observed_failure_survives_concurrent_socket_failures(monkeypatch, caplog):
    receive = _FakeSocket.__anext__

    async def receive_or_fail(socket):
        event = await receive(socket)
        if isinstance(event, Exception):
            raise event
        return event

    monkeypatch.setattr(_FakeSocket, "__anext__", receive_or_fail)

    async def run():
        async with voice_session(monkeypatch, greeting="A synthetic greeting") as (fake, io):
            await io.wait_until(lambda: io.audio, label="synthetic greeting PCM")
            fake.tts.put_nowait(ConnectionClosedError(Close(1013, _PRIVATE), None))
            fake.stt.put_nowait(ConnectionClosedError(Close(1011, _PRIVATE), None))
            result = await asyncio.wait_for(io.transport, 3)
            assert result.reason == "error"
            assert io.typed("error") == [_PUBLIC_ERROR]

    asyncio.run(run())
    _assert_failure(caplog, "tts.read", "socket_closed", 1013)


def test_normal_end_does_not_emit_failure(monkeypatch, caplog):
    async def run():
        async with voice_session(monkeypatch, greeting="A synthetic greeting") as (_fake, io):
            await io.wait_until(lambda: io.audio, label="synthetic greeting PCM")
            io.send_control({"type": "end"})
            result = await asyncio.wait_for(io.transport, 3)
            assert result.reason == "ended"
            assert not io.typed("error")

    asyncio.run(run())
    assert not _failures(caplog)
