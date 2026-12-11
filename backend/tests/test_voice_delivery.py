"""Delivery-hop tests for reply identity and browser playback feedback.

These exercise the private gateway/worker relay without real providers:
mixed worker versions, malformed frames, stale reply ids and slow consumers.
"""

import asyncio
import json

import pytest
from websockets.exceptions import WebSocketException

from app.core.config import get_settings
from app.voice_gateway import _relay_connected
from app.voice_ownership import bind_assignment
from app.voice_protocol import (
    AudioReady,
    AudioStarted,
    PlaybackProgress,
    PlaybackSummary,
    VoiceProtocolError,
    command_payload,
    event_to_message,
    message_to_event,
    parse_message,
    playback_progress_from_command,
)
from app.voice_registry import (
    admit_voice_session,
    register_worker,
    reset_local_voice_registry,
    verify_voice_session,
)
from app.voice_worker import InternalVoiceIO, OwnershipGuard

WORKSPACE = "ws_demo"


@pytest.fixture(autouse=True)
def clean_registry():
    reset_local_voice_registry()
    yield
    reset_local_voice_registry()


def _settings(**overrides):
    return get_settings().model_copy(
        update={"voice_worker_queue_size": 8, **overrides}
    )


def _admission(session_id: str = "session", generation_floor: int = 0):
    register_worker("worker", "ws://local/internal/voice", 4)
    return admit_voice_session(
        session_id,
        WORKSPACE,
        workspace_limit=4,
        installation_limit=10,
        lease_seconds=20,
        generation_floor=generation_floor,
    )


async def _wait_for(predicate, timeout: float = 3.0):
    async def poll():
        while not predicate():
            await asyncio.sleep(0.005)

    await asyncio.wait_for(poll(), timeout=timeout)


class FeedBrowser:
    """Browser-shaped sink/source for ``_relay_connected``."""

    def __init__(self):
        self.events: list[dict] = []
        self.audio: list[bytes] = []
        self.ready = asyncio.Event()
        self._commands: asyncio.Queue = asyncio.Queue()
        self.playback_drain_timeout_seconds = 0.1

    async def receive(self):
        return await self._commands.get()

    async def send_json(self, event):
        self.events.append(event)
        if event.get("type") == "audio.ready":
            self.ready.set()

    async def send_bytes(self, payload):
        self.audio.append(payload)

    def push(self, command: dict):
        self._commands.put_nowait(
            {"type": "websocket.receive", "text": json.dumps(command)}
        )

    def push_bytes(self, payload: bytes):
        self._commands.put_nowait({"type": "websocket.receive", "bytes": payload})


class FeedWorker:
    """Provider-shaped worker double. ``send`` can be gated to fill the relay queue."""

    def __init__(self):
        self.sent: list[object] = []
        self._responses: asyncio.Queue = asyncio.Queue()
        self.gate = asyncio.Event()
        self.gate.set()
        self._closed = object()

    async def send(self, payload):
        await self.gate.wait()
        self.sent.append(payload)

    async def recv(self):
        item = await self._responses.get()
        if item is self._closed:
            raise WebSocketException("worker disconnected")
        return item

    def push(self, message):
        self._responses.put_nowait(message.model_dump_json())

    def disconnect(self):
        self._responses.put_nowait(self._closed)

    def forwarded(self):
        return [json.loads(payload) for payload in self.sent if isinstance(payload, str)]


async def _start_relay(
    browser, worker, admission, session_id="session", settings=None, engine=None
):
    task = asyncio.create_task(
        _relay_connected(
            browser,
            worker,
            engine,
            session_id,
            WORKSPACE,
            admission.worker_id,
            admission.generation,
            settings or _settings(),
        )
    )
    return task


async def _stop(task):
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def _ready(
    browser, worker, admission, *, feedback: bool, summary: bool = False, session_id="session"
):
    worker.push(
        AudioReady(
            generation=admission.generation,
            session={"id": session_id},
            sample_rate=48000,
            stt_provider="deepgram-nova-3",
            tts_provider="deepgram-flux",
            worker_id=admission.worker_id,
            worker_pid=1,
            playback_feedback=feedback,
            playback_summary=summary,
        )
    )
    await asyncio.wait_for(browser.ready.wait(), timeout=3)


