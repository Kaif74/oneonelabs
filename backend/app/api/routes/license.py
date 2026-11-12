"""Authenticated customer license status and administration endpoints.

The status endpoint is readable by any authenticated member. Activation,
renewal, and installation-identity rotation are restricted to the deployment
administrator: a workspace owner, optionally narrowed by
``ONEONE_LICENSE_ADMIN_EMAILS``. Responses never include activation tokens,
token hashes, private keys, or the signed entitlement blob.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import PrincipalDep, SessionDep
from app.auth import Principal
from app.core.config import get_settings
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


def license_administrator(principal: PrincipalDep) -> Principal:
    """Explicit deployment-administrator boundary for license administration."""

    if principal.role != "owner":
        raise LicenseApiError(
            403,
            "not_authorized",
            "Only a workspace owner may administer the installation license",
        )
    allowlist = set(get_settings().license_admin_emails)
    if allowlist and principal.user.email.strip().lower() not in allowlist:
        raise LicenseApiError(
            403,
            "not_authorized",
            "This account is not a designated license administrator",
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
