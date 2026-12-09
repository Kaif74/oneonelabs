import hmac
import logging
import os
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.engine import Engine
from starlette.middleware.base import BaseHTTPMiddleware

from app.api.router import api_router, embed_router, meta_router
from app.api.routes.installation import InstallationSetupApiError
from app.api.routes.license import LicenseApiError
from app.core.config import get_settings
from app.core.db import get_engine, init_db
from app.embeddings import (
    EmbeddingProviderError,
    EmbeddingUnavailableError,
    warm_embedding_model,
)
from app.licensing.admission import LicenseAdmissionError
from app.logging_setup import configure_logging
from app.observability import record_request, render_metrics
from app.telemetry import configure_telemetry, shutdown_telemetry

logger = logging.getLogger("oneone.api")
_REQUEST_ID = "X-Request-ID"
_MAX_BODY_BYTES = 10 * 1024 * 1024
_UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def _route_label(request: Request) -> str:
    """Return the matched route template so metrics stay low-cardinality."""
    route = request.scope.get("route")
    path = getattr(route, "path", None)
    return path if isinstance(path, str) and path else "unmatched"


@asynccontextmanager
async def lifespan(_: FastAPI):
    try:
        init_db()
        if get_settings().embedding_warmup:
            try:
                if warm_embedding_model():
                    logger.info("Local embedding model loaded")
            except Exception as exc:  # noqa: BLE001 - explicit local configuration is fatal
                logger.error("Local embedding model warmup failed: %s", type(exc).__name__)
                raise
        yield
    finally:
        shutdown_telemetry(timeout_seconds=get_settings().otel_export_timeout_seconds)


class ProductionMiddleware(BaseHTTPMiddleware):
    """Request ids, origin checks, body limits, and security headers."""

    async def dispatch(self, request: Request, call_next):  # type: ignore[no-untyped-def]
        settings = get_settings()
        request_id = request.headers.get(_REQUEST_ID) or uuid.uuid4().hex
        request.state.request_id = request_id
        started = time.perf_counter()

        public_path = request.url.path.startswith(
            f"{settings.api_prefix}/public/"
        ) or request.url.path.startswith("/embed/")
        if request.method in _UNSAFE_METHODS and not public_path:
            origin = request.headers.get("origin")
            if origin and origin.rstrip("/") not in settings.cors_origin_list:
                return JSONResponse(
                    status_code=status.HTTP_403_FORBIDDEN,
                    content={"detail": "Origin is not allowed"},
                    headers={_REQUEST_ID: request_id},
                )

        content_length = request.headers.get("content-length")
        if content_length and content_length.isdigit() and int(content_length) > _MAX_BODY_BYTES:
            return JSONResponse(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                content={"detail": "Request body is too large"},
                headers={_REQUEST_ID: request_id},
            )

        try:
            response = await call_next(request)
        except Exception:
            logger.exception("Unhandled request failure request_id=%s", request_id)
            record_request(
                method=request.method,
                route=_route_label(request),
                status_code=500,
                duration_seconds=time.perf_counter() - started,
            )
            return JSONResponse(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                content={"detail": "Internal server error", "request_id": request_id},
                headers={_REQUEST_ID: request_id},
            )

        response.headers[_REQUEST_ID] = request_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        if not request.url.path.startswith("/embed/"):
            # Embed pages use CSP frame-ancestors to allow the configured sites.
            response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Permissions-Policy"] = "camera=(), geolocation=(), microphone=(self)"
        response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
        if settings.is_production:
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        elapsed_ms = (time.perf_counter() - started) * 1000
        logger.info(
            "%s %s -> %s %.1fms request_id=%s",
            request.method,
            request.url.path,
            response.status_code,
            elapsed_ms,
            request_id,
        )
        record_request(
            method=request.method,
            route=_route_label(request),
            status_code=response.status_code,
            duration_seconds=elapsed_ms / 1000,
        )
        return response


