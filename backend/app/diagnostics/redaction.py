"""Best-effort redaction for diagnostic messages and support bundles.

Redaction is a safety layer, not a substitute for an explicit field allowlist.
Diagnostic code never serializes settings objects or raw environment mappings.
Exception text is normalized, truncated, stripped of credential-bearing URLs and
common token shapes, and scrubbed of every configured secret value we know about.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

_MAX_MESSAGE = 600

_SECRET_SETTING_FIELDS = (
    "secret_key",
    "voice_worker_secret",
    "metrics_token",
    "otel_auth_token",
    "llm_api_key",
    "embedding_api_key",
    "twilio_auth_token",
    "telnyx_api_key",
    "telephony_media_token",
    "smtp_password",
    "bootstrap_password",
)

_URL_WITH_USERINFO = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)([^/\s@]+)@")
_QUERY_SECRET = re.compile(
    r"(?i)([?&](?:access_token|api_key|apikey|auth|key|password|secret|token)=)[^&\s#]+"
)
_AUTH_HEADER = re.compile(
    r"(?i)\b(authorization|proxy-authorization)['\"]?\s*:\s*['\"]?\s*"
    r"(?:bearer|basic)?\s*['\"]?[^\s,;\"']+"
)
_BEARER = re.compile(r"(?i)\b(bearer)\s+[a-z0-9._~+/=-]{8,}")
_KEY_VALUE = re.compile(
    r"(?i)\b(api[_-]?key|auth[_-]?token|access[_-]?token|client[_-]?secret|"
    r"password|passwd|secret[_-]?key|token)\b['\"]?\s*[:=]\s*[\"']?[^\s\"',;]+"
)
_JWT = re.compile(
    r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"
)
_OPENAI_KEY = re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b")
_SLACK_TOKEN = re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")
_AWS_KEY = re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b")
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_HOSTNAME = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$")


def _known_settings_secrets(settings: Any) -> list[str]:
    values: list[str] = []
    for field in _SECRET_SETTING_FIELDS:
        value = getattr(settings, field, "")
        if isinstance(value, str) and value:
            values.append(value)
    for field in ("database_url", "redis_url"):
        value = getattr(settings, field, "")
        if not isinstance(value, str) or not value:
            continue
        try:
            password = urlsplit(value).password
        except ValueError:
            password = None
        if password:
            values.append(password)
    return values


def environment_secrets() -> list[str]:
    """Collect likely secret environment values without retaining their names."""

    values: list[str] = []
    for name, value in os.environ.items():
        if not name.startswith("ONEONE_") or not value or len(value) < 4:
            continue
        upper = name.upper()
        if any(
            marker in upper
            for marker in ("SECRET", "TOKEN", "PASSWORD", "API_KEY", "PRIVATE_KEY")
        ):
            values.append(value)
    return values


class SecretRedactor:
    """Redact known secret values and common credential shapes from text."""

    def __init__(self, secrets: Iterable[str] = ()) -> None:
        unique = {
            value
            for value in secrets
            if isinstance(value, str) and len(value) >= 4 and value.strip()
        }
        # Longest first so a secret containing another secret still disappears.
        self._secrets = sorted(unique, key=len, reverse=True)
        self._home = str(Path.home())
        self._home_pattern = (
            re.compile(re.escape(self._home), re.IGNORECASE) if self._home else None
        )

    @classmethod
    def from_settings(
        cls,
        settings: Any = None,
        *,
        extra: Iterable[str] = (),
    ) -> SecretRedactor:
        values = list(extra) + environment_secrets()
        if settings is not None:
            values.extend(_known_settings_secrets(settings))
        return cls(values)

    def redact(self, value: Any, *, max_length: int = _MAX_MESSAGE) -> str:
        if value is None:
            return ""
        text = str(value)
        text = _ANSI.sub("", text)
        text = _CONTROL.sub(" ", text)
        # Bound the work before running substitutions so a multi-megabyte
        # exception message cannot drive unbounded regex/allocation cost.
        raw_limit = max(256, max_length * 4)
        if len(text) > raw_limit:
            text = text[:raw_limit]
        if self._home_pattern is not None:
            text = self._home_pattern.sub("~", text)
        for secret in self._secrets:
            text = text.replace(secret, "[REDACTED]")
        text = _URL_WITH_USERINFO.sub(r"\1[REDACTED]@", text)
        text = _QUERY_SECRET.sub(r"\1[REDACTED]", text)
        text = _AUTH_HEADER.sub(r"\1: [REDACTED]", text)
        text = _BEARER.sub(r"\1 [REDACTED]", text)
        text = _KEY_VALUE.sub(r"\1=[REDACTED]", text)
        text = _JWT.sub("[REDACTED]", text)
        text = _OPENAI_KEY.sub("[REDACTED]", text)
        text = _SLACK_TOKEN.sub("[REDACTED]", text)
        text = _AWS_KEY.sub("[REDACTED]", text)
        text = " ".join(text.split())
        if len(text) > max_length:
            text = text[: max(0, max_length - 3)] + "..."
        return text

    def path(self, value: str | Path) -> str:
        """Return a display path with the operator home directory collapsed."""

        return self.redact(str(value), max_length=260)

    def safe_host(self, value: str) -> str | None:
        host = (value or "").strip().rstrip(".")
        if not host or ".." in host or not _HOSTNAME.fullmatch(host):
            return None
        return host.lower()


def redact_dsn(value: str) -> str:
    """Return only the SQL dialect for a connection URL, never the URL itself."""

    if not value:
        return "unconfigured"
    scheme = value.split("://", 1)[0].split("+", 1)[0].strip().lower()
    return scheme or "unknown"


def sanitize_hostname(value: str) -> str | None:
    host = (value or "").strip().rstrip(".")
    if not host or ".." in host or not _HOSTNAME.fullmatch(host):
        return None
    return host.lower()
