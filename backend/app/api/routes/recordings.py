"""Typed, workspace-authorized call recording APIs.

Browser contracts expose lifecycle state and our own media endpoints only. They
never contain storage keys, bucket names, carrier credentials, provider media
URLs, or the carrier recording SID. Playback supports HTTP byte ranges; download
and export stream bounded data.
"""

from __future__ import annotations

import io
import json
import zipfile

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from sqlmodel import select

from app.api.deps import PrincipalDep, WorkspaceSessionDep
from app.models import (
    Call,
    CallRecording,
    CallRecordingPolicy,
    PhoneNumber,
    RecordingConsentEvent,
    utcnow,
)
from app.recording_storage import (
    RecordingMissingError,
    RecordingStorageError,
    get_recording_storage,
)
from app.schemas import (
    CallRecordingRead,
    CallRecordingState,
    RecordingConsentEventRead,
    RecordingConsentRequest,
    RecordingDeleteResponse,
    RecordingPolicyRead,
    RecordingStartResponse,
)

router = APIRouter(tags=["recordings"], prefix="/calls")


def _get_call(session, call_id: str) -> Call:
    call = session.get(Call, call_id)
    if call is None:
        raise HTTPException(status_code=404, detail="Call not found")
    return call


def _get_policy(session, call_id: str) -> CallRecordingPolicy:
    policy = session.exec(
        select(CallRecordingPolicy).where(CallRecordingPolicy.call_id == call_id)
    ).first()
    if policy is None:
        raise HTTPException(status_code=404, detail="Recording policy not found")
    return policy


def _latest_recording(session, policy: CallRecordingPolicy) -> CallRecording | None:
    return session.exec(
        select(CallRecording)
        .where(CallRecording.policy_id == policy.id)
        .order_by(CallRecording.created_at.desc(), CallRecording.id.desc())
    ).first()


def _recording_read(recording: CallRecording | None) -> CallRecordingRead | None:
    if recording is None:
        return None
    from app.session_lifecycle import as_utc

    playable = (
        recording.status == "available"
        and bool(recording.storage_key)
        and (recording.expires_at is None or as_utc(recording.expires_at) > as_utc(utcnow()))
    )
    return CallRecordingRead(
        id=recording.id,
        status=recording.status,
        channels=recording.channels,
        format=recording.media_format,
        duration_sec=recording.duration_sec,
        size_bytes=recording.size_bytes,
        requested_at=recording.requested_at,
        available_at=recording.available_at,
        expires_at=recording.expires_at,
        deleted_at=recording.deleted_at,
        failure_reason=recording.failure_reason,
        deletion_status=(
            "pending"
            if recording.status == "deletion_pending"
            else "deleted"
            if recording.status in {"deleted", "expired"}
            else "none"
        ),
        can_play=playable,
        can_download=playable,
        can_export=playable,
        can_delete=recording.status != "deleted",
    )


def _policy_read(policy: CallRecordingPolicy) -> RecordingPolicyRead:
    return RecordingPolicyRead(
        enabled=policy.enabled,
        mode=policy.mode,
        status=policy.status,
        blocked_reason=policy.blocked_reason,
        disclosure_text=policy.disclosure_text,
        disclosure_required=policy.disclosure_required,
        consent_required=policy.consent_required,
        consent_methods=list(policy.consent_methods),
        disclosure_played_at=policy.disclosure_played_at,
        consent_granted_at=policy.consent_granted_at,
        consent_withdrawn_at=policy.consent_withdrawn_at,
        capture_started_at=policy.capture_started_at,
    )


def _event_read(event: RecordingConsentEvent) -> RecordingConsentEventRead:
    evidence = event.evidence if isinstance(event.evidence, dict) else {}
    return RecordingConsentEventRead(
        event_type=event.event_type,
        method=event.method,
        actor_type=event.actor_type,
        occurred_at=event.occurred_at,
        note=str(evidence.get("note", ""))[:500],
    )


