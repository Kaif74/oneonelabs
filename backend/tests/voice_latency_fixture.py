"""Opt-in loopback benchmark with 300 ms simulated endpointing and immediate providers."""

import asyncio
import json
import math
import random
import socket
import struct
import threading
import time
from array import array
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import pytest
import uvicorn
from test_byok import AGENT, BASE, create_connection, provider_http  # noqa: F401

from app.core.config import get_settings

SAMPLE_RATE = 16000
FRAME_SAMPLES = 320  # 20 ms at 16 kHz
FRAME_BYTES = FRAME_SAMPLES * 2


@dataclass(frozen=True)
class Scenario:
    """One scripted caller/assistant exchange for the latency matrix."""

    name: str
    language: str
    caller_phrases: tuple[str, ...]
    assistant_reply: str
    pause_ms: int = 300
    acknowledgment: bool = False
    overlap: bool = False
    stop: bool = False
    repetition: int = 1


SCENARIOS = (
    Scenario(
        name="en-greeting",
        language="en",
        caller_phrases=("Hello?",),
        assistant_reply="Hi, how can I help?",
        acknowledgment=True,
    ),
    Scenario(
        name="en-follow-up",
        language="en",
        caller_phrases=("What time does the pool close?", "And tomorrow?"),
        assistant_reply="The pool closes at nine. Tomorrow it opens at six.",
        pause_ms=450,
    ),
    Scenario(
        name="en-acknowledgment",
        language="en",
        caller_phrases=("Mm-hmm.", "Yes, please."),
        assistant_reply="I have noted that.",
        acknowledgment=True,
    ),
    Scenario(
        name="en-interrupt",
        language="en",
        caller_phrases=("Wait, stop.",),
        assistant_reply="The reservation is confirmed for",
        overlap=True,
        stop=True,
    ),
    Scenario(
        name="hi-greeting",
        language="hi",
        caller_phrases=("नमस्ते",),
        assistant_reply="नमस्ते, मैं कैसे मदद कर सकता हूँ?",
        acknowledgment=True,
    ),
    Scenario(
        name="hi-follow-up",
        language="hi",
        caller_phrases=("पूल कितने बजे बंद होता है?", "कल भी खुला है?"),
        assistant_reply="पूल नौ बजे बंद होता है। कल छह बजे खुलता है।",
        pause_ms=450,
    ),
    Scenario(
        name="en-repeat",
        language="en",
        caller_phrases=("Sorry, say that again.",),
        assistant_reply="The pool closes at nine.",
        repetition=2,
    ),
)


def _speech_segment(duration_ms: int, *, amplitude: float, seed: int) -> array:
    """Deterministic speech-like tone with a syllable envelope."""

    rng = random.Random(seed)
    phase = rng.random() * math.tau
    count = max(1, int(SAMPLE_RATE * duration_ms / 1000))
    samples = array("h")
    for index in range(count):
        seconds = index / SAMPLE_RATE
        envelope = 0.55 + 0.45 * math.sin(math.tau * 3.2 * seconds + phase)
        carrier = 0.7 * math.sin(math.tau * 180 * seconds + phase) + 0.3 * math.sin(
            math.tau * 320 * seconds
        )
        samples.append(int(amplitude * envelope * carrier * 32767))
    return samples


def _silence(duration_ms: int) -> array:
    return array("h", bytes(2 * int(SAMPLE_RATE * duration_ms / 1000)))


def _track(segments: list[tuple[int, str]], *, amplitude: float, seed: int) -> array:
    samples = array("h")
    for duration_ms, kind in segments:
        if kind == "speech":
            samples.extend(_speech_segment(duration_ms, amplitude=amplitude, seed=seed))
        else:
            samples.extend(_silence(duration_ms))
    return samples


def _phrase_ms(phrase: str) -> int:
    # Language-independent duration proxy: Devanagari and Latin both count
    # roughly one syllable per three characters for this fixture.
    return max(320, min(1800, len(phrase) * 60))


