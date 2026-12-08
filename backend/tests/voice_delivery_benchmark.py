"""Simulated delivery-timing benchmark for the direct and worker voice paths.

This is not a pytest module (no ``test_`` functions). Run from ``backend``::

    .\\.venv\\Scripts\\python.exe -m tests.voice_delivery_benchmark

It replays synthetic 20 ms PCM frames through the real gateway relay
(``_relay_connected``) and through a same-process sink that mirrors the direct
``BrowserVoiceIO`` path. All provider and socket timings are simulated; the
numbers describe relay overhead, queueing and slow-consumer backpressure rather
than a live network. Ownership-check latency uses the local registry fallback.
"""

from __future__ import annotations

import asyncio
import struct
import time
from dataclasses import dataclass, field
from unittest.mock import patch

from app.core.config import get_settings
from app.voice_gateway import _relay_connected
from app.voice_protocol import (
    AssistantDelta,
    AudioReady,
    AudioStarted,
    encode_audio,
)
from app.voice_registry import (
    admit_voice_session,
    register_worker,
    reset_local_voice_registry,
    verify_voice_session,
)
from app.voice_worker import OwnershipGuard

FRAME_MS = 20
SAMPLE_RATE = 48_000
FRAME_SAMPLES = SAMPLE_RATE * FRAME_MS // 1000
FRAME_BYTES = FRAME_SAMPLES * 2


def _pcm(index: int) -> bytes:
    return struct.pack("<H", index % 65536) * FRAME_SAMPLES


