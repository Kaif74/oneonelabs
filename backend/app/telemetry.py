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
import threading
import time
from collections import deque
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from app.core.config import get_settings

try:  # pragma: no cover - API guard for deployments without OpenTelemetry
    from opentelemetry import trace
    from opentelemetry.context import Context
    from opentelemetry.trace import Link, Span
    from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
except ImportError:  # pragma: no cover - API absent, keep telemetry a no-op
    trace = None  # type: ignore[assignment]
    TraceContextTextMapPropagator = None  # type: ignore[misc,assignment]
    Span = Any  # type: ignore[misc,assignment]

    class Context:  # type: ignore[no-redef]
        """Empty stand-in context when the OpenTelemetry API is absent."""

    class Link:  # type: ignore[no-redef]
        """Stand-in span link when the OpenTelemetry API is absent."""

        def __init__(self, context: object = None, attributes: object = None) -> None:
            self.context = context
            self.attributes = attributes


try:  # pragma: no cover - SDK guard, metrics stay off without it
    from opentelemetry import metrics
    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor
    from opentelemetry.sdk.trace.sampling import (
        ALWAYS_OFF,
        ALWAYS_ON,
        ParentBased,
        TraceIdRatioBased,
    )
except ImportError:  # pragma: no cover - SDK absent, keep telemetry a no-op
    metrics = None  # type: ignore[assignment]
    MeterProvider = None  # type: ignore[assignment,misc]
    PeriodicExportingMetricReader = None  # type: ignore[assignment,misc]
    Resource = None  # type: ignore[assignment,misc]
    TracerProvider = None  # type: ignore[assignment,misc]
    BatchSpanProcessor = None  # type: ignore[assignment,misc]
    ParentBased = None  # type: ignore[assignment,misc]
    TraceIdRatioBased = None  # type: ignore[assignment,misc]
    ALWAYS_ON = ALWAYS_OFF = None  # type: ignore[assignment]

try:  # pragma: no cover - OTLP exporter is optional
    from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
except ImportError:  # pragma: no cover - exporter absent, export stays off
    OTLPMetricExporter = None  # type: ignore[assignment,misc]
    OTLPSpanExporter = None  # type: ignore[assignment,misc]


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

#: Rate limiter defaults for repeating failure events: at most
#: ``_RATE_LIMIT_MAX_EVENTS`` emissions per ``_RATE_LIMIT_WINDOW_SECONDS``,
#: after which one record carrying a ``suppressed`` count is emitted every
#: ``_RATE_LIMIT_REPORT_EVERY`` suppressed repeats.
_RATE_LIMIT_WINDOW_SECONDS = 10.0
_RATE_LIMIT_MAX_EVENTS = 5
_RATE_LIMIT_REPORT_EVERY = 5
#: Upper bound on distinct ``(event, reason)`` keys tracked at once.
_RATE_LIMIT_MAX_KEYS = 1024


