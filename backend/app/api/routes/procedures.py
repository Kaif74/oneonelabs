from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query, Response, status
from sqlmodel import select

from app.api.deps import WorkspaceSessionDep
from app.models import Agent, Procedure, utcnow
from app.schemas import (
    ProcedureCreate,
    ProcedureList,
    ProcedureRead,
    ProcedureUpdate,
)

router = APIRouter(tags=["procedures"], prefix="/procedures")


def _read(procedure: Procedure) -> ProcedureRead:
    return ProcedureRead.model_validate(procedure, from_attributes=True)


def _agent_or_404(session: WorkspaceSessionDep, agent_id: str) -> Agent:
    agent = session.get(Agent, agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found")
    return agent


@router.get("", response_model=ProcedureList)
def list_procedures(
    session: WorkspaceSessionDep,
    agent_id: Annotated[str | None, Query(max_length=64)] = None,
) -> ProcedureList:
    statement = select(Procedure).order_by(Procedure.position, Procedure.created_at)
    if agent_id:
        statement = statement.where(Procedure.agent_id == agent_id)
    items = session.exec(statement).all()
    return ProcedureList(items=[_read(item) for item in items], total=len(items))


@router.post("", response_model=ProcedureRead, status_code=status.HTTP_201_CREATED)
def create_procedure(
    payload: ProcedureCreate, session: WorkspaceSessionDep
) -> ProcedureRead:
    _agent_or_404(session, payload.agent_id)
    procedure = Procedure(id=f"prc_{uuid4().hex[:12]}", **payload.model_dump())
    session.add(procedure)
    session.commit()
    session.refresh(procedure)
    return _read(procedure)


@router.patch("/{procedure_id}", response_model=ProcedureRead)
def update_procedure(
    procedure_id: str, payload: ProcedureUpdate, session: WorkspaceSessionDep
) -> ProcedureRead:
    procedure = session.get(Procedure, procedure_id)
    if procedure is None:
        raise HTTPException(status_code=404, detail="Procedure not found")
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(procedure, field, value)
    procedure.updated_at = utcnow()
    session.add(procedure)
    session.commit()
    session.refresh(procedure)
    return _read(procedure)


@router.delete("/{procedure_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_procedure(procedure_id: str, session: WorkspaceSessionDep) -> Response:
    procedure = session.get(Procedure, procedure_id)
    if procedure is None:
        raise HTTPException(status_code=404, detail="Procedure not found")
    session.delete(procedure)
    session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
