"""Installation first-owner setup endpoints.

The setup page is same-origin and requires an interactive browser session. A
host operator issues a one-time code for the intended account with
``python -m app.installation_cli issue-code``; the page submits the code in a
request body. The code never appears in a URL, log line, or response.

Claiming consumes the code and persists the installation administrator in one
transaction. Exactly one concurrent submission succeeds. The resulting binding
is durable and is used by the licensing authorization boundary alongside the
legacy ``ONEONE_LICENSE_ADMIN_EMAILS`` allowlist.
"""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import PrincipalDep, SessionDep
from app.auth import Principal
from app.installation_setup import (
    SetupError,
    claim_setup_code,
    get_installation_administrator,
    get_pending_setup_code,
    owned_workspaces,
)

router = APIRouter(prefix="/installation", tags=["installation"])

_NO_STORE = {"Cache-Control": "no-store"}

NEXT_STEPS = [
    "Activate or renew the installation license with this account "
    "(POST /api/v1/license/activate) so new sessions and dials are admitted.",
    "Finish installation hardening next: HTTPS and the public hostname, provider "
    "credentials, number routing, and a diagnostic call. The guided setup wizard "
    "is a separate follow-up.",
    "Keep host recovery available: issue a replacement setup code if this "
    "administrator account is lost, and reissue one after restoring a backup.",
]


class InstallationSetupApiError(HTTPException):
    """Setup HTTP error carrying a stable machine-readable code."""

    def __init__(self, status_code: int, code: str, detail: str):
        super().__init__(status_code=status_code, detail=detail, headers=_NO_STORE)
        self.code = code


class SetupClaimRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=8, max_length=256, pattern=r"^\S+$")
    workspace_id: str = Field(min_length=1, max_length=64)


def _require_interactive_session(principal: Principal) -> None:
    if principal.api_key_id is not None or principal.session_id is None:
        raise InstallationSetupApiError(
            403,
            "interactive_session_required",
            "Installation setup requires an interactive browser session, "
            "not a workspace API key",
        )


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


@router.get("/setup")
def read_setup_status(
    principal: PrincipalDep,
    session: SessionDep,
) -> JSONResponse:
    """Report whether setup is configured and which workspaces can be selected.

    Returns no code material, only whether a code is outstanding for the
    current account and when it expires.
    """

    _require_interactive_session(principal)
    administrator = get_installation_administrator(session)
    pending = get_pending_setup_code(session, principal.user.id)
    workspaces = owned_workspaces(session, principal.user.id)
    return JSONResponse(
        content={
            "administrator_configured": administrator is not None,
            "administrator_is_current_user": (
                administrator is not None
                and administrator.user_id == principal.user.id
            ),
            "code_pending_for_current_user": pending is not None,
            "code_expires_at": _iso(pending.expires_at) if pending is not None else None,
            "workspaces": [
                {
                    "id": workspace.id,
                    "name": workspace.name,
                    "slug": workspace.slug,
                    "role": role,
                }
                for workspace, role in workspaces
            ],
            "next_steps": NEXT_STEPS,
        },
        headers=_NO_STORE,
    )


@router.post("/setup/claim")
def claim_installation_setup(
    payload: SetupClaimRequest,
    principal: PrincipalDep,
    session: SessionDep,
) -> JSONResponse:
    """Consume a one-time code and bind installation administration.

    The request body carries the code; it is never reflected in the response.
    """

    _require_interactive_session(principal)
    try:
        administrator = claim_setup_code(
            session,
            code=payload.code,
            user_id=principal.user.id,
            workspace_id=payload.workspace_id,
            auth_session_id=principal.session_id,
        )
    except SetupError as exc:
        raise InstallationSetupApiError(
            exc.status_code, exc.code, exc.message
        ) from None
    return JSONResponse(
        content={
            "ok": True,
            "administrator": {
                "user_id": administrator.user_id,
                "claimed_at": _iso(administrator.claimed_at),
            },
            "next_steps": NEXT_STEPS,
        },
        headers=_NO_STORE,
    )
