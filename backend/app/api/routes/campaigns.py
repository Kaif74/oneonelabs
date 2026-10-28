from datetime import timedelta
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query, Response, status
from sqlalchemy import func, or_
from sqlmodel import Session, select

from app.api.deps import PaginationDep, WorkspaceSessionDep
from app.models import Agent, Call, DoNotCallEntry, OutboundCampaign, PhoneNumber, utcnow
from app.schemas import (
    CallStatus,
    CampaignCallList,
    CampaignCallRead,
    CampaignCreate,
    CampaignDialResult,
    CampaignList,
    CampaignRead,
    CampaignStats,
    CampaignStatus,
    CampaignUpdate,
    DncEntryCreate,
    DncEntryList,
    DncEntryRead,
    Sentiment,
)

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


def campaign_payload(
    campaign: OutboundCampaign, agents: dict[str, Agent]
) -> dict[str, object]:
    agent = agents.get(campaign.agent_id)
    return {
        "id": campaign.id,
        "name": campaign.name,
        "agent_id": campaign.agent_id,
        "agent_name": agent.name if agent else None,
        "status": campaign.status,
        "contacts": campaign.contacts,
        "completed": campaign.completed,
        "connected": campaign.connected,
        "connect_rate": campaign.connect_rate,
        "meetings_booked": campaign.meetings_booked,
        "start_date": campaign.start_date,
        "calling_window_start": campaign.calling_window_start,
        "calling_window_end": campaign.calling_window_end,
        "max_attempts": campaign.max_attempts,
        "retry_delays_minutes": campaign.retry_delays_minutes,
        "consent_confirmed": campaign.consent_confirmed,
        "dnc_synced_at": campaign.dnc_synced_at,
        "created_at": campaign.created_at,
        "updated_at": campaign.updated_at,
    }


def campaign_read(session: Session, campaign: OutboundCampaign) -> CampaignRead:
    return CampaignRead(**campaign_payload(campaign, agent_lookup(session)))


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
        "started_at": call.started_at,
    }


def campaign_call_filter(campaign_id: str):
    return Call.summary.like(f"Outbound campaign [{campaign_id}]%")  # type: ignore[attr-defined]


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
            CampaignRead(**campaign_payload(campaign, agents))
            for campaign in campaigns
        ],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/stats", response_model=CampaignStats)
def campaign_stats(session: WorkspaceSessionDep) -> CampaignStats:
    campaigns = session.exec(select(OutboundCampaign)).all()
    with_rate = [campaign for campaign in campaigns if campaign.connect_rate > 0]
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
        reached=sum(campaign.completed for campaign in campaigns),
        avg_connect_rate=(
            round(sum(campaign.connect_rate for campaign in with_rate) / len(with_rate), 1)
            if with_rate
            else 0
        ),
        meetings_booked=sum(campaign.meetings_booked for campaign in campaigns),
        dnc_entries=dnc_entries,
    )


@router.post("", response_model=CampaignRead, status_code=status.HTTP_201_CREATED)
def create_campaign(payload: CampaignCreate, session: WorkspaceSessionDep) -> CampaignRead:
    agent = validate_agent(session, payload.agent_id)
    validate_window(payload.calling_window_start, payload.calling_window_end)

    campaign_id = payload.id or f"camp_{uuid4().hex[:10]}"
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
    campaign.status = "running"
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
        id=f"camp_{uuid4().hex[:10]}",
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
def dial_campaign(campaign_id: str, session: WorkspaceSessionDep) -> CampaignDialResult:
    campaign = get_campaign_or_404(session, campaign_id)
    if campaign.status != "running":
        raise HTTPException(status_code=409, detail="Campaign must be running to dial")
    if campaign.completed >= campaign.contacts:
        campaign.status = "completed"
        campaign.updated_at = utcnow()
        session.add(campaign)
        session.commit()
        raise HTTPException(status_code=409, detail="Campaign has no remaining contacts")

    number = session.exec(
        select(PhoneNumber)
        .where(PhoneNumber.status == "active")
        .order_by(PhoneNumber.id)
    ).first()
    if number is None:
        number = session.exec(select(PhoneNumber).order_by(PhoneNumber.id)).first()
    if number is None:
        raise HTTPException(
            status_code=409, detail="Add a phone number before dialing a campaign"
        )

    call_index = campaign.completed + 1
    target_rate = campaign.connect_rate if campaign.connect_rate > 0 else 35.0
    connected = (call_index * 37) % 100 < target_rate
    meeting = connected and call_index % 8 == 0

    if connected:
        duration = 75 + (call_index * 17) % 130
        call_status: CallStatus = "completed"
        outcome = "Meeting booked" if meeting else "Connected"
        sentiment: Sentiment = "positive" if meeting else "neutral"
        cost = round(duration * 0.00018, 4)
    elif call_index % 3 == 0:
        duration = 18 + call_index % 12
        call_status = "voicemail"
        outcome = "Voicemail"
        sentiment = "neutral"
        cost = 0.0
    else:
        duration = 0
        call_status = "missed"
        outcome = "No answer"
        sentiment = "neutral"
        cost = 0.0

    now = utcnow()
    call = Call(
        id=f"call_{uuid4().hex[:10]}",
        phone_number_id=number.id,
        agent_id=campaign.agent_id,
        direction="outbound",
        from_number=number.number,
        to_number=f"+1 (415) 555-{1000 + call_index % 9000:04d}",
        status=call_status,
        outcome=outcome,
        sentiment=sentiment,
        duration_sec=duration,
        cost=cost,
        summary=(
            f"Outbound campaign [{campaign.id}] {campaign.name}. "
            f"Attempt {call_index} of {campaign.contacts}."
        ),
        started_at=now - timedelta(seconds=duration),
        ended_at=now,
    )
    session.add(call)

    campaign.completed = call_index
    if connected:
        campaign.connected += 1
    if meeting:
        campaign.meetings_booked += 1
    campaign.connect_rate = round(campaign.connected / campaign.completed * 100, 1)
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
