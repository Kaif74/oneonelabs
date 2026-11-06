"""Provider-specific integration connection checks.

Saving credentials is not the same as being connected. This module performs a
real, minimal authenticated request against the provider so the stored status
reflects observed connectivity. Unsupported providers return an explicit error
instead of a fake success.
"""

from __future__ import annotations

import base64
import re
from collections.abc import Callable

import httpx

from app.core.config import get_settings
from app.models import Integration
from app.net import UrlPolicyError, ensure_allowed_url
from app.security import decrypt_secret

_TIMEOUT_SECONDS = 10.0
_SUBDOMAIN = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


class IntegrationCheckError(ValueError):
    """The provider rejected the credentials or could not be reached."""


def parse_credentials(raw: str) -> dict[str, str]:
    credentials: dict[str, str] = {}
    for line in raw.splitlines():
        key, separator, value = line.partition("=")
        if separator and key.strip():
            credentials[key.strip().lower()] = value.strip()
    return credentials


def _pick(values: dict[str, str], *names: str) -> str:
    for name in names:
        value = values.get(name, "").strip()
        if value:
            return value
    return ""


def _required(value: str, label: str) -> str:
    if not value:
        raise IntegrationCheckError(f"{label} is required to test this integration")
    return value


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _basic(username: str, secret: str) -> dict[str, str]:
    encoded = base64.b64encode(f"{username}:{secret}".encode()).decode("ascii")
    return {"Authorization": f"Basic {encoded}"}


def _json(response: httpx.Response, provider: str) -> dict[str, object]:
    if response.status_code >= 400:
        raise IntegrationCheckError(
            f"{provider} returned HTTP {response.status_code}. Check the credentials and scopes."
        )
    try:
        payload = response.json()
    except ValueError:
        return {}
    return payload if isinstance(payload, dict) else {}


def _get(url: str, headers: dict[str, str], provider: str) -> dict[str, object]:
    try:
        with httpx.Client(timeout=_TIMEOUT_SECONDS) as client:
            response = client.get(url, headers=headers)
    except httpx.HTTPError as exc:
        raise IntegrationCheckError(f"Could not reach {provider}: {exc}") from exc
    return _json(response, provider)


def _post(url: str, headers: dict[str, str], provider: str) -> dict[str, object]:
    try:
        with httpx.Client(timeout=_TIMEOUT_SECONDS) as client:
            response = client.post(url, headers=headers)
    except httpx.HTTPError as exc:
        raise IntegrationCheckError(f"Could not reach {provider}: {exc}") from exc
    return _json(response, provider)


def _check_slack(config: dict[str, object], credentials: dict[str, str]) -> str:
    token = _required(_pick(credentials, "token", "bot_token", "access_token"), "Slack token")
    payload = _post("https://slack.com/api/auth.test", _bearer(token), "Slack")
    if not payload.get("ok"):
        raise IntegrationCheckError(
            f"Slack rejected the token: {payload.get('error', 'unknown error')}"
        )
    return f"Authenticated as {payload.get('team', 'workspace')}"


def _check_hubspot(config: dict[str, object], credentials: dict[str, str]) -> str:
    token = _required(_pick(credentials, "token", "access_token", "api_key"), "HubSpot token")
    _get(
        "https://api.hubapi.com/crm/v3/objects/contacts?limit=1",
        _bearer(token),
        "HubSpot",
    )
    return "HubSpot CRM API accepted the token"


def _check_salesforce(config: dict[str, object], credentials: dict[str, str]) -> str:
    instance_url = _pick(credentials, "instance_url") or str(
        config.get("instance_url", "")
    ).strip()
    instance_url = _required(instance_url, "Salesforce instance_url").rstrip("/")
    token = _required(
        _pick(credentials, "access_token", "token"), "Salesforce access token"
    )
    try:
        ensure_allowed_url(
            instance_url,
            allow_private=get_settings().allow_private_webhooks,
            label="Salesforce instance URL",
        )
    except UrlPolicyError as exc:
        raise IntegrationCheckError(str(exc)) from exc
    _get(f"{instance_url}/services/data/v60.0/sobjects", _bearer(token), "Salesforce")
    return "Salesforce API accepted the access token"


def _check_zendesk(config: dict[str, object], credentials: dict[str, str]) -> str:
    subdomain = _pick(credentials, "subdomain") or str(
        config.get("subdomain", "")
    ).strip()
    subdomain = _required(subdomain, "Zendesk subdomain").lower()
    if not _SUBDOMAIN.match(subdomain):
        raise IntegrationCheckError("Zendesk subdomain is not a valid hostname")
    email = _required(_pick(credentials, "email", "username"), "Zendesk email")
    token = _required(
        _pick(credentials, "api_token", "token"), "Zendesk API token"
    )
    headers = _basic(f"{email}/token", token)
    _get(
        f"https://{subdomain}.zendesk.com/api/v2/users/me.json",
        headers,
        "Zendesk",
    )
    return f"Zendesk API accepted the credentials for {subdomain}"


def _check_intercom(config: dict[str, object], credentials: dict[str, str]) -> str:
    token = _required(_pick(credentials, "token", "access_token"), "Intercom token")
    _get("https://api.intercom.io/me", _bearer(token), "Intercom")
    return "Intercom API accepted the token"


def _check_stripe(config: dict[str, object], credentials: dict[str, str]) -> str:
    token = _required(_pick(credentials, "secret_key", "api_key", "token"), "Stripe secret key")
    _get("https://api.stripe.com/v1/balance", _bearer(token), "Stripe")
    return "Stripe API accepted the secret key"


def _check_notion(config: dict[str, object], credentials: dict[str, str]) -> str:
    token = _required(_pick(credentials, "token", "access_token"), "Notion token")
    headers = {**_bearer(token), "Notion-Version": "2022-06-28"}
    _get("https://api.notion.com/v1/users/me", headers, "Notion")
    return "Notion API accepted the token"


def _check_custom(config: dict[str, object], credentials: dict[str, str]) -> str:
    url = str(
        config.get("health_url") or config.get("test_url") or ""
    ).strip()
    url = _required(url, "config.health_url")
    try:
        ensure_allowed_url(
            url,
            allow_private=get_settings().allow_private_webhooks,
            label="Integration health URL",
        )
    except UrlPolicyError as exc:
        raise IntegrationCheckError(str(exc)) from exc
    token = _pick(credentials, "token", "api_key", "access_token")
    _get(url, _bearer(token) if token else {}, "The integration endpoint")
    return f"Health check succeeded for {url}"


_CHECKERS: dict[str, Callable[[dict[str, object], dict[str, str]], str]] = {
    "slack": _check_slack,
    "hubspot": _check_hubspot,
    "salesforce": _check_salesforce,
    "zendesk": _check_zendesk,
    "intercom": _check_intercom,
    "stripe": _check_stripe,
    "notion": _check_notion,
    "custom": _check_custom,
    "webhook": _check_custom,
}

SUPPORTED_PROVIDERS = tuple(sorted(_CHECKERS))


def test_integration(integration: Integration) -> str:
    """Verify an integration and return a human-readable success detail."""
    checker = _CHECKERS.get(integration.provider.lower())
    if checker is None:
        supported = ", ".join(SUPPORTED_PROVIDERS)
        raise IntegrationCheckError(
            f"Automatic connection checks are not supported for "
            f"'{integration.provider}'. Supported providers: {supported}."
        )
    try:
        credentials = parse_credentials(
            decrypt_secret(integration.credentials_encrypted)
        )
    except RuntimeError as exc:
        raise IntegrationCheckError(str(exc)) from exc
    return checker(integration.config or {}, credentials)
