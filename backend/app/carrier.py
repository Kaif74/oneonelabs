"""Real carrier dialing for Twilio and Telnyx.

No simulated dialing exists. A call is only placed when the carrier credentials
and the public media/status webhook base URL are configured. The media gateway
that answers the call lives outside this service; point
``ONEONE_TELEPHONY_WEBHOOK_BASE_URL`` at it (or at a reverse proxy that fronts
this API and your media service).
"""

from __future__ import annotations

from dataclasses import dataclass

import httpx

from app.compliance import normalize_phone
from app.core.config import get_settings
from app.models import PhoneNumber


class CarrierError(RuntimeError):
    """Base class for carrier dialing failures."""


class CarrierUnavailableError(CarrierError):
    """The carrier or its webhook configuration is missing."""


class CarrierRequestError(CarrierError):
    """The carrier rejected the call request."""


@dataclass
class DialResult:
    provider_call_id: str
    from_number: str
    to_number: str


def _webhook_base() -> str:
    settings = get_settings()
    base = settings.telephony_webhook_base_url.strip().rstrip("/")
    if not base:
        raise CarrierUnavailableError(
            "Set ONEONE_TELEPHONY_WEBHOOK_BASE_URL to the public media/status "
            "gateway URL before placing calls."
        )
    return base


def _twilio_dial(number: PhoneNumber, to_number: str, agent_id: str | None) -> DialResult:
    settings = get_settings()
    if not settings.twilio_configured:
        raise CarrierUnavailableError(
            "Twilio is not configured. Set ONEONE_TWILIO_ACCOUNT_SID and "
            "ONEONE_TWILIO_AUTH_TOKEN."
        )
    base = _webhook_base()
    voice_url = settings.telephony_voice_url.strip()
    if not voice_url:
        raise CarrierUnavailableError(
            "Set ONEONE_TELEPHONY_VOICE_URL to the public media gateway TwiML endpoint "
            "before placing Twilio calls."
        )
    status_url = f"{base}/api/v1/telephony/twilio/status"
    payload = {
        "To": to_number,
        "From": number.number,
        "Url": voice_url,
        "StatusCallback": status_url,
        "StatusCallbackEvent": ["initiated", "ringing", "answered", "completed"],
        "StatusCallbackMethod": "POST",
    }
    try:
        response = httpx.post(
            f"https://api.twilio.com/2010-04-01/Accounts/{settings.twilio_account_sid}/Calls.json",
            data=payload,
            auth=(settings.twilio_account_sid, settings.twilio_auth_token),
            timeout=30,
        )
        response.raise_for_status()
        body = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise CarrierRequestError(f"Twilio call request failed: {exc}") from exc
    return DialResult(
        provider_call_id=str(body.get("sid", "")),
        from_number=number.number,
        to_number=to_number,
    )


def _telnyx_dial(number: PhoneNumber, to_number: str, agent_id: str | None) -> DialResult:
    settings = get_settings()
    if not settings.telnyx_configured:
        raise CarrierUnavailableError("Telnyx is not configured. Set ONEONE_TELNYX_API_KEY.")
    connection_id = str(number.carrier_config.get("connection_id", "")).strip()
    if not connection_id:
        raise CarrierUnavailableError(
            "Telnyx numbers require carrier_config.connection_id to place calls."
        )
    base = _webhook_base()
    params = {"phone_number_id": number.id}
    if agent_id:
        params["agent_id"] = agent_id
    payload = {
        "connection_id": connection_id,
        "to": to_number,
        "from": number.number,
        "webhook_url": f"{base}/api/v1/telephony/telnyx/events",
    }
    try:
        response = httpx.post(
            "https://api.telnyx.com/v2/calls",
            json=payload,
            params=params,
            headers={
                "Authorization": f"Bearer {settings.telnyx_api_key}",
                "Content-Type": "application/json",
            },
            timeout=30,
        )
        response.raise_for_status()
        body = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise CarrierRequestError(f"Telnyx call request failed: {exc}") from exc
    call_control_id = str(body.get("data", {}).get("call_control_id", ""))
    return DialResult(
        provider_call_id=call_control_id,
        from_number=number.number,
        to_number=to_number,
    )


def place_outbound_call(
    number: PhoneNumber, to_number: str, *, agent_id: str | None = None
) -> DialResult:
    to_number = to_number.strip()
    if not normalize_phone(to_number):
        raise CarrierUnavailableError("A valid destination number is required")
    if number.status != "active":
        raise CarrierUnavailableError("The selected phone number is not active")
    if number.provider == "Twilio":
        return _twilio_dial(number, to_number, agent_id)
    if number.provider == "Telnyx":
        return _telnyx_dial(number, to_number, agent_id)
    raise CarrierUnavailableError(
        "SIP trunk dialing requires a configured media gateway. Use Twilio or Telnyx."
    )