def _summary_command(playback_id: str, turn_id: str | None = "t1") -> dict:
    command = {
        "type": "playback.summary",
        "playback_id": playback_id,
        "status": "drained",
        "engine": "worklet",
        "sample_rate": 48000,
        "first_render_ms": 128.4,
        "engine_seconds": 4.21,
        "underruns": 2,
        "underrun_ms": 140,
        "dropped_samples": 0,
        "queue_depth_samples": 0,
        "timing_source": "aligned",
    }
    if turn_id is not None:
        command["turn_id"] = turn_id
    return command


def _forwarded(worker, kind: str, key: str | None = None) -> list[dict]:
    items = [item for item in worker.forwarded() if item.get("type") == kind]
    if key is not None:
        return [item for item in items if key in item]
    return items


def test_playback_identity_round_trips_and_progress_validation():
    for event in (
        {"type": "audio.started", "sample_rate": 48000, "playback_id": "reply-1"},
        {"type": "audio.completed", "playback_id": "reply-1"},
        {"type": "audio.interrupted", "request_id": "stop", "playback_id": "reply-1"},
        {"type": "audio.started", "sample_rate": 16000},
        {"type": "audio.completed"},
    ):
        message = event_to_message(event, generation=7)
        assert message_to_event(parse_message(message.model_dump_json())) == event

    ready = event_to_message(
        {
            "type": "audio.ready",
            "session": {"id": "s"},
            "worker_id": "w",
            "worker_pid": 3,
            "playback_feedback": True,
        },
        generation=1,
    )
    assert message_to_event(parse_message(ready.model_dump_json()))["playback_feedback"] is True
    # Older workers simply omit the capability; absence disables feedback.
    legacy = AudioReady(
        generation=1,
        session={"id": "s"},
        sample_rate=16000,
        stt_provider="stt",
        tts_provider="tts",
        worker_id="w",
        worker_pid=3,
    )
    assert "playback_feedback" not in message_to_event(parse_message(legacy.model_dump_json()))
    assert "playback_feedback" not in json.loads(legacy.model_dump_json())

    progress = playback_progress_from_command(
        {"playback_id": "reply-1", "state": "playing", "played_samples": 9600},
        generation=3,
    )
    assert json.loads(command_payload(parse_message(progress.model_dump_json()))) == {
        "type": "playback.progress",
        "playback_id": "reply-1",
        "state": "playing",
        "played_samples": 9600,
    }

    for bad in (
        {"playback_id": "", "state": "playing", "played_samples": 1},
        {"playback_id": "x" * 65, "state": "playing", "played_samples": 1},
        {"playback_id": "reply-1", "state": "muted", "played_samples": 1},
        {"playback_id": "reply-1", "state": "playing", "played_samples": -1},
        {"playback_id": "reply-1", "state": "playing", "played_samples": True},
        {"playback_id": "reply-1", "state": "playing", "played_samples": 10**12},
        {"playback_id": "reply-1", "state": "playing"},
        {"state": "playing", "played_samples": 1},
    ):
        with pytest.raises(VoiceProtocolError):
            playback_progress_from_command(bad, generation=3)


@pytest.mark.parametrize("gateway_support", [False, True])
def test_worker_only_serializes_feedback_for_a_capable_gateway(gateway_support):
    messages = []

    class Socket:
        async def send_text(self, payload):
            messages.append(payload)

    async def run():
        io = InternalVoiceIO(
            Socket(), generation=1, guard=lambda: None, playback_feedback=gateway_support
        )
        await io.send_json({
            "type": "audio.ready",
            "session": {"id": "s"},
            "worker_id": "w",
            "worker_pid": 3,
            "playback_feedback": True,
        })

    asyncio.run(run())
    ready = json.loads(messages[0])
    assert ("playback_feedback" in ready) is gateway_support
    assert ready.get("playback_feedback", False) is gateway_support
    assert message_to_event(parse_message(messages[0])).get(
        "playback_feedback", False
    ) is gateway_support


