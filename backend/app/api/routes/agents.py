from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Response, status
from sqlalchemy import String, cast, func, or_
from sqlalchemy.orm import load_only
from sqlmodel import Session, select

from app.api.deps import PaginationDep, PrincipalDep, WorkspaceSessionDep
from app.models import (
    Agent,
    AgentTest,
    AgentVersion,
    AgentWorkflow,
    AnalyticsDaily,
    Call,
    ChannelDeployment,
    Conversation,
    Guardrail,
    Issue,
    OutboundCampaign,
    PhoneNumber,
    Procedure,
    RuntimeSession,
    TestRun,
    ToolCall,
    WorkflowRoutingTest,
    utcnow,
)
from app.schemas import (
    AgentCreate,
    AgentDirectoryEntry,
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
    record_agent_version,
    unique_agent_id,
)

router = APIRouter(tags=["agents"], prefix="/agents")


def get_agent_or_404(session: Session, agent_id: str) -> Agent:
    agent = session.get(Agent, agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found")
    return agent


def _resolve_voice(
    session: Session, voice_id: str | None, voice_name: str | None
) -> tuple[str, str] | None:
    if voice_id is None:
        return None
    from app.voices import is_deepgram_voice, voice_catalog, voice_name_from_id

    catalog = voice_catalog(session)
    if not voice_id:
        if catalog.items:
            first = catalog.items[0]
            return first.id, first.name
        return None
    match = next((voice for voice in catalog.items if voice.id == voice_id), None)
    if match is not None:
        return match.id, match.name
    if catalog.total == 0:
        # No live Deepgram catalog is available (no connection configured yet).
        # Accept a real Deepgram model id so agents can be prepared offline.
        if is_deepgram_voice(voice_id):
            return voice_id, (voice_name or voice_name_from_id(voice_id))
    raise HTTPException(
        status_code=400,
        detail=f"Unknown voice '{voice_id}'. Connect Deepgram and use GET /voices for the catalog.",
    )


def _delete_agent_dependencies(session: Session, agent_id: str) -> None:
    from app.models import AgentConnection
    from app.publication import AgentPublication, AgentRelease

    pointer = session.get(AgentPublication, agent_id)
    if pointer:
        session.delete(pointer)
    for release in session.exec(
        select(AgentRelease).where(AgentRelease.agent_id == agent_id)
    ).all():
        session.delete(release)

    binding = session.get(AgentConnection, agent_id)
    if binding:
        session.delete(binding)
    campaigns = session.exec(
        select(OutboundCampaign).where(OutboundCampaign.agent_id == agent_id)
    ).all()
    if campaigns:
        raise HTTPException(
            status_code=409,
            detail="Reassign or delete outbound campaigns before deleting this agent",
        )

    conversations = session.exec(
        select(Conversation).where(Conversation.agent_id == agent_id)
    ).all()
    conversation_ids = [conversation.id for conversation in conversations]
    if conversation_ids:
        for runtime in session.exec(
            select(RuntimeSession).where(RuntimeSession.conversation_id.in_(conversation_ids))
        ).all():
            session.delete(runtime)
        for call in session.exec(
            select(Call).where(Call.conversation_id.in_(conversation_ids))
        ).all():
            call.conversation_id = None
            session.add(call)
        for tool_call in session.exec(
            select(ToolCall).where(ToolCall.conversation_id.in_(conversation_ids))
        ).all():
            tool_call.conversation_id = None
            session.add(tool_call)
        for issue in session.exec(
            select(Issue).where(Issue.conversation_id.in_(conversation_ids))
        ).all():
            issue.conversation_id = None
            session.add(issue)
    for conversation in conversations:
        session.delete(conversation)

    for test in session.exec(select(AgentTest).where(AgentTest.agent_id == agent_id)).all():
        for run in session.exec(select(TestRun).where(TestRun.test_id == test.id)).all():
            session.delete(run)
        session.delete(test)

    for version in session.exec(
        select(AgentVersion).where(AgentVersion.agent_id == agent_id)
    ).all():
        session.delete(version)
    for workflow in session.exec(
        select(AgentWorkflow).where(AgentWorkflow.agent_id == agent_id)
    ).all():
        session.delete(workflow)
    for routing_test in session.exec(
        select(WorkflowRoutingTest).where(WorkflowRoutingTest.agent_id == agent_id)
    ).all():
        session.delete(routing_test)
    for guardrail in session.exec(select(Guardrail).where(Guardrail.agent_id == agent_id)).all():
        session.delete(guardrail)
    for procedure in session.exec(select(Procedure).where(Procedure.agent_id == agent_id)).all():
        session.delete(procedure)
    for analytics in session.exec(
        select(AnalyticsDaily).where(AnalyticsDaily.agent_id == agent_id)
    ).all():
        session.delete(analytics)

    for number in session.exec(select(PhoneNumber).where(PhoneNumber.agent_id == agent_id)).all():
        number.agent_id = None
        session.add(number)
    for deployment in session.exec(
        select(ChannelDeployment).where(ChannelDeployment.agent_id == agent_id)
    ).all():
        deployment.agent_id = None
        session.add(deployment)
    for call in session.exec(select(Call).where(Call.agent_id == agent_id)).all():
        call.agent_id = None
        session.add(call)
    for issue in session.exec(select(Issue).where(Issue.agent_id == agent_id)).all():
        issue.agent_id = None
        session.add(issue)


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


@router.get("/directory/entries", response_model=list[AgentDirectoryEntry])
def list_agent_directory(
    session: WorkspaceSessionDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 100,
) -> list[AgentDirectoryEntry]:
    statement = (
        select(Agent)
        .options(load_only(Agent.id, Agent.name, Agent.initials, Agent.color, Agent.status))
        .order_by(Agent.updated_at.desc(), Agent.name)
        .limit(limit)
    )
    return [AgentDirectoryEntry.model_validate(item) for item in session.exec(statement)]


@router.post("", response_model=AgentRead, status_code=status.HTTP_201_CREATED)
def create_agent(
    payload: AgentCreate, session: WorkspaceSessionDep, principal: PrincipalDep
) -> Agent:
    agent_id = payload.id or unique_agent_id(session, payload.name)
    if session.get(Agent, agent_id) is not None:
        raise HTTPException(status_code=409, detail=f"Agent '{agent_id}' already exists")

    data = payload.model_dump(exclude={"id"})
    voice = (
        ("", "Connection default")
        if payload.voice_id == "" and "voice_id" in payload.model_fields_set
        else _resolve_voice(session, payload.voice_id, payload.voice_name)
    )
    if voice is not None:
        data["voice_id"], data["voice_name"] = voice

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
    record_agent_version(session, agent, created_by=principal.user.id, label="Initial version")
    return agent


@router.get("/{agent_id}", response_model=AgentRead)
def get_agent(agent_id: str, session: WorkspaceSessionDep) -> Agent:
    return get_agent_or_404(session, agent_id)


@router.patch("/{agent_id}", response_model=AgentRead)
def update_agent(
    agent_id: str,
    payload: AgentUpdate,
    session: WorkspaceSessionDep,
    principal: PrincipalDep,
) -> Agent:
    agent = get_agent_or_404(session, agent_id)
    data = payload.model_dump(exclude_unset=True)
    setup = data.pop("setup", None)
    # The catalog owns display names; callers only select a voice id.
    data.pop("voice_name", None)

    if "voice_id" in data and data["voice_id"] != agent.voice_id:
        voice = (
            ("", "Connection default")
            if data["voice_id"] == ""
            else _resolve_voice(session, data["voice_id"], None)
        )
        if voice is not None:
            data["voice_id"], data["voice_name"] = voice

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
    record_agent_version(session, agent, created_by=principal.user.id, label="Updated")
    return agent


@router.delete("/{agent_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_agent(agent_id: str, session: WorkspaceSessionDep) -> Response:
    agent = get_agent_or_404(session, agent_id)
    # Request private recording cleanup for every call this agent handled before
    # the calls are unlinked or removed.
    from app.recordings import request_recordings_for_agent

    request_recordings_for_agent(session, agent_id, reason="agent_deleted")
    _delete_agent_dependencies(session, agent_id)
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
    principal: PrincipalDep,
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
    record_agent_version(
        session,
        duplicate,
        created_by=principal.user.id,
        label=f"Duplicated from {source.name}",
    )
    return duplicate
