"""FastAPI surface for the separate licensing service.

Public endpoints are token-authenticated only; there is no browser session and
no CORS. Administrative endpoints require a separate bearer token. The service
never returns or logs activation tokens after issuance, token hashes, request
bodies, or key material.
"""

from __future__ import annotations

import hmac
import logging
import time
from collections import deque
from contextlib import asynccontextmanager
from threading import Lock
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from starlette.exceptions import HTTPException as StarletteHTTPException

from license_service.admin import installation_to_dict, pass_to_dict
from license_service.config import Settings, get_settings
from license_service.db import get_engine
from license_service.service import (
    IssuedPass,
    LicenseService,
    ServiceError,
)
from license_service.signing import Keyring, SigningConfigError, load_keyring

logger = logging.getLogger("oneone.licensing.api")

_NO_STORE = {"Cache-Control": "no-store"}


class ApiError(HTTPException):
    """HTTP error carrying a stable machine-readable code."""

    def __init__(self, status_code: int, code: str, detail: str):
        super().__init__(status_code=status_code, detail=detail)
        self.code = code


class ActivationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str = Field(min_length=8, max_length=512)
    installation_id: str = Field(min_length=6, max_length=64)
    request_id: str = Field(min_length=8, max_length=128)


class PassIssueRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    days: int
    note: str | None = Field(default=None, max_length=500)
    release: str | None = Field(default=None, max_length=64)
    issued_by: str | None = Field(default=None, max_length=128)


class RevokeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=1, max_length=500)


class RateLimiter:
    """In-process sliding-window limiter for activation attempts.

    Single-instance only; document that a multi-replica deployment relies on the
    edge proxy for global throttling. Tokens are 256-bit random values, so this
    only bounds abuse rather than protecting a guessable secret.
    """

    def __init__(self, limit: int, window_seconds: float = 60.0):
        self.limit = limit
        self.window = window_seconds
        self._hits: dict[str, deque[float]] = {}
        self._lock = Lock()

    def allow(self, key: str) -> bool:
        if self.limit <= 0:
            return True
        now = time.monotonic()
        cutoff = now - self.window
        with self._lock:
            if len(self._hits) > 4096:
                # Bound the table so spoofed/rotating client keys cannot grow it
                # without limit.
                self._hits = {
                    existing: hits
                    for existing, hits in self._hits.items()
                    if hits and hits[-1] >= cutoff
                }
            hits = self._hits.setdefault(key, deque())
            while hits and hits[0] < cutoff:
                hits.popleft()
            if len(hits) >= self.limit:
                return False
            hits.append(now)
            return True


def _settings_keyring(
    settings: Settings, keyring: Keyring | None
) -> tuple[Keyring | None, str | None]:
    if keyring is not None:
        return keyring, None
    if not settings.signing_keyring_file:
        return None, "signing keyring is not configured"
    try:
        return load_keyring(settings.signing_keyring_file, settings.active_kid), None
    except SigningConfigError:
        return None, "signing keyring is unavailable"


