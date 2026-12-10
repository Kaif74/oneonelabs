import re

from opentelemetry import trace
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app import telemetry
from app.core.config import Settings

SESSION = "11111111-2222-3333-4444-555555555555"

TRACE_ID = "0af7651916cd43dd8448eb211c80319c"
SPAN_ID = "b7ad6b7169203331"
TRACEPARENT = f"00-{TRACE_ID}-{SPAN_ID}-01"


def _settings(**overrides):
    return Settings(_env_file=None, **overrides)


def test_session_ref_is_stable_opaque_and_bounded():
    first = telemetry.session_ref(SESSION)
    assert first == telemetry.session_ref(SESSION)
    assert len(first) == 22
    assert SESSION not in first
    assert re.fullmatch(r"[A-Za-z0-9_-]{22}", first)


def test_allowlist_drops_unknown_and_forbidden():
    out = telemetry.allowed_attributes(
        session_ref="abc", turn_id="t1", text="SECRET", authorization="Bearer x", nonsense=1
    )
    assert out == {"session_ref": "abc", "turn_id": "t1"}


# The seven previously-missing brief-mandated forbidden keys.
_FORBIDDEN_KEYS = (
    "prompt",
    "reply",
    "audio",
    "name",
    "key",
    "error.message",
    "exception.message",
)

_FORBIDDEN_INPUTS = {
    "text": "SECRET",
    "transcript": "SECRET",
    "prompt": "SECRET",
    "reply": "SECRET",
    "audio": b"SECRET",
    "phone": "+15551234567",
    "email": "secret@example.test",
    "name": "SECRET",
    "authorization": "Bearer x",
    "url": "https://example.test",
    "query": "secret=1",
    "error.message": "SECRET",
    "exception.message": "SECRET",
    "headers": {"authorization": "Bearer x"},
    "key": "SECRET",
}


def test_allowlist_drops_all_forbidden_keys():
    out = telemetry.allowed_attributes(session_ref="abc", turn_id="t1", **_FORBIDDEN_INPUTS)
    assert out == {"session_ref": "abc", "turn_id": "t1"}
    for key in _FORBIDDEN_KEYS:
        assert key in telemetry.FORBIDDEN_ATTRIBUTES
        assert key not in out


def test_disabled_span_is_non_recording():
    telemetry.reset_telemetry_for_tests()
    with telemetry.span("voice.test") as span:
        assert span.is_recording() is False
        # NOTE: brief wrote `trace.get_current_span(span.get_span_context())`.
        # `get_current_span` takes a Context, not a SpanContext (SDK 1.45.1),
        # so the span is placed in a context first to preserve the assertion.
        assert trace.get_current_span(trace.set_span_in_context(span)) is not None


def test_configure_once_and_flush():
    telemetry.reset_telemetry_for_tests()
    exporter = InMemorySpanExporter()
    kwargs = dict(
        service_name="oneone-api",
        environment="test",
        version="0.1",
        instance_id="pid-1",
        settings=_settings(),
        span_exporter=exporter,
    )
    assert telemetry.configure_telemetry(**kwargs) is True
    assert telemetry.configure_telemetry(**kwargs) is False
    with telemetry.span("voice.test"):
        pass
    telemetry.shutdown_telemetry(timeout_seconds=1)
    assert [s.name for s in exporter.get_finished_spans()] == ["voice.test"]


def test_export_disabled_without_endpoint(monkeypatch):
    telemetry.reset_telemetry_for_tests()
    called = {"exporter": False}

    def fake_exporter(*args, **kwargs):
        called["exporter"] = True

    monkeypatch.setattr("app.telemetry.OTLPSpanExporter", fake_exporter)
    assert (
        telemetry.configure_telemetry(
            service_name="oneone-api",
            environment="test",
            version="0.1",
            instance_id="pid-1",
            settings=_settings(otel_endpoint=""),
        )
        is True
    )
    assert called["exporter"] is False


def test_parallel_spans_keep_separate_trace_ids():
    import asyncio

    telemetry.reset_telemetry_for_tests()
    exporter = InMemorySpanExporter()
    telemetry.configure_telemetry(
        service_name="oneone-api",
        environment="test",
        version="0.1",
        instance_id="pid-1",
        settings=_settings(),
        span_exporter=exporter,
    )

    async def work():
        with telemetry.span("voice.parallel"):
            await asyncio.sleep(0)

    async def main():
        # NOTE: the brief wrote `asyncio.run(asyncio.gather(work(), work()))`,
        # but `asyncio.gather` returns a Future and `asyncio.run` requires a
        # coroutine, so gather is awaited inside a coroutine instead. The
        # assertion (two parallel spans keep distinct trace ids) is unchanged.
        await asyncio.gather(work(), work())

    asyncio.run(main())
    telemetry.shutdown_telemetry(timeout_seconds=1)
    trace_ids = {s.get_span_context().trace_id for s in exporter.get_finished_spans()}
    assert len(trace_ids) == 2


def test_inject_extract_round_trip_excludes_baggage():
    ctx = telemetry.extract_trace_context({"traceparent": TRACEPARENT, "baggage": "k=v"})
    headers = telemetry.inject_trace_headers({}, context=ctx)
    assert headers["traceparent"] == TRACEPARENT
    assert "baggage" not in headers


def test_malformed_traceparent_is_ignored():
    ctx = telemetry.extract_trace_context({"traceparent": "garbage"})
    span_context = trace.get_current_span(ctx).get_span_context()
    assert span_context.is_valid is False


def test_shutdown_clears_providers_so_configure_rearms():
    telemetry.reset_telemetry_for_tests()
    first = InMemorySpanExporter()
    kwargs = dict(service_name="oneone-api", environment="test", version="0.1",
                  instance_id="pid-1", settings=_settings())
    assert telemetry.configure_telemetry(span_exporter=first, **kwargs) is True
    with telemetry.span("voice.one"):
        pass
    telemetry.shutdown_telemetry(timeout_seconds=1)
    telemetry.reset_telemetry_for_tests()
    second = InMemorySpanExporter()
    assert telemetry.configure_telemetry(span_exporter=second, **kwargs) is True
    with telemetry.span("voice.two"):
        pass
    telemetry.shutdown_telemetry(timeout_seconds=1)
    assert [s.name for s in second.get_finished_spans()] == ["voice.two"]
