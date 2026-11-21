import hashlib
import hmac
import ipaddress
import json
import secrets
import socket
import time
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse
from uuid import uuid4

import httpx
from sqlmodel import Session, select

from app.core.config import get_settings
from app.models import AppSetting, WebhookDelivery, WebhookEndpoint, utcnow

SECRET_SETTING_KEY = "webhook_signing_secret"
DELIVERY_TIMEOUT_SECONDS = 2.0
MAX_RESPONSE_CHARS = 2000

EVENTS: list[dict[str, str]] = [
    {
        "id": "conversation.started",
        "label": "Conversation started",
        "description": "A new voice or text conversation begins.",
    },
    {
        "id": "conversation.ended",
        "label": "Conversation ended",
        "description": "A conversation is completed with an outcome and transcript.",
    },
    {
        "id": "tool.succeeded",
        "label": "Tool succeeded",
        "description": "A tool or webhook action returned successfully.",
    },
    {
        "id": "tool.failed",
        "label": "Tool failed",
        "description": "A tool call failed after its retry budget.",
    },
    {
        "id": "channel.created",
        "label": "Channel created",
        "description": "A new channel deployment was added.",
    },
    {
        "id": "campaign.completed",
        "label": "Campaign completed",
        "description": "An outbound campaign finished its audience.",
    },
    {
        "id": "test.failed",
        "label": "Test failed",
        "description": "A scenario test finished below its success criteria.",
    },
    {
        "id": "contact.created",
        "label": "Contact created",
        "description": "A new end user was captured from a conversation.",
    },
]

EVENT_IDS = {event["id"] for event in EVENTS}


def _new_secret() -> str:
    return f"whsec_{secrets.token_urlsafe(24)}"


def get_signing_secret(session: Session, workspace_id: str) -> str:
    setting = session.get(AppSetting, (workspace_id, SECRET_SETTING_KEY))
    if setting is None:
        setting = AppSetting(
            workspace_id=workspace_id,
            key=SECRET_SETTING_KEY,
            value=_new_secret(),
        )
        session.add(setting)
        session.commit()
        session.refresh(setting)
    return setting.value


def rotate_signing_secret(session: Session, workspace_id: str) -> str:
    secret = _new_secret()
    setting = session.get(AppSetting, (workspace_id, SECRET_SETTING_KEY))
    if setting is None:
        setting = AppSetting(
            workspace_id=workspace_id,
            key=SECRET_SETTING_KEY,
            value=secret,
        )
        session.add(setting)
    else:
        setting.value = secret
        setting.updated_at = utcnow()
        session.add(setting)
    endpoints = session.exec(
        select(WebhookEndpoint).where(WebhookEndpoint.workspace_id == workspace_id)
    ).all()
    for endpoint in endpoints:
        endpoint.secret = secret
        endpoint.updated_at = utcnow()
        session.add(endpoint)
    session.commit()
    return secret


def ensure_allowed_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("Webhook URLs must be absolute http(s) URLs")
    if get_settings().allow_private_webhooks:
        return
    hostname = parsed.hostname.lower()
    if hostname in {"localhost", "localhost.localdomain"} or hostname.endswith(".local"):
        raise ValueError(
            "Private and loopback webhook destinations are disabled in this environment"
        )
    try:
        addresses = socket.getaddrinfo(hostname, None)
    except socket.gaierror:
        return
    for address in addresses:
        try:
            ip = ipaddress.ip_address(address[4][0])
        except ValueError:
            continue
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            raise ValueError(
                "Private and loopback webhook destinations are disabled in this environment"
            )


