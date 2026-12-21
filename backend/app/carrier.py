"""Carrier dialing, Twilio ownership verification, and request signatures.

No simulated dialing exists. A call is only placed when carrier credentials and
the public media/status webhook base URL are configured. Twilio credentials may
be workspace-owned (verified through ``/telephony/carriers``) or explicitly
enabled installation-level credentials for a controlled legacy migration.

Twilio request signatures follow the documented ``twilio-python``
``RequestValidator.compute_signature`` algorithm: HMAC-SHA1 over the exact
externally visible URL followed by the concatenated, sorted form parameter
names and values. The URL must be reconstructed from configured public origin
settings, never from untrusted forwarded headers.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
from dataclasses import dataclass, field
from typing import Literal
from urllib.parse import quote, urlencode

import httpx

from app.compliance import normalize_phone
from app.core.config import get_settings
from app.models import PhoneNumber

_TWILIO_API = "https://api.twilio.com/2010-04-01"
_TWILIO_ACCOUNT_SID = re.compile(r"^AC[0-9a-fA-F]{32}$")


class CarrierError(RuntimeError):
    """Base class for carrier dialing failures."""


class CarrierUnavailableError(CarrierError):
    """The carrier or its webhook configuration is missing."""


class CarrierRequestError(CarrierError):
    """The carrier rejected the call request."""


CarrierAccountRejection = Literal["carrier_authentication", "carrier_account_inactive"]


class CarrierAccountRejectedError(CarrierRequestError):
    """The carrier explicitly denied a dial because of account-level access."""

    def __init__(self, reason: CarrierAccountRejection):
        self.reason = reason
        super().__init__({
            "carrier_authentication": "Twilio rejected the account credentials or permissions",
            "carrier_account_inactive": "Twilio reported that the account is inactive",
        }[reason])


class CarrierAmbiguousError(CarrierRequestError):
    """The carrier request may have succeeded even though no response arrived.

    Callers must persist this state and must not retry automatically.
    """


class CarrierAuthenticationError(CarrierError):
    """Carrier credentials were rejected or are no longer usable."""


class CarrierVerificationError(CarrierError):
    """The carrier account or number could not be verified."""


class CarrierNumberNotOwnedError(CarrierVerificationError):
    """The carrier account does not own the requested number."""


@dataclass(frozen=True)
class TwilioCredentials:
    account_sid: str
    auth_token: str
    source: str = "workspace"
    connection_id: str | None = None
    workspace_id: str | None = None


@dataclass(frozen=True)
class TwilioAccountInfo:
    account_sid: str
    friendly_name: str
    status: str


@dataclass(frozen=True)
class TwilioNumberInfo:
    account_sid: str
    number_sid: str
    phone_number: str
    normalized_number: str
    friendly_name: str
    capabilities: dict[str, bool] = field(default_factory=dict)


@dataclass
class DialResult:
    provider_call_id: str
    from_number: str
    to_number: str
    account_sid: str = ""


def valid_twilio_account_sid(value: str) -> bool:
    return bool(_TWILIO_ACCOUNT_SID.fullmatch(value.strip()))


def canonical_twilio_number(value: str) -> str:
    """Return a proper E.164 number for Twilio API filters and TwiML.

    ``normalize_phone`` is a US-focused dedup helper that strips a leading
    country code for 11-digit numbers, so it must never be used to build an
    E.164 string. This preserves an explicit ``+``, adds ``+1`` to bare
    ten-digit US numbers, and otherwise prefixes the digits with ``+``.
    """

    raw = (value or "").strip()
    digits = re.sub(r"\D", "", raw)
    if not digits:
        return ""
    if raw.startswith("+"):
        return f"+{digits}"
    if len(digits) == 10:
        return f"+1{digits}"
    return f"+{digits}"


def twilio_signature(auth_token: str, url: str, params: dict[str, str]) -> str:
    """Return the Twilio ``X-Twilio-Signature`` value for a form request.

    This matches ``twilio.request_validator.RequestValidator.compute_signature``
    from twilio-python 9.x and therefore covers Twilio's documented encoding of
    the full URL, including any query string.
    """

    payload = url + "".join(
        f"{key}{params[key] if params[key] is not None else ''}"
        for key in sorted(params)
    )
    digest = hmac.new(
        auth_token.encode("utf-8"), payload.encode("utf-8"), hashlib.sha1
    ).digest()
    return base64.b64encode(digest).decode("ascii")


def validate_twilio_signature(
    auth_token: str, url: str, params: dict[str, str], signature: str
) -> bool:
    if not auth_token or not signature:
        return False
    return hmac.compare_digest(signature, twilio_signature(auth_token, url, params))


def twilio_callback_url(request) -> str:
    """Reconstruct the exact public URL Twilio signed.

    Configured public origin settings are authoritative. Production refuses to
    infer the URL from the internal request host. Development falls back to the
    ASGI URL for deterministic local tests.
    """

    settings = get_settings()
    base = settings.telephony_canonical_base_url
    query = request.url.query
    suffix = f"?{query}" if query else ""
    if base:
        return f"{base}{request.url.path}{suffix}"
    if settings.is_production:
        raise CarrierUnavailableError(
            "Set ONEONE_TELEPHONY_PUBLIC_BASE_URL to the exact public URL Twilio calls"
        )
    # Development/test fallback: the ASGI URL already carries the query string.
    return str(request.url)


def _webhook_base() -> str:
    settings = get_settings()
    base = settings.telephony_canonical_base_url
    if not base:
        raise CarrierUnavailableError(
            "Set ONEONE_TELEPHONY_PUBLIC_BASE_URL (or the legacy "
            "ONEONE_TELEPHONY_WEBHOOK_BASE_URL) to the public media/status "
            "gateway URL before placing calls."
        )
    return base


def _twilio_client(timeout: float | None = None) -> httpx.Client:
    settings = get_settings()
    return httpx.Client(
        timeout=timeout or settings.twilio_request_timeout_seconds,
        follow_redirects=False,
        trust_env=False,
    )


def _twilio_get(
    client: httpx.Client,
    *,
    account_sid: str,
    auth_token: str,
    path: str,
    params: dict[str, str] | None = None,
) -> dict:
    url = f"{_TWILIO_API}/Accounts/{quote(account_sid, safe='')}{path}"
    try:
        response = client.get(url, auth=(account_sid, auth_token), params=params)
    except (httpx.TimeoutException, httpx.TransportError) as exc:
        raise CarrierVerificationError(
            "Twilio did not answer the verification request"
        ) from exc
    if response.status_code in {401, 403}:
        raise CarrierAuthenticationError("Twilio rejected the account credentials")
    if response.status_code >= 400:
        raise CarrierVerificationError(
            f"Twilio rejected the verification request (HTTP {response.status_code})"
        )
    try:
        body = response.json()
    except ValueError as exc:
        raise CarrierVerificationError("Twilio returned an invalid verification response") from exc
    if not isinstance(body, dict):
        raise CarrierVerificationError("Twilio returned an invalid verification response")
    return body


def verify_twilio_account(
    account_sid: str,
    auth_token: str,
    *,
    client: httpx.Client | None = None,
) -> TwilioAccountInfo:
    """Confirm the account SID and token through Twilio's REST API."""

    account_sid = account_sid.strip()
    if not valid_twilio_account_sid(account_sid):
        raise CarrierAuthenticationError("Twilio account SID is invalid")
    owned_client = client is None
    transport = client or _twilio_client()
    try:
        body = _twilio_get(
            transport,
            account_sid=account_sid,
            auth_token=auth_token,
            path=".json",
        )
    finally:
        if owned_client:
            transport.close()
    returned_sid = str(body.get("sid", ""))
    if returned_sid.lower() != account_sid.lower():
        raise CarrierVerificationError(
            "Twilio returned a different account SID than the one requested"
        )
    status = str(body.get("status", "")).strip().lower()
    if status != "active":
        raise CarrierAuthenticationError("Twilio account is not active")
    return TwilioAccountInfo(
        account_sid=account_sid,
        friendly_name=str(body.get("friendly_name", ""))[:200],
        status=status,
    )


