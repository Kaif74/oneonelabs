"""Installation identity and monotonic local clock observation.

The installation row is global to the customer database. It is created lazily
and race-safely: concurrent first requests may all attempt the insert, but only
one wins and every caller re-reads the winner. An existing identity is never
overwritten. Rotation is an explicit owner action that retires the old id.
"""

from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session

from app.models import AppLicenseIdentity

INSTALLATION_ROW_KEY = "installation"
INSTALLATION_PREFIX = "inst_"


def as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def new_installation_id() -> str:
    return f"{INSTALLATION_PREFIX}{secrets.token_hex(16)}"


def get_installation(session: Session) -> AppLicenseIdentity | None:
    return session.get(AppLicenseIdentity, INSTALLATION_ROW_KEY)


def get_or_create_installation(session: Session) -> AppLicenseIdentity:
    """Return the singleton identity, creating it once under concurrency.

    ``session.commit`` is deliberate: a failed concurrent insert must be rolled
    back before another reader can see the winner. No existing row is updated.
    """

    identity = get_installation(session)
    if identity is not None:
        return identity

    now = datetime.now(UTC)
    identity = AppLicenseIdentity(
        id=INSTALLATION_ROW_KEY,
        installation_id=new_installation_id(),
        created_at=now,
        updated_at=now,
    )
    session.add(identity)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        existing = get_installation(session)
        if existing is None:
            raise
        return existing
    session.refresh(identity)
    return identity


def observe_clock(
    identity: AppLicenseIdentity,
    now: datetime,
    *,
    tolerance_seconds: int,
) -> bool:
    """Advance ``last_observed_at`` monotonically and audit backward moves.

    Returns ``True`` when the clock moved backwards by more than the tolerance.
    The persisted observation never moves backwards; a recovered clock becomes
    valid again as soon as it catches up to that high-water mark. ``updated_at``
    is only touched when state changes.
    """

    current = as_utc(now)
    last = as_utc(identity.last_observed_at)
    tolerance = timedelta(seconds=max(0, int(tolerance_seconds)))
    anomaly = last is not None and current < last - tolerance

    if anomaly:
        identity.clock_anomaly_at = current
    if last is None or current > last:
        identity.last_observed_at = current
        identity.updated_at = current
    elif anomaly:
        identity.updated_at = current
    return anomaly


def rotate_installation(
    identity: AppLicenseIdentity,
    now: datetime,
) -> AppLicenseIdentity:
    """Retire the current installation id while keeping audit fields."""

    current = as_utc(now)
    previous = identity.installation_id
    identity.previous_installation_id = previous
    identity.installation_id = new_installation_id()
    identity.current_entitlement_id = None
    identity.rotated_at = current
    identity.updated_at = current
    return identity
