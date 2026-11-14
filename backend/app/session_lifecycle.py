"""Absolute runtime-session lifetime bounds shared by every continuation path.

Admission is evaluated once, when a session is created. A session admitted while
licensed may keep running after the entitlement expires, but only for its
supported absolute lifetime; the deadline is persisted at creation and retained
across reconnects and worker replacement. ``process_message`` (used by HTTP,
public, evaluation, audio and worker turn paths), ticket issuance and socket
admission all consult this module, so no continuation path can outlive it.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.core.config import Settings, get_settings
from app.models import RuntimeSession


def as_utc(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def session_deadline(
    runtime: RuntimeSession, settings: Settings | None = None
) -> datetime:
    """Return the absolute deadline for a session.

    ``session_deadline_at`` is persisted at admission. Legacy sessions created
    before the column existed derive the same bound from ``created_at`` plus the
    configured maximum, so they cannot be continued indefinitely either.
    """

    if runtime.session_deadline_at is not None:
        return as_utc(runtime.session_deadline_at)
    current = settings or get_settings()
    return as_utc(runtime.created_at) + timedelta(
        seconds=current.runtime_session_max_seconds
    )


def session_deadline_expired(
    runtime: RuntimeSession,
    settings: Settings | None = None,
    *,
    now: datetime | None = None,
) -> bool:
    reference = as_utc(now) if now is not None else datetime.now(UTC)
    return reference >= session_deadline(runtime, settings)


__all__ = ["as_utc", "session_deadline", "session_deadline_expired"]
