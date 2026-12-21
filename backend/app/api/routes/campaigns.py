import csv
import io
import re
from typing import Annotated
from uuid import uuid4

import sqlalchemy as sa
from fastapi import (
    APIRouter,
    File,
    Form,
    Header,
    HTTPException,
    Query,
    Response,
    UploadFile,
    status,
)
from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.api.campaign_csv_limit import CsvMappedImportBodyLimitRoute, CsvPreviewBodyLimitRoute
from app.api.deps import PaginationDep, PrincipalDep, WorkspaceSessionDep
from app.auth import Principal, as_utc
from app.campaign_csv_review import (
    CsvReviewScope,
    issue_csv_review_receipt,
    verify_csv_review_receipt,
)
from app.campaign_dispatch import (
    CampaignDispatchError,
    EnqueuedDispatch,
    campaign_has_remaining_work,
    cancel_campaign_dispatch,
    dispatch_progress,
    enqueue_dial,
    enqueue_run,
    lock_campaign_admission,
    maybe_complete_campaign,
    reconcile_attempt,
)
from app.campaign_dispatch import (
    pause_campaign as pause_campaign_dispatch,
)
from app.campaign_dispatch import (
    resume_campaign as resume_campaign_dispatch,
)
from app.campaign_import_preview import (
    MAX_CSV_BYTES,
    ConsentStatus,
    CsvPreflightError,
    CsvPreflightResult,
    campaign_csv_consent,
    mapped_campaign_csv_rows,
    parse_campaign_csv_mapping,
    preview_campaign_csv,
)
from app.compliance import is_on_dnc, normalize_phone
from app.models import (
    Agent,
    Call,
    CampaignAttempt,
    CampaignContact,
    CampaignDispatchJob,
    DoNotCallEntry,
    OutboundCampaign,
    PhoneNumber,
    utcnow,
)
from app.schemas import (
    CampaignAttemptRead,
    CampaignAttemptReconcile,
    CampaignCallList,
    CampaignCallRead,
    CampaignContactBulkCreate,
    CampaignContactConsentUpdate,
    CampaignContactImportResult,
    CampaignContactList,
    CampaignContactRead,
    CampaignCreate,
    CampaignDialRequest,
    CampaignDispatchAccepted,
    CampaignDispatchJobRead,
    CampaignDispatchProgress,
    CampaignDispatchStatus,
    CampaignList,
    CampaignRead,
    CampaignRunRequest,
    CampaignStats,
    CampaignStatus,
    CampaignUpdate,
    DncEntryCreate,
    DncEntryList,
    DncEntryRead,
)
from app.services import campaign_call_filter, campaign_call_metrics

router = APIRouter(tags=["campaigns"], prefix="/campaigns")

ACTIVE_STATUSES: tuple[CampaignStatus, ...] = ("running",)


def get_campaign_or_404(session: Session, campaign_id: str) -> OutboundCampaign:
    campaign = session.get(OutboundCampaign, campaign_id)
    if campaign is None:
        raise HTTPException(
            status_code=404, detail=f"Campaign '{campaign_id}' not found"
        )
    return campaign


def agent_lookup(session: Session) -> dict[str, Agent]:
    return {agent.id: agent for agent in session.exec(select(Agent)).all()}


def validate_agent(session: Session, agent_id: str) -> Agent:
    agent = session.get(Agent, agent_id)
    if agent is None:
        raise HTTPException(status_code=422, detail=f"Unknown agent id: {agent_id}")
    return agent


def validate_window(start: int, end: int) -> None:
    if start >= end:
        raise HTTPException(
            status_code=422,
            detail="calling_window_start must be before calling_window_end",
        )


LICENSE_PAUSE_REASON = "license"


def campaign_payload(
    session: Session, campaign: OutboundCampaign, agents: dict[str, Agent]
) -> dict[str, object]:
    agent = agents.get(campaign.agent_id)
    _, connected, connect_rate, meetings = campaign_call_metrics(session, campaign.id)
    return {
        "id": campaign.id,
        "name": campaign.name,
        "agent_id": campaign.agent_id,
        "agent_name": agent.name if agent else None,
        "status": campaign.status,
        "contacts": campaign.contacts,
        "completed": campaign.completed,
        "connected": connected,
        "connect_rate": connect_rate,
        "meetings_booked": meetings,
        "start_date": campaign.start_date,
        "calling_window_start": campaign.calling_window_start,
        "calling_window_end": campaign.calling_window_end,
        "max_attempts": campaign.max_attempts,
        "retry_delays_minutes": campaign.retry_delays_minutes,
        "consent_confirmed": campaign.consent_confirmed,
        "consent_source": campaign.consent_source,
        "consent_confirmed_at": campaign.consent_confirmed_at,
        "consent_confirmed_by": campaign.consent_confirmed_by,
        "consent_withdrawn_at": campaign.consent_withdrawn_at,
        "pause_reason": campaign.pause_reason,
        "paused_at": campaign.paused_at,
        "dnc_synced_at": campaign.dnc_synced_at,
        "created_at": campaign.created_at,
        "updated_at": campaign.updated_at,
    }