class _RateLimiter:
    """Bounded, thread-safe rate limiter keyed by ``(event, reason)``.

    ``check`` returns ``(emit, suppressed)``. ``emit`` is ``True`` for the first
    ``max_events`` occurrences inside the window and for each summary record
    emitted once every ``report_every`` repeats have been suppressed.
    ``suppressed`` is the running count of repeats folded into the record (``0``
    for a normal emission); it resets once the window clears.
    """

    def __init__(
        self,
        *,
        window_seconds: float = _RATE_LIMIT_WINDOW_SECONDS,
        max_events: int = _RATE_LIMIT_MAX_EVENTS,
        report_every: int = _RATE_LIMIT_REPORT_EVERY,
        max_keys: int = _RATE_LIMIT_MAX_KEYS,
    ) -> None:
        self._window = max(0.0, window_seconds)
        self._max_events = max(1, max_events)
        self._report_every = max(1, report_every)
        self._max_keys = max(1, max_keys)
        self._events: dict[tuple[str, object], deque[float]] = {}
        self._suppressed: dict[tuple[str, object], int] = {}
        self._lock = threading.Lock()

    def check(self, key: tuple[str, object]) -> tuple[bool, int]:
        now = time.monotonic()
        with self._lock:
            if key not in self._events:
                self._evict(now)
            timestamps = self._events.setdefault(key, deque())
            cutoff = now - self._window
            while timestamps and timestamps[0] <= cutoff:
                timestamps.popleft()
            if len(timestamps) < self._max_events:
                timestamps.append(now)
                return True, self._suppressed.pop(key, 0)
            suppressed = self._suppressed.get(key, 0) + 1
            self._suppressed[key] = suppressed
            if suppressed % self._report_every == 0:
                return True, suppressed
            return False, suppressed

    def _evict(self, now: float) -> None:
        """Drop stale keys, then oldest keys, keeping the map bounded."""
        if len(self._events) < self._max_keys:
            return
        cutoff = now - self._window
        for key in [k for k, stamps in self._events.items() if not stamps or stamps[-1] <= cutoff]:
            self._events.pop(key, None)
            self._suppressed.pop(key, None)
        while len(self._events) >= self._max_keys:
            oldest = next(iter(self._events))
            self._events.pop(oldest, None)
            self._suppressed.pop(oldest, None)

    def reset(self) -> None:
        """Clear all tracked windows and suppression counts.

        Used by :func:`reset_rate_limiter_for_tests` so one test cannot leak a
        consumed rate-limit window into the next.
        """
        with self._lock:
            self._events.clear()
            self._suppressed.clear()


_rate_limiter = _RateLimiter()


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


class _NullInstrument:
    """Instrument-shaped no-op returned by :class:`_NullMeter`."""

    def add(self, *_args: object, **_kwargs: object) -> None:
        return None

    def record(self, *_args: object, **_kwargs: object) -> None:
        return None


class _NullMeter:
    """Meter-shaped no-op used when the OpenTelemetry SDK is absent."""

    def create_counter(self, *_args: object, **_kwargs: object) -> _NullInstrument:
        return _NullInstrument()

    def create_histogram(self, *_args: object, **_kwargs: object) -> _NullInstrument:
        return _NullInstrument()

    def create_up_down_counter(self, *_args: object, **_kwargs: object) -> _NullInstrument:
        return _NullInstrument()

    def create_gauge(self, *_args: object, **_kwargs: object) -> _NullInstrument:
        return _NullInstrument()


_NULL_METER = _NullMeter()

#: W3C trace-context propagator for inject/extract. Only this propagator is
#: used: baggage is deliberately never injected or extracted.
_TRACE_CONTEXT_PROPAGATOR: Any = (
    TraceContextTextMapPropagator() if TraceContextTextMapPropagator is not None else None
)

#: Sampler names accepted by ``settings.otel_traces_sampler``, keyed lowercase.
_SAMPLER_FACTORIES = {
    "always_on": lambda: ALWAYS_ON,
    "always_off": lambda: ALWAYS_OFF,
    "traceidratio": lambda: TraceIdRatioBased(1.0),
    "parentbased_always_on": lambda: ParentBased(ALWAYS_ON),
    "parentbased_always_off": lambda: ParentBased(ALWAYS_OFF),
    "parentbased_traceidratio": lambda: ParentBased(TraceIdRatioBased(1.0)),
}


def _build_sampler(name: str) -> Any:
    """Return a sampler for ``name``, defaulting to ``ParentBased(AlwaysOn)``."""
    factory = _SAMPLER_FACTORIES.get((name or "").strip().lower())
    if factory is None:
        return ParentBased(ALWAYS_ON)
    return factory()


def _export_headers(settings: Any) -> dict[str, str] | None:
    """Return the OTLP ``Authorization`` header, or ``None`` when unset."""
    token = (getattr(settings, "otel_auth_token", "") or "").strip()
    if not token:
        return None
    return {"Authorization": f"Bearer {token}"}


