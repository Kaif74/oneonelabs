from uuid import uuid4

from fastapi import APIRouter, HTTPException
from sqlmodel import select

from app.api.deps import PrincipalDep, WorkspaceSessionDep
from app.models import Agent, AgentWorkflow, utcnow
from app.schemas import AgentWorkflowRead, AgentWorkflowUpdate

router = APIRouter(tags=["workflow"], prefix="/agents")


def _agent_or_404(session: WorkspaceSessionDep, agent_id: str) -> Agent:
    agent = session.get(Agent, agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found")
    return agent


def _workflow_for(session: WorkspaceSessionDep, agent_id: str) -> AgentWorkflow:
    workflow = session.exec(
        select(AgentWorkflow).where(AgentWorkflow.agent_id == agent_id)
    ).first()
    if workflow is None:
        workflow = AgentWorkflow(
            id=f"wf_{uuid4().hex[:12]}", agent_id=agent_id, nodes=[], edges=[]
        )
        session.add(workflow)
        session.commit()
        session.refresh(workflow)
    return workflow


@router.get("/{agent_id}/workflow", response_model=AgentWorkflowRead)
def get_workflow(agent_id: str, session: WorkspaceSessionDep) -> AgentWorkflowRead:
    _agent_or_404(session, agent_id)
    workflow = _workflow_for(session, agent_id)
    return AgentWorkflowRead.model_validate(workflow, from_attributes=True)


@router.put("/{agent_id}/workflow", response_model=AgentWorkflowRead)
def update_workflow(
    agent_id: str,
    payload: AgentWorkflowUpdate,
    session: WorkspaceSessionDep,
    principal: PrincipalDep,
) -> AgentWorkflowRead:
    _agent_or_404(session, agent_id)
    workflow = _workflow_for(session, agent_id)
    workflow.nodes = payload.nodes
    workflow.edges = payload.edges
    workflow.updated_by = principal.user.id
    workflow.updated_at = utcnow()
    session.add(workflow)
    session.commit()
    session.refresh(workflow)
    return AgentWorkflowRead.model_validate(workflow, from_attributes=True)