def campaign_read(session: Session, campaign: OutboundCampaign) -> CampaignRead:
    return CampaignRead(
        **campaign_payload(session, campaign, agent_lookup(session))
    )


def call_payload(
    call: Call,
    numbers: dict[str, PhoneNumber],
    agents: dict[str, Agent],
) -> dict[str, object]:
    number = numbers.get(call.phone_number_id)
    agent = agents.get(call.agent_id) if call.agent_id else None
    return {
        "id": call.id,
        "phone_number": number.number if number else call.from_number,
        "agent_id": call.agent_id,
        "agent_name": agent.name if agent else None,
        "to_number": call.to_number,
        "status": call.status,
        "outcome": call.outcome,
        "sentiment": call.sentiment,
        "duration_sec": call.duration_sec,
        "cost": call.cost,
        "provider_call_id": call.provider_call_id,
        "started_at": call.started_at,
    }


def contact_payload(contact: CampaignContact) -> dict[str, object]:
    return {
        "id": contact.id,
        "campaign_id": contact.campaign_id,
        "phone": contact.phone,
        "name": contact.name,
        "status": contact.status,
        "attempts": contact.attempts,
        "last_attempt_at": contact.last_attempt_at,
        "last_call_id": contact.last_call_id,
        "last_outcome": contact.last_outcome,
        "next_attempt_at": contact.next_attempt_at,
        "consent_confirmed": contact.consent_confirmed,
        "consent_source": contact.consent_source,
        "consent_confirmed_at": contact.consent_confirmed_at,
        "consent_confirmed_by": contact.consent_confirmed_by,
        "consent_note": contact.consent_note,
        "consent_withdrawn_at": contact.consent_withdrawn_at,
        "created_at": contact.created_at,
        "updated_at": contact.updated_at,
    }


def _dispatch_http_error(exc: CampaignDispatchError) -> HTTPException:
    return HTTPException(
        status_code=exc.status_code,
        detail={"code": exc.code, "message": exc.detail},
    )


def _accepted_payload(
    session: Session, campaign: OutboundCampaign, result: EnqueuedDispatch
) -> CampaignDispatchAccepted:
    return CampaignDispatchAccepted(
        run_id=result.run.id,
        campaign_id=campaign.id,
        action=result.run.action,
        status=result.run.status,
        enqueued=result.enqueued,
        skipped=result.skipped,
        job_ids=result.job_ids,
        skip_reasons=result.skip_reasons,
        contact_id=(
            int(result.run.response_body["contact_id"])
            if result.run.response_body.get("contact_id") is not None
            else None
        ),
        duplicate=result.duplicate,
        replayed=result.replayed,
        campaign=campaign_read(session, campaign),
    )


def _attempt_payload(session: Session, attempt: CampaignAttempt) -> CampaignAttemptRead:
    contact = session.get(CampaignContact, attempt.contact_id)
    call = session.get(Call, attempt.call_id) if attempt.call_id else None
    return CampaignAttemptRead(
        id=attempt.id or 0,
        campaign_id=attempt.campaign_id,
        contact_id=attempt.contact_id,
        phone=contact.phone if contact else "",
        name=contact.name if contact else "",
        attempt_number=attempt.attempt_number,
        status=attempt.status,
        outcome=attempt.outcome,
        error=attempt.error,
        provider_call_id=attempt.provider_call_id,
        call_id=attempt.call_id,
        call_status=call.status if call else None,
        carrier_request_state=call.carrier_request_state if call else None,
        dialed_at=attempt.dialed_at,
        accepted_at=attempt.accepted_at,
        ended_at=attempt.ended_at,
        reconciled_at=attempt.reconciled_at,
        reconciled_by=attempt.reconciled_by,
    )


def _refresh_campaign_counts(session: Session, campaign: OutboundCampaign) -> None:
    contacts = session.exec(
        select(CampaignContact).where(CampaignContact.campaign_id == campaign.id)
    ).all()
    campaign.contacts = len(contacts)
    campaign.completed = sum(1 for contact in contacts if contact.attempts > 0)
    _, connected, connect_rate, meetings = campaign_call_metrics(session, campaign.id)
    campaign.connected = connected
    campaign.connect_rate = connect_rate
    campaign.meetings_booked = meetings
    campaign.updated_at = utcnow()
    maybe_complete_campaign(
        session, campaign, now=campaign.updated_at, hold_consent_only=False,
    )
    session.add(campaign)