def test_internal_io_accepts_progress_without_breaking_strict_parser():
    admission = _admission()

    class Socket:
        def __init__(self, payload):
            self.payload = payload

        async def receive(self):
            return {"type": "websocket.receive", "text": self.payload}

    async def run():
        payload = PlaybackProgress(
            generation=admission.generation,
            playback_id="reply-1",
            state="drained",
            played_samples=4800,
        ).model_dump_json()
        io = InternalVoiceIO(
            Socket(payload),
            generation=admission.generation,
            guard=OwnershipGuard(
                admission.lease_until, "session", admission.worker_id, admission.generation
            ),
        )
        message = await io.receive()
        assert json.loads(message["text"]) == {
            "type": "playback.progress",
            "playback_id": "reply-1",
            "state": "drained",
            "played_samples": 4800,
        }

        stale = InternalVoiceIO(
            Socket(
                PlaybackProgress(
                    generation=admission.generation + 1,
                    playback_id="reply-1",
                    state="playing",
                    played_samples=1,
                ).model_dump_json()
            ),
            generation=admission.generation,
            guard=OwnershipGuard(
                admission.lease_until, "session", admission.worker_id, admission.generation
            ),
        )
        with pytest.raises(VoiceProtocolError):
            await stale.receive()

    asyncio.run(run())


def test_internal_io_accepts_summary_without_breaking_strict_parser():
    admission = _admission()

    class Socket:
        def __init__(self, payload):
            self.payload = payload

        async def receive(self):
            return {"type": "websocket.receive", "text": self.payload}

    def summary_payload(generation):
        return PlaybackSummary(
            generation=generation,
            playback_id="reply-1",
            turn_id="t1",
            status="drained",
            engine="worklet",
            sample_rate=48000,
            first_render_ms=128.4,
            engine_seconds=4.21,
            underruns=2,
            underrun_ms=140,
            dropped_samples=0,
            queue_depth_samples=0,
            timing_source="aligned",
        ).model_dump_json()

    async def run():
        io = InternalVoiceIO(
            Socket(summary_payload(admission.generation)),
            generation=admission.generation,
            guard=OwnershipGuard(
                admission.lease_until, "session", admission.worker_id, admission.generation
            ),
        )
        message = await io.receive()
        command = json.loads(message["text"])
        assert command["type"] == "playback.summary"
        assert command["playback_id"] == "reply-1"
        assert command["status"] == "drained"
        assert command["underruns"] == 2

        stale = InternalVoiceIO(
            Socket(summary_payload(admission.generation + 1)),
            generation=admission.generation,
            guard=OwnershipGuard(
                admission.lease_until, "session", admission.worker_id, admission.generation
            ),
        )
        with pytest.raises(VoiceProtocolError):
            await stale.receive()

    asyncio.run(run())


def test_relay_forwards_progress_only_after_capability_and_ownership():
    async def run():
        admission = _admission()
        browser, worker = FeedBrowser(), FeedWorker()
        task = await _start_relay(browser, worker, admission)
        try:
            await _ready(browser, worker, admission, feedback=True)
            worker.push(
                AudioStarted(
                    generation=admission.generation, sample_rate=48000, playback_id="reply-1"
                )
            )
            await _wait_for(
                lambda: any(
                    event.get("playback_id") == "reply-1" for event in browser.events
                )
            )

            browser.push(
                {"type": "playback.progress", "playback_id": "reply-1", "state": "playing",
                 "played_samples": 9600}
            )
            await _wait_for(
                lambda: any(
                    item.get("type") == "playback.progress"
                    for item in worker.forwarded()
                )
            )
            forwarded = [i for i in worker.forwarded() if i.get("type") == "playback.progress"]
            assert forwarded[-1]["played_samples"] == 9600

            # Malformed and stale ids never reach the worker.
            browser.push(
                {"type": "playback.progress", "playback_id": "reply-1", "state": "playing",
                 "played_samples": "lots"}
            )
            browser.push(
                {"type": "playback.progress", "playback_id": "older-reply", "state": "playing",
                 "played_samples": 10}
            )
            await asyncio.sleep(0.05)
            forwarded = [i for i in worker.forwarded() if i.get("type") == "playback.progress"]
            assert len(forwarded) == 1

            # A queued reply can still finish rendering after the next start.
            worker.push(
                AudioStarted(
                    generation=admission.generation, sample_rate=48000, playback_id="reply-2"
                )
            )
            await _wait_for(
                lambda: any(
                    event.get("playback_id") == "reply-2" for event in browser.events
                )
            )
            browser.push(
                {"type": "playback.progress", "playback_id": "reply-1", "state": "drained",
                 "played_samples": 9600}
            )
            await asyncio.sleep(0.05)
            forwarded = [i for i in worker.forwarded() if i.get("type") == "playback.progress"]
            assert len(forwarded) == 2
            assert forwarded[-1]["state"] == "drained"
            assert not task.done()
        finally:
            await _stop(task)

    asyncio.run(run())


