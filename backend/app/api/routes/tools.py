from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Response, status
from sqlalchemy import func, or_
from sqlmodel import Session, select

from app.api.deps import PaginationDep, WorkspaceSessionDep
from app.models import Agent, Conversation, Tool, ToolCall, utcnow
from app.schemas import (
    ToolAssignRequest,
    ToolCallList,
    ToolCallRead,
    ToolCallStatus,
    ToolCreate,
    ToolKind,
    ToolList,
    ToolRead,
    ToolStats,
    ToolStatus,
    ToolTestRequest,
    ToolUpdate,
)
from app.tools import (
    ToolArgumentError,
    ToolConfigError,
    execute_tool,
    validate_tool_config,
)

router = APIRouter(tags=["tools"], prefix="/tools")

SENSITIVE_HEADERS = {
    "authorization",
    "proxy-authorization",
    "cookie",
    "set-cookie",
    "x-api-key",
    "api-key",
}


def get_tool_or_404(session: Session, tool_id: str) -> Tool:
    tool = session.get(Tool, tool_id)
    if tool is None:
        raise HTTPException(status_code=404, detail=f"Tool '{tool_id}' not found")
    return tool


def agent_lookup(session: Session) -> dict[str, Agent]:
    return {agent.id: agent for agent in session.exec(select(Agent)).all()}


def validate_agent_ids(session: Session, agent_ids: list[str]) -> None:
    if not agent_ids:
        return
    agents = session.exec(select(Agent).where(Agent.id.in_(agent_ids))).all()
    found = {agent.id for agent in agents}
    missing = [agent_id for agent_id in agent_ids if agent_id not in found]
    if missing:
        raise HTTPException(
            status_code=422,
            detail=f"Unknown agent ids: {', '.join(missing)}",
        )


def unique_tool_id(session: Session, name: str) -> str:
    base = f"tool_{name}"[:64]
    if session.get(Tool, base) is None:
        return base
    index = 2
    while True:
        suffix = f"_{index}"
        candidate = f"{base[: 64 - len(suffix)]}{suffix}"
        if session.get(Tool, candidate) is None:
            return candidate
        index += 1


def ensure_unique_name(session: Session, name: str, *, exclude_id: str | None = None) -> None:
    existing = session.exec(select(Tool).where(Tool.name == name)).first()
    if existing is not None and existing.id != exclude_id:
        raise HTTPException(status_code=409, detail=f"Tool '{name}' already exists")


def redact_headers(headers: dict[str, str]) -> dict[str, str]:
    redacted = {}
    for name, value in headers.items():
        lowered = name.lower()
        if lowered in SENSITIVE_HEADERS or "token" in lowered or "secret" in lowered:
            redacted[name] = "••••"
        else:
            redacted[name] = value
    return redacted


