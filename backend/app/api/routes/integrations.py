from datetime import datetime
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Response, status
from pydantic import BaseModel, Field
from sqlmodel import select

from app.api.deps import WorkspaceSessionDep
from app.integration_config import (
    CREDENTIAL_FORMAT_ERROR,
    MISPLACED_CREDENTIALS,
    config_has_misplaced_credentials,
    encode_integration_credentials,
    public_integration_config,
    public_last_sync,
)
from app.integrations import (
    IntegrationCheckError,
    integration_readiness,
    sync_integration,
    test_integration,
)
from app.models import Integration, utcnow
from app.schemas import (
    IntegrationCreate,
    IntegrationList,
    IntegrationRead,
    IntegrationReadiness,
    IntegrationTestResult,
    IntegrationUpdate,
)
from app.security import encrypt_secret

router = APIRouter(tags=["integrations"], prefix="/integrations")


class IntegrationSyncSummary(BaseModel):
    """Non-secret result of the most recent provider data sync."""

    provider: str
    ok: bool
    summary: str
    counts: dict[str, int] = Field(default_factory=dict)
    duration_ms: int
    error: str | None = None
    finished_at: datetime


class IntegrationSyncResult(BaseModel):
    integration: IntegrationRead
    sync: IntegrationSyncSummary


def _read(integration: Integration) -> IntegrationRead:
    readiness = integration_readiness(integration)
    return IntegrationRead(
        id=integration.id,
        provider=integration.provider,
        name=integration.name,
        status=integration.status,
        config=public_integration_config(integration.config or {}, integration.provider),
        has_credentials=readiness.has_credentials,
        readiness=IntegrationReadiness(ready=readiness.ready, reason=readiness.reason),
        last_synced_at=integration.last_synced_at,
        created_at=integration.created_at,
        updated_at=integration.updated_at,
    )


def _last_sync(integration: Integration) -> IntegrationSyncSummary | None:
    summary = public_last_sync((integration.config or {}).get("last_sync"), integration.provider)
    return IntegrationSyncSummary.model_validate(summary) if summary else None


def _validated_config(config: dict) -> dict:
    if config_has_misplaced_credentials(config):
        raise HTTPException(status_code=400, detail=MISPLACED_CREDENTIALS)
    # A POST/PATCH client cannot author or replace the server's last-sync record.
    return {key: value for key, value in config.items() if key != "last_sync"}


def _encrypt_credentials(credentials: dict[str, str]) -> str:
    try:
        return encrypt_secret(encode_integration_credentials(credentials))
    except ValueError:
        raise HTTPException(status_code=400, detail=CREDENTIAL_FORMAT_ERROR) from None
    except RuntimeError:
        raise HTTPException(
            status_code=400, detail="Secure integration credential storage is not configured.",
        ) from None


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
    config = _validated_config(payload.config)
    encrypted = _encrypt_credentials(payload.credentials)
    integration = Integration(
        id=f"int_{uuid4().hex}",
        provider=payload.provider.strip().lower(),
        name=payload.name.strip(),
        config=config,
        credentials_encrypted=encrypted,
        # Credentials are stored but not verified until the connection test runs.
        status="disconnected",
    )
    session.add(integration)
    session.commit()
    session.refresh(integration)
    return _read(integration)


@router.post("/{integration_id}/test", response_model=IntegrationTestResult)
def check_integration(
    integration_id: str, session: WorkspaceSessionDep
) -> IntegrationTestResult:
    integration = session.get(Integration, integration_id)
    if integration is None:
        raise HTTPException(status_code=404, detail="Integration not found")
    try:
        detail = test_integration(integration)
    except IntegrationCheckError as exc:
        integration.status = "error"
        integration.updated_at = utcnow()
        session.add(integration)
        session.commit()
        session.refresh(integration)
        return IntegrationTestResult(
            integration=_read(integration), ok=False, detail=str(exc)
        )
    integration.status = "connected"
    integration.last_synced_at = utcnow()
    integration.updated_at = utcnow()
    session.add(integration)
    session.commit()
    session.refresh(integration)
    return IntegrationTestResult(
        integration=_read(integration), ok=True, detail=detail
    )


@router.post("/{integration_id}/sync", response_model=IntegrationSyncResult)
def sync_integration_now(
    integration_id: str, session: WorkspaceSessionDep
) -> IntegrationSyncResult:
    integration = session.get(Integration, integration_id)
    if integration is None:
        raise HTTPException(status_code=404, detail="Integration not found")
    outcome = sync_integration(integration)
    summary = IntegrationSyncSummary.model_validate(outcome.as_summary())
    integration.config = {
        **(integration.config or {}),
        "last_sync": summary.model_dump(mode="json"),
    }
    if outcome.ok:
        integration.status = "connected"
        integration.last_synced_at = utcnow()
    else:
        integration.status = "error"
    integration.updated_at = utcnow()
    session.add(integration)
    session.commit()
    session.refresh(integration)
    return IntegrationSyncResult(integration=_read(integration), sync=summary)


@router.get("/{integration_id}/sync", response_model=IntegrationSyncResult)
def get_integration_sync(
    integration_id: str, session: WorkspaceSessionDep
) -> IntegrationSyncResult:
    integration = session.get(Integration, integration_id)
    if integration is None:
        raise HTTPException(status_code=404, detail="Integration not found")
    summary = _last_sync(integration)
    if summary is None:
        raise HTTPException(
            status_code=404, detail="Integration has not been synced yet"
        )
    return IntegrationSyncResult(integration=_read(integration), sync=summary)


@router.patch("/{integration_id}", response_model=IntegrationRead)
def update_integration(
    integration_id: str, payload: IntegrationUpdate, session: WorkspaceSessionDep
) -> IntegrationRead:
    integration = session.get(Integration, integration_id)
    if integration is None:
        raise HTTPException(status_code=404, detail="Integration not found")
    data = payload.model_dump(exclude_unset=True)
    if data.get("status") == "connected":
        raise HTTPException(
            status_code=409,
            detail="Run the connection test to mark an integration as connected",
        )
    credentials = data.pop("credentials", None)
    config = data.pop("config", None)
    if config is not None:
        public_settings = _validated_config(config)
        previous = (integration.config or {}).get("last_sync")
        if previous is not None:
            public_settings["last_sync"] = previous
        data["config"] = public_settings
    encrypted = _encrypt_credentials(credentials) if credentials is not None else None
    for field, value in data.items():
        setattr(integration, field, value)
    if encrypted is not None:
        integration.credentials_encrypted = encrypted
        # New credentials invalidate the previous verification.
        integration.status = "disconnected"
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
