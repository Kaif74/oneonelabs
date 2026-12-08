"""Shared replay fixtures for the voice-quality tracks.

Two things live here:

* ``test_latency_probe`` - the existing opt-in loopback latency benchmark with
  simulated endpointing and immediate providers.
* ``run_replay`` and friends - a thin wrapper around the offline Node replay
  harness ``scripts/replay_voice.mjs`` that reproduces the playback baseline and
  fidelity comparisons. Other tracks import ``run_replay`` to reuse the same
  deterministic fixtures instead of inventing their own.

The replay harness is SIMULATED/OFFLINE: it loads the real
``public/voice-playback.js`` in a Node AudioWorkletProcessor shim, not a browser.
Every report is labelled accordingly.

One-command reproduction (from the repository root)::

    node scripts/replay_voice.mjs --scenario all

Focused tests::

    backend/.venv/Scripts/python.exe -m pytest backend/tests/test_voice_replay.py -q
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

# Imported at module level so pytest can resolve the provider_http fixture used
# by test_latency_probe, matching the original fixture contract. conftest.py
# already imports the app for the suite, so this adds no meaningful cost.
from test_byok import AGENT, BASE, create_connection, provider_http  # noqa: F401

from app.core.config import get_settings

REPO_ROOT = Path(__file__).resolve().parents[2]
REPLAY_SCRIPT = REPO_ROOT / "scripts" / "replay_voice.mjs"
WORKLET_PATH = REPO_ROOT / "public" / "voice-playback.js"

# Prior audit simulation, for reference. Keys are the delivery offsets in ms
# applied from packet 16 in the 50x20 ms @ 48 kHz baseline; values are the
# measured internal silence in ms.
PRIOR_BASELINE_SILENCE_MS = {0: 0.0, 50: 70.7, 70: 92.0, 100: 121.3, 150: 172.0}


def node_executable() -> str | None:
    """Return the Node executable path, or None when Node is unavailable."""
    return shutil.which("node") or shutil.which("node.exe")


def run_replay(
    scenario: str = "all",
    *,
    delay: float | None = None,
    source_rate: int | None = None,
    device_rate: int | None = None,
    render_block: int | None = None,
    emit_audio: Path | None = None,
    timeout: float = 120.0,
) -> dict[str, Any]:
    """Run the offline replay harness and return the parsed JSON report.

    Raises ``RuntimeError`` if Node is missing or the harness exits non-zero."""
    node = node_executable()
    if node is None:
        raise RuntimeError("Node.js is required for the offline replay harness")
    command = [node, str(REPLAY_SCRIPT), "--scenario", scenario, "--json"]
    if delay is not None:
        command += ["--delay", str(delay)]
    if source_rate is not None:
        command += ["--source-rate", str(source_rate)]
    if device_rate is not None:
        command += ["--device-rate", str(device_rate)]
    if render_block is not None:
        command += ["--render-block", str(render_block)]
    if emit_audio is not None:
        emit_audio.mkdir(parents=True, exist_ok=True)
        command += ["--emit-audio", str(emit_audio)]
    completed = subprocess.run(
        command,
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError(
            "replay harness failed "
            f"(exit {completed.returncode}): {completed.stderr.strip()}"
        )
    return json.loads(completed.stdout)


def baseline_by_delay(report: dict[str, Any]) -> dict[int, dict[str, Any]]:
    """Index baseline scenarios from a report by their delivery offset in ms."""
    indexed: dict[int, dict[str, Any]] = {}
    for scenario in report["scenarios"]:
        if scenario["name"].startswith("baseline-delay-"):
            delay = int(scenario["params"]["delay_ms"])
            indexed[delay] = scenario
    return indexed


def scenario_by_name(report: dict[str, Any], name: str) -> dict[str, Any]:
    for scenario in report["scenarios"]:
        if scenario["name"] == name:
            return scenario
    raise KeyError(name)


@pytest.mark.usefixtures("provider_http")
def test_latency_probe(client, monkeypatch):
    """Opt-in loopback benchmark with 300 ms simulated endpointing."""
    import asyncio
    import socket
    import threading
    import time
    from functools import partial
    from types import SimpleNamespace

    import uvicorn

    monkeypatch.syspath_prepend(str(REPO_ROOT / "scripts"))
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