def _pct(values: list[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    position = min(len(ordered) - 1, int(round((len(ordered) - 1) * fraction)))
    return ordered[position] * 1000.0


def _frame_index(payload: bytes) -> int:
    return struct.unpack("<H", payload[:2])[0]


class _Pacer:
    """Monotonic rate limiter that is not distorted by sleep granularity.

    A strict pacer caps long-run throughput at ``1 / interval`` even when the
    event loop wakes late (modelling a socket that only accepts one frame per
    interval).
    """

    def __init__(self, interval: float, *, strict: bool = False):
        self.interval = interval
        self.strict = strict
        self.next_at: float | None = None

    async def wait(self) -> None:
        if self.interval <= 0:
            return
        now = time.perf_counter()
        if self.next_at is None:
            self.next_at = now
        wait = self.next_at - now
        if wait > 0:
            await asyncio.sleep(wait)
        if self.strict:
            self.next_at += self.interval
        else:
            self.next_at = max(self.next_at + self.interval, time.perf_counter())


@dataclass
class Result:
    label: str
    concurrency: int
    frames: int
    queue_age: list[float] = field(default_factory=list)
    send_time: list[float] = field(default_factory=list)
    max_queued_audio_ms: float = 0.0
    underrun_risk: int = 0
    dropped_progress: int = 0
    send_delay_ms: float = 0.0
    queue_size: int = 0


class _BenchBrowser:
    def __init__(self, send_delay: float):
        self.send_delay = send_delay
        self.pacer = _Pacer(send_delay, strict=True)
        self.sent: dict[int, tuple[float, float]] = {}
        self.ready = asyncio.Event()
        self.audio_count = 0

    async def receive(self):
        await asyncio.Future()

    async def send_json(self, event):
        if event.get("type") == "audio.ready":
            self.ready.set()

    async def send_bytes(self, payload):
        index = _frame_index(payload)
        start = time.perf_counter()
        await self.pacer.wait()
        self.sent[index] = (start, time.perf_counter())
        self.audio_count += 1


class _BenchWorker:
    def __init__(self):
        self._responses: asyncio.Queue = asyncio.Queue()
        self.sent: list[str] = []

    async def recv(self):
        return await self._responses.get()

    async def send(self, payload):
        if isinstance(payload, str):
            self.sent.append(payload)

    def push_bytes(self, payload: bytes):
        self._responses.put_nowait(payload)

    def push_message(self, message):
        self._responses.put_nowait(message.model_dump_json())


def _settings(queue_size: int):
    return get_settings().model_copy(update={"voice_worker_queue_size": queue_size})


async def _run_worker_session(
    session_id: str,
    *,
    frames: int,
    send_delay: float,
    pace: float,
    queue_size: int,
) -> Result:
    admission = admit_voice_session(
        session_id,
        "ws_bench",
        workspace_limit=64,
        installation_limit=64,
        lease_seconds=60,
    )
    browser = _BenchBrowser(send_delay)
    worker = _BenchWorker()
    task = asyncio.create_task(
        _relay_connected(
            browser,
            worker,
            None,
            session_id,
            "ws_bench",
            admission.worker_id,
            admission.generation,
            _settings(queue_size),
        )
    )
    result = Result("worker", 1, frames)
    enqueued: dict[int, float] = {}
    try:
        worker.push_message(
            AudioReady(
                generation=admission.generation,
                session={"id": session_id},
                sample_rate=SAMPLE_RATE,
                stt_provider="bench-stt",
                tts_provider="bench-tts",
                worker_id=admission.worker_id,
                worker_pid=1,
                playback_feedback=True,
            )
        )
        worker.push_message(
            AudioStarted(
                generation=admission.generation,
                sample_rate=SAMPLE_RATE,
                playback_id=f"reply-{session_id}",
            )
        )
        await asyncio.wait_for(browser.ready.wait(), timeout=5)
        producer = _Pacer(pace)
        for index in range(frames):
            enqueued[index] = time.perf_counter()
            worker.push_bytes(encode_audio(admission.generation, _pcm(index)))
            if index % 10 == 0:
                worker.push_message(
                    AssistantDelta(generation=admission.generation, text=f"chunk {index}")
                )
            await producer.wait()
        deadline = time.perf_counter() + FRAME_MS / 1000 * frames * 6 + 5
        while (
            browser.audio_count < frames
            and not task.done()
            and time.perf_counter() < deadline
        ):
            await asyncio.sleep(0.002)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    for index, (start, end) in browser.sent.items():
        result.queue_age.append(start - enqueued[index])
        result.send_time.append(end - start)
        # FIFO delivery: how many frames had arrived but not yet been sent when
        # this frame started playing.
        arrived = sum(1 for stamp in enqueued.values() if stamp <= start)
        backlog = arrived - index - 1
        if backlog > 0:
            result.max_queued_audio_ms = max(
                result.max_queued_audio_ms, backlog * FRAME_MS
            )
    result.underrun_risk = sum(1 for age in result.queue_age if age > FRAME_MS / 1000)
    return result


async def _run_direct_session(
    *,
    frames: int,
    send_delay: float,
    pace: float,
) -> Result:
    result = Result("direct", 1, frames)
    sent: dict[int, tuple[float, float]] = {}
    socket_pacer = _Pacer(send_delay, strict=True)
    producer = _Pacer(pace)
    for index in range(frames):
        start = time.perf_counter()
        await socket_pacer.wait()
        sent[index] = (start, time.perf_counter())
        await producer.wait()
    for _index, (start, end) in sent.items():
        result.queue_age.append(0.0)
        result.send_time.append(end - start)
    result.underrun_risk = sum(1 for age in result.queue_age if age > FRAME_MS / 1000)
    return result


async def _measure(
    *,
    path: str,
    concurrency: int,
    frames: int,
    send_delay: float,
    pace: float,
    queue_size: int = 32,
) -> Result:
    reset_local_voice_registry()
    register_worker("bench", "ws://bench/internal/voice", 64)
    if path == "worker":
        results = await asyncio.gather(
            *(
                _run_worker_session(
                    f"bench-{index}",
                    frames=frames,
                    send_delay=send_delay,
                    pace=pace,
                    queue_size=queue_size,
                )
                for index in range(concurrency)
            )
        )
    else:
        results = await asyncio.gather(
            *(
                _run_direct_session(frames=frames, send_delay=send_delay, pace=pace)
                for _ in range(concurrency)
            )
        )
    merged = Result(path, concurrency, frames * concurrency)
    merged.send_delay_ms = send_delay * 1000
    merged.queue_size = queue_size
    if results:
        merged.frames = sum(len(item.queue_age) for item in results)
    for item in results:
        merged.queue_age.extend(item.queue_age)
        merged.send_time.extend(item.send_time)
        merged.max_queued_audio_ms = max(
            merged.max_queued_audio_ms, item.max_queued_audio_ms
        )
        merged.underrun_risk += item.underrun_risk
    return merged


async def _ownership_latency(
    samples: int = 300, registry_delay: float = 0.0
) -> tuple[float, float]:
    reset_local_voice_registry()
    register_worker("bench", "ws://bench/internal/voice", 64)
    admission = admit_voice_session(
        "guard-bench",
        "ws_bench",
        workspace_limit=64,
        installation_limit=64,
        lease_seconds=60,
    )
    guard = OwnershipGuard(
        admission.lease_until, "guard-bench", admission.worker_id, admission.generation
    )
    real = verify_voice_session

    def delayed(*args, **kwargs):
        if registry_delay:
            time.sleep(registry_delay)
        return real(*args, **kwargs)

    values = []
    with patch("app.voice_worker.verify_voice_session", delayed):
        for _ in range(samples):
            start = time.perf_counter()
            await asyncio.to_thread(guard)
            values.append(time.perf_counter() - start)
    return _pct(values, 0.5), _pct(values, 0.95)


def format_table(results: list[Result], guard: tuple[float, float]) -> str:
    lines = [
        "| path | conc | send delay ms | queue | frames delivered | queue p50 ms | "
        "queue p95 ms | send p50 ms | send p95 ms | max queued audio ms | frames over 20 ms |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for item in results:
        lines.append(
            f"| {item.label} | {item.concurrency} | {item.send_delay_ms:.0f} | "
            f"{item.queue_size} | {item.frames} | "
            f"{_pct(item.queue_age, 0.5):.2f} | {_pct(item.queue_age, 0.95):.2f} | "
            f"{_pct(item.send_time, 0.5):.2f} | {_pct(item.send_time, 0.95):.2f} | "
            f"{item.max_queued_audio_ms:.0f} | {item.underrun_risk}/{len(item.queue_age)} |"
        )
    lines.append(
        f"\nOwnership guard (`asyncio.to_thread(guard)`, local registry): "
        f"p50 {guard[0]:.2f} ms, p95 {guard[1]:.2f} ms."
    )
    return "\n".join(lines)


async def main() -> None:
    guard = await _ownership_latency()
    slow_guard = await _ownership_latency(registry_delay=0.005)
    frames = 60
    results = []
    for concurrency in (1, 4):
        for send_delay in (0.0, 0.005, 0.03):
            results.append(
                await _measure(
                    path="direct",
                    concurrency=concurrency,
                    frames=frames,
                    send_delay=send_delay,
                    pace=FRAME_MS / 1000,
                )
            )
            results.append(
                await _measure(
                    path="worker",
                    concurrency=concurrency,
                    frames=frames,
                    send_delay=send_delay,
                    pace=FRAME_MS / 1000,
                )
            )
    print(format_table(results, guard))
    print(
        f"Ownership guard with an injected 5 ms registry call: "
        f"p50 {slow_guard[0]:.2f} ms, p95 {slow_guard[1]:.2f} ms."
    )


if __name__ == "__main__":
    import os

    os.environ.setdefault("ONEONE_ENVIRONMENT", "development")
    get_settings.cache_clear()
    asyncio.run(main())