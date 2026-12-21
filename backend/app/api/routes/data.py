"""Workspace data export, purge, and retention endpoints.

Everything here is tenant scoped through :class:`TenantSession`. The workspace
itself is read from the authenticated principal because ``Workspace`` has no
``workspace_id`` column for the tenant session to filter on.
"""

from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import update
from sqlmodel import select
from starlette.background import BackgroundTask

from app.api.deps import AdminDep, PrincipalDep, WorkspaceSessionDep
from app.core.db import TenantSession
from app.export import ExportError, build_export_artifact
from app.knowledge_indexes import touch_index
from app.knowledge_jobs import delete_document_records
from app.models import (
    AnalyticsDaily,
    Call,
    CallRecordingPolicy,
    CampaignAttempt,
    CampaignDispatchJob,
    Conversation,
    EndUser,
    Issue,
    KnowledgeDocument,
    KnowledgeIndex,
    KnowledgeIndexChunk,
    KnowledgeIndexDocument,
    KnowledgeIndexJob,
    KnowledgeIndexVersion,
    OutboundCampaign,
    RecordingConsentEvent,
    RuntimeSession,
    ToolCall,
    WebhookDelivery,
    WebhookDeliveryAttempt,
    WebhookDeliveryJob,
    Workspace,
    WorkspacePurgeMarker,
    utcnow,
)
from app.storage import StorageError
from app.webhook_delivery import JOB_RUNNING

router = APIRouter(tags=["data"], prefix="/data")

RETENTION_STORAGE = "workspaces.retention_days"

PURGE_SCOPES = ("conversations", "end_users", "campaigns", "knowledge", "all")


class PurgeRequest(BaseModel):
    """An explicit confirmation for the authenticated workspace's selected data scope."""

    confirmation: str = Field(
        min_length=1, max_length=240,
        description="Exact purge_confirmation_phrase returned by GET /data/retention.",
    )
    scope: str = Field(min_length=1, max_length=32)
    workspace_id: str | None = Field(
        default=None, min_length=1, max_length=64,
        description="Optional expected workspace ID; does not select or authorize a workspace.",
    )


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
    purge_confirmation_phrase: str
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


@router.get("/export")
def export_workspace_data(
    principal: AdminDep,
    session: WorkspaceSessionDep,
) -> FileResponse:
    """Stream a tenant-scoped JSON archive with secrets removed.

    The payload is written incrementally to a temporary artifact from a single
    consistent database snapshot (see :mod:`app.export`), so peak memory stays
    bounded and the file is served from disk. The artifact is removed once the
    response finishes, fails, or is disconnected.
    """

    try:
        artifact = build_export_artifact(
            workspace=principal.workspace, session=session
        )
    except ExportError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    return FileResponse(
        artifact.path,
        media_type="application/json",
        filename=artifact.filename,
        background=BackgroundTask(artifact.cleanup),
    )


def _delete_rows(session: TenantSession, model: Any, *criteria: Any) -> int:
    rows = session.exec(select(model).where(*criteria)).all()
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


def _sanitize_release_snapshots(session: TenantSession, revoked_at) -> int:
    """Strip embedded knowledge from every release in the workspace.

    ``AgentRelease`` rows are immutable through the ORM (a ``before_update``
    listener raises), so the sanitizing update is issued as a Core statement,
    which bypasses the mapper listener. The digest is recomputed with the same
    algorithm as publication so the frozen release stays internally consistent,
    and every non-knowledge field is preserved.
    """

    from app.publication import AgentRelease, snapshot_digest, strip_embedded_knowledge

    releases = session.exec(select(AgentRelease)).all()
    for release in releases:
        cleaned = strip_embedded_knowledge(release.snapshot)
        session.execute(
            update(AgentRelease)
            .where(
                AgentRelease.id == release.id,
                AgentRelease.workspace_id == release.workspace_id,
            )
            .values(
                snapshot=cleaned,
                knowledge_index_version_id=None,
                digest=snapshot_digest(cleaned),
            )
            .execution_options(synchronize_session=False)
        )
        session.expire(release)
    return len(releases)


