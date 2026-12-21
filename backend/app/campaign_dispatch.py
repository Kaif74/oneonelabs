"""Durable campaign dispatch, attempt history and reconciliation.

The database is the source of truth. A broker message carries only a job id and
workspace id; the worker reloads every authorization, consent, compliance and
capacity fact from PostgreSQL before it issues a carrier request.

State machine
=============

``CampaignDispatchJob``::

    queued --claim--> claimed --dialing boundary--> dialing
      |                  |                              |
      |                  +--> cancelled / blocked       +--> accepted --> terminal
      |                                                 |
      +--> cancelled / blocked                          +--> ambiguous
                                                               |
                                                               +--> terminal (callback or
                                                                    operator reconciliation)

``queued`` and ``claimed`` may be cancelled before a carrier request. ``dialing``
is the documented in-flight boundary: a pause, cancellation, consent withdrawal,
DNC change or license expiry stops pending work but never pretends an in-flight
carrier request did not happen. ``ambiguous`` is deliberately absorbing until a
signed carrier callback or an explicit operator reconciliation proves whether a
call exists. It is never retried automatically.

``CampaignAttempt`` follows the same shape. An attempt is persisted before the
carrier request, and the call row is committed before the request is issued.
Therefore a crash before a call row exists is safe to requeue; a crash after the
call row exists is treated as ambiguous, even when the worker may not yet have
sent the request. That is intentionally conservative: Twilio's ``POST /Calls``
has no documented idempotency key, so a duplicate request could place a second
call.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import time
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import func, or_, update
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.exc import ObjectDeletedError, StaleDataError
from sqlmodel import Session, select

from app.call_control import (
    ACCOUNT_REJECTED,
    ACCOUNT_REJECTION_CONFLICT,
    apply_dial_accepted,
    is_terminal,
    mark_call_ambiguous,
    mark_call_failed,
)
from app.carrier import (
    CarrierAccountRejectedError,
    CarrierAmbiguousError,
    CarrierRequestError,
    CarrierUnavailableError,
)
from app.compliance import is_on_dnc, normalize_phone
from app.core.config import get_settings
from app.core.db import TenantSession, begin_sqlite_write, get_engine
from app.licensing.admission import (
    LicenseAdmissionError,
    admission_error,
    evaluate_admission,
    require_admission,
)
from app.licensing.verify import decision_allows_admission
from app.models import (
    Call,
    CampaignAttempt,
    CampaignContact,
    CampaignDispatchJob,
    CampaignDispatchRun,
    OutboundCampaign,
    PhoneNumber,
    Workspace,
    utcnow,
)
from app.outbound_calls import (
    OutboundSetupError,
    PreparedOutboundCall,
    dial_prepared_call,
    discard_prepared_call,
    prepare_outbound_call,
)
from app.voice_registry import (
    VoiceRegistryUnavailable,
    extend_voice_reservation,
    release_voice_reservation,
)

logger = logging.getLogger("oneone.campaign.dispatch")

ACTIVE_JOB_STATUSES = ("queued", "claimed", "dialing", "accepted", "ambiguous")
PENDING_JOB_STATUSES = ("queued", "claimed")
# Past the documented cancellation boundary: a carrier request may already have
# left the worker, so these are reported as in flight rather than cancelled.
IN_FLIGHT_JOB_STATUSES = ("dialing", "accepted", "ambiguous")
TERMINAL_JOB_STATUSES = ("terminal", "cancelled", "blocked")
ACTIVE_ATTEMPT_STATUSES = ("claimed", "dialing", "accepted", "ambiguous")
TERMINAL_ATTEMPT_STATUSES = ("terminal", "cancelled")
TERMINAL_CONTACT_STATUSES = ("completed", "dnc", "failed")
ACCOUNT_CONFLICT_REVIEW = "review"
ACCOUNT_CONFLICT_REASON = "carrier_rejection_conflict"
ACCOUNT_CONFLICT_DETAIL = "Carrier reported a call after account rejection. Review before redial."
CONSENT_HOLD_REASONS = ("consent_missing", "consent_unverified", "consent_withdrawn")
REFILL_RUN_ACTION = "refill"
RESUME_TERMINAL_EXCLUSIONS = {
    "dnc": ("dnc", "dnc", "Destination is on DNC"),
    "attempt_limit": ("completed", None, "Attempt limit reached"),
    "destination_invalid": ("failed", "Invalid destination", "Destination number is not dialable"),
}

_CAPACITY_REASONS = frozenset(
    {
        "workspace_capacity",
        "installation_capacity",
        "worker_capacity",
        "registry_unavailable",
        "reservation_conflict",
    }
)


class CampaignDispatchError(Exception):
    """A dispatch request was rejected before any work was queued."""

    def __init__(
        self,
        detail: str,
        *,
        code: str = "campaign_dispatch_error",
        status_code: int = 409,
    ) -> None:
        super().__init__(detail)
        self.detail = detail
        self.code = code
        self.status_code = status_code


class CampaignIdempotencyConflict(CampaignDispatchError):
    def __init__(self, detail: str) -> None:
        super().__init__(detail, code="idempotency_conflict", status_code=409)


@dataclass
class EnqueuedDispatch:
    run: CampaignDispatchRun
    enqueued: int
    skipped: int
    job_ids: list[str] = field(default_factory=list)
    skip_reasons: dict[str, int] = field(default_factory=dict)
    replayed: bool = False
    duplicate: bool = False


@dataclass
class JobDecision:
    eligible: bool
    reason: str = ""
    retry_at: datetime | None = None
    terminal: bool = False


# ---------------------------------------------------------------------------
# Small deterministic helpers
# ---------------------------------------------------------------------------


def _as_utc(value: datetime) -> datetime:
    """Normalize SQLite's naive datetimes for in-process comparisons."""

    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _lock_campaign_state(session: Session, campaign: OutboundCampaign) -> None:
    # Flush changes to this call's dispatch rows first. The progress read below
    # must be a separate statement after waiting for earlier campaign writers.
    session.flush()
    # PostgreSQL FOR NO KEY UPDATE serializes campaign state without blocking
    # foreign-key key-share checks from other attempts/retry-job inserts.
    session.refresh(campaign, with_for_update={"key_share": True})


def lock_campaign_admission(
    session: Session, workspace_id: str, campaign_id: str, *, wait: bool = True,
) -> bool:
    """Serialize contact admission/removal without taking the campaign row first.

    Claim/transition paths already lock jobs before the campaign. A separate
    transaction lock preserves that order and lets recovery skip busy campaigns.
    Hash collisions only serialize unrelated campaigns, never share eligibility.
    """
    begin_sqlite_write(session)
    if session.get_bind().dialect.name != "postgresql":
        return True
    namespace = 0x4F4E4543  # Reserved for OneOne campaign admission.
    key = func.hashtext(f"{workspace_id}:{campaign_id}")
    if wait:
        session.exec(select(func.pg_advisory_xact_lock(namespace, key))).one()
        return True
    return bool(session.exec(select(func.pg_try_advisory_xact_lock(namespace, key))).one())


def _refresh_paused_state(session: Session, campaign: OutboundCampaign) -> None:
    if campaign.status == "paused":
        # Do not save a new hold based on a stale pause after a concurrent
        # resume has already restored the campaign's pending jobs.
        _lock_campaign_state(session, campaign)


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex}"


