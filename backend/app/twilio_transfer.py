"""Single-attempt Twilio handoff with a signed, authoritative Dial disposition."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from urllib.parse import quote
from uuid import uuid4
from xml.sax.saxutils import escape, quoteattr

import httpx
from sqlalchemy import update
from sqlalchemy.engine import Engine
from sqlmodel import Session, select

from app.call_control import (
    ResolvedCarrierAccount,
    _validate_callback_call,
    resolve_carrier_account,
)
from app.carrier import (
    _TWILIO_API,
    CarrierAuthenticationError,
    CarrierUnavailableError,
    _webhook_base,
    canonical_twilio_number,
)
from app.core.config import get_settings
from app.models import Call, PhoneNumber, utcnow
from app.session_lifecycle import as_utc

TRANSFER_ACTION_PATH = "/api/v1/telephony/twilio/transfer-result"
_END_CALL_TWIML = "<Response><Hangup/></Response>"
_TRANSFER_UNCONFIRMED_AFTER = timedelta(minutes=5)
# These indicate that this particular REST update was rejected, not merely delayed.
_REJECTED_HTTP_STATUSES = frozenset({400, 401, 403, 404, 405, 410, 422})


class CarrierTransferError(Exception):
    """The transfer could not be initiated; detail is operator-safe."""


class CarrierTransferConflict(CarrierTransferError):
    """There is already a handoff attempt, or the call is no longer active."""


def _stamp(now: datetime | None = None) -> str:
    return (now or utcnow()).isoformat()


def _safe_message(message: str) -> str:
    # Strip XML 1.0-invalid code points before escaping the approved fallback text.
    return "".join(
        char
        for char in message.strip()[:500]
        if char in "\t\n\r"
        or 0x20 <= ord(char) <= 0xD7FF
        or 0xE000 <= ord(char) <= 0xFFFD
        or 0x10000 <= ord(char) <= 0x10FFFF
    )


def read_transfer_state(call: Call, *, now: datetime | None = None) -> dict[str, Any] | None:
    """Expose evidence, not fallback text or private media-detach bookkeeping."""
    state = call.transfer_state
    if not state.get("id"):
        return None
    result = {
        key: state.get(key)
        for key in ("id", "status", "callback_received", "requested_at", "updated_at")
    }
    # A provider can delay the final Dial disposition until a connected leg
    # ends. Aged pending means unconfirmed, not failed; never redial from it.
    if result["status"] == "pending":
        requested = as_utc(datetime.fromisoformat(state["requested_at"]))
        if as_utc(now or utcnow()) - requested >= _TRANSFER_UNCONFIRMED_AFTER:
            result["status"] = "unknown"
    return result


def defer_parent_close_during_transfer(call: Call, *, outcome: str, ended: datetime) -> bool:
    """Leave the live parent with Twilio when AI media is detached for a handoff."""
    state = call.transfer_state
    if state.get("callback_received") or state.get("status") == "unknown":
        return True
    if state.get("status") != "pending":
        return False
    # Close may precede the REST result. Preserve normal media completion if
    # this redirect is later definitively rejected rather than merely lost.
    if not state.get("media_ended_at"):
        call.transfer_state = {
            **state,
            "media_ended_at": _stamp(ended),
            "media_outcome": (outcome or "Completed")[:40],
        }
    return True


def _record_redirect_failure(
    session: Session,
    scope: tuple,
    *,
    attempt_id: str,
    status: str,
) -> None:
    current = session.exec(
        select(Call).where(*scope).with_for_update().execution_options(populate_existing=True)
    ).first()
    if current is None:
        return
    state = current.transfer_state
    if state.get("id") != attempt_id or state.get("status") != "pending":
        return
    fields: dict[str, Any] = {
        "transfer_state": {**state, "status": status, "updated_at": _stamp()},
    }
    if status == "failed" and state.get("media_ended_at") and current.status == "in_progress":
        ended = datetime.fromisoformat(state["media_ended_at"])
        fields.update(
            status="completed",
            ended_at=ended,
            outcome=state["media_outcome"],
            duration_sec=max(0, int((as_utc(ended) - as_utc(current.started_at)).total_seconds())),
        )
    session.execute(
        update(Call)
        .where(
            *scope,
            Call.transfer_state["id"].as_string() == attempt_id,
            Call.transfer_state["status"].as_string() == "pending",
        )
        .values(**fields)
        .execution_options(synchronize_session=False)
    )
    session.commit()


def transfer_carrier_call(
    session: Session,
    call: Call,
    *,
    to_number: str | None,
    fallback_message: str | None = None,
) -> str:
    """Persist a single bound attempt before redirecting the active parent call.

    A REST acceptance leaves the attempt pending. Do not blindly resend the update
    after an ambiguous outcome or terminate the AI stream on a rejected redirect.
    A verified Dial action can arrive before the REST response and always wins.
    """
    if call.status != "in_progress" or call.transfer_state.get("id"):
        raise CarrierTransferConflict("This call has ended or already has a transfer attempt")
    number = session.get(PhoneNumber, call.phone_number_id)
    if number is None or number.workspace_id != call.workspace_id:
        raise CarrierTransferError("The call's phone number is unavailable")
    if number.provider != "Twilio":
        raise CarrierTransferError("Transfers are only supported for Twilio calls")
    account_sid = (call.carrier_account_sid or "").strip()
    parent_sid = call.provider_call_id
    if not account_sid or not parent_sid:
        raise CarrierTransferError("The call's carrier identity is not yet available")
    try:
        account = resolve_carrier_account(session, account_sid)
        if account is None:
            raise CarrierTransferError("The call's carrier account is unavailable")
        _validate_callback_call(
            session, call, account, {"AccountSid": account_sid, "CallSid": parent_sid}
        )
        base_url = _webhook_base()
    except (CarrierAuthenticationError, CarrierUnavailableError) as exc:
        raise CarrierTransferError(str(exc)) from exc

    config = number.carrier_config if isinstance(number.carrier_config, dict) else {}
    destination = canonical_twilio_number(to_number or str(config.get("human_destination", "")))
    if not destination:
        raise CarrierTransferError("A human destination number is required")
    settings = get_settings()
    raw_message = (
        fallback_message
        or config.get("unavailable_message")
        or settings.telephony_unavailable_message
    )
    message = _safe_message(str(raw_message))
    caller_id = canonical_twilio_number(number.number)
    caller_attr = f" callerId={quoteattr(caller_id)}" if caller_id else ""
    attempt_id = f"xfer_{uuid4().hex}"
    action_url = f"{base_url}{TRANSFER_ACTION_PATH}/{attempt_id}"
    twiml = (
        f"<Response><Dial{caller_attr} action={quoteattr(action_url)} method=\"POST\">"
        f"<Number>{destination}</Number></Dial></Response>"
    )
    scope = (
        Call.id == call.id,
        Call.workspace_id == call.workspace_id,
        Call.provider_call_id == parent_sid,
        Call.carrier_account_sid == account_sid,
    )
    state = {
        "id": attempt_id,
        "status": "pending",
        "callback_received": False,
        "requested_at": _stamp(),
        "fallback_message": message,
    }
    reserved = session.execute(
        update(Call)
        .where(
            *scope,
            Call.status == "in_progress",
            Call.transfer_state["id"].as_string().is_(None),
        )
        .values(transfer_state=state)
        .execution_options(synchronize_session=False)
    )
    if reserved.rowcount != 1:
        session.rollback()
        raise CarrierTransferConflict("This call has ended or already has a transfer attempt")
    session.commit()

    endpoint = (
        f"{_TWILIO_API}/Accounts/{quote(account_sid, safe='')}"
        f"/Calls/{quote(parent_sid, safe='')}.json"
    )
    status = "pending"
    try:
        with httpx.Client(
            trust_env=False,
            follow_redirects=False,
            timeout=settings.twilio_request_timeout_seconds,
        ) as client:
            response = client.post(
                endpoint,
                data={"Twiml": twiml},
                auth=(account_sid, account.credentials.auth_token),
            )
        if response.status_code in _REJECTED_HTTP_STATUSES:
            status = "failed"
        elif not 200 <= response.status_code < 300:
            status = "unknown"
    except (httpx.HTTPError, ValueError):
        status = "unknown"
    if status != "pending":
        _record_redirect_failure(session, scope, attempt_id=attempt_id, status=status)
    session.refresh(call)
    return str(call.transfer_state["status"])


def _disposition(params: dict[str, str]) -> str:
    status = params.get("DialCallStatus", "").strip().lower()
    if status == "completed":
        # Twilio defines completed as connected to the destination. An explicit
        # negative/invalid DialBridged value contradicts it: do not infer success.
        bridged = params.get("DialBridged", "").strip().lower()
        same_leg = params.get("DialCallSid", "").strip() == params["CallSid"].strip()
        return "bridged" if bridged in {"", "true"} and not same_leg else "unknown"
    return {"busy": "busy", "no-answer": "no_answer", "failed": "failed"}.get(status, "unknown")


def _result_twiml(state: dict[str, Any]) -> str:
    if state["status"] in {"busy", "no_answer", "failed"} and state.get("fallback_message"):
        message = escape(state["fallback_message"])
        return f'<Response><Say voice="alice">{message}</Say><Hangup/></Response>'
    return _END_CALL_TWIML


def record_transfer_result(
    engine: Engine,
    *,
    account: ResolvedCarrierAccount,
    attempt_id: str,
    params: dict[str, str],
) -> str:
    """Apply a signature-verified Dial action once and return repeatable TwiML.

    The parent SID, owning account, current attempt and number registration must
    agree. A bridged phone endpoint is not a verified human: IVRs and voicemail
    can answer. Do not alter the generic parent-call lifecycle from this webhook.
    """
    parent_sid = params.get("CallSid", "").strip()
    account_sid = params.get("AccountSid", "").strip()
    if not parent_sid or not account_sid:
        raise CarrierAuthenticationError("Transfer callback has no bound carrier identity")
    with Session(engine) as session:
        call = session.exec(
            select(Call).where(Call.provider_call_id == parent_sid).with_for_update()
        ).first()
        if (
            call is None
            or call.carrier_account_sid.lower() != account_sid.lower()
            or call.transfer_state.get("id") != attempt_id
        ):
            raise CarrierAuthenticationError("Transfer callback does not match an active attempt")
        _validate_callback_call(session, call, account, params)
        state = call.transfer_state
        if state.get("callback_received"):
            return _result_twiml(state)
        child_sid = params.get("DialCallSid", "").strip()
        state = {
            **state,
            "status": _disposition(params),
            "callback_received": True,
            "updated_at": _stamp(),
        }
        if child_sid.startswith("CA") and len(child_sid) <= 120:
            state["destination_call_sid"] = child_sid
        updated = session.execute(
            update(Call)
            .where(
                Call.id == call.id,
                Call.workspace_id == call.workspace_id,
                Call.transfer_state["id"].as_string() == attempt_id,
                Call.transfer_state["callback_received"].as_boolean().is_(False),
            )
            .values(transfer_state=state)
            .execution_options(synchronize_session=False)
        )
        if updated.rowcount != 1:
            # Compare-and-set also preserves the first result on SQLite, where
            # SELECT FOR UPDATE itself is not a row lock.
            session.refresh(call)
            state = call.transfer_state
        session.commit()
        return _result_twiml(state)
