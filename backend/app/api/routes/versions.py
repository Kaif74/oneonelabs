from fastapi import APIRouter, HTTPException, status
from sqlmodel import select

from app.api.deps import PrincipalDep, WorkspaceSessionDep
from app.models import Agent, AgentVersion
from app.schemas import AgentVersionCreate, AgentVersionList, AgentVersionRead
from app.services import record_agent_version

router = APIRouter(tags=["versions"], prefix="/agents")


def _agent_or_404(session: WorkspaceSessionDep, agent_id: str) -> Agent:
    agent = session.get(Agent, agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found")
    return agent


@router.get("/{agent_id}/versions", response_model=AgentVersionList)
def list_versions(agent_id: str, session: WorkspaceSessionDep) -> AgentVersionList:
    _agent_or_404(session, agent_id)
    versions = session.exec(
        select(AgentVersion)
        .where(AgentVersion.agent_id == agent_id)
        .order_by(AgentVersion.version.desc())
    ).all()
    return AgentVersionList(
        items=[AgentVersionRead.model_validate(item, from_attributes=True) for item in versions],
        total=len(versions),
    )


@router.post(
    "/{agent_id}/versions",
    response_model=AgentVersionRead,
    status_code=status.HTTP_201_CREATED,
)
def create_version(
    agent_id: str,
    payload: AgentVersionCreate,
    session: WorkspaceSessionDep,
    principal: PrincipalDep,
) -> AgentVersionRead:
    agent = _agent_or_404(session, agent_id)
    version = record_agent_version(
        session, agent, created_by=principal.user.id, label=payload.label
    )
    return AgentVersionRead.model_validate(version, from_attributes=True)


@router.post("/{agent_id}/versions/{version_id}/restore", response_model=AgentVersionRead)
def restore_version(
    agent_id: str,
    version_id: str,
    session: WorkspaceSessionDep,
    principal: PrincipalDep,
) -> AgentVersionRead:
    agent = _agent_or_404(session, agent_id)
    version = session.get(AgentVersion, version_id)
    if version is None or version.agent_id != agent.id:
        raise HTTPException(status_code=404, detail="Version not found")
    snapshot = version.snapshot or {}
    for field, value in snapshot.items():
        if hasattr(agent, field):
            setattr(agent, field, value)
    session.add(agent)
    session.commit()
    session.refresh(agent)
    restored = record_agent_version(
        session,
        agent,
        created_by=principal.user.id,
        label=f"Restored from v{version.version}",
    )
    return AgentVersionRead.model_validate(restored, from_attributes=True)