def _import_contacts(
    session: Session,
    campaign: OutboundCampaign,
    rows: list[tuple[str, str]],
    *,
    invalid_rows: int = 0,
) -> CampaignContactImportResult:
    existing = {
        normalize_phone(contact.phone)
        for contact in session.exec(
            select(CampaignContact).where(CampaignContact.campaign_id == campaign.id)
        ).all()
    }
    dnc_numbers = {
        normalize_phone(entry.phone)
        for entry in session.exec(select(DoNotCallEntry)).all()
    }
    imported = skipped = dnc = 0
    invalid = invalid_rows
    for raw_phone, raw_name in rows:
        phone = normalize_phone(str(raw_phone or ""))
        if not 10 <= len(phone) <= 15:
            invalid += 1
            continue
        if phone in existing:
            skipped += 1
            continue
        existing.add(phone)
        on_dnc = phone in dnc_numbers
        session.add(
            CampaignContact(
                campaign_id=campaign.id,
                phone=phone,
                name=str(raw_name or "").strip()[:120],
                status="dnc" if on_dnc else "pending",
            )
        )
        imported += 1
        if on_dnc:
            dnc += 1

    session.flush()
    _refresh_campaign_counts(session, campaign)
    session.commit()
    total = session.exec(
        select(func.count())
        .select_from(CampaignContact)
        .where(CampaignContact.campaign_id == campaign.id)
    ).one()
    return CampaignContactImportResult(
        imported=imported,
        skipped=skipped,
        invalid=invalid,
        dnc=dnc,
        total=total,
    )


@router.post(
    "/{campaign_id}/contacts",
    response_model=CampaignContactImportResult,
    status_code=status.HTTP_201_CREATED,
)
def add_contacts(
    campaign_id: str,
    payload: CampaignContactBulkCreate,
    session: WorkspaceSessionDep,
) -> CampaignContactImportResult:
    campaign = get_campaign_or_404(session, campaign_id)
    return _import_contacts(
        session,
        campaign,
        [(contact.phone, contact.name) for contact in payload.contacts],
    )


@router.post(
    "/{campaign_id}/contacts/import",
    response_model=CampaignContactImportResult,
    status_code=status.HTTP_201_CREATED,
)
async def import_contacts_csv(
    campaign_id: str,
    session: WorkspaceSessionDep,
    file: Annotated[UploadFile, File()],
) -> CampaignContactImportResult:
    campaign = get_campaign_or_404(session, campaign_id)
    raw = await file.read()
    if len(raw) > 2_000_000:
        raise HTTPException(status_code=413, detail="The contact file is too large")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise HTTPException(
            status_code=422, detail="The contact file must be UTF-8 CSV"
        ) from exc
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise HTTPException(status_code=422, detail="The CSV file needs a header row")
    columns = {name.strip().lower(): name for name in reader.fieldnames if name}
    phone_key = (
        columns.get("phone") or columns.get("number") or columns.get("to_number")
    )
    if phone_key is None:
        raise HTTPException(
            status_code=422,
            detail="The CSV file needs a phone, number, or to_number column",
        )
    name_key = columns.get("name") or columns.get("full_name")
    rows = [
        (row.get(phone_key, ""), row.get(name_key, "") if name_key else "")
        for row in reader
    ]
    if not rows:
        raise HTTPException(status_code=422, detail="The CSV file has no contacts")
    if len(rows) > 5000:
        raise HTTPException(
            status_code=422, detail="Import at most 5000 contacts at a time"
        )
    return _import_contacts(session, campaign, rows)


def _csv_review_scope(campaign: OutboundCampaign, principal: Principal) -> CsvReviewScope:
    if principal.session_id is None:
        raise HTTPException(status_code=403, detail="An interactive session is required")
    return CsvReviewScope(
        workspace_id=campaign.workspace_id,
        campaign_id=campaign.id,
        # Normalize the immutable creation timestamp as returned by either DB.
        campaign_created_at=as_utc(campaign.created_at).isoformat(timespec="microseconds"),
        operator_id=principal.user.id,
        session_id=principal.session_id,
    )


def preview_campaign_csv_import(
    campaign_id: str,
    session: WorkspaceSessionDep,
    principal: PrincipalDep,
    response: Response,
    file: Annotated[UploadFile, File()],
    mapping: Annotated[str, Form()],
    review: Annotated[str | None, Form()] = None,
) -> CsvPreflightResult:
    """Inspect the CSV without importing contacts, changing consent or queuing work."""

    headers = {"Cache-Control": "no-store"}
    if principal.is_api_key:
        # Scoped keys are default-denied by the Developer API classifier.
        # This check also excludes legacy keys without classifying this POST
        # as an automation write.
        raise HTTPException(
            status_code=403, detail="An interactive session is required", headers=headers,
        )
    campaign = get_campaign_or_404(session, campaign_id)
    try:
        raw = file.file.read(MAX_CSV_BYTES + 1)
        columns = parse_campaign_csv_mapping(mapping)
        result = preview_campaign_csv(session, campaign, raw, columns)
        if review == "true":
            result.review_receipt = issue_csv_review_receipt(
                _csv_review_scope(campaign, principal), raw, columns
            )
    except CsvPreflightError as exc:
        raise HTTPException(
            status_code=exc.status_code, detail=str(exc), headers=headers,
        ) from exc
    finally:
        file.file.close()
    response.headers.update(headers)
    return result


