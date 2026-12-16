"""Minimal text inference against a registered public Chat Completions preset."""

import asyncio
import json
import re

import httpx

from app.provider_network import AsyncPublicProviderTransport

_DEADLINE_SECONDS = 8.0
_MAX_RESPONSE_BYTES = 16_384
_MAX_TOKENS = 64
_SNAPSHOT_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


class ProviderProbeError(Exception):
    """Only application-owned, nonsecret fields can reach the API response."""

    def __init__(self, status: int, code: str, message: str, *, retry_after: int | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.retry_after = retry_after


def _invalid_response() -> ProviderProbeError:
    return ProviderProbeError(
        502,
        "provider_invalid_response",
        "The provider did not return a complete text reply for the requested model.",
    )


def _unavailable() -> ProviderProbeError:
    return ProviderProbeError(
        502, "provider_unavailable", "The provider could not complete the verification request."
    )


def _timeout() -> ProviderProbeError:
    return ProviderProbeError(504, "provider_timeout", "The provider did not respond in time.")


def _require_success(response: httpx.Response) -> None:
    status = response.status_code
    if status == 200:
        return
    if status in {401, 403}:
        raise ProviderProbeError(
            422, "provider_auth_rejected", "The provider denied this key or its model access."
        )
    if status in {400, 404, 422}:
        raise ProviderProbeError(
            422, "provider_model_unavailable", "The provider did not accept this text model."
        )
    if status in {402, 429}:
        retry = response.headers.get("Retry-After", "").strip()
        seconds = int(retry) if re.fullmatch(r"[0-9]{1,3}", retry) else 0
        raise ProviderProbeError(
            429,
            "provider_rate_limited",
            "The provider reported a usage limit. Check the provider quota and try again.",
            retry_after=min(seconds, 300) if seconds else None,
        )
    if status in {408, 504}:
        raise _timeout()
    raise _unavailable()


def _require_text_response(body: bytearray, requested_model: str, *, aliases: bool) -> None:
    try:
        payload = json.loads(body)
        delivered_model = payload["model"]
        choice = payload["choices"][0]
        message = choice["message"]
        content = message["content"]
        if not isinstance(delivered_model, str):
            raise _invalid_response()
        suffix = delivered_model.removeprefix(f"{requested_model}-")
        # OpenAI may return the dated snapshot behind a requested model alias.
        # Do not accept unrelated model substitutions or arbitrary prefixes.
        same_model = delivered_model == requested_model or (
            aliases and suffix != delivered_model and _SNAPSHOT_DATE.fullmatch(suffix) is not None
        )
        if (
            not same_model
            or choice.get("finish_reason") != "stop"
            or message.get("role") != "assistant"
            or message.get("refusal")
            or message.get("tool_calls")
            or message.get("function_call")
            or not isinstance(content, str)
            or not content.strip()
        ):
            raise _invalid_response()
    except (IndexError, KeyError, TypeError, ValueError, RecursionError):
        raise _invalid_response() from None


async def probe_chat_completion(
    endpoint: str, model: str, api_key: str, *, aliases: bool = False
) -> None:
    """Use one synthetic non-streaming request, without data, tools, or retries."""
    try:
        # Bounds DNS pinning, connection, response headers and the entire body.
        # Individual HTTPX idle timeouts alone do not bound a slowly sent reply.
        async with asyncio.timeout(_DEADLINE_SECONDS):
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(5.0),
                follow_redirects=False,
                trust_env=False,
                transport=AsyncPublicProviderTransport(),
            ) as client:
                async with client.stream(
                    "POST",
                    f"{endpoint}/chat/completions",
                    headers={
                        "Authorization": f"Bearer {api_key}",
                        "Accept": "application/json",
                        "Accept-Encoding": "identity",
                    },
                    json={
                        "model": model,
                        "messages": [{"role": "user", "content": "Reply with the word ready."}],
                        "temperature": 0.2,
                        "max_tokens": _MAX_TOKENS,
                        "stream": False,
                    },
                ) as response:
                    _require_success(response)
                    content_type = response.headers.get("Content-Type", "").split(";", 1)[0]
                    if (
                        content_type.strip().lower() != "application/json"
                        or response.headers.get("Content-Encoding", "identity").lower()
                        != "identity"
                    ):
                        raise _invalid_response()
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(body) + len(chunk) > _MAX_RESPONSE_BYTES:
                            raise _invalid_response()
                        body.extend(chunk)
                    _require_text_response(body, model, aliases=aliases)
    except (TimeoutError, httpx.TimeoutException):
        raise _timeout() from None
    except (httpx.HTTPError, ValueError):
        raise _unavailable() from None
