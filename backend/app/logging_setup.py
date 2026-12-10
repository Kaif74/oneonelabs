"""Root-wide JSON logging with redaction.

:func:`configure_logging` replaces the root logger's handlers with a single
:class:`logging.StreamHandler` that renders one JSON object per line to stdout.
The formatter emits correlation metadata (service, environment, trace/span ids),
merges the allowlisted ``record.telemetry`` fields produced by
:func:`app.telemetry.log_event`, and records exceptions by type name only.

Free-form messages are sanitized (bearer tokens, ``sk-`` API keys, e-mail
addresses, and long digit runs such as phone numbers are replaced) and truncated
so unbounded or sensitive text cannot reach the log stream. Exception text is
never emitted: only the type name, and only when it is an allowlisted built-in
type, otherwise the literal ``"unexpected"``.

Loguru (a Pipecat dependency that installs its own stderr sink at import) is
bridged into the same stream once per process: :func:`configure_logging` removes
Loguru's sinks and installs a single :class:`LoguruBridge` callable sink that
re-enters stdlib logging under the originating module name, so Loguru records
are rendered as JSON with the trace context active when they were logged.
"""

from __future__ import annotations

import builtins
import json
import logging
import re
import sys
import threading
from datetime import UTC, datetime
from typing import Any

from app.telemetry import allowed_attributes

try:  # pragma: no cover - import guard for SDK-less deployments
    from opentelemetry import trace
except ImportError:  # pragma: no cover - keep logging usable without the SDK
    trace = None  # type: ignore[assignment]

try:  # pragma: no cover - import guard for deployments without Loguru
    from loguru import logger as _loguru_logger
except ImportError:  # pragma: no cover - Loguru absent, stdlib logging still works
    _loguru_logger = None  # type: ignore[assignment]

#: Maximum length of any free-form string written to the log stream.
MAX_MESSAGE_LENGTH = 512

#: Replacement written in place of a redacted secret.
REDACTION = "[redacted]"

#: Trace/span placeholders used when there is no active span.
_ZERO_TRACE_ID = "0" * 32
_ZERO_SPAN_ID = "0" * 16

_BEARER_RE = re.compile(r"Bearer\s+\S+", re.IGNORECASE)
_API_KEY_RE = re.compile(r"sk-[A-Za-z0-9_-]+")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PHONE_RE = re.compile(r"\+?\d{10,}")

#: Built-in exception type names that are safe to emit verbatim. Anything else
#: (custom exception classes that may embed tenant or payload details) collapses
#: to ``"unexpected"``.
_ALLOWED_EXCEPTION_TYPES: frozenset[str] = frozenset(
    name
    for name in dir(builtins)
    if isinstance(getattr(builtins, name), type)
    and issubclass(getattr(builtins, name), BaseException)
)

_configure_lock = threading.Lock()
_configured = False
_loguru_lock = threading.Lock()
_loguru_configured = False


def sanitize_message(text: str) -> str:
    """Redact secrets from ``text`` and truncate it to :data:`MAX_MESSAGE_LENGTH`.

    Redaction runs before truncation so a secret straddling the length boundary
    is replaced whole rather than being written in part.
    """
    sanitized = str(text)
    sanitized = _BEARER_RE.sub(REDACTION, sanitized)
    sanitized = _API_KEY_RE.sub(REDACTION, sanitized)
    sanitized = _EMAIL_RE.sub(REDACTION, sanitized)
    sanitized = _PHONE_RE.sub(REDACTION, sanitized)
    if len(sanitized) > MAX_MESSAGE_LENGTH:
        sanitized = sanitized[:MAX_MESSAGE_LENGTH]
    return sanitized


def _resolve_level(level: str | int) -> int:
    """Return the numeric logging level for ``level``, defaulting to ``INFO``."""
    if isinstance(level, int):
        return level
    resolved = logging.getLevelName(str(level).upper())
    return resolved if isinstance(resolved, int) else logging.INFO


def _current_span_context() -> Any | None:
    """Return the active span context, or ``None`` when there is no active span."""
    if trace is None:  # pragma: no cover - SDK absent
        return None
    try:
        span = trace.get_current_span()
    except Exception:  # noqa: BLE001 - correlation must never break logging
        return None
    if span is None:
        return None
    return span.get_span_context()


