"""Provider-specific integration connection checks and data syncs.

Saving credentials is not the same as being connected. This module performs a
real, minimal authenticated request against the provider so the stored status
reflects observed connectivity. Unsupported providers return an explicit error
instead of a fake success.

Syncs are deliberately small: they read real provider data (a page or a count)
and return a non-secret summary. Raw provider payloads and credentials are never
persisted.
"""

from __future__ import annotations

import base64
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from urllib.parse import urlencode

import httpx

from app.core.config import get_settings
from app.integration_config import (
    CREDENTIAL_FORMAT_ERROR,
    MISPLACED_CREDENTIALS,
    SLACK_PUBLIC_ERRORS,
    config_has_misplaced_credentials,
    credential_has_control,
    url_has_credentials,
)
from app.models import Integration
from app.net import UrlPolicyError, ensure_allowed_url, ensure_http_authority
from app.security import decrypt_secret

_TIMEOUT_SECONDS = 10.0
_SUBDOMAIN = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


# A provider's credential aliases and required field are shared by
# readiness, connection tests, and read-only data syncs.
_TOKEN_INPUTS = {
    "slack": (("token", "bot_token", "access_token"), "Slack token"),
    "hubspot": (("token", "access_token", "api_key"), "HubSpot token"),
    "intercom": (("token", "access_token"), "Intercom token"),
    "stripe": (("secret_key", "api_key", "token"), "Stripe secret key"),
    "notion": (("token", "access_token"), "Notion token"),
}


class IntegrationCheckError(ValueError):
    """The provider rejected the credentials or could not be reached."""


@dataclass(frozen=True)
class IntegrationReadinessState:
    ready: bool
    reason: str | None
    has_credentials: bool


@dataclass(frozen=True)
class _IntegrationInputs:
    provider: str
    config: dict[str, object]
    credentials: dict[str, str] = field(repr=False)
    readiness: IntegrationReadinessState


@dataclass(frozen=True)
class SyncOutcome:
    """Non-secret result of one provider data sync."""

    provider: str
    ok: bool
    summary: str
    counts: dict[str, int]
    duration_ms: int
    error: str | None
    finished_at: datetime

    def as_summary(self) -> dict[str, object]:
        return {
            "provider": self.provider,
            "ok": self.ok,
            "summary": self.summary,
            "counts": self.counts,
            "duration_ms": self.duration_ms,
            "error": self.error,
            "finished_at": self.finished_at.isoformat(),
        }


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
        raise IntegrationCheckError(f"{label} is required for this integration")
    return value


def _config_text(config: dict[str, object], name: str) -> str:
    value = config.get(name)
    return value.strip() if isinstance(value, str) else ""


def _provider_token(provider: str, credentials: dict[str, str]) -> str:
    aliases, label = _TOKEN_INPUTS[provider]
    return _bearer_value(_required(_pick(credentials, *aliases), label))


def _bearer_value(value: str) -> str:
    if value and (not value.isascii() or credential_has_control(value)):
        raise IntegrationCheckError(CREDENTIAL_FORMAT_ERROR)
    return value


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {_bearer_value(token)}"}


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


def _request(
    method: str,
    url: str,
    headers: dict[str, str],
    provider: str,
    *,
    json_body: dict[str, object] | None = None,
) -> dict[str, object]:
    try:
        with httpx.Client(timeout=_TIMEOUT_SECONDS) as client:
            response = client.request(method, url, headers=headers, json=json_body)
    except httpx.TimeoutException:
        raise IntegrationCheckError(f"{provider} did not respond in time.") from None
    except (httpx.InvalidURL, httpx.LocalProtocolError, UnicodeError):
        # The client may put a rejected header or a URL in its exception text.
        raise IntegrationCheckError(
            f"{provider} request could not be sent. Check the saved connection settings."
        ) from None
    except httpx.HTTPError:
        raise IntegrationCheckError(f"Could not reach {provider}.") from None
    return _json(response, provider)


def _get(url: str, headers: dict[str, str], provider: str) -> dict[str, object]:
    return _request("GET", url, headers, provider)


def _post(
    url: str,
    headers: dict[str, str],
    provider: str,
    *,
    json_body: dict[str, object] | None = None,
) -> dict[str, object]:
    return _request("POST", url, headers, provider, json_body=json_body)


