"""Worker turns carry channel, execution mode, and the admission span link."""

import asyncio
import time
from types import SimpleNamespace

from test_voice_admission_tracing import FakeSocket, _claims
from voice_metrics_fixture import counter_value, enable_voice_telemetry

from app import telemetry


class _StaleSocket:
    async def receive(self):
        from app.voice_protocol import encode_audio

        # A well-formed frame from the previous generation: it must be dropped
        # by generation, not by the frame parser.
        return {"type": "websocket.receive", "bytes": encode_audio(2, b"\x01\x02")}

    async def send_text(self, _data):
        return None


def test_stale_generation_is_counted(monkeypatch):
    _exporter, reader = enable_voice_telemetry()

    async def run():
        from app.voice_worker import InternalVoiceIO, OwnershipGuard

        io = InternalVoiceIO(
            _StaleSocket(),
            generation=1,
            guard=OwnershipGuard(time.time() + 30, "ses", "w1", 1),
        )
        try:
            await io.receive()
        except Exception:
            pass

    asyncio.run(run())
    assert (
        counter_value(reader, "voice.stale_audio.discarded", reason="stale_generation")
        == 1
    )


def test_worker_passes_channel_and_admission_link(monkeypatch):
    enable_voice_telemetry()
    parent = telemetry.extract_trace_context(
        {"traceparent": "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"}
    )
    headers = telemetry.inject_trace_headers(
        {
            "authorization": "Bearer secret",
            "x-oneone-voice-proof": "proof",
            "x-oneone-channel": "carrier",
        },
        context=parent,
    )
    socket = FakeSocket(
        headers,
        ['{"protocol":"oneone.voice.v1","generation":1,'
         '"type":"session.start","session_id":"s1","workspace_id":"ws1"}'],
    )
    from app.voice_worker import VoiceWorkerState

    state = VoiceWorkerState(engine=None)
    captured: dict = {}

    async def fake_stream(_io, _engine, _session_id, _workspace_id, _config, **kwargs):
        captured.update(kwargs)
        return SimpleNamespace(reason="disconnected")

    monkeypatch.setattr("app.voice_worker._worker_auth", lambda _ws: True)
    monkeypatch.setattr("app.voice_worker.verify_assignment", lambda *a, **k: _claims())
    monkeypatch.setattr("app.voice_worker.consume_assignment_proof", lambda *a, **k: True)
    monkeypatch.setattr("app.voice_worker.verify_voice_session", lambda *a, **k: True)
    monkeypatch.setattr("app.voice_worker._load_runtime", lambda *a, **k: None)
    monkeypatch.setattr(
        "app.voice_worker.speech_config", lambda *a, **k: {"key": "test", "voice": "v"}
    )
    monkeypatch.setattr("app.voice_worker.stream_deepgram", fake_stream)
    monkeypatch.setattr("app.voice_worker.finish_assignment", lambda *a, **k: None)
    monkeypatch.setattr("app.voice_worker.release_voice_session", lambda *a, **k: True)

    from app.voice_worker import _voice_socket

    asyncio.run(_voice_socket(socket, state))

    assert captured["channel"] == "carrier"
    assert captured["execution_mode"] == "worker"
    links = captured["admission_links"]
    assert links
    assert links[0].context.trace_id == 0x0AF7651916CD43DD8448EB211C80319C