def configure_telemetry(
    *,
    service_name: str,
    environment: str,
    version: str,
    instance_id: str,
    settings: Any,
    span_exporter: Any = None,
    metric_reader: Any = None,
) -> bool:
    """Build the process tracer/meter providers and publish the globals once.

    Returns ``True`` when this call installed the providers and ``False`` when a
    provider is already installed for the current generation. The OpenTelemetry
    global setters are only invoked once per process (guarded by
    ``_state.global_set``, which :func:`reset_telemetry_for_tests` never clears);
    ``get_tracer``/``get_meter`` prefer the providers stored on ``_state`` so
    tests can swap in a fresh exporter after a reset without fighting the
    set-once globals. An empty ``settings.otel_endpoint`` never constructs an
    OTLP exporter, and a missing SDK leaves the module a safe no-op.
    """
    if _state.provider is not None:
        return False
    if trace is None or TracerProvider is None:  # pragma: no cover - SDK absent
        _logger.warning("telemetry disabled: OpenTelemetry SDK not installed")
        return False

    endpoint = (getattr(settings, "otel_endpoint", "") or "").strip()
    headers = _export_headers(settings)
    resource = Resource.create(
        {
            "service.name": service_name,
            "service.version": version,
            "deployment.environment": environment,
            "service.instance.id": instance_id,
        }
    )

    exporter = span_exporter
    if exporter is None and endpoint and OTLPSpanExporter is not None:
        exporter = OTLPSpanExporter(
            endpoint=f"{endpoint.rstrip('/')}/v1/traces",
            headers=headers,
            timeout=settings.otel_export_timeout_seconds,
        )

    tracer_provider = TracerProvider(
        resource=resource, sampler=_build_sampler(settings.otel_traces_sampler)
    )
    if exporter is not None:
        tracer_provider.add_span_processor(
            BatchSpanProcessor(
                exporter,
                schedule_delay_millis=settings.otel_trace_schedule_delay_ms,
            )
        )

    reader = metric_reader
    if reader is None and endpoint and OTLPMetricExporter is not None:
        reader = PeriodicExportingMetricReader(
            OTLPMetricExporter(
                endpoint=f"{endpoint.rstrip('/')}/v1/metrics",
                headers=headers,
                timeout=settings.otel_export_timeout_seconds,
            ),
            export_interval_millis=int(settings.otel_metric_interval_seconds * 1000),
        )
    meter_provider = MeterProvider(
        resource=resource, metric_readers=[reader] if reader is not None else []
    )

    _state.provider = tracer_provider
    _state.meter_provider = meter_provider

    if not _state.global_set:
        trace.set_tracer_provider(tracer_provider)
        metrics.set_meter_provider(meter_provider)
        _state.global_set = True

    return True


def shutdown_telemetry(*, timeout_seconds: float = 5.0) -> None:
    """Flush and shut down the stored providers within ``timeout_seconds``.

    ``force_flush`` then ``shutdown`` run for each provider under a shared
    deadline; exporter failures are logged once at warning level and never
    raised. A no-op when no provider is installed.

    The stored providers are cleared once shut down, so no shut-down provider
    stays reachable through :func:`get_tracer`/:func:`get_meter` and a later
    :func:`reset_telemetry_for_tests` + :func:`configure_telemetry` can install a
    fresh exporter. ``global_set`` is deliberately left unchanged: the
    OpenTelemetry process globals may only be published once.
    """
    providers = [
        provider for provider in (_state.provider, _state.meter_provider) if provider is not None
    ]
    if not providers:
        return

    deadline = time.monotonic() + max(0.0, float(timeout_seconds))
    for provider in providers:
        remaining = max(0.0, deadline - time.monotonic())
        timeout_millis = max(1, int(remaining * 1000))
        _flush_provider(provider, timeout_millis)
        _shutdown_provider(provider)

    _state.provider = None
    _state.meter_provider = None


def _flush_provider(provider: object, timeout_millis: int) -> None:
    force_flush = getattr(provider, "force_flush", None)
    if not callable(force_flush):
        return
    try:
        force_flush(timeout_millis=timeout_millis)
    except Exception as exc:  # noqa: BLE001 - export failures must never escape
        _logger.warning(
            "telemetry flush failed: %s",
            type(exc).__name__,
            extra={"telemetry": {"outcome": "flush_failed"}},
        )


