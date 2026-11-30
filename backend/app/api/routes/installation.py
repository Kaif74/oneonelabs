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

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import update
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.api.deps import PrincipalDep, SessionDep, WorkspaceSessionDep
from app.api.routes.license import license_administrator
from app.auth import Principal
from app.core.config import get_settings
from app.installation_setup import (
    SetupError,
    claim_setup_code,
    get_installation_administrator,
    get_pending_setup_code,
    owned_workspaces,
)
from app.models import Agent, PhoneNumber, utcnow

router = APIRouter(prefix="/installation", tags=["installation"])

_NO_STORE = {"Cache-Control": "no-store"}

NEXT_STEPS = [
    "Activate or renew the installation license with this account "
    "(POST /api/v1/license/activate) so new sessions and dials are admitted.",
    "Finish installation hardening below: verify the public HTTPS URLs, connect "
    "providers, publish the agent, and route a verified Twilio number.",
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
            "Installation setup requires an interactive browser session, not a workspace API key",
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
                administrator is not None and administrator.user_id == principal.user.id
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
        raise InstallationSetupApiError(exc.status_code, exc.code, exc.message) from None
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


class WizardDiagnosticRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    number_id: str = Field(min_length=1, max_length=64)
    agent_id: str = Field(min_length=1, max_length=64)


class WizardRouteRequest(WizardDiagnosticRequest):
    confirm: bool = False
    expected_agent_id: str | None = Field(default=None, min_length=1, max_length=64)


def _require_deployment_administrator(principal: Principal, session: SessionDep) -> None:
    """Require both an interactive session and installation administration."""

    _require_interactive_session(principal)
    license_administrator(principal, session)


@router.get("/wizard")
def read_wizard(
    principal: PrincipalDep,
    session: WorkspaceSessionDep,
    agent_id: str | None = Query(default=None, max_length=64),
    number_id: str | None = Query(default=None, max_length=64),
) -> JSONResponse:
    """Derive guided-setup progress from current server state.

    Optional ``agent_id``/``number_id`` select the operator's current choices;
    otherwise the most recently published agent and its first verified number
    are used. No secrets are returned.
    """

    _require_deployment_administrator(principal, session)
    from app.installation_wizard import wizard_status

    status = wizard_status(
        session,
        user_id=principal.user.id,
        workspace_id=principal.workspace.id,
        agent_id=agent_id,
        number_id=number_id,
    )
    return JSONResponse(content=status, headers=_NO_STORE)


@router.post("/wizard/https-check")
def check_public_urls(
    principal: PrincipalDep,
    session: WorkspaceSessionDep,
) -> JSONResponse:
    """Probe the configured public URLs from this host (reachability, not config)."""

    _require_deployment_administrator(principal, session)
    from app.installation_wizard import probe_public_urls

    return JSONResponse(content=probe_public_urls(get_settings()), headers=_NO_STORE)


@router.post("/wizard/route")
def route_number(
    payload: WizardRouteRequest,
    principal: PrincipalDep,
    session: WorkspaceSessionDep,
) -> JSONResponse:
    """Route a verified carrier number to the selected agent.

    Replacing an existing route requires ``confirm=true`` so the operator does
    not silently move a live number.
    """

    _require_deployment_administrator(principal, session)
    from app.installation_wizard import (
        routable_release,
        route_readiness_guards,
        verified_twilio_number,
    )

    number = session.get(PhoneNumber, payload.number_id)
    if number is None:
        raise InstallationSetupApiError(404, "number_not_found", "That number does not exist")
    if number.provider != "Twilio":
        raise InstallationSetupApiError(
            422, "unsupported_carrier", "The guided wizard routes Twilio numbers"
        )
    agent = session.get(Agent, payload.agent_id)
    if agent is None:
        raise InstallationSetupApiError(404, "agent_not_found", "That agent does not exist")
    registration = verified_twilio_number(session, number)
    if registration is None:
        raise InstallationSetupApiError(
            409,
            "number_unverified",
            "Verify this number with the carrier connection before routing it",
        )
    previous_agent_id = number.agent_id
    replacing = previous_agent_id is not None and previous_agent_id != agent.id
    if replacing and not payload.confirm:
        raise InstallationSetupApiError(
            409,
            "confirmation_required",
            "This number is already routed to another agent; confirm the replacement",
        )
    if (
        replacing or payload.confirm or "expected_agent_id" in payload.model_fields_set
    ) and payload.expected_agent_id != previous_agent_id:
        raise InstallationSetupApiError(
            409,
            "route_changed",
            "The route changed. Refresh and review it before confirming.",
        )
    release = (
        routable_release(session, agent) if number.status in {"active", "provisioning"} else None
    )
    if release is None:
        raise InstallationSetupApiError(
            409,
            "route_not_ready",
            "Select an active number and an agent with a call-ready release.",
        )
    assignment = (
        update(PhoneNumber)
        .where(
            PhoneNumber.id == number.id,
            PhoneNumber.workspace_id == principal.workspace.id,
            PhoneNumber.agent_id == previous_agent_id,
            PhoneNumber.status == number.status,
            PhoneNumber.provider == "Twilio",
            PhoneNumber.number == number.number,
            *route_readiness_guards(release, registration),
        )
        .values(agent_id=agent.id, status="active", updated_at=utcnow())
        .execution_options(synchronize_session=False)
    )
    try:
        changed = session.execute(assignment)
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) != "55P03":  # PostgreSQL lock_not_available
            raise
        changed = None
    if changed is None or changed.rowcount != 1:
        session.rollback()
        raise InstallationSetupApiError(
            409,
            "route_changed",
            "The route or its eligibility changed. Refresh and review it before confirming.",
        )
    session.commit()
    session.refresh(number)
    return JSONResponse(
        content={
            "ok": True,
            "number": {
                "id": number.id,
                "number": number.number,
                "status": number.status,
                "agent_id": number.agent_id,
                "replaced": replacing,
            },
        },
        headers=_NO_STORE,
    )