def _state(session, call: Call, policy: CallRecordingPolicy) -> CallRecordingState:
    events = session.exec(
        select(RecordingConsentEvent)
        .where(RecordingConsentEvent.policy_id == policy.id)
        .order_by(RecordingConsentEvent.occurred_at, RecordingConsentEvent.id)
    ).all()
    return CallRecordingState(
        call_id=call.id,
        policy=_policy_read(policy),
        recording=_recording_read(_latest_recording(session, policy)),
        consent_events=[_event_read(event) for event in events],
        legacy_recording_url=call.recording_url or "",
    )


def _get_playable(session, call_id: str) -> tuple[Call, CallRecording]:
    call = _get_call(session, call_id)
    policy = _get_policy(session, call_id)
    recording = _latest_recording(session, policy)
    if recording is None or recording.status != "available" or not recording.storage_key:
        raise HTTPException(status_code=404, detail="Recording media is not available")
    from app.session_lifecycle import as_utc

    if recording.expires_at is not None and as_utc(recording.expires_at) <= as_utc(utcnow()):
        raise HTTPException(status_code=410, detail="Recording media has expired")
    if policy.status in {"withdrawn", "disabled"}:
        raise HTTPException(status_code=410, detail="Recording access was withdrawn")
    return call, recording


@router.get("/{call_id}/recording", response_model=CallRecordingState)
def get_call_recording(call_id: str, session: WorkspaceSessionDep) -> CallRecordingState:
    call = _get_call(session, call_id)
    policy = session.exec(
        select(CallRecordingPolicy).where(CallRecordingPolicy.call_id == call_id)
    ).first()
    if policy is None:
        # Viewing a legacy call must not create a new capture entitlement.
        return CallRecordingState(
            call_id=call.id,
            policy=RecordingPolicyRead(
                enabled=False,
                mode="none",
                status="disabled",
                blocked_reason="legacy_no_policy",
                disclosure_text="",
                disclosure_required=False,
                consent_required=False,
                consent_methods=[],
                disclosure_played_at=None,
                consent_granted_at=None,
                consent_withdrawn_at=None,
                capture_started_at=None,
            ),
            recording=None,
            legacy_recording_url=call.recording_url or "",
        )
    return _state(session, call, policy)


@router.post("/{call_id}/recording/consent", response_model=CallRecordingState)
def record_call_consent(
    call_id: str,
    payload: RecordingConsentRequest,
    session: WorkspaceSessionDep,
    principal: PrincipalDep,
) -> CallRecordingState:
    """Record typed disclosure/consent evidence for a call.

    ``grant`` is not sufficient when the policy requires disclosure evidence that
    has not been recorded. ``withdraw`` stops capture and requests deletion of
    any media already captured.
    """

    from app.recordings import (
        ConsentWithdrawnError,
        enqueue_capture_start,
        publish_job_refs,
        record_consent,
        record_disclosure_played,
        withdraw_consent,
    )

    call = _get_call(session, call_id)
    policy = _get_policy(session, call_id)
    if policy.status == "disabled":
        raise HTTPException(status_code=409, detail="Recording is disabled for this call")
    idempotency = payload.idempotency_key.strip()
    base_key = idempotency or (
        f"{policy.id}:{payload.action}:{payload.method}:{principal.user.id}:{payload.note[:80]}"
    )
    evidence = {
        "note": payload.note,
        "source": payload.method,
        "disclosure_attested": payload.disclosure_attested,
    }
    jobs = []
    try:
        if payload.action == "disclosure_played":
            record_disclosure_played(
                session,
                policy,
                method=payload.method,
                actor_type="workspace_member",
                actor_id=principal.user.id,
                event_key=f"{base_key}:disclosure",
                evidence=evidence,
            )
        elif payload.action in {"grant", "prior_consent"}:
            _, jobs = record_consent(
                session,
                policy,
                granted=True,
                method=payload.method,
                actor_type="workspace_member",
                actor_id=principal.user.id,
                event_key=f"{base_key}:grant",
                evidence={**evidence, "prior_consent": payload.action == "prior_consent"},
            )
        elif payload.action == "deny":
            _, jobs = record_consent(
                session,
                policy,
                granted=False,
                method=payload.method,
                actor_type="workspace_member",
                actor_id=principal.user.id,
                event_key=f"{base_key}:deny",
                evidence=evidence,
            )
        else:
            _, jobs = withdraw_consent(
                session,
                policy,
                method=payload.method,
                actor_type="workspace_member",
                actor_id=principal.user.id,
                event_key=f"{base_key}:withdraw",
                evidence=evidence,
            )
    except ConsentWithdrawnError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if policy.status == "ready":
        start_job = enqueue_capture_start(session, policy, call)
        if start_job is not None:
            jobs.append(start_job)
    session.commit()
    publish_job_refs([(job.id, job.workspace_id) for job in jobs])
    return _state(session, call, policy)


