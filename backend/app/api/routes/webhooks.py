from datetime import timedelta
from hashlib import sha256
from typing import Annotated, Any
from uuid import uuid4

from fastapi import APIRouter, Header, HTTPException, Query, status
from sqlalchemy import String, and_, case, cast, delete, func, literal, or_, union_all
from sqlmodel import Session, select

from app.api.deps import PaginationDep, PrincipalDep, WorkspaceSessionDep
from app.models import (
    AutomationEvent,
    WebhookDelivery,
    WebhookDeliveryAttempt,
    WebhookDeliveryJob,
    WebhookEndpoint,
    utcnow,
)
from app.schemas import (
    WebhookDeliveryAttemptList,
    WebhookDeliveryAttemptRead,
    WebhookDeliveryList,
    WebhookDeliveryRead,
    WebhookEndpointCreate,
    WebhookEndpointList,
    WebhookEndpointRead,
    WebhookEndpointUpdate,
    WebhookEventInfo,
    WebhookSigningSecret,
    WebhookStats,
    WebhookTestResult,
)
from app.webhook_delivery import (
    JOB_BLOCKED,
    JOB_FAILED,
    JOB_QUEUED,
    JOB_SUCCEEDED,
    WebhookDeliveryError,
    schedule_delivery_wakeup,
    schedule_test_delivery,
)
from app.webhooks import (
    EVENT_IDS,
    EVENTS,
    ensure_allowed_url,
    get_signing_secret,
    rotate_signing_secret,
)

router = APIRouter(tags=["webhooks"], prefix="/webhooks")


def get_endpoint_or_404(session: Session, endpoint_id: str) -> WebhookEndpoint:
    endpoint = session.get(WebhookEndpoint, endpoint_id)
    if endpoint is None:
        raise HTTPException(
            status_code=404, detail=f"Webhook endpoint '{endpoint_id}' not found"
        )
    return endpoint


def _job_read(job: WebhookDeliveryJob, *, latency_ms: float = 0) -> WebhookDeliveryRead:
    return WebhookDeliveryRead(
        id=job.id,
        endpoint_id=job.endpoint_id,
        event=job.event,
        event_id=job.event_id,
        status="success" if job.status == JOB_SUCCEEDED else job.status,
        status_code=job.last_status_code,
        attempts=job.attempts,
        latency_ms=latency_ms,
        response_body="",
        error=job.last_error,
        created_at=job.created_at,
    )


def _delivery_window(session: Session, endpoint_id: str) -> tuple[int, float]:
    successes, failures, _last = _delivery_counts(session, endpoint_id=endpoint_id)
    total = successes + failures
    return total, round(successes / total * 100, 1) if total else 100.0


def _delivery_counts(session: Session, *, endpoint_id: str | None = None):
    since = utcnow().replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=6)
    totals, successes, latest = 0, 0, []
    for model, successful, failed in (
        (WebhookDelivery, "success", "failed"),
        (WebhookDeliveryJob, JOB_SUCCEEDED, JOB_FAILED),
    ):
        stmt = select(
            func.count(),
            func.count(case((model.status == successful, 1))),
            func.max(model.created_at),
        ).where(model.created_at >= since, model.status.in_((successful, failed)))
        if endpoint_id is not None:
            stmt = stmt.where(model.endpoint_id == endpoint_id)
        count, success_count, last = session.exec(stmt).one()
        totals += count
        successes += success_count
        if last is not None:
            latest.append(last)
    return successes, totals - successes, max(latest, default=None)


def _endpoint_read(session: Session, endpoint: WebhookEndpoint) -> WebhookEndpointRead:
    deliveries, success_rate = _delivery_window(session, endpoint.id)
    durable_jobs = select(WebhookDeliveryJob).where(WebhookDeliveryJob.endpoint_id == endpoint.id)
    latest = session.exec(
        durable_jobs.where(WebhookDeliveryJob.status.in_((JOB_SUCCEEDED, JOB_FAILED)))
        .order_by(WebhookDeliveryJob.updated_at.desc(), WebhookDeliveryJob.id.desc())
        .limit(1)
    ).first()
    durable_failures = session.exec(
        select(func.count()).select_from(WebhookDeliveryJob).where(
            WebhookDeliveryJob.endpoint_id == endpoint.id, WebhookDeliveryJob.status == JOB_FAILED
        )
    ).one()
    return WebhookEndpointRead(
        id=endpoint.id,
        url=endpoint.url,
        description=endpoint.description,
        events=endpoint.events,
        status="active" if endpoint.status == "active" else "paused",
        health=(
            "failing"
            if deliveries > 0 and success_rate < 90
            else "healthy"
        ),
        max_retries=endpoint.max_retries,
        failure_count=endpoint.failure_count + durable_failures,
        deliveries_7d=deliveries,
        success_rate=success_rate,
        last_delivery_at=latest.updated_at if latest is not None else endpoint.last_delivery_at,
        last_error=latest.last_error if latest is not None else endpoint.last_error,
        created_at=endpoint.created_at,
        updated_at=endpoint.updated_at,
    )


