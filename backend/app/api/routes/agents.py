from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Response, status
from sqlalchemy import String, cast, func, or_
from sqlmodel import Session, select

from app.api.deps import PaginationDep, WorkspaceSessionDep
from app.models import Agent, Conversation, utcnow
from app.schemas import (
    AgentCreate,
    AgentList,
    AgentRead,
    AgentStatus,
    AgentUpdate,
    DuplicateAgentRequest,
)
from app.services import (
    default_metrics,
    default_setup,
    initials_for,
    unique_agent_id,
)

router = APIRouter(tags=["agents"], prefix="/agents")


def get_agent_or_404(session: Session, agent_id: str) -> Agent:
    agent = session.get(Agent, agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found")
    return agent


@router.get("", response_model=AgentList)
def list_agents(
    session: WorkspaceSessionDep,
    pagination: PaginationDep,
    agent_status: Annotated[AgentStatus | None, Query(alias="status")] = None,
    q: Annotated[str | None, Query(max_length=120)] = None,
) -> AgentList:
    limit, offset = pagination

    filters = []
    if agent_status is not None:
        filters.append(Agent.status == agent_status)
    if q and q.strip():
        term = f"%{q.strip().lower()}%"
        filters.append(
            or_(
                func.lower(Agent.name).like(term),
                func.lower(Agent.description).like(term),
                cast(Agent.tags, String).ilike(term),
            )
        )

    count_statement = select(func.count()).select_from(Agent).where(*filters)
    total = session.exec(count_statement).one()

    statement = (
        select(Agent)
        .where(*filters)
        .order_by(Agent.updated_at.desc(), Agent.name)
        .offset(offset)
        .limit(limit)
    )
    agents = session.exec(statement).all()
    return AgentList(items=list(agents), total=total, limit=limit, offset=offset)


@router.post("", response_model=AgentRead, status_code=status.HTTP_201_CREATED)
def create_agent(payload: AgentCreate, session: WorkspaceSessionDep) -> Agent:
    agent_id = payload.id or unique_agent_id(session, payload.name)
    if session.get(Agent, agent_id) is not None:
        raise HTTPException(status_code=409, detail=f"Agent '{agent_id}' already exists")

    data = payload.model_dump(exclude={"id"})
    agent = Agent(
        id=agent_id,
        initials=initials_for(payload.name),
        metrics=default_metrics(),
        setup=default_setup(prompt=payload.system_prompt, voice_id=payload.voice_id),
        **data,
    )
    session.add(agent)
    session.commit()
    session.refresh(agent)
    return agent


@router.get("/{agent_id}", response_model=AgentRead)
def get_agent(agent_id: str, session: WorkspaceSessionDep) -> Agent:
    return get_agent_or_404(session, agent_id)


@router.patch("/{agent_id}", response_model=AgentRead)
def update_agent(agent_id: str, payload: AgentUpdate, session: WorkspaceSessionDep) -> Agent:
    agent = get_agent_or_404(session, agent_id)
    data = payload.model_dump(exclude_unset=True)
    setup = data.pop("setup", None)

    for field, value in data.items():
        setattr(agent, field, value)

    if setup is not None:
        agent.setup = setup
    if payload.name is not None:
        agent.initials = initials_for(payload.name)
    if payload.system_prompt is not None:
        agent.setup = {**agent.setup, "prompt": bool(payload.system_prompt)}
    if payload.voice_id is not None:
        agent.setup = {**agent.setup, "voice": bool(payload.voice_id)}

    agent.updated_at = utcnow()
    session.add(agent)
    session.commit()
    session.refresh(agent)
    return agent


@router.delete("/{agent_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_agent(agent_id: str, session: WorkspaceSessionDep) -> Response:
    agent = get_agent_or_404(session, agent_id)
    conversations = session.exec(
        select(Conversation).where(Conversation.agent_id == agent_id)
    ).all()
    for conversation in conversations:
        session.delete(conversation)
    session.delete(agent)
    session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{agent_id}/duplicate",
    response_model=AgentRead,
    status_code=status.HTTP_201_CREATED,
)
def duplicate_agent(
    agent_id: str,
    payload: DuplicateAgentRequest,
    session: WorkspaceSessionDep,
) -> Agent:
    source = get_agent_or_404(session, agent_id)
    name = payload.name or f"{source.name} Copy"
    new_id = unique_agent_id(session, name)

    duplicate = Agent(
        id=new_id,
        name=name,
        description=source.description,
        initials=initials_for(name),
        color=source.color,
        status="draft",
        voice_id=source.voice_id,
        voice_name=source.voice_name,
        llm_provider=source.llm_provider,
        llm_model=source.llm_model,
        language=source.language,
        temperature=source.temperature,
        tags=list(source.tags),
        first_message=source.first_message,
        system_prompt=source.system_prompt,
        metrics=default_metrics(),
        setup={
            **source.setup,
            "test": False,
        },
    )
    session.add(duplicate)
    session.commit()
    session.refresh(duplicate)
    return duplicate
