"""Reply identity, render feedback and echo-safe turn ownership.

These tests drive the real ``stream_deepgram`` transport with fake Deepgram
sockets. They reproduce the bug where a final transcript of the agent's own
speakers (echo) interrupts the reply and starts a second turn, then verify the
per-reply playback identity, the consumption of browser ``playback.progress``
and the bounded fallback for clients that never acknowledge.
"""

from __future__ import annotations

import asyncio
import json
import time
from contextlib import asynccontextmanager

import pytest

from app import telemetry, voice_playback_metrics
from app.core.config import get_settings
from app.deepgram_audio import (
    _accept_played_samples,
    _reply_outstanding,
    _ReplyState,
    _transcript_is_echo,
    stream_deepgram,
)
from app.voice_protocol import End, PlaybackSummary, UserMessage
from app.voice_worker import InternalVoiceIO

try:
    from opentelemetry.sdk.metrics.export import InMemoryMetricReader
except ImportError:  # pragma: no cover - SDK absent
    InMemoryMetricReader = None  # type: ignore[assignment,misc]

SAMPLE_RATE = 16000

_METRIC_READER = None


def _install_metrics(monkeypatch):
    reader = InMemoryMetricReader()
    telemetry.reset_telemetry_for_tests()
    telemetry.configure_telemetry(
        service_name="oneone-api",
        environment="test",
        version="1",
        instance_id="pid-1",
        settings=get_settings(),
        metric_reader=reader,
    )
    voice_playback_metrics._reset_for_tests()
    global _METRIC_READER
    _METRIC_READER = reader
    return reader


def _summary_status_counts() -> dict:
    counts: dict = {}
    if _METRIC_READER is None:
        return counts
    data = _METRIC_READER.get_metrics_data()
    if data is None:
        return counts
    for resource_metrics in data.resource_metrics:
        for scope_metrics in resource_metrics.scope_metrics:
            for metric in scope_metrics.metrics:
                if metric.name != "voice.playback.summaries":
                    continue
                for point in metric.data.data_points:
                    status = dict(point.attributes).get("status")
                    counts[status] = counts.get(status, 0) + int(point.value)
    return counts


def _recorded_summaries() -> dict:
    return _summary_status_counts()


def _recorded_summary_count() -> int:
    return sum(_summary_status_counts().values())


