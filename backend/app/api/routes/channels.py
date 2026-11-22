from typing import Annotated, Any
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query, Response, status
from sqlalchemy import func, or_
from sqlmodel import Session, select

from app.api.deps import PaginationDep, WorkspaceSessionDep
from app.models import Agent, ChannelDeployment, utcnow
from app.schemas import (
    ChannelCreate,
    ChannelDeploymentStatus,
    ChannelKind,
    ChannelList,
    ChannelRead,
    ChannelStats,
    ChannelUpdate,
)

router = APIRouter(tags=["channels"], prefix="/channels")

CHANNEL_KINDS: tuple[ChannelKind, ...] = (
    "web",
    "phone",
    "whatsapp",
    "sms",
    "slack",
    "email",
    "telegram",
    "teams",
)

# Only channels with a real transport adapter may accept live traffic.
LIVE_KINDS = {"web", "phone"}


def validate_live_state(
    kind: str,
    channel_status: str,
    agent_id: str | None,
    allowed_domains: list[str],
) -> None:
    if channel_status != "live":
        return
    if kind not in LIVE_KINDS:
        raise HTTPException(
            status_code=409,
            detail=(
                f"'{kind}' channels cannot be marked live until a connector is "
                "configured. Keep the channel in setup."
            ),
        )
    if not agent_id:
        raise HTTPException(
            status_code=422,
            detail="Assign an agent before marking this channel live",
        )
    if kind == "web" and not [domain for domain in allowed_domains if domain.strip()]:
        raise HTTPException(
            status_code=422,
            detail=(
                "Add at least one allowed domain before marking this web channel "
                "live, so the public widget cannot be embedded anywhere."
            ),
        )


def get_channel_or_404(session: Session, channel_id: str) -> ChannelDeployment:
    channel = session.get(ChannelDeployment, channel_id)
    if channel is None:
        raise HTTPException(status_code=404, detail=f"Channel '{channel_id}' not found")
    return channel


def agent_lookup(session: Session) -> dict[str, Agent]:
    return {agent.id: agent for agent in session.exec(select(Agent)).all()}


def validate_agent(session: Session, agent_id: str | None) -> None:
    if agent_id is not None and session.get(Agent, agent_id) is None:
        raise HTTPException(status_code=422, detail=f"Unknown agent id: {agent_id}")


def channel_payload(
    channel: ChannelDeployment, agents: dict[str, Agent]
) -> dict[str, Any]:
    agent = agents.get(channel.agent_id) if channel.agent_id else None
    return {
        "id": channel.id,
        "kind": channel.kind,
        "name": channel.name,
        "description": channel.description,
        "status": channel.status,
        "agent_id": channel.agent_id,
        "agent_name": agent.name if agent else None,
        "conversations_24h": channel.conversations_24h,
        "first_response_ms": channel.first_response_ms,
        "live_since": channel.live_since,
        "uptime": channel.uptime,
        "error_rate": channel.error_rate,
        "greeting": channel.greeting,
        "allowed_domains": channel.allowed_domains,
        "config": channel.config,
        "last_event_at": channel.last_event_at,
        "created_at": channel.created_at,
        "updated_at": channel.updated_at,
    }


def channel_read(session: Session, channel: ChannelDeployment) -> ChannelRead:
    return ChannelRead(**channel_payload(channel, agent_lookup(session)))


