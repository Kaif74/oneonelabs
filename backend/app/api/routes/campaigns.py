import csv
import io
from datetime import UTC, datetime
from typing import Annotated
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, File, HTTPException, Query, Response, UploadFile, status
from sqlalchemy import func, or_
from sqlmodel import Session, select

from app.api.deps import PaginationDep, WorkspaceSessionDep
from app.call_control import (
    apply_dial_accepted,
    mark_call_ambiguous,
    mark_call_failed,
    mark_pending_outbound_call,
    resolve_outbound_credentials,
)
from app.carrier import (
    CarrierAmbiguousError,
    CarrierRequestError,
    CarrierUnavailableError,
    place_outbound_call,
)
from app.compliance import (
    DncViolationError,
    ensure_not_dnc,
    is_on_dnc,
    normalize_phone,
)
from app.licensing.admission import (
    admission_error,
    evaluate_admission,
    require_admission,
)
from app.licensing.verify import LicenseDecision, decision_allows_admission
from app.models import (
    Agent,
    Call,
    CampaignContact,
    DoNotCallEntry,
    OutboundCampaign,
    PhoneNumber,
    Workspace,
    utcnow,
)
from app.schemas import (
    CampaignCallList,
    CampaignCallRead,
    CampaignContactBulkCreate,
    CampaignContactImportResult,
    CampaignContactList,
    CampaignContactRead,
    CampaignCreate,
    CampaignDialRequest,
    CampaignDialResult,
    CampaignList,
    CampaignRead,
    CampaignRunRequest,
    CampaignRunResult,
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


def _pause_for_license(
    session: Session, campaign: OutboundCampaign, *, reason: str = LICENSE_PAUSE_REASON
) -> None:
    """Persist a license-related pause so queued work stays blocked."""

    campaign.status = "paused"
    campaign.pause_reason = reason[:40]
    campaign.paused_at = utcnow()
    campaign.updated_at = utcnow()
    session.add(campaign)
    session.commit()


def _require_campaign_admission(
    session: Session, campaign: OutboundCampaign, *, action: str
) -> LicenseDecision:
    """Recheck local admission before a campaign dial; pause the campaign if denied.

    The check happens immediately before the carrier request and performs no
    network I/O, so a licensing-service outage cannot admit a dial. The accepted
    decision is returned so callers persist admission evidence on the call.
    """

    decision = evaluate_admission(session)
    if not decision_allows_admission(decision):
        _pause_for_license(session, campaign)
        raise admission_error(decision, action=action)
    return decision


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
        "created_at": contact.created_at,
        "updated_at": contact.updated_at,
    }


def _current_hour(session: Session) -> int:
    workspace_id = getattr(session, "workspace_id", None)
    workspace = session.get(Workspace, workspace_id) if workspace_id else None
    timezone = workspace.timezone if workspace else "UTC"
    try:
        zone = ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError):
        zone = UTC
    return datetime.now(zone).hour


def _calling_window_open(session: Session, campaign: OutboundCampaign) -> bool:
    hour = _current_hour(session)
    return campaign.calling_window_start <= hour < campaign.calling_window_end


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
    if contacts and all(
        contact.status in {"completed", "dnc", "failed"} for contact in contacts
    ):
        campaign.status = "completed"
    campaign.updated_at = utcnow()
    session.add(campaign)


def _import_contacts(
    session: Session,
    campaign: OutboundCampaign,
    rows: list[tuple[str, str]],
) -> CampaignContactImportResult:
    existing = {
        contact.phone
        for contact in session.exec(
            select(CampaignContact).where(CampaignContact.campaign_id == campaign.id)
        ).all()
    }
    dnc_numbers = {
        normalize_phone(entry.phone)
        for entry in session.exec(select(DoNotCallEntry)).all()
    }
    imported = skipped = invalid = dnc = 0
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


