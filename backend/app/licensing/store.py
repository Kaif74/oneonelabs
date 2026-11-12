"""Persistence for verified entitlements.

Only the signed artifact and parsed claims are stored. Activation tokens, token
hashes, and service responses are never written to the customer database.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session

from app.licensing.contract import VerifiedEntitlement
from app.models import AppLicenseIdentity, LicenseEntitlement


def get_entitlement(
    session: Session, entitlement_id: str
) -> LicenseEntitlement | None:
    return session.get(LicenseEntitlement, entitlement_id)


def get_current_entitlement(
    session: Session,
    identity: AppLicenseIdentity | None = None,
) -> LicenseEntitlement | None:
    """Return the entitlement currently bound to the installation, if any."""

    current = identity or session.get(AppLicenseIdentity, "installation")
    if current is None or not current.current_entitlement_id:
        return None
    return session.get(LicenseEntitlement, current.current_entitlement_id)


def persist_entitlement(
    session: Session,
    verified: VerifiedEntitlement,
    identity: AppLicenseIdentity,
    *,
    received_at: datetime | None = None,
) -> LicenseEntitlement:
    """Store a locally verified entitlement and point the identity at it.

    The caller must verify the signature and installation binding first. The
    write is atomic: a failed insert or commit is rolled back, leaving the
    previous entitlement and current pointer unchanged. Replayed results reuse
    the original row instead of overwriting its signed artifact.
    """

    if verified.installation_id != identity.installation_id:
        raise ValueError("Entitlement installation does not match the local identity")

    received = received_at or datetime.now(UTC)
    row = session.get(LicenseEntitlement, verified.entitlement_id)
    try:
        if row is None:
            row = LicenseEntitlement(
                id=verified.entitlement_id,
                installation_id=verified.installation_id,
                pass_id=verified.pass_id,
                key_id=verified.key_id,
                days=verified.days,
                release=verified.release,
                signed_entitlement=verified.raw,
                issued_at=verified.issued_at,
                not_before=verified.not_before,
                expires_at=verified.expires_at,
                received_at=received,
                renewed_from=verified.renewed_from,
            )
            session.add(row)
            session.flush()
        identity.current_entitlement_id = row.id
        identity.updated_at = received
        session.commit()
    except IntegrityError:
        session.rollback()
        row = session.get(LicenseEntitlement, verified.entitlement_id)
        if row is None:
            raise
        identity = session.get(AppLicenseIdentity, identity.id)
        if identity is None:
            raise
        identity.current_entitlement_id = row.id
        identity.updated_at = received
        session.commit()
    except Exception:
        session.rollback()
        raise
    session.refresh(row)
    return row
