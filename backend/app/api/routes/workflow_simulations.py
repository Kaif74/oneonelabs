"""Interactive routing simulation over an exact existing workflow graph."""

import asyncio
from collections.abc import Awaitable, Callable
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from sqlmodel import Session, func, select
from starlette.requests import ClientDisconnect
from starlette.responses import JSONResponse
from starlette.types import Message

from app.api.deps import AdminDep, WorkspaceSessionDep
from app.models import Agent, AgentWorkflow, WorkflowRoutingTest
from app.publication import AgentRelease
from app.workflow_routing_tests import (
    MAX_SAVED_TESTS,
    RoutingTestCreate,
    RoutingTestRead,
    RoutingTestResult,
    RoutingTestRun,
    check_assertion,
    stored_expectation,
)
from app.workflow_simulation import (
    MAX_SIMULATION_BODY,
    PublishedRelease,
    SimulationError,
    SimulationRequest,
    SimulationResult,
    SimulationTurn,
    simulate_routing,
)

_NO_STORE = {"Cache-Control": "no-store"}
_READ_TIMEOUT_SECONDS = 8


def _too_large() -> JSONResponse:
    return JSONResponse(
        {"detail": "The simulation request is too large"},
        status_code=413,
        headers=_NO_STORE,
    )


class _SimulationBodyRoute(APIRoute):
    """Limit bytes before JSON parsing, and never echo rejected property names."""

    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        run = super().get_route_handler()

        async def bounded(request: Request) -> Response:
            if request.method not in {"POST", "PUT", "PATCH"}:
                try:
                    response = await run(request)
                except HTTPException as exc:
                    exc.headers = {**(exc.headers or {}), **_NO_STORE}
                    raise
                response.headers.update(_NO_STORE)
                return response
            if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != (
                "application/json"
            ):
                return JSONResponse(
                    {"detail": "Workflow simulation requires JSON"},
                    status_code=415,
                    headers=_NO_STORE,
                )
            declared = request.headers.get("content-length", "").lstrip("0")
            if (
                declared.isascii()
                and declared.isdigit()
                and (
                    len(declared) > len(str(MAX_SIMULATION_BODY))
                    or int(declared) > MAX_SIMULATION_BODY
                )
            ):
                return _too_large()
            body = bytearray()
            try:
                async with asyncio.timeout(_READ_TIMEOUT_SECONDS):
                    async for chunk in request.stream():
                        if len(body) + len(chunk) > MAX_SIMULATION_BODY:
                            return _too_large()
                        body.extend(chunk)
            except ClientDisconnect:
                return JSONResponse(
                    {"detail": "The simulation request was interrupted"},
                    status_code=400,
                    headers=_NO_STORE,
                )
            except TimeoutError:
                return JSONResponse(
                    {"detail": "The simulation request took too long"},
                    status_code=408,
                    headers=_NO_STORE,
                )

            payload: bytes | None = bytes(body)
            del body

            async def receive() -> Message:
                nonlocal payload
                if payload is not None:
                    message = {"type": "http.request", "body": payload, "more_body": False}
                    payload = None
                    return message
                return await request.receive()

            try:
                response = await run(Request(request.scope, receive=receive))
            except RequestValidationError:
                return JSONResponse(
                    {"detail": "Invalid workflow simulation input"},
                    status_code=422,
                    headers=_NO_STORE,
                )
            except HTTPException as exc:
                exc.headers = {**(exc.headers or {}), **_NO_STORE}
                raise
            response.headers.update(_NO_STORE)
            return response

        return bounded


router = APIRouter(route_class=_SimulationBodyRoute)


@router.post("/{agent_id}/workflow/simulate", response_model=SimulationResult)
def simulate_agent_workflow(
    agent_id: str,
    payload: SimulationRequest,
    session: WorkspaceSessionDep,
    admin: AdminDep,
) -> SimulationResult:
    """Evaluate saved v2 routing with synthetic caller and tool fixtures only."""
    owned_agent_id, workspace_id = _agent_scope(session, admin, agent_id)
    return _run_simulation(session, owned_agent_id, workspace_id, payload)


def _agent_scope(
    session: Session, admin: AdminDep, agent_id: str, *, lock: bool = False
) -> tuple[str, str]:
    if admin.is_api_key:
        raise HTTPException(status_code=403, detail="An interactive admin session is required")
    query = select(Agent.id, Agent.workspace_id).where(
        Agent.id == agent_id, Agent.workspace_id == admin.workspace.id
    )
    agent = session.exec(query.with_for_update() if lock else query).first()
    if agent is None:
        raise HTTPException(status_code=404, detail="Agent not found")
    return agent