def _current_trace_id() -> str:
    """Return the 32-hex-character trace id, or zeros when no span is active."""
    context = _current_span_context()
    trace_id = getattr(context, "trace_id", 0) if context is not None else 0
    if not trace_id:
        return _ZERO_TRACE_ID
    return format(trace_id, "032x")


def _current_span_id() -> str:
    """Return the 16-hex-character span id, or zeros when no span is active."""
    context = _current_span_context()
    span_id = getattr(context, "span_id", 0) if context is not None else 0
    if not span_id:
        return _ZERO_SPAN_ID
    return format(span_id, "016x")


def _exception_type(exc_info: Any) -> str | None:
    """Return the allowlisted exception type name, or ``"unexpected"``.

    Returns ``None`` when there is no exception. Only the type name is ever
    returned; the exception message and traceback are deliberately discarded.
    """
    if not exc_info:
        return None
    exception = exc_info[1] if len(exc_info) > 1 else None
    name = type(exception).__name__ if exception is not None else None
    if name in _ALLOWED_EXCEPTION_TYPES:
        return name
    return "unexpected"


class JsonFormatter(logging.Formatter):
    """Render a :class:`logging.LogRecord` as a single-line JSON object.

    The ``service``, ``service_version``, and ``environment`` fields are captured
    at construction time from the values passed to :func:`configure_logging`.
    Trace and span ids are read from the trace context active when the record is
    formatted and default to zero-filled placeholders when no span is active.
    """

    def __init__(self, *, service_name: str, environment: str, version: str) -> None:
        super().__init__()
        self._service_name = service_name
        self._environment = environment
        self._version = version

    def format(self, record: logging.LogRecord) -> str:
        message = sanitize_message(record.getMessage())
        payload: dict[str, Any] = {
            # ``event`` is the canonical field name for every record. ``message``
            # is added only for free-form records; a structured event (one that
            # carries ``record.telemetry``) keeps ``event`` alone so the two
            # schemas stay distinct.
            "event": message,
            "severity": record.levelname,
            "ts": _format_timestamp(record),
            "service": self._service_name,
            "service_version": self._version,
            "environment": self._environment,
            "trace_id": _current_trace_id(),
            "span_id": _current_span_id(),
        }
        self._merge_telemetry(payload, record)
        if getattr(record, "telemetry", None) is None:
            # Free-form/bridged records (stdlib and Loguru alike) carry no
            # ``telemetry`` extra, so they also expose the human-readable field.
            payload["message"] = message
        exception_type = _exception_type(getattr(record, "exc_info", None))
        if exception_type is not None:
            payload["exception"] = {"type": exception_type}
        # ``ensure_ascii`` stays on so a non-UTF-8 stdout can never raise while
        # writing a record; non-ASCII is escaped as \\uXXXX, which is still valid
        # JSON and decodes back to the original text.
        return json.dumps(payload, default=str)

    @staticmethod
    def _merge_telemetry(payload: dict[str, Any], record: logging.LogRecord) -> None:
        """Merge the allowlisted ``record.telemetry`` fields into ``payload``.

        Fields are re-filtered against the telemetry allowlist so a record that
        attaches ``extra`` directly cannot smuggle a forbidden key. ``suppressed``
        is a counting field owned by the rate limiter rather than a free-form
        telemetry attribute, so it is copied only when it is a positive integer.
        """
        telemetry_fields = getattr(record, "telemetry", None)
        if not isinstance(telemetry_fields, dict):
            return
        payload.update(allowed_attributes(**telemetry_fields))
        suppressed = telemetry_fields.get("suppressed")
        if isinstance(suppressed, int) and not isinstance(suppressed, bool) and suppressed > 0:
            payload["suppressed"] = suppressed


def _format_timestamp(record: logging.LogRecord) -> str:
    """Return the record creation time as an ISO-8601 UTC timestamp."""
    created = getattr(record, "created", None)
    moment = datetime.fromtimestamp(created or 0, tz=UTC)
    return moment.isoformat().replace("+00:00", "Z")


#: Loguru level names mapped onto their stdlib numeric equivalents. Loguru's
#: ``SUCCESS`` and ``TRACE`` have no stdlib counterpart and collapse to
#: ``INFO`` and ``DEBUG`` respectively.
_LOGURU_LEVELS: dict[str, int] = {
    "TRACE": logging.DEBUG,
    "DEBUG": logging.DEBUG,
    "INFO": logging.INFO,
    "SUCCESS": logging.INFO,
    "WARNING": logging.WARNING,
    "ERROR": logging.ERROR,
    "CRITICAL": logging.CRITICAL,
}

