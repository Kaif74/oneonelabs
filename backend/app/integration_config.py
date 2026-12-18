"""Boundary between public integration settings and encrypted credentials."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any
from urllib.parse import parse_qsl, urlsplit

MISPLACED_CREDENTIALS = (
    "Remove secrets from Config and enter them under Credentials. "
    "Use an endpoint URL without embedded credentials."
)
CREDENTIAL_FORMAT_ERROR = (
    "Integration credentials contain invalid characters. Use one KEY=value per line."
)
REDACTED = "••••"

# Match config keys independent of separator or casing (e.g. x-api-key or accessToken).
_SECRET_MARKERS = (
    "secret", "token", "password", "passwd", "apikey", "credential", "privatekey",
    "authorization",
)
_PROVIDER_LABELS = (
    r"(?:Slack|HubSpot|Salesforce|Zendesk|Intercom|Stripe|Notion|The integration endpoint)"
)
_URL_LABELS = r"(?:Salesforce instance URL|Integration health URL)"
_REQUIRED_LABELS = (
    r"(?:Slack token|HubSpot token|Salesforce access token|Salesforce instance_url|"
    r"Zendesk (?:subdomain|email|API token)|Intercom token|Stripe secret key|Notion token|"
    r"config\.health_url)"
)
SLACK_PUBLIC_ERRORS = frozenset(
    ("invalid_auth", "not_authed", "token_revoked", "account_inactive",
     "missing_scope", "ratelimited")
)
_SAFE_ERRORS = (
    MISPLACED_CREDENTIALS,
    CREDENTIAL_FORMAT_ERROR,
    "Stored integration credentials could not be read. Save them again before retrying.",
    "Automatic connection checks and data sync are not supported for this provider.",
    "Zendesk subdomain is not a valid hostname",
    "Slack rejected the token. Check the credentials and scopes.",
    "Sync failed. Test the connection again for current details.",
)
_SAFE_ERROR_SHAPES = re.compile(
    rf"{_PROVIDER_LABELS} returned HTTP [1-5][0-9]{{2}}\. Check the credentials and scopes\."
    rf"|Could not reach {_PROVIDER_LABELS}\."
    rf"|{_PROVIDER_LABELS} did not respond in time\."
    rf"|{_PROVIDER_LABELS} request could not be sent\. Check the saved connection settings\."
    rf"|{_REQUIRED_LABELS} is required for this integration"
    rf"|{_URL_LABELS} must be an absolute http\(s\) URL"
    r"|Private and loopback (?:salesforce instance url|integration health url) "
    r"destinations are disabled in this environment"
)
_SAFE_SUMMARY_SHAPES = re.compile(
    r"Slack: [0-9]+ users and [0-9]+ channels on the first page"
    r"|HubSpot CRM: [0-9]+ contacts(?: on the first page)? and "
    r"[0-9]+ companies(?: on the first page)?"
    r"|Salesforce: [0-9]+ contacts"
    r"|Zendesk: [0-9]+ tickets and [0-9]+ users"
    r"|Intercom: [0-9]+ contacts"
    r"|Stripe: [0-9]+ customers on the first page(?: \(more available\))?"
    r"|Notion: [0-9]+ pages and [0-9]+ users"
    r"|Health check succeeded in [0-9]+ ms"
)
_COUNTERS = frozenset(
    ("users", "channels", "contacts", "companies", "tickets", "customers", "pages", "latency_ms")
)


def _secret_key(key: str) -> bool:
    compact = re.sub(r"[^a-z0-9]", "", key.lower())
    return (
        compact in {"auth", "proxyauth", "bearer", "sig", "cookie", "setcookie", "jwt", "sessionid"}
        or compact.endswith("signature")
        or any(marker in compact for marker in _SECRET_MARKERS)
    )


def url_has_credentials(value: str) -> bool:
    """Recognize user info and credential parameters without resolving or echoing a URL."""
    url = value.strip()
    if not url.lower().startswith(("https://", "http://")):
        return False
    try:
        parsed = urlsplit(url)
        authority, query, fragment = parsed.netloc, parsed.query, parsed.fragment
    except ValueError:
        # Also redact user info in a legacy URL with malformed authority.
        remainder = url.partition("://")[2]
        authority = re.split(r"[/#?]", remainder, maxsplit=1)[0]
        without_fragment, _, fragment = remainder.partition("#")
        query = without_fragment.partition("?")[2]
    return "@" in authority or any(
        (_secret_key(key) or key.lower() == "key")
        for component in (query, fragment)
        for key, _ in parse_qsl(component.replace(";", "&"), keep_blank_values=True)
    )


def _project(value: Any) -> tuple[Any, bool]:
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        contains_secrets = False
        for key, item in value.items():
            if item and _secret_key(key):
                result[key] = REDACTED
                contains_secrets = True
            else:
                result[key], redacted = _project(item)
                contains_secrets |= redacted
        return result, contains_secrets
    if isinstance(value, list):
        projected = [_project(item) for item in value]
        return [value for value, _ in projected], any(flag for _, flag in projected)
    if isinstance(value, str) and url_has_credentials(value):
        return REDACTED, True
    return value, False


def config_has_misplaced_credentials(config: dict[str, Any]) -> bool:
    # The server owns this record. Historical diagnostics are not adapter config.
    return _project({key: value for key, value in config.items() if key != "last_sync"})[1]


def _public_error(error: object) -> str:
    if isinstance(error, str):
        if error in _SAFE_ERRORS or _SAFE_ERROR_SHAPES.fullmatch(error):
            return error
        if error.startswith("Slack rejected the token: "):
            if error.removeprefix("Slack rejected the token: ") in SLACK_PUBLIC_ERRORS:
                return error
            return "Slack rejected the token. Check the credentials and scopes."
        # Old clients persisted transport exception text, possibly containing a header.
        transport = re.match(rf"Could not reach ({_PROVIDER_LABELS}):", error)
        if transport:
            return f"Could not reach {transport[1]}."
    return "Sync failed. Test the connection again for current details."


def public_last_sync(raw: object, provider: str) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    ok = raw.get("ok")
    duration_ms = raw.get("duration_ms")
    finished_at = raw.get("finished_at")
    if not isinstance(ok, bool) or type(duration_ms) is not int or not isinstance(finished_at, str):
        return None
    try:
        datetime.fromisoformat(finished_at)
    except ValueError:
        return None
    raw_counts = raw.get("counts", {})
    summary = raw.get("summary")
    return {
        "provider": provider,
        "ok": ok,
        "summary": (
            summary if isinstance(summary, str) and _SAFE_SUMMARY_SHAPES.fullmatch(summary)
            else "Sync completed." if ok else ""
        ),
        "counts": (
            {key: value for key, value in raw_counts.items()
             if key in _COUNTERS and type(value) is int} if isinstance(raw_counts, dict) else {}
        ),
        "duration_ms": duration_ms,
        "error": None if ok else _public_error(raw.get("error")),
        "finished_at": finished_at,
    }


def public_integration_config(config: dict[str, Any], provider: str) -> dict[str, Any]:
    """Project legacy records without changing raw storage or copying arbitrary diagnostics."""
    public, _ = _project({key: value for key, value in config.items() if key != "last_sync"})
    last_sync = public_last_sync(config.get("last_sync"), provider)
    if last_sync is not None:
        public["last_sync"] = last_sync
    return public


def credential_has_control(value: str) -> bool:
    return any(
        ord(char) < 32 or 127 <= ord(char) <= 159 or char in "\u2028\u2029" for char in value
    )


def encode_integration_credentials(credentials: dict[str, str]) -> str:
    if any(
        not key.strip() or "=" in key
        or credential_has_control(key) or credential_has_control(value)
        for key, value in credentials.items()
    ):
        raise ValueError(CREDENTIAL_FORMAT_ERROR)
    return "\n".join(f"{key}={value}" for key, value in credentials.items())
