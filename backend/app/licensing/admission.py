"""Admission gate for new AI work, built on the local entitlement evaluator.

Every *new* AI session and outbound dial is admitted through this module. The
continuation of an already-admitted session (a later turn, a browser reconnect,
a worker replacement) deliberately never calls it, so expiry stops new work
without terminating active calls. The evaluator performs no network I/O, so a
licensing-service outage cannot, by itself, admit or block new work; the last
locally verified entitlement decides.

The module is intentionally small and free of request/response concerns so the
same decision is reused by the authenticated runtime, the public web channel,
scripted evaluations, inbound carrier routing, individual dialing, campaign
dispatch, and operator diagnostics.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlmodel import Session

from app.core.config import Settings
from app.licensing.service import evaluate_local_license
from app.licensing.verify import (
    LicenseDecision,
    decision_allows_admission,
)

#: Stable machine-readable code prefix for admission failures.
ADMISSION_CODE = "license_required"

_REASON_CODES = {
    "missing": "license_missing",
    "expired": "license_expired",
    "clock_anomaly": "license_clock_anomaly",
    "not_yet_valid": "license_not_yet_valid",
    "installation_mismatch": "license_installation_mismatch",
    "verification_unconfigured": "license_unverifiable",
    "unknown_key": "license_unverifiable",
    "bad_signature": "license_invalid",
    "malformed": "license_invalid",
    "unsupported_version": "license_invalid",
    "unsupported_format": "license_invalid",
    "unsupported_algorithm": "license_invalid",
    "unsupported_key": "license_invalid",
}

_ACTIVATE_HINT = "Activate or renew a pass, then retry."


class LicenseAdmissionError(Exception):
    """A new AI session or outbound dial is not licensed.

    This is deliberately not a ``RuntimeSessionError``: request handlers map it
    to a stable ``403`` with a machine-readable code instead of a generic
    session conflict, and background callers are not tempted to swallow it as a
    retryable session error.
    """

    status_code = 403

    def __init__(
        self,
        *,
        code: str,
        detail: str,
        reason: str,
        status: str,
        mode: str,
        retryable: bool = False,
    ) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail
        self.reason = reason
        self.status = status
        self.mode = mode
        self.retryable = retryable


@dataclass(frozen=True)
class AdmissionDecision:
    """A secret-free snapshot of admission state for status reporting."""

    allowed: bool
    status: str
    reason: str
    message: str
    mode: str
    release_eligible: bool
    installation_match: bool
    clock_anomaly: bool
    entitlement_id: str | None
    expires_at: datetime | None

    def to_dict(self) -> dict[str, object]:
        return {
            "allowed": self.allowed,
            "status": self.status,
            "reason": self.reason,
            "message": self.message,
            "mode": self.mode,
            "release_eligible": self.release_eligible,
            "installation_match": self.installation_match,
            "clock_anomaly": self.clock_anomaly,
            "expires_at": self.expires_at,
        }


def admission_decision(decision: LicenseDecision) -> AdmissionDecision:
    return AdmissionDecision(
        allowed=decision_allows_admission(decision),
        status=decision.status,
        reason=decision.reason,
        message=decision.message,
        mode=decision.mode,
        release_eligible=decision.release_eligible,
        installation_match=decision.installation_match,
        clock_anomaly=decision.clock_anomaly,
        entitlement_id=decision.entitlement_id,
        expires_at=decision.expires_at,
    )


def evaluate_admission(
    session: Session,
    settings: Settings | None = None,
    *,
    now: datetime | None = None,
) -> LicenseDecision:
    """Evaluate local admission state without side effects."""

    return evaluate_local_license(session, settings, now=now)


def admission_code(decision: LicenseDecision) -> str:
    if decision.valid and not decision.release_eligible:
        return "license_release_ineligible"
    return _REASON_CODES.get(decision.reason or "", ADMISSION_CODE)


def admission_error(decision: LicenseDecision, *, action: str) -> LicenseAdmissionError:
    """Build a stable, actionable error for a denied admission decision."""

    if decision.valid and not decision.release_eligible:
        detail = (
            f"{action} is not available for the running release. The installed pass "
            "does not include this release; obtain a pass for the current release."
        )
    else:
        detail = f"{action} requires an active OneOne license. {decision.message}".strip()
        if _ACTIVATE_HINT not in detail:
            detail = f"{detail} {_ACTIVATE_HINT}"
    return LicenseAdmissionError(
        code=admission_code(decision),
        detail=detail,
        reason=decision.reason,
        status=decision.status,
        mode=decision.mode,
        retryable=decision.status in {"missing", "not_yet_valid", "expired"},
    )


def require_admission(
    session: Session,
    *,
    action: str,
    settings: Settings | None = None,
    now: datetime | None = None,
) -> LicenseDecision:
    """Return the admission decision or raise ``LicenseAdmissionError``."""

    decision = evaluate_admission(session, settings, now=now)
    if not decision_allows_admission(decision):
        raise admission_error(decision, action=action)
    return decision


def record_admission(
    target: Any,
    decision: LicenseDecision,
    *,
    now: datetime | None = None,
) -> None:
    """Persist the entitlement identity/time under which work was admitted.

    ``target`` is a ``RuntimeSession`` or ``Call``. The fields let an operator
    and the application distinguish work that was admitted while licensed from
    work created after expiry, without ever storing the signed entitlement.
    """

    checked_at = now or datetime.now(UTC)
    target.admission_entitlement_id = decision.entitlement_id
    target.admission_expires_at = decision.expires_at
    target.admission_checked_at = checked_at


__all__ = [
    "ADMISSION_CODE",
    "AdmissionDecision",
    "LicenseAdmissionError",
    "admission_code",
    "admission_decision",
    "admission_error",
    "evaluate_admission",
    "record_admission",
    "require_admission",
]