def _validate_events(events: list[str]) -> list[str]:
    cleaned = list(dict.fromkeys(event.strip() for event in events if event.strip()))
    unknown = [event for event in cleaned if event not in EVENT_IDS and event != "*"]
    if unknown:
        raise HTTPException(
            status_code=422, detail=f"Unknown webhook events: {', '.join(unknown)}"
        )
    if not cleaned:
        raise HTTPException(status_code=422, detail="At least one event is required")
    return cleaned


def _validate_url(url: str) -> str:
    try:
        ensure_allowed_url(url)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return url.strip()


@router.get("/events", response_model=list[WebhookEventInfo])
def list_events() -> list[WebhookEventInfo]:
    return [WebhookEventInfo(**event) for event in EVENTS]


@router.get("/stats", response_model=WebhookStats)
def webhook_stats(session: WorkspaceSessionDep) -> WebhookStats:
    endpoints = session.exec(select(WebhookEndpoint)).all()
    reads = [_endpoint_read(session, endpoint) for endpoint in endpoints]
    successes, failures, last_delivery = _delivery_counts(session)
    total = successes + failures
    return WebhookStats(
        endpoints=len(reads),
        active=sum(1 for endpoint in reads if endpoint.status == "active"),
        paused=sum(1 for endpoint in reads if endpoint.status == "paused"),
        failing=sum(1 for endpoint in reads if endpoint.health == "failing"),
        deliveries_7d=sum(endpoint.deliveries_7d for endpoint in reads),
        success_rate=(
            round(successes / total * 100, 1) if total else 100.0
        ),
        last_delivery_at=last_delivery,
    )


@router.get("/signing-secret", response_model=WebhookSigningSecret)
def signing_secret(session: WorkspaceSessionDep) -> WebhookSigningSecret:
    return WebhookSigningSecret(secret=get_signing_secret(session, session.workspace_id))


@router.post("/signing-secret/rotate", response_model=WebhookSigningSecret)
def rotate_secret(session: WorkspaceSessionDep) -> WebhookSigningSecret:
    return WebhookSigningSecret(secret=rotate_signing_secret(session, session.workspace_id))


@router.get("", response_model=WebhookEndpointList)
def list_endpoints(
    session: WorkspaceSessionDep,
    status_filter: Annotated[
        str | None, Query(alias="status", pattern="^(active|paused)$")
    ] = None,
    q: str | None = None,
) -> WebhookEndpointList:
    statement = select(WebhookEndpoint)
    if status_filter:
        statement = statement.where(WebhookEndpoint.status == status_filter)
    if q:
        needle = f"%{q.strip()}%"
        statement = statement.where(
            or_(
                WebhookEndpoint.url.ilike(needle),
                WebhookEndpoint.description.ilike(needle),
            )
        )
    endpoints = session.exec(statement.order_by(WebhookEndpoint.created_at)).all()
    return WebhookEndpointList(
        items=[_endpoint_read(session, endpoint) for endpoint in endpoints],
        total=len(endpoints),
    )


@router.post("", response_model=WebhookEndpointRead, status_code=status.HTTP_201_CREATED)
def create_endpoint(
    payload: WebhookEndpointCreate, session: WorkspaceSessionDep
) -> WebhookEndpointRead:
    endpoint_id = payload.id or f"wh_{uuid4().hex}"
    if session.get(WebhookEndpoint, endpoint_id) is not None:
        raise HTTPException(
            status_code=409, detail=f"Webhook endpoint '{endpoint_id}' already exists"
        )
    endpoint = WebhookEndpoint(
        id=endpoint_id,
        url=_validate_url(payload.url),
        description=payload.description.strip(),
        events=_validate_events(payload.events),
        status=payload.status,
        secret=get_signing_secret(session, session.workspace_id),
        max_retries=payload.max_retries,
    )
    session.add(endpoint)
    session.commit()
    session.refresh(endpoint)
    return _endpoint_read(session, endpoint)


@router.get("/{endpoint_id}", response_model=WebhookEndpointRead)
def get_endpoint(endpoint_id: str, session: WorkspaceSessionDep) -> WebhookEndpointRead:
    return _endpoint_read(session, get_endpoint_or_404(session, endpoint_id))


