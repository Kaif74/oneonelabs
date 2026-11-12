"""UTC time and identity helpers shared by the licensing service."""

from __future__ import annotations

import re
from datetime import UTC, datetime

INSTALLATION_ID_PATTERN = re.compile(r"^inst_[A-Za-z0-9_-]{1,59}$")
REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{8,128}$")
MAX_INSTALLATION_ID_LENGTH = 64


def utc_now() -> datetime:
    """Return the current time as a timezone-aware UTC datetime."""
    return datetime.now(tz=UTC)


def ensure_utc(value: datetime | None) -> datetime | None:
    """Normalize a database value to an aware UTC datetime.

    SQLite returns naive datetimes even for ``DateTime(timezone=True)``;
    PostgreSQL returns aware values.  All database timestamps in this service
    are UTC by contract.
    """
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def to_epoch_seconds(value: datetime) -> int:
    normalized = ensure_utc(value)
    if normalized is None:  # pragma: no cover - defensive
        raise ValueError("A timestamp is required")
    return int(normalized.timestamp())


def from_epoch_seconds(value: int) -> datetime:
    return datetime.fromtimestamp(value, tz=UTC)


def format_iso(value: datetime | None) -> str | None:
    """Serialize as ISO-8601 UTC with a trailing ``Z``."""
    normalized = ensure_utc(value)
    if normalized is None:
        return None
    return normalized.isoformat().replace("+00:00", "Z")
