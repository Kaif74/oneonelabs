"""The model event loop emits one ``voice.llm`` span and reuses its timings."""

import asyncio

import pytest

from app import telemetry
from test_voice_turn_state import _finished_reply, _start_turn, voice_session
from voice_metrics_fixture import enable_voice_telemetry, histogram_count, histogram_sum


def test_llm_stage_records_first_delta_and_complete(monkeypatch):
    exporter, reader = enable_voice_telemetry()

    async def slow_runner(_engine, _session_id, _workspace_id, text, **_options):
        await asyncio.sleep(0.05)
        yield {"type": "assistant.delta", "text": "The pool closes at ten."}
        yield {
            "type": "assistant.completed", "took_ms": 700,
            "message": {"id": "m", "role": "agent", "text": "The pool closes at ten.",
                        "time": "", "tool_name": None, "tool_status": None, "latency_ms": None},
            "citations": [], "tool_calls": [], "guardrails": [],
            "provider": "openai-compatible", "provider_error": None,
            "session_status": "active", "workflow_state": {},
        }

    async def run():
        async with voice_session(monkeypatch, stt_model="nova-3", turn_runner=slow_runner) as (
            fake,
            io,
        ):
            await _start_turn(io)
            await _finished_reply(io, 0)

    asyncio.run(run())
    assert histogram_count(reader, "voice.llm.first_delta.duration") == 1
    assert histogram_sum(reader, "voice.llm.first_delta.duration") >= 0.04
    assert histogram_sum(reader, "voice.llm.complete.duration") == pytest.approx(0.7)
    telemetry.shutdown_telemetry(timeout_seconds=1)
    assert any(s.name == "voice.llm" for s in exporter.get_finished_spans())
