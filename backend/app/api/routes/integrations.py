from uuid import uuid4

from fastapi import APIRouter, HTTPException, Response, status
from sqlmodel import select

from app.api.deps import WorkspaceSessionDep
from app.models import Integration, utcnow
from app.schemas import (
    IntegrationCreate,
    IntegrationList,
    IntegrationRead,
    IntegrationUpdate,
)
from app.security import encrypt_secret

router = APIRouter(tags=["integrations"], prefix="/integrations")


def _read(integration: Integration) -> IntegrationRead:
    return IntegrationRead(
        id=integration.id,
        provider=integration.provider,
        name=integration.name,
        status=integration.status,
        config=integration.config,
        has_credentials=bool(integration.credentials_encrypted),
        last_synced_at=integration.last_synced_at,
        created_at=integration.created_at,
        updated_at=integration.updated_at,
    )


@router.get("", response_model=IntegrationList)
def list_integrations(session: WorkspaceSessionDep) -> IntegrationList:
    integrations = session.exec(
        select(Integration).order_by(Integration.created_at.desc())
    ).all()
    return IntegrationList(items=[_read(item) for item in integrations], total=len(integrations))


@router.post("", response_model=IntegrationRead, status_code=status.HTTP_201_CREATED)
def create_integration(
    payload: IntegrationCreate, session: WorkspaceSessionDep
) -> IntegrationRead:
    try:
        encrypted = encrypt_secret(
            "\n".join(f"{key}={value}" for key, value in payload.credentials.items())
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    integration = Integration(
        id=f"int_{uuid4().hex[:12]}",
        provider=payload.provider.strip().lower(),
        name=payload.name.strip(),
        config=payload.config,
        credentials_encrypted=encrypted,
        status="connected" if encrypted else "disconnected",
    )
    session.add(integration)
    session.commit()
    session.refresh(integration)
    return _read(integration)


@router.patch("/{integration_id}", response_model=IntegrationRead)
def update_integration(
    integration_id: str, payload: IntegrationUpdate, session: WorkspaceSessionDep
) -> IntegrationRead:
    integration = session.get(Integration, integration_id)
    if integration is None:
        raise HTTPException(status_code=404, detail="Integration not found")
    data = payload.model_dump(exclude_unset=True)
    credentials = data.pop("credentials", None)
    for field, value in data.items():
        setattr(integration, field, value)
    if credentials is not None:
        try:
            integration.credentials_encrypted = encrypt_secret(
                "\n".join(f"{key}={value}" for key, value in credentials.items())
            )
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        integration.status = "connected" if integration.credentials_encrypted else "disconnected"
    integration.updated_at = utcnow()
    session.add(integration)
    session.commit()
    session.refresh(integration)
    return _read(integration)


@router.delete("/{integration_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_integration(integration_id: str, session: WorkspaceSessionDep) -> Response:
    integration = session.get(Integration, integration_id)
    if integration is None:
        raise HTTPException(status_code=404, detail="Integration not found")
    session.delete(integration)
    session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