#: Logger name used when a Loguru record carries no originating module name.
_LOGGER_FALLBACK_NAME = "loguru"


class LoguruBridge:
    """Callable Loguru sink that re-enters stdlib :mod:`logging`.

    Loguru does not accept a :class:`logging.Handler`, so the bridge is a plain
    callable: Loguru invokes it with a message object whose ``record`` carries the
    originating module name, level, message text, and exception. The bridge
    rebuilds an equivalent :class:`logging.LogRecord` and hands it to
    ``logging.getLogger(record["name"]).handle``, which propagates to the root
    JSON handler. Because the record is formatted while the original call is still
    on the stack, the formatter reads the trace context that was active when
    Loguru logged, so ``trace_id``/``span_id`` survive the bridge.
    """

    def __call__(self, message: Any) -> None:
        record = message.record
        name = record["name"] or _LOGGER_FALLBACK_NAME
        level_no = _LOGURU_LEVELS.get(str(record["level"].name).upper(), logging.INFO)
        logging.getLogger(name).handle(
            logging.LogRecord(
                name=name,
                level=level_no,
                pathname=record["file"].path,
                lineno=record["line"],
                msg=record["message"],
                args=None,
                exc_info=record["exception"],
            )
        )


def _install_loguru_bridge(level: str | int) -> None:
    """Install the single Loguru bridge sink once per process.

    The first call removes Loguru's default stderr sink and adds exactly one
    :class:`LoguruBridge`; later calls are no-ops, so repeated
    :func:`configure_logging` invocations leave a single sink in place. A missing
    Loguru dependency is ignored: stdlib logging is unaffected.
    """
    global _loguru_configured
    if _loguru_logger is None:  # pragma: no cover - Loguru absent
        return
    if _loguru_configured:
        return
    with _loguru_lock:
        if _loguru_configured:
            return
        _loguru_logger.remove()
        _loguru_logger.add(LoguruBridge(), level=_resolve_level(level))
        _loguru_configured = True


def configure_logging(
    *,
    service_name: str,
    level: str | int,
    environment: str,
    version: str,
    stream: Any = None,
) -> None:
    """Install a single JSON handler on the root logger.

    The call is idempotent: every invocation removes the handlers currently on
    the root logger and installs exactly one :class:`JsonFormatter` handler, then
    sets the root level to ``level``. Loguru is bridged into the same stream once
    per process (its stderr sink is replaced by a single :class:`LoguruBridge`).
    ``stream`` is a test seam and defaults to ``sys.stdout``.
    """
    global _configured
    handler = logging.StreamHandler(stream if stream is not None else sys.stdout)
    handler.setFormatter(
        JsonFormatter(service_name=service_name, environment=environment, version=version)
    )
    root = logging.getLogger()
    with _configure_lock:
        for existing in list(root.handlers):
            root.removeHandler(existing)
            _close_quietly(existing)
        root.addHandler(handler)
        root.setLevel(_resolve_level(level))
        _reenable_application_loggers()
        _configured = True
    _install_loguru_bridge(level)


def is_configured() -> bool:
    """Return whether :func:`configure_logging` has run in this process."""
    return _configured


def _reenable_application_loggers() -> None:
    """Re-enable the root and ``oneone`` logger tree.

    Some libraries (notably Alembic's ``fileConfig`` with its default
    ``disable_existing_loggers=True``) set ``disabled = True`` on loggers that
    already exist. A disabled logger drops every record before it reaches the
    root handler, so a later ``configure_logging`` would appear to work while
    capturing nothing. Re-enable the application's own loggers as a cheap,
    idempotent safety net.

    ``logging.root.manager.loggerDict`` holds either :class:`logging.Logger`
    instances or :class:`logging.PlaceHolder` markers, so placeholders are
    skipped.
    """
    logging.getLogger().disabled = False
    for name, logger in list(logging.root.manager.loggerDict.items()):
        if not isinstance(logger, logging.Logger):
            continue
        if name == "oneone" or name.startswith("oneone."):
            logger.disabled = False


def _close_quietly(handler: logging.Handler) -> None:
    """Close a handler, ignoring failures raised while it is torn down."""
    try:
        handler.close()
    except Exception:  # noqa: BLE001 - teardown failures are not actionable
        return None
