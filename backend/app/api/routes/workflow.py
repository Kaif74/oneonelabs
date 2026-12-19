from uuid import uuid4

from fastapi import APIRouter, HTTPException
from sqlalchemy import update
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


def _find_workflow(session: WorkspaceSessionDep, agent_id: str) -> AgentWorkflow | None:
    return session.exec(select(AgentWorkflow).where(AgentWorkflow.agent_id == agent_id)).first()


def _revision_conflict() -> HTTPException:
    return HTTPException(
        status_code=409,
        detail={
            "code": "workflow_revision_conflict",
            "message": "A newer workflow was saved after you opened this draft.",
        },
    )


def _workflow_for(session: WorkspaceSessionDep, agent_id: str) -> AgentWorkflow:
    workflow = _find_workflow(session, agent_id)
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
        revision=workflow.revision,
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
    if payload.expected_revision is None:
        # Older developer API callers may intentionally replace the graph with
        # a complete payload. Their writes still advance the revision.
        workflow = _workflow_for(session, agent_id)
    else:
        workflow = _find_workflow(session, agent_id)
        if workflow is None:
            raise _revision_conflict()

    statement = update(AgentWorkflow).where(
        AgentWorkflow.id == workflow.id,
        AgentWorkflow.workspace_id == workflow.workspace_id,
    )
    if payload.expected_revision is not None:
        statement = statement.where(AgentWorkflow.revision == payload.expected_revision)

    # Check and increment the token in the same database statement; comparing
    # the preloaded ORM object and then flushing would still race another PUT.
    result = session.exec(
        statement.values(
            schema_version=2,
            nodes=nodes,
            edges=edges,
            updated_by=admin.user.id,
            updated_at=utcnow(),
            revision=AgentWorkflow.revision + 1,
        ).execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        session.rollback()
        raise _revision_conflict()

    # Build the receipt in this transaction so an immediately following writer
    # cannot change the graph and revision returned for this successful save.
    session.refresh(workflow)
    receipt = _workflow_read(session, agent_id, workflow)
    session.commit()
    return receipt
