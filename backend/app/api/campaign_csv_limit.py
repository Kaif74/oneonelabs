"""Bound mapped campaign CSV uploads before parsing multipart data."""

from collections.abc import Awaitable, Callable

from fastapi import Request, Response, status
from fastapi.routing import APIRoute
from starlette.requests import ClientDisconnect
from starlette.responses import JSONResponse
from starlette.types import Message

from app.campaign_import_preview import MAX_CSV_BYTES

MAX_PREVIEW_REQUEST_BYTES = MAX_CSV_BYTES
_NO_STORE = {"Cache-Control": "no-store"}


def _too_large(operation: str) -> Response:
    return JSONResponse(
        status_code=status.HTTP_413_CONTENT_TOO_LARGE,
        content={"detail": f"The CSV {operation} request is too large"},
        headers=_NO_STORE,
    )


class CsvPreviewBodyLimitRoute(APIRoute):
    operation = "preview"

    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        api_handler = super().get_route_handler()

        async def limit_body(request: Request) -> Response:
            declared = request.headers.get("content-length", "").lstrip("0")
            if (
                declared.isascii()
                and declared.isdigit()
                and (
                    len(declared) > len(str(MAX_PREVIEW_REQUEST_BYTES))
                    or int(declared) > MAX_PREVIEW_REQUEST_BYTES
                )
            ):
                return _too_large(self.operation)

            # FastAPI parses/spools multipart before it calls an endpoint or
            # its dependencies. Only pass a verified bounded body to it.
            buffer = bytearray()
            try:
                async for chunk in request.stream():
                    if len(buffer) + len(chunk) > MAX_PREVIEW_REQUEST_BYTES:
                        return _too_large(self.operation)
                    buffer.extend(chunk)
            except ClientDisconnect:
                return JSONResponse(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    content={"detail": f"The CSV {self.operation} upload was interrupted"},
                    headers=_NO_STORE,
                )

            payload: bytes | None = bytes(buffer)
            del buffer

            async def receive() -> Message:
                nonlocal payload
                if payload is not None:
                    message = {"type": "http.request", "body": payload, "more_body": False}
                    payload = None
                    return message
                return await request.receive()

            return await api_handler(Request(request.scope, receive=receive))

        return limit_body


class CsvMappedImportBodyLimitRoute(CsvPreviewBodyLimitRoute):
    operation = "mapped import"
