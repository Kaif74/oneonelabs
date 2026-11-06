from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query, Response, status
from sqlmodel import select

from app.api.deps import WorkspaceSessionDep
from app.models import Agent, Guardrail, utcnow
from app.schemas import (
    GuardrailCreate,
    GuardrailList,
    GuardrailRead,
    GuardrailUpdate,
)

router = APIRouter(tags=["guardrails"], prefix="/guardrails")


def _read(guardrail: Guardrail) -> GuardrailRead:
    return GuardrailRead.model_validate(guardrail, from_attributes=True)


def _agent_or_404(session: WorkspaceSessionDep, agent_id: str) -> Agent:
    agent = session.get(Agent, agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found")
    return agent


@router.get("", response_model=GuardrailList)
def list_guardrails(
    session: WorkspaceSessionDep,
    agent_id: Annotated[str | None, Query(max_length=64)] = None,
) -> GuardrailList:
    statement = select(Guardrail).order_by(Guardrail.created_at)
    if agent_id:
        statement = statement.where(Guardrail.agent_id == agent_id)
    items = session.exec(statement).all()
    return GuardrailList(items=[_read(item) for item in items], total=len(items))


@router.post("", response_model=GuardrailRead, status_code=status.HTTP_201_CREATED)
def create_guardrail(
    payload: GuardrailCreate, session: WorkspaceSessionDep
) -> GuardrailRead:
    _agent_or_404(session, payload.agent_id)
    guardrail = Guardrail(id=f"grd_{uuid4().hex[:12]}", **payload.model_dump())
    session.add(guardrail)
    session.commit()
    session.refresh(guardrail)
    return _read(guardrail)


@router.patch("/{guardrail_id}", response_model=GuardrailRead)
def update_guardrail(
    guardrail_id: str, payload: GuardrailUpdate, session: WorkspaceSessionDep
) -> GuardrailRead:
    guardrail = session.get(Guardrail, guardrail_id)
    if guardrail is None:
        raise HTTPException(status_code=404, detail="Guardrail not found")
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(guardrail, field, value)
    guardrail.updated_at = utcnow()
    session.add(guardrail)
    session.commit()
    session.refresh(guardrail)
    return _read(guardrail)


@router.delete("/{guardrail_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_guardrail(guardrail_id: str, session: WorkspaceSessionDep) -> Response:
    guardrail = session.get(Guardrail, guardrail_id)
    if guardrail is None:
        raise HTTPException(status_code=404, detail="Guardrail not found")
    session.delete(guardrail)
    session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