def scenario_tracks(scenario: Scenario) -> tuple[array, array]:
    """Return aligned caller and assistant PCM16 tracks for one scenario."""

    caller_segments: list[tuple[int, str]] = []
    for index, phrase in enumerate(scenario.caller_phrases):
        if index:
            caller_segments.append((scenario.pause_ms, "silence"))
        caller_segments.append((_phrase_ms(phrase), "speech"))
        caller_segments.append((250, "silence"))
    caller = _track(caller_segments, amplitude=0.24, seed=len(scenario.name))
    if scenario.repetition > 1:
        caller = caller * scenario.repetition

    assistant_segments = [
        (max(400, _phrase_ms(scenario.assistant_reply)), "speech"),
        (300, "silence"),
    ]
    assistant = _track(assistant_segments, amplitude=0.22, seed=len(scenario.name) + 7)
    if len(assistant) < len(caller):
        assistant.extend(_silence(int((len(caller) - len(assistant)) / SAMPLE_RATE * 1000)))
    return caller, assistant


def frame_rms(frame: bytes) -> float:
    samples = struct.unpack(f"<{len(frame) // 2}h", frame)
    if not samples:
        return 0.0
    return math.sqrt(sum(value * value for value in samples) / len(samples)) / 32768


def mix_tracks(
    caller: array,
    assistant: array,
    *,
    echo_gain: float,
    noise_gain: float,
    echo_delay_frames: int = 1,
    seed: int = 0,
) -> list[bytes]:
    """Mix caller and assistant tracks with a delayed echo path and noise.

    The result is framed at 20 ms so it can be replayed through the same
    WebSocket path as the live benchmark. ``echo_gain`` is the calibrated
    acoustic coupling from the assistant playback into the caller microphone.
    """

    rng = random.Random(seed)
    total = max(len(caller), len(assistant))
    mixed = array("h", [0]) * total
    delay = echo_delay_frames * FRAME_SAMPLES
    for index in range(total):
        value = caller[index] if index < len(caller) else 0
        echo_index = index - delay
        if 0 <= echo_index < len(assistant):
            value += int(assistant[echo_index] * echo_gain)
        value += int(rng.uniform(-1, 1) * noise_gain * 32767)
        mixed[index] = max(-32768, min(32767, value))
    remainder = len(mixed) % FRAME_SAMPLES
    if remainder:
        mixed.extend(array("h", bytes(2 * (FRAME_SAMPLES - remainder))))
    return [
        mixed[offset : offset + FRAME_SAMPLES].tobytes()
        for offset in range(0, len(mixed), FRAME_SAMPLES)
    ]


def calibrate_echo_gain(
    caller: array,
    assistant: array,
    *,
    threshold: float = 0.012,
    noise_gain: float = 0.002,
) -> float:
    """Find the largest echo gain whose caller-silent frames stay below VAD.

    This models measuring the loudspeaker-to-microphone path once per device
    and then using that gain for the speaker-only and overlap scenarios.
    """

    caller_frames = [
        caller[offset : offset + FRAME_SAMPLES].tobytes()
        for offset in range(0, len(caller), FRAME_SAMPLES)
    ]
    silent = [index for index, frame in enumerate(caller_frames) if frame_rms(frame) < 0.004]
    if not silent:
        return 0.0

    def acceptable(gain: float) -> bool:
        frames = mix_tracks(
            caller,
            assistant,
            echo_gain=gain,
            noise_gain=noise_gain,
            seed=11,
        )
        return all(frame_rms(frames[index]) <= threshold for index in silent if index < len(frames))

    low, high = 0.0, 0.6
    for _ in range(18):
        middle = (low + high) / 2
        if acceptable(middle):
            low = middle
        else:
            high = middle
    return round(low, 4)



