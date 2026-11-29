"""Opt-in loopback benchmark with 300 ms simulated endpointing and immediate providers."""

import asyncio
import json
import socket
import threading
import time
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import pytest
import uvicorn
from test_byok import AGENT, BASE, create_connection, provider_http  # noqa: F401

from app.core.config import get_settings


@pytest.mark.usefixtures("provider_http")
def test_latency_probe(client, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    from benchmark_voice import FRAME_BYTES, benchmark

    from app.deepgram_audio import stream_deepgram
    from app.voice_pipeline import pipecat_turn_events

    # Exercise the worker's turn runner through the public audio route while
    # keeping this single-process fixture independent of a Redis installation.
    monkeypatch.setattr(
        "app.deepgram_audio.stream_deepgram",
        partial(stream_deepgram, turn_runner=pipecat_turn_events),
    )
    llm = create_connection(client)
    speech = create_connection(client, "speech")
    client.put(
        f"{BASE}/agents/{AGENT}",
        json={"llm_connection_id": llm["id"], "speech_connection_id": speech["id"]},
    ).raise_for_status()
    client.patch(
        f"/api/v1/agents/{AGENT}", json={"voice_id": "flux-haley-en"}
    ).raise_for_status()

    class Socket:
        def __init__(self, *args, **kwargs):
            self.events = asyncio.Queue()
            self.quiet = 0
            self.speech = False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        def __aiter__(self):
            return self

        async def __anext__(self):
            return await self.events.get()

        async def send(self, data):
            if isinstance(data, bytes):
                if any(data):
                    self.speech = True
                    self.quiet = 0
                elif self.speech:
                    self.quiet += 1
                    if self.quiet == 15:
                        self.speech = False
                        await self.events.put(
                            json.dumps(
                                {
                                    "type": "Results",
                                    "speech_final": True,
                                    "is_final": True,
                                    "channel": {
                                        "alternatives": [
                                            {"transcript": "What time does the pool close?"}
                                        ]
                                    },
                                }
                            )
                        )
                return
            kind = json.loads(data)["type"]
            if kind == "Speak":
                await self.events.put(json.dumps({"type": "SpeechStarted"}))
                await self.events.put(b"\0\1" * 320)
            if kind == "Flush":
                await self.events.put(json.dumps({"type": "SpeechMetadata"}))

    monkeypatch.setattr("app.deepgram_audio.connect", Socket)
    monkeypatch.setenv("ONEONE_BENCH_SESSION_TOKEN", client.cookies["oneone_session"])
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        origin = f"http://127.0.0.1:{listener.getsockname()[1]}"
        monkeypatch.setattr(get_settings(), "frontend_url", origin)
        server = uvicorn.Server(uvicorn.Config(client.app, lifespan="off", log_level="error"))
        worker = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        worker.start()
        try:
            for _ in range(200):
                if server.started:
                    break
                time.sleep(0.025)
            assert server.started
            args = SimpleNamespace(
                origin=origin, agent=AGENT, published=False, turns=20, calls=1, target_ms=1200
            )
            assert asyncio.run(benchmark(args, [b"\x00\x02" * (FRAME_BYTES // 2)] * 6))
        finally:
            server.should_exit = True
            worker.join(10)
