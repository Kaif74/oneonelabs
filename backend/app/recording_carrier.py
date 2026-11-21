"""Twilio call-recording REST client.

Only this module talks to the carrier recording endpoints. It uses the same
workspace-owned credentials as dialing, never follows redirects blindly, never
forwards Basic auth to a different host, and caps every download at a configured
byte limit. Errors are normalized so call execution can continue when recording
fails.
"""

from __future__ import annotations

from dataclasses import dataclass
from time import monotonic
from urllib.parse import quote, urlparse

import httpx

from app.carrier import (
    CarrierAmbiguousError,
    CarrierAuthenticationError,
    CarrierRequestError,
    CarrierUnavailableError,
    TwilioCredentials,
    _twilio_client,
)
from app.core.config import get_settings

_TWILIO_API = "https://api.twilio.com/2010-04-01"
_ALLOWED_REDIRECT_SUFFIXES = (
    ".twilio.com",
    ".twiliocdn.com",
    ".amazonaws.com",
    ".cloudfront.net",
)


class RecordingNotFoundError(CarrierRequestError):
    """The carrier no longer has this recording."""


@dataclass(frozen=True)
class RecordingStartResult:
    recording_sid: str
    status: str
    channels: str
    source: str
    track: str
    duration_sec: int
    account_sid: str


def _safe_call_sid(call_sid: str) -> str:
    value = (call_sid or "").strip()
    if not value or len(value) > 120:
        raise CarrierUnavailableError("A carrier call SID is required to start recording")
    return value


def _safe_recording_sid(recording_sid: str) -> str:
    value = (recording_sid or "").strip()
    if not value or len(value) > 64:
        raise CarrierUnavailableError("A carrier recording SID is required")
    return value


def start_call_recording(
    credentials: TwilioCredentials,
    call_sid: str,
    *,
    status_callback_url: str,
    client: httpx.Client | None = None,
) -> RecordingStartResult:
    """Request dual-channel recording for an answered call.

    A 5xx or transport failure is ambiguous: the recording may have started.
    Callers must not issue a second start; they reconcile from callbacks.
    """

    settings = get_settings()
    call = _safe_call_sid(call_sid)
    payload = {
        "RecordingStatusCallback": status_callback_url,
        "RecordingStatusCallbackMethod": "POST",
        "RecordingStatusCallbackEvent": ["in-progress", "completed", "absent"],
        "RecordingChannels": "dual",
        "RecordingTrack": "both",
        "RecordingFormat": "mp3",
    }
    owns_client = client is None
    active = client or _twilio_client(settings.recording_download_timeout_seconds)
    try:
        try:
            response = active.post(
                f"{_TWILIO_API}/Accounts/{quote(credentials.account_sid, safe='')}"
                f"/Calls/{quote(call, safe='')}/Recordings.json",
                data=payload,
                auth=(credentials.account_sid, credentials.auth_token),
            )
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise CarrierAmbiguousError(
                "Twilio did not answer the recording start request; recording may have started"
            ) from exc
        if response.status_code in {401, 403}:
            raise CarrierAuthenticationError("Twilio rejected recording credentials")
        if response.status_code >= 500:
            raise CarrierAmbiguousError(
                f"Twilio recording start failed with HTTP {response.status_code}; "
                "recording may have started"
            )
        if response.status_code >= 400:
            raise CarrierRequestError(
                f"Twilio rejected the recording start (HTTP {response.status_code})"
            )
        try:
            body = response.json()
        except ValueError as exc:
            raise CarrierAmbiguousError(
                "Twilio returned an unreadable recording response; recording may have started"
            ) from exc
        if not isinstance(body, dict):
            raise CarrierAmbiguousError(
                "Twilio returned an invalid recording response; recording may have started"
            )
        recording_sid = str(body.get("sid", "")).strip()
        if not recording_sid:
            raise CarrierAmbiguousError(
                "Twilio returned no recording SID; recording may have started"
            )
        returned_account = str(body.get("account_sid", "")).strip()
        if returned_account and returned_account.lower() != credentials.account_sid.lower():
            raise CarrierRequestError("Twilio returned a recording for a different account")
        duration = body.get("duration", 0)
        try:
            duration_sec = max(0, int(duration or 0))
        except (TypeError, ValueError):
            duration_sec = 0
        return RecordingStartResult(
            recording_sid=recording_sid,
            status=str(body.get("status", "") or ""),
            channels=str(body.get("channels", "dual") or "dual"),
            source=str(body.get("source", "") or ""),
            track=str(body.get("track", "both") or "both"),
            duration_sec=duration_sec,
            account_sid=returned_account or credentials.account_sid,
        )
    finally:
        if owns_client:
            active.close()


def recording_media_url(account_sid: str, recording_sid: str, *, media_format: str = "mp3") -> str:
    account = (account_sid or "").strip()
    recording = _safe_recording_sid(recording_sid)
    if not account or len(account) > 64:
        raise CarrierUnavailableError("A carrier account SID is required")
    extension = "mp3" if media_format != "wav" else "wav"
    return (
        f"{_TWILIO_API}/Accounts/{quote(account, safe='')}"
        f"/Recordings/{quote(recording, safe='')}.{extension}"
    )


def _redirect_allowed(url: str) -> bool:
    parsed = urlparse(url)
    if parsed.scheme != "https":
        return False
    host = (parsed.hostname or "").lower()
    if host == "twilio.com" or host == "api.twilio.com":
        return True
    return any(host.endswith(suffix) for suffix in _ALLOWED_REDIRECT_SUFFIXES)


