"""The runtime bridge exposes the LLM stage and counts a provider failure."""

import asyncio

from voice_metrics_fixture import counter_value, enable_voice_telemetry

from app import telemetry


class _NullCtx:
    def __enter__(self):
        return type("S", (), {"info": {}})()

    def __exit__(self, *_args):
        return False


def test_llm_failure_counts_a_provider_error(monkeypatch):
    exporter, reader = enable_voice_telemetry()

    async def collect():
        from app import runtime_stream

        def explode(*_args, **_kwargs):
            raise RuntimeError("provider down")

        monkeypatch.setattr(runtime_stream, "resolve_runtime", lambda *_a, **_k: object())
        monkeypatch.setattr(runtime_stream, "resolve_agent", lambda *_a, **_k: object())
        monkeypatch.setattr(runtime_stream, "process_message", explode)
        monkeypatch.setattr(runtime_stream, "TenantSession", lambda *_a, **_k: _NullCtx())
        async for _event in runtime_stream.turn_events(
            None, "ses_test", "ws_demo", "hi", cancellable_llm=True
        ):
            pass

    asyncio.run(collect())
    assert counter_value(reader, "voice.provider.errors", provider="llm", stage="llm") == 1
    telemetry.shutdown_telemetry(timeout_seconds=1)
    assert any(s.name == "voice.llm" for s in exporter.get_finished_spans())