def _contact_eligible(
    contact: CampaignContact, campaign: OutboundCampaign, now: datetime
) -> bool:
    if contact.status == "pending":
        return True
    if contact.status != "dialed" or contact.attempts >= campaign.max_attempts:
        return False
    if contact.last_attempt_at is None:
        return True
    delays = campaign.retry_delays_minutes or []
    delay = delays[min(contact.attempts - 1, len(delays) - 1)] if delays else 0
    last_attempt = contact.last_attempt_at
    if last_attempt.tzinfo is None:
        last_attempt = last_attempt.replace(tzinfo=UTC)
    return (now - last_attempt).total_seconds() >= delay * 60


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
    contact = session.get(CampaignContact, contact_id)
    if contact is None or contact.campaign_id != campaign.id:
        raise HTTPException(status_code=404, detail="Contact not found")
    session.delete(contact)
    session.flush()
    _refresh_campaign_counts(session, campaign)
    session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{campaign_id}/run", response_model=CampaignRunResult)
def run_campaign(
    campaign_id: str,
    payload: CampaignRunRequest,
    session: WorkspaceSessionDep,
) -> CampaignRunResult:
    campaign = get_campaign_or_404(session, campaign_id)
    if campaign.status != "running":
        raise HTTPException(status_code=409, detail="Campaign must be running to dial")
    if not campaign.consent_confirmed:
        raise HTTPException(
            status_code=409,
            detail="Confirm calling consent before dialing this campaign",
        )
    if not _calling_window_open(session, campaign):
        raise HTTPException(
            status_code=409,
            detail=(
                "The calling window is closed. Dialing is allowed between "
                f"{campaign.calling_window_start}:00 and {campaign.calling_window_end}:00."
            ),
        )
    _require_campaign_admission(session, campaign, action="Run a campaign")

    contacts = session.exec(
        select(CampaignContact).where(CampaignContact.campaign_id == campaign.id)
    ).all()
    if not contacts:
        raise HTTPException(
            status_code=409,
            detail="Import contacts before running this campaign",
        )

    number = session.exec(
        select(PhoneNumber)
        .where(PhoneNumber.status == "active", PhoneNumber.agent_id == campaign.agent_id)
        .order_by(PhoneNumber.id)
    ).first()
    if number is None:
        number = session.exec(
            select(PhoneNumber).where(PhoneNumber.status == "active").order_by(PhoneNumber.id)
        ).first()
    if number is None:
        raise HTTPException(
            status_code=409,
            detail="Assign an active phone number before running a campaign",
        )

    now = utcnow()
    eligible = [
        contact
        for contact in contacts
        if _contact_eligible(contact, campaign, now)
    ][: payload.limit]
    dialed = skipped = failed = 0
    errors: list[str] = []
    calls: list[CampaignCallRead] = []
    error_status = status.HTTP_409_CONFLICT
    agents = agent_lookup(session)

    for contact in eligible:
        if is_on_dnc(session, contact.phone):
            contact.status = "dnc"
            contact.updated_at = now
            session.add(contact)
            skipped += 1
            continue
        credentials = None
        if number.provider == "Twilio":
            try:
                credentials = resolve_outbound_credentials(session, number)
            except CarrierUnavailableError as exc:
                failed += 1
                errors.append(str(exc))
                error_status = status.HTTP_409_CONFLICT
                break
        # Persist the call before dialing so an early status callback can be
        # reconciled by ``call_id`` instead of being dropped.
        contact_admission = _require_campaign_admission(
            session, campaign, action="Dial a campaign contact"
        )
        call = mark_pending_outbound_call(
            session,
            number,
            to_number=contact.phone,
            agent_id=campaign.agent_id,
            summary=(
                f"Outbound campaign [{campaign.id}] {campaign.name}. "
                f"Contact {contact.name or contact.phone}."
            ),
            account_sid=credentials.account_sid if credentials is not None else "",
            admission_entitlement_id=contact_admission.entitlement_id,
            admission_expires_at=contact_admission.expires_at,
            admission_checked_at=utcnow(),
        )
        session.commit()
        try:
            result = place_outbound_call(
                number,
                contact.phone,
                agent_id=campaign.agent_id,
                credentials=credentials,
                call_id=call.id,
            )
        except CarrierUnavailableError as exc:
            session.delete(call)
            session.commit()
            failed += 1
            errors.append(str(exc))
            error_status = status.HTTP_409_CONFLICT
            break
        except CarrierAmbiguousError as exc:
            mark_call_ambiguous(session, call)
            session.commit()
            failed += 1
            errors.append(
                f"{exc}. Reference call {call.id}; do not redial automatically."
            )
            error_status = status.HTTP_502_BAD_GATEWAY
            break
        except CarrierRequestError as exc:
            mark_call_failed(session, call, "Carrier rejected call")
            session.commit()
            failed += 1
            errors.append(str(exc))
            error_status = status.HTTP_502_BAD_GATEWAY
            break
        if not apply_dial_accepted(session, call, result):
            session.commit()
            failed += 1
            errors.append(
                f"Carrier identity conflict for call {call.id}; "
                "manual reconciliation is required."
            )
            error_status = status.HTTP_502_BAD_GATEWAY
            break

        contact.attempts += 1
        contact.last_attempt_at = now
        contact.last_call_id = call.id
        contact.status = (
            "completed" if contact.attempts >= campaign.max_attempts else "dialed"
        )
        contact.updated_at = now
        session.add(contact)
        dialed += 1
        calls.append(
            CampaignCallRead(
                **call_payload(call, {number.id: number}, agents)  # type: ignore[arg-type]
            )
        )
        _refresh_campaign_counts(session, campaign)
        session.commit()

    _refresh_campaign_counts(session, campaign)
    session.commit()
    session.refresh(campaign)

    if dialed == 0 and errors:
        raise HTTPException(status_code=error_status, detail=errors[0])

    if campaign.status == "completed":
        from app.webhooks import emit_event

        emit_event(
            session,
            "campaign.completed",
            {
                "campaign_id": campaign.id,
                "name": campaign.name,
                "agent_id": campaign.agent_id,
                "contacts": campaign.contacts,
                "connected": campaign.connected,
                "meetings_booked": campaign.meetings_booked,
            },
        )

    return CampaignRunResult(
        campaign=campaign_read(session, campaign),
        dialed=dialed,
        skipped=skipped,
        failed=failed,
        errors=errors,
        calls=calls,
    )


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
def campaign_stats(session: WorkspaceSessionDep) -> CampaignStats:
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
    )