def verify_twilio_number(
    account_sid: str,
    auth_token: str,
    *,
    number_sid: str | None = None,
    phone_number: str | None = None,
    client: httpx.Client | None = None,
) -> TwilioNumberInfo:
    """Confirm the Twilio account owns the number and that voice is enabled."""

    account_sid = account_sid.strip()
    number_sid = (number_sid or "").strip()
    expected = normalize_phone(phone_number or "")
    if not number_sid and not expected:
        raise CarrierVerificationError("A Twilio number SID or phone number is required")
    owned_client = client is None
    transport = client or _twilio_client()
    try:
        if number_sid:
            body = _twilio_get(
                transport,
                account_sid=account_sid,
                auth_token=auth_token,
                path=f"/IncomingPhoneNumbers/{quote(number_sid, safe='')}.json",
            )
            rows = [body]
        else:
            body = _twilio_get(
                transport,
                account_sid=account_sid,
                auth_token=auth_token,
                path="/IncomingPhoneNumbers.json",
                params={"PhoneNumber": canonical_twilio_number(phone_number or "")},
            )
            rows = body.get("incoming_phone_numbers", [])
    finally:
        if owned_client:
            transport.close()

    if not isinstance(rows, list) or not rows:
        raise CarrierNumberNotOwnedError("The Twilio account does not own this number")
    if len(rows) > 1:
        raise CarrierVerificationError("Twilio returned ambiguous number ownership")
    row = rows[0]
    if not isinstance(row, dict):
        raise CarrierVerificationError("Twilio returned an invalid number response")
    returned_account = str(row.get("account_sid", ""))
    if returned_account.lower() != account_sid.lower():
        raise CarrierVerificationError("Twilio number belongs to a different account")
    returned_number = str(row.get("phone_number", ""))
    normalized = normalize_phone(returned_number)
    if expected and normalized != expected:
        raise CarrierVerificationError("Twilio returned a different phone number")
    capabilities = row.get("capabilities") or {}
    if not isinstance(capabilities, dict) or not capabilities.get("voice"):
        raise CarrierNumberNotOwnedError("The Twilio number does not support voice")
    returned_sid = str(row.get("sid", ""))
    if not returned_sid:
        raise CarrierVerificationError("Twilio returned a number without a SID")
    return TwilioNumberInfo(
        account_sid=account_sid,
        number_sid=returned_sid,
        phone_number=returned_number,
        normalized_number=normalized,
        friendly_name=str(row.get("friendly_name", ""))[:200],
        capabilities={
            key: bool(value) for key, value in capabilities.items() if isinstance(key, str)
        },
    )