@router.patch("/{endpoint_id}", response_model=WebhookEndpointRead)
def update_endpoint(
    endpoint_id: str, payload: WebhookEndpointUpdate, session: WorkspaceSessionDep
) -> WebhookEndpointRead:
    endpoint = get_endpoint_or_404(session, endpoint_id)
    data = payload.model_dump(exclude_unset=True)
    if "url" in data and data["url"] is not None:
        endpoint.url = _validate_url(data["url"])
    if "events" in data and data["events"] is not None:
        endpoint.events = _validate_events(data["events"])
    if "description" in data and data["description"] is not None:
        endpoint.description = data["description"].strip()
    if "status" in data and data["status"] is not None:
        endpoint.status = data["status"]
    if "max_retries" in data and data["max_retries"] is not None:
        endpoint.max_retries = data["max_retries"]
    endpoint.updated_at = utcnow()
    session.add(endpoint)
    session.commit()
    session.refresh(endpoint)
    return _endpoint_read(session, endpoint)


@router.delete("/{endpoint_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_endpoint(endpoint_id: str, session: WorkspaceSessionDep) -> None:
    endpoint = session.get(WebhookEndpoint, endpoint_id, with_for_update=True)
    if endpoint is None:
        raise HTTPException(status_code=404, detail="Webhook endpoint not found")
    job_ids = session.exec(
        select(WebhookDeliveryJob.id)
        .where(WebhookDeliveryJob.endpoint_id == endpoint.id)
        .with_for_update()
    ).all()
    session.execute(delete(WebhookDeliveryAttempt).where(WebhookDeliveryAttempt.job_id.in_(job_ids)))
    session.execute(delete(WebhookDeliveryJob).where(WebhookDeliveryJob.id.in_(job_ids)))
    session.execute(delete(WebhookDelivery).where(WebhookDelivery.endpoint_id == endpoint.id))
    session.delete(endpoint)
    session.commit()


def _queue_test(
    session: Session, endpoint: WebhookEndpoint, data: dict[str, Any]
) -> WebhookTestResult:
    try:
        job = schedule_test_delivery(session, endpoint, data)
    except WebhookDeliveryError as exc:
        http_status = 409 if exc.code == "paused" else 422
        raise HTTPException(status_code=http_status, detail=exc.detail) from exc
    session.commit()
    return WebhookTestResult(endpoint_id=endpoint.id, delivery=_job_read(job))


@router.post("/{endpoint_id}/test", response_model=WebhookTestResult, status_code=202)
def test_endpoint(endpoint_id: str, session: WorkspaceSessionDep) -> WebhookTestResult:
    endpoint = session.get(WebhookEndpoint, endpoint_id, with_for_update=True)
    if endpoint is None:
        raise HTTPException(status_code=404, detail="Webhook endpoint not found")
    return _queue_test(
        session,
        endpoint,
        {
            "endpoint_id": endpoint.id,
            "message": "This is a test event from OneOne Labs.",
            "test": True,
        },
    )


@router.get("/{endpoint_id}/deliveries", response_model=WebhookDeliveryList)
def list_deliveries(
    endpoint_id: str,
    session: WorkspaceSessionDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> WebhookDeliveryList:
    get_endpoint_or_404(session, endpoint_id)
    workspace_id = session.workspace_id
    old = WebhookDelivery
    job = WebhookDeliveryJob
    attempt = WebhookDeliveryAttempt
    history = union_all(
        select(
            cast(old.id, String).label("id"),
            literal(True).label("legacy"),
            old.event,
            literal(None).label("event_id"),
            case((old.status == "success", "success"), else_="failed").label("status"),
            old.status_code,
            old.attempts,
            old.latency_ms,
            old.created_at,
            case((old.status == "success", ""), else_="Legacy delivery failed").label("error"),
        ).where(old.endpoint_id == endpoint_id, old.workspace_id == workspace_id),
        select(
            job.id,
            literal(False),
            job.event,
            job.event_id,
            case((job.status == JOB_SUCCEEDED, "success"), else_=job.status),
            job.last_status_code,
            job.attempts,
            func.coalesce(attempt.latency_ms, 0.0),
            job.created_at,
            job.last_error,
        )
        .outerjoin(
            attempt,
            and_(
                attempt.job_id == job.id,
                attempt.attempt_number == job.attempts,
                attempt.workspace_id == workspace_id,
            ),
        )
        .where(job.endpoint_id == endpoint_id, job.workspace_id == workspace_id),
    ).subquery()
    total = session.exec(select(func.count()).select_from(history)).one()
    deliveries = session.exec(
        select(*history.c)
        .order_by(history.c.created_at.desc(), history.c.id.desc(), history.c.legacy)
        .offset(offset)
        .limit(limit)
    ).all()
    return WebhookDeliveryList(
        items=[
            WebhookDeliveryRead(
                **{
                    **row._asdict(),
                    "id": int(row.id) if row.legacy else row.id,
                    "endpoint_id": endpoint_id,
                    "response_body": "",
                }
            )
            for row in deliveries
        ],
        total=int(total),
        limit=limit,
        offset=offset,
    )


@router.post("/{endpoint_id}/deliveries", response_model=WebhookTestResult, status_code=202)
def send_test_event(
    endpoint_id: str,
    session: WorkspaceSessionDep,
    payload: dict[str, Any] | None = None,
) -> WebhookTestResult:
    endpoint = session.get(WebhookEndpoint, endpoint_id, with_for_update=True)
    if endpoint is None:
        raise HTTPException(status_code=404, detail="Webhook endpoint not found")
    data = payload or {"endpoint_id": endpoint.id, "message": "Custom test event."}
    return _queue_test(session, endpoint, data)


def _get_job(
    session: Session, endpoint_id: str, delivery_id: str, *, lock: bool = False
) -> WebhookDeliveryJob:
    job = session.get(WebhookDeliveryJob, delivery_id, with_for_update=lock)
    if job is None or job.endpoint_id != endpoint_id:
        raise HTTPException(status_code=404, detail="Webhook delivery not found")
    return job


@router.get("/{endpoint_id}/deliveries/{delivery_id}", response_model=WebhookDeliveryRead)
def read_delivery(
    endpoint_id: str, delivery_id: str, session: WorkspaceSessionDep
) -> WebhookDeliveryRead:
    get_endpoint_or_404(session, endpoint_id)
    job = _get_job(session, endpoint_id, delivery_id)
    latency = session.exec(
        select(WebhookDeliveryAttempt.latency_ms).where(
            WebhookDeliveryAttempt.job_id == job.id,
            WebhookDeliveryAttempt.attempt_number == job.attempts,
        )
    ).first()
    return _job_read(job, latency_ms=latency or 0)


@router.get(
    "/{endpoint_id}/deliveries/{delivery_id}/attempts", response_model=WebhookDeliveryAttemptList,
)
def delivery_attempts(
    endpoint_id: str, delivery_id: str, session: WorkspaceSessionDep, pagination: PaginationDep
) -> WebhookDeliveryAttemptList:
    get_endpoint_or_404(session, endpoint_id)
    _get_job(session, endpoint_id, delivery_id)
    limit, offset = pagination
    constraint = WebhookDeliveryAttempt.job_id == delivery_id
    total = session.exec(select(func.count()).select_from(WebhookDeliveryAttempt).where(constraint))
    attempts = session.exec(
        select(WebhookDeliveryAttempt)
        .where(constraint)
        .order_by(WebhookDeliveryAttempt.attempt_number.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    return WebhookDeliveryAttemptList(
        items=[WebhookDeliveryAttemptRead.model_validate(attempt) for attempt in attempts],
        total=total.one(),
        limit=limit,
        offset=offset,
    )


@router.post(
    "/{endpoint_id}/deliveries/{delivery_id}/replay", response_model=WebhookDeliveryRead,
    status_code=202,
)
def replay_delivery(
    endpoint_id: str,
    delivery_id: str,
    session: WorkspaceSessionDep,
    principal: PrincipalDep,
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)],
) -> WebhookDeliveryRead:
    endpoint = session.get(WebhookEndpoint, endpoint_id, with_for_update=True)
    if endpoint is None:
        raise HTTPException(status_code=404, detail="Webhook endpoint not found")
    job = _get_job(session, endpoint_id, delivery_id, lock=True)
    key = idempotency_key.strip()
    if not key:
        raise HTTPException(status_code=422, detail="Idempotency-Key is required")
    digest = sha256(f"{job.workspace_id}:{job.id}:{key}".encode()).hexdigest()
    audit_id = f"aue_{digest[:60]}"
    if session.get(AutomationEvent, audit_id) is not None:
        return _job_read(job)
    if endpoint.status != "active" or job.status not in (JOB_FAILED, JOB_BLOCKED):
        raise HTTPException(status_code=409, detail="Only failed or blocked deliveries can replay")
    if job.attempts >= 20:
        raise HTTPException(status_code=409, detail="Delivery attempt limit reached")
    now = utcnow()
    job.status = JOB_QUEUED
    job.available_at = now
    job.updated_at = now
    job.last_error = ""
    job.last_status_code = None
    job.pause_reason = ""
    job.max_attempts = min(20, job.attempts + endpoint.max_retries + 1)
    session.add(job)
    session.add(
        AutomationEvent(
            id=audit_id,
            workspace_id=job.workspace_id,
            api_key_id=principal.api_key_id or "",
            action="webhook.replay",
            target=job.id,
            detail={"endpoint_id": endpoint.id, "user_id": principal.user.id},
        )
    )
    schedule_delivery_wakeup(session, job)
    session.commit()
    return _job_read(job)
