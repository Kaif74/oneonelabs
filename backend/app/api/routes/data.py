"""Workspace data export, purge, and retention endpoints.

Everything here is tenant scoped through :class:`TenantSession`. The workspace
itself is read from the authenticated principal because ``Workspace`` has no
``workspace_id`` column for the tenant session to filter on.
"""

from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, status
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator
from sqlmodel import select

from app.api.deps import AdminDep, PrincipalDep, WorkspaceSessionDep
from app.core.db import TenantSession
from app.knowledge_indexes import request_index_build, touch_index
from app.knowledge_jobs import delete_document_records
from app.knowledge_queue import publish_index_job
from app.models import (
    Agent,
    AgentTest,
    AgentVersion,
    AgentWorkflow,
    AnalyticsDaily,
    Call,
    CampaignAttempt,
    CampaignContact,
    CampaignDispatchJob,
    ChannelDeployment,
    Conversation,
    EndUser,
    Guardrail,
    Integration,
    Issue,
    KnowledgeDocument,
    OutboundCampaign,
    PhoneNumber,
    Procedure,
    RuntimeSession,
    TestRun,
    Tool,
    ToolCall,
    WebhookDelivery,
    WebhookEndpoint,
    utcnow,
)
from app.storage import StorageError

router = APIRouter(tags=["data"], prefix="/data")

EXPORT_SCHEMA_VERSION = "1.0"
RETENTION_STORAGE = "workspaces.retention_days"

PURGE_SCOPES = ("conversations", "end_users", "campaigns", "knowledge", "all")

# Keys whose values must never leave the workspace in an export.
SENSITIVE_KEY_MARKERS = (
    "secret",
    "token",
    "password",
    "api_key",
    "apikey",
    "credential",
    "private_key",
    "authorization",
)


class PurgeRequest(BaseModel):
    """Explicit, destructive request. ``confirmation`` must match the workspace."""

    confirmation: str = Field(min_length=1, max_length=240)
    scope: str = Field(min_length=1, max_length=32)


class PurgeResponse(BaseModel):
    scope: str
    deleted: dict[str, int]
    unlinked: dict[str, int]
    dispositions: dict[str, int] = Field(default_factory=dict)
    deleted_total: int
    purged_at: datetime


class RetentionRead(BaseModel):
    workspace_id: str
    workspace_name: str
    retention_days: int
    recording_enabled: bool
    recording_consent_mode: str
    recording_retention_days: int
    recording_disclosure_text: str
    storage: str
    updated_at: datetime


class RetentionUpdate(BaseModel):
    retention_days: int | None = Field(default=None, ge=1, le=3650)
    recording_enabled: bool | None = None
    recording_consent_mode: Literal[
        "none", "disclosure", "explicit", "prior_consent"
    ] | None = None
    recording_retention_days: int | None = Field(default=None, ge=1, le=3650)
    recording_disclosure_text: str | None = Field(default=None, max_length=2000)

    @field_validator("recording_consent_mode")
    @classmethod
    def _validate_mode(cls, value: str | None) -> str | None:
        if value is None:
            return value
        normalized = value.strip().lower()
        if normalized not in {"none", "disclosure", "explicit", "prior_consent"}:
            raise ValueError("recording_consent_mode is not supported")
        return normalized


def _redact(value: Any) -> Any:
    if isinstance(value, dict):
        redacted: dict[str, Any] = {}
        for key, item in value.items():
            lowered = str(key).lower()
            if item and any(marker in lowered for marker in SENSITIVE_KEY_MARKERS):
                redacted[key] = "••••"
            else:
                redacted[key] = _redact(item)
        return redacted
    if isinstance(value, list):
        return [_redact(item) for item in value]
    return value


def _dump(model: Any, *, exclude: set[str] | None = None) -> dict[str, Any]:
    return model.model_dump(mode="json", exclude=exclude)