def test_relay_drops_progress_for_older_worker_without_capability():
    async def run():
        admission = _admission()
        browser, worker = FeedBrowser(), FeedWorker()
        task = await _start_relay(browser, worker, admission)
        try:
            await _ready(browser, worker, admission, feedback=False)
            worker.push(
                AudioStarted(
                    generation=admission.generation, sample_rate=16000, playback_id="reply-1"
                )
            )
            await _wait_for(
                lambda: any(
                    event.get("playback_id") == "reply-1" for event in browser.events
                )
            )
            browser.push(
                {"type": "playback.progress", "playback_id": "reply-1", "state": "playing",
                 "played_samples": 1600}
            )
            await asyncio.sleep(0.1)
            assert not [
                i for i in worker.forwarded() if i.get("type") == "playback.progress"
            ]
            browser.push({
                "type": "playback",
                "playback_id": "reply-1",
                "status": "finished",
                "played_ms": 100,
            })
            await _wait_for(
                lambda: any(item.get("type") == "playback" for item in worker.forwarded())
            )
            legacy_ack = next(item for item in worker.forwarded() if item["type"] == "playback")
            assert legacy_ack["played_ms"] == 100
            assert legacy_ack["playback_id"] == "reply-1"
            assert not task.done()
        finally:
            await _stop(task)

    asyncio.run(run())


def test_progress_flood_is_bounded_and_does_not_block_interrupt():
    async def run():
        admission = _admission()
        browser, worker = FeedBrowser(), FeedWorker()
        task = await _start_relay(
            browser, worker, admission, settings=_settings(voice_worker_queue_size=2)
        )
        try:
            await _ready(browser, worker, admission, feedback=True)
            worker.push(
                AudioStarted(
                    generation=admission.generation, sample_rate=16000, playback_id="reply-1"
                )
            )
            await _wait_for(
                lambda: any(
                    event.get("playback_id") == "reply-1" for event in browser.events
                )
            )

            # A stalled worker send fills the small queue. Advisory progress must
            # be dropped, never converted into call-ending backpressure.
            worker.gate.clear()
            for sample in range(1, 40):
                browser.push(
                    {"type": "playback.progress", "playback_id": "reply-1",
                     "state": "playing", "played_samples": sample}
                )
            await asyncio.sleep(0.1)
            assert not task.done()

            worker.gate.set()
            browser.push({"type": "interrupt", "request_id": "stop-1"})
            await _wait_for(
                lambda: any(
                    isinstance(item, str)
                    and json.loads(item).get("type") == "interrupt"
                    for item in worker.sent
                )
            )
            assert not task.done()
        finally:
            await _stop(task)

    asyncio.run(run())


def test_relay_forwards_one_summary_only_with_capability_and_known_id():
    async def run():
        browser, worker = FeedBrowser(), FeedWorker()
        admission = _admission()
        task = await _start_relay(browser, worker, admission)
        try:
            await _ready(browser, worker, admission, feedback=True, summary=True)
            worker.push(
                AudioStarted(
                    generation=admission.generation, sample_rate=48000, playback_id="reply-1"
                )
            )
            await _wait_for(
                lambda: any(event.get("playback_id") == "reply-1" for event in browser.events)
            )
            browser.push(_summary_command("reply-1"))
            await _wait_for(lambda: _forwarded(worker, "playback.summary"))
            browser.push(_summary_command("reply-1"))          # duplicate id: dropped
            browser.push(_summary_command("unknown-reply"))    # unknown id: dropped
            await asyncio.sleep(0.05)
            forwarded = _forwarded(worker, "playback.summary")
            assert len(forwarded) == 1 and forwarded[0]["playback_id"] == "reply-1"
            assert not task.done()
        finally:
            await _stop(task)

    asyncio.run(run())