@router.post("/{call_id}/recording/start", response_model=RecordingStartResponse)
def start_call_recording(
    call_id: str, session: WorkspaceSessionDep
) -> RecordingStartResponse:
    """Durably (re)request capture without a synchronous carrier call."""

    from app.recordings import enqueue_capture_start, publish_job_refs

    call = _get_call(session, call_id)
    policy = _get_policy(session, call_id)
    if policy.status in {"disabled", "blocked", "withdrawn"}:
        raise HTTPException(
            status_code=409,
            detail=f"Recording cannot start while policy is {policy.status}",
        )
    number = session.get(PhoneNumber, call.phone_number_id)
    if number is None:
        raise HTTPException(status_code=404, detail="Call number not found")
    if policy.status == "failed":
        # Explicit operator retry after a definite provider failure.
        policy.status = "ready"
        policy.capture_started_at = None
        policy.blocked_reason = ""
        policy.updated_at = utcnow()
        session.add(policy)
    job = enqueue_capture_start(session, policy, call, now=utcnow())
    session.commit()
    if job is not None:
        publish_job_refs([(job.id, job.workspace_id)])
    recording = _latest_recording(session, policy)
    return RecordingStartResponse(
        status="requested" if job is not None else policy.status,
        recording=_recording_read(recording) if recording is not None else None,
    )


def _parse_range(header: str, size: int) -> tuple[int, int] | None:
    if not header:
        return None
    value = header.strip()
    if not value.lower().startswith("bytes="):
        raise HTTPException(
            status_code=416, headers={"Content-Range": f"bytes */{size}"}
        )
    spec = value[6:].strip()
    if not spec or "," in spec:
        raise HTTPException(
            status_code=416, headers={"Content-Range": f"bytes */{size}"}
        )
    start_text, _, end_text = spec.partition("-")
    try:
        if start_text == "":
            suffix = int(end_text)
            if suffix <= 0:
                raise ValueError
            start = max(0, size - suffix)
            end = size - 1
        else:
            start = int(start_text)
            end = int(end_text) if end_text else size - 1
    except ValueError as exc:
        raise HTTPException(
            status_code=416, headers={"Content-Range": f"bytes */{size}"}
        ) from exc
    if start < 0 or start >= size or end < start:
        raise HTTPException(
            status_code=416, headers={"Content-Range": f"bytes */{size}"}
        )
    return start, min(end, size - 1)


def _media_headers(
    call_id: str, *, attachment: bool, length: int, start: int, end: int, size: int
) -> dict:
    filename = f"call-{call_id}-recording.mp3"
    disposition = "attachment" if attachment else "inline"
    headers = {
        "Content-Length": str(end - start + 1),
        "Accept-Ranges": "bytes",
        "Cache-Control": "private, no-store",
        "Content-Disposition": f'{disposition}; filename="{filename}"',
        "X-Content-Type-Options": "nosniff",
    }
    if (start, end) != (0, size - 1):
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    return headers


@router.get("/{call_id}/recording/media")
def stream_call_recording(call_id: str, request: Request, session: WorkspaceSessionDep) -> Response:
    _, recording = _get_playable(session, call_id)
    storage = get_recording_storage()
    try:
        size = storage.size(recording.workspace_id, recording.storage_key)
    except RecordingMissingError as exc:
        raise HTTPException(status_code=410, detail="Recording media is missing") from exc
    except RecordingStorageError as exc:
        raise HTTPException(status_code=503, detail="Recording storage is unavailable") from exc
    requested = _parse_range(request.headers.get("range", ""), size)
    start, end = requested if requested is not None else (0, size - 1)
    headers = _media_headers(
        call_id, attachment=False, length=end - start + 1, start=start, end=end, size=size
    )
    if requested is not None:
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    return StreamingResponse(
        storage.iter_range(recording.workspace_id, recording.storage_key, start, end),
        status_code=206 if requested is not None else 200,
        media_type="audio/mpeg",
        headers=headers,
    )


