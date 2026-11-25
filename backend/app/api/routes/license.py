"""Authenticated customer license status and administration endpoints.

The status endpoint is readable by any authenticated member. Activation,
renewal, and installation-identity rotation are restricted to a deployment
administrator. Administration is *deployment-wide*: authority comes from the
first-owner ``/setup`` claim (an immutable user-id binding) or the legacy
``ONEONE_LICENSE_ADMIN_EMAILS`` allowlist, never from a workspace role on its
own. Production fails closed with ``503 admin_unconfigured`` while neither path
is configured. In development only, an installation with no configured
administrator keeps the historical workspace-owner behaviour for local use.
Responses never include activation tokens, token hashes, private keys, or the
signed entitlement blob.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import PrincipalDep, SessionDep
from app.auth import ROLE_RANK, Principal
from app.core.config import get_settings
from app.installation_setup import get_installation_administrator
from app.licensing import client
from app.licensing.service import (
    LicenseStatus,
    activate_license,
    get_license_status,
    renew_license,
    rotate_local_installation,
)

router = APIRouter(prefix="/license", tags=["licensing"])

ROTATE_CONFIRMATION = "rotate-installation-identity"
_NO_STORE = {"Cache-Control": "no-store"}


class LicenseApiError(HTTPException):
    """License HTTP error carrying a stable machine-readable code."""

    def __init__(self, status_code: int, code: str, detail: str):
        super().__init__(status_code=status_code, detail=detail, headers=_NO_STORE)
        self.code = code


class ActivateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str = Field(min_length=8, max_length=512, pattern=r"^\S+$")


class RotateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirm: str = Field(min_length=1, max_length=64)


def license_administrator(
    principal: PrincipalDep,
    session: SessionDep,
) -> Principal:
    """Explicit deployment-wide boundary for installation administration.

    License state is installation-global, so authority must not be derived from
    membership in whichever workspace the session happens to select. An
    administrator is either:

    * the account bound by the first-owner ``/setup`` claim (immutable user id,
      stored in ``installation_administrator``), or
    * an authenticated account whose email is listed in the legacy
      ``ONEONE_LICENSE_ADMIN_EMAILS`` allowlist.

    Either way the account must still hold at least the ``admin`` role in the
    current workspace and may not act through a workspace API key.

    When neither path is configured, production fails closed so a public signup
    cannot become the installation administrator by becoming a workspace owner.
    Development keeps the historical workspace-owner fallback so existing local
    flows and installations keep working.
    """

    settings = get_settings()
    if principal.api_key_id is not None:
        raise LicenseApiError(
            403,
            "not_authorized",
            "Installation administration requires an interactive user session, "
            "not a workspace API key",
        )
    if ROLE_RANK.get(principal.role, 0) < ROLE_RANK["admin"]:
        raise LicenseApiError(
            403,
            "not_authorized",
            "Only a workspace owner or administrator may administer the installation license",
        )

    administrator = get_installation_administrator(session)
    if administrator is not None and administrator.user_id == principal.user.id:
        return principal

    allowlist = set(settings.license_admin_emails)
    email = principal.user.email.strip().lower()
    if allowlist:
        if email not in allowlist:
            raise LicenseApiError(
                403,
                "not_authorized",
                "This account is not a designated installation administrator",
            )
        return principal

    if administrator is not None:
        # An administrator is configured, but it is a different immutable
        # account. Do not fall back to a workspace owner or report the
        # installation as unconfigured.
        raise LicenseApiError(
            403,
            "not_authorized",
            "This account is not the designated installation administrator",
        )

    if settings.is_production:
        # Fail closed: an unconfigured deployment administrator must never be
        # inferred from a self-service workspace owner.
        raise LicenseApiError(
            503,
            "admin_unconfigured",
            "Installation administration is not configured; run the first-owner "
            "setup command and claim the code at /setup, or set "
            "ONEONE_LICENSE_ADMIN_EMAILS to designate a deployment administrator",
        )
    if principal.role != "owner":
        raise LicenseApiError(
            403,
            "not_authorized",
            "Only a workspace owner may administer the installation license "
            "while no deployment administrator is configured",
        )
    return principal


LicenseAdminDep = Annotated[Principal, Depends(license_administrator)]


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _status_payload(status: LicenseStatus) -> dict[str, object]:
    payload = status.to_dict()
    for key in ("issued_at", "activated_at", "expires_at", "last_observed_at", "checked_at"):
        payload[key] = _iso(payload.get(key))  # type: ignore[arg-type]
    clock = payload.get("clock")
    if isinstance(clock, dict):
        clock["last_observed_at"] = _iso(clock.get("last_observed_at"))  # type: ignore[arg-type]
    return payload


def _handle_service_error(exc: client.LicenseServiceError) -> LicenseApiError:
    return LicenseApiError(exc.status_code, exc.code, exc.message)


@router.get("/status")
def read_status(session: SessionDep, _principal: PrincipalDep) -> JSONResponse:
    status = get_license_status(session, get_settings())
    return JSONResponse(content=_status_payload(status), headers=_NO_STORE)


@router.post("/activate")
def activate(
    payload: ActivateRequest,
    session: SessionDep,
    _principal: LicenseAdminDep,
) -> JSONResponse:
    try:
        status = activate_license(session, payload.token, get_settings())
    except client.LicenseServiceError as exc:
        raise _handle_service_error(exc) from None
    return JSONResponse(content=_status_payload(status), headers=_NO_STORE)


@router.post("/renew")
def renew(
    payload: ActivateRequest,
    session: SessionDep,
    _principal: LicenseAdminDep,
) -> JSONResponse:
    try:
        status = renew_license(session, payload.token, get_settings())
    except client.LicenseServiceError as exc:
        raise _handle_service_error(exc) from None
    return JSONResponse(content=_status_payload(status), headers=_NO_STORE)


@router.post("/installation/rotate")
def rotate_installation(
    payload: RotateRequest,
    session: SessionDep,
    _principal: LicenseAdminDep,
) -> JSONResponse:
    if payload.confirm != ROTATE_CONFIRMATION:
        raise LicenseApiError(
            422,
            "confirmation_required",
            f'Rotating the installation identity requires confirm="{ROTATE_CONFIRMATION}"',
        )
    status = rotate_local_installation(session, get_settings())
    return JSONResponse(content=_status_payload(status), headers=_NO_STORE)