def test_relay_never_records_a_summary_it_relays(monkeypatch):
    calls = []
    monkeypatch.setattr(
        "app.voice_playback_metrics.record_playback_summary",
        lambda **kwargs: calls.append(kwargs),
    )

    async def run():
        browser, worker = FeedBrowser(), FeedWorker()
        admission = _admission()
        task = await _start_relay(browser, worker, admission)
        try:
            await _ready(browser, worker, admission, feedback=True, summary=True)
            worker.push(
                AudioStarted(
                    generation=admission.generation, sample_rate=48000, playback_id="reply-1"
                )
            )
            await _wait_for(
                lambda: any(event.get("playback_id") == "reply-1" for event in browser.events)
            )
            browser.push(_summary_command("reply-1"))
            await _wait_for(lambda: _forwarded(worker, "playback.summary"))
            await asyncio.sleep(0.05)
            # The worker owns recording so the observation is counted once.
            assert calls == []
        finally:
            await _stop(task)

    asyncio.run(run())


def test_relay_drops_summary_for_older_worker_without_capability():
    async def run():
        browser, worker = FeedBrowser(), FeedWorker()
        admission = _admission()
        task = await _start_relay(browser, worker, admission)
        try:
            await _ready(browser, worker, admission, feedback=True, summary=False)
            worker.push(
                AudioStarted(
                    generation=admission.generation, sample_rate=48000, playback_id="reply-1"
                )
            )
            await _wait_for(
                lambda: any(event.get("playback_id") == "reply-1" for event in browser.events)
            )
            browser.push(_summary_command("reply-1"))
            await asyncio.sleep(0.05)
            assert not _forwarded(worker, "playback.summary")
            assert not task.done()
        finally:
            await _stop(task)

    asyncio.run(run())


def test_relay_summary_never_reassigns_a_stale_id_to_the_next_reply():
    async def run():
        browser, worker = FeedBrowser(), FeedWorker()
        admission = _admission()
        task = await _start_relay(browser, worker, admission)
        try:
            await _ready(browser, worker, admission, feedback=True, summary=True)
            worker.push(
                AudioStarted(
                    generation=admission.generation, sample_rate=48000, playback_id="reply-1"
                )
            )
            await _wait_for(
                lambda: any(event.get("playback_id") == "reply-1" for event in browser.events)
            )
            # reply-1 completed; the next reply starts.
            worker.push(
                AudioStarted(
                    generation=admission.generation, sample_rate=48000, playback_id="reply-2"
                )
            )
            await _wait_for(
                lambda: any(event.get("playback_id") == "reply-2" for event in browser.events)
            )
            # A genuinely late reply-1 drain keeps its own id.
            browser.push(_summary_command("reply-1"))
            await _wait_for(lambda: _forwarded(worker, "playback.summary"))
            forwarded = _forwarded(worker, "playback.summary")
            assert [item["playback_id"] for item in forwarded] == ["reply-1"]
            # The rate limit and dedupe keep a following reply-2 summary out.
            browser.push(_summary_command("reply-2"))
            await asyncio.sleep(0.05)
            forwarded = _forwarded(worker, "playback.summary")
            assert all(item["playback_id"] != "reply-2" for item in forwarded)
            assert not task.done()
        finally:
            await _stop(task)

    asyncio.run(run())


def test_summary_flood_does_not_block_a_following_interrupt():
    async def run():
        browser, worker = FeedBrowser(), FeedWorker()
        admission = _admission()
        task = await _start_relay(
            browser, worker, admission, settings=_settings(voice_worker_queue_size=2)
        )
        try:
            await _ready(browser, worker, admission, feedback=True, summary=True)
            worker.push(
                AudioStarted(
                    generation=admission.generation, sample_rate=48000, playback_id="reply-1"
                )
            )
            await _wait_for(
                lambda: any(event.get("playback_id") == "reply-1" for event in browser.events)
            )

            # A stalled worker send fills the small queue; advisory summaries
            # must be dropped, never converted into call-ending backpressure.
            worker.gate.clear()
            for _ in range(20):
                browser.push(_summary_command("reply-1"))
            browser.push({"type": "interrupt", "request_id": "stop"})
            await asyncio.sleep(0.1)
            assert not task.done()

            worker.gate.set()
            await _wait_for(lambda: _forwarded(worker, "interrupt", key="request_id"))
            assert not task.done()
        finally:
            await _stop(task)

    asyncio.run(run())


