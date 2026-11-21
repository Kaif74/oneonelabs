"""Shared outbound call setup for individual and campaign dialing.

Both entry points must persist the call and exactly one admitted runtime
conversation, reserve voice capacity, and only then issue the carrier request.
Keeping that sequence in one module prevents campaign dispatch from growing a
second, subtly different call lifecycle.

The capacity reservation is taken *before* the call row is created. A dial that
cannot reserve capacity therefore never leaves a carrier-call record behind, and
a crash between reservation and commit can only leak a reservation, which expires
on its own.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from uuid import uuid4

from sqlmodel import Session

from app.call_control import (
    _start_call_session,
    mark_pending_outbound_call,
    resolve_outbound_credentials,
)
from app.carrier import CarrierUnavailableError, DialResult, TwilioCredentials
from app.compliance import DncViolationError, ensure_not_dnc
from app.core.config import get_settings
from app.licensing.admission import LicenseAdmissionError, require_admission
from app.models import Agent, Call, PhoneNumber, RuntimeSession, utcnow
from app.voice_registry import (
    VoiceAdmissionError,
    VoiceRegistryUnavailable,
    release_voice_reservation,
    reservation_reason,
    reserve_voice_capacity,
)


class OutboundSetupError(Exception):
    """A dial could not be prepared; no carrier request was issued."""

    def __init__(
        self,
        detail: str,
        *,
        code: str = "outbound_unavailable",
        status_code: int = 409,
        retryable: bool = False,
        reason: str = "",
        original: Exception | None = None,
    ) -> None:
        super().__init__(detail)
        self.detail = detail
        self.code = code
        self.status_code = status_code
        self.retryable = retryable
        self.reason = reason or code
        # Preserve the domain exception so HTTP entry points can re-raise it and
        # keep their established response contract.
        self.original = original


@dataclass
class PreparedOutboundCall:
    call: Call
    number: PhoneNumber
    credentials: TwilioCredentials | None
    runtime: RuntimeSession | None
    reservation_id: str
    prepared_at: datetime


def prepare_outbound_call(
    session: Session,
    *,
    number: PhoneNumber,
    to_number: str,
    agent_id: str | None,
    summary: str,
    campaign_id: str | None = None,
    campaign_attempt_id: int | None = None,
    action: str = "Place an outbound call",
    call_id: str | None = None,
    now: datetime | None = None,
) -> PreparedOutboundCall:
    """Reserve capacity, persist identity, then return a dialable call.

    No carrier request is issued here. The caller owns the returned object and
    must either dial it or discard it. The call row is committed before this
    function returns so an early carrier callback can be reconciled by call id.
    """

    prepared_at = now or utcnow()
    try:
        ensure_not_dnc(session, to_number)
    except DncViolationError as exc:
        raise OutboundSetupError(str(exc), code="dnc", reason="dnc") from exc

    credentials: TwilioCredentials | None = None
    if number.provider == "Twilio":
        try:
            credentials = resolve_outbound_credentials(session, number)
        except CarrierUnavailableError as exc:
            raise OutboundSetupError(
                str(exc), code="carrier_unavailable", reason="carrier_unavailable"
            ) from exc

    try:
        admission = require_admission(session, action=action)
    except LicenseAdmissionError as exc:
        raise OutboundSetupError(
            exc.detail,
            code=exc.code,
            status_code=403,
            retryable=exc.retryable,
            reason="license",
            original=exc,
        ) from exc
    call_identifier = call_id or f"call_{uuid4().hex}"

    runtime: RuntimeSession | None = None
    if agent_id and number.provider == "Twilio":
        agent = session.get(Agent, agent_id)
        if agent is None:
            raise OutboundSetupError(
                "The selected agent is unavailable", code="agent_unavailable"
            )
        try:
            runtime = _start_call_session(
                session, agent, from_number=to_number, commit=False
            )
        except Exception as exc:  # noqa: BLE001 - no media session, no dial
            session.rollback()
            raise OutboundSetupError(
                "The selected agent cannot start an outbound call right now",
                code="session_unavailable",
            ) from exc

    reservation_id = runtime.id if runtime is not None else call_identifier
    settings = get_settings()
    try:
        reserve_voice_capacity(
            reservation_id,
            number.workspace_id,
            workspace_limit=settings.voice_workspace_max_sessions,
            installation_limit=settings.voice_installation_max_sessions,
            lease_seconds=settings.voice_reservation_ttl_seconds,
        )
    except (VoiceAdmissionError, VoiceRegistryUnavailable) as exc:
        reason = getattr(exc, "reason", "registry_unavailable")
        if runtime is not None and runtime.status != "ended":
            from app.runtime import end_session

            end_session(session, runtime, outcome="Outbound capacity unavailable")
        else:
            session.rollback()
        raise OutboundSetupError(
            reservation_reason(reason),
            code=f"capacity_{reason}",
            retryable=isinstance(exc, VoiceAdmissionError),
            reason=reason,
        ) from exc

    try:
        call = mark_pending_outbound_call(
            session,
            number,
            to_number=to_number,
            agent_id=agent_id,
            summary=summary,
            account_sid=credentials.account_sid if credentials is not None else "",
            admission_entitlement_id=admission.entitlement_id,
            admission_expires_at=admission.expires_at,
            admission_checked_at=prepared_at,
            campaign_id=campaign_id,
            campaign_attempt_id=campaign_attempt_id,
            call_id=call_identifier,
        )
        call.voice_reservation_id = reservation_id
        if runtime is not None:
            call.runtime_session_id = runtime.id
            call.conversation_id = runtime.conversation_id
        session.add(call)
        session.commit()
        session.refresh(call)
    except Exception:
        session.rollback()
        persisted_runtime = (
            session.get(RuntimeSession, runtime.id) if runtime is not None else None
        )
        if persisted_runtime is not None and persisted_runtime.status != "ended":
            from app.runtime import end_session

            end_session(session, persisted_runtime, outcome="Outbound call unavailable")
        release_prepared_reservation_id(reservation_id, number.workspace_id)
        raise

    # Recording policy is additive and best effort. A policy failure must never
    # prevent an already-persisted outbound call from being dialed.
    try:
        from app.recordings import create_policy

        create_policy(session, call, number)
        session.commit()
    except Exception:  # noqa: BLE001 - recording never blocks dialing
        session.rollback()

    return PreparedOutboundCall(
        call=call,
        number=number,
        credentials=credentials,
        runtime=runtime,
        reservation_id=reservation_id,
        prepared_at=prepared_at,
    )


def dial_prepared_call(
    prepared: PreparedOutboundCall,
    *,
    dialer: Callable[..., DialResult] | None = None,
) -> DialResult:
    """Issue the carrier request for an already-persisted call.

    ``dialer`` exists so an HTTP entry point can keep its existing patch seam
    for deterministic tests without forking the call setup sequence.
    """

    if dialer is None:
        from app.carrier import place_outbound_call

        dialer = place_outbound_call

    return dialer(
        prepared.number,
        prepared.call.to_number,
        agent_id=prepared.call.agent_id,
        credentials=prepared.credentials,
        call_id=prepared.call.id,
    )


def release_prepared_reservation_id(reservation_id: str, workspace_id: str) -> None:
    try:
        release_voice_reservation(reservation_id, workspace_id)
    except VoiceRegistryUnavailable:
        # Capacity expires on its own; never fail call bookkeeping because the
        # registry is briefly unavailable.
        pass


def release_prepared_reservation(
    prepared: PreparedOutboundCall, *, workspace_id: str
) -> None:
    release_prepared_reservation_id(prepared.reservation_id, workspace_id)


def discard_prepared_call(
    session: Session,
    prepared: PreparedOutboundCall,
    *,
    outcome: str,
    delete_call: bool = False,
) -> None:
    """End the admitted session and release capacity for a failed dial."""

    from app.runtime import end_session

    if prepared.runtime is not None and prepared.runtime.status != "ended":
        end_session(session, prepared.runtime, outcome=outcome)
    if delete_call:
        session.delete(prepared.call)
    session.flush()
    release_prepared_reservation(prepared, workspace_id=prepared.call.workspace_id)