def installation_twilio_credentials() -> TwilioCredentials | None:
    """Return explicitly enabled installation-level Twilio credentials.

    This is a migration compatibility path, not normal workspace ownership.
    """

    settings = get_settings()
    if not settings.allow_installation_twilio:
        return None
    if not settings.twilio_configured:
        return None
    return TwilioCredentials(
        account_sid=settings.twilio_account_sid.strip(),
        auth_token=settings.twilio_auth_token,
        source="installation",
    )


def _twilio_dial_rejection(response: httpx.Response) -> CarrierRequestError:
    # 20005 confirms an inactive account (which can include billing).
    # 401 means invalid/missing credentials. A bare 403 can instead be
    # destination-specific, so require Twilio's typed permission-denial code.
    status = response.status_code
    code = None
    if status in {400, 401, 402, 403}:
        try:
            body = response.json()
        except ValueError:
            body = None
        if isinstance(body, dict) and type(body.get("code")) is int:
            code = body["code"]
    if code == 20005:
        return CarrierAccountRejectedError("carrier_account_inactive")
    if status == 401 or (status == 403 and code == 20003):
        return CarrierAccountRejectedError("carrier_authentication")
    return CarrierRequestError(f"Twilio rejected the dial request (HTTP {status})")


def _twilio_dial(
    number: PhoneNumber,
    to_number: str,
    credentials: TwilioCredentials | None,
    call_id: str | None,
) -> DialResult:
    settings = get_settings()
    credentials = credentials or installation_twilio_credentials()
    if credentials is None:
        raise CarrierUnavailableError(
            "Twilio is not verified for this workspace. Connect a workspace "
            "Twilio account and verify the number before dialing."
        )
    base = _webhook_base()
    voice_url = settings.telephony_voice_url.strip()
    if not voice_url:
        # Default to the built-in carrier media TwiML endpoint, which starts a
        # Twilio Media Stream bound to this call's admitted runtime session.
        voice_url = f"{base}/api/v1/telephony/twilio/voice"
        if call_id:
            voice_url = f"{voice_url}?{urlencode({'call_id': call_id})}"
    status_url = f"{base}/api/v1/telephony/twilio/status"
    if call_id:
        status_url = f"{status_url}?{urlencode({'call_id': call_id})}"
    # HTTPX expects a form mapping; list-valued fields become repeated keys.
    payload = {
        "To": to_number,
        "From": number.number,
        "Url": voice_url,
        "StatusCallback": status_url,
        "StatusCallbackMethod": "POST",
        "StatusCallbackEvent": ["initiated", "ringing", "answered", "completed"],
    }
    try:
        with _twilio_client() as client:
            response = client.post(
                f"{_TWILIO_API}/Accounts/{quote(credentials.account_sid, safe='')}/Calls.json",
                data=payload,
                auth=(credentials.account_sid, credentials.auth_token),
            )
    except (httpx.TimeoutException, httpx.TransportError) as exc:
        raise CarrierAmbiguousError(
            "Twilio did not answer the dial request; the call may have been placed"
        ) from exc
    if response.status_code >= 500:
        raise CarrierAmbiguousError(
            f"Twilio dial request failed with HTTP {response.status_code}; "
            "the call may have been placed"
        )
    if response.status_code >= 400:
        raise _twilio_dial_rejection(response)
    try:
        body = response.json()
    except ValueError as exc:
        raise CarrierAmbiguousError(
            "Twilio returned an unreadable dial response; the call may have been placed"
        ) from exc
    provider_call_id = str(body.get("sid", "")) if isinstance(body, dict) else ""
    if not provider_call_id:
        raise CarrierAmbiguousError(
            "Twilio returned no call SID; the call may have been placed"
        )
    returned_account = str(body.get("account_sid", ""))
    if returned_account and returned_account.lower() != credentials.account_sid.lower():
        raise CarrierRequestError("Twilio returned a call for a different account")
    return DialResult(
        provider_call_id=provider_call_id,
        from_number=number.number,
        to_number=to_number,
        account_sid=credentials.account_sid,
    )


