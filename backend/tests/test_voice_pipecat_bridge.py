"""One manual Pipecat bridge span wraps the worker turn (no native tracing)."""

import asyncio

import pytest

from app import telemetry
from voice_metrics_fixture import enable_voice_telemetry, histogram_count

pytest.importorskip("pipecat")


def test_pipecat_bridge_span_wraps_the_turn_and_closes(monkeypatch):
    exporter, reader = enable_voice_telemetry()

    async def run():
        from app.voice_pipeline import pipecat_turn_events

        async def fake_runner(_engine, _session, _workspace, _text, **_options):
            yield {"type": "assistant.completed",
                   "message": {"id": "m", "role": "agent", "text": "hi", "time": "",
                               "tool_name": None, "tool_status": None, "latency_ms": None},
                   "citations": [], "tool_calls": [], "guardrails": [],
                   "provider": "openai-compatible", "provider_error": None,
                   "took_ms": 1, "session_status": "active", "workflow_state": {}}

        monkeypatch.setattr("app.voice_pipeline.turn_events", fake_runner)
        async for _event in pipecat_turn_events(None, "ses_test", "ws_demo", "hi", guard=None):
            pass

    asyncio.run(run())
    assert histogram_count(reader, "voice.pipecat.bridge.duration") == 1
    telemetry.shutdown_telemetry(timeout_seconds=1)
    assert any(s.name == "voice.pipecat.bridge" for s in exporter.get_finished_spans())
