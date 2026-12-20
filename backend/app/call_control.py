"""Twilio call lifecycle: ownership resolution, deduplication, and transitions.

Carrier callbacks are unauthenticated until their Twilio signature is checked.
This module deliberately separates read-only account/number resolution from the
single transaction that persists a normalized carrier event and the call change.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from datetime import datetime
from email.utils import parsedate_to_datetime
from urllib.parse import urlencode
from uuid import uuid4
from xml.sax.saxutils import escape, quoteattr

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.carrier import (
    CarrierAuthenticationError,
    CarrierUnavailableError,
    CarrierVerificationError,
    DialResult,
    TwilioCredentials,
    canonical_twilio_number,
    installation_twilio_credentials,
)
from app.compliance import normalize_phone
from app.core.config import get_settings
from app.core.db import TenantSession, begin_sqlite_write
from app.licensing.admission import evaluate_admission
from app.licensing.verify import LicenseDecision, decision_allows_admission
from app.models import (
    Agent,
    Call,
    CarrierConnection,
    CarrierEvent,
    CarrierNumber,
    PhoneNumber,
    RuntimeSession,
    utcnow,
)
from app.publication import AgentPublication, AgentRelease
from app.security import decrypt_secret

logger = logging.getLogger("oneone.call_control")

ACTIVE_CALL_STATUS = "in_progress"
ACCOUNT_REJECTED = "account_rejected"
ACCOUNT_REJECTION_CONFLICT = "reject_conflict"
TERMINAL_CALL_STATUSES = frozenset({"completed", "missed", "failed", "voicemail"})

# Permitted target states from each existing application status. Terminal states
# are absorbing. A late active callback is recorded but cannot reopen the call.
CALL_TRANSITIONS: dict[str, frozenset[str]] = {
    ACTIVE_CALL_STATUS: frozenset(
        {ACTIVE_CALL_STATUS, "completed", "missed", "failed", "voicemail"}
    ),
    "completed": frozenset({"completed"}),
    "missed": frozenset({"missed"}),
    "failed": frozenset({"failed"}),
    "voicemail": frozenset({"voicemail"}),
}

TWILIO_STATUS_MAP: dict[str, tuple[str, str]] = {
    "queued": (ACTIVE_CALL_STATUS, "Dialing"),
    "initiated": (ACTIVE_CALL_STATUS, "Dialing"),
    "ringing": (ACTIVE_CALL_STATUS, "Ringing"),
    "in-progress": (ACTIVE_CALL_STATUS, "Connected"),
    "completed": ("completed", "Completed"),
    "busy": ("missed", "Busy"),
    "no-answer": ("missed", "No answer"),
    "canceled": ("missed", "Canceled"),
    "failed": ("failed", "Failed"),
}

_ACTIVE_OUTCOME_RANK = {"Dialing": 0, "Ringing": 1, "Connected": 2}
_TWILIO_EVENT_FIELDS = (
    "CallSid",
    "AccountSid",
    "ParentCallSid",
    "From",
    "To",
    "CallStatus",
    "Direction",
    "CallDuration",
    "Timestamp",
    "SequenceNumber",
    "CallerName",
    "ErrorCode",
    "ErrorMessage",
)


@dataclass(frozen=True)
class ResolvedCarrierAccount:
    credentials: TwilioCredentials
    connection: CarrierConnection | None


@dataclass(frozen=True)
class VerifiedInboundNumber:
    connection: CarrierConnection
    registration: CarrierNumber
    workspace_id: str


@dataclass(frozen=True)
class InboundCallResult:
    call: Call
    created: bool
    twiml: str
    routing_reason: str


@dataclass(frozen=True)
class StatusResult:
    outcome: str
    call_id: str | None = None
    status: str | None = None


def is_terminal(status: str) -> bool:
    return status in TERMINAL_CALL_STATUSES


def normalize_twilio_params(params: dict[str, str]) -> dict[str, str]:
    """Keep a bounded, secret-free projection of a Twilio callback body."""

    normalized: dict[str, str] = {}
    for key in _TWILIO_EVENT_FIELDS:
        if key not in params:
            continue
        value = str(params[key])
        limit = 500 if key == "ErrorMessage" else 200
        normalized[key] = value[:limit]
    return normalized


def _event_digest(payload: object) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def inbound_event_key(account_sid: str, call_sid: str) -> str:
    return _event_digest(
        {
            "account_sid": account_sid.lower(),
            "call_sid": call_sid,
            "event_type": "inbound",
        }
    )


def status_event_key(account_sid: str, normalized: dict[str, str]) -> str:
    return _event_digest(
        {
            "account_sid": account_sid.lower(),
            "event_type": "status",
            "params": normalized,
        }
    )


def _parse_occurred_at(normalized: dict[str, str]) -> datetime | None:
    raw = normalized.get("Timestamp", "").strip()
    if not raw:
        return None
    try:
        parsed = parsedate_to_datetime(raw)
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed


def _installation_account_matches(account_sid: str) -> bool:
    settings = get_settings()
    return bool(
        settings.allow_installation_twilio
        and settings.twilio_configured
        and settings.twilio_account_sid.strip().lower() == account_sid.strip().lower()
    )


def resolve_carrier_account(
    session: Session, account_sid: str
) -> ResolvedCarrierAccount | None:
    """Resolve a Twilio AccountSid to workspace-owned or legacy credentials.

    Workspace ownership always wins. The unique account constraint prevents two
    workspace records for the same account, so selection cannot be ambiguous.
    """

    account_sid = account_sid.strip()
    if not account_sid:
        return None
    connection = session.exec(
        select(CarrierConnection).where(
            CarrierConnection.provider == "Twilio",
            func.lower(CarrierConnection.account_ref) == account_sid.lower(),
        )
    ).first()
    if connection is not None:
        if connection.status == "revoked" or not connection.credentials_encrypted:
            raise CarrierAuthenticationError("Twilio credentials for this account are revoked")
        try:
            token = decrypt_secret(connection.credentials_encrypted)
        except RuntimeError as exc:
            raise CarrierAuthenticationError(
                "Twilio credentials for this account are unavailable"
            ) from exc
        return ResolvedCarrierAccount(
            credentials=TwilioCredentials(
                account_sid=connection.account_ref,
                auth_token=token,
                source="workspace",
                connection_id=connection.id,
                workspace_id=connection.workspace_id,
            ),
            connection=connection,
        )
    if _installation_account_matches(account_sid):
        credentials = installation_twilio_credentials()
        if credentials is not None:
            return ResolvedCarrierAccount(credentials=credentials, connection=None)
    return None


def resolve_verified_inbound_number(
    session: Session, account_sid: str, to_number: str
) -> VerifiedInboundNumber | None:
    normalized = normalize_phone(to_number)
    if not normalized:
        return None
    rows = session.exec(
        select(CarrierNumber).where(
            CarrierNumber.provider == "Twilio",
            CarrierNumber.normalized_number == normalized,
            CarrierNumber.status == "verified",
        )
    ).all()
    matching = [
        row for row in rows if row.account_sid.strip().lower() == account_sid.strip().lower()
    ]
    if not matching:
        return None
    if len(matching) > 1:
        raise CarrierVerificationError("Inbound number ownership is ambiguous")
    registration = matching[0]
    connection = session.get(CarrierConnection, registration.carrier_connection_id)
    if connection is None:
        raise CarrierVerificationError("Inbound number connection is unavailable")
    if connection.status == "revoked" or not connection.credentials_encrypted:
        raise CarrierAuthenticationError("Twilio number credentials are revoked")
    if connection.account_ref.strip().lower() != account_sid.strip().lower():
        raise CarrierVerificationError("Inbound number account does not match")
    return VerifiedInboundNumber(
        connection=connection,
        registration=registration,
        workspace_id=connection.workspace_id,
    )


def resolve_outbound_credentials(
    session: Session, number: PhoneNumber
) -> TwilioCredentials | None:
    """Resolve the credentials that own an outbound number.

    A verified workspace registration fails closed. Installation-level
    credentials are used only through the explicit legacy flag and only when the
    number's displayed account SID does not conflict.
    """

    if number.provider != "Twilio":
        return None
    registration = session.exec(
        select(CarrierNumber).where(
            CarrierNumber.phone_number_id == number.id,
            CarrierNumber.provider == "Twilio",
            CarrierNumber.status == "verified",
        )
    ).first()
    if registration is not None:
        connection = session.get(CarrierConnection, registration.carrier_connection_id)
        if (
            connection is None
            or connection.status == "revoked"
            or not connection.credentials_encrypted
        ):
            raise CarrierUnavailableError(
                "The Twilio connection for this number is revoked or unavailable"
            )
        try:
            token = decrypt_secret(connection.credentials_encrypted)
        except RuntimeError as exc:
            raise CarrierUnavailableError(
                "The Twilio connection for this number cannot be decrypted"
            ) from exc
        return TwilioCredentials(
            account_sid=connection.account_ref,
            auth_token=token,
            source="workspace",
            connection_id=connection.id,
            workspace_id=connection.workspace_id,
        )
    legacy = installation_twilio_credentials()
    if legacy is None:
        raise CarrierUnavailableError(
            "Twilio is not verified for this workspace. Connect a workspace Twilio "
            "account and verify the number before dialing."
        )
    configured_account = str(number.carrier_config.get("account_sid", "")).strip()
    if (
        configured_account
        and configured_account.lower() != legacy.account_sid.lower()
    ):
        raise CarrierUnavailableError(
            "This number is registered to a different Twilio account"
        )
    return legacy


def evaluate_inbound_routing(
    session: Session, number: PhoneNumber
) -> tuple[str | None, LicenseDecision]:
    """Return the inbound routing failure (or ``None``) and the admission decision.

    The license decision is evaluated once and returned even when an earlier
    routing check fails, so the caller can persist admission evidence on the
    created call.
    """

    decision = evaluate_admission(session)
    if number.status != "active":
        return "Phone number is not active", decision
    if not number.agent_id:
        return "No agent is assigned", decision
    agent = session.get(Agent, number.agent_id)
    if agent is None:
        return "Assigned agent is unavailable", decision
    if agent.status == "paused":
        return "Assigned agent is paused", decision
    if not decision_allows_admission(decision):
        # An expired or unavailable installation license routes inbound calls to
        # the configured spoken message or human destination instead of starting
        # a new AI session.
        return "OneOne access is not active", decision
    pointer = session.get(AgentPublication, agent.id)
    release = session.get(AgentRelease, pointer.release_id) if pointer else None
    if release is None or release.agent_id != agent.id:
        return "Assigned agent is not published", decision
    return None, decision


def _routing_failure(session: Session, number: PhoneNumber) -> str | None:
    return evaluate_inbound_routing(session, number)[0]


def _inbound_twiml(
    number: PhoneNumber,
    *,
    reason: str | None,
    call: Call | None = None,
    runtime: RuntimeSession | None = None,
    policy=None,
) -> str:
    settings = get_settings()
    config = number.carrier_config if isinstance(number.carrier_config, dict) else {}
    if reason is None:
        enabled = bool(getattr(policy, "enabled", False)) if policy is not None else False
        mode = str(getattr(policy, "mode", "")) if policy is not None else ""
        status = str(getattr(policy, "status", "")) if policy is not None else ""
        if (
            call is not None
            and enabled
            and mode in {"disclosure", "explicit"}
            and status in {"awaiting_disclosure", "awaiting_consent"}
        ):
            # Explicit recording consent needs a DTMF gather before media. The
            # built-in voice endpoint owns that gate and the redirect back.
            query = urlencode({"call_id": call.id})
            return (
                "<Response><Redirect method=\"POST\">"
                f"/api/v1/telephony/twilio/voice?{query}"
                "</Redirect></Response>"
            )
        if call is not None and runtime is not None and runtime.status == "active":
            prefix = ""
            try:
                from app.carrier_media import media_twiml_for_session

                return media_twiml_for_session(
                    settings, call=call, runtime=runtime, prefix=prefix
                )
            except Exception as exc:  # noqa: BLE001 - fall back to routing below
                logger.info("Carrier media unavailable for inbound call: %s", type(exc).__name__)
        voice_url = settings.telephony_voice_url.strip()
        if voice_url:
            separator = "&" if "?" in voice_url else "?"
            return (
                "<Response><Redirect method=\"POST\">"
                f"{escape(voice_url + separator + urlencode({'phone_number_id': number.id}))}"
                "</Redirect></Response>"
            )
        reason = "Voice media endpoint is not configured"
    human = canonical_twilio_number(str(config.get("human_destination", "")))
    if human:
        caller_id = canonical_twilio_number(number.number)
        caller_attr = f" callerId={quoteattr(caller_id)}" if caller_id else ""
        return f"<Response><Dial{caller_attr}>{human}</Dial></Response>"
    message = str(
        config.get("unavailable_message")
        or settings.telephony_unavailable_message
        or "This number is not available right now."
    ).strip()[:500]
    return f"<Response><Say voice=\"alice\">{escape(message)}</Say><Hangup/></Response>"


def _start_call_session(
    session: Session, agent: Agent, *, from_number: str, commit: bool = True
) -> RuntimeSession:
    """Create the single admitted runtime conversation for an inbound call."""

    from app.runtime import start_session
    from app.schemas import RuntimeSessionCreate

    runtime, _conversation = start_session(
        session,
        agent,
        RuntimeSessionCreate(
            agent_id=agent.id,
            channel="Phone",
            user_name=from_number.strip() or "Caller",
            preview=False,
        ),
        commit=commit,
    )
    return runtime


def _create_call_row(
    number: PhoneNumber,
    *,
    account_sid: str,
    call_sid: str,
    from_number: str,
    to_number: str,
    agent_id: str | None,
    status: str,
    outcome: str,
    summary: str,
    now: datetime,
    admission_entitlement_id: str | None = None,
    admission_expires_at: datetime | None = None,
    admission_checked_at: datetime | None = None,
    runtime_session_id: str | None = None,
    conversation_id: str | None = None,
) -> Call:
    return Call(
        id=f"call_{uuid4().hex}",
        phone_number_id=number.id,
        agent_id=agent_id,
        direction="inbound",
        from_number=from_number[:40] or "Unknown",
        to_number=to_number[:40] or number.number,
        status=status,
        outcome=outcome[:40],
        sentiment="neutral",
        duration_sec=0,
        cost=0,
        summary=summary,
        recording_url="",
        conversation_id=conversation_id,
        runtime_session_id=runtime_session_id,
        provider_call_id=call_sid,
        carrier_account_sid=account_sid,
        carrier_request_state="none",
        carrier_requested_at=None,
        admission_entitlement_id=admission_entitlement_id,
        admission_expires_at=admission_expires_at,
        admission_checked_at=admission_checked_at,
        last_carrier_event_at=now,
        started_at=now,
        ended_at=now if is_terminal(status) else None,
    )


def create_inbound_call(
    engine,
    *,
    account_sid: str,
    credentials: TwilioCredentials,
    registration: VerifiedInboundNumber,
    params: dict[str, str],
) -> InboundCallResult:
    """Create exactly one call for one signed inbound carrier delivery."""

    call_sid = params.get("CallSid", "").strip()
    if not call_sid:
        raise CarrierVerificationError("Carrier inbound request is missing CallSid")
    normalized = normalize_twilio_params(params)
    event_key = inbound_event_key(account_sid, call_sid)
    received_at = utcnow()

    def existing(session: Session) -> InboundCallResult | None:
        event = session.exec(
            select(CarrierEvent).where(CarrierEvent.event_key == event_key)
        ).first()
        if event is None or not event.call_id:
            return None
        call = session.get(Call, event.call_id)
        if call is None:
            return None
        number = session.get(PhoneNumber, call.phone_number_id)
        if number is None:
            return None
        runtime = (
            session.get(RuntimeSession, call.runtime_session_id)
            if call.runtime_session_id
            else None
        )
        policy = None
        start_refs: list[tuple[str, str]] = []
        try:
            from app.recordings import (
                enqueue_capture_start,
                get_or_create_policy,
            )

            policy = get_or_create_policy(session, call, number)
            if policy is not None and policy.enabled:
                if policy.status == "ready":
                    start_job = enqueue_capture_start(session, policy, call, now=received_at)
                    if start_job is not None:
                        start_refs.append((start_job.id, start_job.workspace_id))
            session.commit()
        except Exception as exc:  # noqa: BLE001 - recording never breaks routing
            session.rollback()
            logger.info(
                "Inbound recording policy unavailable call=%s error=%s",
                call.id,
                type(exc).__name__,
            )
        session.refresh(call)
        reason = _routing_failure(session, number)
        result = InboundCallResult(
            call=call,
            created=False,
            twiml=_inbound_twiml(
                number, reason=reason, call=call, runtime=runtime, policy=policy
            ),
            routing_reason=reason or "Agent",
        )
        if start_refs:
            from app.recordings import publish_job_refs

            publish_job_refs(start_refs)
        return result

    start_refs: list[tuple[str, str]] = []
    try:
        with TenantSession(engine, workspace_id=registration.workspace_id) as session:
            duplicate = existing(session)
            if duplicate is not None:
                return duplicate
            number = session.get(PhoneNumber, registration.registration.phone_number_id)
            if number is None or number.workspace_id != registration.workspace_id:
                raise CarrierVerificationError("Inbound number is not in this workspace")
            if number.provider != "Twilio":
                raise CarrierVerificationError("Inbound number is not a Twilio number")
            if normalize_phone(number.number) != registration.registration.normalized_number:
                raise CarrierVerificationError(
                    "Inbound number does not match its verified registration"
                )
            reason, decision = evaluate_inbound_routing(session, number)
            agent = session.get(Agent, number.agent_id) if number.agent_id else None
            available = reason is None and agent is not None
            runtime: RuntimeSession | None = None
            if available:
                try:
                    runtime = _start_call_session(
                        session, agent, from_number=params.get("From", ""), commit=False
                    )
                except Exception as exc:  # noqa: BLE001 - route to fallback instead
                    session.rollback()
                    logger.info(
                        "Inbound call media session unavailable: %s", type(exc).__name__
                    )
                    runtime = None
                    available = False
                    reason = "Voice media is unavailable"
            if available:
                call_status = ACTIVE_CALL_STATUS
                outcome = "Ringing"
                summary = f"Inbound call routed to {agent.name}."
            else:
                call_status = "missed"
                outcome = reason or "Routing unavailable"
                summary = f"Inbound call not routed: {outcome}."
            call = _create_call_row(
                number,
                account_sid=account_sid,
                call_sid=call_sid,
                from_number=params.get("From", ""),
                to_number=params.get("To", ""),
                agent_id=number.agent_id,
                status=call_status,
                outcome=outcome,
                summary=summary,
                now=received_at,
                admission_entitlement_id=decision.entitlement_id,
                admission_expires_at=decision.expires_at,
                admission_checked_at=received_at,
                runtime_session_id=runtime.id if runtime is not None else None,
                conversation_id=runtime.conversation_id if runtime is not None else None,
            )
            event = CarrierEvent(
                id=f"ce_{uuid4().hex}",
                workspace_id=registration.workspace_id,
                carrier_connection_id=registration.connection.id,
                provider="Twilio",
                account_sid=account_sid,
                event_type="inbound",
                event_key=event_key,
                call_sid=call_sid,
                call_id=call.id,
                call_status=params.get("CallStatus", "")[:32],
                normalized={
                    **normalized,
                    "routing": "agent" if available else "fallback",
                    "routing_reason": reason or "",
                },
                occurred_at=_parse_occurred_at(normalized),
                received_at=received_at,
            )
            number.inbound += 1
            number.updated_at = received_at
            session.add(number)
            session.add(call)
            session.add(event)
            session.commit()
            session.refresh(call)
            policy = None
            start_refs: list[tuple[str, str]] = []
            try:
                from app.recordings import (
                    enqueue_capture_start,
                    get_or_create_policy,
                    )

                policy = get_or_create_policy(session, call, number)
                if policy is not None and policy.enabled:
                    if policy.status == "ready":
                        start_job = enqueue_capture_start(session, policy, call, now=received_at)
                        if start_job is not None:
                            start_refs.append((start_job.id, start_job.workspace_id))
                session.commit()
            except Exception as exc:  # noqa: BLE001 - recording never breaks routing
                session.rollback()
                logger.info(
                    "Inbound recording policy unavailable call=%s error=%s",
                    call.id,
                    type(exc).__name__,
                )
            session.refresh(call)
            result = InboundCallResult(
                call=call,
                created=True,
                twiml=_inbound_twiml(
                    number, reason=reason, call=call, runtime=runtime, policy=policy
                ),
                routing_reason=reason or "Agent",
            )
    except IntegrityError:
        with TenantSession(engine, workspace_id=registration.workspace_id) as session:
            duplicate = existing(session)
            if duplicate is not None:
                return duplicate
        raise
    if start_refs:
        from app.recordings import publish_job_refs

        publish_job_refs(start_refs)
    return result


def _active_outcome(call: Call, new_outcome: str) -> str:
    current = call.outcome if call.outcome in _ACTIVE_OUTCOME_RANK else ""
    if not current:
        return new_outcome
    if _ACTIVE_OUTCOME_RANK.get(new_outcome, -1) >= _ACTIVE_OUTCOME_RANK[current]:
        return new_outcome
    return current


def apply_carrier_status(
    call: Call, normalized: dict[str, str], *, received_at: datetime
) -> bool:
    """Apply one normalized status event to a call.

    Returns ``True`` when the event is an accepted transition for a call that is
    not already terminal. A callback for an already-terminal call, or a status
    that is not permitted from the current state, returns ``False``. Events are
    persisted by the caller regardless, including late terminal metadata that
    cannot change an already-terminal call.
    """

    carrier_status = normalized.get("CallStatus", "").lower()
    mapped = TWILIO_STATUS_MAP.get(carrier_status)
    if mapped is None:
        return False
    new_status, new_outcome = mapped
    call_sid = normalized.get("CallSid", "").strip()
    account_sid = normalized.get("AccountSid", "").strip()
    if call_sid and not call.provider_call_id:
        call.provider_call_id = call_sid
    if account_sid and not call.carrier_account_sid:
        call.carrier_account_sid = account_sid
    if call.carrier_request_state in {"pending", "ambiguous"}:
        # A signature-validated callback proves the carrier owns this call, so a
        # dial response that was lost can be reconciled from the callback alone.
        call.carrier_request_state = "accepted"
    call.last_carrier_event_at = received_at
    # Only this signature-validated callback path supplies these observations.
    # Twilio CallStatus=completed specifically means connected and ended; it
    # is distinct from the callback event named "completed" for any outcome.
    if (
        carrier_status in {"in-progress", "completed"}
        and call.carrier_answered_at is None
        and call.carrier_unanswered_at is None
        and (
            not is_terminal(call.status)
            or (carrier_status == "completed" and call.status == "completed")
        )
    ):
        call.carrier_answered_at = received_at
    if is_terminal(new_status) and call.transfer_state.get("status") == "pending":
        # Parent termination is not destination evidence. A delayed signed Dial
        # disposition can still resolve this attempt.
        call.transfer_state = {
            **call.transfer_state,
            "status": "unknown",
            "updated_at": received_at.isoformat(),
        }

    if call.status in TERMINAL_CALL_STATUSES:
        # Terminal state is absorbing. A later terminal event for the same
        # terminal class may fill missing metadata but never rewrites the
        # established outcome or reopens the call.
        if new_status == call.status and call.ended_at is None:
            call.ended_at = received_at
        duration = normalized.get("CallDuration", "")
        if new_status == call.status and call.duration_sec == 0 and duration.isdigit():
            value = int(duration)
            if 0 <= value <= 86400:
                call.duration_sec = value
        return False

    if new_status not in CALL_TRANSITIONS.get(call.status, frozenset()):
        return False
    if is_terminal(new_status):
        if (
            carrier_status in {"no-answer", "busy", "canceled"}
            and call.carrier_answered_at is None
            and call.carrier_unanswered_at is None
        ):
            call.carrier_unanswered_at = received_at
        call.status = new_status
        call.outcome = new_outcome[:40]
        if call.ended_at is None:
            call.ended_at = received_at
        duration = normalized.get("CallDuration", "")
        if duration.isdigit():
            value = int(duration)
            if 0 <= value <= 86400:
                call.duration_sec = value
        return True
    call.outcome = _active_outcome(call, new_outcome)[:40]
    return True

def _validate_callback_call(
    session: Session,
    call: Call,
    account: ResolvedCarrierAccount,
    params: dict[str, str],
) -> None:
    account_sid = params.get("AccountSid", "").strip()
    call_sid = params.get("CallSid", "").strip()
    if call.provider_call_id and call.provider_call_id != call_sid:
        raise CarrierAuthenticationError("Callback CallSid does not match the stored call")
    number = session.get(PhoneNumber, call.phone_number_id)
    if number is None or number.workspace_id != call.workspace_id:
        raise CarrierAuthenticationError("Callback phone number is not in this workspace")
    if number.provider != "Twilio":
        raise CarrierAuthenticationError("Callback phone number is not a Twilio number")
    if account.connection is not None:
        if call.workspace_id != account.connection.workspace_id:
            raise CarrierAuthenticationError("Callback call is not in this workspace")
        if call.carrier_account_sid and (
            call.carrier_account_sid.lower() != account_sid.lower()
        ):
            raise CarrierAuthenticationError("Callback account does not match the call")
        registration = session.exec(
            select(CarrierNumber).where(
                CarrierNumber.phone_number_id == number.id,
                CarrierNumber.provider == "Twilio",
                CarrierNumber.status.in_(("verified", "revoked")),
            )
        ).first()
        if registration is None or (
            registration.account_sid.lower() != account_sid.lower()
        ):
            raise CarrierAuthenticationError(
                "Callback number is not registered to this Twilio account"
            )
    else:
        configured_account = str(number.carrier_config.get("account_sid", "")).strip()
        if configured_account and configured_account.lower() != account_sid.lower():
            raise CarrierAuthenticationError("Callback number belongs to another account")
        if call.carrier_account_sid and (
            call.carrier_account_sid.lower() != account_sid.lower()
        ):
            raise CarrierAuthenticationError("Callback account does not match the call")


def record_status_callback(
    engine,
    *,
    account: ResolvedCarrierAccount,
    params: dict[str, str],
    call_id_hint: str | None = None,
) -> StatusResult:
    """Persist and apply one signed Twilio status callback atomically."""

    account_sid = params.get("AccountSid", "").strip()
    call_sid = params.get("CallSid", "").strip()
    if not call_sid:
        raise CarrierVerificationError("Carrier status callback is missing CallSid")
    normalized = normalize_twilio_params(params)
    received_at = utcnow()
    event_key = status_event_key(account_sid, normalized)
    with Session(engine) as session:
        # On SQLite a raw savepoint would otherwise commit the receipt before
        # the call and dispatch rows, even when accounting later rolls back.
        begin_sqlite_write(session)
        call = session.get(Call, call_id_hint) if call_id_hint else None
        if call is None:
            call = session.exec(
                select(Call).where(Call.provider_call_id == call_sid)
            ).first()
        if call is None:
            return StatusResult(outcome="unknown")
        _validate_callback_call(session, call, account, params)

        event = CarrierEvent(
            id=f"ce_{uuid4().hex}",
            workspace_id=call.workspace_id,
            carrier_connection_id=(
                account.connection.id if account.connection is not None else None
            ),
            provider="Twilio",
            account_sid=account_sid,
            event_type="status",
            event_key=event_key,
            call_sid=call_sid,
            call_id=call.id,
            call_status=params.get("CallStatus", "")[:32],
            normalized=normalized,
            occurred_at=_parse_occurred_at(normalized),
            received_at=received_at,
        )
        duplicate = False
        try:
            with session.begin_nested():
                session.add(event)
                session.flush()
        except IntegrityError:
            duplicate = True
            session.expunge(event) if event in session else None
        if duplicate:
            return StatusResult(outcome="duplicate", call_id=call.id, status=call.status)

        locked = session.exec(
            select(Call)
            .where(Call.id == call.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).one()
        # While waiting for the row lock another callback may have associated
        # a different carrier identity. Do not apply stale ownership evidence.
        _validate_callback_call(session, locked, account, params)
        changed = apply_carrier_status(locked, normalized, received_at=received_at)
        session.add(locked)
        campaign_outcome = ""
        campaign_workspace = locked.workspace_id
        if locked.campaign_attempt_id:
            from app.campaign_dispatch import sync_attempt_for_call

            campaign_outcome = sync_attempt_for_call(
                session, locked, received_at=received_at
            )
        elif is_terminal(locked.status) and locked.voice_reservation_id:
            # A non-campaign outbound call that ends before media connects must
            # release its reservation rather than hold capacity until the TTL.
            from app.outbound_calls import release_prepared_reservation_id

            release_prepared_reservation_id(
                locked.voice_reservation_id, locked.workspace_id
            )
        session.commit()
        if campaign_outcome.startswith("terminal:"):
            next_job_id = campaign_outcome.split(":", 1)[1]
            try:
                from app.campaign_queue import publish_job

                publish_job(next_job_id, campaign_workspace)
            except Exception:  # noqa: BLE001 - recovery republishes queued rows
                pass
        return StatusResult(
            outcome="applied" if changed else "ignored",
            call_id=locked.id,
            status=locked.status,
        )


def mark_pending_outbound_call(
    session: Session,
    number: PhoneNumber,
    *,
    to_number: str,
    agent_id: str | None,
    summary: str,
    account_sid: str = "",
    admission_entitlement_id: str | None = None,
    admission_expires_at: datetime | None = None,
    admission_checked_at: datetime | None = None,
    campaign_id: str | None = None,
    campaign_attempt_id: int | None = None,
    call_id: str | None = None,
) -> Call:
    now = utcnow()
    call = Call(
        id=call_id or f"call_{uuid4().hex}",
        phone_number_id=number.id,
        agent_id=agent_id,
        direction="outbound",
        from_number=number.number,
        to_number=to_number,
        status=ACTIVE_CALL_STATUS,
        outcome="Dialing",
        sentiment="neutral",
        duration_sec=0,
        cost=0,
        summary=summary,
        provider_call_id="",
        carrier_account_sid=account_sid,
        carrier_request_state="pending",
        campaign_id=campaign_id,
        campaign_attempt_id=campaign_attempt_id,
        carrier_requested_at=now,
        admission_entitlement_id=admission_entitlement_id,
        admission_expires_at=admission_expires_at,
        admission_checked_at=admission_checked_at,
        started_at=now,
    )
    session.add(call)
    session.flush()
    return call


def apply_dial_accepted(session: Session, call: Call, result: DialResult) -> bool:
    """Reconcile the dial response with any callback that arrived first."""

    if result.provider_call_id:
        if call.provider_call_id and call.provider_call_id != result.provider_call_id:
            call.carrier_request_state = "conflict"
            call.outcome = "Carrier identity conflict"[:40]
            session.add(call)
            return False
        call.provider_call_id = result.provider_call_id
    if call.carrier_request_state in {"pending", "none"}:
        call.carrier_request_state = "accepted"
    if result.account_sid and not call.carrier_account_sid:
        call.carrier_account_sid = result.account_sid
    session.add(call)
    return True


def mark_call_ambiguous(session: Session, call: Call) -> None:
    call.carrier_request_state = "ambiguous"
    call.outcome = "Dial outcome unknown"[:40]
    call.summary = (
        f"{call.summary} The carrier response was ambiguous; do not redial automatically."
    )[:4000]
    session.add(call)


def mark_call_failed(session: Session, call: Call, reason: str) -> None:
    call.carrier_request_state = "failed"
    call.status = "failed"
    call.outcome = reason[:40]
    call.ended_at = utcnow()
    session.add(call)