router.add_api_route(
    "/{campaign_id}/contacts/import/preview",
    preview_campaign_csv_import,
    methods=["POST"],
    response_model=CsvPreflightResult,
    route_class_override=CsvPreviewBodyLimitRoute,
)


class MappedCsvImportResult(CampaignContactImportResult):
    campaign_consent: ConsentStatus


def import_mapped_campaign_csv(
    campaign_id: str,
    session: WorkspaceSessionDep,
    principal: PrincipalDep,
    response: Response,
    file: Annotated[UploadFile, File()],
    mapping: Annotated[str, Form()],
    confirm: Annotated[str | None, Form()] = None,
    review_receipt: Annotated[str | None, Form()] = None,
) -> MappedCsvImportResult:
    """Save a confirmed mapping, without changing consent or scheduling work."""

    headers = {"Cache-Control": "no-store"}
    try:
        if principal.is_api_key:
            raise HTTPException(status_code=403, detail="An interactive session is required")
        if confirm != "true":
            raise HTTPException(
                status_code=422, detail="Confirm the mapped import to save contacts"
            )
        campaign = get_campaign_or_404(session, campaign_id)
        raw = file.file.read(MAX_CSV_BYTES + 1)
        columns = parse_campaign_csv_mapping(mapping)
        verify_csv_review_receipt(
            review_receipt, _csv_review_scope(campaign, principal), raw, columns
        )
        rows, invalid = mapped_campaign_csv_rows(raw, columns)
        # Hold this exact generation through commit, also on SQLite where
        # SELECT FOR UPDATE is ignored. A recycled ID must not inherit imports.
        guard = session.exec(
            sa.update(OutboundCampaign)
            .where(
                OutboundCampaign.id == campaign.id,
                OutboundCampaign.workspace_id == campaign.workspace_id,
                OutboundCampaign.created_at == campaign.created_at,
            )
            .values(updated_at=OutboundCampaign.updated_at)
            .execution_options(synchronize_session=False)
        )
        if guard.rowcount != 1:
            raise HTTPException(
                status_code=409, detail="Campaign changed. Run the preview again before importing"
            )
        session.refresh(campaign)
        # Review current policy again, not the preview's receipt. Import itself
        # never grants consent; existing per-contact and dispatch checks remain.
        consent = campaign_csv_consent(campaign)
        result = _import_contacts(session, campaign, rows, invalid_rows=invalid)
    except CsvPreflightError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc), headers=headers) from exc
    except HTTPException as exc:
        exc.headers = {**(exc.headers or {}), **headers}
        raise
    finally:
        file.file.close()
    response.headers.update(headers)
    return MappedCsvImportResult(**result.model_dump(), campaign_consent=consent)


router.add_api_route(
    "/{campaign_id}/contacts/import/mapped",
    import_mapped_campaign_csv,
    methods=["POST"],
    response_model=MappedCsvImportResult,
    route_class_override=CsvMappedImportBodyLimitRoute,
    status_code=status.HTTP_201_CREATED,
)


@router.get("/{campaign_id}/contacts", response_model=CampaignContactList)
def list_contacts(
    campaign_id: str,
    session: WorkspaceSessionDep,
    pagination: PaginationDep,
    contact_status: Annotated[str | None, Query(alias="status")] = None,
) -> CampaignContactList:
    get_campaign_or_404(session, campaign_id)
    limit, offset = pagination
    filters = [CampaignContact.campaign_id == campaign_id]
    if contact_status:
        filters.append(CampaignContact.status == contact_status)
    total = session.exec(
        select(func.count()).select_from(CampaignContact).where(*filters)
    ).one()
    contacts = session.exec(
        select(CampaignContact)
        .where(*filters)
        .order_by(CampaignContact.created_at, CampaignContact.id)
        .offset(offset)
        .limit(limit)
    ).all()
    return CampaignContactList(
        items=[CampaignContactRead(**contact_payload(contact)) for contact in contacts],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.delete(
    "/{campaign_id}/contacts/{contact_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_contact(
    campaign_id: str,
    contact_id: int,
    session: WorkspaceSessionDep,
) -> Response:
    campaign = get_campaign_or_404(session, campaign_id)
    # Recovery must not insert a job after the dependent-row read below.
    # Use the separate admission lock rather than reversing worker row locks.
    lock_campaign_admission(session, campaign.workspace_id, campaign.id)
    contact = session.get(CampaignContact, contact_id)
    if contact is None or contact.campaign_id != campaign.id:
        raise HTTPException(status_code=404, detail="Contact not found")
    # Remove dependents first, including queued claims. A stale worker must
    # observe the missing job at its final request fence and abandon preparation.
    for attempt in session.exec(
        select(CampaignAttempt).where(CampaignAttempt.contact_id == contact.id)
    ).all():
        session.delete(attempt)
    session.flush()
    for job in session.exec(
        select(CampaignDispatchJob).where(CampaignDispatchJob.contact_id == contact.id)
    ).all():
        session.delete(job)
    session.flush()
    session.delete(contact)
    session.flush()
    _refresh_campaign_counts(session, campaign)
    session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{campaign_id}/contacts/{contact_id}/consent",
    response_model=CampaignContactRead,
)
def update_contact_consent(
    campaign_id: str,
    contact_id: int,
    payload: CampaignContactConsentUpdate,
    session: WorkspaceSessionDep,
    principal: PrincipalDep,
) -> CampaignContactRead:
    """Record explicit per-contact consent evidence, or withdraw it."""

    campaign = get_campaign_or_404(session, campaign_id)
    contact = session.get(CampaignContact, contact_id)
    if contact is None or contact.campaign_id != campaign.id:
        raise HTTPException(status_code=404, detail="Contact not found")
    now = utcnow()
    if payload.consent_confirmed:
        source = payload.consent_source.strip()
        if not source:
            raise HTTPException(
                status_code=422,
                detail="Consent source is required when confirming consent",
            )
        contact.consent_confirmed = True
        contact.consent_source = source[:80]
        contact.consent_confirmed_at = now
        contact.consent_confirmed_by = principal.user.email[:200]
        contact.consent_withdrawn_at = None
        contact.consent_note = payload.note[:500]
    else:
        contact.consent_confirmed = False
        contact.consent_withdrawn_at = now
        contact.consent_confirmed_by = principal.user.email[:200]
        contact.consent_note = payload.note[:500]
    contact.updated_at = now
    session.add(contact)
    session.commit()
    session.refresh(contact)
    return CampaignContactRead(**contact_payload(contact))


