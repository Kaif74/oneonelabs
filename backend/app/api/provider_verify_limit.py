"""Bound the secret-bearing verify request before FastAPI parses its JSON body."""

import asyncio
from collections.abc import Awaitable, Callable

from fastapi import Request, Response
from fastapi.routing import APIRoute
from starlette.requests import ClientDisconnect
from starlette.responses import JSONResponse
from starlette.types import Message

# Includes overhead and JSON escaping for the maximum-length allowed fields.
MAX_VERIFY_REQUEST_BYTES = 32_768
_READ_TIMEOUT_SECONDS = 8


def _problem(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"detail": {"code": code, "message": message}},
        headers={"Cache-Control": "no-store"},
    )


def _too_large() -> JSONResponse:
    return _problem(413, "verification_request_too_large", "The provider request is too large.")


class VerifyConnectionBodyLimitRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        handler = super().get_route_handler()

        async def limit_body(request: Request) -> Response:
            declared = request.headers.get("content-length", "").lstrip("0")
            if (
                declared.isascii()
                and declared.isdigit()
                and (
                    len(declared) > len(str(MAX_VERIFY_REQUEST_BYTES))
                    or int(declared) > MAX_VERIFY_REQUEST_BYTES
                )
            ):
                return _too_large()

            # FastAPI reads/parses a body before running its dependencies. Do not
            # assume a supplied Content-Length describes the actual ASGI stream.
            buffer = bytearray()
            try:
                async with asyncio.timeout(_READ_TIMEOUT_SECONDS):
                    async for chunk in request.stream():
                        if len(buffer) + len(chunk) > MAX_VERIFY_REQUEST_BYTES:
                            return _too_large()
                        buffer.extend(chunk)
            except ClientDisconnect:
                return _problem(
                    400, "verification_interrupted", "The provider request was interrupted."
                )
            except TimeoutError:
                return _problem(
                    408, "verification_request_timeout", "The provider request took too long."
                )

            body: bytes | None = bytes(buffer)
            del buffer

            async def receive() -> Message:
                nonlocal body
                if body is not None:
                    payload, body = body, None
                    return {"type": "http.request", "body": payload, "more_body": False}
                return await request.receive()

            return await handler(Request(request.scope, receive=receive))

        return limit_body
