import base64
import logging
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any
from urllib.parse import urlencode
from uuid import uuid4
from xml.sax.saxutils import escape

from fastapi import APIRouter, HTTPException, Path, Query, Request, Response, WebSocket, status
from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select
from starlette.concurrency import run_in_threadpool

from app.api.deps import PaginationDep, WorkspaceSessionDep
from app.call_control import (
    _validate_callback_call,
    apply_dial_accepted,
    create_inbound_call,
    mark_call_ambiguous,
    mark_call_failed,
    record_status_callback,
    resolve_carrier_account,
    resolve_verified_inbound_number,
)
from app.carrier import (
    CarrierAmbiguousError,
    CarrierAuthenticationError,
    CarrierRequestError,
    CarrierUnavailableError,
    CarrierVerificationError,
    place_outbound_call,
    twilio_callback_url,
    validate_twilio_signature,
)
from app.core.config import get_settings
from app.licensing.admission import LicenseAdmissionError
from app.models import (
    Agent,
    Call,
    CarrierConnection,
    CarrierNumber,
    Conversation,
    PhoneNumber,
    RuntimeSession,
    utcnow,
)
from app.schemas import (
    CallCreate,
    CallDirection,
    CallList,
    CallRead,
    CallStatus,
    CallTransferRequest,
    PhoneNumberAssignRequest,
    PhoneNumberCreate,
    PhoneNumberList,
    PhoneNumberRead,
    PhoneNumberStatus,
    PhoneNumberUpdate,
    PhoneProvider,
    TelephonyCarrier,
    TelephonyCarrierList,
    TelephonyStats,
    TestCallRequest,
    TwilioVoiceStartupRead,
)
from app.telephony_media import run_twilio_media_stream
from app.twilio_transfer import read_transfer_state

router = APIRouter(tags=["telephony"], prefix="/telephony")
logger = logging.getLogger("oneone.telephony")

PROVIDERS: tuple[PhoneProvider, ...] = ("Twilio", "Telnyx", "SIP trunk")
DEFAULT_MONTHLY_COST: dict[PhoneProvider, float] = {
    "Twilio": 1.15,
    "Telnyx": 1.00,
    "SIP trunk": 0.0,
}
SENSITIVE_CONFIG_MARKERS = (
    "secret",
    "token",
    "password",
    "api_key",
    "apikey",
    "auth",
)


def get_number_or_404(session: Session, number_id: str) -> PhoneNumber:
    number = session.get(PhoneNumber, number_id)
    if number is None:
        raise HTTPException(status_code=404, detail=f"Phone number '{number_id}' not found")
    return number


def get_call_or_404(session: Session, call_id: str) -> Call:
    call = session.get(Call, call_id)
    if call is None:
        raise HTTPException(status_code=404, detail=f"Call '{call_id}' not found")
    return call


def agent_lookup(session: Session) -> dict[str, Agent]:
    return {agent.id: agent for agent in session.exec(select(Agent)).all()}


def validate_agent(session: Session, agent_id: str | None) -> None:
    if agent_id is not None and session.get(Agent, agent_id) is None:
        raise HTTPException(status_code=422, detail=f"Unknown agent id: {agent_id}")


def validate_provider_config(provider: str, sip_uri: str) -> None:
    if provider == "SIP trunk" and not sip_uri.strip():
        raise HTTPException(
            status_code=422,
            detail="SIP trunk numbers require a sip_uri",
        )


def sip_trunk_configured(number: PhoneNumber) -> bool:
    """A SIP trunk is only live when its URI and digest credentials exist."""
    return bool(
        number.provider == "SIP trunk"
        and number.sip_uri.strip()
        and number.sip_username.strip()
        and number.sip_secret.strip()
    )


def redact_config(value: Any) -> Any:
    if isinstance(value, dict):
        redacted: dict[str, Any] = {}
        for key, item in value.items():
            lowered = key.lower()
            if any(marker in lowered for marker in SENSITIVE_CONFIG_MARKERS) and item:
                redacted[key] = "••••"
            else:
                redacted[key] = redact_config(item)
        return redacted
    if isinstance(value, list):
        return [redact_config(item) for item in value]
    return value


def number_payload(number: PhoneNumber, agents: dict[str, Agent]) -> dict[str, Any]:
    agent = agents.get(number.agent_id) if number.agent_id else None
    return {
        "id": number.id,
        "number": number.number,
        "label": number.label,
        "provider": number.provider,
        "region": number.region,
        "agent_id": number.agent_id,
        "agent_name": agent.name if agent else None,
        "status": number.status,
        "inbound": number.inbound,
        "monthly_cost": number.monthly_cost,
        "sip_uri": number.sip_uri,
        "sip_username": number.sip_username,
        "has_sip_secret": bool(number.sip_secret),
        "recording_enabled": number.recording_enabled,
        "consent_message": number.consent_message,
        "carrier_config": redact_config(number.carrier_config),
        "created_at": number.created_at,
        "updated_at": number.updated_at,
    }


