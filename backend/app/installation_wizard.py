"""Derived state for the guided installation wizard.

The wizard does not keep its own progress table. Every step is computed from
current server state - the installation administrator binding, the configured
public URLs, the license decision, the published release and its pinned
providers, the verified carrier number, and a carrier-observed inbound call - so
a refresh or a restart resumes exactly where the installation actually is.

Only one-time secrets (the setup code and the activation token) travel through
request bodies. Nothing here returns a provider key, activation token, signed
entitlement, or carrier credential.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from urllib.parse import urlsplit

import httpx
from sqlmodel import Session, select

from app.core.config import Settings, get_settings
from app.execution_config import execution_config
from app.installation_setup import get_installation_administrator
from app.licensing.admission import evaluate_admission
from app.licensing.verify import decision_allows_admission
from app.models import (
    Agent,
    Call,
    CarrierEvent,
    CarrierNumber,
    InstallationAdministrator,
    PhoneNumber,
    ProviderConnection,
    RuntimeSession,
)
from app.publication import AgentPublication, AgentRelease
from app.voice_readiness import preview_readiness

STEP_KEYS = ("owner", "https_license", "providers_release", "number_call")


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


def https_configuration(settings: Settings) -> dict:
    """Validate the configured public HTTPS settings (not reachability)."""

    origin = settings.frontend_url.strip().rstrip("/")
    parsed = urlsplit(origin)
    issues: list[str] = []
    if parsed.scheme != "https":
        issues.append("ONEONE_FRONTEND_URL must use https://.")
    if not parsed.netloc:
        issues.append("ONEONE_FRONTEND_URL must include a public host.")
    if not settings.secure_cookies:
        issues.append("Secure cookies are disabled; set ONEONE_COOKIE_SECURE=true.")
    origins = settings.cors_origin_list
    if any(urlsplit(item).scheme != "https" for item in origins):
        issues.append("Every ONEONE_CORS_ORIGINS entry must use https://.")
    if settings.allowed_hosts == ["*"]:
        issues.append("Set ONEONE_ALLOWED_HOSTS to the public hostname.")
    telephony_base = settings.telephony_canonical_base_url.strip().rstrip("/")
    if not telephony_base:
        issues.append(
            "ONEONE_TELEPHONY_PUBLIC_BASE_URL is not set; Twilio cannot reach the "
            "inbound webhook."
        )
    elif urlsplit(telephony_base).scheme != "https":
        issues.append("ONEONE_TELEPHONY_PUBLIC_BASE_URL must use https://.")

    return {
        "configured": not issues,
        "origin": origin or None,
        "secure_cookies": settings.secure_cookies,
        "cors_origins": origins,
        "allowed_hosts": settings.allowed_hosts,
        "telephony_base": telephony_base or None,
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
        url = (raw or "").strip().rstrip("/")
        if not url:
            results.append(
                {
                    "target": label,
                    "url": None,
                    "reachable": False,
                    "detail": "Not configured.",
                }
            )
            continue
        try:
            with httpx.Client(
                follow_redirects=False, trust_env=False, timeout=5.0
            ) as client:
                response = client.get(url)
            results.append(
                {
                    "target": label,
                    "url": url,
                    "reachable": True,
                    "status_code": response.status_code,
                    "detail": f"HTTP {response.status_code}",
                }
            )
        except Exception as exc:  # noqa: BLE001 - report the failure, never raise
            results.append(
                {
                    "target": label,
                    "url": url,
                    "reachable": False,
                    "detail": f"{type(exc).__name__}: {exc}"[:240],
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
    latest = session.exec(
        select(AgentRelease).order_by(AgentRelease.created_at.desc())
    ).first()
    if latest is not None:
        agent = session.get(Agent, latest.agent_id)
        if agent is not None:
            return agent
    return session.exec(select(Agent).order_by(Agent.created_at)).first()


def _published_release(session: Session, agent_id: str) -> AgentRelease | None:
    pointer = session.get(AgentPublication, agent_id)
    if pointer is None or not pointer.release_id:
        return None
    release = session.get(AgentRelease, pointer.release_id)
    if release is None or release.agent_id != agent_id:
        return None
    return release


def _connection_state(session: Session, snapshot: dict, kind: str) -> dict:
    pinned = (snapshot.get("providers") or {}).get(kind) or {}
    connection_id = pinned.get("id")
    record = session.get(ProviderConnection, connection_id) if connection_id else None
    return {
        "id": connection_id,
        "model": pinned.get("model"),
        "voice": pinned.get("voice"),
        "endpoint": pinned.get("endpoint"),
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
    release = _published_release(session, agent.id)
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

    with execution_config(release.snapshot):
        readiness = preview_readiness(session, agent.id)
    data["llm"] = _connection_state(session, release.snapshot, "llm")
    data["speech"] = _connection_state(session, release.snapshot, "speech")
    data["readiness"] = {
        "ready": readiness.ready,
        "code": readiness.code,
        "detail": readiness.detail,
        "local_fallback": readiness.local_fallback,
    }
    if readiness.ready:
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
            readiness.detail or "The published release cannot start a voice call.",
            data,
        ),
        data,
    )


def _number_state(session: Session) -> list[dict]:
    numbers = session.exec(
        select(PhoneNumber)
        .where(PhoneNumber.provider == "Twilio")
        .order_by(PhoneNumber.created_at)
    ).all()
    registrations = {
        row.phone_number_id: row
        for row in session.exec(select(CarrierNumber)).all()
    }
    payload = []
    for number in numbers:
        registration = registrations.get(number.id)
        payload.append(
            {
                "id": number.id,
                "number": number.number,
                "label": number.label,
                "status": number.status,
                "agent_id": number.agent_id,
                "verified": bool(registration and registration.status == "verified"),
                "carrier_status": registration.status if registration else None,
            }
        )
    return payload


def _observed_call(
    session: Session,
    *,
    number_id: str,
    agent_id: str,
    release: AgentRelease,
) -> tuple[Call, RuntimeSession] | None:
    """Find a carrier-observed inbound call for this number, agent and release.

    A row created through the public call-history API cannot satisfy this: it
    cannot set ``carrier_account_sid``/``last_carrier_event_at`` and has no
    runtime session bound to the published release.
    """

    calls = session.exec(
        select(Call)
        .where(
            Call.phone_number_id == number_id,
            Call.agent_id == agent_id,
            Call.direction == "inbound",
            Call.provider_call_id != "",
            Call.carrier_account_sid != "",
            Call.runtime_session_id.is_not(None),
            Call.started_at >= release.created_at,
        )
        .order_by(Call.started_at.desc())
    ).all()
    for call in calls:
        if not call.runtime_session_id:
            continue
        runtime = session.get(RuntimeSession, call.runtime_session_id)
        if (
            runtime is None
            or runtime.preview
            or runtime.agent_id != agent_id
            or runtime.release_id != release.id
        ):
            continue
        event = session.exec(
            select(CarrierEvent).where(
                CarrierEvent.call_id == call.id,
                CarrierEvent.event_type == "inbound",
            )
        ).first()
        if event is None:
            continue
        return call, runtime
    return None


def _number_call_step(
    session: Session,
    *,
    agent: Agent | None,
    release: AgentRelease | None,
    number_id: str | None,
) -> tuple[WizardStep, dict]:
    numbers = _number_state(session)
    data: dict = {"numbers": numbers, "selected_number_id": None, "observed": None}
    if not numbers:
        return (
            WizardStep(
                "number_call",
                "Route a verified number and place a test call",
                "blocked",
                "Add and verify a Twilio number in Phone numbers first.",
                data,
            ),
            data,
        )
    selected = next((row for row in numbers if row["id"] == number_id), numbers[0])
    data["selected_number_id"] = selected["id"]
    if agent is None or release is None:
        return (
            WizardStep(
                "number_call",
                "Route a verified number and place a test call",
                "blocked",
                "Publish an agent before routing the number.",
                data,
            ),
            data,
        )
    if not selected["verified"]:
        return (
            WizardStep(
                "number_call",
                "Route a verified number and place a test call",
                "blocked",
                "Verify this number with the carrier connection in Phone numbers first.",
                data,
            ),
            data,
        )
    if selected["agent_id"] != agent.id:
        return (
            WizardStep(
                "number_call",
                "Route a verified number and place a test call",
                "action",
                f"Route {selected['number']} to {agent.name}.",
                data,
            ),
            data,
        )

    observed = _observed_call(
        session, number_id=selected["id"], agent_id=agent.id, release=release
    )
    if observed is None:
        return (
            WizardStep(
                "number_call",
                "Route a verified number and place a test call",
                "action",
                f"Call {selected['number']} from your phone. The wizard will show the "
                "observed call once it arrives.",
                data,
            ),
            data,
        )

    call, runtime = observed
    succeeded = call.status == "completed" and call.duration_sec > 0
    data["observed"] = {
        "call_id": call.id,
        "from_number": call.from_number,
        "to_number": call.to_number,
        "started_at": _iso(call.started_at),
        "duration_sec": call.duration_sec,
        "status": call.status,
        "outcome": call.outcome,
        "runtime_session_id": call.runtime_session_id,
        "release_id": runtime.release_id,
        "succeeded": succeeded,
    }
    if succeeded:
        return (
            WizardStep(
                "number_call",
                "Route a verified number and place a test call",
                "complete",
                f"Observed an inbound call from {call.from_number or 'the caller'} to "
                f"{call.to_number or selected['number']} answered by {agent.name}.",
                data,
            ),
            data,
        )
    return (
        WizardStep(
            "number_call",
            "Route a verified number and place a test call",
            "blocked",
            f"The call reached the installation but did not complete "
            f"({call.status}: {call.outcome}).",
            data,
        ),
        data,
    )


def wizard_status(
    session: Session,
    *,
    user_id: str,
    agent_id: str | None = None,
    number_id: str | None = None,
    settings: Settings | None = None,
) -> dict:
    """Compute the whole wizard from current server state."""

    settings = settings or get_settings()
    administrator: InstallationAdministrator | None = get_installation_administrator(
        session
    )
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
        "complete"
        if https_license_complete
        else ("action" if admin_ok else "blocked"),
        "Public HTTPS is configured and the pass admits new calls."
        if https_license_complete
        else (
            "Fix the public URL configuration and activate a pass that admits new calls."
            if admin_ok
            else "Claim the installation before configuring the public deployment."
        ),
        {"https": https, "license": license_state},
    )

    agent = _select_agent(session, agent_id)
    release = _published_release(session, agent.id) if agent is not None else None
    providers_step, providers_data = _providers_release_step(session, agent)
    number_step, number_data = _number_call_step(
        session,
        agent=agent,
        release=release,
        number_id=number_id,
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
                if (release_row := _published_release(session, row.id)) is not None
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
        "number_call": number_data,
        "agents": agents,
        "selected_agent_id": agent.id if agent is not None else None,
    }


__all__ = [
    "STEP_KEYS",
    "https_configuration",
    "probe_public_urls",
    "wizard_status",
]