def as_utc(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def tool_payload(tool: Tool, agents: dict[str, Agent]) -> dict:
    return {
        "id": tool.id,
        "name": tool.name,
        "kind": tool.kind,
        "method": tool.method,
        "endpoint": tool.endpoint,
        "description": tool.description,
        "parameters": tool.parameters,
        "headers": redact_headers(tool.headers),
        "auth_type": tool.auth_type,
        "auth_header_name": tool.auth_header_name,
        "auth_username": tool.auth_username,
        "has_auth": bool(tool.auth_secret),
        "timeout_seconds": tool.timeout_seconds,
        "max_retries": tool.max_retries,
        "status": tool.status,
        "agent_ids": tool.agent_ids,
        "agent_names": [agents[agent_id].name for agent_id in tool.agent_ids if agent_id in agents],
        "usage_count": tool.usage_count,
        "error_count": tool.error_count,
        "last_called_at": tool.last_called_at,
        "created_at": tool.created_at,
        "updated_at": tool.updated_at,
    }


def validate_agent_references(
    session: Session,
    *,
    agent_id: str | None,
    conversation_id: str | None,
) -> None:
    if agent_id is not None and session.get(Agent, agent_id) is None:
        raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found")
    if conversation_id is not None and session.get(Conversation, conversation_id) is None:
        raise HTTPException(status_code=404, detail=f"Conversation '{conversation_id}' not found")


def list_tool_calls(
    session: Session,
    *,
    limit: int,
    offset: int,
    tool_id: str | None = None,
    call_status: ToolCallStatus | None = None,
    agent_id: str | None = None,
    conversation_id: str | None = None,
) -> ToolCallList:
    filters = []
    if tool_id is not None:
        filters.append(ToolCall.tool_id == tool_id)
    if call_status is not None:
        filters.append(ToolCall.status == call_status)
    if agent_id is not None:
        filters.append(ToolCall.agent_id == agent_id)
    if conversation_id is not None:
        filters.append(ToolCall.conversation_id == conversation_id)

    total = session.exec(select(func.count()).select_from(ToolCall).where(*filters)).one()
    calls = session.exec(
        select(ToolCall)
        .where(*filters)
        .order_by(ToolCall.created_at.desc(), ToolCall.id.desc())
        .offset(offset)
        .limit(limit)
    ).all()
    return ToolCallList(items=list(calls), total=total, limit=limit, offset=offset)


@router.get("/calls", response_model=ToolCallList)
def list_calls(
    session: WorkspaceSessionDep,
    pagination: PaginationDep,
    tool_id: Annotated[str | None, Query(max_length=64)] = None,
    call_status: Annotated[ToolCallStatus | None, Query(alias="status")] = None,
    agent_id: Annotated[str | None, Query(max_length=64)] = None,
    conversation_id: Annotated[str | None, Query(max_length=64)] = None,
) -> ToolCallList:
    limit, offset = pagination
    return list_tool_calls(
        session,
        limit=limit,
        offset=offset,
        tool_id=tool_id,
        call_status=call_status,
        agent_id=agent_id,
        conversation_id=conversation_id,
    )


@router.get("/stats", response_model=ToolStats)
def stats(session: WorkspaceSessionDep) -> ToolStats:
    tools = session.exec(select(Tool)).all()
    calls = session.exec(select(ToolCall)).all()
    successes = sum(1 for call in calls if call.status == "success")
    errors = len(calls) - successes
    cutoffs = datetime.now(UTC) - timedelta(hours=24)
    recent = sum(1 for call in calls if as_utc(call.created_at) >= cutoffs)
    average_latency = sum(call.latency_ms for call in calls) / len(calls) if calls else 0

    return ToolStats(
        tools=len(tools),
        webhooks=sum(1 for tool in tools if tool.kind == "webhook"),
        system=sum(1 for tool in tools if tool.kind == "system"),
        calls=len(calls),
        successes=successes,
        errors=errors,
        success_rate=round(successes / len(calls) * 100, 2) if calls else 0,
        avg_latency_ms=round(average_latency, 2),
        last_24h_calls=recent,
    )


@router.get("", response_model=ToolList)
def list_tools(
    session: WorkspaceSessionDep,
    pagination: PaginationDep,
    kind: Annotated[ToolKind | None, Query()] = None,
    tool_status: Annotated[ToolStatus | None, Query(alias="status")] = None,
    agent_id: Annotated[str | None, Query(max_length=64)] = None,
    q: Annotated[str | None, Query(max_length=120)] = None,
) -> ToolList:
    limit, offset = pagination

    filters = []
    if kind is not None:
        filters.append(Tool.kind == kind)
    if tool_status is not None:
        filters.append(Tool.status == tool_status)
    if q and q.strip():
        term = f"%{q.strip().lower()}%"
        filters.append(
            or_(
                func.lower(Tool.name).like(term),
                func.lower(Tool.description).like(term),
            )
        )

    tools = session.exec(select(Tool).where(*filters).order_by(Tool.name)).all()
    if agent_id is not None:
        tools = [tool for tool in tools if not tool.agent_ids or agent_id in tool.agent_ids]

    total = len(tools)
    page = tools[offset : offset + limit]
    agents = agent_lookup(session)
    return ToolList(
        items=[tool_payload(tool, agents) for tool in page],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post("", response_model=ToolRead, status_code=status.HTTP_201_CREATED)
def create_tool(payload: ToolCreate, session: WorkspaceSessionDep) -> ToolRead:
    validate_agent_ids(session, payload.agent_ids)
    ensure_unique_name(session, payload.name)

    tool = Tool(id=unique_tool_id(session, payload.name), **payload.model_dump())
    try:
        validate_tool_config(tool)
    except ToolConfigError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    session.add(tool)
    session.commit()
    session.refresh(tool)
    return ToolRead(**tool_payload(tool, agent_lookup(session)))


@router.get("/{tool_id}", response_model=ToolRead)
def get_tool(tool_id: str, session: WorkspaceSessionDep) -> ToolRead:
    tool = get_tool_or_404(session, tool_id)
    return ToolRead(**tool_payload(tool, agent_lookup(session)))


@router.patch("/{tool_id}", response_model=ToolRead)
def update_tool(tool_id: str, payload: ToolUpdate, session: WorkspaceSessionDep) -> ToolRead:
    tool = get_tool_or_404(session, tool_id)
    data = payload.model_dump(exclude_unset=True)

    if "name" in data:
        ensure_unique_name(session, data["name"], exclude_id=tool.id)
    if "agent_ids" in data:
        validate_agent_ids(session, data["agent_ids"])

    for field, value in data.items():
        setattr(tool, field, value)

    if tool.auth_type == "none":
        tool.auth_secret = ""
        tool.auth_username = ""
        tool.auth_header_name = ""

    try:
        validate_tool_config(tool)
    except ToolConfigError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    tool.updated_at = utcnow()
    session.add(tool)
    session.commit()
    session.refresh(tool)
    return ToolRead(**tool_payload(tool, agent_lookup(session)))


@router.delete("/{tool_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_tool(tool_id: str, session: WorkspaceSessionDep) -> Response:
    tool = get_tool_or_404(session, tool_id)
    calls = session.exec(select(ToolCall).where(ToolCall.tool_id == tool_id)).all()
    for call in calls:
        session.delete(call)
    session.delete(tool)
    session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.put("/{tool_id}/agents", response_model=ToolRead)
def assign_tool(tool_id: str, payload: ToolAssignRequest, session: WorkspaceSessionDep) -> ToolRead:
    tool = get_tool_or_404(session, tool_id)
    validate_agent_ids(session, payload.agent_ids)
    tool.agent_ids = payload.agent_ids
    tool.updated_at = utcnow()
    session.add(tool)
    session.commit()
    session.refresh(tool)
    return ToolRead(**tool_payload(tool, agent_lookup(session)))


@router.post("/{tool_id}/test", response_model=ToolCallRead)
def test_tool(tool_id: str, payload: ToolTestRequest, session: WorkspaceSessionDep) -> ToolCall:
    tool = get_tool_or_404(session, tool_id)
    if tool.status == "disabled":
        raise HTTPException(status_code=409, detail=f"Tool '{tool.name}' is disabled")

    validate_agent_references(
        session,
        agent_id=payload.agent_id,
        conversation_id=payload.conversation_id,
    )
    if payload.agent_id is not None and tool.agent_ids and payload.agent_id not in tool.agent_ids:
        raise HTTPException(
            status_code=403,
            detail=f"Tool '{tool.name}' is not assigned to agent '{payload.agent_id}'",
        )

    try:
        return execute_tool(
            session,
            tool,
            payload.arguments,
            agent_id=payload.agent_id,
            conversation_id=payload.conversation_id,
        )
    except ToolArgumentError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ToolConfigError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/{tool_id}/calls", response_model=ToolCallList)
def list_calls_for_tool(
    tool_id: str,
    session: WorkspaceSessionDep,
    pagination: PaginationDep,
    call_status: Annotated[ToolCallStatus | None, Query(alias="status")] = None,
) -> ToolCallList:
    get_tool_or_404(session, tool_id)
    limit, offset = pagination
    return list_tool_calls(
        session,
        limit=limit,
        offset=offset,
        tool_id=tool_id,
        call_status=call_status,
    )
