import io
import json
import logging

from loguru import logger

from app import telemetry
from app.logging_setup import configure_logging, sanitize_message


def _records(stream):
    return [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()]


def test_telemetry_event_has_correlation_and_no_forbidden_fields():
    stream = io.StringIO()
    configure_logging(service_name="oneone-api", level="INFO",
                      environment="test", version="1", stream=stream)
    with telemetry.span("voice.turn"):
        telemetry.log_event("voice.turn.started", turn_id="t1", session_ref="abc",
                            text="SECRET_TRANSCRIPT")
    record = _records(stream)[-1]
    assert record["event"] == "voice.turn.started"
    assert record["turn_id"] == "t1"
    assert record["service"] == "oneone-api"
    assert len(record["trace_id"]) == 32
    assert "SECRET_TRANSCRIPT" not in stream.getvalue()


def test_exception_emits_type_only():
    stream = io.StringIO()
    configure_logging(service_name="oneone-api", level="INFO",
                      environment="test", version="1", stream=stream)
    try:
        raise RuntimeError("boom sk-live-123 +15551234567")
    except RuntimeError:
        logging.getLogger("oneone.test").exception("failed")
    text = stream.getvalue()
    record = _records(stream)[-1]
    assert record["exception"]["type"] == "RuntimeError"
    assert "sk-live-123" not in text and "+15551234567" not in text


def test_free_form_message_is_sanitized_and_truncated():
    assert "+15551234567" not in sanitize_message("call +15551234567")
    assert "sk-live-123" not in sanitize_message("key sk-live-123")
    assert len(sanitize_message("x" * 2000)) <= 512


def test_repeating_failures_are_rate_limited():
    stream = io.StringIO()
    configure_logging(service_name="oneone-api", level="INFO",
                      environment="test", version="1", stream=stream)
    for _ in range(50):
        telemetry.log_event("voice.stage.failed", severity="ERROR", reason="provider_timeout")
    records = [r for r in _records(stream) if r["event"] == "voice.stage.failed"]
    assert 1 <= len(records) < 50
    assert any(r.get("suppressed", 0) > 0 for r in records)


def test_unicode_and_oversize_do_not_raise():
    text = sanitize_message("नमस्ते " + "x" * 5000)
    assert len(text) <= 512


def test_structured_event_has_event_and_no_message():
    stream = io.StringIO()
    configure_logging(service_name="oneone-api", level="INFO",
                      environment="test", version="1", stream=stream)
    telemetry.log_event("voice.turn.started", turn_id="t1")
    record = _records(stream)[-1]
    assert record["event"] == "voice.turn.started"
    assert "message" not in record


def test_free_form_record_keeps_message():
    stream = io.StringIO()
    configure_logging(service_name="oneone-api", level="INFO",
                      environment="test", version="1", stream=stream)
    logging.getLogger("oneone.other").warning("hello there")
    record = _records(stream)[-1]
    assert record["message"] == "hello there"


def test_loguru_bridge_installs_one_sink_and_emits_message():
    stream = io.StringIO()
    configure_logging(service_name="oneone-api", level="INFO",
                      environment="test", version="1", stream=stream)
    configure_logging(service_name="oneone-api", level="INFO",
                      environment="test", version="1", stream=stream)
    assert len(logger._core.handlers) == 1  # single sink after repeated setup
    with telemetry.span("voice.test"):
        logger.info("bridged once")
    record = _records(stream)[-1]
    assert record["message"] == "bridged once"
    assert record["trace_id"]


def test_configure_logging_reenables_disabled_application_logger():
    # Simulate the alembic ``fileConfig`` default (``disable_existing_loggers=True``):
    # an already-created application logger is marked disabled and would drop
    # every record before it reaches the root handler.
    logging.getLogger("oneone.telemetry").disabled = True

    stream = io.StringIO()
    configure_logging(service_name="oneone-api", level="INFO",
                      environment="test", version="1", stream=stream)
    telemetry.log_event("voice.turn.started", turn_id="t1")

    records = [r for r in _records(stream) if r["event"] == "voice.turn.started"]
    assert records, "disabled application logger dropped the structured event"
    assert records[-1]["turn_id"] == "t1"
    assert logging.getLogger("oneone.telemetry").disabled is False


def test_loguru_bridge_preserves_real_trace_id():
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    from app.core.config import get_settings
    telemetry.reset_telemetry_for_tests()
    telemetry.configure_telemetry(
        service_name="oneone-api", environment="test", version="1",
        instance_id="pid-1", settings=get_settings(), span_exporter=InMemorySpanExporter(),
    )
    stream = io.StringIO()
    configure_logging(service_name="oneone-api", level="INFO",
                      environment="test", version="1", stream=stream)
    with telemetry.span("voice.test") as span:
        expected = format(span.get_span_context().trace_id, "032x")
        assert expected != "0" * 32
        logger.info("bridged with real context")
    record = _records(stream)[-1]
    assert record["trace_id"] == expected
