"""Recording policy, consent evidence, capture start, and retention.

Recording is configured on by default, but a call is only captured after its
persisted policy's prerequisites are satisfied. The policy row is the source of
truth for one call; consent evidence is append-only and typed. Capture failures
never raise into the call path: they are persisted as a diagnosable recording or
policy state and the call continues.

The Twilio callback and media paths live in this module so inbound, individual
outbound, and campaign calls share one consent contract.
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlencode
from uuid import uuid4

from sqlalchemy import and_, func, or_, update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.carrier import (
    CarrierAmbiguousError,
    CarrierAuthenticationError,
    CarrierRequestError,
    CarrierUnavailableError,
    TwilioCredentials,
)
from app.core.config import get_settings
from app.core.db import get_engine
from app.models import (
    Call,
    CallRecording,
    CallRecordingPolicy,
    CampaignAttempt,
    CampaignContact,
    CarrierEvent,
    OutboundCampaign,
    PhoneNumber,
    RecordingConsentEvent,
    RecordingJob,
    Workspace,
    utcnow,
)
from app.recording_carrier import (
    RecordingStartResult,
    start_call_recording,
)

logger = logging.getLogger("oneone.recordings")

POLICY_MODES = frozenset({"none", "disclosure", "explicit", "prior_consent"})
POLICY_DISABLED = "disabled"
POLICY_BLOCKED = "blocked"
POLICY_AWAITING_DISCLOSURE = "awaiting_disclosure"
POLICY_AWAITING_CONSENT = "awaiting_consent"
POLICY_READY = "ready"
POLICY_STARTED = "started"
POLICY_WITHDRAWN = "withdrawn"
POLICY_FAILED = "failed"

RECORDING_REQUESTED = "requested"
RECORDING_PROCESSING = "processing"
RECORDING_AVAILABLE = "available"
RECORDING_FAILED = "failed"
RECORDING_DELETION_PENDING = "deletion_pending"
RECORDING_DELETED = "deleted"
RECORDING_EXPIRED = "expired"

JOB_RETRIEVE = "retrieve"
JOB_DELETE = "delete"
JOB_START = "start"

_EVENT_DISCLOSURE = "disclosure_played"
_EVENT_CONSENT = "consent_granted"
_EVENT_DENIED = "consent_denied"
_EVENT_WITHDRAWN = "consent_withdrawn"
_EVENT_PRIOR = "prior_consent"

_TERMINAL_RECORDING_STATUSES = frozenset(
    {RECORDING_DELETED, RECORDING_DELETION_PENDING, RECORDING_EXPIRED}
)


class RecordingPolicyError(ValueError):
    """The requested consent transition is not valid for this policy."""


class ConsentWithdrawnError(RecordingPolicyError):
    """Consent was withdrawn; capture cannot be restarted for this call."""


def _digest(payload: object) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _bounded(value: object, limit: int = 240) -> str:
    return str(value or "").strip()[:limit]


def _touch(policy: CallRecordingPolicy, now: datetime) -> None:
    policy.updated_at = now


def effective_policy_snapshot(session: Session, call: Call, number: PhoneNumber) -> dict[str, Any]:
    workspace = session.get(Workspace, call.workspace_id)
    if workspace is None:
        raise RecordingPolicyError("Call workspace is unavailable")
    mode = (workspace.recording_consent_mode or "disclosure").strip().lower()
    if mode not in POLICY_MODES:
        mode = "disclosure"
    enabled = bool(workspace.recording_enabled and number.recording_enabled)
    disclosure_text = (number.consent_message or "").strip() or (
        workspace.recording_disclosure_text or ""
    ).strip()
    if mode == "explicit":
        consent_methods = ["dtmf", "workspace_api"]
    elif mode == "prior_consent":
        consent_methods = ["campaign_evidence", "workspace_api"]
    else:
        consent_methods = []
    return {
        "version": 1,
        "enabled": enabled,
        "mode": mode,
        "workspace_recording_enabled": bool(workspace.recording_enabled),
        "number_recording_enabled": bool(number.recording_enabled),
        "disclosure_text": disclosure_text[:2000],
        "disclosure_required": enabled and mode in {"disclosure", "explicit"},
        "consent_required": enabled and mode == "explicit",
        "consent_methods": consent_methods,
        "retention_days": int(workspace.recording_retention_days or workspace.retention_days or 90),
        "campaign_id": call.campaign_id,
        "captured_at": utcnow().isoformat(),
    }


def _campaign_prior_consent(session: Session, call: Call) -> dict[str, Any] | None:
    """Return verified campaign contact consent, or ``None``.

    Campaign consent is separate from recording consent. It satisfies the
    ``prior_consent`` recording mode only when both the campaign and the exact
    contact have durable, non-withdrawn evidence and the attempt belongs to the
    same campaign/workspace as the call.
    """

    if not call.campaign_id or call.campaign_attempt_id is None:
        return None
    attempt = session.get(CampaignAttempt, call.campaign_attempt_id)
    if attempt is None or attempt.campaign_id != call.campaign_id:
        return None
    if attempt.workspace_id != call.workspace_id or attempt.call_id not in {None, call.id}:
        return None
    contact = session.get(CampaignContact, attempt.contact_id)
    campaign = session.get(OutboundCampaign, call.campaign_id)
    if contact is None or campaign is None:
        return None
    if contact.workspace_id != call.workspace_id or campaign.workspace_id != call.workspace_id:
        return None
    if contact.campaign_id != campaign.id:
        return None
    if contact.consent_withdrawn_at is not None or campaign.consent_withdrawn_at is not None:
        return None
    if contact.consent_confirmed is not True:
        return None
    if not contact.consent_source.strip() or contact.consent_confirmed_at is None:
        return None
    if not campaign.consent_confirmed or not campaign.consent_source.strip():
        return None
    return {
        "campaign_id": campaign.id,
        "contact_id": contact.id,
        "consent_source": contact.consent_source[:80],
        "consent_confirmed_at": contact.consent_confirmed_at.isoformat(),
        "consent_confirmed_by": contact.consent_confirmed_by[:200],
        "campaign_consent_source": campaign.consent_source[:80],
    }


def get_policy(session: Session, call_id: str) -> CallRecordingPolicy | None:
    return session.exec(
        select(CallRecordingPolicy).where(CallRecordingPolicy.call_id == call_id)
    ).first()


def create_policy(
    session: Session,
    call: Call,
    number: PhoneNumber,
    *,
    now: datetime | None = None,
) -> CallRecordingPolicy:
    """Persist the effective policy for one call.

    The caller owns the transaction. Creation is idempotent by ``call_id``.
    """

    existing = get_policy(session, call.id)
    if existing is not None:
        return existing
    current = now or utcnow()
    snapshot = effective_policy_snapshot(session, call, number)
    policy = CallRecordingPolicy(
        id=f"crp_{uuid4().hex}",
        workspace_id=call.workspace_id,
        call_id=call.id,
        phone_number_id=number.id,
        conversation_id=call.conversation_id,
        runtime_session_id=call.runtime_session_id,
        campaign_id=call.campaign_id,
        enabled=bool(snapshot["enabled"]),
        mode=str(snapshot["mode"]),
        status=POLICY_BLOCKED,
        blocked_reason="",
        disclosure_text=str(snapshot["disclosure_text"]),
        disclosure_required=bool(snapshot["disclosure_required"]),
        consent_required=bool(snapshot["consent_required"]),
        consent_methods=list(snapshot["consent_methods"]),
        policy_snapshot=snapshot,
        created_at=current,
        updated_at=current,
    )
    if not policy.enabled:
        policy.status = POLICY_DISABLED
        policy.blocked_reason = "recording_disabled"
    elif policy.disclosure_required and not policy.disclosure_text.strip():
        policy.status = POLICY_BLOCKED
        policy.blocked_reason = "disclosure_text_missing"
    elif policy.mode == "none":
        policy.status = POLICY_READY
    elif policy.mode == "prior_consent":
        evidence = _campaign_prior_consent(session, call)
        if evidence is None:
            policy.status = POLICY_BLOCKED
            policy.blocked_reason = "prior_consent_missing"
        else:
            policy.status = POLICY_READY
            policy.consent_granted_at = current
            policy.policy_snapshot = {**snapshot, "campaign_evidence": evidence}
            session.add(
                RecordingConsentEvent(
                    id=f"rce_{uuid4().hex}",
                    workspace_id=policy.workspace_id,
                    policy_id=policy.id,
                    call_id=policy.call_id,
                    event_type=_EVENT_PRIOR,
                    method="campaign_evidence",
                    actor_type="system",
                    actor_id="campaign_dispatch",
                    event_key=_digest(
                        {
                            "policy": policy.id,
                            "type": _EVENT_PRIOR,
                            "campaign": evidence["campaign_id"],
                            "contact": evidence["contact_id"],
                        }
                    ),
                    evidence=evidence,
                    occurred_at=current,
                )
            )
    elif policy.mode == "explicit":
        policy.status = POLICY_AWAITING_DISCLOSURE
        policy.blocked_reason = "disclosure_missing"
    else:
        policy.status = POLICY_AWAITING_DISCLOSURE
        policy.blocked_reason = "disclosure_missing"
    session.add(policy)
    return policy


def get_or_create_policy(
    session: Session, call: Call, number: PhoneNumber | None = None
) -> CallRecordingPolicy | None:
    policy = get_policy(session, call.id)
    if policy is not None:
        return policy
    if number is None:
        number = session.get(PhoneNumber, call.phone_number_id)
    if number is None:
        return None
    try:
        policy = create_policy(session, call, number)
        session.flush()
        return policy
    except IntegrityError:
        session.rollback()
        return get_policy(session, call.id)


def _add_consent_event(
    session: Session,
    policy: CallRecordingPolicy,
    *,
    event_type: str,
    method: str,
    actor_type: str,
    actor_id: str,
    event_key: str | None,
    evidence: dict[str, Any] | None,
    occurred_at: datetime,
) -> RecordingConsentEvent:
    key = (
        _digest({"policy": policy.id, "type": event_type, "key": event_key})
        if event_key
        else _digest(
            {
                "policy": policy.id,
                "type": event_type,
                "method": method,
                "actor": actor_id,
                "evidence": evidence or {},
            }
        )
    )
    existing = session.exec(
        select(RecordingConsentEvent).where(RecordingConsentEvent.event_key == key)
    ).first()
    if existing is not None:
        return existing
    event = RecordingConsentEvent(
        id=f"rce_{uuid4().hex}",
        workspace_id=policy.workspace_id,
        policy_id=policy.id,
        call_id=policy.call_id,
        event_type=event_type,
        method=method[:24],
        actor_type=actor_type[:24],
        actor_id=actor_id[:200],
        event_key=key,
        evidence=evidence or {},
        occurred_at=occurred_at,
    )
    session.add(event)
    return event


def record_disclosure_played(
    session: Session,
    policy: CallRecordingPolicy,
    *,
    method: str,
    actor_type: str = "system",
    actor_id: str = "",
    event_key: str | None = None,
    evidence: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> RecordingConsentEvent:
    session.flush()
    session.refresh(policy, with_for_update=True)
    current = now or utcnow()
    event = _add_consent_event(
        session,
        policy,
        event_type=_EVENT_DISCLOSURE,
        method=method,
        actor_type=actor_type,
        actor_id=actor_id,
        event_key=event_key,
        evidence=evidence,
        occurred_at=current,
    )
    if event not in session.new:
        return event
    if policy.status in {POLICY_DISABLED, POLICY_WITHDRAWN}:
        return event
    if policy.disclosure_played_at is None:
        policy.disclosure_played_at = current
    if policy.status == POLICY_AWAITING_DISCLOSURE:
        if policy.consent_required:
            policy.status = POLICY_AWAITING_CONSENT
            policy.blocked_reason = "consent_missing"
        else:
            policy.status = POLICY_READY
            policy.blocked_reason = ""
    _touch(policy, current)
    session.add(policy)
    return event


def record_consent(
    session: Session,
    policy: CallRecordingPolicy,
    *,
    granted: bool,
    method: str,
    actor_type: str = "caller",
    actor_id: str = "",
    event_key: str | None = None,
    evidence: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> tuple[RecordingConsentEvent, list[RecordingJob]]:
    """Record typed consent evidence and advance the policy.

    A grant is not sufficient when the policy requires disclosure evidence that
    has not been recorded; the policy stays blocked with ``disclosure_missing``.
    A denial or withdrawal stops capture and requests deletion of any media.
    """

    session.flush()
    session.refresh(policy, with_for_update=True)
    current = now or utcnow()
    if policy.status == POLICY_WITHDRAWN:
        raise ConsentWithdrawnError("Recording consent was withdrawn for this call")
    payload = dict(evidence or {})
    if granted:
        if payload.get("disclosure_attested") is True and policy.disclosure_played_at is None:
            record_disclosure_played(
                session,
                policy,
                method=method,
                actor_type=actor_type,
                actor_id=actor_id,
                event_key=(event_key + ":disclosure") if event_key else None,
                evidence={"attested": True, **payload},
                now=current,
            )
        event = _add_consent_event(
            session,
            policy,
            event_type=_EVENT_CONSENT,
            method=method,
            actor_type=actor_type,
            actor_id=actor_id,
            event_key=event_key,
            evidence=payload,
            occurred_at=current,
        )
        if event not in session.new:
            return event, []
        if policy.disclosure_required and policy.disclosure_played_at is None:
            policy.status = POLICY_AWAITING_DISCLOSURE
            policy.blocked_reason = "disclosure_missing"
        else:
            policy.consent_granted_at = current
            policy.consent_withdrawn_at = None
            policy.status = POLICY_READY
            policy.blocked_reason = ""
        _touch(policy, current)
        session.add(policy)
        return event, []
    event = _add_consent_event(
        session,
        policy,
        event_type=_EVENT_DENIED,
        method=method,
        actor_type=actor_type,
        actor_id=actor_id,
        event_key=event_key,
        evidence=payload,
        occurred_at=current,
    )
    if event not in session.new:
        return event, []
    jobs: list[RecordingJob] = []
    if policy.capture_started_at is not None:
        policy.status = POLICY_WITHDRAWN
        policy.consent_withdrawn_at = current
        jobs = _queue_policy_deletion(session, policy, reason="consent_denied", now=current)
    else:
        policy.status = POLICY_BLOCKED
        policy.blocked_reason = "consent_denied"
    _touch(policy, current)
    session.add(policy)
    return event, jobs


def withdraw_consent(
    session: Session,
    policy: CallRecordingPolicy,
    *,
    method: str,
    actor_type: str = "workspace_member",
    actor_id: str = "",
    event_key: str | None = None,
    evidence: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> tuple[RecordingConsentEvent, list[RecordingJob]]:
    session.flush()
    session.refresh(policy, with_for_update=True)
    current = now or utcnow()
    event = _add_consent_event(
        session,
        policy,
        event_type=_EVENT_WITHDRAWN,
        method=method,
        actor_type=actor_type,
        actor_id=actor_id,
        event_key=event_key,
        evidence=evidence,
        occurred_at=current,
    )
    policy.status = POLICY_WITHDRAWN
    policy.consent_withdrawn_at = current
    policy.blocked_reason = "consent_withdrawn"
    _touch(policy, current)
    session.add(policy)
    jobs = _queue_policy_deletion(session, policy, reason="consent_withdrawn", now=current)
    return event, jobs


def _queue_policy_deletion(
    session: Session, policy: CallRecordingPolicy, *, reason: str, now: datetime
) -> list[RecordingJob]:
    jobs: list[RecordingJob] = []
    recordings = session.exec(
        select(CallRecording).where(
            CallRecording.policy_id == policy.id,
            CallRecording.status.notin_(list(_TERMINAL_RECORDING_STATUSES)),
        )
    ).all()
    for recording in recordings:
        job = request_recording_deletion(session, recording, reason=reason, now=now)
        if job is not None:
            jobs.append(job)
    return jobs


def _recording_credentials(
    session: Session, call: Call, number: PhoneNumber
) -> TwilioCredentials | None:
    from app.call_control import resolve_carrier_account, resolve_outbound_credentials

    if call.carrier_account_sid:
        try:
            account = resolve_carrier_account(session, call.carrier_account_sid)
        except CarrierAuthenticationError:
            return None
        if account is not None:
            return account.credentials
    try:
        return resolve_outbound_credentials(session, number)
    except CarrierUnavailableError:
        return None


def _status_callback_url(call: Call) -> str:
    settings = get_settings()
    base = settings.telephony_canonical_base_url
    if not base:
        raise CarrierUnavailableError(
            "Set ONEONE_TELEPHONY_PUBLIC_BASE_URL before capturing call recordings"
        )
    query = urlencode({"call_id": call.id})
    return f"{base}/api/v1/telephony/twilio/recording-status?{query}"


def consent_gate_twiml(
    policy: CallRecordingPolicy,
    call: Call,
    *,
    action_path: str = "/api/v1/telephony/twilio/recording-gate",
) -> str:
    """Acknowledge disclosure only after Twilio executes Say and Redirect."""
    from xml.sax.saxutils import escape, quoteattr

    query = urlencode({"call_id": call.id})
    if policy.status == POLICY_AWAITING_CONSENT:
        action = quoteattr(f"{action_path}?{query}&stage=consent")
        return (
            '<Response><Gather input="dtmf" numDigits="1" timeout="8" '
            f'actionOnEmptyResult="true" action={action}>'
            '<Say voice="alice">To continue with recording, press 1. '
            "To decline recording, press 2.</Say></Gather></Response>"
        )
    disclosure = escape((policy.disclosure_text or "").strip()[:2000])
    done = escape(f"{action_path}?{query}&stage=disclosure")
    return (
        f'<Response><Say voice="alice">{disclosure}</Say>'
        f'<Redirect method="POST">{done}</Redirect></Response>'
    )


def _claim_capture(session: Session, policy: CallRecordingPolicy, *, now: datetime) -> bool:
    result = session.exec(
        update(CallRecordingPolicy)
        .where(
            CallRecordingPolicy.id == policy.id,
            CallRecordingPolicy.status == POLICY_READY,
            CallRecordingPolicy.capture_started_at.is_(None),
        )
        .values(
            status=POLICY_STARTED,
            capture_started_at=now,
            updated_at=now,
        )
        .execution_options(synchronize_session=False)
    )
    session.commit()
    if result.rowcount != 1:
        return False
    policy.status = POLICY_STARTED
    policy.capture_started_at = now
    policy.updated_at = now
    return True


def _existing_recording(session: Session, policy: CallRecordingPolicy) -> CallRecording | None:
    return session.exec(
        select(CallRecording)
        .where(CallRecording.policy_id == policy.id)
        .order_by(CallRecording.created_at.desc(), CallRecording.id.desc())
    ).first()


def _enqueue_retrieve(session: Session, recording: CallRecording, *, now: datetime) -> RecordingJob:
    from app.recording_jobs import enqueue_job

    settings = get_settings()
    return enqueue_job(
        session,
        recording,
        JOB_RETRIEVE,
        now=now,
        available_at=now
        + timedelta(seconds=max(5, settings.recording_job_retry_backoff_seconds // 3)),
    )


def enqueue_capture_start(
    session: Session,
    policy: CallRecordingPolicy,
    call: Call,
    *,
    now: datetime | None = None,
) -> RecordingJob | None:
    """Durably request capture without a network call.

    A ``requested`` recording row and a ``start`` job are persisted in the same
    transaction. The worker performs the carrier request later, so an inbound or
    voice webhook never blocks on the carrier and a crash still leaves the
    capture intent intact. Duplicate calls reuse the same recording/job.
    """

    session.flush()
    session.refresh(policy, with_for_update=True)
    current = now or utcnow()
    if not policy.enabled or policy.status != POLICY_READY:
        return None
    existing = _existing_recording(session, policy)
    if existing is not None and existing.status in {
        RECORDING_PROCESSING,
        RECORDING_AVAILABLE,
    }:
        return None
    if existing is not None and existing.provider_recording_sid:
        # Start already succeeded; reconcile via retrieval instead.
        return _enqueue_retrieve(session, existing, now=current)
    if existing is None:
        existing = CallRecording(
            id=f"rec_{uuid4().hex}",
            workspace_id=call.workspace_id,
            call_id=call.id,
            policy_id=policy.id,
            account_sid=(call.carrier_account_sid or "").strip(),
            provider="Twilio",
            provider_call_sid=(call.provider_call_id or "").strip(),
            status=RECORDING_REQUESTED,
            channels="dual",
            track="both",
            media_format="mp3",
            failure_reason="start_pending",
            requested_at=current,
        )
        session.add(existing)
        session.flush()
    from app.recording_jobs import enqueue_job

    return enqueue_job(session, existing, JOB_START, now=current)


def start_capture(
    session: Session,
    policy: CallRecordingPolicy,
    call: Call,
    number: PhoneNumber,
    *,
    credentials: TwilioCredentials | None = None,
    starter=None,
    now: datetime | None = None,
    retry: bool = False,
) -> dict[str, Any]:
    """Start carrier recording once, after all prerequisites are satisfied.

    The policy is claimed with a conditional update before the network call, so
    duplicate ``/voice`` or consent requests cannot start two recordings. A
    definite provider failure is persisted but never raises into the call path.
    """

    current = now or utcnow()
    if not policy.enabled:
        return {"status": "disabled", "recording": None}
    if retry and policy.status == POLICY_FAILED:
        policy.status = POLICY_READY
        policy.capture_started_at = None
        policy.blocked_reason = ""
        session.add(policy)
        session.commit()
    if policy.status != POLICY_READY:
        return {"status": policy.status, "recording": _existing_recording(session, policy)}
    if not call.provider_call_id:
        policy.blocked_reason = "carrier_call_missing"
        policy.updated_at = current
        session.add(policy)
        session.commit()
        return {"status": "blocked", "reason": "carrier_call_missing", "recording": None}
    if not _claim_capture(session, policy, now=current):
        return {"status": "already_started", "recording": _existing_recording(session, policy)}

    active_credentials = credentials or _recording_credentials(session, call, number)
    if active_credentials is None:
        policy.status = POLICY_FAILED
        policy.blocked_reason = "carrier_unavailable"
        policy.updated_at = current
        session.add(policy)
        session.commit()
        return {"status": "failed", "reason": "carrier_unavailable", "recording": None}

    try:
        callback_url = _status_callback_url(call)
    except CarrierUnavailableError as exc:
        policy.status = POLICY_FAILED
        policy.blocked_reason = "callback_url_unavailable"
        policy.updated_at = current
        session.add(policy)
        session.commit()
        logger.info("Recording callback URL unavailable call=%s error=%s", call.id, exc)
        return {"status": "failed", "reason": "callback_url_unavailable", "recording": None}

    runner = starter or start_call_recording
    try:
        result: RecordingStartResult = runner(
            active_credentials,
            call.provider_call_id,
            status_callback_url=callback_url,
        )
    except CarrierAmbiguousError as exc:
        recording = CallRecording(
            id=f"rec_{uuid4().hex}",
            workspace_id=call.workspace_id,
            call_id=call.id,
            policy_id=policy.id,
            carrier_connection_id=active_credentials.connection_id,
            provider="Twilio",
            account_sid=active_credentials.account_sid,
            provider_call_sid=call.provider_call_id,
            provider_recording_sid=None,
            status=RECORDING_REQUESTED,
            channels="dual",
            track="both",
            media_format="mp3",
            failure_reason="start_ambiguous",
            requested_at=current,
        )
        session.add(recording)
        job = _enqueue_retrieve(session, recording, now=current)
        session.commit()
        publish_jobs([job])
        logger.info("Recording start ambiguous call=%s error=%s", call.id, type(exc).__name__)
        return {"status": "requested", "recording": recording}
    except (CarrierAuthenticationError, CarrierRequestError) as exc:
        policy.status = POLICY_FAILED
        policy.blocked_reason = "recording_start_failed"
        policy.updated_at = current
        recording = CallRecording(
            id=f"rec_{uuid4().hex}",
            workspace_id=call.workspace_id,
            call_id=call.id,
            policy_id=policy.id,
            carrier_connection_id=active_credentials.connection_id,
            provider="Twilio",
            account_sid=active_credentials.account_sid,
            provider_call_sid=call.provider_call_id,
            status=RECORDING_FAILED,
            channels="dual",
            track="both",
            media_format="mp3",
            failure_reason=type(exc).__name__[:80],
            requested_at=current,
        )
        session.add(policy)
        session.add(recording)
        session.commit()
        logger.info("Recording start failed call=%s error=%s", call.id, type(exc).__name__)
        return {"status": "failed", "reason": "recording_start_failed", "recording": recording}

    recording = CallRecording(
        id=f"rec_{uuid4().hex}",
        workspace_id=call.workspace_id,
        call_id=call.id,
        policy_id=policy.id,
        carrier_connection_id=active_credentials.connection_id,
        provider="Twilio",
        account_sid=active_credentials.account_sid,
        provider_call_sid=call.provider_call_id,
        provider_recording_sid=result.recording_sid,
        status=RECORDING_REQUESTED,
        channels=result.channels[:8] or "dual",
        track=result.track[:8] or "both",
        media_format="mp3",
        duration_sec=result.duration_sec,
        requested_at=current,
    )
    session.add(recording)
    job = _enqueue_retrieve(session, recording, now=current)
    session.commit()
    publish_jobs([job])
    return {"status": "requested", "recording": recording}


def publish_jobs(jobs: list[RecordingJob]) -> None:
    if not jobs:
        return
    try:
        from app.recording_queue import publish_job
    except Exception:  # noqa: BLE001 - publication is best effort
        return
    for job in jobs:
        publish_job(job.id, job.workspace_id)


def publish_job_refs(refs: list[tuple[str, str]]) -> None:
    """Publish already-detached ``(job_id, workspace_id)`` references."""

    if not refs:
        return
    try:
        from app.recording_queue import publish_job
    except Exception:  # noqa: BLE001 - publication is best effort
        return
    for job_id, workspace_id in refs:
        publish_job(job_id, workspace_id)


def request_recording_deletion(
    session: Session,
    recording: CallRecording,
    *,
    reason: str,
    now: datetime | None = None,
) -> RecordingJob | None:
    """Preserve deletion intent and enqueue idempotent local/provider deletion."""

    current = now or utcnow()
    policy = session.get(CallRecordingPolicy, recording.policy_id, with_for_update=True)
    if policy is not None:
        policy.status = POLICY_WITHDRAWN
        policy.blocked_reason = reason[:80]
        policy.updated_at = current
        session.add(policy)
    session.refresh(recording, with_for_update=True)
    if recording.status == RECORDING_DELETED:
        return None
    recording.status = RECORDING_DELETION_PENDING
    recording.deletion_requested_at = recording.deletion_requested_at or current
    recording.deletion_error = ""
    recording.updated_at = current
    session.add(recording)
    from app.recording_jobs import enqueue_job

    return enqueue_job(session, recording, JOB_DELETE, now=current)


def _queue_calls_deletion(
    session: Session, call_ids: list[str], *, reason: str, now: datetime
) -> list[RecordingJob]:
    if not call_ids:
        return []
    recordings = session.exec(
        select(CallRecording).where(
            CallRecording.call_id.in_(call_ids),
            CallRecording.status.notin_(list(_TERMINAL_RECORDING_STATUSES)),
        )
    ).all()
    jobs: list[RecordingJob] = []
    for recording in recordings:
        job = request_recording_deletion(session, recording, reason=reason, now=now)
        if job is not None:
            jobs.append(job)
    policies = session.exec(
        select(CallRecordingPolicy).where(CallRecordingPolicy.call_id.in_(call_ids))
    ).all()
    for policy in policies:
        if policy.status != POLICY_WITHDRAWN:
            policy.status = POLICY_WITHDRAWN
            policy.blocked_reason = reason[:80]
            policy.updated_at = now
            session.add(policy)
    return jobs


def request_recordings_for_call(
    session: Session, call_id: str, *, reason: str = "call_deleted", now: datetime | None = None
) -> list[RecordingJob]:
    jobs = _queue_calls_deletion(session, [call_id], reason=reason, now=now or utcnow())
    session.commit()
    publish_jobs(jobs)
    return jobs


def request_recordings_for_calls(
    session: Session,
    call_ids: list[str],
    *,
    reason: str = "call_deleted",
    now: datetime | None = None,
) -> list[RecordingJob]:
    jobs = _queue_calls_deletion(session, call_ids, reason=reason, now=now or utcnow())
    session.commit()
    publish_jobs(jobs)
    return jobs


def request_recordings_for_conversation(
    session: Session,
    conversation_id: str,
    *,
    reason: str = "conversation_deleted",
    now: datetime | None = None,
) -> list[RecordingJob]:
    call_ids = session.exec(select(Call.id).where(Call.conversation_id == conversation_id)).all()
    return request_recordings_for_calls(session, list(call_ids), reason=reason, now=now)


def request_recordings_for_agent(
    session: Session, agent_id: str, *, reason: str = "agent_deleted", now: datetime | None = None
) -> list[RecordingJob]:
    call_ids = session.exec(select(Call.id).where(Call.agent_id == agent_id)).all()
    return request_recordings_for_calls(session, list(call_ids), reason=reason, now=now)


def request_recordings_for_workspace(
    session: Session,
    workspace_id: str,
    *,
    reason: str = "workspace_deleted",
    now: datetime | None = None,
) -> list[RecordingJob]:
    recordings = session.exec(
        select(CallRecording).where(
            CallRecording.workspace_id == workspace_id,
            CallRecording.status.notin_(list(_TERMINAL_RECORDING_STATUSES)),
        )
    ).all()
    current = now or utcnow()
    jobs: list[RecordingJob] = []
    for recording in recordings:
        job = request_recording_deletion(session, recording, reason=reason, now=current)
        if job is not None:
            jobs.append(job)
    session.commit()
    publish_jobs(jobs)
    return jobs


# ---------------------------------------------------------------------------
# Carrier callbacks
# ---------------------------------------------------------------------------


_RECORDING_CALLBACK_FIELDS = (
    "AccountSid",
    "CallSid",
    "RecordingSid",
    "RecordingStatus",
    "RecordingDuration",
    "RecordingChannels",
    "RecordingStartTime",
    "RecordingSource",
    "RecordingTrack",
)


def normalize_recording_params(params: dict[str, str]) -> dict[str, str]:
    """Keep a bounded, secret-free projection; never persist ``RecordingUrl``."""

    normalized: dict[str, str] = {}
    for key in _RECORDING_CALLBACK_FIELDS:
        if key in params:
            normalized[key] = str(params[key])[:200]
    return normalized


def _recording_event_key(account_sid: str, call_sid: str, recording_sid: str, status: str) -> str:
    return _digest(
        {
            "account_sid": account_sid.lower(),
            "call_sid": call_sid,
            "recording_sid": recording_sid,
            "status": status,
        }
    )


def handle_recording_callback(
    engine,
    *,
    account,
    params: dict[str, str],
    call_id_hint: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Process one signed Twilio recording status callback idempotently."""

    current = now or utcnow()
    normalized = normalize_recording_params(params)
    account_sid = normalized.get("AccountSid", "").strip()
    call_sid = normalized.get("CallSid", "").strip()
    recording_sid = normalized.get("RecordingSid", "").strip()
    status = normalized.get("RecordingStatus", "").strip().lower()
    if not account_sid or not call_sid or not recording_sid:
        return {"status": "ignored", "reason": "missing_identity"}

    with Session(engine) as session:
        call = None
        if call_id_hint:
            call = session.get(Call, call_id_hint)
        if call is None:
            call = session.exec(select(Call).where(Call.provider_call_id == call_sid)).first()
        if call is None:
            orphan = session.exec(
                select(CallRecording).where(
                    func.lower(CallRecording.account_sid) == account_sid.lower(),
                    CallRecording.provider_call_sid == call_sid,
                )
            ).first()
            if orphan is None:
                return {"status": "ignored", "reason": "call_not_found"}
            if (
                account.credentials.workspace_id
                and account.credentials.workspace_id != orphan.workspace_id
            ):
                raise CarrierAuthenticationError("Recording callback belongs to another workspace")
            if (
                account.connection is not None
                and account.connection.workspace_id != orphan.workspace_id
            ):
                raise CarrierAuthenticationError("Recording callback belongs to another workspace")
            if orphan.provider_recording_sid not in {None, recording_sid}:
                return {"status": "ignored", "reason": "recording_identity_conflict"}
            orphan.provider_recording_sid = recording_sid
            session.add(orphan)
            session.flush()
            job = request_recording_deletion(session, orphan, reason="call_deleted", now=current)
            session.commit()
            if job:
                publish_jobs([job])
            return {"status": "ignored", "reason": "call_deleted"}
        if call.provider_call_id and call.provider_call_id != call_sid:
            raise CarrierAuthenticationError("Recording callback call SID does not match")
        if not call.provider_call_id:
            call.provider_call_id = call_sid
            session.add(call)
        if call.carrier_account_sid and call.carrier_account_sid.lower() != account_sid.lower():
            raise CarrierAuthenticationError("Recording callback account does not match the call")
        if account.connection is not None and account.connection.workspace_id != call.workspace_id:
            raise CarrierAuthenticationError(
                "Recording callback account belongs to another workspace"
            )
        if (
            account.credentials.workspace_id
            and account.credentials.workspace_id != call.workspace_id
        ):
            raise CarrierAuthenticationError(
                "Recording callback credentials belong to another workspace"
            )
        if not call.workspace_id:
            raise CarrierAuthenticationError("Recording callback call has no workspace")

        policy = get_policy(session, call.id)
        number = session.get(PhoneNumber, call.phone_number_id)
        if policy is None and number is not None:
            try:
                policy = create_policy(session, call, number, now=current)
                session.flush()
            except Exception:  # noqa: BLE001 - callback must not fail the call path
                session.rollback()
                return {"status": "ignored", "reason": "policy_unavailable"}
        if policy is None:
            return {"status": "ignored", "reason": "policy_unavailable"}
        session.refresh(policy, with_for_update=True)
        if policy.status in {POLICY_DISABLED, POLICY_BLOCKED}:
            return {"status": "ignored", "reason": f"policy_{policy.status}"}
        if policy.capture_started_at is None:
            return {"status": "ignored", "reason": "capture_not_requested"}

        existing = session.exec(
            select(CallRecording).where(
                func.lower(CallRecording.account_sid) == account_sid.lower(),
                CallRecording.provider_recording_sid == recording_sid,
            )
        ).first()
        if existing is None:
            existing = session.exec(
                select(CallRecording)
                .where(
                    CallRecording.call_id == call.id,
                    CallRecording.provider_recording_sid.is_(None),
                    CallRecording.status.in_(
                        [
                            RECORDING_REQUESTED,
                            RECORDING_PROCESSING,
                            RECORDING_FAILED,
                            RECORDING_DELETION_PENDING,
                        ]
                    ),
                )
                .order_by(CallRecording.created_at.desc())
            ).first()
        if existing is None and policy.status == POLICY_WITHDRAWN:
            return {"status": "ignored", "reason": "policy_withdrawn"}
        if existing is None:
            existing = CallRecording(
                id=f"rec_{uuid4().hex}",
                workspace_id=call.workspace_id,
                call_id=call.id,
                policy_id=policy.id,
                carrier_connection_id=(account.credentials.connection_id or None),
                provider="Twilio",
                account_sid=account_sid,
                provider_call_sid=call_sid,
                provider_recording_sid=recording_sid,
                status=RECORDING_REQUESTED,
                channels=normalized.get("RecordingChannels", "dual")[:8] or "dual",
                track=normalized.get("RecordingTrack", "both")[:8] or "both",
                media_format="mp3",
                requested_at=current,
            )
            session.add(existing)
        else:
            if existing.workspace_id != call.workspace_id or existing.call_id != call.id:
                raise CarrierAuthenticationError("Recording belongs to a different call")
            if existing.provider_recording_sid is None:
                existing.provider_recording_sid = recording_sid
            if policy.status == POLICY_WITHDRAWN or existing.deletion_requested_at is not None:
                session.add(existing)
                session.flush()
                job = request_recording_deletion(
                    session, existing, reason="policy_stopped", now=current
                )
                session.commit()
                if job:
                    publish_jobs([job])
                return {"status": "ignored", "reason": "policy_withdrawn"}
            if existing.status in _TERMINAL_RECORDING_STATUSES:
                existing.last_callback_at = current
                existing.updated_at = current
                session.add(existing)
                session.commit()
                return {"status": "ignored", "reason": f"recording_{existing.status}"}

        existing.last_callback_at = current
        existing.updated_at = current
        existing.channels = (
            normalized.get("RecordingChannels", existing.channels)[:8] or existing.channels
        )
        existing.track = normalized.get("RecordingTrack", existing.track)[:8] or existing.track
        duration = normalized.get("RecordingDuration", "")
        if duration.isdigit() and 0 <= int(duration) <= 86400:
            existing.duration_sec = int(duration)

        job: RecordingJob | None = None
        if status == "completed":
            if existing.status != RECORDING_AVAILABLE:
                existing.status = RECORDING_PROCESSING
                job = _enqueue_retrieve(session, existing, now=current)
        elif status == "in-progress":
            if existing.status in {RECORDING_REQUESTED, RECORDING_FAILED}:
                existing.status = RECORDING_PROCESSING
        elif status == "absent":
            if existing.status != RECORDING_AVAILABLE:
                existing.status = RECORDING_FAILED
                existing.failure_reason = "recording_absent"
        session.add(existing)

        event_key = _recording_event_key(account_sid, call_sid, recording_sid, status)
        if (
            session.exec(
                select(CarrierEvent).where(
                    CarrierEvent.provider == "Twilio", CarrierEvent.event_key == event_key
                )
            ).first()
            is None
        ):
            session.add(
                CarrierEvent(
                    id=f"ce_{uuid4().hex}",
                    workspace_id=call.workspace_id,
                    carrier_connection_id=(
                        account.connection.id if account.connection is not None else None
                    ),
                    provider="Twilio",
                    account_sid=account_sid,
                    event_type="recording",
                    event_key=event_key,
                    call_sid=call_sid,
                    call_id=call.id,
                    call_status=status[:32],
                    normalized=normalized,
                    received_at=current,
                )
            )
        session.commit()
        if job is not None:
            publish_jobs([job])
        return {
            "status": "recorded",
            "recording_id": existing.id,
            "recording_status": existing.status,
        }