def download_recording(
    credentials: TwilioCredentials,
    recording_sid: str,
    *,
    media_format: str = "mp3",
    max_bytes: int | None = None,
    timeout_seconds: float | None = None,
    max_redirects: int | None = None,
    client: httpx.Client | None = None,
) -> bytes:
    """Download one recording with bounded size, time, and safe redirects.

    Redirects are followed manually. Basic auth is attached only to the initial
    Twilio API host; a redirect to a CDN or object store is fetched without
    credentials. Any non-Twilio/cloud-storage destination is refused.
    """

    settings = get_settings()
    limit = max_bytes or settings.recording_max_bytes
    timeout = timeout_seconds or settings.recording_download_timeout_seconds
    redirects_left = (
        settings.recording_download_redirects if max_redirects is None else max_redirects
    )
    url = recording_media_url(credentials.account_sid, recording_sid, media_format=media_format)
    owns_client = client is None
    active = client or httpx.Client(timeout=timeout, follow_redirects=False, trust_env=False)
    deadline = monotonic() + timeout
    try:
        while True:
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise CarrierRequestError("Recording download exceeded its time budget")
            host = (urlparse(url).hostname or "").lower()
            use_auth = host == "api.twilio.com"
            try:
                with active.stream(
                    "GET",
                    url,
                    auth=(credentials.account_sid, credentials.auth_token) if use_auth else None,
                    timeout=remaining,
                ) as response:
                    if response.status_code in {301, 302, 303, 307, 308}:
                        location = response.headers.get("location", "")
                        if not location:
                            raise CarrierRequestError(
                                "Twilio recording download redirected without a location"
                            )
                        if redirects_left <= 0:
                            raise CarrierRequestError(
                                "Twilio recording download exceeded the redirect limit"
                            )
                        if not _redirect_allowed(location):
                            raise CarrierRequestError(
                                "Twilio recording download redirected to a disallowed host"
                            )
                        url = location
                        redirects_left -= 1
                        continue
                    if response.status_code in {401, 403}:
                        raise CarrierAuthenticationError(
                            "Twilio rejected recording download credentials"
                        )
                    if response.status_code == 404:
                        raise RecordingNotFoundError("Twilio recording is no longer available")
                    if response.status_code >= 400:
                        raise CarrierRequestError(
                            f"Twilio recording download failed (HTTP {response.status_code})"
                        )
                    declared = response.headers.get("content-length", "")
                    if declared.isdigit() and int(declared) > limit:
                        raise CarrierRequestError("Recording exceeds the configured size limit")
                    chunks: list[bytes] = []
                    total = 0
                    for chunk in response.iter_bytes():
                        if monotonic() >= deadline:
                            raise CarrierRequestError("Recording download exceeded its time budget")
                        total += len(chunk)
                        if total > limit:
                            raise CarrierRequestError("Recording exceeds the configured size limit")
                        chunks.append(chunk)
                    if total == 0:
                        raise CarrierRequestError("Twilio returned an empty recording")
                    return b"".join(chunks)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                raise CarrierRequestError("Twilio recording download did not complete") from exc
    finally:
        if owns_client:
            active.close()


def stop_call_recording(
    credentials: TwilioCredentials,
    call_sid: str,
    recording_sid: str = "Twilio.CURRENT",
    *,
    client: httpx.Client | None = None,
) -> bool:
    """Stop active capture before deleting media. Completed/missing is safe."""
    call = _safe_call_sid(call_sid)
    recording = _safe_recording_sid(recording_sid)
    owns_client = client is None
    active = client or _twilio_client(get_settings().recording_download_timeout_seconds)
    resource = f"{_TWILIO_API}/Accounts/{quote(credentials.account_sid, safe='')}"
    auth = (credentials.account_sid, credentials.auth_token)
    try:
        response = active.post(
            f"{resource}/Calls/{quote(call, safe='')}/Recordings/{quote(recording, safe='')}.json",
            data={"Status": "stopped"},
            auth=auth,
        )
        if response.status_code == 404:
            return False
        if response.status_code in {401, 403}:
            raise CarrierAuthenticationError("Twilio rejected recording stop credentials")
        if response.status_code == 400 and recording != "Twilio.CURRENT":
            state = active.get(f"{resource}/Recordings/{quote(recording, safe='')}.json", auth=auth)
            if state.status_code == 404:
                return False
            if state.status_code == 200 and state.json().get("status") in {
                "completed",
                "processing",
                "absent",
                "stopped",
            }:
                return False
        if response.status_code >= 300:
            raise CarrierRequestError("Twilio did not confirm recording stop")
        return True
    except (httpx.TimeoutException, httpx.TransportError, ValueError) as exc:
        raise CarrierRequestError("Twilio recording stop did not complete") from exc
    finally:
        if owns_client:
            active.close()


def delete_call_recording(
    credentials: TwilioCredentials,
    recording_sid: str,
    *,
    client: httpx.Client | None = None,
) -> bool:
    """Delete the provider copy. A missing recording is already deleted."""

    settings = get_settings()
    recording = _safe_recording_sid(recording_sid)
    owns_client = client is None
    active = client or _twilio_client(settings.recording_download_timeout_seconds)
    try:
        try:
            response = active.delete(
                f"{_TWILIO_API}/Accounts/{quote(credentials.account_sid, safe='')}"
                f"/Recordings/{quote(recording, safe='')}.json",
                auth=(credentials.account_sid, credentials.auth_token),
            )
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise CarrierRequestError("Twilio recording delete did not complete") from exc
        if response.status_code in {401, 403}:
            raise CarrierAuthenticationError("Twilio rejected recording delete credentials")
        if response.status_code == 404:
            return False
        if response.status_code >= 400:
            raise CarrierRequestError(
                f"Twilio recording delete failed (HTTP {response.status_code})"
            )
        return True
    finally:
        if owns_client:
            active.close()