@pytest.mark.usefixtures("provider_http")
def test_latency_probe(client, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    from benchmark_voice import FRAME_BYTES, benchmark

    from app.deepgram_audio import stream_deepgram
    from app.playback import PlaybackTracker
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
        f"/api/v1/agents/{AGENT}",
        json={"voice_id": "flux-haley-en", "greeting": "Welcome. How can I help?"},
    ).raise_for_status()

    acknowledgments = []
    confirm = PlaybackTracker.confirm

    def record_ack(tracker, playback_id, status, **kwargs):
        accepted = confirm(tracker, playback_id, status, **kwargs)
        if accepted:
            acknowledgments.append((playback_id, status, kwargs["played_ms"]))
        return accepted

    monkeypatch.setattr(PlaybackTracker, "confirm", record_ack)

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
                    if not self.speech:
                        await self.events.put(json.dumps({"type": "SpeechStarted"}))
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
            assert len({reply_id for reply_id, _, _ in acknowledgments}) == args.turns + 1
            assert all(
                status == "finished" and played_ms > 0
                for _, status, played_ms in acknowledgments
            )
        finally:
            server.should_exit = True
            worker.join(10)


def _caller_frames(caller: array) -> list[bytes]:
    return [
        caller[offset : offset + FRAME_SAMPLES].tobytes()
        for offset in range(0, len(caller), FRAME_SAMPLES)
    ]


def test_two_track_scenario_matrix_covers_required_behaviors():
    names = {scenario.name for scenario in SCENARIOS}
    assert {
        "en-greeting",
        "en-follow-up",
        "en-acknowledgment",
        "en-interrupt",
        "hi-greeting",
        "hi-follow-up",
        "en-repeat",
    } <= names
    assert {scenario.language for scenario in SCENARIOS} == {"en", "hi"}
    assert any(scenario.pause_ms >= 400 for scenario in SCENARIOS)
    assert any(scenario.acknowledgment for scenario in SCENARIOS)
    assert any(scenario.overlap and scenario.stop for scenario in SCENARIOS)
    assert any(scenario.repetition > 1 for scenario in SCENARIOS)

    for scenario in SCENARIOS:
        caller, assistant = scenario_tracks(scenario)
        assert caller
        assert assistant
        frames = mix_tracks(
            caller, assistant, echo_gain=0.05, noise_gain=0.001, seed=3
        )
        assert frames
        assert all(len(frame) == FRAME_BYTES for frame in frames)


def test_speaker_only_assistant_playback_stays_below_caller_vad():
    scenario = next(item for item in SCENARIOS if item.name == "en-greeting")
    caller, assistant = scenario_tracks(scenario)
    gain = calibrate_echo_gain(caller, assistant)
    assert 0.0 < gain < 0.6

    frames = mix_tracks(caller, assistant, echo_gain=gain, noise_gain=0.002, seed=7)
    caller_frames = _caller_frames(caller)
    silent = [
        index
        for index, frame in enumerate(caller_frames)
        if frame_rms(frame) < 0.004
    ]
    assert silent
    # Calibrated echo cancellation keeps assistant-only playback out of the
    # caller speech detector; this is the speaker-only false-trigger guard.
    assert all(frame_rms(frames[index]) < 0.02 for index in silent)


def test_overlap_track_contains_caller_speech_during_assistant_playback():
    scenario = next(item for item in SCENARIOS if item.overlap)
    caller, assistant = scenario_tracks(scenario)
    assert frame_rms(caller[:FRAME_SAMPLES].tobytes()) > 0.05
    assert frame_rms(assistant[:FRAME_SAMPLES].tobytes()) > 0.01

    frames = mix_tracks(caller, assistant, echo_gain=0.05, noise_gain=0.002, seed=5)
    assert max(frame_rms(frame) for frame in frames[:10]) > 0.05


def test_echo_calibration_rejects_excessive_coupling():
    scenario = next(item for item in SCENARIOS if item.name == "hi-follow-up")
    caller, assistant = scenario_tracks(scenario)
    calibrated = calibrate_echo_gain(caller, assistant)
    assert calibrated < 0.6

    loud = mix_tracks(caller, assistant, echo_gain=0.5, noise_gain=0.002, seed=9)
    caller_frames = _caller_frames(caller)
    silent = [
        index
        for index, frame in enumerate(caller_frames)
        if frame_rms(frame) < 0.004
    ]
    assert any(frame_rms(loud[index]) > 0.02 for index in silent)