def _workspace_metadata(workspace: Any) -> dict[str, Any]:
    return {
        "id": workspace.id,
        "name": workspace.name,
        "slug": workspace.slug,
        "plan": workspace.plan,
        "region": workspace.region,
        "timezone": workspace.timezone,
        "retention_days": workspace.retention_days,
        "logo_url": workspace.logo_url,
        "billing_email": workspace.billing_email,
        "created_at": workspace.created_at,
        "updated_at": workspace.updated_at,
    }


def _knowledge_metadata(document: KnowledgeDocument) -> dict[str, Any]:
    return {
        "id": document.id,
        "name": document.name,
        "type": document.type,
        "size_bytes": document.size_bytes,
        "chunks_count": document.chunks_count,
        "tokens_count": document.tokens_count,
        "status": document.status,
        "agent_ids": document.agent_ids,
        "created_at": document.created_at,
        "updated_at": document.updated_at,
    }


def _channel_metadata(channel: ChannelDeployment) -> dict[str, Any]:
    return {
        "id": channel.id,
        "kind": channel.kind,
        "name": channel.name,
        "description": channel.description,
        "status": channel.status,
        "agent_id": channel.agent_id,
        "conversations_24h": channel.conversations_24h,
        "first_response_ms": channel.first_response_ms,
        "live_since": channel.live_since,
        "uptime": channel.uptime,
        "error_rate": channel.error_rate,
        "greeting": channel.greeting,
        "allowed_domains": channel.allowed_domains,
        "config": _redact(channel.config),
        "last_event_at": channel.last_event_at,
        "created_at": channel.created_at,
        "updated_at": channel.updated_at,
    }


def _integration_metadata(integration: Integration) -> dict[str, Any]:
    return {
        "id": integration.id,
        "provider": integration.provider,
        "name": integration.name,
        "status": integration.status,
        "config": _redact(integration.config),
        "has_credentials": bool(integration.credentials_encrypted),
        "last_synced_at": integration.last_synced_at,
        "created_at": integration.created_at,
        "updated_at": integration.updated_at,
    }


def _tool_metadata(tool: Tool) -> dict[str, Any]:
    return {
        "id": tool.id,
        "name": tool.name,
        "kind": tool.kind,
        "method": tool.method,
        "endpoint": tool.endpoint,
        "description": tool.description,
        "parameters": _redact(tool.parameters),
        "headers": _redact(tool.headers),
        "auth_type": tool.auth_type,
        "auth_header_name": tool.auth_header_name,
        "auth_username": tool.auth_username,
        "timeout_seconds": tool.timeout_seconds,
        "max_retries": tool.max_retries,
        "status": tool.status,
        "agent_ids": tool.agent_ids,
        "usage_count": tool.usage_count,
        "error_count": tool.error_count,
        "last_called_at": tool.last_called_at,
        "created_at": tool.created_at,
        "updated_at": tool.updated_at,
    }


def _phone_number_metadata(number: PhoneNumber) -> dict[str, Any]:
    return {
        "id": number.id,
        "number": number.number,
        "label": number.label,
        "provider": number.provider,
        "region": number.region,
        "agent_id": number.agent_id,
        "status": number.status,
        "inbound": number.inbound,
        "monthly_cost": number.monthly_cost,
        "sip_uri": number.sip_uri,
        "sip_username": number.sip_username,
        "has_sip_secret": bool(number.sip_secret),
        "recording_enabled": number.recording_enabled,
        "consent_message": number.consent_message,
        "carrier_config": _redact(number.carrier_config),
        "created_at": number.created_at,
        "updated_at": number.updated_at,
    }


def _webhook_endpoint_metadata(endpoint: WebhookEndpoint) -> dict[str, Any]:
    return {
        "id": endpoint.id,
        "url": endpoint.url,
        "description": endpoint.description,
        "events": endpoint.events,
        "status": endpoint.status,
        "has_secret": bool(endpoint.secret),
        "max_retries": endpoint.max_retries,
        "failure_count": endpoint.failure_count,
        "last_delivery_at": endpoint.last_delivery_at,
        "last_error": endpoint.last_error,
        "created_at": endpoint.created_at,
        "updated_at": endpoint.updated_at,
    }


