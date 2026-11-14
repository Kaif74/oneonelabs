"""License orchestration for the customer application.

Local status is evaluated entirely from the stored entitlement and configured
public keys, so it keeps working while the licensing service is unreachable.
Activation and renewal call the remote service and persist nothing until the
returned artifact has been signature-verified and installation-matched locally.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import uuid4

from sqlmodel import Session

from app.core.config import Settings, get_settings
from app.licensing import client
from app.licensing.contract import EntitlementError, VerifiedEntitlement, verify_entitlement
from app.licensing.installation import (
    as_utc,
    get_installation,
    get_or_create_installation,
    new_installation_id,
    observe_clock,
)
from app.licensing.installation import (
    rotate_installation as rotate_identity,
)
from app.licensing.keys import PublicKeyError, load_public_keys
from app.licensing.store import get_current_entitlement, persist_entitlement
from app.licensing.verify import (
    LicenseDecision,
    decision_allows_admission,
    evaluate_entitlement,
)
from app.models import AppLicenseIdentity, LicenseEntitlement

logger = logging.getLogger("oneone.licensing.service")

CODE_VERIFICATION_FAILED = "verification_failed"


@dataclass(frozen=True)
class LicenseStatus:
    """Metadata returned by customer license endpoints."""

    decision: LicenseDecision
    installation_id: str
    service_configured: bool
    required_release: str
    checked_at: datetime

    def to_dict(self) -> dict[str, object]:
        decision = self.decision
        payload = decision.to_dict()
        expires_at = decision.expires_at
        seconds_remaining = None
        if expires_at is not None:
            seconds_remaining = max(
                0, int((expires_at - self.checked_at).total_seconds())
            )
        payload.update(
            {
                "licensed": decision.valid,
                "admission_allowed": decision_allows_admission(decision),
                "admission_reason": decision.reason,
                "admission_message": decision.message,
                "installation_id": self.installation_id,
                "required_release": self.required_release,
                "seconds_remaining": seconds_remaining,
                "clock": {
                    "anomaly": decision.clock_anomaly,
                    "last_observed_at": decision.last_observed_at,
                    "tolerance_seconds": decision.tolerance_seconds,
                },
                "service_configured": self.service_configured,
                "checked_at": self.checked_at,
            }
        )
        return payload


def _settings_or_default(settings: Settings | None) -> Settings:
    return settings or get_settings()


def _now_or_default(now: datetime | None) -> datetime:
    return as_utc(now) or datetime.now(UTC)


def _service_configured(settings: Settings) -> bool:
    return bool((settings.license_service_url or "").strip())


def _keys_for_status(settings: Settings) -> dict[str, str]:
    try:
        return load_public_keys(settings)
    except PublicKeyError:
        return {}


def _evaluate(
    current: LicenseEntitlement | None,
    *,
    installation_id: str,
    settings: Settings,
    now: datetime,
    last_observed_at: datetime | None,
) -> LicenseDecision:
    return evaluate_entitlement(
        current.signed_entitlement if current is not None else None,
        installation_id=installation_id,
        public_keys=_keys_for_status(settings),
        now=now,
        last_observed_at=last_observed_at,
        required_release=settings.license_required_release,
        clock_tolerance_seconds=settings.license_clock_tolerance_seconds,
        dev_mode=settings.license_dev_mode,
    )


def _status(
    decision: LicenseDecision,
    *,
    installation_id: str,
    settings: Settings,
    now: datetime,
) -> LicenseStatus:
    return LicenseStatus(
        decision=decision,
        installation_id=installation_id,
        service_configured=_service_configured(settings),
        required_release=settings.license_required_release,
        checked_at=now,
    )


def get_license_status(
    session: Session,
    settings: Settings | None = None,
    *,
    now: datetime | None = None,
) -> LicenseStatus:
    """Return local status and persist the monotonic clock observation."""

    current_settings = _settings_or_default(settings)
    checked_at = _now_or_default(now)
    identity = get_or_create_installation(session)
    # Advance the high-water mark first so the decision reports the observation
    # it was made against. A backward move never lowers the stored value, so the
    # evaluator still sees the anomaly.
    observe_clock(
        identity,
        checked_at,
        tolerance_seconds=current_settings.license_clock_tolerance_seconds,
    )
    current = get_current_entitlement(session, identity)
    decision = _evaluate(
        current,
        installation_id=identity.installation_id,
        settings=current_settings,
        now=checked_at,
        last_observed_at=as_utc(identity.last_observed_at),
    )
    session.commit()
    return _status(
        decision,
        installation_id=identity.installation_id,
        settings=current_settings,
        now=checked_at,
    )


def evaluate_local_license(
    session: Session,
    settings: Settings | None = None,
    *,
    now: datetime | None = None,
) -> LicenseDecision:
    """Evaluate local license state without side effects.

    This is the shared admission hook for the future enforcement slice. Preview
    and inbound session creation plus outbound campaign dispatch must require
    ``decision.valid and decision.release_eligible``. Active calls may finish,
    login/data/export/settings stay available, and campaigns require an explicit
    resume after renewal. This function performs no identity creation, no
    last-observed write, and no remote call; enforcement is intentionally not
    wired in this slice.
    """

    current_settings = _settings_or_default(settings)
    checked_at = _now_or_default(now)
    identity = get_installation(session)
    current = get_current_entitlement(session, identity) if identity is not None else None
    return _evaluate(
        current,
        installation_id=identity.installation_id if identity is not None else "",
        settings=current_settings,
        now=checked_at,
        last_observed_at=as_utc(identity.last_observed_at) if identity is not None else None,
    )


def _verification_failure(reason: str) -> client.LicenseServiceError:
    if reason == "unknown_key":
        message = (
            "The licensing service signed the entitlement with a key this installation "
            "does not trust. No license state was changed. Install the published public "
            "key and retry."
        )
    elif reason == "verification_unconfigured":
        message = (
            "License public keys are not configured, so the service response cannot be "
            "verified. No license state was changed. Configure ONEONE_LICENSE_PUBLIC_KEYS "
            "or ONEONE_LICENSE_PUBLIC_KEYS_FILE."
        )
    else:
        message = (
            "The licensing service response failed local verification. No license state "
            "was changed. Check the configured public keys and try again."
        )
    return client.LicenseServiceError(
        CODE_VERIFICATION_FAILED,
        message,
        status_code=503,
    )


def _verify_remote_entitlement(
    remote: client.RemoteEntitlement,
    identity: AppLicenseIdentity,
    settings: Settings,
) -> VerifiedEntitlement:
    try:
        keys = load_public_keys(settings)
    except PublicKeyError:
        raise _verification_failure("verification_unconfigured") from None
    if not keys:
        raise _verification_failure("verification_unconfigured")
    try:
        verified = verify_entitlement(remote.signed_entitlement, keys)
    except EntitlementError as exc:
        raise _verification_failure(exc.reason) from None
    except (TypeError, ValueError, OverflowError, OSError):
        raise _verification_failure("unsupported_key") from None
    if verified.installation_id != identity.installation_id:
        raise _verification_failure("installation_mismatch")
    if remote.entitlement_id != verified.entitlement_id:
        raise _verification_failure("malformed")
    return verified


def activate_license(
    session: Session,
    token: str,
    settings: Settings | None = None,
    *,
    now: datetime | None = None,
    request_id: str | None = None,
) -> LicenseStatus:
    """Activate a pass remotely, verify locally, then persist atomically."""

    current_settings = _settings_or_default(settings)
    checked_at = _now_or_default(now)
    identity = get_or_create_installation(session)
    remote = client.activate(
        current_settings.license_service_url,
        token=token,
        installation_id=identity.installation_id,
        request_id=request_id or uuid4().hex,
        timeout_seconds=current_settings.license_http_timeout_seconds,
    )
    verified = _verify_remote_entitlement(remote, identity, current_settings)
    persist_entitlement(session, verified, identity, received_at=checked_at)
    return get_license_status(session, current_settings, now=checked_at)


def renew_license(
    session: Session,
    token: str,
    settings: Settings | None = None,
    *,
    now: datetime | None = None,
    request_id: str | None = None,
) -> LicenseStatus:
    """Renew a pass remotely, verify locally, then persist atomically."""

    current_settings = _settings_or_default(settings)
    checked_at = _now_or_default(now)
    identity = get_or_create_installation(session)
    remote = client.renew(
        current_settings.license_service_url,
        token=token,
        installation_id=identity.installation_id,
        request_id=request_id or uuid4().hex,
        timeout_seconds=current_settings.license_http_timeout_seconds,
    )
    verified = _verify_remote_entitlement(remote, identity, current_settings)
    persist_entitlement(session, verified, identity, received_at=checked_at)
    return get_license_status(session, current_settings, now=checked_at)


def rotate_local_installation(
    session: Session,
    settings: Settings | None = None,
    *,
    now: datetime | None = None,
) -> LicenseStatus:
    """Replace the installation identity, clearing the current entitlement."""

    current_settings = _settings_or_default(settings)
    checked_at = _now_or_default(now)
    identity = get_or_create_installation(session)
    rotate_identity(identity, checked_at)
    session.commit()
    logger.info(
        "License installation identity rotated previous=%s current=%s",
        identity.previous_installation_id,
        identity.installation_id,
    )
    return get_license_status(session, current_settings, now=checked_at)


__all__ = [
    "LicenseStatus",
    "activate_license",
    "evaluate_local_license",
    "get_license_status",
    "new_installation_id",
    "renew_license",
    "rotate_local_installation",
]
