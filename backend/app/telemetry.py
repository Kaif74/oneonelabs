"""OpenTelemetry helpers for the OneOne Labs backend.

The module is a safe no-op until :func:`configure_telemetry` installs a
provider: with no provider the global tracer returns non-recording spans and
log events are still emitted as ordinary structured records. Only keys present
in :data:`ALLOWED_ATTRIBUTES` are ever attached to a span or a log event, so
raw transcript text, credentials, and unknown keys cannot leak into telemetry.
OpenTelemetry imports are guarded so a deployment without the SDK can still
import this module.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from app.core.config import get_settings

try:  # pragma: no cover - import guard for SDK-less deployments
    from opentelemetry import trace
    from opentelemetry.context import Context
    from opentelemetry.trace import Link, Span
except ImportError:  # pragma: no cover - SDK absent, keep telemetry a no-op
    trace = None  # type: ignore[assignment]
    Context = Any  # type: ignore[misc,assignment]
    Link = Any  # type: ignore[misc,assignment]
    Span = Any  # type: ignore[misc,assignment]


#: Attribute keys that may be attached to a span or a structured log event.
ALLOWED_ATTRIBUTES: frozenset[str] = frozenset(
    {
        "session_ref",
        "turn_id",
        "playback_id",
        "worker_id",
        "channel",
        "execution_mode",
        "stage",
        "provider",
        "voice",
        "codec",
        "outcome",
        "reason",
        "duration_ms",
        "queue_depth",
        "attempt",
    }
)

#: Keys that are always dropped, even if they also appear in the allowlist.
FORBIDDEN_ATTRIBUTES: frozenset[str] = frozenset(
    {
        "authorization",
        "url",
        "query",
        "text",
        "content",
        "transcript",
        "prompt",
        "reply",
        "audio",
        "payload",
        "body",
        "headers",
        "cookie",
        "api_key",
        "token",
        "secret",
        "password",
        "email",
        "phone",
        "name",
        "key",
        "error.message",
        "exception.message",
        "workspace_id",
    }
)

_LOGGER_NAME = "oneone.telemetry"
_logger = logging.getLogger(_LOGGER_NAME)

_SEVERITY_LEVELS: dict[str, int] = {
    "DEBUG": logging.DEBUG,
    "INFO": logging.INFO,
    "WARNING": logging.WARNING,
    "WARN": logging.WARNING,
    "ERROR": logging.ERROR,
    "CRITICAL": logging.CRITICAL,
}


@dataclass
class _TelemetryState:
    """Process-wide telemetry state, reset between tests.

    ``provider`` is the initialized tracer provider once
    :func:`configure_telemetry` runs (Task 4); until then ``get_tracer`` falls
    back to the global OpenTelemetry tracer. ``global_set`` tracks whether the
    one-shot global providers were published and must never be reset.
    """

    provider: object | None = None
    meter_provider: object | None = None
    global_set: bool = False


_state = _TelemetryState()


class _NullSpan:
    """Minimal non-recording span used when the OpenTelemetry SDK is absent."""

    def is_recording(self) -> bool:
        return False

    def get_span_context(self) -> object | None:
        return None

    def set_attribute(self, *_args: object, **_kwargs: object) -> None:
        return None

    def set_status(self, *_args: object, **_kwargs: object) -> None:
        return None

    def record_exception(self, *_args: object, **_kwargs: object) -> None:
        return None

    def end(self, *_args: object, **_kwargs: object) -> None:
        return None


class _NullTracer:
    """Tracer-shaped no-op used when the OpenTelemetry SDK is absent."""

    @contextmanager
    def start_as_current_span(self, *_args: object, **_kwargs: object) -> Iterator[_NullSpan]:
        yield _NullSpan()


_NULL_TRACER = _NullTracer()


def reset_telemetry_for_tests() -> None:
    """Reset stored providers so tests can install a fresh one.

    The one-shot global provider flags are intentionally not cleared: OpenTelemetry
    only allows the process globals to be set once.
    """
    _state.provider = None
    _state.meter_provider = None


def allowed_attributes(**fields: object) -> dict[str, object]:
    """Return only allowlisted fields, always dropping forbidden keys.

    Unknown keys are dropped silently; a key that is both allowed and forbidden
    is dropped.
    """
    return {
        key: value
        for key, value in fields.items()
        if key in ALLOWED_ATTRIBUTES and key not in FORBIDDEN_ATTRIBUTES
    }


def session_ref(session_id: str) -> str:
    """Derive a stable, opaque, bounded reference for a session id.

    ``base64url(HMAC-SHA256(key, "session:" + session_id))[:22]`` keyed by
    ``secret_key`` then ``voice_worker_secret``, or an unkeyed SHA-256 when
    neither is configured. The result never contains the raw session id.
    """
    settings = get_settings()
    key = (settings.secret_key or settings.voice_worker_secret or "").strip()
    payload = f"session:{session_id}".encode()
    if key:
        digest = hmac.new(key.encode("utf-8"), payload, hashlib.sha256).digest()
    else:
        digest = hashlib.sha256(payload).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")[:22]


def get_tracer(name: str = "oneone") -> Any:
    """Return a tracer for ``name``.

    Task 4 will make this prefer the provider stored on ``_state``; until then
    it uses the global OpenTelemetry tracer, which yields non-recording spans
    when no provider is configured.
    """
    if _state.provider is not None:
        return _state.provider.get_tracer(name)
    if trace is None:  # pragma: no cover - SDK absent
        return _NULL_TRACER
    return trace.get_tracer(name)


@contextmanager
def span(
    name: str,
    *,
    context: Context | None = None,
    links: Sequence[Link] | None = None,
    **attributes: object,
) -> Iterator[Span]:
    """Open a span as the current span, keeping only allowlisted attributes."""
    tracer = get_tracer()
    with tracer.start_as_current_span(
        name,
        context=context,
        links=links,
        attributes=allowed_attributes(**attributes),
    ) as active_span:
        yield active_span


def log_event(event: str, *, severity: str = "INFO", **fields: object) -> None:
    """Emit a structured telemetry event through the module logger.

    The event name is the log message and the allowlisted fields are attached
    under ``extra={"telemetry": ...}`` for the JSON formatter to merge.
    """
    level = _SEVERITY_LEVELS.get(severity.upper(), logging.INFO)
    _logger.log(level, event, extra={"telemetry": allowed_attributes(**fields)})
