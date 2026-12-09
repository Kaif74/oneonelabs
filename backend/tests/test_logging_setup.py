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


def test_loguru_bridge_is_single_and_keeps_trace_id():
    stream = io.StringIO()
    configure_logging(service_name="oneone-api", level="INFO",
                      environment="test", version="1", stream=stream)
    configure_logging(service_name="oneone-api", level="INFO",
                      environment="test", version="1", stream=stream)
    assert len(logger._core.handlers) == 1  # single sink after repeated setup
    with telemetry.span("voice.test") as span:
        logger.info("bridged message")
    record = [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()][-1]
    assert record["message"] == "bridged message"
    assert record["trace_id"] == format(span.get_span_context().trace_id, "032x")
