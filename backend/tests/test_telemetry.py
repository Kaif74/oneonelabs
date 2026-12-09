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