@router.get("", response_model=ChannelList)
def list_channels(
    session: WorkspaceSessionDep,
    pagination: PaginationDep,
    kind: Annotated[ChannelKind | None, Query()] = None,
    channel_status: Annotated[
        ChannelDeploymentStatus | None, Query(alias="status")
    ] = None,
    agent_id: Annotated[str | None, Query(max_length=64)] = None,
    q: Annotated[str | None, Query(max_length=120)] = None,
) -> ChannelList:
    limit, offset = pagination

    filters = []
    if kind is not None:
        filters.append(ChannelDeployment.kind == kind)
    if channel_status is not None:
        filters.append(ChannelDeployment.status == channel_status)
    if agent_id == "unassigned":
        filters.append(ChannelDeployment.agent_id.is_(None))
    elif agent_id is not None:
        filters.append(ChannelDeployment.agent_id == agent_id)
    if q and q.strip():
        term = f"%{q.strip().lower()}%"
        filters.append(
            or_(
                func.lower(ChannelDeployment.name).like(term),
                func.lower(ChannelDeployment.description).like(term),
            )
        )

    total = session.exec(
        select(func.count()).select_from(ChannelDeployment).where(*filters)
    ).one()
    channels = session.exec(
        select(ChannelDeployment)
        .where(*filters)
        .order_by(ChannelDeployment.created_at, ChannelDeployment.id)
        .offset(offset)
        .limit(limit)
    ).all()
    agents = agent_lookup(session)
    return ChannelList(
        items=[
            ChannelRead(**channel_payload(channel, agents)) for channel in channels
        ],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/stats", response_model=ChannelStats)
def channel_stats(session: WorkspaceSessionDep) -> ChannelStats:
    channels = session.exec(select(ChannelDeployment)).all()
    with_traffic = [
        channel for channel in channels if channel.conversations_24h > 0
    ]
    conversations = sum(channel.conversations_24h for channel in channels)
    weighted_response = sum(
        channel.conversations_24h * channel.first_response_ms
        for channel in with_traffic
    )
    avg_first_response = (
        round(weighted_response / conversations, 1) if conversations else 0
    )

    return ChannelStats(
        total=len(channels),
        live=sum(1 for channel in channels if channel.status == "live"),
        setup=sum(1 for channel in channels if channel.status == "setup"),
        paused=sum(1 for channel in channels if channel.status == "paused"),
        conversations_24h=conversations,
        avg_first_response_ms=avg_first_response,
    )


@router.post("", response_model=ChannelRead, status_code=status.HTTP_201_CREATED)
def create_channel(payload: ChannelCreate, session: WorkspaceSessionDep) -> ChannelRead:
    validate_agent(session, payload.agent_id)
    validate_live_state(
        payload.kind, payload.status, payload.agent_id, payload.allowed_domains
    )

    channel_id = payload.id or f"ch_{uuid4().hex}"
    if session.get(ChannelDeployment, channel_id) is not None:
        raise HTTPException(status_code=409, detail=f"Channel '{channel_id}' already exists")

    channel = ChannelDeployment(
        id=channel_id,
        kind=payload.kind,
        name=payload.name.strip(),
        description=payload.description.strip(),
        status=payload.status,
        agent_id=payload.agent_id,
        live_since=utcnow() if payload.status == "live" else None,
        greeting=payload.greeting,
        allowed_domains=payload.allowed_domains,
        config=payload.config,
    )
    session.add(channel)
    from app.webhook_delivery import enqueue_lifecycle

    enqueue_lifecycle(
        session,
        "channel.created",
        f"{channel.id}:{channel.created_at.isoformat()}",
        {
            "channel_id": channel.id,
            "kind": channel.kind,
            "name": channel.name,
            "status": channel.status,
            "agent_id": channel.agent_id,
        },
    )
    session.commit()
    session.refresh(channel)
    return channel_read(session, channel)


@router.get("/{channel_id}", response_model=ChannelRead)
def get_channel(channel_id: str, session: WorkspaceSessionDep) -> ChannelRead:
    return channel_read(session, get_channel_or_404(session, channel_id))


@router.patch("/{channel_id}", response_model=ChannelRead)
def update_channel(
    channel_id: str, payload: ChannelUpdate, session: WorkspaceSessionDep
) -> ChannelRead:
    channel = get_channel_or_404(session, channel_id)
    data = payload.model_dump(exclude_unset=True)

    if "agent_id" in data:
        validate_agent(session, data["agent_id"])

    next_kind = data.get("kind", channel.kind)
    next_status = data.get("status", channel.status)
    next_agent = data.get("agent_id", channel.agent_id)
    next_domains = data.get("allowed_domains", channel.allowed_domains)
    validate_live_state(next_kind, next_status, next_agent, next_domains)

    if next_status == "live" and channel.status != "live" and channel.live_since is None:
        data["live_since"] = utcnow()

    for field, value in data.items():
        setattr(channel, field, value.strip() if isinstance(value, str) else value)

    channel.updated_at = utcnow()
    session.add(channel)
    session.commit()
    session.refresh(channel)
    return channel_read(session, channel)


@router.delete("/{channel_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_channel(channel_id: str, session: WorkspaceSessionDep) -> Response:
    channel = get_channel_or_404(session, channel_id)
    session.delete(channel)
    session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
