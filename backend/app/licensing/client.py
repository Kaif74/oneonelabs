"""HTTP client for the separate licensing service.

The client maps service failures to a small, stable set of customer-facing
codes. It never logs or returns the activation token, the raw service body, or
key material. A successful response is only a transport result; the caller must
verify the signed entitlement locally before persisting it.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

import httpx

logger = logging.getLogger("oneone.licensing.client")

_MAX_RESPONSE_BYTES = 16 * 1024
_MAX_TOKEN_LENGTH = 512

CODE_INVALID_TOKEN = "invalid_token"
CODE_PASS_REVOKED = "pass_revoked"
CODE_INSTALLATION_MISMATCH = "installation_mismatch"
CODE_RENEWAL_REQUIRED = "renewal_required"
CODE_ACTIVATION_REQUIRED = "activation_required"
CODE_REQUEST_ID_CONFLICT = "request_id_conflict"
CODE_SERVICE_UNAVAILABLE = "service_unavailable"
CODE_INVALID_SERVICE_RESPONSE = "invalid_service_response"

_KNOWN_CONFLICT_CODES = {
    CODE_INSTALLATION_MISMATCH,
    CODE_RENEWAL_REQUIRED,
    CODE_ACTIVATION_REQUIRED,
    CODE_REQUEST_ID_CONFLICT,
}

_CONFLICT_MESSAGES = {
    CODE_INSTALLATION_MISMATCH: (
        "This pass is already bound to a different installation. Contact the operator "
        "for a replacement pass."
    ),
    CODE_RENEWAL_REQUIRED: (
        "This installation already has a license pass. Renew with this new pass token "
        "instead of activating it."
    ),
    CODE_ACTIVATION_REQUIRED: (
        "This installation has no current entitlement to renew. Activate a new pass first."
    ),
    CODE_REQUEST_ID_CONFLICT: (
        "The request conflicted with an earlier activation attempt. Retry the request."
    ),
}


class LicenseServiceError(Exception):
    """A safe, customer-facing licensing service failure."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status_code: int = 503,
        remote_status: int | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.remote_status = remote_status


@dataclass(frozen=True)
class RemoteEntitlement:
    """The signed artifact returned by the licensing service."""

    signed_entitlement: str
    entitlement_id: str
    replayed: bool = False


