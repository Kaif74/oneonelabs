"""Independent injected faults expose one stage and one terminal outcome."""

import asyncio
import functools
import json
from types import SimpleNamespace

from test_voice_gateway_relay_metrics import _drive_failing_relay
from test_voice_local_stage_mapping import FakeWebSocket
from test_voice_turn_state import _finished_reply, _start_turn, voice_session
from voice_metrics_fixture import (
    counter_value,
    enable_voice_telemetry,
    histogram_count,
    histogram_sum,
)

from app import telemetry


def _completed(text: str) -> dict:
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
        "session_status": "active",
        "workflow_state": {},
    }


async def _drain_transport(io) -> None:
    await io.wait_until(lambda: io.typed("error"), label="transport error")
    await asyncio.sleep(0.05)


def test_injected_stt_failure_exposes_stage_and_fails_the_turn(monkeypatch):
    exporter, reader = enable_voice_telemetry()

    async def run():
        async with voice_session(monkeypatch, stt_model="nova-3") as (fake, io):
            await _start_turn(io)
            await io.wait_until(
                lambda: io.typed("assistant.started"), label="turn started"
            )
            fake.push_stt({"type": "Error", "description": "PRIVATE_FIXTURE_DETAIL"})
            # A provider error cancels the in-flight turn; it is a failure, never
            # a barge-in cancellation or a completion.
            await io.wait_until(
                lambda: counter_value(reader, "voice.turn.failures") == 1,
                label="turn failure",
            )
            await _drain_transport(io)
            assert io.typed("error")[-1] == {
                "type": "error", "code": "stt_failed", "detail": "Speech recognition failed"
            }

    asyncio.run(run())
    assert (
        counter_value(reader, "voice.provider.errors", provider="deepgram", stage="stt")
        >= 1
    )
    assert counter_value(reader, "voice.turn.completions") == 0
    assert counter_value(reader, "voice.turn.cancellations") == 0
    telemetry.shutdown_telemetry(timeout_seconds=1)
    assert all(s.end_time is not None for s in exporter.get_finished_spans())


def test_injected_tts_flush_warning_fails_the_turn(monkeypatch):
    exporter, reader = enable_voice_telemetry()

    async def run():
        async with voice_session(monkeypatch, voice="aura-2-asteria-en") as (fake, io):
            await _start_turn(io)
            await io.wait_until(
                lambda: io.typed("assistant.started"), label="turn started"
            )
            # Aura rejects a flush with a Warning; that is a TTS provider
            # failure mid-turn, not a caller barge-in.
            fake.push_tts_event(
                {"type": "Warning", "description": "Flush failed PRIVATE_FIXTURE_DETAIL"}
            )
            await io.wait_until(
                lambda: counter_value(reader, "voice.turn.failures") == 1,
                label="turn failure",
            )
            await _drain_transport(io)
            assert io.typed("error")[-1] == {
                "type": "error", "code": "tts_failed", "detail": "Speech synthesis failed"
            }

    asyncio.run(run())
    assert (
        counter_value(reader, "voice.provider.errors", provider="deepgram", stage="tts")
        >= 1
    )
    assert counter_value(reader, "voice.turn.completions") == 0
    assert counter_value(reader, "voice.turn.cancellations") == 0
    telemetry.shutdown_telemetry(timeout_seconds=1)
    assert all(s.end_time is not None for s in exporter.get_finished_spans())


def test_injected_llm_delay_shows_in_the_llm_stage(monkeypatch):
    _exporter, reader = enable_voice_telemetry()

    async def slow(_engine, _session, _workspace, text, **_options):
        await asyncio.sleep(0.06)
        yield {"type": "assistant.delta", "text": "hello"}
        yield _completed(text)

    async def run():
        async with voice_session(monkeypatch, turn_runner=slow) as (fake, io):
            await _start_turn(io)
            await _finished_reply(io, 0)

    asyncio.run(run())
    assert histogram_sum(reader, "voice.llm.first_delta.duration") >= 0.05
    assert counter_value(reader, "voice.turn.completions") == 1


def test_injected_tts_delay_shows_in_the_tts_stage(monkeypatch):
    _exporter, reader = enable_voice_telemetry()

    async def run():
        async with voice_session(monkeypatch, auto_audio=False) as (fake, io):
            await _start_turn(io)
            await io.wait_until(
                lambda: any(c["type"] == "Speak" for c in fake.commands),
                label="Speak",
            )
            await asyncio.sleep(0.06)
            fake.push_tts(b"\x00\x01" * 512)
            await io.wait_until(
                lambda: any(c["type"] == "Flush" for c in fake.commands),
                label="Flush",
            )
            fake.push_tts(json.dumps({"type": "Flushed"}))
            await _finished_reply(io, 0)

    asyncio.run(run())
    assert histogram_sum(reader, "voice.tts.first_pcm.duration") >= 0.05


def test_injected_relay_failure_shows_in_gateway_stage(monkeypatch):
    _exporter, reader = enable_voice_telemetry()
    asyncio.run(_drive_failing_relay(monkeypatch))  # shared with Task 13
    assert (
        counter_value(reader, "voice.relay.reconnects", outcome="connect_failed") >= 1
    )
    # Admission succeeded; the retries are not counted as extra admissions.
    assert counter_value(reader, "voice.worker.admissions", outcome="admitted") == 1


