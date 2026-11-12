"""Admin and CLI serializers.

Every serializer deliberately omits activation tokens and token hashes.  The
signed entitlement is omitted from summaries; the activation/renewal response
is the only response that carries it.
"""

from __future__ import annotations

from license_service.models import (
    LicenseEntitlement,
    LicenseInstallation,
    LicensePass,
)
from license_service.timeutil import format_iso


def pass_to_dict(pass_row: LicensePass) -> dict[str, object]:
    return {
        "pass_id": pass_row.id,
        "days": pass_row.days,
        "release": pass_row.release,
        "note": pass_row.note,
        "status": pass_row.status,
        "issued_by": pass_row.issued_by,
        "issued_at": format_iso(pass_row.issued_at),
        "activated_at": format_iso(pass_row.activated_at),
        "expires_at": format_iso(pass_row.expires_at),
        "installation_id": pass_row.installation_id,
        "entitlement_id": pass_row.entitlement_id,
        "revoked_at": format_iso(pass_row.revoked_at),
        "revoked_reason": pass_row.revoked_reason,
    }


def entitlement_summary(entitlement: LicenseEntitlement | None) -> dict[str, object] | None:
    if entitlement is None:
        return None
    return {
        "entitlement_id": entitlement.id,
        "pass_id": entitlement.pass_id,
        "installation_id": entitlement.installation_id,
        "previous_entitlement_id": entitlement.previous_entitlement_id,
        "kid": entitlement.kid,
        "days": entitlement.days,
        "release": entitlement.release,
        "issued_at": format_iso(entitlement.issued_at),
        "activated_at": format_iso(entitlement.not_before),
        "expires_at": format_iso(entitlement.expires_at),
        "created_at": format_iso(entitlement.created_at),
    }


def installation_to_dict(
    installation: LicenseInstallation,
    entitlement: LicenseEntitlement | None = None,
) -> dict[str, object]:
    return {
        "installation_id": installation.installation_id,
        "current_entitlement_id": installation.current_entitlement_id,
        "current_expires_at": format_iso(installation.current_expires_at),
        "created_at": format_iso(installation.created_at),
        "updated_at": format_iso(installation.updated_at),
        "last_seen_at": format_iso(installation.last_seen_at),
        "current_entitlement": entitlement_summary(entitlement),
    }


__all__ = [
    "entitlement_summary",
    "installation_to_dict",
    "pass_to_dict",
]
