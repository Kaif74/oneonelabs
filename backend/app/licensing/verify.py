"""Pure local evaluation of a stored license entitlement.

``evaluate_entitlement`` performs no filesystem, database, or network I/O. It
uses the shared contract verifier for structure and signature checks, then
applies installation binding, clock, time-validity, and release policy.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.licensing.contract import (
    EntitlementError,
    VerifiedEntitlement,
    verify_entitlement,
)

STATUS_MISSING = "missing"
STATUS_DEVELOPMENT = "development"
STATUS_INVALID = "invalid"
STATUS_CLOCK_ANOMALY = "clock_anomaly"
STATUS_NOT_YET_VALID = "not_yet_valid"
STATUS_EXPIRED = "expired"
STATUS_ACTIVE = "active"

MODE_LICENSED = "licensed"
MODE_DEVELOPMENT = "development"

_REASON_MESSAGES = {
    "bad_signature": (
        "The installed entitlement signature is invalid. Activate or renew the pass again."
    ),
    "unknown_key": (
        "The installed entitlement was signed by a key this installation does not trust. "
        "Install the current license public key and retry."
    ),
    "unsupported_version": (
        "The installed entitlement uses an unsupported format version. "
        "Upgrade the application or obtain a new pass."
    ),
    "unsupported_format": (
        "The installed entitlement uses an unsupported format. Obtain a new pass."
    ),
    "unsupported_algorithm": (
        "The installed entitlement uses an unsupported signature algorithm. "
        "Obtain a new pass."
    ),
    "unsupported_key": (
        "The configured license public key is invalid. Install the published public key."
    ),
    "malformed": (
        "The installed entitlement is malformed. Activate or renew the pass again."
    ),
    "verification_unconfigured": (
        "License public keys are not configured, so the installed entitlement cannot be "
        "verified. Configure ONEONE_LICENSE_PUBLIC_KEYS or ONEONE_LICENSE_PUBLIC_KEYS_FILE."
    ),
    "installation_mismatch": (
        "The installed entitlement belongs to a different installation identity. "
        "Rotate the identity only when recovering a lost database, then activate a "
        "replacement pass."
    ),
}


@dataclass(frozen=True)
class LicenseDecision:
    """A stable, secret-free description of local license state."""

    status: str
    reason: str
    message: str
    valid: bool
    installation_match: bool
    clock_anomaly: bool
    release_eligible: bool
    entitlement_id: str | None
    pass_id: str | None
    days: int | None
    release: str | None
    issued_at: datetime | None
    activated_at: datetime | None
    expires_at: datetime | None
    last_observed_at: datetime | None
    tolerance_seconds: int
    mode: str

    @property
    def licensed(self) -> bool:
        return self.valid

    def to_dict(self) -> dict[str, object]:
        return {
            "status": self.status,
            "reason": self.reason,
            "message": self.message,
            "valid": self.valid,
            "installation_match": self.installation_match,
            "clock_anomaly": self.clock_anomaly,
            "release_eligible": self.release_eligible,
            "entitlement_id": self.entitlement_id,
            "pass_id": self.pass_id,
            "days": self.days,
            "release": self.release,
            "issued_at": self.issued_at,
            "activated_at": self.activated_at,
            "expires_at": self.expires_at,
            "last_observed_at": self.last_observed_at,
            "tolerance_seconds": self.tolerance_seconds,
            "mode": self.mode,
        }


def decision_allows_admission(decision: LicenseDecision) -> bool:
    """Return whether local license state admits new AI work.

    The explicit development fallback is admitted (it is refused in production
    by configuration validation). Otherwise both a time-valid entitlement and
    release eligibility are required, so an expired, malformed,
    wrong-installation, release-ineligible, or clock-anomalous decision never
    admits new sessions or dials.
    """

    if decision.mode == MODE_DEVELOPMENT:
        return True
    return bool(decision.valid and decision.release_eligible)


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _base_decision(
    *,
    status: str,
    reason: str,
    message: str,
    last_observed_at: datetime | None,
    tolerance_seconds: int,
    mode: str,
    valid: bool = False,
    installation_match: bool = False,
    clock_anomaly: bool = False,
    release_eligible: bool = False,
    verified: VerifiedEntitlement | None = None,
    release: str | None = None,
) -> LicenseDecision:
    return LicenseDecision(
        status=status,
        reason=reason,
        message=message,
        valid=valid,
        installation_match=installation_match,
        clock_anomaly=clock_anomaly,
        release_eligible=release_eligible,
        entitlement_id=verified.entitlement_id if verified else None,
        pass_id=verified.pass_id if verified else None,
        days=verified.days if verified else None,
        release=verified.release if verified is not None else release,
        issued_at=verified.issued_at if verified else None,
        activated_at=verified.not_before if verified else None,
        expires_at=verified.expires_at if verified else None,
        last_observed_at=last_observed_at,
        tolerance_seconds=tolerance_seconds,
        mode=mode,
    )


def evaluate_entitlement(
    signed_entitlement: str | None,
    *,
    installation_id: str,
    public_keys: Mapping[str, str | Ed25519PublicKey],
    now: datetime,
    last_observed_at: datetime | None,
    required_release: str,
    clock_tolerance_seconds: int = 300,
    dev_mode: bool = False,
) -> LicenseDecision:
    """Evaluate a signed entitlement without performing I/O.

    Precedence follows the design contract: development fallback, missing
    artifact, signature/structure verification, installation binding, backward
    clock, time validity, then release eligibility. Release eligibility is
    reported independently of time validity.
    """

    now = _as_utc(now) or datetime.now(UTC)
    last_observed = _as_utc(last_observed_at)
    tolerance = max(0, int(clock_tolerance_seconds))

    if not signed_entitlement:
        if dev_mode:
            return _base_decision(
                status=STATUS_DEVELOPMENT,
                reason="development_mode",
                message=(
                    "Development licensing mode is enabled; licensing is not enforced. "
                    "Never enable ONEONE_LICENSE_DEV_MODE in production."
                ),
                last_observed_at=last_observed,
                tolerance_seconds=tolerance,
                mode=MODE_DEVELOPMENT,
                valid=True,
            )
        return _base_decision(
            status=STATUS_MISSING,
            reason="missing",
            message=(
                "No license pass is installed. Activate a pass with an owner account to "
                "start using OneOne."
            ),
            last_observed_at=last_observed,
            tolerance_seconds=tolerance,
            mode=MODE_LICENSED,
        )

    if not public_keys:
        return _invalid(
            "verification_unconfigured",
            last_observed=last_observed,
            tolerance=tolerance,
        )

    try:
        verified = verify_entitlement(signed_entitlement, public_keys)
    except EntitlementError as exc:
        return _invalid(exc.reason, last_observed=last_observed, tolerance=tolerance)
    except (TypeError, ValueError, OverflowError, OSError):
        return _invalid("unsupported_key", last_observed=last_observed, tolerance=tolerance)

    release_eligible = verified.release == required_release or verified.release == "*"
    installation_match = verified.installation_id == installation_id

    if not installation_match:
        return _base_decision(
            status=STATUS_INVALID,
            reason="installation_mismatch",
            message=_REASON_MESSAGES["installation_mismatch"],
            last_observed_at=last_observed,
            tolerance_seconds=tolerance,
            mode=MODE_LICENSED,
            installation_match=False,
            release_eligible=release_eligible,
            verified=verified,
        )

    tolerance_delta = timedelta(seconds=tolerance)
    if last_observed is not None and now < last_observed - tolerance_delta:
        return _base_decision(
            status=STATUS_CLOCK_ANOMALY,
            reason="clock_anomaly",
            message=(
                "The system clock moved backwards beyond the allowed tolerance. "
                "Correct the clock; license validity cannot be established until then."
            ),
            last_observed_at=last_observed,
            tolerance_seconds=tolerance,
            mode=MODE_LICENSED,
            installation_match=True,
            clock_anomaly=True,
            release_eligible=release_eligible,
            verified=verified,
        )

    if now < verified.not_before - tolerance_delta:
        return _base_decision(
            status=STATUS_NOT_YET_VALID,
            reason="not_yet_valid",
            message=(
                "The license pass is not active yet. Check the system clock and retry at "
                f"{verified.not_before.isoformat()}."
            ),
            last_observed_at=last_observed,
            tolerance_seconds=tolerance,
            mode=MODE_LICENSED,
            installation_match=True,
            release_eligible=release_eligible,
            verified=verified,
        )

    if now >= verified.expires_at:
        return _base_decision(
            status=STATUS_EXPIRED,
            reason="expired",
            message=(
                f"The license pass expired at {verified.expires_at.isoformat()}. "
                "Renew it to continue."
            ),
            last_observed_at=last_observed,
            tolerance_seconds=tolerance,
            mode=MODE_LICENSED,
            installation_match=True,
            release_eligible=release_eligible,
            verified=verified,
        )

    return _base_decision(
        status=STATUS_ACTIVE,
        reason="active",
        message="License is active.",
        last_observed_at=last_observed,
        tolerance_seconds=tolerance,
        mode=MODE_LICENSED,
        valid=True,
        installation_match=True,
        release_eligible=release_eligible,
        verified=verified,
    )


def _invalid(
    reason: str,
    *,
    last_observed: datetime | None,
    tolerance: int,
) -> LicenseDecision:
    message = _REASON_MESSAGES.get(reason, "The installed entitlement could not be verified.")
    return _base_decision(
        status=STATUS_INVALID,
        reason=reason,
        message=message,
        last_observed_at=last_observed,
        tolerance_seconds=tolerance,
        mode=MODE_LICENSED,
    )