def _summary_command(playback_id: str, turn_id: str | None = "t1") -> dict:
    command = {
        "type": "playback.summary",
        "playback_id": playback_id,
        "status": "drained",
        "engine": "worklet",
        "sample_rate": SAMPLE_RATE,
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


# --- pure helpers -----------------------------------------------------------


def _reply(**overrides) -> _ReplyState:
    values = {
        "playback_id": "reply-1",
        "generation": 0,
        "created_at": 0.0,
        "started_at": 0.0,
        "sent_samples": SAMPLE_RATE,
        "spoken_text": "The pool closes at ten in the evening.",
    }
    values.update(overrides)
    return _ReplyState(**values)


def test_played_samples_accepts_monotonic_progress_and_rejects_regressions():
    reply = _reply(played_samples=4000, saw_progress=True, progress_at=1.0)
    assert _accept_played_samples(reply, 8000, sample_rate=SAMPLE_RATE, now=1.1) == 8000
    # A lower count is a regression, not a rewind.
    assert _accept_played_samples(reply, 2000, sample_rate=SAMPLE_RATE, now=1.1) is None


def test_played_samples_rejects_impossible_and_malformed_counts():
    reply = _reply()
    assert _accept_played_samples(reply, SAMPLE_RATE * 10, sample_rate=SAMPLE_RATE, now=1.0) is None
    assert _accept_played_samples(reply, -1, sample_rate=SAMPLE_RATE, now=1.0) is None
    assert _accept_played_samples(reply, True, sample_rate=SAMPLE_RATE, now=1.0) is None
    assert _accept_played_samples(reply, "4000", sample_rate=SAMPLE_RATE, now=1.0) is None


def test_transcript_matching_rendered_tail_is_echo():
    reply = _reply(
        sent_samples=SAMPLE_RATE,
        played_samples=SAMPLE_RATE,
        saw_progress=True,
        progress_at=1.0,
    )
    assert _transcript_is_echo(
        "the pool closes at ten",
        reply=reply,
        previous_reply=None,
        now=1.05,
        sample_rate=SAMPLE_RATE,
        speech_started_at=None,
    )


def test_transcript_matching_old_render_is_a_quote_not_echo():
    # The client confirmed the whole reply two seconds ago and no longer renders.
    reply = _reply(
        sent_samples=SAMPLE_RATE,
        played_samples=SAMPLE_RATE,
        saw_progress=True,
        progress_at=1.0,
    )
    assert not _transcript_is_echo(
        "the pool closes at ten",
        reply=reply,
        previous_reply=None,
        now=3.5,
        sample_rate=SAMPLE_RATE,
        speech_started_at=None,
    )


def test_drained_reply_can_never_be_echo():
    reply = _reply(drained=True, saw_progress=True, progress_at=1.0)
    assert not _transcript_is_echo(
        "the pool closes at ten",
        reply=reply,
        previous_reply=None,
        now=1.05,
        sample_rate=SAMPLE_RATE,
        speech_started_at=None,
    )


def test_reply_outstanding_is_bounded_without_acknowledgments():
    reply = _reply(sent_samples=SAMPLE_RATE)
    assert _reply_outstanding(reply, now=0.5, sample_rate=SAMPLE_RATE)
    # One second of audio plus the fallback margin, then it is assumed drained.
    assert not _reply_outstanding(reply, now=2.5, sample_rate=SAMPLE_RATE)


# --- fake transport ---------------------------------------------------------


class _Gate:
    def push(self, _audio):
        return None


class _FakeSocket:
    def __init__(self, owner: FakeSpeech, url: str) -> None:
        self.owner = owner
        self.url = url
        self.is_stt = "/listen?" in url
        self.queue = owner.stt if self.is_stt else owner.tts

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    def __aiter__(self):
        return self

    async def __anext__(self):
        return await self.queue.get()

    async def send(self, data):
        if isinstance(data, bytes):
            return
        command = json.loads(data)
        self.owner.commands.append(command)
        if self.is_stt:
            return
        kind = command.get("type")
        if kind == "Speak" and self.owner.auto_audio:
            self.queue.put_nowait(self.owner.chunk)
        elif kind == "Flush" and self.owner.auto_audio:
            ack = "Flushed" if self.owner.aura else "SpeechMetadata"
            self.queue.put_nowait(json.dumps({"type": ack}))
        elif kind in {"Clear", "Interrupt"}:
            ack = "Cleared" if self.owner.aura else "SpeechInterrupted"
            self.queue.put_nowait(json.dumps({"type": ack}))


class FakeSpeech:
    def __init__(self, *, aura: bool, chunk: bytes, auto_audio: bool) -> None:
        self.stt: asyncio.Queue = asyncio.Queue()
        self.tts: asyncio.Queue = asyncio.Queue()
        self.aura = aura
        self.chunk = chunk
        self.auto_audio = auto_audio
        self.commands: list[dict] = []

    def connect(self, url, **_options):
        return _FakeSocket(self, url)

    def push_stt(self, payload: dict) -> None:
        self.stt.put_nowait(json.dumps(payload))

    def push_tts(self, data: bytes) -> None:
        self.tts.put_nowait(data)

    def push_tts_event(self, payload: dict) -> None:
        self.tts.put_nowait(json.dumps(payload))

    def speak_texts(self) -> list[str]:
        return [c["text"] for c in self.commands if c.get("type") == "Speak"]


class IO:
    # Models the browser player transport: it renders audio and can report a
    # bounded playback.summary for a terminal reply.
    expects_playback_summary = True

    def __init__(self) -> None:
        self.incoming: asyncio.Queue = asyncio.Queue()
        self.events: list[dict] = []
        self.audio = bytearray()
        self._changed = asyncio.Event()

    async def send_json(self, event):
        self.events.append(dict(event))
        self._changed.set()

    async def send_bytes(self, data):
        self.audio.extend(data)
        self._changed.set()

    async def receive(self):
        return await self.incoming.get()

    def send_control(self, message: dict) -> None:
        self.incoming.put_nowait({"type": "websocket.receive", "text": json.dumps(message)})

    def typed(self, kind: str) -> list[dict]:
        return [event for event in self.events if event.get("type") == kind]

    async def wait_until(self, predicate, *, timeout: float = 3.0, label: str = "condition"):
        deadline = time.monotonic() + timeout
        while True:
            value = predicate()
            if value:
                return value
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                types = [event.get("type") for event in self.events]
                raise AssertionError(f"Timed out waiting for {label}; events={types}")
            self._changed.clear()
            try:
                await asyncio.wait_for(self._changed.wait(), timeout=min(remaining, 0.02))
            except TimeoutError:
                pass


class LegacyIO(IO):
    expects_playback_summary = False


def _completed(text: str, session_status: str = "active") -> dict:
    return {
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
        "session_status": session_status,
        "workflow_state": {},
    }


def _reply_events(text: str, *, session_status: str = "active"):
    async def run(_engine, _session_id, _workspace_id, _text, **_options):
        yield {"type": "assistant.delta", "text": text}
        yield _completed(text, session_status)

    return run


@asynccontextmanager
async def voice_session(
    monkeypatch,
    *,
    voice: str = "aura-2-asteria-en",
    stt_model: str = "nova-3",
    turn_runner=None,
    greeting: str = "",
    turn_count: int = 0,
    auto_audio: bool = True,
    chunk: bytes = b"\x00\x01" * 512,
    io_class: type[IO] = IO,
):
    aura = voice.startswith("aura-")
    flux = stt_model.startswith("flux-")
    fake = FakeSpeech(aura=aura, chunk=chunk, auto_audio=auto_audio)
    io = io_class()
    monkeypatch.setattr("app.deepgram_audio.connect", fake.connect)
    monkeypatch.setattr("app.deepgram_audio.public_address", lambda _: "93.184.216.34")
    monkeypatch.setattr(
        "app.deepgram_audio.build_silero_gate", lambda: None if flux else _Gate()
    )
    transcript = [{"role": "agent", "text": greeting}] if greeting else []
    monkeypatch.setattr(
        "app.deepgram_audio.load_payload",
        lambda *_args: {"transcript": transcript, "turn_count": turn_count},
    )
    runner = turn_runner or _reply_events("The pool closes at ten in the evening.")
    config = {"key": "test", "voice": voice, "model": stt_model, "output_rate": SAMPLE_RATE}
    transport = asyncio.create_task(
        stream_deepgram(io, None, "ses_test", "ws_demo", config, turn_runner=runner)
    )
    # Tests that need to observe the session's own close (rather than the
    # fixture's teardown `end`) read the task from the io object.
    io.transport = transport
    try:
        await io.wait_until(lambda: io.typed("audio.ready"), label="audio.ready")
        yield fake, io
    finally:
        if not transport.done():
            io.send_control({"type": "end"})
            try:
                await asyncio.wait_for(transport, timeout=5)
            except (TimeoutError, asyncio.CancelledError):
                transport.cancel()
                await asyncio.gather(transport, return_exceptions=True)


def _progress(io: IO, playback_id: str, state: str, played_samples: int | None = None) -> None:
    command = {
        "type": "playback.progress",
        "playback_id": playback_id,
        "state": state,
        "played_samples": len(io.audio) // 2 if played_samples is None else played_samples,
    }
    io.send_control(command)


async def _start_turn(io: IO) -> None:
    io.send_control({"type": "user_message", "text": "When does the pool close?"})


async def _finished_reply(io: IO, index: int = 0) -> dict:
    await io.wait_until(
        lambda: len(io.typed("audio.completed")) > index, label=f"audio.completed[{index}]"
    )
    return io.typed("audio.started")[index]


# --- reply identity ---------------------------------------------------------


def test_each_reply_has_its_own_playback_id(monkeypatch):
    runner = _reply_events("The pool closes at ten in the evening.")

    async def run():
        async with voice_session(
            monkeypatch, greeting="Welcome to the hotel.", turn_count=0, turn_runner=runner
        ) as (fake, io):
            greeting = await _finished_reply(io, 0)
            greeting_id = greeting["playback_id"]
            assert greeting_id
            assert io.typed("audio.completed")[0]["playback_id"] == greeting_id
            # Let the greeting finish rendering so the next turn does not stop it.
            _progress(io, greeting_id, "drained")

            await _start_turn(io)
            turn = await _finished_reply(io, 1)
            turn_id = turn["playback_id"]
            assert turn_id and turn_id != greeting_id
            assert io.typed("audio.completed")[1]["playback_id"] == turn_id

            io.send_control({"type": "interrupt", "request_id": "stop-1"})
            await io.wait_until(lambda: io.typed("audio.interrupted"), label="interrupt")
            event = io.typed("audio.interrupted")[-1]
            assert event["playback_id"] == turn_id
            assert event["request_id"] == "stop-1"

    asyncio.run(run())


# --- echo suppression -------------------------------------------------------


def test_nova_echo_final_neither_interrupts_nor_starts_a_turn(monkeypatch):
    async def run():
        async with voice_session(monkeypatch, stt_model="nova-3") as (fake, io):
            await _start_turn(io)
            started = await _finished_reply(io, 0)
            total = len(io.audio) // 2
            assert total > 0
            _progress(io, started["playback_id"], "playing", total)

            fake.push_stt({"type": "SpeechStarted"})
            fake.push_stt(
                {
                    "type": "Results",
                    "is_final": True,
                    "speech_final": True,
                    "channel": {"alternatives": [{"transcript": "in the evening"}]},
                }
            )
            await asyncio.sleep(0.25)
            assert io.typed("audio.interrupted") == []
            assert len(io.typed("assistant.started")) == 1
            assert io.typed("transcript.user")[-1]["text"] == "When does the pool close?"

    asyncio.run(run())


def test_nova_interim_echo_does_not_barge_in(monkeypatch):
    async def run():
        async with voice_session(monkeypatch, stt_model="nova-3") as (fake, io):
            await _start_turn(io)
            started = await _finished_reply(io, 0)
            _progress(io, started["playback_id"], "playing", len(io.audio) // 2)

            fake.push_stt({"type": "SpeechStarted"})
            for text in ("in the", "in the evening"):
                fake.push_stt(
                    {
                        "type": "Results",
                        "is_final": False,
                        "channel": {"alternatives": [{"transcript": text}]},
                    }
                )
            await asyncio.sleep(0.2)
            assert io.typed("audio.interrupted") == []

    asyncio.run(run())


def test_flux_echo_turn_neither_interrupts_nor_starts_a_turn(monkeypatch):
    async def run():
        async with voice_session(
            monkeypatch, voice="flux-haley-en", stt_model="flux-general-en"
        ) as (fake, io):
            await _start_turn(io)
            started = await _finished_reply(io, 0)
            _progress(io, started["playback_id"], "playing", len(io.audio) // 2)

            fake.push_stt(
                {
                    "type": "TurnInfo",
                    "event": "StartOfTurn",
                    "transcript": "in the",
                }
            )
            fake.push_stt(
                {
                    "type": "TurnInfo",
                    "event": "EndOfTurn",
                    "transcript": "in the evening",
                }
            )
            await asyncio.sleep(0.25)
            assert io.typed("audio.interrupted") == []
            assert len(io.typed("assistant.started")) == 1

    asyncio.run(run())


def test_genuine_quote_after_playback_starts_a_turn(monkeypatch):
    async def run():
        async with voice_session(monkeypatch, stt_model="nova-3") as (fake, io):
            await _start_turn(io)
            started = await _finished_reply(io, 0)
            _progress(io, started["playback_id"], "drained")

            fake.push_stt({"type": "SpeechStarted"})
            fake.push_stt(
                {
                    "type": "Results",
                    "is_final": True,
                    "speech_final": True,
                    "channel": {"alternatives": [{"transcript": "ten in the evening"}]},
                }
            )
            await io.wait_until(
                lambda: len(io.typed("assistant.started")) >= 2, label="quoted follow-up turn"
            )
            assert io.typed("audio.interrupted") == []
            assert io.typed("transcript.user")[-1]["text"] == "ten in the evening"

    asyncio.run(run())


def test_genuine_interruption_during_playback_stops_promptly(monkeypatch):
    async def run():
        async with voice_session(monkeypatch, stt_model="nova-3") as (fake, io):
            await _start_turn(io)
            started = await _finished_reply(io, 0)
            _progress(io, started["playback_id"], "playing", len(io.audio) // 2)

            fake.push_stt({"type": "SpeechStarted"})
            fake.push_stt(
                {
                    "type": "Results",
                    "is_final": True,
                    "speech_final": True,
                    "channel": {"alternatives": [{"transcript": "actually cancel that"}]},
                }
            )
            await io.wait_until(lambda: io.typed("audio.interrupted"), label="interrupt")
            event = io.typed("audio.interrupted")[-1]
            assert event["playback_id"] == started["playback_id"]
            await io.wait_until(
                lambda: len(io.typed("assistant.started")) >= 2, label="follow-up turn"
            )

    asyncio.run(run())


def test_manual_stop_is_immediate_even_while_echo_is_possible(monkeypatch):
    async def run():
        async with voice_session(monkeypatch, stt_model="nova-3") as (fake, io):
            await _start_turn(io)
            started = await _finished_reply(io, 0)
            _progress(io, started["playback_id"], "playing", len(io.audio) // 2)

            io.send_control({"type": "interrupt", "request_id": "manual-stop"})
            await io.wait_until(lambda: io.typed("audio.interrupted"), label="manual stop")
            event = io.typed("audio.interrupted")[-1]
            assert event["request_id"] == "manual-stop"
            assert event["playback_id"] == started["playback_id"]

    asyncio.run(run())


# --- per-reply isolation and validation -------------------------------------


def test_late_progress_for_a_previous_reply_cannot_clear_the_current_one(monkeypatch):
    runner = _reply_events("The pool closes at ten in the evening.")

    async def run():
        async with voice_session(
            monkeypatch, greeting="Welcome to the hotel.", turn_count=0, turn_runner=runner
        ) as (fake, io):
            previous = await _finished_reply(io, 0)
            _progress(io, previous["playback_id"], "drained")
            await _start_turn(io)
            current = await _finished_reply(io, 1)
            _progress(io, current["playback_id"], "playing", len(io.audio) // 2)

            # A stale "stopped" for the greeting must not drain the new reply.
            _progress(io, previous["playback_id"], "stopped")
            fake.push_stt({"type": "SpeechStarted"})
            fake.push_stt(
                {
                    "type": "Results",
                    "is_final": True,
                    "speech_final": True,
                    "channel": {"alternatives": [{"transcript": "in the evening"}]},
                }
            )
            await asyncio.sleep(0.2)
            assert io.typed("audio.interrupted") == []
            assert len(io.typed("assistant.started")) == 1

    asyncio.run(run())


def test_unknown_playback_id_is_ignored(monkeypatch):
    async def run():
        async with voice_session(monkeypatch, stt_model="nova-3") as (fake, io):
            await _start_turn(io)
            started = await _finished_reply(io, 0)
            _progress(io, started["playback_id"], "playing", len(io.audio) // 2)

            # A bogus id must not mark the real reply drained.
            _progress(io, "not-a-real-id", "drained")
            fake.push_stt({"type": "SpeechStarted"})
            fake.push_stt(
                {
                    "type": "Results",
                    "is_final": True,
                    "speech_final": True,
                    "channel": {"alternatives": [{"transcript": "actually cancel that"}]},
                }
            )
            await io.wait_until(lambda: io.typed("audio.interrupted"), label="interrupt")
            assert io.typed("audio.interrupted")[-1]["playback_id"] == started["playback_id"]

    asyncio.run(run())


@pytest.mark.parametrize("onset", ["nova-provider", "nova-local", "nova-utterance-end", "flux"])
def test_duplicate_final_keeps_active_reply_and_new_utterance_is_admitted(monkeypatch, onset):
    stt_model = "flux-general-en" if onset == "flux" else "nova-3"
    if onset == "nova-local":
        transitions = iter(("start", "end"))
        monkeypatch.setattr(_Gate, "push", lambda self, audio: next(transitions, None))

    async def run():
        async with voice_session(monkeypatch, stt_model=stt_model) as (fake, io):
            text = "cancel my booking"
            if stt_model.startswith("flux"):
                start = {"type": "TurnInfo", "event": "StartOfTurn"}
                final = {"type": "TurnInfo", "event": "EndOfTurn", "transcript": text}
            else:
                start = {"type": "SpeechStarted"}
                final = {
                    "type": "Results",
                    "is_final": True,
                    "speech_final": True,
                    "channel": {"alternatives": [{"transcript": text}]},
                }
            ends = [final]
            if onset == "nova-utterance-end":
                ends = [{**final, "speech_final": False}, {"type": "UtteranceEnd"}]
            fake.push_stt(start)
            for event in ends:
                fake.push_stt(event)
            started = await _finished_reply(io)

            # Replay the final once the response is already playing.
            for event in ends:
                fake.push_stt(event)
            await asyncio.sleep(0.1)
            assert not io.typed("audio.interrupted")
            assert len(io.typed("assistant.started")) == 1

            # The same words after a fresh onset are a new caller turn.
            if onset == "nova-local":
                for _ in range(2):
                    io.incoming.put_nowait({
                        "type": "websocket.receive",
                        "bytes": b"\x01\x02" * 320,
                    })
                await io.wait_until(lambda: any(cmd["type"] == "Finalize" for cmd in fake.commands))
                ends = [{**final, "speech_final": False, "from_finalize": True}]
            else:
                fake.push_stt(start)
            for event in ends:
                fake.push_stt(event)
            await io.wait_until(lambda: len(io.typed("assistant.started")) == 2)
            assert io.typed("audio.interrupted")[-1]["playback_id"] == started["playback_id"]
            assert [event["text"] for event in io.typed("transcript.user")] == [text, text]
            await _finished_reply(io, 1)
            for event in ends:
                fake.push_stt(event)
            await asyncio.sleep(0.1)
            assert len(io.typed("audio.interrupted")) == 1
            assert len(io.typed("assistant.started")) == 2

    asyncio.run(run())


# --- cancellation -----------------------------------------------------------


@pytest.mark.parametrize("onset", ["provider", "local"])
@pytest.mark.parametrize("late_event", ["final", "end", "both"])
def test_late_nova_events_do_not_consume_the_next_utterance(monkeypatch, onset, late_event):
    transcript = "cancel my booking"
    if onset == "local":
        transitions = iter(("start", "end"))
        monkeypatch.setattr(_Gate, "push", lambda self, audio: next(transitions, None))

    def result(start, end, **flags):
        return {
            "type": "Results",
            "is_final": True,
            "start": start,
            "duration": end - start,
            "channel": {
                "alternatives": [{"transcript": transcript, "words": [{"end": end}]}],
            },
            **flags,
        }

    async def run():
        async with voice_session(monkeypatch) as (fake, io):
            first = result(0.0, 0.6, speech_final=True)
            fake.push_stt({"type": "SpeechStarted", "timestamp": 0.0})
            fake.push_stt(first)
            started = await _finished_reply(io)

            if onset == "local":
                for _ in range(2):
                    io.incoming.put_nowait({
                        "type": "websocket.receive",
                        "bytes": b"\x01\x02" * 320,
                    })
                await io.wait_until(lambda: any(cmd["type"] == "Finalize" for cmd in fake.commands))
            else:
                fake.push_stt({"type": "SpeechStarted", "timestamp": 1.4})

            if late_event in {"final", "both"}:
                fake.push_stt(first)
            if late_event in {"end", "both"}:
                fake.push_stt({"type": "UtteranceEnd", "last_word_end": 0.6})
            await asyncio.sleep(0.1)
            assert not io.typed("audio.interrupted")
            assert len(io.typed("assistant.started")) == 1

            if onset == "local":
                fake.push_stt(result(1.4, 2.0, from_finalize=True))
            else:
                # Nova can deliver a final text segment before its endpoint.
                fake.push_stt(result(1.4, 2.0))
                fake.push_stt({"type": "UtteranceEnd", "last_word_end": 0.6})
                await asyncio.sleep(0.1)
                assert len(io.typed("assistant.started")) == 1
                fake.push_stt({"type": "UtteranceEnd", "last_word_end": 2.0})
            await io.wait_until(lambda: len(io.typed("assistant.started")) == 2)
            assert [event["text"] for event in io.typed("transcript.user")] == [transcript] * 2
            assert [event["playback_id"] for event in io.typed("audio.interrupted")] == [
                started["playback_id"]
            ]

    asyncio.run(run())


def test_cancelled_synthesis_stays_in_follow_up_context_after_all_sent_audio_played(monkeypatch):
    notes = []

    async def runner(_engine, _session_id, _workspace_id, text, **options):
        notes.append(options.get("delivery_note"))
        reply = "Your booking is confirmed. The door code is 1234."
        yield {"type": "assistant.delta", "text": reply}
        yield _completed(text, "active")

    async def run():
        async with voice_session(monkeypatch, turn_runner=runner, auto_audio=False) as (fake, io):
            await _start_turn(io)
            await io.wait_until(lambda: any(cmd["type"] == "Flush" for cmd in fake.commands))
            fake.push_tts(b"\x01\x02" * 1600)
            started = await io.wait_until(lambda: io.typed("audio.started"))
            await io.wait_until(lambda: len(io.audio) == 3200)
            io.send_control({"type": "interrupt", "request_id": "stop"})
            await io.wait_until(lambda: io.typed("audio.interrupted"))
            _progress(io, started[0]["playback_id"], "stopped", 1600)
            await io.wait_until(lambda: io.typed("audio.completed"))
            io.send_control({"type": "user_message", "text": "Can you repeat that?"})
            await io.wait_until(lambda: len(notes) == 2)
            assert notes[1] is not None
            assert "before synthesis finished" in notes[1]
            assert "1234" not in notes[1]

    asyncio.run(run())


def test_audio_after_cancelled_synthesis_never_reopens_playback(monkeypatch):
    runner = _reply_events("Hello there.")

    async def run():
        async with voice_session(
            monkeypatch, stt_model="nova-3", turn_runner=runner, auto_audio=False
        ) as (fake, io):
            await _start_turn(io)
            await io.wait_until(
                lambda: "Flush" in [c.get("type") for c in fake.commands], label="synthesis"
            )
            io.send_control({"type": "interrupt", "request_id": "stop"})
            await io.wait_until(lambda: io.typed("audio.interrupted"), label="interrupt")
            # The provider had already produced audio for the cancelled reply.
            fake.push_tts(b"\x01\x02" * 400)
            await io.wait_until(lambda: io.typed("audio.completed"), label="suppressed drain")
            await asyncio.sleep(0.1)
            assert io.typed("audio.started") == []

    asyncio.run(run())


def test_stopped_reply_audio_is_discarded_and_never_reopens(monkeypatch):
    runner = _reply_events("Hello there.")

    async def run():
        async with voice_session(
            monkeypatch, stt_model="nova-3", turn_runner=runner, auto_audio=False
        ) as (fake, io):
            await _start_turn(io)
            await io.wait_until(
                lambda: "Flush" in [c.get("type") for c in fake.commands], label="synthesis flush"
            )
            fake.push_tts(b"\x01\x02" * 500)
            await io.wait_until(lambda: io.typed("audio.started"), label="audio.started")
            before = len(io.audio)

            io.send_control({"type": "interrupt", "request_id": "stop"})
            await io.wait_until(lambda: io.typed("audio.interrupted"), label="interrupt")
            # Trailing PCM that was already in flight when the reply stopped.
            fake.push_tts(b"\x03\x04" * 500)
            await io.wait_until(lambda: io.typed("audio.completed"), label="audio.completed")
            await asyncio.sleep(0.1)
            assert len(io.audio) == before
            assert len(io.typed("audio.started")) == 1

    asyncio.run(run())


# --- playback.summary consumption -------------------------------------------


def test_local_path_records_one_summary_and_rejects_duplicates(monkeypatch):
    _install_metrics(monkeypatch)

    async def run():
        async with voice_session(monkeypatch, auto_audio=False) as (fake, io):
            await _start_turn(io)
            await io.wait_until(
                lambda: "Flush" in [c.get("type") for c in fake.commands], label="synthesis flush"
            )
            fake.push_tts(b"\x01\x02" * 500)
            started = await io.wait_until(lambda: io.typed("audio.started"), label="audio.started")
            reply_id = started[0]["playback_id"]

            io.send_control(_summary_command(reply_id, "t1"))
            await io.wait_until(
                lambda: _recorded_summaries().get("drained") == 1, label="summary"
            )
            io.send_control(_summary_command(reply_id, "t1"))  # duplicate: ignored
            await asyncio.sleep(0.05)
            assert _recorded_summary_count() == 1

    asyncio.run(run())


def test_missing_summary_is_recorded_once_after_a_bounded_wait(monkeypatch):
    monkeypatch.setattr("app.deepgram_audio._PLAYBACK_SUMMARY_WAIT_SECONDS", 0.2)
    _install_metrics(monkeypatch)
    runner = _reply_events("The pool closes at ten in the evening.", session_status="ended")

    async def run():
        async with voice_session(
            monkeypatch, auto_audio=False, turn_runner=runner
        ) as (fake, io):
            await _start_turn(io)
            await io.wait_until(
                lambda: "Flush" in [c.get("type") for c in fake.commands], label="synthesis flush"
            )
            fake.push_tts(b"\x01\x02" * 500)
            await io.wait_until(lambda: io.typed("audio.started"), label="audio.started")
            # Complete synthesis so the terminal reply can drain. Wait for the
            # terminal Flush before echoing it so pending_flushes is armed.
            await io.wait_until(
                lambda: "Flush" in [c.get("type") for c in fake.commands], label="terminal flush"
            )
            fake.tts.put_nowait(json.dumps({"type": "Flushed"}))
            # No playback.summary is sent: the terminal reply records it missing.
            await io.wait_until(
                lambda: _recorded_summaries().get("missing") == 1, label="missing summary"
            )
            await asyncio.sleep(0.05)
            assert _recorded_summaries().get("missing") == 1

    asyncio.run(run())


def test_legacy_transport_never_waits_for_or_records_a_missing_summary(monkeypatch):
    """A transport that cannot render a summary must not pay the grace window.

    Regression: the terminal-reply wait used to run for every transport, so an
    older client (or a carrier hop) delayed close by the whole summary grace and
    had a perfectly normal reply counted as `missing`.
    """
    monkeypatch.setattr("app.deepgram_audio._PLAYBACK_SUMMARY_WAIT_SECONDS", 3.0)
    _install_metrics(monkeypatch)
    runner = _reply_events("The pool closes at ten in the evening.", session_status="ended")

    async def run():
        async with voice_session(
            monkeypatch,
            auto_audio=False,
            turn_runner=runner,
            io_class=LegacyIO,
        ) as (fake, io):
            await _start_turn(io)
            await io.wait_until(
                lambda: "Flush" in [c.get("type") for c in fake.commands],
                label="synthesis flush",
            )
            fake.push_tts(b"\x01\x02" * 500)
            await io.wait_until(lambda: io.typed("audio.started"), label="audio.started")
            # Complete synthesis so the terminal reply can drain.
            await io.wait_until(
                lambda: "Flush" in [c.get("type") for c in fake.commands],
                label="terminal flush",
            )
            fake.tts.put_nowait(json.dumps({"type": "Flushed"}))
            await io.wait_until(lambda: io.typed("audio.completed"), label="audio.completed")
            # No `end` is sent: the terminal reply itself must close the session.
            # With a 3 s summary grace, a transport that cannot report a summary
            # would hold the close open and be counted as `missing` (pre-fix).
            await asyncio.wait_for(io.transport, timeout=1.0)
            assert _recorded_summaries().get("missing") in (None, 0)

    asyncio.run(run())


def test_worker_path_records_one_summary_per_accepted_summary(monkeypatch):
    """The worker hop is the single recorder for a relayed summary.

    A summary forwarded across the private hop is parsed by ``InternalVoiceIO``
    and recorded exactly once; a duplicate id is dropped without a second point.
    """
    monkeypatch.setattr("app.deepgram_audio._PLAYBACK_SUMMARY_WAIT_SECONDS", 0.3)
    _install_metrics(monkeypatch)

    runner = _reply_events("The pool closes at ten in the evening.")

    async def run():
        fake = FakeSpeech(aura=True, chunk=b"\x00\x01" * 512, auto_audio=False)
        monkeypatch.setattr("app.deepgram_audio.connect", fake.connect)
        monkeypatch.setattr("app.deepgram_audio.public_address", lambda _: "93.184.216.34")
        monkeypatch.setattr("app.deepgram_audio.build_silero_gate", lambda: _Gate())
        monkeypatch.setattr(
            "app.deepgram_audio.load_payload",
            lambda *_args: {"transcript": [], "turn_count": 0},
        )

        incoming: asyncio.Queue = asyncio.Queue()
        sent: list[str] = []
        changed = asyncio.Event()

        class Socket:
            async def receive(self):
                return await incoming.get()

            async def send_text(self, payload):
                sent.append(payload)
                changed.set()

            async def send_bytes(self, payload):
                pass

            async def close(self):
                pass

        def typed(kind: str) -> list[dict]:
            found = []
            for payload in sent:
                try:
                    item = json.loads(payload)
                except ValueError:
                    continue
                if item.get("type") == kind:
                    found.append(item)
            return found

        async def wait_until(predicate, *, label: str, timeout: float = 3.0):
            deadline = time.monotonic() + timeout
            while not predicate():
                if time.monotonic() > deadline:
                    raise AssertionError(f"Timed out waiting for {label}")
                changed.clear()
                try:
                    await asyncio.wait_for(changed.wait(), timeout=0.05)
                except TimeoutError:
                    pass

        def summary_message(playback_id: str) -> str:
            return PlaybackSummary(
                generation=1,
                playback_id=playback_id,
                turn_id="t1",
                status="drained",
                engine="worklet",
                sample_rate=SAMPLE_RATE,
                first_render_ms=10.0,
                engine_seconds=1.0,
                underruns=1,
                underrun_ms=20.0,
                dropped_samples=0,
                queue_depth_samples=0,
                timing_source="aligned",
            ).model_dump_json()

        io = InternalVoiceIO(Socket(), generation=1, guard=lambda: None)
        config = {
            "key": "test", "voice": "aura-2-asteria-en", "model": "nova-3",
            "output_rate": SAMPLE_RATE,
        }
        transport = asyncio.create_task(
            stream_deepgram(
                io, None, "ses_test", "ws_demo", config, worker_id="w", turn_runner=runner
            )
        )
        try:
            await wait_until(lambda: typed("audio.ready"), label="audio.ready")
            incoming.put_nowait(
                {
                    "type": "websocket.receive",
                    "text": UserMessage(
                        generation=1, text="When does the pool close?"
                    ).model_dump_json(),
                }
            )
            await wait_until(
                lambda: "Flush" in [c.get("type") for c in fake.commands],
                label="synthesis flush",
            )
            fake.push_tts(b"\x01\x02" * 500)
            await wait_until(lambda: typed("audio.started"), label="audio.started")
            reply_id = typed("audio.started")[0]["playback_id"]

            incoming.put_nowait(
                {"type": "websocket.receive", "text": summary_message(reply_id)}
            )
            await wait_until(
                lambda: _recorded_summaries().get("drained") == 1,
                label="worker summary recorded",
            )
            # The same relayed id again must not produce a second data point.
            incoming.put_nowait(
                {"type": "websocket.receive", "text": summary_message(reply_id)}
            )
            await asyncio.sleep(0.1)
            assert _recorded_summary_count() == 1
        finally:
            incoming.put_nowait(
                {"type": "websocket.receive", "text": End(generation=1).model_dump_json()}
            )
            try:
                await asyncio.wait_for(transport, timeout=5)
            except (TimeoutError, asyncio.CancelledError):
                transport.cancel()
                await asyncio.gather(transport, return_exceptions=True)

    asyncio.run(run())


def test_early_summary_does_not_mark_a_later_terminal_reply_missing(monkeypatch):
    """A non-terminal reply's summary must not satisfy the terminal wait.

    Regression: a single session-wide event was set by any earlier summary, so
    the terminal reply's bounded wait returned immediately and recorded a
    missing summary even though its own summary was still in flight.
    """
    monkeypatch.setattr("app.deepgram_audio._PLAYBACK_SUMMARY_WAIT_SECONDS", 1.0)
    _install_metrics(monkeypatch)

    turns = {"n": 0}

    async def runner(_engine, _session_id, _workspace_id, _text, **_options):
        turns["n"] += 1
        status = "active" if turns["n"] == 1 else "ended"
        yield {"type": "assistant.delta", "text": "The pool closes at ten in the evening."}
        yield _completed("The pool closes at ten in the evening.", status)

    def flush_count(fake: FakeSpeech) -> int:
        return sum(1 for command in fake.commands if command.get("type") == "Flush")

    async def run():
        async with voice_session(
            monkeypatch, auto_audio=False, turn_runner=runner
        ) as (fake, io):
            # Turn 1: complete synthesis, then deliver its own summary.
            await _start_turn(io)
            await io.wait_until(lambda: flush_count(fake) >= 1, label="turn 1 flush")
            fake.push_tts(b"\x01\x02" * 500)
            started = await io.wait_until(
                lambda: io.typed("audio.started"), label="turn 1 audio"
            )
            fake.tts.put_nowait(json.dumps({"type": "Flushed"}))
            io.send_control(_summary_command(started[0]["playback_id"], "t1"))
            await io.wait_until(
                lambda: _recorded_summaries().get("drained") == 1, label="turn 1 summary"
            )

            # Turn 2 is terminal; its summary arrives inside the grace window.
            await _start_turn(io)
            await io.wait_until(lambda: flush_count(fake) >= 2, label="terminal flush")
            fake.push_tts(b"\x01\x02" * 500)
            await io.wait_until(
                lambda: len(io.typed("audio.started")) >= 2, label="turn 2 audio"
            )
            terminal_id = io.typed("audio.started")[1]["playback_id"]
            fake.tts.put_nowait(json.dumps({"type": "Flushed"}))
            await asyncio.sleep(0.2)
            io.send_control(_summary_command(terminal_id, "t2"))
            await io.wait_until(
                lambda: _recorded_summaries().get("drained") == 2,
                label="terminal summary recorded",
            )
            assert _recorded_summaries().get("missing") in (None, 0)

    asyncio.run(run())