def _shutdown_provider(provider: object) -> None:
    shutdown = getattr(provider, "shutdown", None)
    if not callable(shutdown):
        return
    try:
        shutdown()
    except Exception as exc:  # noqa: BLE001 - shutdown failures must never escape
        _logger.warning(
            "telemetry shutdown failed: %s",
            type(exc).__name__,
            extra={"telemetry": {"outcome": "shutdown_failed"}},
        )


def reset_telemetry_for_tests() -> None:
    """Reset stored providers so tests can install a fresh one.

    The one-shot global provider flags are intentionally not cleared: OpenTelemetry
    only allows the process globals to be set once.
    """
    _state.provider = None
    _state.meter_provider = None


def reset_rate_limiter_for_tests() -> None:
    """Clear the log-event rate limiter so tests do not share its state."""
    _rate_limiter.reset()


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

    Prefers the provider stored on ``_state`` (installed by
    :func:`configure_telemetry`). Before any provider is published the global
    OpenTelemetry tracer is used, which yields non-recording spans when no
    provider is configured. Once :func:`configure_telemetry` has published the
    process globals (``global_set``), an empty ``_state.provider`` means telemetry
    was shut down or reset, so a no-op tracer is returned rather than a possibly
    shut-down global provider.
    """
    if _state.provider is not None:
        return _state.provider.get_tracer(name)
    if trace is None or TracerProvider is None:  # pragma: no cover - SDK absent
        return _NULL_TRACER
    if _state.global_set:
        return _NULL_TRACER
    return trace.get_tracer(name)


def get_meter(name: str = "oneone") -> Any:
    """Return a meter for ``name``.

    Prefers the provider stored on ``_state`` (installed by
    :func:`configure_telemetry`). Before any provider is published the global
    OpenTelemetry meter is used, or a no-op meter when the SDK is absent. Once
    ``configure_telemetry`` has published the process globals, an empty
    ``_state.meter_provider`` yields a no-op meter rather than a possibly
    shut-down global one.
    """
    if _state.meter_provider is not None:
        return _state.meter_provider.get_meter(name)
    if metrics is None or MeterProvider is None:  # pragma: no cover - SDK absent
        return _NULL_METER
    if _state.global_set:
        return _NULL_METER
    return metrics.get_meter(name)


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

    Repeating failures (``WARNING`` and above, or any event carrying a
    ``reason``) are rate limited per ``(event, reason)``: the first few pass
    through, then repeats are folded into an occasional record that carries a
    ``suppressed`` count instead of emitting every failure.
    """
    level = _SEVERITY_LEVELS.get(severity.upper(), logging.INFO)
    attributes = allowed_attributes(**fields)
    if level >= logging.WARNING or "reason" in attributes:
        emit, suppressed = _rate_limiter.check((event, attributes.get("reason")))
        if not emit:
            return
        if suppressed:
            attributes = {**attributes, "suppressed": suppressed}
    _logger.log(level, event, extra={"telemetry": attributes})


def inject_trace_headers(
    headers: dict[str, str], *, context: Context | None = None
) -> dict[str, str]:
    """Inject W3C trace context into ``headers`` and return the same mapping.

    Only :class:`~opentelemetry.trace.propagation.tracecontext.TraceContextTextMapPropagator`
    is used, so the sole key written is lowercase ``traceparent``; baggage is
    never injected. ``context`` defaults to the current active context. When
    the propagation API is absent the headers are returned unchanged.
    """
    if _TRACE_CONTEXT_PROPAGATOR is None:  # pragma: no cover - propagation API absent
        return headers
    _TRACE_CONTEXT_PROPAGATOR.inject(headers, context=context)
    return headers


def extract_trace_context(headers: Mapping[str, str]) -> Context:
    """Extract a W3C trace context from ``headers``.

    Only the trace-context propagator is used, so ``baggage`` is ignored. A
    missing, unknown, or malformed ``traceparent`` yields a context whose span
    is invalid rather than raising. When the propagation API is absent an
    empty context is returned.
    """
    if _TRACE_CONTEXT_PROPAGATOR is None:  # pragma: no cover - propagation API absent
        return Context()
    return _TRACE_CONTEXT_PROPAGATOR.extract(carrier=headers)
