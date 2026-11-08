import base64
import hashlib
import hmac
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query, Request, Response, WebSocket, status
from sqlalchemy import func, or_
from sqlmodel import Session, select

from app.api.deps import PaginationDep, WorkspaceSessionDep
from app.carrier import (
    CarrierRequestError,
    CarrierUnavailableError,
    place_outbound_call,
)
from app.compliance import DncViolationError, ensure_not_dnc
from app.core.config import get_settings
from app.models import (
    Agent,
    Call,
    Conversation,
    PhoneNumber,
    utcnow,
)
from app.schemas import (
    CallCreate,
    CallDirection,
    CallList,
    CallRead,
    CallStatus,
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
)
from app.telephony_media import run_twilio_media_stream

router = APIRouter(tags=["telephony"], prefix="/telephony")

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

    total = session.exec(
        select(func.count()).select_from(PhoneNumber).where(*filters)
    ).one()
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

    number_id = payload.id or f"pn_{uuid4().hex[:10]}"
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
    calls = session.exec(select(Call).where(Call.phone_number_id == number_id)).all()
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
        id=f"call_{uuid4().hex[:10]}",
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
    session.commit()
    session.refresh(call)
    return call


def _dial(
    session: Session, number: PhoneNumber, to_number: str
) -> Call:
    try:
        ensure_not_dnc(session, to_number)
    except DncViolationError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    try:
        result = place_outbound_call(number, to_number, agent_id=number.agent_id)
    except CarrierUnavailableError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except CarrierRequestError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    call = Call(
        id=f"call_{uuid4().hex[:10]}",
        phone_number_id=number.id,
        agent_id=number.agent_id,
        direction="outbound",
        from_number=result.from_number,
        to_number=result.to_number,
        status="in_progress",
        outcome="Dialing",
        sentiment="neutral",
        duration_sec=0,
        cost=0,
        summary=f"Outbound call placed via {number.provider}.",
        provider_call_id=result.provider_call_id,
        started_at=utcnow(),
    )
    session.add(call)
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
            round(sum(call.duration_sec for call in calls) / len(calls), 1)
            if calls
            else 0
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

    twilio_live = settings.twilio_configured
    telnyx_live = settings.telnyx_configured
    sip_configured = any(sip_trunk_configured(number) for number in numbers)

    items = [
        TelephonyCarrier(
            provider="Twilio",
            mode="byok" if twilio_live else "unconfigured",
            connected=twilio_live,
            numbers=counts["Twilio"],
            detail=(
                "Account credentials detected in the environment."
                if twilio_live
                else "Set ONEONE_TWILIO_ACCOUNT_SID and ONEONE_TWILIO_AUTH_TOKEN."
            ),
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


def _twilio_signature_valid(request: Request, params: dict[str, str]) -> bool:
    settings = get_settings()
    if not settings.twilio_configured:
        return False
    signature = request.headers.get("x-twilio-signature", "")
    base = settings.telephony_webhook_base_url.strip().rstrip("/")
    url = f"{base}{request.url.path}"
    payload = url + "".join(f"{key}{params[key]}" for key in sorted(params))
    digest = hmac.new(
        settings.twilio_auth_token.encode("utf-8"),
        payload.encode("utf-8"),
        hashlib.sha1,
    ).digest()
    expected = base64.b64encode(digest).decode("ascii")
    return hmac.compare_digest(signature, expected)


TWILIO_STATUS_MAP: dict[str, tuple[str, str]] = {
    "queued": ("in_progress", "Dialing"),
    "initiated": ("in_progress", "Dialing"),
    "ringing": ("in_progress", "Ringing"),
    "in-progress": ("in_progress", "Connected"),
    "completed": ("completed", "Completed"),
    "busy": ("missed", "Busy"),
    "no-answer": ("missed", "No answer"),
    "canceled": ("missed", "Canceled"),
    "failed": ("failed", "Failed"),
}


@router.post("/twilio/status", include_in_schema=False)
async def twilio_status(request: Request) -> Response:
    form = await request.form()
    params = {key: str(value) for key, value in form.items()}
    if not _twilio_signature_valid(request, params):
        raise HTTPException(status_code=403, detail="Invalid Twilio signature")
    call_sid = params.get("CallSid", "")
    call_status = params.get("CallStatus", "")
    if not call_sid:
        raise HTTPException(status_code=400, detail="CallSid is required")
    mapped = TWILIO_STATUS_MAP.get(call_status)
    if mapped is None:
        return Response(status_code=204)
    status_value, outcome = mapped
    engine = request.app.state.engine
    with Session(engine) as session:
        call = session.exec(select(Call).where(Call.provider_call_id == call_sid)).first()
        if call is None:
            raise HTTPException(status_code=404, detail="Call not found")
        call.status = status_value
        call.outcome = outcome
        duration = params.get("CallDuration", "")
        if duration.isdigit():
            call.duration_sec = int(duration)
        if status_value in {"completed", "missed", "failed"}:
            call.ended_at = utcnow()
        session.add(call)
        session.commit()
    return Response(status_code=204)


@router.websocket("/twilio/media")
async def twilio_media_stream(websocket: WebSocket) -> None:
    """Twilio Media Streams bridge for real carrier audio.

    Twilio connects here after a TwiML ``<Start><Stream>`` instruction. The
    stream's ``customParameters`` must include ``call_id`` and ``session_id`` so
    the bridge can resolve the tenant-scoped call and runtime session.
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
        key = Ed25519PublicKey.from_public_bytes(
            base64.b64decode(settings.telnyx_public_key)
        )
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
        call = session.exec(
            select(Call).where(Call.provider_call_id == call_control_id)
        ).first()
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
