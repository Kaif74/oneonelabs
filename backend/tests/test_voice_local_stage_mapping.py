"""The local ffmpeg-whisper/flite path maps onto the shared stage names."""

import asyncio
import json
from types import SimpleNamespace

from voice_metrics_fixture import enable_voice_telemetry


class FakeWebSocket:
    def __init__(self, messages):
        self._messages = list(messages)
        self.app = SimpleNamespace(state=SimpleNamespace(engine=None))
        self.query_params = {}
        self.sent = []
        self.closed = None

    async def accept(self, subprotocol=None):
        return None

    async def send_json(self, payload):
        self.sent.append(payload)

    async def send_bytes(self, payload):
        self.sent.append(payload)

    async def receive(self):
        return self._messages.pop(0)

    async def close(self, code=1000):
        self.closed = code


def test_local_pipeline_stages_use_the_shared_names(monkeypatch):
    enable_voice_telemetry()
    recorded: list[str] = []

    import app.api.routes.runtime as route
    from app import telemetry

    real_span = telemetry.span

    def spy(name, *args, **kwargs):
        recorded.append(name)
        return real_span(name, *args, **kwargs)

    monkeypatch.setattr(route, "span", spy, raising=False)

    class FakePipeline:
        sample_rate = 16000

        async def start(self):
            return None

        async def push_audio(self, _audio):
            return None

        async def push_text(self, _text):
            return None

        async def say(self, _text):
            return None

        async def interrupt(self, _request_id=None):
            return None

        async def stop(self):
            return None

    monkeypatch.setattr("app.audio_pipeline.LocalAudioPipeline", lambda **_kw: FakePipeline())
    monkeypatch.setattr(
        "app.deepgram_audio.session_voice_readiness",
        lambda *_a, **_k: SimpleNamespace(ready=True, speech_connection_id=None, detail=""),
    )
    monkeypatch.setattr(
        route,
        "_load_for_websocket",
        lambda *_a: {"transcript": [{"role": "agent", "text": "Welcome"}], "turn_count": 0},
    )

    websocket = FakeWebSocket(
        [
            {
                "type": "websocket.receive",
                "text": json.dumps({"type": "user_message", "text": "hello"}),
            },
            {"type": "websocket.receive", "bytes": b"\x00\x00" * 160},
            {"type": "websocket.disconnect"},
        ]
    )
    asyncio.run(route._stream_audio(websocket, "ses_test", "ws_demo"))
    assert {"voice.stt", "voice.llm", "voice.tts"} <= set(recorded)
