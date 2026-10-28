from typing import Annotated, Any
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query, status
from sqlalchemy import func, or_
from sqlmodel import Session, select

from app.api.deps import WorkspaceSessionDep
from app.models import WebhookDelivery, WebhookEndpoint, utcnow
from app.schemas import (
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
from app.webhooks import (
    EVENT_IDS,
    EVENTS,
    deliver_event,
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


def _delivery_read(delivery: WebhookDelivery) -> WebhookDeliveryRead:
    return WebhookDeliveryRead(
        id=delivery.id or 0,
        endpoint_id=delivery.endpoint_id,
        event=delivery.event,
        status="success" if delivery.status == "success" else "failed",
        status_code=delivery.status_code,
        attempts=delivery.attempts,
        latency_ms=delivery.latency_ms,
        response_body=delivery.response_body,
        error=delivery.error,
        created_at=delivery.created_at,
    )


def _delivery_window(session: Session, endpoint_id: str) -> tuple[int, float]:
    since = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    from datetime import timedelta

    since = since - timedelta(days=6)
    deliveries = session.exec(
        select(WebhookDelivery).where(
            WebhookDelivery.endpoint_id == endpoint_id,
            WebhookDelivery.created_at >= since,
        )
    ).all()
    if not deliveries:
        return 0, 100.0
    successes = sum(1 for item in deliveries if item.status == "success")
    return len(deliveries), round(successes / len(deliveries) * 100, 1)


def _endpoint_read(session: Session, endpoint: WebhookEndpoint) -> WebhookEndpointRead:
    deliveries, success_rate = _delivery_window(session, endpoint.id)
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
        failure_count=endpoint.failure_count,
        deliveries_7d=deliveries,
        success_rate=success_rate,
        last_delivery_at=endpoint.last_delivery_at,
        last_error=endpoint.last_error,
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
    deliveries = session.exec(select(WebhookDelivery)).all()
    last_delivery = max(
        (delivery.created_at for delivery in deliveries), default=None
    )
    successes = sum(1 for delivery in deliveries if delivery.status == "success")
    return WebhookStats(
        endpoints=len(reads),
        active=sum(1 for endpoint in reads if endpoint.status == "active"),
        paused=sum(1 for endpoint in reads if endpoint.status == "paused"),
        failing=sum(1 for endpoint in reads if endpoint.health == "failing"),
        deliveries_7d=sum(endpoint.deliveries_7d for endpoint in reads),
        success_rate=(
            round(successes / len(deliveries) * 100, 1) if deliveries else 100.0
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
    endpoint_id = payload.id or f"wh_{uuid4().hex[:10]}"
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
    endpoint = get_endpoint_or_404(session, endpoint_id)
    deliveries = session.exec(
        select(WebhookDelivery).where(WebhookDelivery.endpoint_id == endpoint_id)
    ).all()
    for delivery in deliveries:
        session.delete(delivery)
    session.delete(endpoint)
    session.commit()


@router.post("/{endpoint_id}/test", response_model=WebhookTestResult)
def test_endpoint(endpoint_id: str, session: WorkspaceSessionDep) -> WebhookTestResult:
    endpoint = get_endpoint_or_404(session, endpoint_id)
    delivery = deliver_event(
        session,
        endpoint,
        "webhook.test",
        {
            "endpoint_id": endpoint.id,
            "message": "This is a test event from OneOne Labs.",
            "test": True,
        },
        force=True,
    )
    assert delivery is not None
    return WebhookTestResult(
        endpoint_id=endpoint.id, delivery=_delivery_read(delivery)
    )


@router.get("/{endpoint_id}/deliveries", response_model=WebhookDeliveryList)
def list_deliveries(
    endpoint_id: str,
    session: WorkspaceSessionDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> WebhookDeliveryList:
    get_endpoint_or_404(session, endpoint_id)
    total = session.exec(
        select(func.count())
        .select_from(WebhookDelivery)
        .where(WebhookDelivery.endpoint_id == endpoint_id)
    ).one()
    deliveries = session.exec(
        select(WebhookDelivery)
        .where(WebhookDelivery.endpoint_id == endpoint_id)
        .order_by(WebhookDelivery.created_at.desc())
        .offset(offset)
        .limit(limit)
    ).all()
    return WebhookDeliveryList(
        items=[_delivery_read(delivery) for delivery in deliveries],
        total=int(total),
        limit=limit,
        offset=offset,
    )


@router.post("/{endpoint_id}/deliveries", response_model=WebhookTestResult)
def send_test_event(
    endpoint_id: str,
    session: WorkspaceSessionDep,
    payload: dict[str, Any] | None = None,
) -> WebhookTestResult:
    endpoint = get_endpoint_or_404(session, endpoint_id)
    data = payload or {"endpoint_id": endpoint.id, "message": "Custom test event."}
    delivery = deliver_event(session, endpoint, "webhook.test", data, force=True)
    assert delivery is not None
    return WebhookTestResult(
        endpoint_id=endpoint.id, delivery=_delivery_read(delivery)
    )
