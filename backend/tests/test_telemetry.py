import re

from opentelemetry import trace

from app import telemetry

SESSION = "11111111-2222-3333-4444-555555555555"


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


def test_disabled_span_is_non_recording():
    telemetry.reset_telemetry_for_tests()
    with telemetry.span("voice.test") as span:
        assert span.is_recording() is False
        # NOTE: brief wrote `trace.get_current_span(span.get_span_context())`.
        # `get_current_span` takes a Context, not a SpanContext (SDK 1.45.1),
        # so the span is placed in a context first to preserve the assertion.
        assert trace.get_current_span(trace.set_span_in_context(span)) is not None
