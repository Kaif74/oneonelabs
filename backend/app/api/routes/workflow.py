from uuid import uuid4

from fastapi import APIRouter, HTTPException
from sqlmodel import select

from app.api.deps import AdminDep, WorkspaceSessionDep
from app.api.routes.workflow_simulations import router as simulation_router
from app.models import Agent, AgentWorkflow, utcnow
from app.schemas import AgentWorkflowRead, AgentWorkflowUpdate, WorkflowValidationIssueRead
from app.workflow_engine import (
    WorkflowContractError,
    available_tool_names,
    normalize_workflow_payload,
    validate_workflow_graph,
)

router = APIRouter(tags=["workflow"], prefix="/agents")
router.include_router(simulation_router)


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
            id=f"wf_{uuid4().hex}",
            agent_id=agent_id,
            schema_version=2,
            nodes=[],
            edges=[],
        )
        session.add(workflow)
        session.commit()
        session.refresh(workflow)
    return workflow


def _workflow_read(
    session: WorkspaceSessionDep, agent_id: str, workflow: AgentWorkflow
) -> AgentWorkflowRead:
    try:
        issues = validate_workflow_graph(
            workflow.nodes,
            workflow.edges,
            schema_version=workflow.schema_version,
            available_tools=available_tool_names(session, agent_id),
        )
    except WorkflowContractError as exc:
        issues = exc.issues
    return AgentWorkflowRead(
        id=workflow.id,
        agent_id=workflow.agent_id,
        schema_version=workflow.schema_version,
        nodes=workflow.nodes,
        edges=workflow.edges,
        validation_issues=[
            WorkflowValidationIssueRead(**issue.model_dump()) for issue in issues
        ],
        updated_by=workflow.updated_by,
        updated_at=workflow.updated_at,
    )


@router.get("/{agent_id}/workflow", response_model=AgentWorkflowRead)
def get_workflow(agent_id: str, session: WorkspaceSessionDep) -> AgentWorkflowRead:
    _agent_or_404(session, agent_id)
    workflow = _workflow_for(session, agent_id)
    return _workflow_read(session, agent_id, workflow)


@router.put("/{agent_id}/workflow", response_model=AgentWorkflowRead)
def update_workflow(
    agent_id: str,
    payload: AgentWorkflowUpdate,
    session: WorkspaceSessionDep,
    admin: AdminDep,
) -> AgentWorkflowRead:
    _agent_or_404(session, agent_id)
    try:
        nodes, edges = normalize_workflow_payload(payload.nodes, payload.edges)
    except WorkflowContractError as exc:
        raise HTTPException(
            status_code=422,
            detail="; ".join(issue.message for issue in exc.issues),
        ) from exc
    workflow = _workflow_for(session, agent_id)
    workflow.schema_version = 2
    workflow.nodes = nodes
    workflow.edges = edges
    workflow.updated_by = admin.user.id
    workflow.updated_at = utcnow()
    session.add(workflow)
    session.commit()
    session.refresh(workflow)
    return _workflow_read(session, agent_id, workflow)