def _signature(secret: str, timestamp: int, body: str) -> str:
    digest = hmac.new(secret.encode(), f"{timestamp}.{body}".encode(), hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={digest}"


def sign_payload(secret: str, timestamp: int, body: str) -> str:
    """Return the signed ``t=...,v1=...`` value for a webhook body.

    Public wrapper used by the durable delivery worker so both the inline emitter
    and the persisted queue share one signing implementation.
    """

    return _signature(secret, timestamp, body)


def _record(
    session: Session,
    endpoint: WebhookEndpoint,
    event: str,
    envelope: dict[str, Any],
    *,
    status: str,
    status_code: int | None,
    attempts: int,
    latency_ms: float,
    response_body: str,
    error: str,
) -> WebhookDelivery:
    delivery = WebhookDelivery(
        endpoint_id=endpoint.id,
        event=event,
        status=status,
        status_code=status_code,
        attempts=attempts,
        latency_ms=latency_ms,
        payload=envelope,
        response_body=response_body,
        error=error,
        created_at=utcnow(),
    )
    session.add(delivery)
    endpoint.failure_count = (
        endpoint.failure_count + 1 if status == "failed" else endpoint.failure_count
    )
    endpoint.last_delivery_at = delivery.created_at
    endpoint.last_error = error
    endpoint.updated_at = delivery.created_at
    session.add(endpoint)
    session.commit()
    session.refresh(delivery)
    return delivery


def deliver_event(
    session: Session,
    endpoint: WebhookEndpoint,
    event: str,
    data: dict[str, Any],
    *,
    force: bool = False,
) -> WebhookDelivery | None:
    if not force and endpoint.status != "active":
        return None

    event_id = f"evt_{uuid4().hex}"
    created = datetime.now(UTC).isoformat()
    envelope = {
        "id": event_id,
        "type": event,
        "created": created,
        "data": data,
    }
    body = json.dumps(envelope, separators=(",", ":"), sort_keys=True, default=str)
    timestamp = int(time.time())
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "OneOne-Webhooks/1.0",
        "X-OneOne-Event": event,
        "X-OneOne-Delivery": event_id,
        "X-OneOne-Signature": _signature(endpoint.secret, timestamp, body),
    }

    started = time.perf_counter()
    response: httpx.Response | None = None
    status_code: int | None = None
    response_body = ""
    error = ""
    attempts = 0

    try:
        ensure_allowed_url(endpoint.url)
    except ValueError as exc:
        return _record(
            session,
            endpoint,
            event,
            envelope,
            status="failed",
            status_code=None,
            attempts=0,
            latency_ms=0,
            response_body="",
            error=str(exc),
        )

    for attempt in range(endpoint.max_retries + 1):
        attempts += 1
        response = None
        status_code = None
        try:
            with httpx.Client(
                timeout=DELIVERY_TIMEOUT_SECONDS,
                follow_redirects=False,
            ) as client:
                response = client.post(endpoint.url, content=body, headers=headers)
            status_code = response.status_code
            response_body = response.text[:MAX_RESPONSE_CHARS]
            if status_code >= 500 or status_code == 429:
                if attempt < endpoint.max_retries:
                    time.sleep(0.2 * (2**attempt))
                    continue
            break
        except httpx.HTTPError as exc:
            error = f"{type(exc).__name__}: {exc}"
            if attempt < endpoint.max_retries:
                time.sleep(0.2 * (2**attempt))
                continue
            break

    latency_ms = round((time.perf_counter() - started) * 1000, 2)
    success = response is not None and status_code is not None and 200 <= status_code < 300
    if not success and not error:
        error = f"HTTP {status_code}" if status_code else "Request failed"

    return _record(
        session,
        endpoint,
        event,
        envelope,
        status="success" if success else "failed",
        status_code=status_code,
        attempts=max(1, attempts),
        latency_ms=latency_ms,
        response_body=response_body,
        error=error,
    )


def emit_event(session: Session, event: str, data: dict[str, Any]) -> list[WebhookDelivery]:
    from app.evaluation_policy import evaluation_policy

    if evaluation_policy.get() is not None:
        return []
    if event not in EVENT_IDS:
        return []
    endpoints = session.exec(
        select(WebhookEndpoint).where(WebhookEndpoint.status == "active")
    ).all()
    deliveries: list[WebhookDelivery] = []
    for endpoint in endpoints:
        if event not in endpoint.events and "*" not in endpoint.events:
            continue
        delivery = deliver_event(session, endpoint, event, data)
        if delivery is not None:
            deliveries.append(delivery)
    return deliveries
