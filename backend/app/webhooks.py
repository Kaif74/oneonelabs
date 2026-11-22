import hashlib
import hmac
import ipaddress
import secrets
import socket
from urllib.parse import urlparse

import httpx
from sqlmodel import Session, select

from app.core.config import get_settings
from app.models import AppSetting, WebhookEndpoint, utcnow
from app.provider_network import PublicProviderTransport

SECRET_SETTING_KEY = "webhook_signing_secret"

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
    if parsed.username or parsed.password:
        raise ValueError("Webhook URLs cannot include user credentials")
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


def delivery_transport() -> httpx.HTTPTransport | None:
    if get_settings().allow_private_webhooks:
        return None
    return PublicProviderTransport()


def _signature(secret: str, timestamp: int, body: str) -> str:
    digest = hmac.new(secret.encode(), f"{timestamp}.{body}".encode(), hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={digest}"


def sign_payload(secret: str, timestamp: int, body: str) -> str:
    """Return the signed ``t=...,v1=...`` value for a webhook body."""

    return _signature(secret, timestamp, body)