# ---------------------------------------------------------------------------
# Retention
# ---------------------------------------------------------------------------


def expire_recordings(
    engine=None,
    *,
    now: datetime | None = None,
    limit: int | None = None,
) -> dict[str, int]:
    """Queue deletion for expired media and purge old tombstones.

    Media deletion is asynchronous and idempotent. The recording row remains as
    a tombstone until ``recording_tombstone_retention_days`` has elapsed; consent
    evidence is retained separately for compliance.
    """

    active_engine = engine or get_engine()
    current = now or utcnow()
    settings = get_settings()
    max_rows = limit or settings.recording_retention_sweep_limit
    counts = {"expired": 0, "queued": 0, "tombstones_purged": 0}
    jobs: list[RecordingJob] = []
    with Session(active_engine) as session:
        workspaces = session.exec(select(Workspace)).all()
        for workspace in workspaces:
            retention_days = int(
                workspace.recording_retention_days or workspace.retention_days or 90
            )
            cutoff = current - timedelta(days=retention_days)
            expired = session.exec(
                select(CallRecording)
                .where(
                    CallRecording.workspace_id == workspace.id,
                    or_(
                        and_(
                            CallRecording.status == RECORDING_AVAILABLE,
                            or_(
                                CallRecording.expires_at <= current,
                                and_(
                                    CallRecording.expires_at.is_(None),
                                    CallRecording.available_at <= cutoff,
                                ),
                            ),
                        ),
                        and_(
                            CallRecording.status.in_(
                                [RECORDING_REQUESTED, RECORDING_PROCESSING, RECORDING_FAILED]
                            ),
                            CallRecording.created_at <= cutoff,
                        ),
                    ),
                )
                .limit(max_rows)
            ).all()
            for recording in expired:
                job = request_recording_deletion(
                    session, recording, reason="retention", now=current
                )
                counts["expired"] += 1
                if job is not None:
                    jobs.append(job)
                    counts["queued"] += 1
        tombstone_cutoff = current - timedelta(days=settings.recording_tombstone_retention_days)
        tombstones = session.exec(
            select(CallRecording).where(
                CallRecording.status == RECORDING_DELETED,
                CallRecording.deleted_at <= tombstone_cutoff,
            )
        ).all()
        for recording in tombstones:
            for job in session.exec(
                select(RecordingJob).where(RecordingJob.recording_id == recording.id)
            ).all():
                session.delete(job)
            session.delete(recording)
            counts["tombstones_purged"] += 1
        session.commit()
        job_refs = [(job.id, job.workspace_id) for job in jobs]
    publish_job_refs(job_refs)
    return counts