def test_injected_llm_failure_is_a_failure_and_never_a_completion(monkeypatch):
    _exporter, reader = enable_voice_telemetry()

    async def failing(_engine, _session, _workspace, text, **_options):
        yield {"type": "error", "detail": "provider down"}

    async def run():
        async with voice_session(monkeypatch, turn_runner=failing) as (fake, io):
            await _start_turn(io)
            await io.wait_until(
                lambda: counter_value(reader, "voice.turn.failures") == 1,
                label="turn failure",
            )

    asyncio.run(run())
    assert counter_value(reader, "voice.turn.failures") == 1
    assert counter_value(reader, "voice.turn.completions") == 0


def test_cancelled_reply_is_not_completed_and_keeps_its_playback_id(monkeypatch):
    _exporter, reader = enable_voice_telemetry()
    calls = 0

    async def runner(_engine, _session, _workspace, text, **_options):
        nonlocal calls
        calls += 1
        yield {"type": "assistant.delta", "text": "The pool closes"}
        if calls == 1:
            await asyncio.sleep(0.5)
        yield _completed(text)

    async def run():
        async with voice_session(monkeypatch, stt_model="nova-3", turn_runner=runner) as (
            fake,
            io,
        ):
            await _start_turn(io)
            first = await io.wait_until(
                lambda: io.typed("audio.started"), label="first audio.started"
            )
            io.send_control({"type": "interrupt", "request_id": "stop-1"})
            await io.wait_until(
                lambda: io.typed("audio.interrupted"), label="interrupted"
            )
            interrupted_id = io.typed("audio.interrupted")[-1]["playback_id"]
            assert interrupted_id == first[0]["playback_id"]
            # Wait for the cancelled turn's terminal outcome before the next one.
            await io.wait_until(
                lambda: counter_value(reader, "voice.turn.cancellations") == 1,
                label="cancellation",
            )
            assert counter_value(reader, "voice.turn.completions") == 0
            await _start_turn(io)
            await io.wait_until(
                lambda: len(io.typed("audio.started")) >= 2, label="second turn"
            )
            assert io.typed("audio.started")[1]["playback_id"] != interrupted_id

    asyncio.run(run())


def _local_stage_names(monkeypatch) -> set[str]:
    exporter, _reader = enable_voice_telemetry()

    import app.api.routes.runtime as route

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

    monkeypatch.setattr(
        "app.audio_pipeline.LocalAudioPipeline", lambda **_kw: FakePipeline()
    )
    monkeypatch.setattr(
        "app.deepgram_audio.session_voice_readiness",
        lambda *_a, **_k: SimpleNamespace(
            ready=True, speech_connection_id=None, detail=""
        ),
    )
    monkeypatch.setattr(
        route,
        "_load_for_websocket",
        lambda *_a: {
            "transcript": [{"role": "agent", "text": "Welcome"}],
            "turn_count": 0,
        },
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
    telemetry.shutdown_telemetry(timeout_seconds=1)
    return {s.name for s in exporter.get_finished_spans()}


def _worker_stage_names(monkeypatch) -> set[str]:
    exporter, _reader = enable_voice_telemetry()

    import test_voice_turn_state as turn_state

    from app.deepgram_audio import stream_deepgram

    monkeypatch.setattr(
        turn_state,
        "stream_deepgram",
        functools.partial(
            stream_deepgram, channel="worker_preview", execution_mode="worker"
        ),
    )

    async def run():
        async with voice_session(monkeypatch, stt_model="nova-3") as (fake, io):
            await _start_turn(io)
            await _finished_reply(io, 0)

    asyncio.run(run())
    telemetry.shutdown_telemetry(timeout_seconds=1)
    return {s.name for s in exporter.get_finished_spans()}


def test_stage_names_match_across_local_and_worker_paths(monkeypatch):
    local = _local_stage_names(monkeypatch)
    worker = _worker_stage_names(monkeypatch)
    shared_stages = {"voice.stt", "voice.llm", "voice.tts"}
    # The fallback local pipeline owns the three audio stages only.
    assert shared_stages <= local
    # The shared Deepgram transport emits every stage that the acceptance
    # criterion names, including the media send and the per-turn root span.
    assert shared_stages | {"voice.media.send", "voice.turn"} <= worker


def test_stage_metrics_carry_the_transport_labels(monkeypatch):
    _exporter, reader = enable_voice_telemetry()

    import test_voice_turn_state as turn_state

    from app.deepgram_audio import stream_deepgram

    monkeypatch.setattr(
        turn_state,
        "stream_deepgram",
        functools.partial(
            stream_deepgram, channel="worker_preview", execution_mode="worker"
        ),
    )

    async def run():
        async with voice_session(monkeypatch, stt_model="nova-3") as (fake, io):
            await _start_turn(io)
            await _finished_reply(io, 0)

    asyncio.run(run())
    labeled = {"channel": "worker_preview", "execution_mode": "worker"}
    assert histogram_count(reader, "voice.media.first_send.duration", **labeled) == 1
    assert counter_value(reader, "voice.turn.completions", **labeled) == 1
    # The instrument has exactly one series; this guards against a second,
    # differently labeled recording rather than proving the label values.
    assert histogram_count(reader, "voice.media.first_send.duration") == 1
