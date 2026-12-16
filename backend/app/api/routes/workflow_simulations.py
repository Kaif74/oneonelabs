"""Interactive routing simulation over an exact existing workflow graph."""

import asyncio
from collections.abc import Awaitable, Callable

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from sqlmodel import select
from starlette.requests import ClientDisconnect
from starlette.responses import JSONResponse
from starlette.types import Message

from app.api.deps import AdminDep, WorkspaceSessionDep
from app.models import Agent, AgentWorkflow
from app.publication import AgentRelease
from app.workflow_simulation import (
    MAX_SIMULATION_BODY,
    PublishedRelease,
    SimulationError,
    SimulationRequest,
    SimulationResult,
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
    if admin.is_api_key:
        raise HTTPException(status_code=403, detail="An interactive admin session is required")
    agent = session.exec(
        select(Agent.id, Agent.workspace_id).where(
            Agent.id == agent_id,
            Agent.workspace_id == admin.workspace.id,
        )
    ).first()
    if agent is None:
        raise HTTPException(status_code=404, detail="Agent not found")
    owned_agent_id, workspace_id = agent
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
