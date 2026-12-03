"""Derived state for the guided installation wizard.

Current server state determines each step, including the installation owner,
public URLs, license, published release, carrier number, and inbound diagnostic.

Only one-time secrets (the setup code and the activation token) travel through
request bodies. Nothing here returns a provider key, activation token, signed
entitlement, or carrier credential.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from re import fullmatch
from urllib.parse import urlsplit

import httpx
from sqlalchemy import func
from sqlalchemy.sql import ColumnElement
from sqlmodel import Session, select

from app.carrier_media import MediaAuthorizationError, public_media_stream_url
from app.compliance import normalize_phone
from app.core.config import Settings, get_settings
from app.execution_config import execution_config
from app.installation_setup import get_installation_administrator
from app.licensing.admission import evaluate_admission
from app.licensing.installation import as_utc
from app.licensing.verify import decision_allows_admission
from app.models import (
    Agent,
    Call,
    CarrierConnection,
    CarrierNumber,
    InstallationAdministrator,
    InstallationDiagnosticAttempt,
    PhoneNumber,
    ProviderConnection,
    utcnow,
)
from app.publication import AgentPublication, AgentRelease
from app.voice_readiness import VoiceReadiness, preview_readiness

STEP_KEYS = ("owner", "https_license", "providers_release", "number_call")
_HOST_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_HOST_PATTERN = rf"(?:{_HOST_LABEL}\.)*{_HOST_LABEL}\.?"


@dataclass(frozen=True)
class WizardStep:
    key: str
    title: str
    state: str  # "complete" | "action" | "blocked"
    detail: str
    data: dict = field(default_factory=dict)


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _public_origin(raw: str, *, allow_path: bool = False) -> tuple[str, str] | None:
    raw = raw.strip()
    if any(character.isspace() or character in "?#\\" for character in raw):
        return None
    try:
        parsed = urlsplit(raw)
        port = parsed.port
    except ValueError:
        return None
    host = parsed.hostname
    if (
        parsed.scheme != "https"
        or not host
        or not fullmatch(_HOST_PATTERN, host)
        or parsed.username is not None
        or (not allow_path and parsed.path not in ("", "/"))
        or parsed.netloc.endswith(":")
        or port == 0
    ):
        return None
    authority = host if port in (None, 443) else f"{host}:{port}"
    return f"https://{authority}", host


def _host_is_allowed(host: str, allowed_hosts: list[str]) -> bool:
    return any(
        pattern == host or (pattern.startswith("*.") and host.endswith(pattern[1:]))
        for pattern in allowed_hosts
    )


def _media_origin(settings: Settings) -> tuple[str, str] | None:
    try:
        url = public_media_stream_url(settings)
    except MediaAuthorizationError:
        return None
    if not url.startswith("wss://"):
        return None
    return _public_origin("https://" + url.removeprefix("wss://"), allow_path=True)


def https_configuration(settings: Settings) -> dict:
    """Validate the configured public HTTPS settings (not reachability)."""

    frontend = _public_origin(settings.frontend_url)
    telephony = _public_origin(settings.telephony_canonical_base_url)
    issues: list[str] = []
    if frontend is None:
        issues.append("ONEONE_FRONTEND_URL must be an HTTPS origin with a hostname.")
    if not settings.secure_cookies:
        issues.append("Secure cookies are disabled; set ONEONE_COOKIE_SECURE=true.")
    origins = settings.cors_origin_list
    if any(_public_origin(item) is None for item in origins):
        issues.append("Every ONEONE_CORS_ORIGINS entry must be an HTTPS origin.")
    if frontend is not None and frontend[0] not in origins:
        issues.append("ONEONE_CORS_ORIGINS must include the frontend's browser origin.")
    allowed_hosts = [
        host for host in settings.allowed_hosts if fullmatch(_HOST_PATTERN, host.removeprefix("*."))
    ]
    if len(allowed_hosts) != len(settings.allowed_hosts) or not allowed_hosts:
        issues.append("Set ONEONE_ALLOWED_HOSTS to explicit hostnames or subdomain patterns.")
    for label, target in (("frontend", frontend), ("Twilio callback", telephony)):
        if target and not _host_is_allowed(target[1], allowed_hosts):
            issues.append(f"ONEONE_ALLOWED_HOSTS must allow the {label} hostname.")
    if telephony is None:
        issues.append("ONEONE_TELEPHONY_PUBLIC_BASE_URL must be an HTTPS origin with a hostname.")
    if telephony is not None or settings.telephony_media_url.strip():
        media = _media_origin(settings)
        if media is None:
            setting = (
                "ONEONE_TELEPHONY_MEDIA_URL"
                if settings.telephony_media_url.strip()
                else "ONEONE_TELEPHONY_PUBLIC_BASE_URL"
            )
            issues.append(
                f"{setting} must produce a secure Twilio media URL (wss://) "
                "without credentials, a query, or a fragment."
            )
        elif (telephony is None or media[1] != telephony[1]) and not _host_is_allowed(
            media[1], allowed_hosts
        ):
            issues.append("ONEONE_ALLOWED_HOSTS must allow the Twilio media hostname.")

    return {
        "configured": not issues,
        "origin": frontend[0] if frontend else None,
        "secure_cookies": settings.secure_cookies,
        "cors_origins": [item for item in origins if _public_origin(item) is not None],
        "allowed_hosts": allowed_hosts,
        "telephony_base": telephony[0] if telephony else None,
        "issues": issues,
        "reachability": "unverified",
    }


def probe_public_urls(settings: Settings) -> dict:
    """Check whether the configured public URLs answer from this host.

    Reachability from the server is not the same as reachability from the
    operator's browser or from Twilio, so the wizard reports both separately.
    """

    targets = (
        ("frontend", settings.frontend_url),
        ("telephony", settings.telephony_canonical_base_url),
    )
    results: list[dict] = []
    for label, raw in targets:
        target = _public_origin(raw)
        if target is None:
            results.append(
                {
                    "target": label,
                    "url": None,
                    "reachable": False,
                    "detail": "Configure a valid HTTPS origin before checking reachability.",
                }
            )
            continue
        url = target[0]
        try:
            with httpx.Client(follow_redirects=False, trust_env=False, timeout=5.0) as client:
                response = client.head(url)
            results.append(
                {
                    "target": label,
                    "url": url,
                    "reachable": True,
                    "status_code": response.status_code,
                    "detail": f"HTTP {response.status_code}",
                }
            )
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            results.append(
                {
                    "target": label,
                    "url": url,
                    "reachable": False,
                    "detail": f"HTTPS request failed ({type(exc).__name__}).",
                }
            )
    return {"checked_at": _iso(datetime.now(UTC)), "results": results}


def _license_state(session: Session, settings: Settings) -> dict:
    decision = evaluate_admission(session, settings)
    return {
        "admitted": decision_allows_admission(decision),
        "status": decision.status,
        "reason": decision.reason,
        "message": decision.message,
        "mode": decision.mode,
        "release_eligible": decision.release_eligible,
        "expires_at": _iso(decision.expires_at),
    }


def _select_agent(session: Session, requested: str | None) -> Agent | None:
    if requested:
        agent = session.get(Agent, requested)
        if agent is not None:
            return agent
    latest = session.exec(select(AgentRelease).order_by(AgentRelease.created_at.desc())).first()
    if latest is not None:
        agent = session.get(Agent, latest.agent_id)
        if agent is not None:
            return agent
    return session.exec(select(Agent).order_by(Agent.created_at)).first()


def published_release(session: Session, agent_id: str) -> AgentRelease | None:
    pointer = session.get(AgentPublication, agent_id)
    if pointer is None or not pointer.release_id:
        return None
    release = session.get(AgentRelease, pointer.release_id)
    if release is None or release.agent_id != agent_id:
        return None
    return release


def _release_readiness(session: Session, release: AgentRelease) -> VoiceReadiness:
    with execution_config(release.snapshot):
        readiness = preview_readiness(session, release.agent_id)
    if not readiness.ready:
        return readiness
    for kind, label, connection_id in (
        ("llm", "LLM", readiness.llm_connection_id),
        ("speech", "speech", readiness.speech_connection_id),
    ):
        if not connection_id:
            continue
        connection = session.get(ProviderConnection, connection_id)
        if connection is None or connection.status != "connected":
            return replace(
                readiness,
                ready=False,
                code=f"{kind}_test_required",
                detail=(
                    f"Run a successful test for the published {label} connection "
                    "in Settings > AI connections."
                ),
            )
    return readiness


def _phone_ready(agent: Agent, readiness: VoiceReadiness) -> bool:
    # The Twilio media transport requires streaming speech, even in local development.
    return bool(agent.status != "paused" and readiness.ready and readiness.speech_connection_id)


def routable_release(session: Session, agent: Agent) -> AgentRelease | None:
    release = published_release(session, agent.id)
    return (
        release if release and _phone_ready(agent, _release_readiness(session, release)) else None
    )


def route_readiness_guards(
    release: AgentRelease, registration: CarrierNumber
) -> list[ColumnElement[bool]]:
    # PostgreSQL holds shared locks on these rows until the route commits.
    # Fail on a conflicting writer so multi-row changes cannot deadlock the route.
    # SQLite evaluates the same predicates inside its serialized write statement.
    guards: list[ColumnElement[bool]] = [
        select(Agent.id)
        .where(
            Agent.workspace_id == release.workspace_id,
            Agent.id == release.agent_id,
            Agent.status != "paused",
        )
        .with_for_update(read=True, nowait=True)
        .exists(),
        select(AgentPublication.agent_id)
        .where(
            AgentPublication.workspace_id == release.workspace_id,
            AgentPublication.agent_id == release.agent_id,
            AgentPublication.release_id == release.id,
        )
        .with_for_update(read=True, nowait=True)
        .exists(),
        select(CarrierConnection.id)
        .where(
            CarrierConnection.workspace_id == release.workspace_id,
            CarrierConnection.id == registration.carrier_connection_id,
            CarrierConnection.provider == "Twilio",
            CarrierConnection.status == "connected",
            CarrierConnection.credentials_encrypted != "",
            func.lower(CarrierConnection.account_ref) == registration.account_sid.lower(),
        )
        .with_for_update(read=True, nowait=True)
        .exists(),
        select(CarrierNumber.id)
        .where(
            CarrierNumber.workspace_id == release.workspace_id,
            CarrierNumber.id == registration.id,
            CarrierNumber.phone_number_id == registration.phone_number_id,
            CarrierNumber.carrier_connection_id == registration.carrier_connection_id,
            CarrierNumber.provider == "Twilio",
            CarrierNumber.account_sid == registration.account_sid,
            CarrierNumber.normalized_number == registration.normalized_number,
            CarrierNumber.status == "verified",
            # Verification and revocation both update this, including voice capability edits.
            CarrierNumber.updated_at == registration.updated_at,
        )
        .with_for_update(read=True, nowait=True)
        .exists(),
    ]
    providers = release.snapshot.get("providers", {})
    for kind in ("llm", "speech"):
        if pinned := providers.get(kind):
            guards.append(
                select(ProviderConnection.id)
                .where(
                    ProviderConnection.workspace_id == release.workspace_id,
                    ProviderConnection.id == pinned["id"],
                    ProviderConnection.kind == kind,
                    ProviderConnection.status == "connected",
                    ProviderConnection.credentials_encrypted != "",
                )
                .with_for_update(read=True, nowait=True)
                .exists()
            )
    return guards


def verified_twilio_number(session: Session, number: PhoneNumber) -> CarrierNumber | None:
    if number.provider != "Twilio":
        return None
    registration = session.exec(
        select(CarrierNumber).where(
            CarrierNumber.phone_number_id == number.id,
            CarrierNumber.provider == "Twilio",
            CarrierNumber.status == "verified",
            CarrierNumber.normalized_number == normalize_phone(number.number),
        )
    ).first()
    if registration is None or registration.capabilities.get("voice") is False:
        return None
    connection = session.get(CarrierConnection, registration.carrier_connection_id)
    if (
        connection is None
        or connection.provider != "Twilio"
        or connection.status != "connected"
        or not connection.credentials_encrypted
        or connection.account_ref.casefold() != registration.account_sid.casefold()
    ):
        return None
    return registration


def _connection_state(session: Session, snapshot: dict, kind: str) -> dict:
    pinned = (snapshot.get("providers") or {}).get(kind) or {}
    connection_id = pinned.get("id")
    record = session.get(ProviderConnection, connection_id) if connection_id else None
    return {
        "id": connection_id,
        "model": pinned.get("model"),
        "voice": pinned.get("voice"),
        "status": record.status if record is not None else ("missing" if connection_id else None),
        "has_credentials": bool(record and record.credentials_encrypted),
    }


def _providers_release_step(session: Session, agent: Agent | None) -> tuple[WizardStep, dict]:
    if agent is None:
        return (
            WizardStep(
                "providers_release",
                "Connect providers and publish a release",
                "blocked",
                "Create or select an agent first.",
            ),
            {},
        )
    release = published_release(session, agent.id)
    data: dict = {
        "agent_id": agent.id,
        "agent_name": agent.name,
        "published_release_id": release.id if release else None,
        "published_release_label": release.label if release else None,
        "published_at": _iso(release.created_at) if release else None,
        "llm": None,
        "speech": None,
        "readiness": None,
    }
    if release is None:
        return (
            WizardStep(
                "providers_release",
                "Connect providers and publish a release",
                "action",
                "This agent has no published release. Bind providers in Settings > AI "
                "connections, then publish the agent so live calls use that release.",
                data,
            ),
            data,
        )

    readiness = _release_readiness(session, release)
    phone_ready = _phone_ready(agent, readiness)
    data["llm"] = _connection_state(session, release.snapshot, "llm")
    data["speech"] = _connection_state(session, release.snapshot, "speech")
    detail = readiness.detail
    if agent.status == "paused":
        detail = "Resume this agent before routing live calls to it."
    elif readiness.ready and not readiness.speech_connection_id:
        detail = "Bind a streaming speech connection to the agent and republish it."
    data["readiness"] = {
        "ready": phone_ready,
        "code": readiness.code,
        "detail": detail,
        "local_fallback": readiness.local_fallback,
    }
    if phone_ready:
        return (
            WizardStep(
                "providers_release",
                "Connect providers and publish a release",
                "complete",
                "The published release has a working LLM and speech connection.",
                data,
            ),
            data,
        )
    return (
        WizardStep(
            "providers_release",
            "Connect providers and publish a release",
            "blocked",
            detail or "The published release cannot start a voice call.",
            data,
        ),
        data,
    )


def _number_state(session: Session) -> list[dict]:
    numbers = session.exec(
        select(PhoneNumber).where(PhoneNumber.provider == "Twilio").order_by(PhoneNumber.created_at)
    ).all()
    registrations = {row.phone_number_id: row for row in session.exec(select(CarrierNumber)).all()}
    payload = []
    for number in numbers:
        registration = registrations.get(number.id)
        verified = verified_twilio_number(session, number) is not None
        payload.append(
            {
                "id": number.id,
                "number": number.number,
                "label": number.label,
                "status": number.status,
                "agent_id": number.agent_id,
                "verified": verified,
                "carrier_status": registration.status if registration else None,
            }
        )
    return payload


def _number_call_step(
    session: Session,
    *,
    agent: Agent | None,
    release: AgentRelease | None,
    number_id: str | None,
    attempt: InstallationDiagnosticAttempt | None,
    providers_ready: bool,
) -> WizardStep:
    title = "Route a verified number and place a test call"
    numbers = _number_state(session)
    data: dict = {"numbers": numbers, "selected_number_id": None, "observed": None, "attempt": None}
    if not numbers:
        return WizardStep(
            "number_call",
            title,
            "blocked",
            "Add and verify a Twilio number in Phone numbers first.",
            data,
        )
    preferred = next(
        (row for row in numbers if agent and row["agent_id"] == agent.id and row["verified"]),
        next((row for row in numbers if row["verified"]), numbers[0]),
    )
    selected = next((row for row in numbers if row["id"] == number_id), preferred)
    data["selected_number_id"] = selected["id"]
    if agent is None or release is None or not providers_ready:
        return WizardStep(
            "number_call",
            title,
            "blocked",
            "Select an agent with a call-ready release.",
            data,
        )
    if not selected["verified"]:
        return WizardStep(
            "number_call",
            title,
            "blocked",
            "Verify this number in Phone numbers first.",
            data,
        )
    if selected["status"] not in {"active", "provisioning"}:
        return WizardStep(
            "number_call",
            title,
            "blocked",
            "Activate this number in Phone numbers first.",
            data,
        )
    if selected["agent_id"] != agent.id or selected["status"] != "active":
        return WizardStep(
            "number_call",
            title,
            "action",
            f"Route {selected['number']} to {agent.name}.",
            data,
        )
    if (
        attempt is None
        or attempt.number_id != selected["id"]
        or attempt.agent_id != agent.id
        or attempt.release_id != release.id
    ):
        return WizardStep(
            "number_call",
            title,
            "action",
            "Start a diagnostic to verify inbound voice.",
            data,
        )

    data["attempt"] = {"id": attempt.id, "expires_at": _iso(attempt.expires_at)}
    if attempt.call_id is None:
        if utcnow() > as_utc(attempt.expires_at):
            return WizardStep(
                "number_call",
                title,
                "action",
                "This diagnostic expired. Start a new one.",
                data,
            )
        data["attempt"]["keypad_code"] = f"#{attempt.challenge}#"
        return WizardStep(
            "number_call",
            title,
            "action",
            "Call the number, enter the keypad code, speak to the agent, and hang up.",
            data,
        )

    call = session.get(Call, attempt.call_id)
    if call is None:
        return WizardStep(
            "number_call",
            title,
            "action",
            "The diagnostic call is no longer available. Start a new diagnostic.",
            data,
        )
    succeeded = attempt.result == "passed" and call.status == "completed"
    data["observed"] = {
        "call_id": call.id,
        "from_number": call.from_number,
        "to_number": call.to_number,
        "started_at": _iso(call.started_at),
        "duration_sec": call.duration_sec,
        "status": call.status,
        "outcome": call.outcome if succeeded else "Two-way agent audio could not be verified.",
        "runtime_session_id": call.runtime_session_id,
        "release_id": attempt.release_id,
        "succeeded": succeeded,
    }
    return WizardStep(
        "number_call",
        title,
        "complete" if succeeded else "blocked",
        "The diagnostic verified an inbound agent conversation."
        if succeeded
        else "The keypad code matched, but the voice conversation could not be verified.",
        data,
    )


def wizard_status(
    session: Session,
    *,
    user_id: str,
    workspace_id: str,
    agent_id: str | None = None,
    number_id: str | None = None,
    settings: Settings | None = None,
) -> dict:
    """Compute the whole wizard from current server state."""

    settings = settings or get_settings()
    administrator: InstallationAdministrator | None = get_installation_administrator(session)
    admin_ok = administrator is not None and administrator.user_id == user_id

    https = https_configuration(settings)
    license_state = _license_state(session, settings)
    https_license_complete = bool(https["configured"] and license_state["admitted"])

    owner_step = WizardStep(
        "owner",
        "Claim the installation",
        "complete" if admin_ok else "blocked",
        "This account is the installation administrator."
        if admin_ok
        else "Claim a host-issued setup code with the intended account.",
    )
    https_step = WizardStep(
        "https_license",
        "Verify HTTPS and activate a pass",
        "complete" if https_license_complete else ("action" if admin_ok else "blocked"),
        "Public HTTPS is configured and the pass admits new calls."
        if https_license_complete
        else (
            "Fix the public URL configuration and activate a pass that admits new calls."
            if admin_ok
            else "Claim the installation before configuring the public deployment."
        ),
        {"https": https, "license": license_state},
    )

    attempt = session.get(InstallationDiagnosticAttempt, workspace_id)
    agent = _select_agent(session, agent_id or (attempt.agent_id if attempt else None))
    release = published_release(session, agent.id) if agent is not None else None
    providers_step, providers_data = _providers_release_step(session, agent)
    number_step = _number_call_step(
        session,
        agent=agent,
        release=release,
        number_id=number_id
        or (attempt.number_id if attempt and agent and agent.id == attempt.agent_id else None),
        attempt=attempt,
        providers_ready=providers_step.state == "complete",
    )

    steps = [owner_step, https_step, providers_step, number_step]
    next_step = next((step.key for step in steps if step.state != "complete"), None)

    agents = [
        {
            "id": row.id,
            "name": row.name,
            "status": row.status,
            "published_release_id": (
                release_row.id
                if (release_row := published_release(session, row.id)) is not None
                else None
            ),
        }
        for row in session.exec(select(Agent).order_by(Agent.created_at)).all()
    ]

    return {
        "administrator_configured": administrator is not None,
        "administrator_is_current_user": admin_ok,
        "completed": next_step is None,
        "next_step": next_step,
        "steps": [
            {
                "key": step.key,
                "title": step.title,
                "state": step.state,
                "detail": step.detail,
                "data": step.data,
            }
            for step in steps
        ],
        "https": https,
        "license": license_state,
        "providers_release": providers_data,
        "number_call": number_step.data,
        "agents": agents,
        "selected_agent_id": agent.id if agent is not None else None,
    }


__all__ = [
    "STEP_KEYS",
    "https_configuration",
    "probe_public_urls",
    "wizard_status",
]