@router.post("", response_model=CampaignRead, status_code=status.HTTP_201_CREATED)
def create_campaign(payload: CampaignCreate, session: WorkspaceSessionDep) -> CampaignRead:
    agent = validate_agent(session, payload.agent_id)
    validate_window(payload.calling_window_start, payload.calling_window_end)

    campaign_id = payload.id or f"camp_{uuid4().hex}"
    if session.get(OutboundCampaign, campaign_id) is not None:
        raise HTTPException(
            status_code=409, detail=f"Campaign '{campaign_id}' already exists"
        )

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
        dnc_synced_at=utcnow(),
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
        filters.append(
            or_(
                func.lower(DoNotCallEntry.phone).like(term),
                func.lower(DoNotCallEntry.reason).like(term),
                func.lower(DoNotCallEntry.source).like(term),
            )
        )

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
    phone = payload.phone.strip()
    existing = session.exec(
        select(DoNotCallEntry).where(func.lower(DoNotCallEntry.phone) == phone.lower())
    ).first()
    if existing is not None:
        raise HTTPException(status_code=409, detail=f"'{phone}' is already on the DNC list")

    entry = DoNotCallEntry(
        phone=phone,
        reason=payload.reason.strip() or "Requested removal",
        source=payload.source.strip() or "Manual",
    )
    session.add(entry)
    session.commit()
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
    campaign_id: str, payload: CampaignUpdate, session: WorkspaceSessionDep
) -> CampaignRead:
    campaign = get_campaign_or_404(session, campaign_id)
    data = payload.model_dump(exclude_unset=True)

    if "agent_id" in data:
        validate_agent(session, data["agent_id"])
    start = data.get("calling_window_start", campaign.calling_window_start)
    end = data.get("calling_window_end", campaign.calling_window_end)
    validate_window(start, end)

    for field, value in data.items():
        setattr(campaign, field, value.strip() if isinstance(value, str) else value)

    if "status" in data:
        # A direct status change must not bypass the resume gating: starting a
        # campaign requires admission, and pausing records a manual reason so a
        # license pause is distinguishable. Consent/DNC/window are rechecked at
        # dispatch time.
        if data["status"] == "running":
            require_admission(session, action="Resume a campaign")
            campaign.pause_reason = ""
            campaign.paused_at = None
        elif data["status"] == "paused":
            campaign.pause_reason = "manual"
            campaign.paused_at = utcnow()

    if campaign.completed >= campaign.contacts and campaign.contacts > 0:
        campaign.status = "completed"
    campaign.updated_at = utcnow()
    session.add(campaign)
    session.commit()
    session.refresh(campaign)
    return campaign_read(session, campaign)