def test_audio_backpressure_still_terminates_for_stalled_worker():
    async def run():
        admission = _admission()
        browser, worker = FeedBrowser(), FeedWorker()
        task = await _start_relay(
            browser, worker, admission, settings=_settings(voice_worker_queue_size=2)
        )
        try:
            await _ready(browser, worker, admission, feedback=True)
            worker.gate.clear()
            for _ in range(20):
                browser.push_bytes(b"\0\1" * 160)
            await asyncio.wait_for(task, timeout=3)
            assert task.result() is None
        finally:
            if not task.done():
                await _stop(task)

    asyncio.run(run())


def test_ownership_probe_uses_registry_and_survives_healthy_session():
    admission = _admission()
    assert verify_voice_session("session", admission.worker_id, admission.generation)


def _start_session(client):
    response = client.post(
        "/api/v1/runtime/sessions",
        json={"agent_id": "hotel-reservation-agent", "preview": True},
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _bind_session(engine, session_id):
    register_worker("worker", "ws://localhost/internal/voice", 2)
    admission = admit_voice_session(
        session_id,
        WORKSPACE,
        workspace_limit=2,
        installation_limit=10,
        lease_seconds=20,
    )
    bind_assignment(engine, session_id, WORKSPACE, admission)
    return admission


def test_worker_disconnect_after_progress_finalizes_session(client, engine):
    session_id = _start_session(client)
    admission = _bind_session(engine, session_id)

    async def run():
        browser, worker = FeedBrowser(), FeedWorker()
        task = await _start_relay(
            browser, worker, admission, session_id=session_id, engine=engine
        )
        await _ready(browser, worker, admission, feedback=True, session_id=session_id)
        worker.push(
            AudioStarted(
                generation=admission.generation, sample_rate=16000, playback_id="reply-1"
            )
        )
        await _wait_for(
            lambda: any(event.get("playback_id") == "reply-1" for event in browser.events)
        )
        browser.push(
            {"type": "playback.progress", "playback_id": "reply-1", "state": "playing",
             "played_samples": 1600}
        )
        await _wait_for(
            lambda: any(
                item.get("type") == "playback.progress" for item in worker.forwarded()
            )
        )
        worker.disconnect()
        await asyncio.wait_for(task, timeout=5)

    asyncio.run(run())
    assert client.get(f"/api/v1/runtime/sessions/{session_id}").json()["status"] == "ended"
    assert not verify_voice_session(
        session_id, admission.worker_id, admission.generation
    )


def test_benchmark_harness_runs_simulated_paths():
    from tests import voice_delivery_benchmark as bench

    async def run():
        direct = await bench._measure(
            path="direct", concurrency=2, frames=10, send_delay=0.0, pace=0.0
        )
        worker = await bench._measure(
            path="worker", concurrency=2, frames=10, send_delay=0.0, pace=0.0
        )
        return direct, worker

    direct, worker = asyncio.run(run())
    assert len(direct.send_time) == 20
    assert len(worker.send_time) == 20
    assert all(item == 0.0 for item in direct.queue_age)
    assert worker.max_queued_audio_ms > 0


def test_generation_disagreement_is_ignored_on_progress():
    async def run():
        admission = _admission()
        browser, worker = FeedBrowser(), FeedWorker()
        task = await _start_relay(browser, worker, admission)
        try:
            await _ready(browser, worker, admission, feedback=True)
            worker.push(
                AudioStarted(
                    generation=admission.generation + 1,
                    sample_rate=16000,
                    playback_id="future",
                )
            )
            await asyncio.sleep(0.05)
            assert not any(event.get("playback_id") == "future" for event in browser.events)
            assert not task.done()
        finally:
            await _stop(task)

    asyncio.run(run())