def _telnyx_dial(
    number: PhoneNumber,
    to_number: str,
    agent_id: str | None,
    call_id: str | None,
) -> DialResult:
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
    webhook_url = f"{base}/api/v1/telephony/telnyx/events"
    if call_id:
        webhook_url = f"{webhook_url}?{urlencode({'call_id': call_id})}"
    payload = {
        "connection_id": connection_id,
        "to": to_number,
        "from": number.number,
        "webhook_url": webhook_url,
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
            timeout=settings.twilio_request_timeout_seconds,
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
    number: PhoneNumber,
    to_number: str,
    *,
    agent_id: str | None = None,
    credentials: TwilioCredentials | None = None,
    call_id: str | None = None,
) -> DialResult:
    to_number = to_number.strip()
    if not normalize_phone(to_number):
        raise CarrierUnavailableError("A valid destination number is required")
    if number.status != "active":
        raise CarrierUnavailableError("The selected phone number is not active")
    if number.provider == "Twilio":
        return _twilio_dial(number, to_number, credentials, call_id)
    if number.provider == "Telnyx":
        return _telnyx_dial(number, to_number, agent_id, call_id)
    raise CarrierUnavailableError(
        "SIP trunk dialing requires a configured media gateway. Use Twilio or Telnyx."
    )