@router.delete("/{campaign_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_campaign(campaign_id: str, session: WorkspaceSessionDep) -> Response:
    campaign = get_campaign_or_404(session, campaign_id)
    session.delete(campaign)
    session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{campaign_id}/pause", response_model=CampaignRead)
def pause_campaign(campaign_id: str, session: WorkspaceSessionDep) -> CampaignRead:
    campaign = get_campaign_or_404(session, campaign_id)
    if campaign.status != "running":
        raise HTTPException(status_code=409, detail="Only running campaigns can be paused")
    campaign.status = "paused"
    campaign.pause_reason = "manual"
    campaign.paused_at = utcnow()
    campaign.updated_at = utcnow()
    session.add(campaign)
    session.commit()
    session.refresh(campaign)
    return campaign_read(session, campaign)


@router.post("/{campaign_id}/resume", response_model=CampaignRead)
def resume_campaign(campaign_id: str, session: WorkspaceSessionDep) -> CampaignRead:
    campaign = get_campaign_or_404(session, campaign_id)
    if campaign.status not in ("paused", "scheduled", "draft"):
        raise HTTPException(
            status_code=409, detail="Only paused, scheduled, or draft campaigns can start"
        )
    if campaign.completed >= campaign.contacts and campaign.contacts > 0:
        raise HTTPException(status_code=409, detail="Campaign has no remaining contacts")
    # Resuming is an explicit, authorized action. Renewal never runs this
    # automatically; consent, DNC, destination, calling-window and capacity are
    # rechecked again at dispatch time.
    require_admission(session, action="Resume a campaign")
    campaign.status = "running"
    campaign.pause_reason = ""
    campaign.paused_at = None
    campaign.start_date = campaign.start_date or utcnow()
    campaign.updated_at = utcnow()
    session.add(campaign)
    session.commit()
    session.refresh(campaign)
    return campaign_read(session, campaign)


@router.post("/{campaign_id}/duplicate", response_model=CampaignRead, status_code=201)
def duplicate_campaign(campaign_id: str, session: WorkspaceSessionDep) -> CampaignRead:
    source = get_campaign_or_404(session, campaign_id)
    copy = OutboundCampaign(
        id=f"camp_{uuid4().hex}",
        name=f"{source.name} (copy)"[:120],
        agent_id=source.agent_id,
        status="draft",
        contacts=source.contacts,
        completed=0,
        connected=0,
        connect_rate=0,
        meetings_booked=0,
        start_date=None,
        calling_window_start=source.calling_window_start,
        calling_window_end=source.calling_window_end,
        max_attempts=source.max_attempts,
        retry_delays_minutes=source.retry_delays_minutes,
        consent_confirmed=source.consent_confirmed,
        dnc_synced_at=utcnow(),
    )
    session.add(copy)
    session.commit()
    session.refresh(copy)
    return campaign_read(session, copy)


@router.post("/{campaign_id}/dial", response_model=CampaignDialResult)
def dial_campaign(
    campaign_id: str,
    payload: CampaignDialRequest,
    session: WorkspaceSessionDep,
) -> CampaignDialResult:
    campaign = get_campaign_or_404(session, campaign_id)
    if campaign.status != "running":
        raise HTTPException(status_code=409, detail="Campaign must be running to dial")
    if campaign.completed >= campaign.contacts:
        campaign.status = "completed"
        campaign.updated_at = utcnow()
        session.add(campaign)
        session.commit()
        raise HTTPException(status_code=409, detail="Campaign has no remaining contacts")
    if not campaign.consent_confirmed:
        raise HTTPException(
            status_code=409,
            detail="Confirm calling consent before dialing this campaign",
        )

    number = session.exec(
        select(PhoneNumber)
        .where(PhoneNumber.status == "active", PhoneNumber.agent_id == campaign.agent_id)
        .order_by(PhoneNumber.id)
    ).first()
    if number is None:
        number = session.exec(
            select(PhoneNumber).where(PhoneNumber.status == "active").order_by(PhoneNumber.id)
        ).first()
    if number is None:
        raise HTTPException(
            status_code=409,
            detail="Assign an active phone number before dialing a campaign",
        )

    try:
        ensure_not_dnc(session, payload.to_number)
    except DncViolationError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    credentials = None
    if number.provider == "Twilio":
        try:
            credentials = resolve_outbound_credentials(session, number)
        except CarrierUnavailableError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    now = utcnow()
    admission = _require_campaign_admission(
        session, campaign, action="Dial a campaign contact"
    )
    # Persist the call before dialing so an early status callback reconciles by
    # ``call_id``. An ambiguous dial failure must not be retried automatically.
    call = mark_pending_outbound_call(
        session,
        number,
        to_number=payload.to_number,
        agent_id=campaign.agent_id,
        summary=(
            f"Outbound campaign [{campaign.id}] {campaign.name}. "
            f"Attempt {campaign.completed + 1} of {campaign.contacts}."
        ),
        account_sid=credentials.account_sid if credentials is not None else "",
        admission_entitlement_id=admission.entitlement_id,
        admission_expires_at=admission.expires_at,
        admission_checked_at=now,
    )
    session.commit()
    try:
        result = place_outbound_call(
            number,
            payload.to_number,
            agent_id=campaign.agent_id,
            credentials=credentials,
            call_id=call.id,
        )
    except CarrierUnavailableError as exc:
        session.delete(call)
        session.commit()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except CarrierAmbiguousError as exc:
        mark_call_ambiguous(session, call)
        session.commit()
        raise HTTPException(
            status_code=502,
            detail=f"{exc}. Reference call {call.id}; do not redial automatically.",
        ) from exc
    except CarrierRequestError as exc:
        mark_call_failed(session, call, "Carrier rejected call")
        session.commit()
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    if not apply_dial_accepted(session, call, result):
        session.commit()
        raise HTTPException(
            status_code=502,
            detail=(
                f"Carrier identity conflict for call {call.id}; "
                "manual reconciliation is required."
            ),
        )

    campaign.completed += 1
    if campaign.completed >= campaign.contacts:
        campaign.status = "completed"
    campaign.updated_at = now
    session.add(campaign)
    session.commit()
    session.refresh(campaign)
    session.refresh(call)
    if campaign.status == "completed":
        from app.webhooks import emit_event

        emit_event(
            session,
            "campaign.completed",
            {
                "campaign_id": campaign.id,
                "name": campaign.name,
                "agent_id": campaign.agent_id,
                "contacts": campaign.contacts,
                "connected": campaign.connected,
                "meetings_booked": campaign.meetings_booked,
            },
        )

    agents = agent_lookup(session)
    return CampaignDialResult(
        campaign=campaign_read(session, campaign),
        call=CampaignCallRead(
            **call_payload(call, {number.id: number}, agents)  # type: ignore[arg-type]
        ),
    )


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