def create_app(*, init_storage: bool = True, engine: Engine | None = None) -> FastAPI:
    settings = get_settings()
    version = settings.build_version or "0.1.0"
    configure_logging(
        service_name="oneone-api",
        level=settings.log_level,
        environment=settings.environment,
        version=version,
    )
    configure_telemetry(
        service_name=settings.otel_service_name or "oneone-api",
        environment=settings.environment,
        version=version,
        instance_id=str(os.getpid()),
        settings=settings,
    )
    if settings.is_production and not settings.license_admin_emails:
        logger.warning(
            "ONEONE_LICENSE_ADMIN_EMAILS is empty in production; installation "
            "license administration will fail closed until a deployment "
            "administrator is designated with a first-owner /setup claim or the "
            "allowlist is set"
        )

    app = FastAPI(
        title=settings.app_name,
        version="1.0.0",
        description="Production API for OneOne Labs voice and chat agents.",
        lifespan=lifespan if init_storage else None,
    )
    app.state.engine = engine or get_engine()

    @app.exception_handler(RequestValidationError)
    async def validation_error(_request: Request, exc: RequestValidationError):
        # Pydantic's default error includes raw input, which can contain customer keys.
        return JSONResponse(
            status_code=422,
            content={
                "detail": [
                    {"loc": list(error["loc"]), "type": error["type"], "msg": error["msg"]}
                    for error in exc.errors()
                ]
            },
        )

    app.add_middleware(ProductionMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", _REQUEST_ID],
        expose_headers=[_REQUEST_ID],
        max_age=600,
    )
    if settings.allowed_hosts != ["*"]:
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.allowed_hosts)

    @app.get("/healthz", tags=["meta"])
    def healthz() -> JSONResponse:
        try:
            with app.state.engine.connect() as connection:
                connection.execute(text("SELECT 1"))
        except Exception:
            logger.exception("Health check failed")
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content={"status": "unhealthy", "database": "unavailable"},
            )
        return JSONResponse(
            content={
                "status": "ok",
                "database": "ok",
                "environment": settings.environment,
            }
        )

    @app.get("/metrics", include_in_schema=False)
    def metrics(request: Request) -> Response:
        current = get_settings()
        if current.metrics_token:
            authorization = request.headers.get("authorization", "")
            expected = f"Bearer {current.metrics_token}"
            if not hmac.compare_digest(authorization, expected):
                return Response(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    content="Unauthorized\n",
                    media_type="text/plain; charset=utf-8",
                    headers={"WWW-Authenticate": "Bearer"},
                )
        return Response(
            content=render_metrics(
                environment=current.environment,
                version=app.version,
            ),
            media_type="text/plain; version=0.0.4; charset=utf-8",
        )

    app.include_router(meta_router)
    app.include_router(embed_router)
    app.include_router(api_router, prefix=settings.api_prefix)

    @app.exception_handler(LicenseApiError)
    async def _license_error(_request: Request, exc: LicenseApiError):
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail, "code": exc.code},
            headers={"Cache-Control": "no-store"},
        )

    @app.exception_handler(InstallationSetupApiError)
    async def _installation_setup_error(
        _request: Request, exc: InstallationSetupApiError
    ):
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail, "code": exc.code},
            headers={"Cache-Control": "no-store"},
        )

    @app.exception_handler(LicenseAdmissionError)
    async def _license_admission_error(_request: Request, exc: LicenseAdmissionError):
        # Stable, actionable 403 for new AI sessions and outbound dials that are
        # not licensed. Never includes the signed entitlement.
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "detail": exc.detail,
                "code": exc.code,
                "reason": exc.reason,
                "retryable": exc.retryable,
            },
            headers={"Cache-Control": "no-store"},
        )

    @app.exception_handler(EmbeddingUnavailableError)
    async def _embedding_unavailable(_request: Request, exc: EmbeddingUnavailableError):
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"detail": str(exc)},
        )

    @app.exception_handler(EmbeddingProviderError)
    async def _embedding_failed(_request: Request, exc: EmbeddingProviderError):
        return JSONResponse(
            status_code=status.HTTP_502_BAD_GATEWAY,
            content={"detail": str(exc)},
        )

    return app


app = create_app()