@router.get("/export")
def export_workspace_data(
    principal: AdminDep,
    session: WorkspaceSessionDep,
) -> JSONResponse:
    """Return a tenant-scoped JSON archive with secrets removed."""

    workspace = principal.workspace

    agents = session.exec(select(Agent).order_by(Agent.created_at)).all()
    conversations = session.exec(select(Conversation).order_by(Conversation.started_at)).all()
    end_users = session.exec(select(EndUser).order_by(EndUser.created_at)).all()
    campaigns = session.exec(select(OutboundCampaign).order_by(OutboundCampaign.created_at)).all()
    campaign_contacts = session.exec(
        select(CampaignContact).order_by(CampaignContact.campaign_id, CampaignContact.phone)
    ).all()
    calls = session.exec(select(Call).order_by(Call.started_at)).all()
    knowledge_documents = session.exec(
        select(KnowledgeDocument).order_by(KnowledgeDocument.created_at)
    ).all()
    channels = session.exec(select(ChannelDeployment).order_by(ChannelDeployment.created_at)).all()
    integrations = session.exec(select(Integration).order_by(Integration.created_at)).all()
    guardrails = session.exec(select(Guardrail).order_by(Guardrail.created_at)).all()
    procedures = session.exec(select(Procedure).order_by(Procedure.created_at)).all()
    workflows = session.exec(select(AgentWorkflow).order_by(AgentWorkflow.created_at)).all()
    tools = session.exec(select(Tool).order_by(Tool.created_at)).all()
    tests = session.exec(select(AgentTest).order_by(AgentTest.created_at)).all()
    test_runs = session.exec(select(TestRun).order_by(TestRun.created_at)).all()
    versions = session.exec(select(AgentVersion).order_by(AgentVersion.created_at)).all()
    issues = session.exec(select(Issue).order_by(Issue.created_at)).all()
    phone_numbers = session.exec(select(PhoneNumber).order_by(PhoneNumber.created_at)).all()
    webhook_endpoints = session.exec(
        select(WebhookEndpoint).order_by(WebhookEndpoint.created_at)
    ).all()

    payload = {
        "schema_version": EXPORT_SCHEMA_VERSION,
        "generated_at": utcnow(),
        "workspace_id": workspace.id,
        "workspace": _workspace_metadata(workspace),
        "agents": [_dump(agent) for agent in agents],
        "conversations": [_dump(conversation) for conversation in conversations],
        "end_users": [_dump(end_user) for end_user in end_users],
        "campaigns": [_dump(campaign) for campaign in campaigns],
        "campaign_contacts": [_dump(contact) for contact in campaign_contacts],
        "calls": [_dump(call) for call in calls],
        "knowledge_documents": [_knowledge_metadata(document) for document in knowledge_documents],
        "channels": [_channel_metadata(channel) for channel in channels],
        "integrations": [_integration_metadata(integration) for integration in integrations],
        "guardrails": [_dump(guardrail) for guardrail in guardrails],
        "procedures": [_dump(procedure) for procedure in procedures],
        "workflow": [_dump(workflow) for workflow in workflows],
        "tools": [_tool_metadata(tool) for tool in tools],
        "tests": [_dump(test) for test in tests],
        "test_runs": [_dump(run) for run in test_runs],
        "versions": [_dump(version) for version in versions],
        "issues": [_dump(issue) for issue in issues],
        "phone_numbers": [_phone_number_metadata(number) for number in phone_numbers],
        "webhook_endpoints": [
            _webhook_endpoint_metadata(endpoint) for endpoint in webhook_endpoints
        ],
        "counts": {
            "agents": len(agents),
            "conversations": len(conversations),
            "end_users": len(end_users),
            "campaigns": len(campaigns),
            "campaign_contacts": len(campaign_contacts),
            "calls": len(calls),
            "knowledge_documents": len(knowledge_documents),
            "channels": len(channels),
            "integrations": len(integrations),
            "guardrails": len(guardrails),
            "procedures": len(procedures),
            "workflow": len(workflows),
            "tools": len(tools),
            "tests": len(tests),
            "test_runs": len(test_runs),
            "versions": len(versions),
            "issues": len(issues),
            "phone_numbers": len(phone_numbers),
            "webhook_endpoints": len(webhook_endpoints),
        },
    }

    filename = f"{workspace.slug}-data-export.json"
    return JSONResponse(
        content=jsonable_encoder(payload),
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def _delete_rows(session: TenantSession, model: Any) -> int:
    rows = session.exec(select(model)).all()
    for row in rows:
        session.delete(row)
    return len(rows)


def _merge(target: dict[str, int], extra: dict[str, int]) -> None:
    for key, value in extra.items():
        target[key] = target.get(key, 0) + value


def _purge_conversations(
    session: TenantSession,
) -> tuple[dict[str, int], dict[str, int]]:
    conversations = session.exec(select(Conversation)).all()
    conversation_ids = [conversation.id for conversation in conversations]

    deleted: dict[str, int] = {}
    unlinked: dict[str, int] = {}

    if conversation_ids:
        # Private recording media must not outlive the conversation it belongs
        # to. Request deletion before the calls are unlinked.
        from app.recordings import request_recordings_for_calls

        call_ids = list(
            session.exec(
                select(Call.id).where(Call.conversation_id.in_(conversation_ids))
            ).all()
        )
        request_recordings_for_calls(
            session, call_ids, reason="conversation_purge"
        )

    # Runtime sessions point at conversations with a foreign key, so remove them first.
    deleted["runtime_sessions"] = _delete_rows(session, RuntimeSession)

    if conversation_ids:
        tool_calls = session.exec(
            select(ToolCall).where(ToolCall.conversation_id.in_(conversation_ids))
        ).all()
        for tool_call in tool_calls:
            session.delete(tool_call)
        deleted["tool_calls"] = len(tool_calls)

        calls = session.exec(select(Call).where(Call.conversation_id.in_(conversation_ids))).all()
        for call in calls:
            call.conversation_id = None
            session.add(call)
        unlinked["calls"] = len(calls)

        issues = session.exec(
            select(Issue).where(Issue.conversation_id.in_(conversation_ids))
        ).all()
        for issue in issues:
            issue.conversation_id = None
            session.add(issue)
        unlinked["issues"] = len(issues)

    for conversation in conversations:
        session.delete(conversation)
    deleted["conversations"] = len(conversations)

    return deleted, unlinked


def _purge_end_users(
    session: TenantSession,
) -> tuple[dict[str, int], dict[str, int]]:
    end_users = session.exec(select(EndUser)).all()
    end_user_ids = [end_user.id for end_user in end_users]

    unlinked: dict[str, int] = {}
    if end_user_ids:
        conversations = session.exec(
            select(Conversation).where(Conversation.end_user_id.in_(end_user_ids))
        ).all()
        for conversation in conversations:
            conversation.end_user_id = None
            session.add(conversation)
        unlinked["conversations"] = len(conversations)

    for end_user in end_users:
        session.delete(end_user)
    return {"end_users": len(end_users)}, unlinked


def _purge_campaigns(
    session: TenantSession,
) -> tuple[dict[str, int], dict[str, int]]:
    """Cancel dispatch for every campaign, then delete dispatch history.

    Reuses :func:`app.campaign_dispatch.cancel_campaign_dispatch` so a queued
    contact cannot be dialed after its rows are gone: pending jobs are cancelled
    and the job row is removed inside the caller's transaction, which makes the
    worker's final request fence reject the stale claim. Call history is
    preserved and unlinked from the campaign/attempt rows that disappear, so no
    row points at deleted history.
    """

    from app.call_control import is_terminal, mark_call_failed
    from app.campaign_dispatch import (
        IN_FLIGHT_JOB_STATUSES,
        PENDING_JOB_STATUSES,
        cancel_campaign_dispatch,
    )

    campaigns = session.exec(select(OutboundCampaign)).all()
    deleted: dict[str, int] = {
        "campaigns": 0,
        "campaign_contacts": 0,
        "campaign_attempts": 0,
        "campaign_jobs": 0,
        "campaign_runs": 0,
        "campaign_jobs_cancelled": 0,
        "campaign_in_flight": 0,
    }
    unlinked: dict[str, int] = {}

    for campaign in campaigns:
        # Snapshot the queues before pause_campaign rewrites pending job statuses.
        # A request already past the dialing boundary is reported as in flight,
        # never as cancelled.
        in_flight = session.exec(
            select(CampaignDispatchJob).where(
                CampaignDispatchJob.campaign_id == campaign.id,
                CampaignDispatchJob.status.in_(IN_FLIGHT_JOB_STATUSES),
            )
        ).all()
        pending = session.exec(
            select(CampaignDispatchJob).where(
                CampaignDispatchJob.campaign_id == campaign.id,
                CampaignDispatchJob.status.in_(PENDING_JOB_STATUSES),
            )
        ).all()
        attempt_ids = list(
            session.exec(
                select(CampaignAttempt.id).where(
                    CampaignAttempt.campaign_id == campaign.id
                )
            ).all()
        )

        # An in-flight attempt whose request may not have left the worker is
        # owned by nobody once the job row is gone. Record the failed dispatch on
        # the surviving call instead of leaving it looking dialable.
        in_flight_attempts = session.exec(
            select(CampaignAttempt).where(
                CampaignAttempt.campaign_id == campaign.id,
                CampaignAttempt.status.in_(IN_FLIGHT_JOB_STATUSES),
            )
        ).all()
        for attempt in in_flight_attempts:
            call = session.get(Call, attempt.call_id) if attempt.call_id else None
            if call is None or is_terminal(call.status):
                continue
            if (
                call.carrier_request_state in {"accepted", "ambiguous"}
                or call.provider_call_id
            ):
                continue
            mark_call_failed(session, call, "Campaign purged before dispatch")

        counts = cancel_campaign_dispatch(session, campaign)
        deleted["campaign_attempts"] += counts["attempts"]
        deleted["campaign_jobs"] += counts["jobs"]
        deleted["campaign_runs"] += counts["runs"]
        deleted["campaign_contacts"] += counts["contacts"]
        deleted["campaign_jobs_cancelled"] += len(pending)
        deleted["campaign_in_flight"] += len(in_flight)

        # Preserve call history but remove every pointer into the campaign and
        # attempt rows that are about to disappear.
        calls = session.exec(select(Call).where(Call.campaign_id == campaign.id)).all()
        seen = {call.id for call in calls}
        if attempt_ids:
            linked = session.exec(
                select(Call).where(Call.campaign_attempt_id.in_(attempt_ids))
            ).all()
            for call in linked:
                if call.id not in seen:
                    seen.add(call.id)
                    calls.append(call)
        for call in calls:
            call.campaign_id = None
            call.campaign_attempt_id = None
            session.add(call)
        unlinked["calls"] = unlinked.get("calls", 0) + len(calls)

        session.delete(campaign)
        deleted["campaigns"] += 1

    return deleted, unlinked


def _purge_knowledge(
    session: TenantSession,
) -> tuple[dict[str, int], dict[str, int]]:
    documents = session.exec(
        select(KnowledgeDocument)
        .order_by(KnowledgeDocument.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    deleted = {"knowledge_jobs": 0, "knowledge_chunks": 0, "knowledge_documents": 0}
    try:
        for document in documents:
            _merge(deleted, delete_document_records(session, document))
    except StorageError as exc:
        raise HTTPException(
            status_code=503, detail="Source cleanup failed; retry purging knowledge"
        ) from exc
    return deleted, {}


def _purge_all(
    session: TenantSession,
) -> tuple[dict[str, int], dict[str, int]]:
    """Delete customer data while keeping workspace configuration and access."""

    deleted: dict[str, int] = {}
    unlinked: dict[str, int] = {}

    # Request private recording cleanup before call rows are removed. The
    # recording rows keep their workspace and account identity, so deletion can
    # finish asynchronously even after the calls are gone.
    from app.recordings import request_recordings_for_workspace

    request_recordings_for_workspace(
        session, session.workspace_id, reason="data_purge"
    )

    for purge in (
        _purge_conversations,
        _purge_end_users,
        _purge_campaigns,
        _purge_knowledge,
    ):
        scope_deleted, scope_unlinked = purge(session)
        _merge(deleted, scope_deleted)
        _merge(unlinked, scope_unlinked)

    # Customer activity that is not part of the narrower scopes.
    for key, model in (
        ("calls", Call),
        ("issues", Issue),
        ("analytics_daily", AnalyticsDaily),
        ("webhook_deliveries", WebhookDelivery),
        ("tool_calls", ToolCall),
    ):
        deleted[key] = deleted.get(key, 0) + _delete_rows(session, model)

    return deleted, unlinked


@router.post("/purge", response_model=PurgeResponse)
def purge_workspace_data(
    payload: PurgeRequest,
    principal: AdminDep,
    session: WorkspaceSessionDep,
) -> PurgeResponse:
    scope = payload.scope.strip().lower()
    if scope not in PURGE_SCOPES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unknown purge scope '{payload.scope}'. Allowed: {', '.join(PURGE_SCOPES)}",
        )

    workspace_name = principal.workspace.name.strip()
    expected = {workspace_name.lower(), f"purge {workspace_name}".lower()}
    if payload.confirmation.strip().lower() not in expected:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Confirmation phrase does not match this workspace. Type the workspace "
                f"name or 'PURGE {workspace_name}'."
            ),
        )

    if scope == "conversations":
        deleted, unlinked = _purge_conversations(session)
    elif scope == "end_users":
        deleted, unlinked = _purge_end_users(session)
    elif scope == "campaigns":
        deleted, unlinked = _purge_campaigns(session)
    elif scope == "knowledge":
        deleted, unlinked = _purge_knowledge(session)
    else:
        deleted, unlinked = _purge_all(session)

    index_job = None
    if scope in {"knowledge", "all"}:
        now = utcnow()
        touch_index(session, session.workspace_id, now=now)
        index_job, _created = request_index_build(
            session,
            workspace_id=session.workspace_id,
            requested_by=principal.user.id,
            reason="workspace_purge",
            now=now,
        )
    session.commit()
    if index_job is not None and index_job.status == "queued":
        publish_index_job(index_job.id, session.workspace_id)
    dispositions = {
        key: deleted.pop(key)
        for key in ("campaign_jobs_cancelled", "campaign_in_flight")
        if key in deleted
    }
    return PurgeResponse(
        scope=scope,
        deleted=deleted,
        unlinked=unlinked,
        dispositions=dispositions,
        deleted_total=sum(deleted.values()),
        purged_at=utcnow(),
    )


def _retention_read(workspace: Any) -> RetentionRead:
    return RetentionRead(
        workspace_id=workspace.id,
        workspace_name=workspace.name,
        retention_days=workspace.retention_days,
        recording_enabled=workspace.recording_enabled,
        recording_consent_mode=workspace.recording_consent_mode,
        recording_retention_days=workspace.recording_retention_days,
        recording_disclosure_text=workspace.recording_disclosure_text,
        storage=RETENTION_STORAGE,
        updated_at=workspace.updated_at,
    )


@router.get("/retention", response_model=RetentionRead)
def get_retention(principal: PrincipalDep) -> RetentionRead:
    return _retention_read(principal.workspace)


@router.patch("/retention", response_model=RetentionRead)
def update_retention(
    payload: RetentionUpdate,
    principal: AdminDep,
    session: WorkspaceSessionDep,
) -> RetentionRead:
    workspace = principal.workspace
    data = payload.model_dump(exclude_unset=True)
    for field_name, value in data.items():
        if value is not None:
            setattr(workspace, field_name, value)
    workspace.updated_at = utcnow()
    session.add(workspace)
    session.commit()
    session.refresh(workspace)
    return _retention_read(workspace)
