"""Synthetic turns over the authenticated in-process Browser Voice WebSocket."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import struct
import subprocess
import time
from pathlib import Path

import anyio
import httpx

from tests.test_byok import AGENT, BASE, ORIGIN, create_connection, start, ticket

_GREETING = "Welcome to the fictional help desk."
_FIRST_QUESTION = "Where can I find the pool?"
_SECOND_QUESTION = "Please give walking directions instead."
_FIRST_ANSWER = "The pool is beyond the lobby."
_SECOND_ANSWER = "Walk past the garden and turn right."
_RATE = 48_000


def _pcm(sample: int, frames: int = _RATE // 10) -> bytes:
    return struct.pack("<h", sample) * frames


_GREETING_PCM, _FIRST_PCM, _SECOND_PCM, _STALE_PCM = map(_pcm, (2000, 4000, -6000, 8000))
_MIC_PCM = tuple(_pcm(marker, 320) for marker in (100, 200, 300))


def _nova_result(text, *, final=False):
    return {
        "type": "Results",
        "is_final": final,
        "speech_final": final,
        "channel": {"alternatives": [{"transcript": text}]},
    }


class _MockSpeech:
    """Each fake recognition result is triggered by a distinct raw mic frame."""

    def __init__(self):
        self.mic = []
        self.spoken = []
        self.first_flush = asyncio.Event()
        self.cleared = 0

    def connect(self, uri, **_options):
        host = "wss://api.deepgram.com"
        assert uri.startswith((f"{host}/v1/listen?", f"{host}/v1/speak?"))
        speech = self
        recognition = "/listen?" in uri

        class Socket:
            def __init__(self):
                self.events = asyncio.Queue()
                self.held_reply = False

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_exc):
                return False

            def __aiter__(self):
                return self

            async def __anext__(self):
                return await self.events.get()

            def emit(self, event):
                self.events.put_nowait(json.dumps(event) if isinstance(event, dict) else event)

            async def send(self, data):
                if recognition:
                    if isinstance(data, str):
                        assert json.loads(data) == {"type": "KeepAlive"}
                        return
                    speech.mic.append(data)
                    if data == _MIC_PCM[0]:
                        self.emit({"type": "SpeechStarted"})
                        self.emit(_nova_result(_FIRST_QUESTION, final=True))
                    elif data == _MIC_PCM[1]:
                        self.emit({"type": "SpeechStarted"})
                        self.emit(_nova_result("Please give"))
                        self.emit(_nova_result("Please give walking directions"))
                    elif data == _MIC_PCM[2]:
                        self.emit(_nova_result(_SECOND_QUESTION, final=True))
                    else:
                        raise AssertionError("Unexpected synthetic microphone frame")
                    return

                command = json.loads(data)
                kind = command["type"]
                if kind == "Speak":
                    text = command["text"].strip()
                    speech.spoken.append(text)
                    if text == _GREETING:
                        self.emit(_GREETING_PCM)
                    elif text == _FIRST_ANSWER:
                        self.held_reply = True
                        self.emit(_FIRST_PCM)
                    elif text == _SECOND_ANSWER:
                        self.emit(_SECOND_PCM)
                    else:
                        raise AssertionError(f"Unexpected synthetic speech request: {text}")
                elif kind == "Flush":
                    if self.held_reply:
                        # The first real reply has PCM but still has audio in flight.
                        speech.first_flush.set()
                    else:
                        self.emit({"type": "Flushed"})
                elif kind == "Clear":
                    assert self.held_reply and speech.first_flush.is_set()
                    speech.cleared += 1
                    self.held_reply = False
                    self.emit(_STALE_PCM)
                    self.emit({"type": "Cleared"})
                else:
                    raise AssertionError(f"Unexpected synthetic speech command: {kind}")

        return Socket()


def _render_wire_trace(trace):
    """Optional Node replay of the exact synthetic PCM emitted by the real route."""
    repo = Path(__file__).resolve().parents[2]
    if os.environ.get("ONEONE_VOICE_REGRESSION_RENDER") != "1":
        return
    run = subprocess.run(
        ["node", str(repo / "scripts/check_browser_voice_trace.mjs")],
        input=json.dumps(trace),
        text=True,
        capture_output=True,
        timeout=10,
        check=False,
    )
    assert run.returncode == 0, run.stderr or run.stdout
    assert run.stdout.strip() == "offline-worklet-pass"


def test_authenticated_browser_voice_recovers_from_barge_in(client, monkeypatch, caplog):
    speech = _MockSpeech()
    requests = []
    answers = {_FIRST_QUESTION: _FIRST_ANSWER, _SECOND_QUESTION: _SECOND_ANSWER}

    def model(request):
        assert request.url.path.endswith("/chat/completions")
        payload = json.loads(request.content)
        assert payload["stream"] is True
        question = [
            message["content"] for message in payload["messages"] if message["role"] == "user"
        ][-1]
        # Preserve the real runtime's user message wrapping in the test.
        matches = [key for key in answers if key in question]
        assert len(matches) == 1, question
        requests.append(matches[0])
        events = [
            {"choices": [{"delta": {"content": answers[matches[0]]}, "finish_reason": None}]},
            {"choices": [{"delta": {}, "finish_reason": "stop"}]},
        ]
        return httpx.Response(
            200,
            text="".join(f"data: {json.dumps(event)}\n\n" for event in events) + "data: [DONE]\n\n",
            headers={"content-type": "text/event-stream"},
        )

    def no_network(*_args, **_kwargs):
        raise AssertionError("Unexpected real HTTP request in synthetic Browser Voice preview")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", no_network)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", no_network)
    monkeypatch.setattr("app.provider_connections.public_address", lambda _: "93.184.216.34")
    monkeypatch.setattr("app.deepgram_audio.public_address", lambda _: "93.184.216.34")
    monkeypatch.setattr("app.deepgram_audio.connect", speech.connect)
    monkeypatch.setattr("app.deepgram_audio.build_silero_gate", lambda: None)
    monkeypatch.setattr(
        "app.runtime._voice_http_client",
        lambda _: httpx.AsyncClient(transport=httpx.MockTransport(model)),
    )
    llm = create_connection(client)
    stt_tts = create_connection(client, "speech", "fixture-speech-key")
    client.put(
        f"{BASE}/agents/{AGENT}",
        json={"llm_connection_id": llm["id"], "speech_connection_id": stt_tts["id"]},
    ).raise_for_status()
    client.patch(f"/api/v1/agents/{AGENT}", json={"first_message": _GREETING}).raise_for_status()

    session = start(client)
    trace = []
    with client.websocket_connect(
        f"/api/v1/runtime/sessions/{session}/audio?output_rate={_RATE}",
        headers=ORIGIN.copy(),
        subprotocols=ticket(client, session, "audio"),
    ) as ws:
        deadline = time.monotonic() + 12
        events = []
        audio = []

        async def receive():
            # The TestClient's public receive() has no timeout. Bound the
            # mock stream directly so a regression cannot hang the CI job.
            with anyio.fail_after(max(0, deadline - time.monotonic())):
                return await ws._send_rx.receive()

        def until(predicate):
            while True:
                frame = ws.portal.call(receive)
                if frame["type"] == "websocket.close":
                    trace.append({"type": "close", "code": frame["code"]})
                    assert predicate(frame), frame
                    return frame
                assert frame["type"] == "websocket.send", frame
                if frame.get("bytes") is not None:
                    data = frame["bytes"]
                    audio.append(data)
                    trace.append({"type": "pcm", "pcm": base64.b64encode(data).decode()})
                    if predicate({"type": "pcm"}):
                        return frame
                else:
                    event = json.loads(frame["text"])
                    assert event["type"] != "error", event
                    events.append(event)
                    if event["type"] in {"audio.started", "audio.interrupted", "audio.completed"}:
                        trace.append({
                            key: event[key]
                            for key in ("type", "playback_id", "sample_rate")
                            if key in event
                        })
                    if predicate(event):
                        return event

        def event(kind, turn=None):
            return until(
                lambda item: item["type"] == kind and (turn is None or item.get("turn_id") == turn)
            )

        ready = event("audio.ready")
        assert (ready["format"], ready["channels"], ready["sample_rate"]) == ("pcm16", 1, 16_000)
        assert ws.accepted_subprotocol == "oneone.runtime.v1"
        assert ready["stt_provider"] == "deepgram-nova-3"
        assert ready["tts_provider"] == "deepgram-aura-2"
        greeting = event("audio.started", "greeting")
        assert greeting["sample_rate"] == _RATE
        greeting_end = event("audio.completed", "greeting")
        assert greeting_end["playback_id"] == greeting["playback_id"]
        assert b"".join(audio) == _GREETING_PCM
        ws.send_json({
            "type": "playback.progress", "state": "drained",
            "playback_id": greeting["playback_id"], "played_samples": len(_GREETING_PCM) // 2,
        })

        ws.send_bytes(_MIC_PCM[0])
        first = event("audio.started", "t1")
        if not any(e["type"] == "assistant.completed" and e["turn_id"] == "t1" for e in events):
            event("assistant.completed", "t1")
        if len(audio) == 1:
            until(lambda item: item["type"] == "pcm")
        assert b"".join(audio) == _GREETING_PCM + _FIRST_PCM

        async def first_flush():
            with anyio.fail_after(max(0, deadline - time.monotonic())):
                await speech.first_flush.wait()

        ws.portal.call(first_flush)
        ws.send_bytes(_MIC_PCM[1])
        cut = event("audio.interrupted", "t1")
        assert cut["playback_id"] == first["playback_id"]
        assert cut["generation"] > first["generation"]
        assert b"".join(audio) == _GREETING_PCM + _FIRST_PCM
        ws.send_json({
            "type": "playback.progress", "state": "stopped",
            "playback_id": first["playback_id"], "played_samples": _RATE // 50,
        })

        ws.send_bytes(_MIC_PCM[2])
        second = event("audio.started", "t2")
        assert second["playback_id"] not in {greeting["playback_id"], first["playback_id"]}
        assert second["generation"] >= cut["generation"] > first["generation"]
        end = event("audio.completed", "t2")
        assert end["playback_id"] == second["playback_id"]
        heard = [item["text"] for item in events if item["type"] == "transcript.user"]
        assert heard == list(answers)
        completed = [
            item["message"]["text"] for item in events if item["type"] == "assistant.completed"
        ]
        assert completed == list(answers.values())
        ws.send_json({
            "type": "playback.progress", "state": "drained",
            "playback_id": second["playback_id"], "played_samples": len(_SECOND_PCM) // 2,
        })
        ws.send_json({"type": "end"})
        # The very next frame must be the clean close, not orphaned PCM or an error.
        before_end = len(trace), len(events)
        closed = until(lambda item: item["type"] == "websocket.close")
        assert closed["code"] == 1000
        assert (len(trace), len(events)) == (before_end[0] + 1, before_end[1])
        assert b"".join(audio) == _GREETING_PCM + _FIRST_PCM + _SECOND_PCM

    detail = client.get(f"/api/v1/runtime/sessions/{session}").json()
    assert detail["status"] == "ended" and detail["turn_count"] == 2
    assert [(item["role"], item["text"]) for item in detail["transcript"]] == [
        ("agent", _GREETING),
        ("user", _FIRST_QUESTION),
        ("agent", _FIRST_ANSWER),
        ("user", _SECOND_QUESTION),
        ("agent", _SECOND_ANSWER),
    ]
    assert speech.mic == list(_MIC_PCM)
    assert speech.spoken == [_GREETING, _FIRST_ANSWER, _SECOND_ANSWER]
    assert speech.cleared == 1
    assert requests == list(answers)
    assert not any("Speech session failed" in record.getMessage() for record in caplog.records)
    _render_wire_trace(trace)