def _run_simulation(
    session: Session, owned_agent_id: str, workspace_id: str, payload: SimulationRequest
) -> SimulationResult:
    selected_release_id = None

    if isinstance(payload.source, PublishedRelease):
        release = session.exec(
            select(AgentRelease.id, AgentRelease.snapshot["workflow"]).where(
                AgentRelease.id == payload.source.release_id,
                AgentRelease.workspace_id == workspace_id,
                AgentRelease.agent_id == owned_agent_id,
            )
        ).first()
        if release is None:
            raise HTTPException(status_code=404, detail="Published release not found")
        selected_release_id, graph = release
        if not isinstance(graph, dict):
            raise HTTPException(status_code=409, detail="This release has no saved workflow")
        if (
            not isinstance(graph.get("nodes"), list)
            or not isinstance(graph.get("edges"), list)
            or graph.get("schema_version") != 2
        ):
            raise HTTPException(status_code=422, detail="A saved version 2 workflow is required")
        workflow = AgentWorkflow(
            id="simulation",
            workspace_id=workspace_id,
            agent_id=owned_agent_id,
            schema_version=graph["schema_version"],
            nodes=graph["nodes"],
            edges=graph["edges"],
        )
    else:
        # The existing workflow GET helper creates a missing draft. Never call it here.
        workflow = session.exec(
            select(AgentWorkflow).where(
                AgentWorkflow.workspace_id == workspace_id,
                AgentWorkflow.agent_id == owned_agent_id,
            )
        ).first()
        if workflow is None:
            raise HTTPException(status_code=404, detail="Saved workflow not found")

    try:
        return simulate_routing(workflow, payload, selected_release_id=selected_release_id)
    except SimulationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


_CASES_PATH = "/{agent_id}/workflow/routing-tests"


def _cases(workspace_id: str, agent_id: str):
    return (
        WorkflowRoutingTest.workspace_id == workspace_id,
        WorkflowRoutingTest.agent_id == agent_id,
    )


def _case_or_404(
    session: Session, workspace_id: str, agent_id: str, test_id: str
) -> WorkflowRoutingTest:
    row = session.exec(
        select(WorkflowRoutingTest).where(
            *_cases(workspace_id, agent_id), WorkflowRoutingTest.id == test_id
        )
    ).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Saved routing test not found")
    return row


def _read_case(row: WorkflowRoutingTest) -> RoutingTestRead:
    expected = row.expected_transitions
    return RoutingTestRead(
        id=row.id,
        created_at=row.created_at,
        name=row.name,
        expected_terminal_status=(
            expected.get("expected_terminal_status") if isinstance(expected, dict) else None
        ),
    )


@router.get(_CASES_PATH, response_model=list[RoutingTestRead])
def list_routing_tests(
    agent_id: str, session: WorkspaceSessionDep, admin: AdminDep
) -> list[RoutingTestRead]:
    owned_agent_id, workspace_id = _agent_scope(session, admin, agent_id)
    rows = session.exec(
        select(WorkflowRoutingTest)
        .where(*_cases(workspace_id, owned_agent_id))
        .order_by(WorkflowRoutingTest.created_at.desc(), WorkflowRoutingTest.id)
        .limit(MAX_SAVED_TESTS)
    ).all()
    return [_read_case(row) for row in rows]


@router.post(_CASES_PATH, response_model=RoutingTestRead, status_code=201)
def create_routing_test(
    agent_id: str, payload: RoutingTestCreate, session: WorkspaceSessionDep, admin: AdminDep
) -> RoutingTestRead:
    owned_agent_id, workspace_id = _agent_scope(session, admin, agent_id, lock=True)
    count = session.exec(
        select(func.count())
        .select_from(WorkflowRoutingTest)
        .where(*_cases(workspace_id, owned_agent_id))
    ).one()
    if count >= MAX_SAVED_TESTS:
        raise HTTPException(status_code=409, detail="This agent has too many saved routing tests")
    row = WorkflowRoutingTest(
        id=uuid4().hex,
        workspace_id=workspace_id,
        agent_id=owned_agent_id,
        name=payload.name,
        turns=[turn.model_dump(mode="json") for turn in payload.turns],
        expected_end_node_id=payload.expected_end_node_id,
        expected_transitions=payload.to_storage(),
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return _read_case(row)


@router.post(_CASES_PATH + "/{test_id}/run", response_model=RoutingTestResult)
def run_routing_test(
    agent_id: str,
    test_id: str,
    payload: RoutingTestRun,
    session: WorkspaceSessionDep,
    admin: AdminDep,
) -> RoutingTestResult:
    owned_agent_id, workspace_id = _agent_scope(session, admin, agent_id)
    row = _case_or_404(session, workspace_id, owned_agent_id, test_id)
    simulation = _run_simulation(
        session,
        owned_agent_id,
        workspace_id,
        SimulationRequest(
            source=payload.source,
            turns=[SimulationTurn.model_validate(turn) for turn in row.turns],
        ),
    )
    expectation = stored_expectation(row.expected_transitions)
    return check_assertion(
        expectation.expected_transitions,
        row.expected_end_node_id,
        simulation,
        expected_terminal_status=expectation.expected_terminal_status,
    )


@router.delete(_CASES_PATH + "/{test_id}", status_code=204)
def delete_routing_test(
    agent_id: str, test_id: str, session: WorkspaceSessionDep, admin: AdminDep
) -> Response:
    owned_agent_id, workspace_id = _agent_scope(session, admin, agent_id)
    row = _case_or_404(session, workspace_id, owned_agent_id, test_id)
    session.delete(row)
    session.commit()
    return Response(status_code=204)
