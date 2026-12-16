"""One root ``voice.turn`` span and exactly one terminal outcome per turn."""

import asyncio
import functools

import test_voice_turn_state as turn_state
from opentelemetry import trace
from opentelemetry.trace import Link
from test_voice_turn_state import _finished_reply, _start_turn, voice_session
from voice_metrics_fixture import _data_points, counter_value, enable_voice_telemetry

from app import telemetry
from app.deepgram_audio import stream_deepgram


def test_completed_turn_records_exactly_one_completion(monkeypatch):
    _exporter, reader = enable_voice_telemetry()

    async def run():
        async with voice_session(monkeypatch, stt_model="nova-3") as (fake, io):
            await _start_turn(io)
            await _finished_reply(io, 0)

    asyncio.run(run())
    assert counter_value(reader, "voice.turn.completions") == 1
    assert counter_value(reader, "voice.turn.cancellations") == 0


def test_cancelled_turn_is_never_counted_as_completed(monkeypatch):
    exporter, reader = enable_voice_telemetry()
    parent = telemetry.extract_trace_context(
        {"traceparent": "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"}
    )
    link = Link(trace.get_current_span(parent).get_span_context())
    monkeypatch.setattr(
        turn_state,
        "stream_deepgram",
        functools.partial(stream_deepgram, admission_links=[link]),
    )

    async def slow_runner(_engine, _session_id, _workspace_id, text, **_options):
        yield {"type": "assistant.delta", "text": "The pool closes"}
        await asyncio.sleep(0.5)
        yield {
            "type": "assistant.completed",
            "took_ms": 500,
            "message": {"id": "m", "role": "agent", "text": text, "time": "",
                        "tool_name": None, "tool_status": None, "latency_ms": None},
            "citations": [], "tool_calls": [], "guardrails": [],
            "provider": "openai-compatible", "provider_error": None,
            "session_status": "active", "workflow_state": {},
        }

    async def run():
        async with voice_session(
            monkeypatch, stt_model="nova-3", turn_runner=slow_runner
        ) as (fake, io):
            await _start_turn(io)
            await io.wait_until(lambda: io.typed("audio.started"), label="audio.started")
            io.send_control({"type": "interrupt", "request_id": "stop-1"})
            await io.wait_until(lambda: io.typed("audio.interrupted"), label="interrupt")

    asyncio.run(run())
    assert counter_value(reader, "voice.turn.cancellations") == 1
    # A missing series and a zero counter both sum to zero. Check that a
    # fresh process exports a zero completion point with the attempt labels.
    [attempt] = _data_points(reader, "voice.turn.attempts")
    [completion] = _data_points(reader, "voice.turn.completions")
    assert attempt.value == 1
    assert completion.value == 0
    assert completion.attributes == attempt.attributes
    telemetry.shutdown_telemetry(timeout_seconds=1)
    turns = [s for s in exporter.get_finished_spans() if s.name == "voice.turn"]
    assert turns and turns[0].parent is None
    assert turns[0].links
    assert turns[0].links[0].context.trace_id == 0x0AF7651916CD43DD8448EB211C80319C