@router.post(
    "/{campaign_id}/run",
    response_model=CampaignDispatchAccepted,
    status_code=status.HTTP_202_ACCEPTED,
)
def run_campaign(
    campaign_id: str,
    payload: CampaignRunRequest,
    session: WorkspaceSessionDep,
    principal: PrincipalDep,
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key", max_length=128)] = "",
) -> CampaignDispatchAccepted:
    """Queue eligible contacts and return before any carrier request is made."""

    campaign = get_campaign_or_404(session, campaign_id)
    try:
        result = enqueue_run(
            session,
            campaign,
            limit=payload.limit,
            idempotency_key=idempotency_key,
            requested_by=principal.user.email,
        )
    except CampaignDispatchError as exc:
        raise _dispatch_http_error(exc) from exc
    return _accepted_payload(session, campaign, result)


@router.get("", response_model=CampaignList)
def list_campaigns(
    session: WorkspaceSessionDep,
    pagination: PaginationDep,
    campaign_status: Annotated[CampaignStatus | None, Query(alias="status")] = None,
    agent_id: Annotated[str | None, Query(max_length=64)] = None,
    q: Annotated[str | None, Query(max_length=120)] = None,
) -> CampaignList:
    limit, offset = pagination

    filters = []
    if campaign_status is not None:
        filters.append(OutboundCampaign.status == campaign_status)
    if agent_id is not None:
        filters.append(OutboundCampaign.agent_id == agent_id)
    if q and q.strip():
        term = f"%{q.strip().lower()}%"
        filters.append(
            or_(
                func.lower(OutboundCampaign.name).like(term),
                func.lower(OutboundCampaign.status).like(term),
            )
        )

    total = session.exec(
        select(func.count()).select_from(OutboundCampaign).where(*filters)
    ).one()
    campaigns = session.exec(
        select(OutboundCampaign)
        .where(*filters)
        .order_by(OutboundCampaign.created_at, OutboundCampaign.id)
        .offset(offset)
        .limit(limit)
    ).all()
    agents = agent_lookup(session)
    return CampaignList(
        items=[
            CampaignRead(**campaign_payload(session, campaign, agents))
            for campaign in campaigns
        ],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/stats", response_model=CampaignStats)
def campaign_stats(session: WorkspaceSessionDep, principal: PrincipalDep) -> CampaignStats:
    campaigns = session.exec(select(OutboundCampaign)).all()
    metrics = [campaign_call_metrics(session, campaign.id) for campaign in campaigns]
    with_calls = [metric for metric in metrics if metric[0] > 0]
    dnc_entries = session.exec(
        select(func.count()).select_from(DoNotCallEntry)
    ).one()

    return CampaignStats(
        total=len(campaigns),
        active=sum(1 for campaign in campaigns if campaign.status == "running"),
        scheduled=sum(1 for campaign in campaigns if campaign.status == "scheduled"),
        paused=sum(1 for campaign in campaigns if campaign.status == "paused"),
        draft=sum(1 for campaign in campaigns if campaign.status == "draft"),
        completed=sum(1 for campaign in campaigns if campaign.status == "completed"),
        contacts=sum(campaign.contacts for campaign in campaigns),
        reached=sum(metric[1] for metric in metrics),
        avg_connect_rate=(
            round(sum(metric[2] for metric in with_calls) / len(with_calls), 1)
            if with_calls
            else 0
        ),
        meetings_booked=sum(metric[3] for metric in metrics),
        dnc_entries=dnc_entries,
        workspace_timezone=principal.workspace.timezone,
    )


@router.post("", response_model=CampaignRead, status_code=status.HTTP_201_CREATED)
def create_campaign(
    payload: CampaignCreate,
    session: WorkspaceSessionDep,
    principal: PrincipalDep,
) -> CampaignRead:
    if principal.is_scoped_key and payload.status not in {"draft", "scheduled"}:
        raise HTTPException(
            status_code=422,
            detail="Create a draft or scheduled campaign and use /resume to start dispatch",
        )
    agent = validate_agent(session, payload.agent_id)
    validate_window(payload.calling_window_start, payload.calling_window_end)
    consent_source = payload.consent_source.strip()
    if payload.consent_confirmed and not consent_source:
        raise HTTPException(
            status_code=422,
            detail="Consent source is required when confirming calling consent",
        )

    campaign_id = payload.id or f"camp_{uuid4().hex}"
    if session.get(OutboundCampaign, campaign_id) is not None:
        raise HTTPException(
            status_code=409, detail=f"Campaign '{campaign_id}' already exists"
        )

    now = utcnow()
    campaign = OutboundCampaign(
        id=campaign_id,
        name=payload.name.strip(),
        agent_id=agent.id,
        status=payload.status,
        contacts=payload.contacts,
        start_date=payload.start_date,
        calling_window_start=payload.calling_window_start,
        calling_window_end=payload.calling_window_end,
        max_attempts=payload.max_attempts,
        retry_delays_minutes=payload.retry_delays_minutes,
        consent_confirmed=payload.consent_confirmed,
        consent_source=consent_source,
        consent_confirmed_at=now if payload.consent_confirmed else None,
        consent_confirmed_by=principal.user.email if payload.consent_confirmed else "",
        consent_withdrawn_at=None,
        dnc_synced_at=now,
    )
    session.add(campaign)
    session.commit()
    session.refresh(campaign)
    return campaign_read(session, campaign)


@router.get("/dnc", response_model=DncEntryList)
def list_dnc_entries(
    session: WorkspaceSessionDep,
    pagination: PaginationDep,
    q: Annotated[str | None, Query(max_length=120)] = None,
) -> DncEntryList:
    limit, offset = pagination
    filters = []
    if q and q.strip():
        term = f"%{q.strip().lower()}%"
        matching = [
            func.lower(DoNotCallEntry.phone).like(term),
            func.lower(DoNotCallEntry.reason).like(term),
            func.lower(DoNotCallEntry.source).like(term),
        ]
        if re.fullmatch(r"[+\d().\s-]+", q.strip()) and (phone := normalize_phone(q)):
            # A formatted phone query should still find new canonical rows.
            matching.append(DoNotCallEntry.phone.like(f"%{phone}%"))
        filters.append(or_(*matching))

    total = session.exec(
        select(func.count()).select_from(DoNotCallEntry).where(*filters)
    ).one()
    entries = session.exec(
        select(DoNotCallEntry)
        .where(*filters)
        .order_by(DoNotCallEntry.created_at.desc(), DoNotCallEntry.id.desc())
        .offset(offset)
        .limit(limit)
    ).all()
    return DncEntryList(
        items=[DncEntryRead.model_validate(entry, from_attributes=True) for entry in entries],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post("/dnc", response_model=DncEntryRead, status_code=status.HTTP_201_CREATED)
def create_dnc_entry(payload: DncEntryCreate, session: WorkspaceSessionDep) -> DncEntryRead:
    phone = normalize_phone(payload.phone)
    if not phone:
        raise HTTPException(status_code=422, detail="The phone number must contain digits")

    duplicate_detail = "This number is already on the do-not-call list"
    # Recognize legacy formatted entries without rewriting or removing them.
    if is_on_dnc(session, phone):
        raise HTTPException(status_code=409, detail=duplicate_detail)

    entry = DoNotCallEntry(
        phone=phone,
        reason=payload.reason.strip() or "Requested removal",
        source=payload.source.strip() or "Manual",
    )
    session.add(entry)
    try:
        # The existing unique (workspace_id, phone) constraint protects
        # simultaneous writes now that new entries use the same key.
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        concurrent_entry = session.exec(
            select(DoNotCallEntry.id).where(DoNotCallEntry.phone == phone)
        ).first()
        if concurrent_entry is not None:
            raise HTTPException(status_code=409, detail=duplicate_detail) from exc
        raise

    session.refresh(entry)
    return DncEntryRead.model_validate(entry, from_attributes=True)


@router.delete("/dnc/{entry_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_dnc_entry(entry_id: int, session: WorkspaceSessionDep) -> Response:
    entry = session.get(DoNotCallEntry, entry_id)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"DNC entry '{entry_id}' not found")
    session.delete(entry)
    session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/{campaign_id}", response_model=CampaignRead)
def get_campaign(campaign_id: str, session: WorkspaceSessionDep) -> CampaignRead:
    return campaign_read(session, get_campaign_or_404(session, campaign_id))


@router.patch("/{campaign_id}", response_model=CampaignRead)
def update_campaign(
    campaign_id: str,
    payload: CampaignUpdate,
    session: WorkspaceSessionDep,
    principal: PrincipalDep,
) -> CampaignRead:
    campaign = get_campaign_or_404(session, campaign_id)
    data = payload.model_dump(exclude_unset=True)
    if principal.is_scoped_key and data.get("status") is not None:
        raise HTTPException(
            status_code=422,
            detail="Use /pause or /resume to change dispatch state with an API key",
        )

    if "agent_id" in data:
        validate_agent(session, data["agent_id"])
    start = data.get("calling_window_start", campaign.calling_window_start)
    end = data.get("calling_window_end", campaign.calling_window_end)
    validate_window(start, end)

    new_status = data.pop("status", None)
    consent_confirmed = data.pop("consent_confirmed", None)
    consent_source = data.pop("consent_source", None)
    now = utcnow()
    if consent_confirmed is not None:
        if consent_confirmed:
            source = (
                consent_source
                if consent_source is not None
                else campaign.consent_source
            ).strip()
            if not source:
                raise HTTPException(
                    status_code=422,
                    detail="Consent source is required when confirming calling consent",
                )
            campaign.consent_confirmed = True
            campaign.consent_source = source[:80]
            campaign.consent_confirmed_at = now
            campaign.consent_confirmed_by = principal.user.email[:64]
            campaign.consent_withdrawn_at = None
        else:
            campaign.consent_confirmed = False
            campaign.consent_withdrawn_at = now
            campaign.consent_confirmed_by = principal.user.email[:64]
    elif consent_source is not None:
        if not campaign.consent_confirmed:
            raise HTTPException(
                status_code=422,
                detail="Confirm calling consent before recording a consent source",
            )
        campaign.consent_source = consent_source.strip()[:80]

    for field, value in data.items():
        setattr(campaign, field, value.strip() if isinstance(value, str) else value)

    if new_status == "running":
        # A direct status change must not bypass the resume gating. This also
        # requeues blocked work after an explicit license renewal; every job is
        # rechecked immediately before dialing.
        try:
            resume_campaign_dispatch(
                session, campaign, requested_by=principal.user.email, now=now
            )
        except CampaignDispatchError as exc:
            raise _dispatch_http_error(exc) from exc
    elif new_status == "paused":
        pause_campaign_dispatch(session, campaign, reason="manual", now=now)
    elif new_status is not None:
        if new_status == "completed" and campaign_has_remaining_work(session, campaign):
            raise HTTPException(status_code=409, detail="Campaign still has remaining work")
        campaign.status = new_status
        if new_status in {"draft", "scheduled"}:
            campaign.pause_reason = ""
            campaign.paused_at = None

    campaign.updated_at = now
    session.add(campaign)
    session.commit()
    session.refresh(campaign)
    return campaign_read(session, campaign)


@router.delete("/{campaign_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_campaign(campaign_id: str, session: WorkspaceSessionDep) -> Response:
    campaign = get_campaign_or_404(session, campaign_id)
    cancel_campaign_dispatch(session, campaign)
    session.delete(campaign)
    session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{campaign_id}/pause", response_model=CampaignRead)
def pause_campaign(campaign_id: str, session: WorkspaceSessionDep) -> CampaignRead:
    campaign = get_campaign_or_404(session, campaign_id)
    if campaign.status != "running":
        raise HTTPException(status_code=409, detail="Only running campaigns can be paused")
    pause_campaign_dispatch(session, campaign, reason="manual")
    session.refresh(campaign)
    return campaign_read(session, campaign)


@router.post("/{campaign_id}/resume", response_model=CampaignRead)
def resume_campaign(
    campaign_id: str, session: WorkspaceSessionDep, principal: PrincipalDep
) -> CampaignRead:
    campaign = get_campaign_or_404(session, campaign_id)
    # Resuming is an explicit, authorized action. Renewal never runs this
    # automatically; consent, DNC, destination, calling-window, attempt limits
    # and capacity are rechecked again at dispatch time.
    try:
        resume_campaign_dispatch(
            session, campaign, requested_by=principal.user.email
        )
    except CampaignDispatchError as exc:
        raise _dispatch_http_error(exc) from exc
    session.refresh(campaign)
    return campaign_read(session, campaign)


@router.post("/{campaign_id}/duplicate", response_model=CampaignRead, status_code=201)
def duplicate_campaign(campaign_id: str, session: WorkspaceSessionDep) -> CampaignRead:
    """Copy campaign settings without carrying the source audience's consent."""
    source = get_campaign_or_404(session, campaign_id)
    copy = OutboundCampaign(
        id=f"camp_{uuid4().hex}",
        name=f"{source.name} (copy)"[:120],
        agent_id=source.agent_id,
        status="draft",
        # Duplicate settings, not the source campaign's contacts.
        contacts=0,
        completed=0,
        connected=0,
        connect_rate=0,
        meetings_booked=0,
        start_date=None,
        calling_window_start=source.calling_window_start,
        calling_window_end=source.calling_window_end,
        max_attempts=source.max_attempts,
        retry_delays_minutes=source.retry_delays_minutes,
        dnc_synced_at=utcnow(),
    )
    session.add(copy)
    session.commit()
    session.refresh(copy)
    return campaign_read(session, copy)


@router.post(
    "/{campaign_id}/dial",
    response_model=CampaignDispatchAccepted,
    status_code=status.HTTP_202_ACCEPTED,
)
def dial_campaign(
    campaign_id: str,
    payload: CampaignDialRequest,
    session: WorkspaceSessionDep,
    principal: PrincipalDep,
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key", max_length=128)] = "",
) -> CampaignDispatchAccepted:
    """Record one durable dial request and return before the carrier call."""

    campaign = get_campaign_or_404(session, campaign_id)
    try:
        result = enqueue_dial(
            session,
            campaign,
            to_number=payload.to_number,
            idempotency_key=idempotency_key,
            requested_by=principal.user.email,
        )
    except CampaignDispatchError as exc:
        raise _dispatch_http_error(exc) from exc
    return _accepted_payload(session, campaign, result)


@router.get("/{campaign_id}/dispatch", response_model=CampaignDispatchStatus)
def get_campaign_dispatch(
    campaign_id: str,
    session: WorkspaceSessionDep,
    limit: int = Query(default=50, ge=1, le=200),
) -> CampaignDispatchStatus:
    campaign = get_campaign_or_404(session, campaign_id)
    jobs = session.exec(
        select(CampaignDispatchJob)
        .where(CampaignDispatchJob.campaign_id == campaign.id)
        .order_by(CampaignDispatchJob.updated_at.desc(), CampaignDispatchJob.id)
        .limit(limit)
    ).all()
    attempts = session.exec(
        select(CampaignAttempt)
        .where(CampaignAttempt.campaign_id == campaign.id)
        .order_by(CampaignAttempt.created_at.desc(), CampaignAttempt.id.desc())
        .limit(limit)
    ).all()
    return CampaignDispatchStatus(
        campaign_id=campaign.id,
        progress=CampaignDispatchProgress(**dispatch_progress(session, campaign)),
        jobs=[
            CampaignDispatchJobRead(
                id=job.id,
                contact_id=job.contact_id,
                kind=job.kind,
                status=job.status,
                attempt_count=job.attempt_count,
                eligible_at=job.eligible_at,
                dispatched_at=job.dispatched_at,
                pause_reason=job.pause_reason,
                last_error=job.last_error,
                updated_at=job.updated_at,
            )
            for job in jobs
        ],
        attempts=[_attempt_payload(session, attempt) for attempt in attempts],
    )


@router.post(
    "/{campaign_id}/attempts/{attempt_id}/reconcile",
    response_model=CampaignAttemptRead,
)
def reconcile_campaign_attempt(
    campaign_id: str,
    attempt_id: int,
    payload: CampaignAttemptReconcile,
    session: WorkspaceSessionDep,
    principal: PrincipalDep,
) -> CampaignAttemptRead:
    """Resolve an uncertain attempt only with explicit carrier evidence."""

    campaign = get_campaign_or_404(session, campaign_id)
    attempt = session.get(CampaignAttempt, attempt_id)
    if attempt is None or attempt.campaign_id != campaign.id:
        raise HTTPException(status_code=404, detail="Campaign attempt not found")
    try:
        reconcile_attempt(
            session,
            attempt,
            resolution=payload.resolution,
            provider_call_id=payload.provider_call_id,
            note=payload.note,
            actor=principal.user.email,
        )
    except CampaignDispatchError as exc:
        raise _dispatch_http_error(exc) from exc
    session.refresh(attempt)
    return _attempt_payload(session, attempt)


@router.get("/{campaign_id}/calls", response_model=CampaignCallList)
def list_campaign_calls(
    campaign_id: str, session: WorkspaceSessionDep, limit: int = Query(default=10, ge=1, le=50)
) -> CampaignCallList:
    get_campaign_or_404(session, campaign_id)
    calls = session.exec(
        select(Call)
        .where(campaign_call_filter(campaign_id))
        .order_by(Call.started_at.desc())
        .limit(limit)
    ).all()
    numbers = {number.id: number for number in session.exec(select(PhoneNumber)).all()}
    agents = agent_lookup(session)
    return CampaignCallList(
        items=[
            CampaignCallRead(**call_payload(call, numbers, agents))  # type: ignore[arg-type]
            for call in calls
        ],
        total=len(calls),
    )