def _sanitize_session_snapshots(session: TenantSession) -> int:
    """Strip embedded knowledge from every runtime session's pinned snapshot."""

    from app.publication import strip_embedded_knowledge

    runtimes = session.exec(select(RuntimeSession)).all()
    for runtime in runtimes:
        cleaned = strip_embedded_knowledge(runtime.execution_snapshot)
        session.execute(
            update(RuntimeSession)
            .where(
                RuntimeSession.id == runtime.id,
                RuntimeSession.workspace_id == runtime.workspace_id,
            )
            .values(execution_snapshot=cleaned, knowledge_index_version_id=None)
            .execution_options(synchronize_session=False)
        )
        session.expire(runtime)
    return len(runtimes)


def _purge_knowledge(
    session: TenantSession,
) -> tuple[dict[str, int], dict[str, int]]:
    """Revoke and remove all customer knowledge for the workspace.

    The revocation boundary is written inside this transaction, so it takes
    effect at commit and is never cleared by a later non-knowledge purge. Live
    documents/chunks/jobs are deleted (their uploaded bytes are scheduled for
    durable cleanup), and every stored index row (copied chunk text, embeddings,
    document manifests and immutable versions) is removed. Frozen releases and
    running sessions are sanitized so no snapshot keeps retrievable material.
    """

    purge_now = utcnow()
    marker = session.get(WorkspacePurgeMarker, session.workspace_id)
    if marker is None:
        marker = WorkspacePurgeMarker(workspace_id=session.workspace_id)
    marker.knowledge_revoked_at = purge_now
    marker.updated_at = purge_now
    session.add(marker)

    documents = session.exec(
        select(KnowledgeDocument)
        .order_by(KnowledgeDocument.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    deleted = {"knowledge_jobs": 0, "knowledge_chunks": 0, "knowledge_documents": 0}
    unlinked: dict[str, int] = {}
    try:
        for document in documents:
            _merge(deleted, delete_document_records(session, document))
    except StorageError as exc:
        raise HTTPException(
            status_code=503, detail="Source cleanup failed; retry purging knowledge"
        ) from exc

    # Stored index material: copied chunk text/embeddings, document manifests,
    # build jobs and immutable versions. Delete children before the rows they
    # reference so PostgreSQL's immediate foreign keys stay satisfied.
    index_chunks = session.exec(select(KnowledgeIndexChunk)).all()
    for row in index_chunks:
        session.delete(row)
    deleted["knowledge_index_chunks"] = len(index_chunks)

    index_documents = session.exec(select(KnowledgeIndexDocument)).all()
    for row in index_documents:
        session.delete(row)
    deleted["knowledge_index_documents"] = len(index_documents)

    index_jobs = session.exec(select(KnowledgeIndexJob)).all()
    for row in index_jobs:
        session.delete(row)
    deleted["knowledge_index_jobs"] = len(index_jobs)

    versions = session.exec(select(KnowledgeIndexVersion)).all()
    for row in versions:
        session.delete(row)
    deleted["knowledge_index_versions"] = len(versions)
    session.flush()

    index = session.get(KnowledgeIndex, session.workspace_id)
    if index is not None:
        index.active_version_id = None
        index.building_job_id = None
        index.active_version_stale = True
        index.rebuild_requested = False
        index.updated_at = purge_now
        session.add(index)

    # Remove knowledge that outlives the rows it was captured into.
    unlinked["agent_release_snapshots"] = _sanitize_release_snapshots(session, purge_now)
    unlinked["runtime_session_snapshots"] = _sanitize_session_snapshots(session)
    return deleted, unlinked


def _purge_all(
    session: TenantSession,
) -> tuple[dict[str, int], dict[str, int]]:
    """Delete customer data while keeping workspace configuration and access."""

    deleted: dict[str, int] = {}
    unlinked: dict[str, int] = {}

    # Record the per-workspace webhook boundary inside this transaction so it
    # takes effect at commit. Delivery intent created at or before the purge
    # instant is discarded by producers, workers and recovery even when a stale
    # queue message arrives later. The marker is upserted so repeated purges keep
    # only the newest boundary and never clear knowledge revocation.
    purge_now = utcnow()
    marker = session.get(WorkspacePurgeMarker, session.workspace_id)
    if marker is None:
        marker = WorkspacePurgeMarker(workspace_id=session.workspace_id)
    marker.webhook_cutoff_at = purge_now
    marker.updated_at = purge_now
    session.add(marker)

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

    # Durable webhook state. A send whose request may already have left the
    # worker is reported as in flight, never as cancelled; the caller moves that
    # key into dispositions so it is not counted as a deleted row. Attempt
    # history is removed before the jobs it points at, and endpoint
    # configuration is deliberately preserved.
    # Claim and finalization also lock the job before touching attempts. Once
    # these locks are held, classify and delete the same set of jobs.
    webhook_jobs = session.exec(
        select(WebhookDeliveryJob)
        .order_by(WebhookDeliveryJob.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    deleted["webhook_in_flight"] = sum(job.status == JOB_RUNNING for job in webhook_jobs)
    deleted["webhook_delivery_attempts"] = _delete_rows(
        session,
        WebhookDeliveryAttempt,
        WebhookDeliveryAttempt.job_id.in_([job.id for job in webhook_jobs]),
    )
    for job in webhook_jobs:
        session.delete(job)
    deleted["webhook_delivery_jobs"] = len(webhook_jobs)

    # Customer activity that is not part of the narrower scopes.
    for key, model in (
        ("calls", Call),
        ("issues", Issue),
        ("analytics_daily", AnalyticsDaily),
        ("webhook_deliveries", WebhookDelivery),
        ("tool_calls", ToolCall),
    ):
        deleted[key] = deleted.get(key, 0) + _delete_rows(session, model)

    # Recording policies and consent evidence are anchored to their call row.
    # Once the calls are gone no row may keep pointing at deleted history: the
    # policy carries disclosure/consent material and the evidence rows carry
    # consent facts, so both are removed for the calls this purge deleted. The
    # recorded media itself keeps its own asynchronous deletion workflow.
    session.flush()
    live_call_ids = set(session.exec(select(Call.id)).all())
    purged_policies = 0
    for policy in session.exec(select(CallRecordingPolicy)).all():
        if policy.call_id not in live_call_ids:
            session.delete(policy)
            purged_policies += 1
    if purged_policies:
        deleted["call_recording_policies"] = purged_policies
    purged_events = 0
    for consent_event in session.exec(select(RecordingConsentEvent)).all():
        if consent_event.call_id not in live_call_ids:
            session.delete(consent_event)
            purged_events += 1
    if purged_events:
        deleted["recording_consent_events"] = purged_events

    return deleted, unlinked


def _purge_confirmation_phrase(workspace: Workspace) -> str:
    # A single-line phrase is typeable even for older names containing newlines
    # or surrounding whitespace. The browser renders the server's exact string.
    label = " ".join(workspace.name.split()) or workspace.slug
    return f"PURGE {label}"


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

    workspace = principal.workspace
    if payload.workspace_id is not None and payload.workspace_id != workspace.id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Active workspace changed. Reopen the purge dialog in the intended workspace.",
        )
    expected = _purge_confirmation_phrase(workspace)
    if payload.confirmation != expected:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f'Confirmation phrase does not match this workspace. Type "{expected}" exactly.',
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

    if scope in {"knowledge", "all"}:
        # The purge already reset the workspace index pointer and revoked all
        # prior material. Do not queue a rebuild here: there are no live
        # sources left to snapshot, and a build that predates the boundary
        # must never republish revoked material. A document uploaded later
        # re-arms a fresh build through the normal indexing path.
        touch_index(session, session.workspace_id, now=utcnow())
    session.commit()
    dispositions = {
        key: deleted.pop(key)
        for key in (
            "campaign_jobs_cancelled",
            "campaign_in_flight",
            "webhook_in_flight",
        )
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


def _retention_read(workspace: Workspace) -> RetentionRead:
    return RetentionRead(
        workspace_id=workspace.id,
        workspace_name=workspace.name,
        purge_confirmation_phrase=_purge_confirmation_phrase(workspace),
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