def _twilio_voice_startup(call: Call, number: PhoneNumber | None) -> TwilioVoiceStartupRead | None:
    if number is None or number.provider != "Twilio":
        return None
    return TwilioVoiceStartupRead(
        state=(
            "agent_ready" if call.voice_agent_ready_at is not None
            else "answered" if call.carrier_answered_at is not None
            else "not_answered" if call.carrier_unanswered_at is not None
            else "unobserved"
        ),
        carrier_answered_at=call.carrier_answered_at,
        carrier_unanswered_at=call.carrier_unanswered_at,
        voice_agent_ready_at=call.voice_agent_ready_at,
    )


def call_payload(
    call: Call,
    numbers: dict[str, PhoneNumber],
    agents: dict[str, Agent],
) -> dict[str, Any]:
    number = numbers.get(call.phone_number_id)
    agent = agents.get(call.agent_id) if call.agent_id else None
    return {
        "id": call.id,
        "phone_number_id": call.phone_number_id,
        "phone_number": number.number if number else call.from_number,
        "agent_id": call.agent_id,
        "agent_name": agent.name if agent else None,
        "direction": call.direction,
        "from_number": call.from_number,
        "to_number": call.to_number,
        "status": call.status,
        "outcome": call.outcome,
        "sentiment": call.sentiment,
        "duration_sec": call.duration_sec,
        "cost": call.cost,
        "summary": call.summary,
        "recording_url": call.recording_url,
        "conversation_id": call.conversation_id,
        "provider_call_id": call.provider_call_id,
        "carrier_request_state": call.carrier_request_state,
        "voice_startup": _twilio_voice_startup(call, number),
        "transfer": read_transfer_state(call),
        "started_at": call.started_at,
        "ended_at": call.ended_at,
        "created_at": call.created_at,
    }


def number_read(session: Session, number: PhoneNumber) -> PhoneNumberRead:
    return PhoneNumberRead(**number_payload(number, agent_lookup(session)))