def _as_count(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    return None


def _page_count(payload: dict[str, object], key: str) -> int:
    value = payload.get(key)
    return len(value) if isinstance(value, list) else 0


def _total_or_page(payload: dict[str, object], page_key: str) -> int:
    for key in ("total", "total_count", "totalSize"):
        count = _as_count(payload.get(key))
        if count is not None:
            return count
    return _page_count(payload, page_key)


def _nested_count(payload: dict[str, object], key: str) -> int:
    value = payload.get(key)
    if isinstance(value, dict):
        value = value.get("value")
    count = _as_count(value)
    return count if count is not None else 0


def _slack_ok(payload: dict[str, object]) -> None:
    if not payload.get("ok"):
        error = payload.get("error")
        if isinstance(error, str) and error in SLACK_PUBLIC_ERRORS:
            raise IntegrationCheckError(f"Slack rejected the token: {error}")
        raise IntegrationCheckError("Slack rejected the token. Check the credentials and scopes.")


def _salesforce_target(
    config: dict[str, object], credentials: dict[str, str], *, resolve_dns: bool = True,
) -> tuple[str, str]:
    instance_url = _pick(credentials, "instance_url") or _config_text(config, "instance_url")
    instance_url = _required(instance_url, "Salesforce instance_url").rstrip("/")
    token = _bearer_value(_required(
        _pick(credentials, "access_token", "token"), "Salesforce access token"
    ))
    try:
        if url_has_credentials(instance_url):
            raise IntegrationCheckError(MISPLACED_CREDENTIALS)
        ensure_http_authority(instance_url, label="Salesforce instance URL")
        ensure_allowed_url(
            instance_url,
            allow_private=get_settings().allow_private_webhooks,
            label="Salesforce instance URL",
            resolve_dns=resolve_dns,
        )
    except UrlPolicyError as exc:
        raise IntegrationCheckError(str(exc)) from exc
    return instance_url, token


def _zendesk_target(
    config: dict[str, object], credentials: dict[str, str]
) -> tuple[str, dict[str, str]]:
    subdomain = _pick(credentials, "subdomain") or _config_text(config, "subdomain")
    subdomain = _required(subdomain, "Zendesk subdomain").lower()
    if not _SUBDOMAIN.match(subdomain):
        raise IntegrationCheckError("Zendesk subdomain is not a valid hostname")
    email = _required(_pick(credentials, "email", "username"), "Zendesk email")
    token = _required(
        _pick(credentials, "api_token", "token"), "Zendesk API token"
    )
    return f"https://{subdomain}.zendesk.com", _basic(f"{email}/token", token)


def _custom_url(config: dict[str, object], *, resolve_dns: bool = True) -> str:
    url = _config_text(config, "health_url") or _config_text(config, "test_url")
    url = _required(url, "config.health_url")
    if url_has_credentials(url):
        raise IntegrationCheckError(MISPLACED_CREDENTIALS)
    try:
        ensure_http_authority(url, label="Integration health URL")
        ensure_allowed_url(
            url,
            allow_private=get_settings().allow_private_webhooks,
            label="Integration health URL",
            resolve_dns=resolve_dns,
        )
    except UrlPolicyError as exc:
        raise IntegrationCheckError(str(exc)) from exc
    return url


def _check_slack(config: dict[str, object], credentials: dict[str, str]) -> str:
    token = _provider_token("slack", credentials)
    payload = _post("https://slack.com/api/auth.test", _bearer(token), "Slack")
    _slack_ok(payload)
    return "Slack accepted the token"


def _check_hubspot(config: dict[str, object], credentials: dict[str, str]) -> str:
    token = _provider_token("hubspot", credentials)
    _get(
        "https://api.hubapi.com/crm/v3/objects/contacts?limit=1",
        _bearer(token),
        "HubSpot",
    )
    return "HubSpot CRM API accepted the token"


def _check_salesforce(config: dict[str, object], credentials: dict[str, str]) -> str:
    instance_url, token = _salesforce_target(config, credentials)
    _get(f"{instance_url}/services/data/v60.0/sobjects", _bearer(token), "Salesforce")
    return "Salesforce API accepted the access token"


def _check_zendesk(config: dict[str, object], credentials: dict[str, str]) -> str:
    base_url, headers = _zendesk_target(config, credentials)
    _get(f"{base_url}/api/v2/users/me.json", headers, "Zendesk")
    subdomain = base_url.removeprefix("https://").removesuffix(".zendesk.com")
    return f"Zendesk API accepted the credentials for {subdomain}"


def _check_intercom(config: dict[str, object], credentials: dict[str, str]) -> str:
    token = _provider_token("intercom", credentials)
    _get("https://api.intercom.io/me", _bearer(token), "Intercom")
    return "Intercom API accepted the token"


def _check_stripe(config: dict[str, object], credentials: dict[str, str]) -> str:
    token = _provider_token("stripe", credentials)
    _get("https://api.stripe.com/v1/balance", _bearer(token), "Stripe")
    return "Stripe API accepted the secret key"


def _check_notion(config: dict[str, object], credentials: dict[str, str]) -> str:
    token = _provider_token("notion", credentials)
    headers = {**_bearer(token), "Notion-Version": "2022-06-28"}
    _get("https://api.notion.com/v1/users/me", headers, "Notion")
    return "Notion API accepted the token"


def _custom_token(credentials: dict[str, str]) -> str:
    return _bearer_value(_pick(credentials, "token", "api_key", "access_token"))


def _check_custom(config: dict[str, object], credentials: dict[str, str]) -> str:
    url = _custom_url(config)
    token = _custom_token(credentials)
    _get(url, _bearer(token) if token else {}, "The integration endpoint")
    return "Health check succeeded"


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


def _sync_slack(
    config: dict[str, object], credentials: dict[str, str]
) -> tuple[str, dict[str, int]]:
    token = _provider_token("slack", credentials)
    headers = _bearer(token)
    users = _get("https://slack.com/api/users.list?limit=200", headers, "Slack")
    _slack_ok(users)
    channels = _get(
        "https://slack.com/api/conversations.list?limit=200"
        "&types=public_channel,private_channel",
        headers,
        "Slack",
    )
    _slack_ok(channels)
    user_count = _page_count(users, "members")
    channel_count = _page_count(channels, "channels")
    return (
        f"Slack: {user_count} users and {channel_count} channels on the first page",
        {"users": user_count, "channels": channel_count},
    )


def _sync_hubspot(
    config: dict[str, object], credentials: dict[str, str]
) -> tuple[str, dict[str, int]]:
    token = _provider_token("hubspot", credentials)
    headers = _bearer(token)
    contacts = _get(
        "https://api.hubapi.com/crm/v3/objects/contacts?limit=100",
        headers,
        "HubSpot",
    )
    companies = _get(
        "https://api.hubapi.com/crm/v3/objects/companies?limit=100",
        headers,
        "HubSpot",
    )
    contact_count = _total_or_page(contacts, "results")
    company_count = _total_or_page(companies, "results")
    contact_suffix = (
        "" if _as_count(contacts.get("total")) is not None else " on the first page"
    )
    company_suffix = (
        "" if _as_count(companies.get("total")) is not None else " on the first page"
    )
    return (
        f"HubSpot CRM: {contact_count} contacts{contact_suffix} and "
        f"{company_count} companies{company_suffix}",
        {"contacts": contact_count, "companies": company_count},
    )


def _sync_salesforce(
    config: dict[str, object], credentials: dict[str, str]
) -> tuple[str, dict[str, int]]:
    instance_url, token = _salesforce_target(config, credentials)
    query = urlencode({"q": "SELECT COUNT() FROM Contact"})
    payload = _get(
        f"{instance_url}/services/data/v60.0/query?{query}",
        _bearer(token),
        "Salesforce",
    )
    count = _total_or_page(payload, "records")
    return f"Salesforce: {count} contacts", {"contacts": count}


def _sync_zendesk(
    config: dict[str, object], credentials: dict[str, str]
) -> tuple[str, dict[str, int]]:
    base_url, headers = _zendesk_target(config, credentials)
    tickets = _get(f"{base_url}/api/v2/tickets/count.json", headers, "Zendesk")
    users = _get(f"{base_url}/api/v2/users/count.json", headers, "Zendesk")
    ticket_count = _nested_count(tickets, "count")
    user_count = _nested_count(users, "count")
    return (
        f"Zendesk: {ticket_count} tickets and {user_count} users",
        {"tickets": ticket_count, "users": user_count},
    )


def _sync_intercom(
    config: dict[str, object], credentials: dict[str, str]
) -> tuple[str, dict[str, int]]:
    token = _provider_token("intercom", credentials)
    payload = _get(
        "https://api.intercom.io/contacts?per_page=1",
        _bearer(token),
        "Intercom",
    )
    count = _total_or_page(payload, "data")
    return f"Intercom: {count} contacts", {"contacts": count}


def _sync_stripe(
    config: dict[str, object], credentials: dict[str, str]
) -> tuple[str, dict[str, int]]:
    token = _provider_token("stripe", credentials)
    payload = _get(
        "https://api.stripe.com/v1/customers?limit=100",
        _bearer(token),
        "Stripe",
    )
    count = _page_count(payload, "data")
    suffix = " (more available)" if payload.get("has_more") else ""
    return (
        f"Stripe: {count} customers on the first page{suffix}",
        {"customers": count},
    )


def _sync_notion(
    config: dict[str, object], credentials: dict[str, str]
) -> tuple[str, dict[str, int]]:
    token = _provider_token("notion", credentials)
    headers = {**_bearer(token), "Notion-Version": "2022-06-28"}
    pages = _post(
        "https://api.notion.com/v1/search",
        headers,
        "Notion",
        json_body={
            "page_size": 100,
            "filter": {"property": "object", "value": "page"},
        },
    )
    users = _get("https://api.notion.com/v1/users?page_size=100", headers, "Notion")
    page_count = _page_count(pages, "results")
    user_count = _page_count(users, "results")
    return (
        f"Notion: {page_count} pages and {user_count} users on the first page",
        {"pages": page_count, "users": user_count},
    )


def _sync_custom(
    config: dict[str, object], credentials: dict[str, str]
) -> tuple[str, dict[str, int]]:
    url = _custom_url(config)
    token = _custom_token(credentials)
    started = time.perf_counter()
    _get(url, _bearer(token) if token else {}, "The integration endpoint")
    latency_ms = max(0, round((time.perf_counter() - started) * 1000))
    return (
        f"Health check succeeded in {latency_ms} ms",
        {"latency_ms": latency_ms},
    )


_SYNCS: dict[str, Callable[[dict[str, object], dict[str, str]], tuple[str, dict[str, int]]]] = {
    "slack": _sync_slack,
    "hubspot": _sync_hubspot,
    "salesforce": _sync_salesforce,
    "zendesk": _sync_zendesk,
    "intercom": _sync_intercom,
    "stripe": _sync_stripe,
    "notion": _sync_notion,
    "custom": _sync_custom,
    "webhook": _sync_custom,
}

SYNC_PROVIDERS = tuple(sorted(_SYNCS))


def _inspect_inputs(integration: Integration) -> _IntegrationInputs:
    """Check saved inputs without authenticating, resolving DNS or calling a provider."""
    provider = integration.provider.strip().lower()
    config = integration.config or {}
    if provider not in _CHECKERS or provider not in _SYNCS:
        return _IntegrationInputs(provider, config, {}, IntegrationReadinessState(
            False,
            "Automatic connection checks and data sync are not supported for this provider.",
            bool(integration.credentials_encrypted),
        ))
    try:
        raw = decrypt_secret(integration.credentials_encrypted)
        credentials = parse_credentials(raw)
    except RuntimeError:
        return _IntegrationInputs(provider, config, {}, IntegrationReadinessState(
            False,
            "Stored integration credentials could not be read. Save them again before retrying.",
            bool(integration.credentials_encrypted),
        ))
    has_credentials = any(credentials.values())
    reason = None
    try:
        if credential_has_control(raw.replace("\n", "")):
            raise IntegrationCheckError(CREDENTIAL_FORMAT_ERROR)
        if config_has_misplaced_credentials(config):
            raise IntegrationCheckError(MISPLACED_CREDENTIALS)
        if provider in _TOKEN_INPUTS:
            _provider_token(provider, credentials)
        elif provider == "salesforce":
            _salesforce_target(config, credentials, resolve_dns=False)
        elif provider == "zendesk":
            _zendesk_target(config, credentials)
        else:
            # Custom and webhook health checks intentionally permit no auth.
            _custom_url(config, resolve_dns=False)
            _custom_token(credentials)
    except IntegrationCheckError as exc:
        reason = str(exc)
    return _IntegrationInputs(
        provider, config, credentials,
        IntegrationReadinessState(reason is None, reason, has_credentials),
    )


def integration_readiness(integration: Integration) -> IntegrationReadinessState:
    return _inspect_inputs(integration).readiness


def _outcome(
    provider: str,
    started: float,
    *,
    summary: str = "",
    counts: dict[str, int] | None = None,
    error: str | None = None,
) -> SyncOutcome:
    return SyncOutcome(
        provider=provider,
        ok=error is None,
        summary=summary,
        counts=counts or {},
        duration_ms=max(0, round((time.perf_counter() - started) * 1000)),
        error=error,
        finished_at=datetime.now(UTC),
    )


def sync_integration(integration: Integration) -> SyncOutcome:
    """Read a small amount of real provider data and return a non-secret summary."""
    started = time.perf_counter()
    inputs = _inspect_inputs(integration)
    if inputs.readiness.reason is not None:
        return _outcome(inputs.provider, started, error=inputs.readiness.reason)
    try:
        summary, counts = _SYNCS[inputs.provider](inputs.config, inputs.credentials)
    except IntegrationCheckError as exc:
        return _outcome(inputs.provider, started, error=str(exc))
    return _outcome(inputs.provider, started, summary=summary, counts=counts)


def test_integration(integration: Integration) -> str:
    """Verify an integration and return a human-readable success detail."""
    inputs = _inspect_inputs(integration)
    if inputs.readiness.reason is not None:
        raise IntegrationCheckError(inputs.readiness.reason)
    return _CHECKERS[inputs.provider](inputs.config, inputs.credentials)