@router.get("/{call_id}/recording/download")
def download_call_recording(
    call_id: str, session: WorkspaceSessionDep
) -> Response:
    _, recording = _get_playable(session, call_id)
    storage = get_recording_storage()
    try:
        size = storage.size(recording.workspace_id, recording.storage_key)
    except RecordingMissingError as exc:
        raise HTTPException(status_code=410, detail="Recording media is missing") from exc
    except RecordingStorageError as exc:
        raise HTTPException(status_code=503, detail="Recording storage is unavailable") from exc
    headers = _media_headers(
        call_id, attachment=True, length=size, start=0, end=size - 1, size=size
    )
    return StreamingResponse(
        storage.iter_range(recording.workspace_id, recording.storage_key, 0, size - 1),
        media_type="audio/mpeg",
        headers=headers,
    )


@router.get("/{call_id}/recording/export")
def export_call_recording(call_id: str, session: WorkspaceSessionDep) -> Response:
    """Export metadata and, when available, media as a bounded ZIP."""

    from app.core.config import get_settings

    call = _get_call(session, call_id)
    policy = _get_policy(session, call_id)
    recording = _latest_recording(session, policy)
    state = _state(session, call, policy)
    metadata = {
        "schema_version": "1.0",
        "exported_at": utcnow().isoformat(),
        "call": {
            "id": call.id,
            "direction": call.direction,
            "from_number": call.from_number,
            "to_number": call.to_number,
            "status": call.status,
            "started_at": call.started_at.isoformat(),
            "ended_at": call.ended_at.isoformat() if call.ended_at else None,
        },
        "policy": state.policy.model_dump(mode="json"),
        "recording": state.recording.model_dump(mode="json") if state.recording else None,
        "consent_events": [event.model_dump(mode="json") for event in state.consent_events],
        "legacy_recording_url": state.legacy_recording_url,
    }
    settings = get_settings()
    media = b""
    if recording is not None and recording.status == "available" and recording.storage_key:
        _get_playable(session, call_id)
        storage = get_recording_storage()
        try:
            size = storage.size(recording.workspace_id, recording.storage_key)
            if size > settings.recording_max_export_bytes:
                raise HTTPException(
                    status_code=413, detail="Recording export exceeds the configured limit"
                )
            media = storage.read(recording.workspace_id, recording.storage_key)
        except RecordingMissingError as exc:
            raise HTTPException(status_code=410, detail="Recording media is missing") from exc
        except RecordingStorageError as exc:
            raise HTTPException(status_code=503, detail="Recording storage is unavailable") from exc
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            "metadata.json",
            json.dumps(metadata, indent=2, sort_keys=True, default=str),
        )
        if media:
            archive.writestr("recording.mp3", media)
    payload = buffer.getvalue()
    if len(payload) > settings.recording_max_export_bytes:
        raise HTTPException(
            status_code=413, detail="Recording export exceeds the configured limit"
        )
    return Response(
        content=payload,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="call-{call_id}-recording.zip"',
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.delete("/{call_id}/recording", response_model=RecordingDeleteResponse, status_code=202)
def delete_call_recording(
    call_id: str, session: WorkspaceSessionDep
) -> RecordingDeleteResponse:
    """Request deletion of local and provider copies; retries are durable."""

    from app.recordings import publish_jobs, request_recording_deletion

    _get_call(session, call_id)
    policy = _get_policy(session, call_id)
    recording = _latest_recording(session, policy)
    if recording is None:
        raise HTTPException(status_code=404, detail="No recording exists for this call")
    if recording.status == "deleted":
        return RecordingDeleteResponse(status="deleted", recording_id=recording.id)
    job = request_recording_deletion(
        session, recording, reason="workspace_delete", now=utcnow()
    )
    session.commit()
    if job is not None:
        publish_jobs([job])
    return RecordingDeleteResponse(status="deletion_pending", recording_id=recording.id)