def create_app(
    settings: Settings | None = None,
    engine: Any | None = None,
    keyring: Keyring | None = None,
) -> FastAPI:
    current = settings or get_settings()

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        loaded, error = _settings_keyring(current, keyring)
        application.state.keyring = loaded
        application.state.keyring_error = error
        if error:
            logger.warning("Licensing signing key unavailable: %s", error)
        yield

    app = FastAPI(
        title=current.app_name,
        version="1.0.0",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.settings = current
    app.state.engine = engine or get_engine(current.database_url)
    app.state.keyring = keyring
    app.state.keyring_error = None
    limiter = RateLimiter(current.activation_rate_limit)

    def service_for(request: Request) -> LicenseService:
        state = request.app.state
        return LicenseService(
            settings=state.settings,
            keyring=state.keyring,
            engine=state.engine,
        )

    def _client_key(request: Request) -> str:
        return request.client.host if request.client else "unknown"

    @app.exception_handler(ServiceError)
    async def _service_error(_request: Request, exc: ServiceError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.message, "code": exc.code},
            headers=_NO_STORE,
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_request: Request, exc: StarletteHTTPException) -> JSONResponse:
        if isinstance(exc, ApiError):
            code = exc.code
        elif exc.status_code == 404:
            code = "not_found"
        elif exc.status_code == 401:
            code = "unauthorized"
        else:
            code = "http_error"
        detail = exc.detail if isinstance(exc.detail, str) else "Request failed"
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": detail, "code": code},
            headers=_NO_STORE,
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_request: Request, exc: RequestValidationError) -> JSONResponse:
        # Never echo submitted values: activation tokens can appear in input.
        return JSONResponse(
            status_code=422,
            content={
                "detail": [
                    {"loc": list(error.get("loc", ())), "type": error.get("type", "invalid")}
                    for error in exc.errors()
                ],
                "code": "invalid_request",
            },
            headers=_NO_STORE,
        )

    @app.middleware("http")
    async def _guard(request: Request, call_next):
        content_length = request.headers.get("content-length")
        if content_length and content_length.isdigit():
            if int(content_length) > current.max_request_bytes:
                return JSONResponse(
                    status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                    content={"detail": "Request body is too large", "code": "body_too_large"},
                    headers=_NO_STORE,
                )
        if request.url.path in {"/api/v1/activate", "/api/v1/renew"}:
            if not limiter.allow(_client_key(request)):
                return JSONResponse(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    content={
                        "detail": "Too many activation attempts; retry shortly",
                        "code": "rate_limited",
                    },
                    headers=_NO_STORE,
                )
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    def require_admin(request: Request) -> None:
        expected = current.admin_token.strip()
        if not expected:
            raise ApiError(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "admin_unconfigured",
                "The administrative API is not configured",
            )
        unauthorized = ApiError(
            status.HTTP_401_UNAUTHORIZED, "unauthorized", "Administrator token required"
        )
        header = request.headers.get("authorization", "")
        if not header.lower().startswith("bearer "):
            raise unauthorized
        supplied = header[7:].strip()
        if not hmac.compare_digest(supplied, expected):
            raise unauthorized

    @app.get("/healthz", tags=["meta"])
    def healthz(request: Request) -> JSONResponse:
        try:
            with request.app.state.engine.connect() as connection:
                connection.execute(text("SELECT 1"))
        except Exception:
            logger.exception("Licensing health check failed")
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content={"status": "unhealthy", "database": "unavailable"},
            )
        keyring_state: Keyring | None = request.app.state.keyring
        keyring_ok = keyring_state is not None
        if keyring_ok:
            try:
                keyring_state.active()
            except SigningConfigError:
                keyring_ok = False
        if not keyring_ok:
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content={"status": "unhealthy", "database": "ok", "keyring": "unavailable"},
            )
        return JSONResponse(
            content={
                "status": "ok",
                "database": "ok",
                "keyring": "ok",
                "environment": current.environment,
            }
        )

    @app.post("/api/v1/activate", tags=["licensing"])
    def activate(payload: ActivationRequest, request: Request) -> JSONResponse:
        result = service_for(request).activate(
            payload.token, payload.installation_id, payload.request_id
        )
        return JSONResponse(content=result.to_payload(), headers=_NO_STORE)

    @app.post("/api/v1/renew", tags=["licensing"])
    def renew(payload: ActivationRequest, request: Request) -> JSONResponse:
        result = service_for(request).renew(
            payload.token, payload.installation_id, payload.request_id
        )
        return JSONResponse(content=result.to_payload(), headers=_NO_STORE)

    @app.post("/admin/v1/passes", tags=["admin"], dependencies=[Depends(require_admin)])
    def issue_pass(payload: PassIssueRequest, request: Request) -> JSONResponse:
        issued: IssuedPass = service_for(request).issue_pass(
            payload.days,
            note=payload.note,
            release=payload.release,
            issued_by=payload.issued_by,
        )
        return JSONResponse(content=issued.to_payload(), headers=_NO_STORE)

    @app.get("/admin/v1/passes", tags=["admin"], dependencies=[Depends(require_admin)])
    def list_passes(
        request: Request,
        status_filter: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> JSONResponse:
        rows = service_for(request).list_passes(
            status=status_filter, limit=limit, offset=offset
        )
        return JSONResponse(content=[pass_to_dict(row) for row in rows], headers=_NO_STORE)

    @app.get(
        "/admin/v1/passes/{pass_id}", tags=["admin"], dependencies=[Depends(require_admin)]
    )
    def get_pass(pass_id: str, request: Request) -> JSONResponse:
        row = service_for(request).get_pass(pass_id)
        if row is None:
            raise ApiError(status.HTTP_404_NOT_FOUND, "pass_not_found", "Pass was not found")
        return JSONResponse(content=pass_to_dict(row), headers=_NO_STORE)

    @app.post(
        "/admin/v1/passes/{pass_id}/revoke",
        tags=["admin"],
        dependencies=[Depends(require_admin)],
    )
    def revoke_pass(pass_id: str, payload: RevokeRequest, request: Request) -> JSONResponse:
        row = service_for(request).revoke_pass(pass_id, payload.reason)
        return JSONResponse(content=pass_to_dict(row), headers=_NO_STORE)

    @app.get(
        "/admin/v1/installations/{installation_id}",
        tags=["admin"],
        dependencies=[Depends(require_admin)],
    )
    def get_installation(installation_id: str, request: Request) -> JSONResponse:
        service = service_for(request)
        row = service.get_installation(installation_id)
        if row is None:
            raise ApiError(
                status.HTTP_404_NOT_FOUND,
                "installation_not_found",
                "Installation was not found",
            )
        entitlement = (
            service.get_entitlement(row.current_entitlement_id)
            if row.current_entitlement_id
            else None
        )
        return JSONResponse(
            content=installation_to_dict(row, entitlement),
            headers=_NO_STORE,
        )

    return app


app = create_app()