@router.post("/wizard/diagnostic")
def start_wizard_diagnostic(
    payload: WizardDiagnosticRequest,
    principal: PrincipalDep,
    session: WorkspaceSessionDep,
) -> JSONResponse:
    _require_deployment_administrator(principal, session)
    from app.installation_diagnostics import start_attempt
    from app.installation_wizard import (
        https_configuration,
        routable_release,
        verified_twilio_number,
    )
    from app.licensing.admission import require_admission

    number = session.get(PhoneNumber, payload.number_id)
    agent = session.get(Agent, payload.agent_id)
    if number is None or agent is None:
        raise InstallationSetupApiError(
            404, "selection_not_found", "Select an available number and agent"
        )
    if (
        number.status != "active"
        or number.agent_id != agent.id
        or verified_twilio_number(session, number) is None
    ):
        raise InstallationSetupApiError(
            409,
            "number_not_ready",
            "Route an active, carrier-verified number to this agent first.",
        )
    release = routable_release(session, agent)
    if release is None:
        raise InstallationSetupApiError(
            409, "agent_not_ready", "Publish a call-ready release first."
        )
    settings = get_settings()
    if not https_configuration(settings)["configured"]:
        raise InstallationSetupApiError(
            409, "https_not_configured", "Configure public HTTPS before testing a call."
        )
    require_admission(session, action="start a setup diagnostic", settings=settings)
    try:
        start_attempt(
            session,
            workspace_id=principal.workspace.id,
            number_id=number.id,
            agent_id=agent.id,
            release_id=release.id,
        )
    except IntegrityError:
        raise InstallationSetupApiError(
            409, "diagnostic_changed", "Another diagnostic just started. Refresh the wizard."
        ) from None
    return JSONResponse(content={"ok": True}, headers=_NO_STORE)