@router.get("/numbers", response_model=PhoneNumberList)
def list_numbers(
    session: WorkspaceSessionDep,
    pagination: PaginationDep,
    provider: Annotated[PhoneProvider | None, Query()] = None,
    number_status: Annotated[PhoneNumberStatus | None, Query(alias="status")] = None,
    agent_id: Annotated[str | None, Query(max_length=64)] = None,
    q: Annotated[str | None, Query(max_length=120)] = None,
) -> PhoneNumberList:
    limit, offset = pagination

    filters = []
    if provider is not None:
        filters.append(PhoneNumber.provider == provider)
    if number_status is not None:
        filters.append(PhoneNumber.status == number_status)
    if agent_id == "unassigned":
        filters.append(PhoneNumber.agent_id.is_(None))
    elif agent_id is not None:
        filters.append(PhoneNumber.agent_id == agent_id)
    if q and q.strip():
        term = f"%{q.strip().lower()}%"
        filters.append(
            or_(
                func.lower(PhoneNumber.number).like(term),
                func.lower(PhoneNumber.label).like(term),
                func.lower(PhoneNumber.region).like(term),
            )
        )

    total = session.exec(select(func.count()).select_from(PhoneNumber).where(*filters)).one()
    numbers = session.exec(
        select(PhoneNumber)
        .where(*filters)
        .order_by(PhoneNumber.created_at, PhoneNumber.id)
        .offset(offset)
        .limit(limit)
    ).all()
    agents = agent_lookup(session)
    return PhoneNumberList(
        items=[PhoneNumberRead(**number_payload(number, agents)) for number in numbers],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post("/numbers", response_model=PhoneNumberRead, status_code=status.HTTP_201_CREATED)
def create_number(payload: PhoneNumberCreate, session: WorkspaceSessionDep) -> PhoneNumberRead:
    validate_agent(session, payload.agent_id)
    validate_provider_config(payload.provider, payload.sip_uri)

    number_value = payload.number.strip()
    existing = session.exec(
        select(PhoneNumber).where(func.lower(PhoneNumber.number) == number_value.lower())
    ).first()
    if existing is not None:
        raise HTTPException(
            status_code=409,
            detail=f"Phone number '{number_value}' already exists",
        )

    number_id = payload.id or f"pn_{uuid4().hex}"
    if session.get(PhoneNumber, number_id) is not None:
        raise HTTPException(status_code=409, detail=f"Phone number '{number_id}' already exists")

    monthly = (
        payload.monthly_cost
        if payload.monthly_cost is not None
        else DEFAULT_MONTHLY_COST[payload.provider]
    )
    number = PhoneNumber(
        id=number_id,
        number=number_value,
        label=payload.label.strip(),
        provider=payload.provider,
        region=payload.region.strip(),
        agent_id=payload.agent_id,
        status=payload.status,
        monthly_cost=monthly,
        sip_uri=payload.sip_uri.strip(),
        sip_username=payload.sip_username.strip(),
        sip_secret=payload.sip_secret,
        recording_enabled=payload.recording_enabled,
        consent_message=payload.consent_message,
        carrier_config=payload.carrier_config,
    )
    session.add(number)
    session.commit()
    session.refresh(number)
    return number_read(session, number)


@router.get("/numbers/{number_id}", response_model=PhoneNumberRead)
def get_number(number_id: str, session: WorkspaceSessionDep) -> PhoneNumberRead:
    return number_read(session, get_number_or_404(session, number_id))


@router.patch("/numbers/{number_id}", response_model=PhoneNumberRead)
def update_number(
    number_id: str, payload: PhoneNumberUpdate, session: WorkspaceSessionDep
) -> PhoneNumberRead:
    number = get_number_or_404(session, number_id)
    data = payload.model_dump(exclude_unset=True)

    if "agent_id" in data:
        validate_agent(session, data["agent_id"])

    provider = data.get("provider", number.provider)
    sip_uri = data.get("sip_uri", number.sip_uri)
    validate_provider_config(provider, sip_uri)

    for field, value in data.items():
        setattr(number, field, value.strip() if isinstance(value, str) else value)

    number.updated_at = utcnow()
    session.add(number)
    session.commit()
    session.refresh(number)
    return number_read(session, number)


@router.put("/numbers/{number_id}/agent", response_model=PhoneNumberRead)
def assign_number(
    number_id: str, payload: PhoneNumberAssignRequest, session: WorkspaceSessionDep
) -> PhoneNumberRead:
    number = get_number_or_404(session, number_id)
    validate_agent(session, payload.agent_id)
    number.agent_id = payload.agent_id
    number.updated_at = utcnow()
    session.add(number)
    session.commit()
    session.refresh(number)
    return number_read(session, number)


@router.delete("/numbers/{number_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_number(number_id: str, session: WorkspaceSessionDep) -> Response:
    number = get_number_or_404(session, number_id)
    registrations = session.exec(
        select(CarrierNumber).where(CarrierNumber.phone_number_id == number_id)
    ).all()
    for registration in registrations:
        session.delete(registration)
    calls = session.exec(select(Call).where(Call.phone_number_id == number_id)).all()
    call_ids = [call.id for call in calls]
    if call_ids:
        # Deleting a number removes its call history, so request cleanup of the
        # private recordings attached to those calls first.
        from app.recordings import request_recordings_for_calls

        request_recordings_for_calls(
            session, call_ids, reason="number_deleted"
        )
    for call in calls:
        session.delete(call)
    session.delete(number)
    session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def record_call(session: Session, payload: CallCreate) -> Call:
    number = get_number_or_404(session, payload.phone_number_id)
    if payload.conversation_id is not None:
        if session.get(Conversation, payload.conversation_id) is None:
            raise HTTPException(
                status_code=422,
                detail=f"Unknown conversation id: {payload.conversation_id}",
            )

    direction = payload.direction
    from_number = payload.from_number.strip()
    to_number = payload.to_number.strip()
    if direction == "inbound":
        from_number = from_number or "Unknown"
        to_number = to_number or number.number
    else:
        from_number = from_number or number.number
        if not to_number:
            raise HTTPException(status_code=422, detail="Outbound calls require to_number")

    started_at = payload.started_at or utcnow()
    ended_at = payload.ended_at
    if ended_at is None and payload.status != "in_progress":
        ended_at = started_at + timedelta(seconds=payload.duration_sec)

    call = Call(
        id=f"call_{uuid4().hex}",
        phone_number_id=number.id,
        agent_id=number.agent_id,
        direction=direction,
        from_number=from_number,
        to_number=to_number,
        status=payload.status,
        outcome=payload.outcome,
        sentiment=payload.sentiment,
        duration_sec=payload.duration_sec,
        cost=payload.cost,
        summary=payload.summary,
        recording_url=payload.recording_url,
        conversation_id=payload.conversation_id,
        provider_call_id=payload.provider_call_id,
        started_at=started_at,
        ended_at=ended_at,
    )
    if direction == "inbound":
        number.inbound += 1
        number.updated_at = utcnow()
        session.add(number)
    session.add(call)
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(
            status_code=409, detail="A call with this provider call id already exists"
        ) from exc
    session.refresh(call)
    return call


def _discard_call_session(session: Session, call: Call, *, outcome: str) -> None:
    """End the admitted session for a call the carrier never accepted."""

    if not call.runtime_session_id:
        return
    from app.models import RuntimeSession
    from app.runtime import end_session

    runtime = session.get(RuntimeSession, call.runtime_session_id)
    if runtime is not None and runtime.status != "ended":
        end_session(session, runtime, outcome=outcome)


def _dial(session: Session, number: PhoneNumber, to_number: str) -> Call:
    from app.outbound_calls import (
        OutboundSetupError,
        dial_prepared_call,
        discard_prepared_call,
        prepare_outbound_call,
    )

    try:
        prepared = prepare_outbound_call(
            session,
            number=number,
            to_number=to_number,
            agent_id=number.agent_id,
            summary=f"Outbound call placed via {number.provider}.",
        )
    except OutboundSetupError as exc:
        # The licensing handler owns the stable 403 shape (top-level ``code``
        # and ``reason``); re-raise the domain error instead of flattening it.
        if isinstance(exc.original, LicenseAdmissionError):
            raise exc.original from exc
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    call = prepared.call
    try:
        result = dial_prepared_call(prepared, dialer=place_outbound_call)
    except CarrierUnavailableError as exc:
        discard_prepared_call(
            session, prepared, outcome="Outbound call unavailable", delete_call=True
        )
        session.commit()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except CarrierAmbiguousError as exc:
        # The request may have been accepted; keep the admitted session and the
        # capacity reservation so a late media connection can still attach, and
        # never redial.
        mark_call_ambiguous(session, call)
        session.commit()
        raise HTTPException(
            status_code=502,
            detail=(f"{exc}. Reference call {call.id}; do not redial automatically."),
        ) from exc
    except CarrierRequestError as exc:
        discard_prepared_call(session, prepared, outcome="Carrier rejected call")
        mark_call_failed(session, call, "Carrier rejected call")
        session.commit()
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    if not apply_dial_accepted(session, call, result):
        session.commit()
        raise HTTPException(
            status_code=502,
            detail=(
                f"Carrier identity conflict for call {call.id}; manual reconciliation is required."
            ),
        )
    session.commit()
    session.refresh(call)
    return call


@router.get("/calls", response_model=CallList)
def list_calls(
    session: WorkspaceSessionDep,
    pagination: PaginationDep,
    phone_number_id: Annotated[str | None, Query(max_length=64)] = None,
    agent_id: Annotated[str | None, Query(max_length=64)] = None,
    direction: Annotated[CallDirection | None, Query()] = None,
    call_status: Annotated[CallStatus | None, Query(alias="status")] = None,
    q: Annotated[str | None, Query(max_length=120)] = None,
) -> CallList:
    limit, offset = pagination

    filters = []
    if phone_number_id is not None:
        filters.append(Call.phone_number_id == phone_number_id)
    if agent_id is not None:
        filters.append(Call.agent_id == agent_id)
    if direction is not None:
        filters.append(Call.direction == direction)
    if call_status is not None:
        filters.append(Call.status == call_status)
    if q and q.strip():
        term = f"%{q.strip().lower()}%"
        filters.append(
            or_(
                func.lower(Call.from_number).like(term),
                func.lower(Call.to_number).like(term),
                func.lower(Call.outcome).like(term),
                func.lower(Call.summary).like(term),
            )
        )

    total = session.exec(select(func.count()).select_from(Call).where(*filters)).one()
    calls = session.exec(
        select(Call)
        .where(*filters)
        .order_by(Call.started_at.desc(), Call.created_at.desc())
        .offset(offset)
        .limit(limit)
    ).all()
    numbers = {number.id: number for number in session.exec(select(PhoneNumber)).all()}
    agents = agent_lookup(session)
    return CallList(
        items=[CallRead(**call_payload(call, numbers, agents)) for call in calls],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post("/calls", response_model=CallRead, status_code=status.HTTP_201_CREATED)
def create_call(payload: CallCreate, session: WorkspaceSessionDep) -> CallRead:
    call = record_call(session, payload)
    numbers = {call.phone_number_id: get_number_or_404(session, call.phone_number_id)}
    return CallRead(**call_payload(call, numbers, agent_lookup(session)))


@router.get("/calls/{call_id}", response_model=CallRead)
def get_call(call_id: str, session: WorkspaceSessionDep) -> CallRead:
    call = get_call_or_404(session, call_id)
    numbers = {call.phone_number_id: get_number_or_404(session, call.phone_number_id)}
    return CallRead(**call_payload(call, numbers, agent_lookup(session)))


@router.post("/calls/{call_id}/transfer", response_model=CallRead)
def transfer_call(
    call_id: str,
    payload: CallTransferRequest,
    session: WorkspaceSessionDep,
) -> CallRead:
    """Attempt one Twilio handoff; REST acceptance is not a completed transfer."""

    from app.twilio_transfer import (
        CarrierTransferConflict,
        CarrierTransferError,
        transfer_carrier_call,
    )

    call = get_call_or_404(session, call_id)
    try:
        transfer_carrier_call(
            session,
            call,
            to_number=payload.to_number,
            fallback_message=payload.fallback_message,
        )
    except CarrierTransferConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except CarrierTransferError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    numbers = {call.phone_number_id: get_number_or_404(session, call.phone_number_id)}
    result = CallRead(**call_payload(call, numbers, agent_lookup(session)))
    return result


@router.post(
    "/numbers/{number_id}/test-call",
    response_model=CallRead,
    status_code=status.HTTP_201_CREATED,
)
def test_number(
    number_id: str,
    payload: TestCallRequest,
    session: WorkspaceSessionDep,
) -> CallRead:
    number = get_number_or_404(session, number_id)
    call = _dial(session, number, payload.to_number)
    return CallRead(**call_payload(call, {number.id: number}, agent_lookup(session)))


@router.get("/stats", response_model=TelephonyStats)
def telephony_stats(session: WorkspaceSessionDep) -> TelephonyStats:
    numbers = session.exec(select(PhoneNumber)).all()
    cutoff = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=7)
    calls = session.exec(select(Call).where(Call.started_at >= cutoff)).all()
    completed = [call for call in calls if call.status == "completed"]
    total_logged = session.exec(select(func.count()).select_from(Call)).one()

    return TelephonyStats(
        numbers=len(numbers),
        active=sum(1 for number in numbers if number.status == "active"),
        paused=sum(1 for number in numbers if number.status == "paused"),
        provisioning=sum(1 for number in numbers if number.status == "provisioning"),
        inbound_7d=sum(number.inbound for number in numbers),
        outbound_7d=sum(1 for call in calls if call.direction == "outbound"),
        calls_logged=total_logged,
        connect_rate=round(len(completed) / len(calls) * 100, 1) if calls else 0,
        avg_duration_sec=(
            round(sum(call.duration_sec for call in calls) / len(calls), 1) if calls else 0
        ),
        total_cost=round(sum(call.cost for call in calls), 4),
    )


@router.get("/carriers", response_model=TelephonyCarrierList)
def list_carriers(session: WorkspaceSessionDep) -> TelephonyCarrierList:
    settings = get_settings()
    numbers = session.exec(select(PhoneNumber)).all()
    counts = {provider: 0 for provider in PROVIDERS}
    for number in numbers:
        if number.provider in counts:
            counts[number.provider] += 1  # type: ignore[index]

    connections = session.exec(
        select(CarrierConnection).where(CarrierConnection.provider == "Twilio")
    ).all()
    verified_numbers = session.exec(
        select(CarrierNumber).where(
            CarrierNumber.provider == "Twilio",
            CarrierNumber.status == "verified",
        )
    ).all()
    twilio_connected = any(
        record.status == "connected" and record.credentials_encrypted for record in connections
    )
    legacy_twilio = (
        not connections and settings.allow_installation_twilio and settings.twilio_configured
    )
    twilio_live = twilio_connected or legacy_twilio
    if connections:
        twilio_detail = (
            f"{len(connections)} workspace Twilio account(s); "
            f"{len(verified_numbers)} verified number(s)."
        )
        if any(record.status == "error" for record in connections):
            twilio_detail += " At least one account needs attention."
    elif legacy_twilio:
        twilio_detail = (
            "Installation-level Twilio credentials are enabled for migration. "
            "Import and verify them before production inbound routing."
        )
    else:
        twilio_detail = (
            "Connect a workspace Twilio account and verify number ownership "
            "before enabling inbound or outbound calling."
        )

    telnyx_live = settings.telnyx_configured
    sip_configured = any(sip_trunk_configured(number) for number in numbers)

    items = [
        TelephonyCarrier(
            provider="Twilio",
            mode="byok" if twilio_live else "unconfigured",
            connected=twilio_live,
            numbers=counts["Twilio"],
            detail=twilio_detail,
        ),
        TelephonyCarrier(
            provider="Telnyx",
            mode="byok" if telnyx_live else "unconfigured",
            connected=telnyx_live,
            numbers=counts["Telnyx"],
            detail=(
                "API key detected in the environment."
                if telnyx_live
                else "Set ONEONE_TELNYX_API_KEY to connect."
            ),
        ),
        TelephonyCarrier(
            provider="SIP trunk",
            mode="live" if sip_configured else "unconfigured",
            connected=sip_configured,
            numbers=counts["SIP trunk"],
            detail=(
                "Digest auth configured for the SIP trunk media edge."
                if sip_configured
                else "No SIP trunk credentials configured yet."
            ),
        ),
    ]
    return TelephonyCarrierList(items=items)


async def _twilio_form(request: Request) -> dict[str, str]:
    content_type = request.headers.get("content-type", "").lower()
    if not content_type.startswith("application/x-www-form-urlencoded"):
        raise HTTPException(status_code=415, detail="Twilio callbacks must be form encoded")
    form = await request.form()
    return {key: str(value) for key, value in form.items()}


def _twilio_account(engine, account_sid: str):
    with Session(engine) as session:
        try:
            return resolve_carrier_account(session, account_sid)
        except CarrierAuthenticationError:
            # Revoked or incomplete credentials are a clean 403, not a 500 that
            # makes Twilio retry the webhook forever.
            return None


def _require_valid_twilio_signature(
    request: Request, params: dict[str, str], auth_token: str
) -> None:
    try:
        url = twilio_callback_url(request)
    except CarrierUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    signature = request.headers.get("x-twilio-signature", "")
    if not validate_twilio_signature(auth_token, url, params, signature):
        raise HTTPException(status_code=403, detail="Invalid Twilio signature")


@router.post("/twilio/inbound", include_in_schema=False)
async def twilio_inbound(request: Request) -> Response:
    """Twilio inbound-call webhook.

    The response is TwiML. A verified number always creates at most one call;
    unavailable routing returns the configured fallback message or human
    destination without exposing internal account/workspace details.
    """

    params = await _twilio_form(request)
    account_sid = params.get("AccountSid", "").strip()
    if not account_sid:
        raise HTTPException(status_code=400, detail="AccountSid is required")
    engine = request.app.state.engine
    account = _twilio_account(engine, account_sid)
    if account is None:
        raise HTTPException(status_code=403, detail="Unknown Twilio account")
    _require_valid_twilio_signature(request, params, account.credentials.auth_token)
    call_sid = params.get("CallSid", "").strip()
    if not call_sid:
        raise HTTPException(status_code=400, detail="CallSid is required")
    with Session(engine) as session:
        registration = resolve_verified_inbound_number(session, account_sid, params.get("To", ""))
    if registration is None:
        raise HTTPException(status_code=404, detail="Unknown or unverified Twilio number")
    try:
        result = create_inbound_call(
            engine,
            account_sid=account_sid,
            credentials=account.credentials,
            registration=registration,
            params=params,
        )
    except CarrierAuthenticationError as exc:
        raise HTTPException(status_code=403, detail="Twilio account is unavailable") from exc
    except CarrierVerificationError as exc:
        raise HTTPException(status_code=409, detail="Inbound number verification failed") from exc
    return Response(content=result.twiml, media_type="application/xml")


@router.post("/twilio/status", include_in_schema=False)
async def twilio_status(request: Request) -> Response:
    params = await _twilio_form(request)
    account_sid = params.get("AccountSid", "").strip()
    if not account_sid:
        raise HTTPException(status_code=400, detail="AccountSid is required")
    engine = request.app.state.engine
    account = _twilio_account(engine, account_sid)
    if account is None:
        raise HTTPException(status_code=403, detail="Unknown Twilio account")
    _require_valid_twilio_signature(request, params, account.credentials.auth_token)
    if not params.get("CallSid", "").strip():
        raise HTTPException(status_code=400, detail="CallSid is required")
    try:
        result = record_status_callback(
            engine,
            account=account,
            params=params,
            call_id_hint=request.query_params.get("call_id"),
        )
    except CarrierAuthenticationError as exc:
        raise HTTPException(
            status_code=403, detail="Callback is not valid for this account"
        ) from exc
    except CarrierVerificationError as exc:
        raise HTTPException(status_code=400, detail="Invalid carrier status callback") from exc
    if result.outcome == "unknown":
        raise HTTPException(status_code=404, detail="Call not found")
    return Response(status_code=204)


@router.post("/twilio/transfer-result/{attempt_id}", include_in_schema=False)
async def twilio_transfer_result(
    attempt_id: Annotated[str, Path(pattern=r"^xfer_[0-9a-f]{32}$")],
    request: Request,
) -> Response:
    from app.twilio_transfer import record_transfer_result

    params = await _twilio_form(request)
    engine = request.app.state.engine
    account = _twilio_account(engine, params.get("AccountSid", "").strip())
    if account is None:
        raise HTTPException(status_code=403, detail="Unknown Twilio account")
    _require_valid_twilio_signature(request, params, account.credentials.auth_token)
    try:
        twiml = await run_in_threadpool(
            record_transfer_result, engine, account=account, attempt_id=attempt_id, params=params
        )
    except CarrierAuthenticationError as exc:
        raise HTTPException(status_code=403, detail="Invalid transfer callback") from exc
    return Response(content=twiml, media_type="application/xml")


@router.post("/twilio/recording-gate", include_in_schema=False)
async def twilio_recording_gate(request: Request) -> Response:
    """TwiML action for disclosure acknowledgement and DTMF consent.

    The route is only reachable from TwiML we generated. It verifies the Twilio
    signature, the carrier account/call relationship, and the call workspace
    before recording typed evidence. It always returns a redirect to the media
    endpoint so a denial or timeout cannot strand the caller.
    """

    params = await _twilio_form(request)
    account_sid = params.get("AccountSid", "").strip()
    if not account_sid:
        raise HTTPException(status_code=400, detail="AccountSid is required")
    engine = request.app.state.engine
    account = _twilio_account(engine, account_sid)
    if account is None:
        raise HTTPException(status_code=403, detail="Unknown Twilio account")
    _require_valid_twilio_signature(request, params, account.credentials.auth_token)
    call_id = request.query_params.get("call_id", "").strip()
    stage = request.query_params.get("stage", "").strip().lower()
    if not call_id or stage not in {"disclosure", "consent"}:
        raise HTTPException(status_code=400, detail="Invalid recording gate request")

    from app.recordings import (
        enqueue_capture_start,
        get_or_create_policy,
        record_consent,
        record_disclosure_played,
    )

    jobs = []
    job_refs: list[tuple[str, str]] = []
    with Session(engine) as session:
        call = session.exec(
            select(Call).where(Call.id == call_id).with_for_update()
        ).first()
        if call is None:
            raise HTTPException(status_code=404, detail="Call not found")
        try:
            _validate_callback_call(session, call, account, params)
        except CarrierAuthenticationError as exc:
            raise HTTPException(
                status_code=403, detail="Carrier call does not match request"
            ) from exc
        number = session.get(PhoneNumber, call.phone_number_id)
        if number is None:
            raise HTTPException(status_code=404, detail="Call number not found")
        policy = get_or_create_policy(session, call, number)
        if policy is None or not policy.enabled:
            session.commit()
        elif stage == "disclosure":
            if policy.mode == "disclosure" or policy.mode == "explicit":
                record_disclosure_played(
                    session,
                    policy,
                    method="twiml",
                    actor_type="system",
                    actor_id="twilio",
                    event_key=f"disclosure:{call.id}:twiml",
                )
            session.commit()
        elif policy.mode == "explicit" and policy.status != "withdrawn":
            digits = params.get("Digits", "").strip()
            if digits == "1":
                record_disclosure_played(
                    session,
                    policy,
                    method="twiml",
                    actor_type="system",
                    actor_id="twilio",
                    event_key=f"disclosure:{call.id}:dtmf",
                )
                _, jobs = record_consent(
                    session,
                    policy,
                    granted=True,
                    method="dtmf",
                    actor_type="caller",
                    actor_id=call.from_number[:200],
                    event_key=f"consent:{call.id}:dtmf:granted",
                    evidence={"digits": "1"},
                )
            else:
                _, jobs = record_consent(
                    session,
                    policy,
                    granted=False,
                    method="dtmf",
                    actor_type="caller",
                    actor_id=call.from_number[:200],
                    event_key=f"consent:{call.id}:dtmf:denied:{digits[:1]}",
                    evidence={"digits": digits[:1], "reason": "declined_or_timeout"},
                )
            if policy.status == "ready":
                start_job = enqueue_capture_start(session, policy, call)
                if start_job is not None:
                    jobs.append(start_job)
            session.commit()
        else:
            session.commit()
        job_refs = [(job.id, job.workspace_id) for job in jobs]
    if job_refs:
        from app.recordings import publish_job_refs

        publish_job_refs(job_refs)
    query = urlencode({"call_id": call_id})
    twiml = (
        "<Response><Redirect method=\"POST\">"
        f"/api/v1/telephony/twilio/voice?{query}"
        "</Redirect></Response>"
    )
    return Response(content=twiml, media_type="application/xml")


@router.post("/twilio/recording-status", include_in_schema=False)
async def twilio_recording_status(request: Request) -> Response:
    """Signed Twilio recording status callback.

    Duplicate deliveries are idempotent. A late callback for a deleted or
    withdrawn recording is audited but never recreates media.
    """

    params = await _twilio_form(request)
    account_sid = params.get("AccountSid", "").strip()
    if not account_sid:
        raise HTTPException(status_code=400, detail="AccountSid is required")
    engine = request.app.state.engine
    account = _twilio_account(engine, account_sid)
    if account is None:
        raise HTTPException(status_code=403, detail="Unknown Twilio account")
    _require_valid_twilio_signature(request, params, account.credentials.auth_token)

    from app.recordings import handle_recording_callback

    try:
        result = handle_recording_callback(
            engine,
            account=account,
            params=params,
            call_id_hint=request.query_params.get("call_id"),
        )
    except CarrierAuthenticationError as exc:
        raise HTTPException(
            status_code=403, detail="Recording callback is not valid for this account"
        ) from exc
    except CarrierVerificationError as exc:
        raise HTTPException(status_code=400, detail="Invalid recording callback") from exc
    if result.get("status") == "ignored":
        logger.info(
            "Recording callback ignored reason=%s recording=%s",
            result.get("reason"),
            params.get("RecordingSid", "")[:64],
        )
    return Response(status_code=204)


@router.api_route("/twilio/voice", methods=["GET", "POST"], include_in_schema=False)
async def twilio_voice(request: Request) -> Response:
    """Return TwiML that starts a carrier Media Stream for an admitted call.

    Used as the outbound call ``Url`` (and inbound Redirect target). It reads the
    call id from the query string, mints a short-lived, single-use, signed media
    authorization bound to the call's admitted runtime session, and returns the
    ``<Connect><Stream>`` TwiML. Calls without an active admitted session fall
    back to the configured spoken message.
    """

    from app.carrier_media import media_twiml_for_session

    settings = get_settings()
    engine = request.app.state.engine
    call_id = request.query_params.get("call_id", "").strip()
    fallback_message = str(settings.telephony_unavailable_message).strip()[:500]
    fallback = f'<Response><Say voice="alice">{escape(fallback_message)}</Say><Hangup/></Response>'
    if not call_id:
        return Response(content=fallback, media_type="application/xml")
    params = await _twilio_form(request) if request.method == "POST" else dict(request.query_params)
    account = _twilio_account(engine, params.get("AccountSid", ""))
    if account is None:
        raise HTTPException(status_code=403, detail="Unknown Twilio account")
    _require_valid_twilio_signature(
        request, params if request.method == "POST" else {}, account.credentials.auth_token
    )
    prefix = ""
    start_refs: list[tuple[str, str]] = []
    with Session(engine) as session:
        call = session.exec(select(Call).where(Call.id == call_id).with_for_update()).first()
        if call is not None:
            try:
                _validate_callback_call(session, call, account, params)
            except CarrierAuthenticationError as exc:
                raise HTTPException(
                    status_code=403, detail="Carrier call does not match request"
                ) from exc
            if not params.get("CallSid"):
                raise HTTPException(status_code=403, detail="Carrier call id is required")
            if not call.provider_call_id and call.carrier_request_state in {"pending", "ambiguous"}:
                call.provider_call_id = params["CallSid"]
                session.add(call)
                try:
                    session.commit()
                except IntegrityError as exc:
                    session.rollback()
                    raise HTTPException(
                        status_code=403, detail="Carrier identity conflict"
                    ) from exc
        if call is None or call.status in {"completed", "missed", "failed", "voicemail"}:
            return Response(content=fallback, media_type="application/xml")
        runtime = (
            session.get(RuntimeSession, call.runtime_session_id)
            if call.runtime_session_id
            else None
        )
        if runtime is None or runtime.status != "active":
            return Response(content=fallback, media_type="application/xml")
        number = session.get(PhoneNumber, call.phone_number_id)
        if number is not None:
            try:
                from app.recordings import (
                    consent_gate_twiml,
                    enqueue_capture_start,
                    get_or_create_policy,
                )

                policy = get_or_create_policy(session, call, number)
                if policy is not None and policy.enabled:
                    if policy.mode in {"disclosure", "explicit"} and policy.status in {
                        "awaiting_disclosure",
                        "awaiting_consent",
                    }:
                        session.commit()
                        return Response(
                            content=consent_gate_twiml(policy, call),
                            media_type="application/xml",
                        )
                    if policy.status == "ready":
                        start_job = enqueue_capture_start(session, policy, call)
                        if start_job is not None:
                            start_refs.append((start_job.id, start_job.workspace_id))
                session.commit()
            except Exception:  # noqa: BLE001 - recording never blocks media
                session.rollback()
                prefix = ""
        try:
            twiml = media_twiml_for_session(
                settings, call=call, runtime=runtime, prefix=prefix
            )
        except Exception:  # noqa: BLE001 - never expose internal media errors
            twiml = fallback
    if start_refs:
        from app.recordings import publish_job_refs

        publish_job_refs(start_refs)
    return Response(content=twiml, media_type="application/xml")


@router.websocket("/twilio/stream")
async def twilio_carrier_stream(websocket: WebSocket) -> None:
    """Production Twilio Media Streams endpoint for admitted carrier calls."""

    from app.carrier_media import run_carrier_media_stream

    await run_carrier_media_stream(websocket, websocket.app.state.engine)


@router.websocket("/twilio/media")
async def twilio_media_stream(websocket: WebSocket) -> None:
    """Legacy Twilio Media Streams bridge.

    This path is disabled unless ``ONEONE_TELEPHONY_LEGACY_MEDIA_ENABLED`` and a
    shared media token are configured. It is not the production carrier-audio
    path and is not qualified by call-control tests.
    """
    await run_twilio_media_stream(websocket, websocket.app.state.engine)


def _telnyx_signature_valid(request: Request, body: bytes) -> bool:
    settings = get_settings()
    if not settings.telnyx_public_key:
        return False
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    signature = request.headers.get("telnyx-signature-ed25519", "")
    timestamp = request.headers.get("telnyx-timestamp", "")
    if not signature or not timestamp:
        return False
    try:
        key = Ed25519PublicKey.from_public_bytes(base64.b64decode(settings.telnyx_public_key))
        key.verify(base64.b64decode(signature), f"{timestamp}|".encode() + body)
    except (InvalidSignature, ValueError):
        return False
    return True


TELNYX_STATUS_MAP: dict[str, tuple[str, str]] = {
    "call.initiated": ("in_progress", "Dialing"),
    "call.answered": ("in_progress", "Connected"),
    "call.bridged": ("in_progress", "Connected"),
    "call.hangup": ("completed", "Completed"),
}


@router.post("/telnyx/events", include_in_schema=False)
async def telnyx_events(request: Request) -> Response:
    body = await request.body()
    if not _telnyx_signature_valid(request, body):
        raise HTTPException(status_code=403, detail="Invalid Telnyx signature")
    try:
        payload = await request.json()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid JSON body") from exc
    data = payload.get("data", {})
    event_type = str(data.get("event_type", ""))
    event_payload = data.get("payload", {})
    call_control_id = str(event_payload.get("call_control_id", ""))
    mapped = TELNYX_STATUS_MAP.get(event_type)
    if mapped is None or not call_control_id:
        return Response(status_code=204)
    status_value, outcome = mapped
    if event_type == "call.hangup":
        cause = str(event_payload.get("hangup_cause", ""))
        if cause in {"busy", "no_answer", "call_rejected", "timeout"}:
            status_value, outcome = "missed", cause.replace("_", " ").title()
    engine = request.app.state.engine
    with Session(engine) as session:
        call = session.exec(select(Call).where(Call.provider_call_id == call_control_id)).first()
        if call is None:
            raise HTTPException(status_code=404, detail="Call not found")
        call.status = status_value
        call.outcome = outcome
        duration_ms = event_payload.get("duration_millis")
        if isinstance(duration_ms, (int, float)):
            call.duration_sec = int(duration_ms / 1000)
        if status_value in {"completed", "missed", "failed"}:
            call.ended_at = utcnow()
        session.add(call)
        session.commit()
    return Response(status_code=204)