def _safe_json(response: httpx.Response) -> dict[str, Any] | None:
    if len(response.content) > _MAX_RESPONSE_BYTES:
        return None
    try:
        payload = response.json()
    except (ValueError, UnicodeDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def _response_code(payload: dict[str, Any] | None) -> str | None:
    """Extract a known conflict code without trusting arbitrary service text."""

    if not payload:
        return None
    candidates: list[Any] = []
    for key in ("code", "reason", "error"):
        candidates.append(payload.get(key))
    detail = payload.get("detail")
    candidates.append(detail)
    if isinstance(detail, dict):
        for key in ("code", "reason", "error"):
            candidates.append(detail.get(key))
    for candidate in candidates:
        if isinstance(candidate, str) and candidate in _KNOWN_CONFLICT_CODES:
            return candidate
    return None


def _unavailable() -> LicenseServiceError:
    return LicenseServiceError(
        CODE_SERVICE_UNAVAILABLE,
        "The licensing service is unavailable. Your locally installed license, if any, "
        "remains valid; try again later.",
    )


def _invalid_token() -> LicenseServiceError:
    return LicenseServiceError(
        CODE_INVALID_TOKEN,
        "The activation token is unknown, already used, or entered incorrectly. "
        "Check the token or request a new pass.",
        status_code=400,
    )


def _post(
    base_url: str,
    operation: str,
    payload: dict[str, str],
    timeout_seconds: float,
) -> RemoteEntitlement:
    base = (base_url or "").strip().rstrip("/")
    if not base:
        raise LicenseServiceError(
            CODE_SERVICE_UNAVAILABLE,
            "The licensing service URL is not configured. Set ONEONE_LICENSE_SERVICE_URL.",
        )
    token = payload.get("token", "")
    if not token or len(token) > _MAX_TOKEN_LENGTH:
        raise _invalid_token()
    request_id = payload.get("request_id", "").strip()
    if not request_id or len(request_id) > 128:
        raise LicenseServiceError(
            CODE_INVALID_SERVICE_RESPONSE,
            "The activation request could not be created. Retry the request.",
        )

    url = f"{base}/api/v1/{operation}"
    timeout = max(1.0, float(timeout_seconds))
    try:
        with httpx.Client(timeout=timeout, follow_redirects=False) as client:
            response = client.post(url, json=payload)
    except httpx.TimeoutException:
        logger.warning("License service %s timed out request_id=%s", operation, request_id)
        raise _unavailable() from None
    except (httpx.HTTPError, OSError) as exc:
        logger.warning(
            "License service %s failed request_id=%s error=%s",
            operation,
            request_id,
            type(exc).__name__,
        )
        raise _unavailable() from None

    logger.info(
        "License service %s request_id=%s status=%s",
        operation,
        request_id,
        response.status_code,
    )
    status = response.status_code
    if status == 200:
        return _parse_success(response, payload["installation_id"])
    if status in {400, 404}:
        raise _invalid_token()
    if status == 409:
        body = _safe_json(response)
        code = _response_code(body) or "license_conflict"
        message = _CONFLICT_MESSAGES.get(
            code,
            "The licensing service rejected the request because installation state "
            "conflicts. Check the current license status and retry.",
        )
        raise LicenseServiceError(code, message, status_code=409, remote_status=status)
    if status == 410:
        raise LicenseServiceError(
            CODE_PASS_REVOKED,
            "This pass has been revoked. Contact the operator for a replacement pass.",
            status_code=410,
            remote_status=status,
        )
    if status == 429 or status >= 500:
        raise _unavailable()
    raise LicenseServiceError(
        CODE_SERVICE_UNAVAILABLE,
        "The licensing service could not process the request. Try again later.",
        remote_status=status,
    )


def _parse_success(response: httpx.Response, installation_id: str) -> RemoteEntitlement:
    body = _safe_json(response)
    if body is None:
        raise LicenseServiceError(
            CODE_INVALID_SERVICE_RESPONSE,
            "The licensing service returned an unreadable response. No license state "
            "was changed; try again later.",
        )
    entitlement = body.get("entitlement")
    entitlement_id = body.get("entitlement_id")
    returned_installation = body.get("installation_id")
    if (
        not isinstance(entitlement, str)
        or not entitlement
        or len(entitlement) > 8192
        or not isinstance(entitlement_id, str)
        or not entitlement_id
        or len(entitlement_id) > 64
    ):
        raise LicenseServiceError(
            CODE_INVALID_SERVICE_RESPONSE,
            "The licensing service returned an incomplete response. No license state "
            "was changed; try again later.",
        )
    if returned_installation and returned_installation != installation_id:
        raise LicenseServiceError(
            CODE_INVALID_SERVICE_RESPONSE,
            "The licensing service returned an entitlement for a different installation. "
            "No license state was changed.",
        )
    return RemoteEntitlement(
        signed_entitlement=entitlement,
        entitlement_id=entitlement_id,
        replayed=body.get("replayed") is True,
    )


def activate(
    base_url: str,
    *,
    token: str,
    installation_id: str,
    request_id: str,
    timeout_seconds: float = 10,
) -> RemoteEntitlement:
    return _post(
        base_url,
        "activate",
        {
            "token": token,
            "installation_id": installation_id,
            "request_id": request_id,
        },
        timeout_seconds,
    )


def renew(
    base_url: str,
    *,
    token: str,
    installation_id: str,
    request_id: str,
    timeout_seconds: float = 10,
) -> RemoteEntitlement:
    return _post(
        base_url,
        "renew",
        {
            "token": token,
            "installation_id": installation_id,
            "request_id": request_id,
        },
        timeout_seconds,
    )