def request_hash(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _replayed_dispatch(
    run: CampaignDispatchRun, *, duplicate: bool = False
) -> EnqueuedDispatch:
    body = run.response_body or {}
    return EnqueuedDispatch(
        run=run,
        enqueued=int(body.get("enqueued", 0)),
        skipped=int(body.get("skipped", 0)),
        job_ids=list(body.get("job_ids", [])),
        skip_reasons=dict(body.get("skip_reasons", {})),
        replayed=True,
        duplicate=duplicate,
    )


def _settings():
    return get_settings()


def _publish(job_id: str, workspace_id: str) -> bool:
    from app.campaign_queue import publish_job

    try:
        return publish_job(job_id, workspace_id)
    except Exception as exc:  # noqa: BLE001 - broker failure must not reject work
        logger.warning(
            "Campaign job publish failed job=%s error=%s", job_id, type(exc).__name__
        )
        return False


# ---------------------------------------------------------------------------
# Consent, timezone and eligibility
# ---------------------------------------------------------------------------


def campaign_consent(
    campaign: OutboundCampaign, contact: CampaignContact | None
) -> tuple[bool, str]:
    """Return whether explicit consent evidence permits this contact.

    Contact-level evidence overrides the campaign fallback. A true boolean with
    no source or timestamp is not evidence and defaults to blocked. The migration
    backfills legacy campaign flags with an auditable ``legacy_campaign_flag``
    source; new confirmations always carry an operator source and timestamp.
    """

    if campaign.consent_withdrawn_at is not None:
        return False, "consent_withdrawn"
    if contact is not None:
        if contact.consent_withdrawn_at is not None:
            return False, "consent_withdrawn"
        if contact.consent_confirmed is not None:
            if not contact.consent_confirmed:
                return False, "consent_missing"
            if not contact.consent_source.strip() or contact.consent_confirmed_at is None:
                return False, "consent_unverified"
            return True, ""
    if not campaign.consent_confirmed:
        return False, "consent_missing"
    if not campaign.consent_source.strip() or campaign.consent_confirmed_at is None:
        return False, "consent_unverified"
    return True, ""


def _workspace_zone(session: Session, workspace_id: str) -> ZoneInfo:
    workspace = session.get(Workspace, workspace_id)
    timezone = workspace.timezone if workspace else "UTC"
    try:
        return ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


def _current_hour(session: Session, now: datetime) -> int:
    workspace_id = getattr(session, "workspace_id", None)
    zone = _workspace_zone(session, workspace_id) if workspace_id else ZoneInfo("UTC")
    return _as_utc(now).astimezone(zone).hour


def _calling_window_open(
    session: Session, campaign: OutboundCampaign, now: datetime
) -> bool:
    hour = _current_hour(session, now)
    return campaign.calling_window_start <= hour < campaign.calling_window_end


def _next_window_open(
    session: Session, campaign: OutboundCampaign, now: datetime
) -> datetime:
    workspace_id = getattr(session, "workspace_id", None)
    zone = _workspace_zone(session, workspace_id) if workspace_id else ZoneInfo("UTC")
    local_now = _as_utc(now).astimezone(zone)
    start = campaign.calling_window_start
    if start <= local_now.hour < campaign.calling_window_end:
        return now
    target = local_now.replace(hour=start, minute=0, second=0, microsecond=0)
    if local_now.hour >= start:
        target = target + timedelta(days=1)
    return target.astimezone(UTC)


def _destination_valid(phone: str) -> bool:
    digits = normalize_phone(phone)
    return 10 <= len(digits) <= 15


def retry_delay_minutes(campaign: OutboundCampaign, attempts: int) -> int:
    delays = [max(0, int(value)) for value in (campaign.retry_delays_minutes or [])]
    if not delays:
        return 0
    index = min(max(0, attempts - 1), len(delays) - 1)
    return delays[index]


def _retryable_outcome(outcome: str) -> bool:
    normalized = " ".join(outcome.strip().lower().split())
    if normalized in {"completed", "connected"}:
        return False
    if not normalized:
        return True
    return any(
        marker in normalized
        for marker in (
            "busy",
            "no answer",
            "no-answer",
            "cancel",
            "failed",
            "reject",
            "unavailable",
            "timeout",
            "unknown",
        )
    )


def evaluate_contact(
    session: Session,
    campaign: OutboundCampaign,
    contact: CampaignContact,
    *,
    now: datetime,
    terminal_first: bool = False,
) -> JobDecision:
    """Evaluate every non-capacity, non-license dial precondition."""

    if campaign.status != "running":
        return JobDecision(False, "campaign_paused")
    if contact.status in {"completed", "dnc", "ambiguous", "dialing", "in_progress"}:
        # Ambiguous is absorbing until a callback or operator reconciliation.
        # A contact that is already dialing is guarded by the active-job unique
        # index as well, but checking here keeps a manual enqueue from creating
        # a second attempt.
        return JobDecision(False, "contact_not_eligible", terminal=True)
    consent_ok, consent_reason = campaign_consent(campaign, contact)
    if not consent_ok and not terminal_first:
        return JobDecision(False, consent_reason)
    if is_on_dnc(session, contact.phone):
        return JobDecision(False, "dnc", terminal=True)
    if contact.attempts >= campaign.max_attempts:
        return JobDecision(False, "attempt_limit", terminal=True)
    if not _destination_valid(contact.phone):
        return JobDecision(False, "destination_invalid", terminal=True)
    if not consent_ok:
        return JobDecision(False, consent_reason)
    if contact.next_attempt_at is not None:
        next_attempt = _as_utc(contact.next_attempt_at)
        if next_attempt > _as_utc(now):
            return JobDecision(False, "retry_delay", retry_at=next_attempt)
    if not _calling_window_open(session, campaign, now):
        return JobDecision(
            False, "calling_window", retry_at=_next_window_open(session, campaign, now)
        )
    return JobDecision(True)


def _select_number(session: Session, campaign: OutboundCampaign) -> PhoneNumber | None:
    number = session.exec(
        select(PhoneNumber)
        .where(PhoneNumber.status == "active", PhoneNumber.agent_id == campaign.agent_id)
        .order_by(PhoneNumber.id)
    ).first()
    if number is None:
        number = session.exec(
            select(PhoneNumber)
            .where(PhoneNumber.status == "active")
            .order_by(PhoneNumber.id)
        ).first()
    return number


# ---------------------------------------------------------------------------
# Idempotent request records and enqueue
# ---------------------------------------------------------------------------


def _find_run(
    session: Session,
    *,
    campaign_id: str,
    action: str,
    idempotency_key: str,
) -> CampaignDispatchRun | None:
    if not idempotency_key:
        return None
    return session.exec(
        select(CampaignDispatchRun).where(
            CampaignDispatchRun.campaign_id == campaign_id,
            CampaignDispatchRun.action == action,
            CampaignDispatchRun.idempotency_key == idempotency_key,
        )
    ).first()


def _create_run(
    session: Session,
    *,
    campaign: OutboundCampaign,
    action: str,
    idempotency_key: str,
    digest: str,
    requested_by: str,
    now: datetime,
) -> CampaignDispatchRun:
    run = CampaignDispatchRun(
        id=_new_id("cdr"),
        workspace_id=campaign.workspace_id,
        campaign_id=campaign.id,
        action=action,
        status="queued",
        idempotency_key=idempotency_key[:128],
        request_hash=digest,
        requested_by=requested_by[:64],
        response_status=202,
        response_body={},
        requested_at=now,
        created_at=now,
        updated_at=now,
    )
    try:
        with session.begin_nested():
            session.add(run)
            session.flush()
    except IntegrityError:
        if run in session:
            session.expunge(run)
        existing = _find_run(
            session,
            campaign_id=campaign.id,
            action=action,
            idempotency_key=idempotency_key,
        )
        if existing is not None and existing.request_hash == digest:
            return existing
        raise CampaignIdempotencyConflict(
            "This Idempotency-Key was already used with a different request payload"
        ) from None
    return run


def _active_contact_ids(session: Session, campaign_id: str) -> set[int]:
    rows = session.exec(
        select(CampaignDispatchJob.contact_id).where(
            CampaignDispatchJob.campaign_id == campaign_id,
            CampaignDispatchJob.contact_id.is_not(None),
            CampaignDispatchJob.status.in_(ACTIVE_JOB_STATUSES),
        )
    ).all()
    return {int(row) for row in rows if row is not None}


def _add_job(
    session: Session,
    *,
    campaign: OutboundCampaign,
    contact: CampaignContact,
    run_id: str | None,
    kind: str,
    eligible_at: datetime,
    now: datetime,
) -> CampaignDispatchJob | None:
    job = CampaignDispatchJob(
        id=_new_id("cdj"),
        workspace_id=campaign.workspace_id,
        campaign_id=campaign.id,
        run_id=run_id,
        contact_id=contact.id,
        kind=kind,
        status="queued",
        attempt_count=contact.attempts,
        eligible_at=eligible_at,
        created_at=now,
        updated_at=now,
    )
    try:
        with session.begin_nested():
            session.add(job)
            session.flush()
    except IntegrityError:
        # Another worker/request already queued this contact. The partial unique
        # index is the concurrency guard; duplicate delivery is a no-op.
        if job in session:
            session.expunge(job)
        return None
    return job


def _preflight_campaign(
    session: Session,
    campaign: OutboundCampaign,
    *,
    now: datetime,
) -> None:
    if campaign.status != "running":
        raise CampaignDispatchError(
            "Campaign must be running to dial", code="campaign_not_running"
        )
    if _select_number(session, campaign) is None:
        raise CampaignDispatchError(
            "Assign an active phone number before running a campaign",
            code="phone_number_missing",
        )


def _require_license(
    session: Session, campaign: OutboundCampaign, *, action: str, now: datetime
) -> None:
    decision = evaluate_admission(session, now=now)
    if decision_allows_admission(decision):
        return
    pause_campaign(
        session,
        campaign,
        reason="license",
        now=now,
        block_pending=True,
        commit=True,
    )
    raise admission_error(decision, action=action)


def enqueue_run(
    session: Session,
    campaign: OutboundCampaign,
    *,
    limit: int,
    idempotency_key: str = "",
    requested_by: str = "",
    now: datetime | None = None,
    publish: Callable[[str, str], bool] | None = None,
) -> EnqueuedDispatch:
    """Record a batch request and queue eligible contact jobs.

    The request row is created before the response is returned. The broker is
    only a wake-up hint: recovery re-publishes queued rows after a crash.
    """

    current = now or utcnow()
    lock_campaign_admission(session, campaign.workspace_id, campaign.id)
    digest = request_hash({"action": "run", "limit": limit})
    existing = _find_run(
        session,
        campaign_id=campaign.id,
        action="run",
        idempotency_key=idempotency_key,
    )
    if existing is not None:
        if existing.request_hash != digest:
            raise CampaignIdempotencyConflict(
                "This Idempotency-Key was already used with a different request payload"
            )
        return _replayed_dispatch(existing)

    session.refresh(campaign)
    _preflight_campaign(session, campaign, now=current)
    _require_license(session, campaign, action="Run a campaign", now=current)

    contacts = session.exec(
        select(CampaignContact)
        .where(CampaignContact.campaign_id == campaign.id)
        .order_by(CampaignContact.created_at, CampaignContact.id)
    ).all()
    if not contacts:
        raise CampaignDispatchError(
            "Import contacts before running this campaign", code="contacts_missing"
        )

    run = _create_run(
        session,
        campaign=campaign,
        action="run",
        idempotency_key=idempotency_key,
        digest=digest,
        requested_by=requested_by,
        now=current,
    )
    if run.response_body:
        # A concurrent request won the idempotency insert.
        return _replayed_dispatch(run)

    active_contacts = _active_contact_ids(session, campaign.id)
    job_ids: list[str] = []
    skipped = 0
    skip_reasons: dict[str, int] = {}
    for contact in contacts:
        if contact.id in active_contacts:
            skipped += 1
            skip_reasons["already_active"] = skip_reasons.get("already_active", 0) + 1
            continue
        decision = evaluate_contact(session, campaign, contact, now=current)
        if not decision.eligible:
            if decision.reason in {"calling_window", "retry_delay"} and decision.retry_at:
                # The window and retry delay are scheduling constraints, not
                # permanent ineligibility. Queue the work now and let the worker
                # recheck immediately before the carrier request.
                eligible_at = decision.retry_at
            else:
                skipped += 1
                skip_reasons[decision.reason] = skip_reasons.get(decision.reason, 0) + 1
                if decision.reason == "dnc" and contact.status != "dnc":
                    contact.status = "dnc"
                    contact.last_outcome = "dnc"
                    contact.updated_at = current
                    session.add(contact)
                continue
        else:
            eligible_at = current
        if len(job_ids) >= limit:
            skipped += 1
            skip_reasons["limit"] = skip_reasons.get("limit", 0) + 1
            continue
        job = _add_job(
            session,
            campaign=campaign,
            contact=contact,
            run_id=run.id,
            kind="run",
            eligible_at=eligible_at,
            now=current,
        )
        if job is None:
            skipped += 1
            skip_reasons["already_active"] = skip_reasons.get("already_active", 0) + 1
            continue
        job_ids.append(job.id)

    run.status = "queued" if job_ids else "noop"
    run.response_status = 202
    run.response_body = {
        "run_id": run.id,
        "campaign_id": campaign.id,
        "action": "run",
        "status": run.status,
        "enqueued": len(job_ids),
        "skipped": skipped,
        "job_ids": job_ids,
        "skip_reasons": skip_reasons,
    }
    run.updated_at = current
    session.add(run)
    maybe_complete_campaign(session, campaign, now=current)
    session.commit()

    publisher = publish or _publish
    for job_id in job_ids:
        publisher(job_id, campaign.workspace_id)
    return EnqueuedDispatch(
        run=run,
        enqueued=len(job_ids),
        skipped=skipped,
        job_ids=job_ids,
        skip_reasons=skip_reasons,
    )


def enqueue_dial(
    session: Session,
    campaign: OutboundCampaign,
    *,
    to_number: str,
    idempotency_key: str = "",
    requested_by: str = "",
    now: datetime | None = None,
    publish: Callable[[str, str], bool] | None = None,
) -> EnqueuedDispatch:
    """Queue one explicit campaign dial, reusing an active job for the contact."""

    current = now or utcnow()
    lock_campaign_admission(session, campaign.workspace_id, campaign.id)
    phone = normalize_phone(to_number)
    digest = request_hash({"action": "dial", "to_number": phone})
    existing = _find_run(
        session,
        campaign_id=campaign.id,
        action="dial",
        idempotency_key=idempotency_key,
    )
    if existing is not None:
        if existing.request_hash != digest:
            raise CampaignIdempotencyConflict(
                "This Idempotency-Key was already used with a different request payload"
            )
        return EnqueuedDispatch(
            run=existing,
            enqueued=int(existing.response_body.get("enqueued", 0)),
            skipped=int(existing.response_body.get("skipped", 0)),
            job_ids=list(existing.response_body.get("job_ids", [])),
            replayed=True,
        )

    session.refresh(campaign)
    _preflight_campaign(session, campaign, now=current)
    if not _destination_valid(phone):
        raise CampaignDispatchError(
            "A valid destination number is required", code="destination_invalid", status_code=422
        )
    if is_on_dnc(session, phone):
        raise CampaignDispatchError(
            f"{phone} is on the do-not-call list", code="dnc", status_code=409
        )
    _require_license(session, campaign, action="Dial a campaign contact", now=current)

    contact = session.exec(
        select(CampaignContact).where(
            CampaignContact.campaign_id == campaign.id,
            CampaignContact.phone == phone,
        )
    ).first()
    if contact is None:
        contact = CampaignContact(
            campaign_id=campaign.id,
            phone=phone,
            name="",
            status="pending",
            created_at=current,
            updated_at=current,
        )
        session.add(contact)
        session.flush()
    if contact.attempts >= campaign.max_attempts:
        raise CampaignDispatchError(
            "This contact has reached the campaign attempt limit",
            code="attempt_limit",
        )
    consent_ok, consent_reason = campaign_consent(campaign, contact)
    if not consent_ok:
        raise CampaignDispatchError(
            "Explicit consent evidence is missing or withdrawn for this contact",
            code=consent_reason,
        )
    decision = evaluate_contact(session, campaign, contact, now=current)
    if not decision.eligible:
        if decision.reason in {"calling_window", "retry_delay"} and decision.retry_at:
            eligible_at = decision.retry_at
        else:
            raise CampaignDispatchError(
                "This contact is not currently eligible for a campaign dial",
                code=decision.reason or "contact_not_eligible",
            )
    else:
        eligible_at = current

    run = _create_run(
        session,
        campaign=campaign,
        action="dial",
        idempotency_key=idempotency_key,
        digest=digest,
        requested_by=requested_by,
        now=current,
    )
    if run.response_body:
        return _replayed_dispatch(run)

    active = session.exec(
        select(CampaignDispatchJob).where(
            CampaignDispatchJob.contact_id == contact.id,
            CampaignDispatchJob.status.in_(ACTIVE_JOB_STATUSES),
        )
    ).first()
    duplicate = active is not None
    job_ids: list[str] = []
    if active is None:
        job = _add_job(
            session,
            campaign=campaign,
            contact=contact,
            run_id=run.id,
            kind="dial",
            eligible_at=eligible_at,
            now=current,
        )
        if job is not None:
            job_ids.append(job.id)
    run.status = "queued" if job_ids else "noop"
    run.response_body = {
        "run_id": run.id,
        "campaign_id": campaign.id,
        "action": "dial",
        "status": run.status,
        "enqueued": len(job_ids),
        "skipped": 1 if duplicate else 0,
        "job_ids": job_ids,
        "contact_id": contact.id,
        "duplicate": duplicate,
    }
    run.updated_at = current
    session.add(run)
    session.commit()

    publisher = publish or _publish
    for job_id in job_ids:
        publisher(job_id, campaign.workspace_id)
    return EnqueuedDispatch(
        run=run,
        enqueued=len(job_ids),
        skipped=1 if duplicate else 0,
        job_ids=job_ids,
        duplicate=duplicate,
    )


# ---------------------------------------------------------------------------
# Claims, transitions and worker execution
# ---------------------------------------------------------------------------


def claim_job(
    session: Session,
    *,
    job_id: str,
    workspace_id: str,
    worker_id: str,
    now: datetime,
) -> str | None:
    """Atomically claim queued work or an expired pre-dial claim.

    A ``dialing`` job is never reclaimed. Its carrier request may already have
    happened, so recovery must mark it ambiguous instead of dialing again.
    """

    token = _new_id("claim")
    lease = now + timedelta(seconds=_settings().campaign_job_lease_seconds)
    statement = (
        update(CampaignDispatchJob)
        .where(
            CampaignDispatchJob.id == job_id,
            CampaignDispatchJob.workspace_id == workspace_id,
            or_(
                CampaignDispatchJob.status == "queued",
                (
                    (CampaignDispatchJob.status == "claimed")
                    & or_(
                        CampaignDispatchJob.lease_expires_at.is_(None),
                        CampaignDispatchJob.lease_expires_at < now,
                    )
                ),
            ),
            CampaignDispatchJob.eligible_at <= now,
        )
        .values(
            status="claimed",
            claim_token=token,
            claimed_by=worker_id[:120],
            lease_expires_at=lease,
            dispatched_at=now,
            updated_at=now,
        )
        .execution_options(synchronize_session=False)
    )
    result = session.execute(statement)
    session.commit()
    return token if result.rowcount == 1 else None


def _requeue_job(
    session: Session,
    job: CampaignDispatchJob,
    *,
    eligible_at: datetime,
    now: datetime,
    error: str = "",
) -> None:
    job.status = "queued"
    job.eligible_at = eligible_at
    job.claim_token = None
    job.claimed_by = None
    job.lease_expires_at = None
    job.pause_reason = ""
    job.last_error = error[:2000]
    job.updated_at = now
    session.add(job)


def _block_job(
    session: Session,
    job: CampaignDispatchJob,
    *,
    reason: str,
    now: datetime,
    error: str = "",
) -> None:
    job.status = "blocked"
    job.claim_token = None
    job.claimed_by = None
    job.lease_expires_at = None
    job.pause_reason = reason[:40]
    job.last_error = error[:2000]
    job.updated_at = now
    session.add(job)


def _cancel_job(
    session: Session,
    job: CampaignDispatchJob,
    *,
    reason: str,
    now: datetime,
    error: str = "",
) -> None:
    job.status = "cancelled"
    job.claim_token = None
    job.claimed_by = None
    job.lease_expires_at = None
    job.pause_reason = reason[:40]
    job.last_error = error[:2000]
    job.updated_at = now
    session.add(job)


def _release_call_reservation(call: Call | None) -> None:
    if call is None or not call.voice_reservation_id:
        return
    try:
        release_voice_reservation(call.voice_reservation_id, call.workspace_id)
    except VoiceRegistryUnavailable:
        logger.warning(
            "Campaign reservation release deferred call=%s", call.id
        )


def _hold_call_reservation(call: Call | None) -> None:
    if call is None or not call.voice_reservation_id:
        return
    try:
        extend_voice_reservation(
            call.voice_reservation_id,
            call.workspace_id,
            lease_seconds=_settings().campaign_ambiguous_hold_seconds,
        )
    except VoiceRegistryUnavailable:
        logger.warning("Campaign ambiguous hold could not be extended call=%s", call.id)


def _restore_contact_after_abort(
    contact: CampaignContact, *, error: str, retry_at: datetime | None, now: datetime
) -> None:
    contact.attempts = max(0, contact.attempts - 1)
    contact.status = "pending" if contact.attempts == 0 else "dialed"
    contact.last_outcome = error[:80]
    contact.next_attempt_at = retry_at
    contact.updated_at = now


def _abort_attempt(
    session: Session,
    *,
    job_id: str,
    attempt_id: int,
    contact_id: int,
    campaign_id: str,
    error: str,
    reason: str,
    retryable: bool,
    now: datetime,
    terminal: bool = False,
    preserve_due: bool = False,
) -> str:
    """Undo a counted attempt when there is definite evidence no dial occurred."""

    job = _locked_dispatch_job(session, job_id)
    attempt = session.exec(
        select(CampaignAttempt)
        .where(CampaignAttempt.id == attempt_id)
        .execution_options(populate_existing=True)
    ).first()
    if (
        job is None
        or attempt is None
        or job.status != "dialing"
        or job.attempt_id != attempt_id
        or attempt.status in TERMINAL_ATTEMPT_STATUSES
    ):
        # Recovery may already have cancelled this attempt and reassigned its job.
        session.rollback()
        return "cancelled"
    contact = session.get(CampaignContact, contact_id)
    campaign = session.get(OutboundCampaign, campaign_id)
    if retryable and campaign is not None:
        _refresh_paused_state(session, campaign)
    if attempt is not None and attempt.status not in TERMINAL_ATTEMPT_STATUSES:
        attempt.status = "cancelled"
        attempt.error = error[:2000]
        attempt.outcome = error[:80]
        attempt.ended_at = now
        attempt.updated_at = now
        session.add(attempt)
    if contact is not None:
        was_first_attempt = contact.attempts == 1
        retry_at = job.eligible_at if preserve_due and not was_first_attempt else None
        if retryable:
            retry_at = now + timedelta(
                seconds=_settings().campaign_capacity_retry_seconds
            )
        _restore_contact_after_abort(
            contact, error=error, retry_at=retry_at, now=now
        )
        if was_first_attempt and contact.attempts == 0 and campaign is not None:
            campaign.completed = max(0, campaign.completed - 1)
            campaign.updated_at = now
            session.add(campaign)
        session.add(contact)
    status = "blocked"
    if job is not None:
        if retryable:
            if campaign is not None and campaign.status == "paused":
                job.eligible_at = retry_at or now
                _block_job(
                    session, job, reason=campaign.pause_reason or "campaign_paused",
                    now=now, error=error,
                )
            else:
                _requeue_job(session, job, eligible_at=retry_at or now, now=now, error=error)
                status = "queued"
        elif reason in {"dnc"}:
            _cancel_job(session, job, reason=reason, now=now, error=error)
            status = "cancelled"
        elif terminal:
            job.status = "terminal"
            job.claim_token = None
            job.claimed_by = None
            job.lease_expires_at = None
            job.pause_reason = reason[:40]
            job.last_error = error[:2000]
            job.updated_at = now
            session.add(job)
            status = "terminal"
        else:
            _block_job(session, job, reason=reason, now=now, error=error)
    if campaign is not None:
        maybe_complete_campaign(session, campaign, now=now)
    session.commit()
    if status == "queued" and retry_at is not None and retry_at <= now:
        _publish(job_id, campaign.workspace_id if campaign is not None else "")
    return status


def _mark_ambiguous(
    session: Session,
    *,
    job: CampaignDispatchJob,
    attempt: CampaignAttempt,
    contact: CampaignContact,
    call: Call | None,
    error: str,
    now: datetime,
) -> None:
    session.refresh(attempt, with_for_update=True)
    if attempt.status in TERMINAL_ATTEMPT_STATUSES or (
        attempt.status == "accepted" and (call is None or call.carrier_request_state != "conflict")
    ):
        return
    attempt.status = "ambiguous"
    attempt.outcome = "Dial outcome unknown"[:80]
    attempt.error = error[:2000]
    attempt.updated_at = now
    session.add(attempt)
    job.status = "ambiguous"
    job.claim_token = None
    job.claimed_by = None
    job.lease_expires_at = None
    job.pause_reason = "ambiguous"
    job.last_error = error[:2000]
    job.updated_at = now
    session.add(job)
    contact.status = "ambiguous"
    contact.last_outcome = "Dial outcome unknown"[:80]
    contact.next_attempt_at = None
    contact.updated_at = now
    session.add(contact)
    _hold_call_reservation(call)
    session.flush()


def _account_rejection_held(session: Session, contact: CampaignContact) -> bool:
    return session.exec(
        select(CampaignAttempt.id)
        .join(Call, Call.campaign_attempt_id == CampaignAttempt.id)
        .where(
            CampaignAttempt.contact_id == contact.id,
            CampaignAttempt.campaign_id == contact.campaign_id,
            CampaignAttempt.workspace_id == contact.workspace_id,
            CampaignAttempt.status == ACCOUNT_CONFLICT_REVIEW,
            Call.workspace_id == contact.workspace_id,
            Call.carrier_request_state == ACCOUNT_REJECTION_CONFLICT,
        )
        .limit(1)
    ).first() is not None


def _hold_conflicting_account_rejection(
    session: Session,
    call: Call,
    attempt: CampaignAttempt,
    contact: CampaignContact,
    now: datetime,
) -> None:
    """A validated late receipt proves a call may exist; never release a retry."""
    # Keep the locally ended runtime and Call status untouched. Older terminal
    # attempts unrelated to a typed account reject never enter this path.
    call.carrier_request_state = ACCOUNT_REJECTION_CONFLICT
    call.outcome = "Carrier status conflicts with rejection"
    attempt.provider_call_id = call.provider_call_id
    # A review hold is not an active carrier attempt. Keep the unique active
    # slot available to any newer worker that already owns it.
    attempt.status = ACCOUNT_CONFLICT_REVIEW
    attempt.outcome = call.outcome
    attempt.error = ACCOUNT_CONFLICT_DETAIL
    attempt.updated_at = now
    session.add(call)
    session.add(attempt)
    with session.no_autoflush:
        session.execute(
            update(CampaignDispatchJob)
            .where(
                CampaignDispatchJob.workspace_id == attempt.workspace_id,
                CampaignDispatchJob.campaign_id == attempt.campaign_id,
                CampaignDispatchJob.contact_id == attempt.contact_id,
                CampaignDispatchJob.status.in_(PENDING_JOB_STATUSES),
            )
            .values(
                status="blocked",
                claim_token=None,
                claimed_by=None,
                lease_expires_at=None,
                pause_reason=ACCOUNT_CONFLICT_REASON,
                last_error=ACCOUNT_CONFLICT_DETAIL,
                updated_at=now,
            )
        )
    # A new attempt may already have crossed the dialing boundary. Preserve
    # its job/token and any terminal contact decision; only block future work.
    session.refresh(contact)
    if contact.status not in TERMINAL_CONTACT_STATUSES:
        contact.status = "ambiguous"
        contact.next_attempt_at = None
        contact.last_outcome = call.outcome
        contact.updated_at = now
        session.add(contact)


def _schedule_retry(
    session: Session,
    *,
    campaign: OutboundCampaign,
    contact: CampaignContact,
    job: CampaignDispatchJob,
    outcome: str,
    now: datetime,
    force_retry: bool = False,
) -> str | None:
    """Persist the next retry from the attempt count and configured delays."""

    if _account_rejection_held(session, contact):
        contact.status = "ambiguous"
        contact.next_attempt_at = None
        contact.updated_at = now
        session.add(contact)
        return None
    retryable = force_retry or _retryable_outcome(outcome)
    if not retryable or contact.attempts >= campaign.max_attempts:
        contact.status = "completed"
        contact.next_attempt_at = None
        contact.updated_at = now
        session.add(contact)
        return None
    delay = retry_delay_minutes(campaign, contact.attempts)
    eligible_at = now + timedelta(minutes=delay)
    contact.status = "dialed"
    contact.next_attempt_at = eligible_at
    contact.last_outcome = outcome[:80]
    contact.updated_at = now
    session.add(contact)
    next_job = _add_job(
        session,
        campaign=campaign,
        contact=contact,
        run_id=job.run_id,
        kind="retry",
        eligible_at=eligible_at,
        now=now,
    )
    if next_job is not None:
        _refresh_paused_state(session, campaign)
        if campaign.status == "paused":
            _block_job(
                session, next_job, reason=campaign.pause_reason or "campaign_paused", now=now,
            )
    return next_job.id if next_job is not None else None


def _campaign_has_contacts(session: Session, campaign: OutboundCampaign) -> bool:
    return session.exec(
        select(CampaignContact.id).where(CampaignContact.campaign_id == campaign.id).limit(1)
    ).first() is not None


def _campaign_active_dispatch(campaign: OutboundCampaign):
    return or_(
        select(CampaignDispatchJob.id).where(
            CampaignDispatchJob.campaign_id == campaign.id,
            CampaignDispatchJob.status.in_(ACTIVE_JOB_STATUSES),
        ).exists(),
        select(CampaignAttempt.id).where(
            CampaignAttempt.campaign_id == campaign.id,
            CampaignAttempt.status.in_(ACTIVE_ATTEMPT_STATUSES),
        ).exists(),
    )


def _campaign_remaining_contacts(campaign: OutboundCampaign):
    return select(CampaignContact).where(
        CampaignContact.campaign_id == campaign.id,
        CampaignContact.status.not_in(TERMINAL_CONTACT_STATUSES),
    )


def campaign_has_remaining_work(session: Session, campaign: OutboundCampaign) -> bool:
    """Persisted contacts and dispatch, not the historical attempted-contact count."""
    return bool(session.exec(select(or_(
        _campaign_active_dispatch(campaign),
        _campaign_remaining_contacts(campaign).exists(),
    ))).one())


def _only_consent_holds(session: Session, campaign: OutboundCampaign) -> bool:
    held_ids = set(session.exec(
        select(CampaignDispatchJob.contact_id).where(
            CampaignDispatchJob.campaign_id == campaign.id,
            CampaignDispatchJob.status == "blocked",
            CampaignDispatchJob.pause_reason.in_(CONSENT_HOLD_REASONS),
        )
    ))
    contacts = _campaign_remaining_contacts(campaign).execution_options(yield_per=200)
    for contact in session.exec(contacts):
        if contact.status not in {"pending", "dialed", "interrupted"} or (
            contact.status == "dialed" and contact.next_attempt_at is None
            and contact.id not in held_ids
        ):
            return False
        if contact.id not in held_ids and campaign_consent(campaign, contact)[0]:
            return False
    # A durable hold still requires explicit Resume if evidence was updated
    # before the other calls finished. Never redial from a terminal callback.
    return True


def maybe_complete_campaign(
    session: Session,
    campaign: OutboundCampaign,
    *,
    now: datetime,
    hold_consent_only: bool = True,
) -> bool:
    # Distinct terminal callbacks cannot both decide based on the other's
    # uncommitted active job. With the parent lock, the later check sees the
    # preceding callback's committed result at READ COMMITTED.
    _lock_campaign_state(session, campaign)
    if campaign.status not in {"running", "paused"} or session.exec(
        select(_campaign_active_dispatch(campaign))
    ).one():
        return False

    if session.exec(select(_campaign_remaining_contacts(campaign).exists())).one():
        if (
            hold_consent_only
            and campaign.status == "running"
            and _only_consent_holds(session, campaign)
        ):
            campaign.status = "paused"
            campaign.pause_reason = "consent_required"
            campaign.paused_at = now
            campaign.updated_at = now
            session.add(campaign)
        return False
    if not _campaign_has_contacts(session, campaign):
        return False
    campaign.status = "completed"
    campaign.updated_at = now
    session.add(campaign)
    from app.webhook_delivery import enqueue_lifecycle

    enqueue_lifecycle(
        session,
        "campaign.completed",
        f"{campaign.id}:{campaign.created_at.isoformat()}",
        {
            "campaign_id": campaign.id,
            "name": campaign.name,
            "agent_id": campaign.agent_id,
            "contacts": campaign.contacts,
            "connected": campaign.connected,
            "meetings_booked": campaign.meetings_booked,
        },
    )
    return True


def sync_attempt_for_call(
    session: Session,
    call: Call,
    *,
    received_at: datetime | None = None,
) -> str:
    """Apply carrier call state to its campaign attempt and job.

    This is safe for duplicate and reordered callbacks. Terminal attempt state is
    absorbing, so a late active callback cannot reopen it. It is also safe when a
    callback arrives before the dial response: the call row and attempt id were
    committed before the carrier request.
    """

    if not call.campaign_attempt_id:
        return "none"
    attempt = session.exec(
        select(CampaignAttempt)
        .where(CampaignAttempt.id == call.campaign_attempt_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).first()
    if attempt is None:
        # Contact deletion/retention may remove bookkeeping before a delayed
        # terminal callback. The surviving call must still release its capacity.
        if is_terminal(call.status):
            _release_call_reservation(call)
        return "missing"
    if attempt.workspace_id != call.workspace_id:
        return "mismatch"
    job = session.get(CampaignDispatchJob, attempt.job_id)
    contact = session.get(CampaignContact, attempt.contact_id)
    campaign = session.get(OutboundCampaign, attempt.campaign_id)
    now = received_at or utcnow()
    if call.carrier_request_state == ACCOUNT_REJECTION_CONFLICT:
        return "ambiguous"
    if (
        call.carrier_request_state == ACCOUNT_REJECTED
        and attempt.status == "cancelled"
        and attempt.call_id == call.id
        and call.campaign_id == attempt.campaign_id
        and call.provider_call_id
        and call.last_carrier_event_at is not None
        and contact is not None
        and contact.workspace_id == call.workspace_id
        and contact.campaign_id == attempt.campaign_id
    ):
        _hold_conflicting_account_rejection(session, call, attempt, contact, now)
        return "ambiguous"
    if attempt.status in TERMINAL_ATTEMPT_STATUSES:
        if is_terminal(call.status):
            _release_call_reservation(call)
            if campaign is not None:
                maybe_complete_campaign(session, campaign, now=now)
        return "terminal"
    if call.carrier_request_state == "conflict":
        if job is not None and contact is not None:
            _mark_ambiguous(
                session,
                job=job,
                attempt=attempt,
                contact=contact,
                call=call,
                error="Carrier identity conflict; manual reconciliation is required",
                now=now,
            )
        return "ambiguous"

    # The call row is committed before the carrier request, so its mere existence
    # is not proof that a request was sent. Only a dial response, a signed
    # callback or an operator reconciliation provides that evidence.
    carrier_evidence = bool(
        call.provider_call_id
        or call.carrier_request_state == "accepted"
        or call.last_carrier_event_at is not None
    )
    if call.status == "in_progress":
        if call.carrier_request_state == "ambiguous" or not carrier_evidence:
            return "ambiguous" if call.carrier_request_state == "ambiguous" else "pending"
        changed = False
        if attempt.status != "accepted":
            attempt.status = "accepted"
            attempt.accepted_at = attempt.accepted_at or now
            attempt.provider_call_id = call.provider_call_id or attempt.provider_call_id
            attempt.call_id = attempt.call_id or call.id
            attempt.updated_at = now
            session.add(attempt)
            changed = True
        if job is not None and job.status != "accepted":
            job.status = "accepted"
            job.claim_token = None
            job.claimed_by = None
            job.lease_expires_at = None
            job.updated_at = now
            session.add(job)
            changed = True
        if contact is not None and not (
            contact.status == "ambiguous" and _account_rejection_held(session, contact)
        ):
            contact.status = "dialed"
            contact.last_call_id = call.id
            contact.last_outcome = call.outcome[:80]
            contact.next_attempt_at = None
            contact.updated_at = now
            session.add(contact)
        return "accepted" if changed else "unchanged"

    if not is_terminal(call.status):
        return "ignored"

    attempt.status = "terminal"
    attempt.outcome = call.outcome[:80]
    attempt.ended_at = call.last_carrier_event_at or now
    attempt.provider_call_id = call.provider_call_id or attempt.provider_call_id
    attempt.call_id = attempt.call_id or call.id
    attempt.updated_at = now
    session.add(attempt)
    if job is not None:
        job.status = "terminal"
        job.claim_token = None
        job.claimed_by = None
        job.lease_expires_at = None
        job.updated_at = now
        session.add(job)
    _release_call_reservation(call)
    next_job_id: str | None = None
    if contact is not None and campaign is not None and job is not None:
        contact.last_call_id = call.id
        next_job_id = _schedule_retry(
            session,
            campaign=campaign,
            contact=contact,
            job=job,
            outcome=call.outcome,
            now=now,
        )
        maybe_complete_campaign(session, campaign, now=now)
    return "terminal" + (f":{next_job_id}" if next_job_id else "")


def _finalize_definitive_failure(
    session: Session,
    *,
    campaign: OutboundCampaign,
    contact: CampaignContact,
    job: CampaignDispatchJob,
    attempt: CampaignAttempt,
    call: Call | None,
    outcome: str,
    error: str,
    now: datetime,
    force_retry: bool = False,
) -> str | None:
    attempt.status = "terminal"
    attempt.outcome = outcome[:80]
    attempt.error = error[:2000]
    attempt.ended_at = now
    attempt.provider_call_id = (call.provider_call_id if call is not None else "") or ""
    attempt.updated_at = now
    session.add(attempt)
    job.status = "terminal"
    job.claim_token = None
    job.claimed_by = None
    job.lease_expires_at = None
    job.last_error = error[:2000]
    job.updated_at = now
    session.add(job)
    contact.last_outcome = outcome[:80]
    contact.updated_at = now
    session.add(contact)
    next_job_id = _schedule_retry(
        session,
        campaign=campaign,
        contact=contact,
        job=job,
        outcome=outcome,
        now=now,
        force_retry=force_retry,
    )
    maybe_complete_campaign(session, campaign, now=now)
    return next_job_id


def _locked_dispatch_job(session: Session, job_id: str) -> CampaignDispatchJob | None:
    return session.exec(
        select(CampaignDispatchJob)
        .where(CampaignDispatchJob.id == job_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).first()


def _observed_carrier_result(session: Session, call: Call, now: datetime) -> dict | None:
    # HTTP results can arrive after callbacks committed in another process.
    session.expire_all()
    session.refresh(call, with_for_update=True)
    if is_terminal(call.status) or call.provider_call_id or call.last_carrier_event_at:
        outcome = sync_attempt_for_call(session, call, received_at=now)
        status = "terminal" if is_terminal(call.status) else "accepted"
        session.commit()
        return {"status": status, "reason": outcome}
    return None


def process_job(
    job_id: str,
    workspace_id: str,
    *,
    engine: Engine | None = None,
    worker_id: str | None = None,
    dialer: Callable[[PreparedOutboundCall], Any] | None = None,
    now: datetime | None = None,
    publish: Callable[[str, str], bool] | None = None,
) -> dict[str, Any]:
    """Claim and process one campaign job. Repeated delivery is safe."""

    active_engine = engine or get_engine()
    current = now or utcnow()
    worker = worker_id or f"{os.getpid()}-{uuid4().hex[:8]}"
    publisher = publish or _publish

    with TenantSession(active_engine, workspace_id=workspace_id) as session:
        job = session.get(CampaignDispatchJob, job_id)
        if job is None or job.workspace_id != workspace_id:
            return {"status": "rejected", "reason": "job_not_found"}
        if job.status in TERMINAL_JOB_STATUSES:
            return {"status": job.status, "reason": "terminal"}
        if job.status in {"dialing", "accepted", "ambiguous"}:
            return {"status": job.status, "reason": "not_claimable"}
        token = claim_job(
            session,
            job_id=job_id,
            workspace_id=workspace_id,
            worker_id=worker,
            now=current,
        )
        if token is None:
            current_job = session.get(CampaignDispatchJob, job_id)
            return {
                "status": current_job.status if current_job else "missing",
                "reason": "not_claimed",
            }

        job = session.get(CampaignDispatchJob, job_id)
        campaign = session.get(OutboundCampaign, job.campaign_id) if job else None
        contact = (
            session.get(CampaignContact, job.contact_id)
            if job is not None and job.contact_id is not None
            else None
        )
        if job is None or campaign is None or contact is None:
            if job is not None:
                _cancel_job(session, job, reason="contact_missing", now=current)
                session.commit()
            return {"status": "cancelled", "reason": "contact_missing"}

        if campaign.status == "paused":
            owned = _locked_dispatch_job(session, job_id)
            if owned is None or owned.status != "claimed" or owned.claim_token != token:
                return {"status": "cancelled", "reason": "claim_invalidated"}
            job = owned
            _refresh_paused_state(session, campaign)

        if campaign.status != "running":
            if campaign.status == "paused":
                _block_job(
                    session, job, reason=campaign.pause_reason or "campaign_paused",
                    now=current, error="Campaign is paused",
                )
            else:
                _cancel_job(
                    session, job, reason="campaign_not_running",
                    now=current, error="Campaign is not running",
                )
            session.commit()
            return {"status": job.status, "reason": "campaign_not_running"}

        if contact.status in {"completed", "dnc"}:
            _cancel_job(
                session,
                job,
                reason="contact_not_eligible",
                now=current,
                error="Contact is already complete or on DNC",
            )
            session.commit()
            return {"status": "cancelled", "reason": "contact_not_eligible"}
        if contact.status in {"ambiguous", "dialing", "in_progress"}:
            _block_job(
                session,
                job,
                reason="contact_in_progress",
                now=current,
                error=(
                    "Contact has an unresolved or in-flight attempt; "
                    "reconcile it before dialing again"
                ),
            )
            session.commit()
            return {"status": "blocked", "reason": "contact_in_progress"}

        consent_ok, consent_reason = campaign_consent(campaign, contact)
        if not consent_ok:
            _block_job(
                session,
                job,
                reason=consent_reason,
                now=current,
                error="Explicit consent evidence is missing or withdrawn",
            )
            maybe_complete_campaign(session, campaign, now=current)
            session.commit()
            return {"status": "blocked", "reason": consent_reason}

        if is_on_dnc(session, contact.phone):
            contact.status = "dnc"
            contact.last_outcome = "dnc"
            contact.updated_at = current
            session.add(contact)
            _cancel_job(session, job, reason="dnc", now=current, error="Destination is on DNC")
            maybe_complete_campaign(session, campaign, now=current)
            session.commit()
            return {"status": "cancelled", "reason": "dnc"}

        if contact.attempts >= campaign.max_attempts:
            contact.status = "completed"
            contact.next_attempt_at = None
            contact.updated_at = current
            session.add(contact)
            _cancel_job(
                session, job, reason="attempt_limit", now=current, error="Attempt limit reached"
            )
            maybe_complete_campaign(session, campaign, now=current)
            session.commit()
            return {"status": "cancelled", "reason": "attempt_limit"}

        if contact.next_attempt_at is not None and _as_utc(
            contact.next_attempt_at
        ) > _as_utc(current):
            _requeue_job(
                session,
                job,
                eligible_at=contact.next_attempt_at,
                now=current,
                error="Retry delay has not elapsed",
            )
            session.commit()
            return {"status": "queued", "reason": "retry_delay"}

        if not _calling_window_open(session, campaign, current):
            _requeue_job(
                session,
                job,
                eligible_at=_next_window_open(session, campaign, current),
                now=current,
                error="Calling window is closed",
            )
            session.commit()
            return {"status": "queued", "reason": "calling_window"}

        if not _destination_valid(contact.phone):
            _cancel_job(
                session,
                job,
                reason="destination_invalid",
                now=current,
                error="Destination number is not dialable",
            )
            session.commit()
            return {"status": "cancelled", "reason": "destination_invalid"}

        decision = evaluate_admission(session, now=current)
        if not decision_allows_admission(decision):
            pause_campaign(
                session,
                campaign,
                reason="license",
                now=current,
                block_pending=True,
                commit=False,
            )
            _block_job(
                session,
                job,
                reason="license",
                now=current,
                error="License admission denied before dial",
            )
            session.commit()
            return {"status": "blocked", "reason": "license"}

        number = _select_number(session, campaign)
        if number is None:
            _block_job(
                session,
                job,
                reason="phone_number",
                now=current,
                error="No active phone number is available",
            )
            session.commit()
            return {"status": "blocked", "reason": "phone_number"}

        # Lock the claim before the campaign, matching the pause path. The
        # bulk hold may not have seen a job enqueued concurrently. A refreshed
        # campaign check at the boundary makes that job honor the pause too.
        owned = session.exec(
            select(CampaignDispatchJob)
            .where(
                CampaignDispatchJob.id == job_id,
                CampaignDispatchJob.workspace_id == workspace_id,
                CampaignDispatchJob.status == "claimed",
                CampaignDispatchJob.claim_token == token,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        ).first()
        boundary_at = now or utcnow()
        if (
            owned is None
            or owned.status != "claimed"
            or owned.claim_token != token
            or owned.lease_expires_at is None
            or _as_utc(owned.lease_expires_at) <= _as_utc(boundary_at)
        ):
            return {"status": "cancelled", "reason": "claim_invalidated"}
        job = owned
        _lock_campaign_state(session, campaign)
        if campaign.status == "paused":
            _block_job(
                session, job, reason=campaign.pause_reason or "campaign_paused",
                now=boundary_at, error="Campaign is paused",
            )
            session.commit()
            return {"status": "blocked", "reason": "campaign_not_running"}
        if campaign.status != "running":
            _cancel_job(
                session, job, reason="campaign_not_running",
                now=boundary_at, error="Campaign is not running",
            )
            session.commit()
            return {"status": "cancelled", "reason": "campaign_not_running"}

        # A signed receipt can invalidate a previously held contact between
        # the initial snapshot and this transaction's request boundary.
        session.refresh(contact, with_for_update=True)
        if contact.status in {"completed", "dnc"}:
            _cancel_job(
                session, job, reason="contact_not_eligible", now=boundary_at,
                error="Contact is already complete or on DNC",
            )
            session.commit()
            return {"status": "cancelled", "reason": "contact_not_eligible"}
        if contact.status in {"ambiguous", "dialing", "in_progress"} or _account_rejection_held(
            session, contact,
        ):
            _block_job(
                session, job, reason="contact_in_progress", now=boundary_at,
                error="Contact has unresolved carrier evidence; reconcile before dialing",
            )
            session.commit()
            return {"status": "blocked", "reason": "contact_in_progress"}

        last_attempt_number = (
            session.exec(
                select(func.max(CampaignAttempt.attempt_number)).where(
                    CampaignAttempt.contact_id == contact.id
                )
            ).one()
            or 0
        )
        # Aborted attempts keep their history row, so numbering must continue
        # from the highest persisted number rather than from the counted
        # ``contact.attempts`` value alone.
        attempt_number = max(contact.attempts, last_attempt_number) + 1
        first_counted_attempt = contact.attempts == 0
        attempt = CampaignAttempt(
            workspace_id=campaign.workspace_id,
            campaign_id=campaign.id,
            contact_id=contact.id,
            job_id=job.id,
            attempt_number=attempt_number,
            status="dialing",
            outcome="Dialing",
            dialed_at=current,
            created_at=current,
            updated_at=current,
        )
        session.add(attempt)
        session.flush()
        attempt_id = attempt.id

        # Compare-and-update ownership: a pause that blocked the job after the
        # claim must win before any attempt is counted or any carrier request is
        # possible.
        transition = (
            update(CampaignDispatchJob)
            .where(
                CampaignDispatchJob.id == job.id,
                CampaignDispatchJob.workspace_id == workspace_id,
                CampaignDispatchJob.status == "claimed",
                CampaignDispatchJob.claim_token == token,
            )
            .values(
                status="dialing",
                attempt_id=attempt_id,
                attempt_count=attempt_number,
                lease_expires_at=current
                + timedelta(seconds=_settings().campaign_job_lease_seconds),
                updated_at=current,
            )
            .execution_options(synchronize_session=False)
        )
        if session.execute(transition).rowcount != 1:
            session.rollback()
            return {"status": "cancelled", "reason": "claim_invalidated"}

        contact.attempts += 1
        contact.last_attempt_at = current
        contact.last_outcome = "dialing"
        contact.status = "dialing"
        contact.next_attempt_at = None
        contact.updated_at = current
        session.add(contact)
        if first_counted_attempt:
            # ``completed`` counts contacts that have been attempted at least
            # once. Seed campaigns carry aggregate counters without per-contact
            # rows, so increment instead of recomputing from contacts.
            campaign.completed = campaign.completed + 1
            campaign.updated_at = current
            session.add(campaign)
        session.commit()

        try:
            prepared = prepare_outbound_call(
                session,
                number=number,
                to_number=contact.phone,
                agent_id=campaign.agent_id,
                summary=(
                    f"Outbound campaign [{campaign.id}] {campaign.name}. "
                    f"Contact {contact.name or contact.phone}. "
                    f"Attempt {contact.attempts} of {campaign.max_attempts}."
                ),
                campaign_id=campaign.id,
                campaign_attempt_id=attempt_id,
                action="Dial a campaign contact",
                now=current,
            )
        except OutboundSetupError as exc:
            reason = exc.reason or exc.code
            retryable = bool(exc.retryable) or reason in _CAPACITY_REASONS
            if reason == "license":
                pause_campaign(
                    session,
                    campaign,
                    reason="license",
                    now=current,
                    block_pending=True,
                    commit=False,
                )
            status = _abort_attempt(
                session,
                job_id=job.id,
                attempt_id=attempt_id,
                contact_id=contact.id,
                campaign_id=campaign.id,
                error=exc.detail,
                reason=reason,
                retryable=retryable,
                now=current,
                terminal=reason in {"dnc", "destination_invalid"},
            )
            return {"status": status, "reason": reason, "error": exc.detail}

        # Preparation commits separately. Recovery may have invalidated this
        # worker while it was preparing the call, so fence the actual request.
        checked_at = now or utcnow()
        owned = _locked_dispatch_job(session, job_id)
        if (
            owned is None
            or owned.status != "dialing"
            or owned.claim_token != token
            or owned.attempt_id != attempt_id
            or owned.lease_expires_at is None
            or _as_utc(owned.lease_expires_at) <= _as_utc(checked_at)
        ):
            try:
                mark_call_failed(session, prepared.call, "Dispatch ownership lost before dial")
                discard_prepared_call(session, prepared, outcome="Dispatch ownership lost")
                session.commit()
            except (ObjectDeletedError, StaleDataError):
                # A concurrent purge may already have removed the prepared call
                # or its session. The ownership fence stopped the dial; there is
                # nothing left to mark, so discard the stale unit of work.
                session.rollback()
            return {"status": "cancelled", "reason": "claim_invalidated"}
        owned.lease_expires_at = checked_at + timedelta(
            seconds=_settings().campaign_job_lease_seconds
        )
        session.add(owned)
        # The call row is now committed with the attempt id. From this point a
        # crash is ambiguous, never an automatic retry.
        attempt = session.get(CampaignAttempt, attempt_id)
        contact = session.get(CampaignContact, contact.id)
        if attempt is not None:
            attempt.call_id = prepared.call.id
            attempt.provider_call_id = prepared.call.provider_call_id or ""
            attempt.updated_at = current
            session.add(attempt)
        if contact is not None:
            contact.last_call_id = prepared.call.id
            contact.updated_at = current
            session.add(contact)
        session.commit()

        active_dialer = dialer or dial_prepared_call
        try:
            result = active_dialer(prepared)
        except CarrierAmbiguousError as exc:
            observed = _observed_carrier_result(session, prepared.call, now or utcnow())
            if observed is not None:
                return observed
            mark_call_ambiguous(session, prepared.call)
            session.commit()
            _mark_ambiguous(
                session,
                job=job,
                attempt=attempt,
                contact=contact,
                call=prepared.call,
                error=str(exc),
                now=current,
            )
            session.commit()
            return {"status": "ambiguous", "reason": "carrier_ambiguous"}
        except CarrierUnavailableError as exc:
            observed = _observed_carrier_result(session, prepared.call, now or utcnow())
            if observed is not None:
                return observed
            mark_call_failed(session, prepared.call, "Carrier unavailable")
            discard_prepared_call(session, prepared, outcome="Carrier unavailable")
            session.commit()
            status = _abort_attempt(
                session,
                job_id=job.id,
                attempt_id=attempt_id,
                contact_id=contact.id,
                campaign_id=campaign.id,
                error=str(exc),
                reason="carrier_unavailable",
                retryable=False,
                now=current,
            )
            return {"status": status, "reason": "carrier_unavailable"}
        except CarrierAccountRejectedError as exc:
            failure_at = now or utcnow()
            begin_sqlite_write(session)
            observed = _observed_carrier_result(session, prepared.call, failure_at)
            if observed is not None:
                return observed
            owned = _locked_dispatch_job(session, job_id)
            if (
                owned is None
                or owned.status != "dialing"
                or owned.claim_token != token
                or owned.attempt_id != attempt_id
            ):
                # A completed or reconciled attempt belongs to the newer owner.
                # Do not use a stale receipt to rewrite it or the campaign.
                session.rollback()
                return {"status": "cancelled", "reason": "claim_invalidated"}
            pause_campaign(
                session,
                campaign,
                reason=exc.reason,
                now=failure_at,
                commit=False,
                running_only=True,
            )
            # Save the failed Call, campaign hold, and uncounted attempt
            # together, before runtime cleanup (which commits separately).
            mark_call_failed(session, prepared.call, "Carrier account rejected")
            prepared.call.carrier_request_state = ACCOUNT_REJECTED
            status = _abort_attempt(
                session,
                job_id=job_id,
                attempt_id=attempt_id,
                contact_id=contact.id,
                campaign_id=campaign.id,
                error=str(exc),
                reason=exc.reason,
                retryable=False,
                now=failure_at,
                preserve_due=True,
            )
            if status != "blocked":
                return {"status": status, "reason": "claim_invalidated"}
            begin_sqlite_write(session)
            session.refresh(prepared.call, with_for_update=True)
            if prepared.call.carrier_request_state == ACCOUNT_REJECTED:
                discard_prepared_call(session, prepared, outcome="Carrier account rejected")
            session.commit()
            return {"status": status, "reason": exc.reason}
        except CarrierRequestError as exc:
            observed = _observed_carrier_result(session, prepared.call, now or utcnow())
            if observed is not None:
                return observed
            discard_prepared_call(session, prepared, outcome="Carrier rejected call")
            mark_call_failed(session, prepared.call, "Carrier rejected call")
            session.commit()
            next_job_id = _finalize_definitive_failure(
                session,
                campaign=campaign,
                contact=contact,
                job=job,
                attempt=attempt,
                call=prepared.call,
                outcome="Carrier rejected",
                error=str(exc),
                now=current,
            )
            session.commit()
            if next_job_id and _as_utc(contact.next_attempt_at or current) <= current:
                publisher(next_job_id, campaign.workspace_id)
            return {"status": "terminal", "reason": "carrier_rejected"}
        except Exception as exc:  # noqa: BLE001 - outcome is genuinely unknown
            observed = _observed_carrier_result(session, prepared.call, now or utcnow())
            if observed is not None:
                return observed
            mark_call_ambiguous(session, prepared.call)
            session.commit()
            _mark_ambiguous(
                session,
                job=job,
                attempt=attempt,
                contact=contact,
                call=prepared.call,
                error=f"Unexpected dial failure: {type(exc).__name__}",
                now=current,
            )
            session.commit()
            return {"status": "ambiguous", "reason": "dial_exception"}

        session.expire_all()
        session.refresh(prepared.call, with_for_update=True)
        if not apply_dial_accepted(session, prepared.call, result):
            session.commit()
            _mark_ambiguous(
                session,
                job=job,
                attempt=attempt,
                contact=contact,
                call=prepared.call,
                error="Carrier identity conflict; manual reconciliation is required",
                now=current,
            )
            session.commit()
            return {"status": "ambiguous", "reason": "identity_conflict"}

        session.add(prepared.call)
        session.commit()
        outcome = sync_attempt_for_call(session, prepared.call, received_at=current)
        session.commit()
        return {"status": "accepted", "reason": outcome}


# ---------------------------------------------------------------------------
# Pause, resume and cancellation
# ---------------------------------------------------------------------------


def pause_campaign(
    session: Session,
    campaign: OutboundCampaign,
    *,
    reason: str,
    now: datetime | None = None,
    block_pending: bool = True,
    commit: bool = True,
    running_only: bool = False,
    running_guard: Callable[[Session, OutboundCampaign], bool] | None = None,
) -> dict[str, int]:
    """Hold pre-dial jobs in place, preserving their deadlines and history.

    The guarded update cannot overwrite a job that crossed the dialing boundary
    after the pause began. Explicit deletion uses cancellation instead.
    A carrier hold never overwrites a concurrent operator or automated pause.
    """

    current = now or utcnow()
    guarded = running_only or running_guard is not None
    if guarded:
        begin_sqlite_write(session)

    with (session.begin_nested() if guarded else nullcontext()) as guard:
        with session.no_autoflush:
            pending = session.execute(
                update(CampaignDispatchJob)
                .where(
                    CampaignDispatchJob.workspace_id == campaign.workspace_id,
                    CampaignDispatchJob.campaign_id == campaign.id,
                    CampaignDispatchJob.status.in_(PENDING_JOB_STATUSES),
                )
                .values(
                    status="blocked" if block_pending else "cancelled",
                    claim_token=None,
                    claimed_by=None,
                    lease_expires_at=None,
                    pause_reason=reason[:40],
                    last_error="Campaign paused",
                    updated_at=current,
                )
            )
        if guard is not None:
            # Pending job locks precede the campaign lock, as at the worker's
            # dialing boundary. Roll back provisional holds if another pause won.
            _lock_campaign_state(session, campaign)
            if campaign.status != "running" or (
                running_guard is not None and not running_guard(session, campaign)
            ):
                guard.rollback()
                return {"jobs": 0}
        campaign.status = "paused"
        campaign.pause_reason = reason[:40]
        campaign.paused_at = current
        campaign.updated_at = current
        session.add(campaign)
    if commit:
        session.commit()
    return {"jobs": pending.rowcount}


def resume_campaign(
    session: Session,
    campaign: OutboundCampaign,
    *,
    now: datetime | None = None,
    requested_by: str = "",
    publish: Callable[[str, str], bool] | None = None,
) -> dict[str, int]:
    """Re-enable eligible work without resetting its original due time."""
    current = now or utcnow()
    # Serialize repeated resumes; keep configuration changes from PATCH.
    # Resume touches only held/not-yet-dispatched rows, not active attempts.
    lock_campaign_admission(session, campaign.workspace_id, campaign.id)
    _lock_campaign_state(session, campaign)
    if campaign.status == "running":
        return {"requeued": 0, "created": 0}
    if not campaign_has_remaining_work(session, campaign) and (
        campaign.status == "completed" or _campaign_has_contacts(session, campaign)
    ):
        raise CampaignDispatchError(
            "Campaign has no remaining contacts", code="campaign_drained"
        )

    try:
        require_admission(session, action="Resume a campaign", now=current)
    except LicenseAdmissionError:
        pause_campaign(session, campaign, reason="license", now=current, commit=True)
        raise
    previous_pause_reason = campaign.pause_reason
    previous_paused_at = campaign.paused_at
    session.execute(
        update(CampaignDispatchRun)
        .where(
            CampaignDispatchRun.campaign_id == campaign.id,
            CampaignDispatchRun.workspace_id == campaign.workspace_id,
            CampaignDispatchRun.action == REFILL_RUN_ACTION,
            CampaignDispatchRun.status == "active",
        )
        .values(status="closed", updated_at=current)
    )
    campaign.status = "running"
    campaign.pause_reason = ""
    campaign.paused_at = None
    campaign.updated_at = current
    session.add(campaign)

    active_contacts = _active_contact_ids(session, campaign.id)
    active_contacts.update(
        session.exec(
            select(CampaignAttempt.contact_id).where(
                CampaignAttempt.campaign_id == campaign.id,
                CampaignAttempt.status.in_(ACTIVE_ATTEMPT_STATUSES),
            )
        )
    )
    held_jobs: dict[int, list[CampaignDispatchJob]] = {}
    for job in session.exec(
        select(CampaignDispatchJob)
        .where(
            CampaignDispatchJob.campaign_id == campaign.id,
            or_(
                CampaignDispatchJob.status == "blocked",
                # Older releases cancelled pre-dial work on manual pause.
                # Only recover an old row with no carrier attempt attached.
                (CampaignDispatchJob.status == "cancelled")
                & CampaignDispatchJob.pause_reason.in_(("manual", "operator", "campaign_paused"))
                & CampaignDispatchJob.attempt_id.is_(None),
            ),
        )
        .order_by(CampaignDispatchJob.updated_at.desc(), CampaignDispatchJob.id.desc())
    ):
        if job.contact_id is not None:
            held_jobs.setdefault(job.contact_id, []).append(job)

    contacts = session.exec(
        select(CampaignContact)
        .where(CampaignContact.campaign_id == campaign.id)
        .order_by(CampaignContact.created_at, CampaignContact.id)
    ).all()
    requeued = created = 0
    has_consent_holds = False
    has_other_work = bool(active_contacts)
    due_ids: list[str] = []
    refill_contacts: list[tuple[int, str]] = []
    limit = _settings().campaign_resume_batch_limit
    for contact in contacts:
        if contact.id in active_contacts or contact.status in TERMINAL_CONTACT_STATUSES:
            continue
        history = held_jobs.get(contact.id, []) if contact.id is not None else []
        held = history[0] if history else None
        # No deadline on an untracked dial is not proof it is safe to retry
        # or settle. Leave it unresolved rather than guessing carrier state.
        if contact.status == "dialed" and contact.next_attempt_at is None and (
            held is None or held.pause_reason == "contact_in_progress"
        ):
            has_other_work = True
            continue
        decision = evaluate_contact(session, campaign, contact, now=current, terminal_first=True)
        if not decision.eligible and decision.retry_at is None:
            if decision.terminal and decision.reason in RESUME_TERMINAL_EXCLUSIONS:
                status, outcome, error = RESUME_TERMINAL_EXCLUSIONS[decision.reason]
                contact.status = status
                contact.next_attempt_at = None
                contact.updated_at = current
                if outcome is not None:
                    contact.last_outcome = outcome
                session.add(contact)
                for job in history:
                    if job.status == "blocked":
                        _cancel_job(session, job, reason=decision.reason, now=current, error=error)
            elif decision.reason in CONSENT_HOLD_REASONS:
                has_consent_holds = True
                if held is not None and held.pause_reason != decision.reason:
                    _block_job(
                        session, held, reason=decision.reason, now=current,
                        error="Explicit consent evidence is missing or withdrawn",
                    )
            else:
                has_other_work = True
            continue
        has_other_work = True
        if held is not None:
            eligible_at = _as_utc(held.eligible_at)
            if decision.retry_at is not None:
                eligible_at = max(eligible_at, _as_utc(decision.retry_at))
            try:
                with session.begin_nested():
                    _requeue_job(
                        session, held, eligible_at=eligible_at, now=current,
                        error=f"Requeued by {requested_by or 'operator'}",
                    )
                    session.flush()
            except IntegrityError:
                # A concurrent run already activated work for this contact.
                continue
            requeued += 1
            if eligible_at <= _as_utc(current):
                due_ids.append(held.id)
        elif created < limit:
            eligible_at = decision.retry_at or current
            job = _add_job(
                session, campaign=campaign, contact=contact, run_id=None,
                kind="resume", eligible_at=eligible_at, now=current,
            )
            if job is not None:
                created += 1
                if _as_utc(eligible_at) <= _as_utc(current):
                    due_ids.append(job.id)
        elif _unattempted_refill_contact(contact) and contact.id is not None:
            # Only the untouched tail of this deliberate start is authorized.
            # The creation time fences an ID reused after deleting a contact.
            refill_contacts.append((contact.id, _as_utc(contact.created_at).isoformat()))

    if has_consent_holds and not has_other_work:
        campaign.status = "paused"
        campaign.pause_reason = "consent_required"
        campaign.paused_at = (
            previous_paused_at if previous_pause_reason == "consent_required" else current
        )
    elif not maybe_complete_campaign(session, campaign, now=current):
        campaign.start_date = campaign.start_date or current

    if (
        campaign.status == "running"
        and refill_contacts
        and _select_number(session, campaign) is not None
    ):
        # Reuse durable dispatch bookkeeping rather than an implicit permission
        # based on the campaign's status or a planning timestamp.
        marker = _create_run(
            session, campaign=campaign, action=REFILL_RUN_ACTION,
            idempotency_key="", digest="", requested_by=requested_by, now=current,
        )
        marker.status = "active"
        marker.response_body = {"contacts": refill_contacts, "cursor": 0}
        session.add(marker)

    session.commit()
    publisher = publish or _publish
    for job_id in due_ids:
        publisher(job_id, campaign.workspace_id)
    return {"requeued": requeued, "created": created}


def cancel_campaign_dispatch(
    session: Session, campaign: OutboundCampaign, *, now: datetime | None = None
) -> dict[str, int]:
    """Cancel pending work and remove dispatch history for an explicit delete."""

    current = now or utcnow()
    pause_campaign(
        session,
        campaign,
        reason="deleted",
        now=current,
        block_pending=False,
        commit=False,
    )
    attempts = session.exec(
        select(CampaignAttempt).where(CampaignAttempt.campaign_id == campaign.id)
    ).all()
    for attempt in attempts:
        session.delete(attempt)
    jobs = session.exec(
        select(CampaignDispatchJob).where(CampaignDispatchJob.campaign_id == campaign.id)
    ).all()
    for job in jobs:
        session.delete(job)
    runs = session.exec(
        select(CampaignDispatchRun).where(CampaignDispatchRun.campaign_id == campaign.id)
    ).all()
    for run in runs:
        session.delete(run)
    contacts = session.exec(
        select(CampaignContact).where(CampaignContact.campaign_id == campaign.id)
    ).all()
    for contact in contacts:
        session.delete(contact)
    session.flush()
    return {
        "attempts": len(attempts),
        "jobs": len(jobs),
        "runs": len(runs),
        "contacts": len(contacts),
    }


# ---------------------------------------------------------------------------
# Operator reconciliation
# ---------------------------------------------------------------------------


def reconcile_attempt(
    session: Session,
    attempt: CampaignAttempt,
    *,
    resolution: str,
    provider_call_id: str = "",
    note: str = "",
    actor: str = "",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Resolve an ambiguous attempt only when an operator has carrier evidence.

    ``no_call`` proves the carrier has no call for this attempt, so a retry is
    safe. ``call_placed`` attaches the carrier SID and leaves the rest of the
    lifecycle to signed callbacks. ``cancelled`` stops the contact without
    another dial.
    """

    current = now or utcnow()
    if attempt.status not in {"ambiguous", "dialing", ACCOUNT_CONFLICT_REVIEW}:
        raise CampaignDispatchError(
            "Only uncertain or carrier-review attempts can be reconciled",
            code="attempt_not_reconcilable",
        )
    begin_sqlite_write(session)
    # Carrier callbacks lock the call before updating the attempt/job. Use the
    # same order so reconciliation cannot deadlock against an arriving callback.
    call = session.exec(
        select(Call)
        .where(Call.campaign_attempt_id == attempt.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).first()
    job = _locked_dispatch_job(session, attempt.job_id)
    session.refresh(attempt)
    account_conflict = (
        attempt.status == ACCOUNT_CONFLICT_REVIEW
        and call is not None
        and call.id == attempt.call_id
        and call.carrier_request_state == ACCOUNT_REJECTION_CONFLICT
    )
    if attempt.status not in {"ambiguous", "dialing"} and not account_conflict:
        raise CampaignDispatchError(
            "Attempt was already reconciled", code="attempt_not_reconcilable"
        )
    if (
        job is not None
        and job.status == "dialing"
        and job.claim_token
        and job.lease_expires_at is not None
        and _as_utc(job.lease_expires_at) > _as_utc(current)
    ):
        raise CampaignDispatchError(
            "The dispatch worker still owns this request; wait for recovery before reconciliation",
            code="dispatch_in_progress",
        )
    contact = session.get(CampaignContact, attempt.contact_id)
    campaign = session.get(OutboundCampaign, attempt.campaign_id)
    if job is None or contact is None or campaign is None:
        raise CampaignDispatchError("Attempt relationships are missing", code="attempt_missing")

    if account_conflict:
        if resolution != "cancelled":
            raise CampaignDispatchError(
                "Signed carrier evidence exists. Review the carrier call, then cancel the hold.",
                code=ACCOUNT_CONFLICT_REASON,
            )
        other_in_flight = session.exec(
            select(CampaignDispatchJob.id)
            .where(
                CampaignDispatchJob.workspace_id == attempt.workspace_id,
                CampaignDispatchJob.campaign_id == attempt.campaign_id,
                CampaignDispatchJob.contact_id == attempt.contact_id,
                CampaignDispatchJob.status.in_(IN_FLIGHT_JOB_STATUSES),
                or_(
                    CampaignDispatchJob.id != attempt.job_id,
                    CampaignDispatchJob.attempt_id != attempt.id,
                ),
            )
            .limit(1)
        ).first()
        if other_in_flight is not None:
            raise CampaignDispatchError(
                "A different attempt is in flight; wait for its carrier outcome before resolving.",
                code="dispatch_in_progress",
            )

    attempt.reconciled_at = current
    attempt.reconciled_by = actor[:64]
    attempt.updated_at = current
    attempt.error = note[:2000]
    session.add(attempt)

    if resolution == "no_call":
        attempt.status = "terminal"
        attempt.outcome = "Reconciled: no call placed"[:80]
        attempt.ended_at = current
        _release_call_reservation(call)
        if call is not None:
            mark_call_failed(session, call, "Reconciled: no call placed")
            session.add(call)
        next_job_id = _finalize_definitive_failure(
            session,
            campaign=campaign,
            contact=contact,
            job=job,
            attempt=attempt,
            call=call,
            outcome="Reconciled: no call placed",
            error=note or "Operator confirmed no carrier call was placed",
            now=current,
            force_retry=True,
        )
        session.commit()
        if next_job_id:
            _publish(next_job_id, campaign.workspace_id)
        return {"status": "terminal", "next_job_id": next_job_id}

    if resolution == "call_placed":
        sid = provider_call_id.strip() or (call.provider_call_id if call else "")
        if not sid:
            raise CampaignDispatchError(
                "A provider call id is required to attach the existing carrier call",
                code="provider_call_id_required",
                status_code=422,
            )
        if call is not None and call.provider_call_id and call.provider_call_id != sid:
            raise CampaignDispatchError(
                "The provider call id conflicts with the recorded call",
                code="provider_identity_conflict",
            )
        attempt.status = "accepted"
        attempt.provider_call_id = sid[:120]
        attempt.accepted_at = attempt.accepted_at or current
        job.status = "accepted"
        job.claim_token = None
        job.claimed_by = None
        job.lease_expires_at = None
        job.updated_at = current
        session.add(job)
        contact.status = "dialed"
        contact.last_outcome = "Reconciled: call placed"
        contact.updated_at = current
        session.add(contact)
        if call is not None:
            call.provider_call_id = call.provider_call_id or sid
            call.carrier_request_state = "accepted"
            session.add(call)
        session.commit()
        return {"status": "accepted", "next_job_id": None}

    if resolution == "cancelled":
        attempt.status = "terminal"
        attempt.outcome = "Reconciled: cancelled"[:80]
        attempt.ended_at = current
        _release_call_reservation(call)
        if not account_conflict or job.attempt_id == attempt.id:
            job.status = "terminal"
            job.claim_token = None
            job.claimed_by = None
            job.lease_expires_at = None
            job.updated_at = current
            session.add(job)
        contact.status = "completed"
        contact.next_attempt_at = None
        contact.last_outcome = "Reconciled: cancelled"
        contact.updated_at = current
        session.add(contact)
        if call is not None:
            mark_call_failed(session, call, "Reconciled: cancelled")
            session.add(call)
        maybe_complete_campaign(session, campaign, now=current)
        session.commit()
        return {"status": "cancelled", "next_job_id": None}

    raise CampaignDispatchError(
        "resolution must be no_call, call_placed, or cancelled",
        code="invalid_resolution",
        status_code=422,
    )


# ---------------------------------------------------------------------------
# Recovery and retention
# ---------------------------------------------------------------------------


def _unattempted_refill_contact(contact: CampaignContact) -> bool:
    return (
        contact.status == "pending"
        and contact.attempts == 0
        and contact.last_call_id is None
        and contact.next_attempt_at is None
    )


def _open_refill_marker(campaign: OutboundCampaign):
    return select(CampaignDispatchRun).where(
        CampaignDispatchRun.campaign_id == campaign.id,
        CampaignDispatchRun.workspace_id == campaign.workspace_id,
        CampaignDispatchRun.action == REFILL_RUN_ACTION,
        CampaignDispatchRun.status == "active",
    )


def _refill_remaining_slots(
    session: TenantSession, campaign: OutboundCampaign, now: datetime,
) -> int:
    """Bound admitted work without consuming a slot for a scheduled future retry."""
    occupied_job = (
        CampaignDispatchJob.campaign_id == campaign.id,
        CampaignDispatchJob.status.in_(ACTIVE_JOB_STATUSES),
        or_(
            CampaignDispatchJob.status != "queued",
            CampaignDispatchJob.eligible_at <= now,
            CampaignDispatchJob.kind != "retry",
            # A retry already picked up and backed off for capacity (or other
            # pre-dial reason) is admitted work, not a dormant scheduled retry.
            CampaignDispatchJob.last_error != "",
        ),
    )
    occupied = session.exec(
        select(func.count()).select_from(CampaignDispatchJob).where(*occupied_job)
    ).one()
    # An unresolved attempt is not spare capacity even if its job is not in
    # the ordinary ready/in-flight set (for example, a manual carrier review).
    occupied += session.exec(
        select(func.count()).select_from(CampaignAttempt).where(
            CampaignAttempt.campaign_id == campaign.id,
            CampaignAttempt.status.in_((*ACTIVE_ATTEMPT_STATUSES, ACCOUNT_CONFLICT_REVIEW)),
            ~select(CampaignDispatchJob.id).where(
                *occupied_job, CampaignDispatchJob.id == CampaignAttempt.job_id,
            ).exists(),
        )
    ).one()
    return max(0, _settings().campaign_resume_batch_limit - occupied)


def _refill_one_campaign(
    session: TenantSession, workspace_id: str, campaign_id: str, marker_id: str, now: datetime,
) -> list[str]:
    # Only one sweeper or manual batch admission may calculate this campaign's
    # ready budget at a time; do not wait on a concurrent worker's parent lock.
    if not lock_campaign_admission(session, workspace_id, campaign_id, wait=False):
        return []
    campaign = session.exec(
        select(OutboundCampaign)
        .where(OutboundCampaign.id == campaign_id)
        .with_for_update(key_share=True, skip_locked=True)
    ).first()
    if campaign is None or campaign.status != "running" or campaign.pause_reason:
        return []
    marker = session.exec(
        _open_refill_marker(campaign).where(CampaignDispatchRun.id == marker_id)
    ).first()
    if marker is None:
        return []

    def license_allows() -> bool:
        return decision_allows_admission(evaluate_admission(session, now=now))

    if not license_allows():
        # Pause uses job -> campaign lock order. Drop our parent lock first;
        # fence the same refill authorization and fresh license state after
        # pause has acquired the job and parent locks in its normal order.
        session.rollback()
        begin_sqlite_write(session)
        campaign = session.get(OutboundCampaign, campaign_id)
        if campaign is not None:
            pause_campaign(
                session, campaign, reason="license", now=now, commit=False,
                running_guard=lambda _, current: (
                    session.exec(
                        _open_refill_marker(current).where(
                            CampaignDispatchRun.id == marker_id,
                        )
                    ).first() is not None
                    and not license_allows()
                ),
            )
            session.commit()
        return []

    slots = _refill_remaining_slots(session, campaign, now)
    marker.updated_at = now
    if not slots or not _calling_window_open(session, campaign, now) or (
        _select_number(session, campaign) is None
    ):
        session.commit()
        return []

    scope = marker.response_body
    refs = scope["contacts"]
    cursor = scope["cursor"]
    jobs: list[str] = []
    # Bound even a run against a very large audience with many deletions or
    # newly-ineligible contacts. A later pass resumes at the persisted cursor.
    scan_until = min(len(refs), cursor + max(100, slots))
    while cursor < scan_until and len(jobs) < slots:
        contact_id, created_at = refs[cursor]
        target = select(CampaignContact).where(
            CampaignContact.id == contact_id, CampaignContact.campaign_id == campaign.id,
        )
        contact = session.exec(target.with_for_update(key_share=True, skip_locked=True)).first()
        if contact is None:
            if session.exec(target).first() is not None:
                # A contact edit or removal holds the row now. Do not consume
                # its place in the scope; a later tick can evaluate it safely.
                break
            cursor += 1
            continue
        cursor += 1
        if not _unattempted_refill_contact(contact) or (
            _as_utc(contact.created_at).isoformat() != created_at
        ):
            continue
        has_history = session.exec(select(or_(
            select(CampaignDispatchJob.id).where(
                CampaignDispatchJob.contact_id == contact.id,
            ).exists(),
            select(CampaignAttempt.id).where(
                CampaignAttempt.contact_id == contact.id,
            ).exists(),
        ))).one()
        if has_history:
            continue
        decision = evaluate_contact(session, campaign, contact, now=now, terminal_first=True)
        if not decision.eligible:
            if decision.terminal and decision.reason in RESUME_TERMINAL_EXCLUSIONS:
                status, outcome, _ = RESUME_TERMINAL_EXCLUSIONS[decision.reason]
                contact.status = status
                if outcome is not None:
                    contact.last_outcome = outcome
                contact.updated_at = now
                session.add(contact)
            continue
        job = _add_job(
            session, campaign=campaign, contact=contact, run_id=marker.id,
            kind="refill", eligible_at=now, now=now,
        )
        if job is not None:
            jobs.append(job.id)

    marker.response_body = {**scope, "cursor": cursor}
    if cursor == len(refs):
        marker.status = "closed"
        if not jobs:
            maybe_complete_campaign(session, campaign, now=now)
    session.commit()
    return jobs


def _refill_running_campaigns(engine: Engine, now: datetime, limit: int) -> list[tuple[str, str]]:
    with Session(engine) as meta:
        active = meta.exec(
            select(OutboundCampaign.id, OutboundCampaign.workspace_id, CampaignDispatchRun.id)
            .join(
                CampaignDispatchRun,
                (CampaignDispatchRun.campaign_id == OutboundCampaign.id)
                & (CampaignDispatchRun.workspace_id == OutboundCampaign.workspace_id),
            )
            .where(
                OutboundCampaign.status == "running",
                OutboundCampaign.pause_reason == "",
                CampaignDispatchRun.action == REFILL_RUN_ACTION,
                CampaignDispatchRun.status == "active",
            )
            .order_by(CampaignDispatchRun.updated_at, CampaignDispatchRun.id)
            .limit(limit)
        ).all()
    jobs = []
    for campaign_id, workspace_id, marker_id in active:
        with TenantSession(engine, workspace_id=workspace_id) as session:
            jobs.extend(
                (job_id, workspace_id) for job_id in _refill_one_campaign(
                    session, workspace_id, campaign_id, marker_id, now,
                )
            )
    return jobs


def recover_jobs(
    engine: Engine | None = None,
    *,
    now: datetime | None = None,
    publish: Callable[[str, str], bool] | None = None,
    limit: int = 200,
) -> dict[str, int]:
    """Recover abandoned leases, refill authorized campaigns, and publish work.

    A claimed job that expired before the dialing boundary is safe to requeue. A
    dialing job is never requeued: if a call row exists, the attempt becomes
    ambiguous and waits for a callback or operator reconciliation. If no call
    row exists, the shared setup invariant proves no carrier request could have
    been sent, so the attempt is cancelled and the job is requeued.
    """

    active_engine = engine or get_engine()
    publisher = publish or _publish
    current = now or utcnow()
    settings = _settings()
    counts = {
        "requeued": 0,
        "ambiguous": 0,
        "reconciled": 0,
        "published": 0,
        "publish_failed": 0,
        "cancelled": 0,
        "refilled": 0,
    }

    with Session(active_engine) as meta:
        expired = meta.exec(
            select(CampaignDispatchJob)
            .where(
                CampaignDispatchJob.status.in_(("claimed", "dialing")),
                or_(
                    CampaignDispatchJob.lease_expires_at.is_(None),
                    CampaignDispatchJob.lease_expires_at < current,
                ),
            )
            .limit(limit)
        ).all()
        accepted_or_ambiguous = meta.exec(
            select(CampaignDispatchJob)
            .where(
                CampaignDispatchJob.status.in_(("accepted", "ambiguous")),
                CampaignDispatchJob.updated_at < current - timedelta(seconds=5),
            )
            .limit(limit)
        ).all()
        grace = timedelta(seconds=max(1, settings.campaign_dispatch_grace_seconds))
        queued = meta.exec(
            select(CampaignDispatchJob)
            .where(
                CampaignDispatchJob.status == "queued",
                CampaignDispatchJob.eligible_at <= current,
                or_(
                    CampaignDispatchJob.dispatched_at.is_(None),
                    CampaignDispatchJob.dispatched_at < current - grace,
                ),
            )
            .limit(limit)
        ).all()

    for job_id, workspace_id in [(job.id, job.workspace_id) for job in expired]:
        with TenantSession(active_engine, workspace_id=workspace_id) as session:
            job = _locked_dispatch_job(session, job_id)
            if job is None or job.status not in {"claimed", "dialing"}:
                continue
            if job.lease_expires_at is not None and _as_utc(
                job.lease_expires_at
            ) >= _as_utc(current):
                continue
            campaign = session.get(OutboundCampaign, job.campaign_id)
            if campaign is None:
                _cancel_job(session, job, reason="campaign_missing", now=current)
                session.commit()
                counts["cancelled"] += 1
                continue
            _refresh_paused_state(session, campaign)
            if job.status == "claimed":
                if campaign.status != "running":
                    if campaign.status == "paused":
                        _block_job(
                            session, job, reason=campaign.pause_reason or "campaign_paused",
                            now=current,
                        )
                    else:
                        _cancel_job(session, job, reason="campaign_not_running", now=current)
                        counts["cancelled"] += 1
                    session.commit()
                    continue
                _requeue_job(
                    session,
                    job,
                    eligible_at=max(_as_utc(job.eligible_at), _as_utc(current)),
                    now=current,
                    error="Worker stopped before the dialing boundary; requeued",
                )
                session.commit()
                counts["requeued"] += 1
                publisher(job.id, workspace_id)
                continue

            attempt = session.get(CampaignAttempt, job.attempt_id) if job.attempt_id else None
            call = (
                session.exec(
                    select(Call).where(Call.campaign_attempt_id == attempt.id)
                ).first()
                if attempt is not None
                else None
            )
            contact = (
                session.get(CampaignContact, job.contact_id)
                if job.contact_id is not None
                else None
            )
            if attempt is None or contact is None:
                _cancel_job(session, job, reason="attempt_missing", now=current)
                session.commit()
                counts["cancelled"] += 1
                continue
            if call is None:
                # No call row means prepare_outbound_call never committed, so no
                # carrier request could have been issued.
                attempt.status = "cancelled"
                attempt.error = "Worker stopped before the carrier call was persisted"
                attempt.ended_at = current
                attempt.updated_at = current
                session.add(attempt)
                _restore_contact_after_abort(
                    contact,
                    error="Worker stopped before dialing",
                    retry_at=None,
                    now=current,
                )
                session.add(contact)
                if campaign.status == "paused":
                    _block_job(
                        session, job, reason=campaign.pause_reason or "campaign_paused",
                        now=current, error="Worker stopped before the carrier call was persisted",
                    )
                    session.commit()
                else:
                    _requeue_job(
                        session,
                        job,
                        eligible_at=max(_as_utc(job.eligible_at), _as_utc(current)),
                        now=current,
                        error="Worker stopped before the carrier call was persisted; requeued",
                    )
                    session.commit()
                    counts["requeued"] += 1
                    publisher(job.id, workspace_id)
                continue
            # Release the pre-call classification lock, then follow callback
            # ordering (call before job/attempt). Recheck the lease after waiting.
            session.commit()
            session.refresh(call, with_for_update=True)
            job = _locked_dispatch_job(session, job_id)
            if (
                job is None
                or job.status != "dialing"
                or (
                    job.lease_expires_at is not None
                    and _as_utc(job.lease_expires_at) >= _as_utc(current)
                )
            ):
                continue
            session.refresh(attempt)
            session.refresh(contact)
            outcome = sync_attempt_for_call(session, call, received_at=current)
            session.commit()
            if outcome.startswith("terminal") or outcome == "accepted":
                counts["reconciled"] += 1
            else:
                _mark_ambiguous(
                    session,
                    job=job,
                    attempt=attempt,
                    contact=contact,
                    call=call,
                    error="Worker stopped during the carrier request; outcome unknown",
                    now=current,
                )
                session.commit()
                counts["ambiguous"] += 1

    for job_id, workspace_id in [
        (job.id, job.workspace_id) for job in accepted_or_ambiguous
    ]:
        with TenantSession(active_engine, workspace_id=workspace_id) as session:
            job = session.get(CampaignDispatchJob, job_id)
            if job is None or job.status not in {"accepted", "ambiguous"}:
                continue
            attempt = session.get(CampaignAttempt, job.attempt_id) if job.attempt_id else None
            if attempt is None:
                continue
            call = session.exec(
                select(Call).where(Call.campaign_attempt_id == attempt.id)
            ).first()
            if call is None:
                continue
            session.refresh(call, with_for_update=True)
            outcome = sync_attempt_for_call(session, call, received_at=current)
            session.commit()
            if outcome.startswith("terminal") or outcome == "accepted":
                counts["reconciled"] += 1

    refilled = _refill_running_campaigns(active_engine, current, limit)
    counts["refilled"] = len(refilled)
    queued_ids = [(job.id, job.workspace_id) for job in queued]
    for job_id, workspace_id in queued_ids + refilled:
        try:
            delivered = publisher(job_id, workspace_id)
        except Exception as exc:  # noqa: BLE001 - recovery keeps retrying
            logger.warning(
                "Campaign recovery publish failed job=%s error=%s",
                job_id,
                type(exc).__name__,
            )
            delivered = False
        if not delivered:
            counts["publish_failed"] += 1
            continue
        counts["published"] += 1
        with TenantSession(active_engine, workspace_id=workspace_id) as session:
            job = session.get(CampaignDispatchJob, job_id)
            if job is not None and job.status == "queued":
                job.dispatched_at = current
                job.updated_at = current
                session.add(job)
                session.commit()
    return counts


def cleanup_dispatch_records(
    session: TenantSession,
    *,
    now: datetime | None = None,
    request_retention_days: int | None = None,
    record_retention_days: int | None = None,
) -> dict[str, int]:
    """Remove expired request records and terminal job/attempt history.

    Unresolved attempts and their jobs stay until reconciled. Calls are never
    deleted by campaign retention; only dispatch bookkeeping is removed.
    """

    current = now or utcnow()
    settings = _settings()
    request_days = (
        request_retention_days
        if request_retention_days is not None
        else settings.campaign_request_retention_days
    )
    record_days = (
        record_retention_days
        if record_retention_days is not None
        else settings.campaign_record_retention_days
    )
    request_cutoff = current - timedelta(days=max(1, request_days))
    record_cutoff = current - timedelta(days=max(1, record_days))
    counts = {"runs": 0, "jobs": 0, "attempts": 0}

    begin_sqlite_write(session)
    stale_jobs = session.exec(
        select(CampaignDispatchJob).where(
            CampaignDispatchJob.status.in_(TERMINAL_JOB_STATUSES),
            CampaignDispatchJob.updated_at < record_cutoff,
            # A manual/license hold remains pending until the campaign resumes.
            or_(
                CampaignDispatchJob.status != "blocked",
                ~select(OutboundCampaign.id).where(
                    OutboundCampaign.id == CampaignDispatchJob.campaign_id,
                    OutboundCampaign.status == "paused",
                ).exists(),
            ),
            # A carrier review can remain blocked even in a running campaign.
            ~select(CampaignAttempt.id).where(
                CampaignAttempt.workspace_id == CampaignDispatchJob.workspace_id,
                CampaignAttempt.job_id == CampaignDispatchJob.id,
                CampaignAttempt.status == ACCOUNT_CONFLICT_REVIEW,
            ).exists(),
        )
        .order_by(CampaignDispatchJob.id)
        .with_for_update(skip_locked=True)
    ).all()
    job_ids = [job.id for job in stale_jobs]
    if job_ids:
        # Callbacks and reconciliation may already be locking a child. Never
        # wait on that child while holding its parent or delete the parent
        # based on a stale child state. Limit both checks to the selected tenant
        # jobs; FK key-share conflicts with the parent locks prevent new links.
        child_ids = session.exec(
            select(CampaignAttempt.id, CampaignAttempt.job_id)
            .where(CampaignAttempt.job_id.in_(job_ids))
        ).all()
        attempts = session.exec(
            select(CampaignAttempt)
            .where(CampaignAttempt.job_id.in_(job_ids))
            .order_by(CampaignAttempt.id)
            .with_for_update(skip_locked=True)
            .execution_options(populate_existing=True)
        ).all()
        locked_ids = {attempt.id for attempt in attempts}
        kept_jobs = {child.job_id for child in child_ids if child.id not in locked_ids}
        kept_jobs.update(
            attempt.job_id for attempt in attempts
            if attempt.status not in TERMINAL_ATTEMPT_STATUSES
        )
        for attempt in attempts:
            if attempt.job_id not in kept_jobs:
                session.delete(attempt)
                counts["attempts"] += 1
        # Explicitly delete children before their non-cascading parent FK.
        session.flush()
        for job in stale_jobs:
            if job.id not in kept_jobs:
                session.delete(job)
                counts["jobs"] += 1
        session.flush()

    stale_runs = session.exec(
        select(CampaignDispatchRun).where(
            CampaignDispatchRun.updated_at < request_cutoff,
            # Keep a live start's scope across long delays or recovery downtime.
            or_(
                CampaignDispatchRun.action != REFILL_RUN_ACTION,
                CampaignDispatchRun.status != "active",
                ~select(OutboundCampaign.id).where(
                    OutboundCampaign.id == CampaignDispatchRun.campaign_id,
                    OutboundCampaign.status == "running",
                ).exists(),
            ),
        )
    ).all()
    for run in stale_runs:
        session.execute(
            update(CampaignDispatchJob)
            .where(CampaignDispatchJob.run_id == run.id)
            .values(run_id=None)
            .execution_options(synchronize_session=False)
        )
        session.delete(run)
    counts["runs"] = len(stale_runs)
    session.commit()
    return counts


def dispatch_progress(session: Session, campaign: OutboundCampaign) -> dict[str, Any]:
    """Return operator-facing queue, attempt and uncertainty counts."""

    job_rows = session.exec(
        select(CampaignDispatchJob.status, func.count())
        .where(CampaignDispatchJob.campaign_id == campaign.id)
        .group_by(CampaignDispatchJob.status)
    ).all()
    job_counts = {str(row[0]): int(row[1]) for row in job_rows}
    attempt_rows = session.exec(
        select(CampaignAttempt.status, func.count())
        .where(CampaignAttempt.campaign_id == campaign.id)
        .group_by(CampaignAttempt.status)
    ).all()
    attempt_counts = {str(row[0]): int(row[1]) for row in attempt_rows}
    next_eligible = session.exec(
        select(func.min(CampaignDispatchJob.eligible_at)).where(
            CampaignDispatchJob.campaign_id == campaign.id,
            CampaignDispatchJob.status == "queued",
        )
    ).one()
    last_error = session.exec(
        select(CampaignDispatchJob.last_error)
        .where(
            CampaignDispatchJob.campaign_id == campaign.id,
            CampaignDispatchJob.last_error != "",
        )
        .order_by(CampaignDispatchJob.updated_at.desc())
        .limit(1)
    ).first()
    return {
        "queued": job_counts.get("queued", 0),
        "claimed": job_counts.get("claimed", 0),
        "dialing": job_counts.get("dialing", 0),
        "accepted": job_counts.get("accepted", 0),
        "ambiguous": job_counts.get("ambiguous", 0),
        "blocked": job_counts.get("blocked", 0),
        "terminal": job_counts.get("terminal", 0),
        "cancelled": job_counts.get("cancelled", 0),
        "attempts": attempt_counts,
        "next_eligible_at": next_eligible,
        "last_error": last_error or "",
        "pause_reason": campaign.pause_reason,
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _write_heartbeat(path: str) -> None:
    try:
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(datetime.now(UTC).isoformat())
    except OSError:
        logger.warning("Campaign recovery heartbeat could not be written path=%s", path)


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Campaign dispatch recovery, reconciliation and retention"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    recover = subparsers.add_parser("recover", help="requeue and publish pending jobs")
    recover.add_argument("--loop", action="store_true", help="run continuously")
    recover.add_argument("--interval", type=int, default=None)
    recover.add_argument(
        "--heartbeat-file",
        default="/tmp/oneone-campaign-recovery-heartbeat",
        help="file updated after each successful recovery pass",
    )
    cleanup = subparsers.add_parser("cleanup", help="delete expired dispatch records")
    cleanup.add_argument("--request-retention-days", type=int, default=None)
    cleanup.add_argument("--record-retention-days", type=int, default=None)
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    if args.command == "recover":
        interval = args.interval or _settings().campaign_recovery_interval_seconds
        while True:
            counts = recover_jobs()
            _write_heartbeat(args.heartbeat_file)
            print(json.dumps({"campaigns": counts}, sort_keys=True), flush=True)
            if not args.loop:
                return 0
            time.sleep(max(1, interval))
    if args.command == "cleanup":
        engine = get_engine()
        with Session(engine) as meta:
            workspace_ids = [workspace.id for workspace in meta.exec(select(Workspace)).all()]
        totals = {"runs": 0, "jobs": 0, "attempts": 0}
        for workspace_id in workspace_ids:
            with TenantSession(engine, workspace_id=workspace_id) as session:
                counts = cleanup_dispatch_records(
                    session,
                    request_retention_days=args.request_retention_days,
                    record_retention_days=args.record_retention_days,
                )
            for key, value in counts.items():
                totals[key] += value
        print(json.dumps({"campaign_dispatch": totals}, sort_keys=True), flush=True)
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(_main())
