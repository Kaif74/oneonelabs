"""Read-only probes used by ``python -m app.diagnostics``.

Every probe has an explicit network/connect timeout and returns a small,
allowlisted details mapping. Probes never mutate customer records, never create
provider resources, and never print settings objects or connection URLs.
"""

from __future__ import annotations

import math
import os
import shutil
import socket
import threading
import time
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, func, inspect, or_
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import NullPool
from sqlmodel import Session, select

from app.core.config import get_settings
from app.diagnostics.identity import build_identity
from app.diagnostics.models import CheckStatus
from app.diagnostics.redaction import SecretRedactor, redact_dsn, sanitize_hostname
from app.limits import redis_client
from app.models import (
    CallRecording,
    CampaignAttempt,
    CampaignDispatchJob,
    RecordingJob,
    WebhookDeliveryJob,
)
from app.voice_registry import WORKERS_KEY

QUEUE_NAME = "knowledge"
VOICE_STALE_HEARTBEATS = 3
MIN_STORAGE_FREE_BYTES = 64 * 1024 * 1024
MAX_VOICE_WORKERS_REPORTED = 20
MAX_EXTERNAL_HOSTS = 20


@dataclass(frozen=True)
class ProbeResult:
    status: CheckStatus
    summary: str
    remediation: str | None = None
    details: dict[str, Any] = field(default_factory=dict)
    error: str | None = None


@dataclass(frozen=True)
class CheckSpec:
    id: str
    component: str
    title: str
    depends_on: tuple[str, ...]
    probe: Callable[[DiagnosticContext], ProbeResult]


@dataclass
class DiagnosticContext:
    settings: Any
    redactor: SecretRedactor
    timeout: float
    include_external: bool = False
    engine: Engine | None = None
    redis_factory: Callable[[str], Any] = redis_client
    celery_ping: Callable[[float], Any] | None = None
    migrations_dir: Path = field(
        default_factory=lambda: Path(__file__).resolve().parents[2] / "migrations"
    )
    now: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))


def _decode(value: Any) -> str:
    if isinstance(value, bytes):
        return value.decode(errors="replace")
    return str(value)


def _is_auth_error(exc: BaseException) -> bool:
    text = str(exc).lower()
    return any(
        marker in text
        for marker in (
            "authentication failed",
            "password authentication failed",
            "access denied",
            "invalid password",
            "permission denied",
            "role does not exist",
            "database does not exist",
        )
    )


def _is_unavailable_error(exc: BaseException) -> bool:
    if isinstance(exc, (socket.timeout, TimeoutError, ConnectionError)):
        return True
    text = str(exc).lower()
    return any(
        marker in text
        for marker in (
            "could not connect",
            "connection refused",
            "connection reset",
            "connection timed out",
            "timeout",
            "timed out",
            "name or service not known",
            "nodename nor servname",
            "temporary failure in name resolution",
            "network is unreachable",
            "no route to host",
            "server closed the connection",
            "operation not permitted",
        )
    )


def _exception_result(
    ctx: DiagnosticContext,
    exc: BaseException,
    *,
    failure_summary: str,
    remediation: str,
    details: dict[str, Any] | None = None,
) -> ProbeResult:
    error = ctx.redactor.redact(f"{type(exc).__name__}: {exc}")
    status: CheckStatus = (
        "failed" if _is_auth_error(exc) or not _is_unavailable_error(exc) else "unavailable"
    )
    return ProbeResult(
        status=status,
        summary=f"{failure_summary} {ctx.redactor.redact(str(exc), max_length=240)}".strip(),
        remediation=remediation,
        details=details or {},
        error=error,
    )


def _make_engine(ctx: DiagnosticContext) -> Engine:
    url = str(ctx.settings.database_url)
    options: dict[str, Any] = {"poolclass": NullPool, "pool_pre_ping": False}
    if url.startswith("sqlite"):
        options["connect_args"] = {
            "check_same_thread": False,
            "timeout": max(0.5, min(ctx.timeout, 10.0)),
        }
    else:
        options["connect_args"] = {
            "connect_timeout": max(1, int(math.ceil(min(ctx.timeout, 10.0))))
        }
    return create_engine(url, **options)


@contextmanager
def _engine_scope(ctx: DiagnosticContext):
    if ctx.engine is not None:
        yield ctx.engine
        return
    engine = _make_engine(ctx)
    try:
        yield engine
    finally:
        engine.dispose()


def _server_version(connection) -> str:
    dialect = connection.dialect.name
    try:
        if dialect == "sqlite":
            value = connection.exec_driver_sql("select sqlite_version()").scalar_one()
        elif dialect == "postgresql":
            value = connection.exec_driver_sql("show server_version").scalar_one()
        elif connection.dialect.server_version_info:
            value = ".".join(str(part) for part in connection.dialect.server_version_info)
        else:
            value = "unknown"
    except SQLAlchemyError:
        value = "unknown"
    return str(value)[:80]


def _missing_sqlite_file(ctx: DiagnosticContext) -> str | None:
    """Return the path of a missing file-backed SQLite database, if any.

    Diagnostics must not create a database file as a side effect of connecting.
    A managed PostgreSQL installation is unaffected by this guard.
    """

    if ctx.engine is not None:
        return None
    url = str(getattr(ctx.settings, "database_url", ""))
    if not url.startswith("sqlite"):
        return None
    try:
        from sqlalchemy.engine import make_url

        database = make_url(url).database
    except Exception:  # noqa: BLE001 - malformed URLs are reported by the DB check
        return None
    if not database or database == ":memory:" or database.startswith("file:"):
        return None
    path = Path(database)
    if not path.is_absolute():
        path = Path.cwd() / path
    return None if path.exists() else str(path)


def check_app_identity(ctx: DiagnosticContext) -> ProbeResult:
    identity = build_identity(ctx.settings, redactor=ctx.redactor)
    commit = identity.get("build_commit")
    summary = f"{identity['application']} {identity['version']}"
    if commit:
        summary += f" (commit {commit})"
    else:
        summary += " (build commit not provided)"
    return ProbeResult(
        status="healthy",
        summary=summary,
        details=identity,
    )


def check_required_config(ctx: DiagnosticContext) -> ProbeResult:
    settings = ctx.settings
    missing: list[str] = []
    partial: list[str] = []
    if not settings.secret_key:
        missing.append("installation encryption key")
    if settings.is_production and not settings.redis_url:
        missing.append("Redis URL (required in production)")
    if settings.voice_worker_enabled:
        if not settings.redis_url:
            missing.append("Redis URL (required by voice workers)")
        if not settings.voice_worker_secret:
            missing.append("voice worker service secret")
    bootstrap_email = bool(settings.bootstrap_email.strip())
    bootstrap_password = bool(settings.bootstrap_password)
    if bootstrap_email != bootstrap_password:
        partial.append("bootstrap owner credentials are incomplete")

    details = {
        "secret_key_present": bool(settings.secret_key),
        "redis_configured": bool(settings.redis_url),
        "redis_required": settings.is_production,
        "voice_worker_enabled": settings.voice_worker_enabled,
        "voice_worker_secret_present": bool(settings.voice_worker_secret),
        "bootstrap_configured": bootstrap_email and bootstrap_password,
        "bootstrap_partial": bootstrap_email != bootstrap_password,
        "metrics_token_present": bool(settings.metrics_token),
        "database_backend": redact_dsn(settings.database_url),
    }
    if missing or partial:
        items = ", ".join(missing + partial)
        return ProbeResult(
            status="failed",
            summary=f"Required configuration is incomplete: {items}.",
            remediation=(
                "Set the missing values in .env, keep secrets out of version control, "
                "then recreate the affected services."
            ),
            details=details,
        )
    return ProbeResult(
        status="healthy",
        summary="Required service secrets and Redis settings are present.",
        details=details,
    )


def check_config_consistency(ctx: DiagnosticContext) -> ProbeResult:
    settings = ctx.settings
    heartbeat = settings.voice_worker_heartbeat_seconds
    lease = settings.voice_ownership_lease_seconds
    workspace = settings.voice_workspace_max_sessions
    installation = settings.voice_installation_max_sessions
    drain = settings.voice_worker_drain_seconds
    issues: list[str] = []
    if heartbeat * VOICE_STALE_HEARTBEATS >= lease:
        issues.append("ownership lease must exceed three heartbeat intervals")
    if workspace > installation:
        issues.append("workspace session cap exceeds the installation cap")
    if settings.voice_worker_enabled and drain < heartbeat:
        issues.append("worker drain window is shorter than one heartbeat interval")
    details = {
        "voice_worker_heartbeat_seconds": heartbeat,
        "voice_ownership_lease_seconds": lease,
        "lease_heartbeat_ratio": round(lease / heartbeat, 2) if heartbeat else None,
        "voice_workspace_max_sessions": workspace,
        "voice_installation_max_sessions": installation,
        "voice_worker_drain_seconds": drain,
        "voice_worker_max_sessions": settings.voice_worker_max_sessions,
    }
    if issues:
        return ProbeResult(
            status="failed",
            summary="Configuration relationships are inconsistent: " + "; ".join(issues) + ".",
            remediation=(
                "Set ONEONE_VOICE_OWNERSHIP_LEASE_SECONDS greater than three times "
                "ONEONE_VOICE_WORKER_HEARTBEAT_SECONDS, keep the workspace cap at or "
                "below the installation cap, and give draining at least one heartbeat."
            ),
            details=details,
        )
    return ProbeResult(
        status="healthy",
        summary=(
            f"Ownership timing is consistent (lease {lease}s, heartbeat {heartbeat}s); "
            f"workspace cap {workspace} <= installation cap {installation}."
        ),
        details=details,
    )


def check_optional_integrations(ctx: DiagnosticContext) -> ProbeResult:
    settings = ctx.settings
    twilio_sid = bool(settings.twilio_account_sid)
    twilio_token = bool(settings.twilio_auth_token)
    telnyx_key = bool(settings.telnyx_api_key)
    telnyx_public = bool(settings.telnyx_public_key)
    details = {
        "installation_llm_enabled": bool(settings.allow_installation_llm),
        "llm_configured": bool(settings.llm_configured),
        "embedding_configured": bool(settings.embedding_configured),
        "email_configured": bool(settings.email_configured),
        "twilio_sid_present": twilio_sid,
        "twilio_auth_token_present": twilio_token,
        "telnyx_api_key_present": telnyx_key,
        "telnyx_public_key_present": telnyx_public,
        "telephony_webhook_base_url_present": bool(settings.telephony_webhook_base_url),
        "telephony_public_base_url_present": bool(settings.telephony_canonical_base_url),
        "telephony_voice_url_present": bool(settings.telephony_voice_url),
        "telephony_media_url_overridden": bool(settings.telephony_media_url),
        "telephony_media_token_present": bool(settings.telephony_media_token),
        "telephony_media_token_ttl_seconds": settings.telephony_media_token_ttl_seconds,
        "telephony_silence_timeout_seconds": settings.telephony_silence_timeout_seconds,
        "telephony_dtmf_enabled": bool(settings.telephony_dtmf_enabled),
        "telephony_media_signing_secret_present": bool(
            settings.voice_worker_secret or settings.secret_key
        ),
    }
    partial: list[str] = []
    if twilio_sid != twilio_token:
        partial.append("Twilio account SID and auth token must be set together")
    if settings.telephony_media_url and not settings.telephony_media_url.startswith(
        ("ws://", "wss://")
    ):
        partial.append("ONEONE_TELEPHONY_MEDIA_URL must be a ws(s) URL")
    if settings.telephony_legacy_media_enabled and not settings.telephony_media_token:
        partial.append("Legacy carrier media requires ONEONE_TELEPHONY_MEDIA_TOKEN")
    if partial:
        return ProbeResult(
            status="failed",
            summary="Optional integration configuration is incomplete: " + "; ".join(partial) + ".",
            remediation=(
                "Set both halves of the carrier credentials, or remove the partial values "
                "if calling is not intended for this installation."
            ),
            details=details,
        )
    configured = any(
        (
            details["llm_configured"],
            details["embedding_configured"],
            details["email_configured"],
            twilio_sid and twilio_token,
            telnyx_key,
        )
    )
    if not configured:
        return ProbeResult(
            status="unconfigured",
            summary="No optional LLM, embedding, email, or carrier integration is configured.",
            details=details,
        )
    return ProbeResult(
        status="healthy",
        summary="Configured optional integrations are internally consistent.",
        details=details,
    )


def check_database(ctx: DiagnosticContext) -> ProbeResult:
    missing = _missing_sqlite_file(ctx)
    if missing is not None:
        return ProbeResult(
            status="failed",
            summary=(
                "The development SQLite database file does not exist at "
                f"{ctx.redactor.path(missing)}."
            ),
            remediation=(
                "Initialize the development database with migrations, or point "
                "ONEONE_DATABASE_URL at an existing database. Diagnostics never create "
                "databases."
            ),
            details={"backend": "sqlite", "file_present": False},
        )
    try:
        with _engine_scope(ctx) as engine, engine.connect() as connection:
            connection.exec_driver_sql("SELECT 1")
            version = _server_version(connection)
            backend = connection.dialect.name
    except Exception as exc:  # noqa: BLE001 - classified for operator output
        return _exception_result(
            ctx,
            exc,
            failure_summary="Database connectivity check failed.",
            remediation=(
                "Start the database service, verify ONEONE_DATABASE_URL and credentials, "
                "and check the database container logs."
            ),
        )
    return ProbeResult(
        status="healthy",
        summary=f"Database connection succeeded ({backend} {version}).",
        details={"backend": backend, "server_version": version},
    )


def check_migrations(ctx: DiagnosticContext) -> ProbeResult:
    missing = _missing_sqlite_file(ctx)
    if missing is not None:
        return ProbeResult(
            status="unavailable",
            summary="Schema cannot be read because the SQLite database file is missing.",
            remediation=(
                "Initialize the development database with migrations before running "
                "diagnostics."
            ),
            details={"database_available": False, "pending": None},
        )
    migrations_dir = ctx.migrations_dir
    if not migrations_dir.is_dir():
        return ProbeResult(
            status="failed",
            summary="Migration scripts are not available in this installation image.",
            remediation=(
                "Use the released backend image or run diagnostics from the backend directory."
            ),
            details={"migrations_dir_present": False},
        )
    config = Config()
    config.set_main_option("script_location", str(migrations_dir))
    try:
        script = ScriptDirectory.from_config(config)
        heads = tuple(script.get_heads())
        revision_count = sum(1 for _ in script.walk_revisions())
        with _engine_scope(ctx) as engine, engine.connect() as connection:
            current = MigrationContext.configure(connection).get_current_revision()
            backend = connection.dialect.name
    except Exception as exc:  # noqa: BLE001 - classified for operator output
        return _exception_result(
            ctx,
            exc,
            failure_summary="Migration state could not be read.",
            remediation=(
                "Verify database connectivity first, then inspect the alembic_version table "
                "and run the migration service."
            ),
            details={"migrations_dir_present": True},
        )

    details = {
        "current_revision": current,
        "head_revision": ",".join(heads) if heads else None,
        "head_revisions": list(heads),
        "revision_count": revision_count,
        "pending": current not in heads,
        "database_backend": backend,
    }
    if not heads:
        return ProbeResult(
            status="failed",
            summary="No migration head is available in this installation image.",
            remediation="Use the released backend image and verify the migrations directory.",
            details=details,
        )
    if current is None:
        return ProbeResult(
            status="failed",
            summary="Database has no migration revision; the schema is not initialized.",
            remediation=(
                "Back up the database, then run the migration service "
                "(docker compose run --rm migrate) before starting the API."
            ),
            details=details,
        )
    if current not in heads:
        return ProbeResult(
            status="failed",
            summary=(
                f"Database revision {current} does not match the application head "
                f"{','.join(heads)}."
            ),
            remediation=(
                "Back up the database, stop API/worker writes, and run the migration service "
                "for this image. Do not serve traffic against a mismatched schema."
            ),
            details=details,
        )
    return ProbeResult(
        status="healthy",
        summary=f"Database schema is at migration head {current}.",
        details=details,
    )


def check_redis(ctx: DiagnosticContext) -> ProbeResult:
    settings = ctx.settings
    if not settings.redis_url:
        if settings.is_production:
            return ProbeResult(
                status="failed",
                summary=(
                    "Redis is not configured; production rate limits and voice routing "
                    "fail closed."
                ),
                remediation=(
                "Set ONEONE_REDIS_URL to the private Compose Redis service and restart the API."
            ),
                details={"configured": False, "required": True},
            )
        return ProbeResult(
            status="unconfigured",
            summary="Redis is not configured; development uses process-local fallbacks.",
            details={"configured": False, "required": False},
        )
    try:
        client = ctx.redis_factory(settings.redis_url)
        client.ping()
        version = None
        try:
            info = client.info("server")
            if isinstance(info, dict):
                raw = info.get("redis_version") or info.get(b"redis_version")
                if raw:
                    version = ctx.redactor.redact(_decode(raw), max_length=40)
        except Exception:  # noqa: BLE001 - INFO may be disabled; ping is authoritative
            version = None
    except Exception as exc:  # noqa: BLE001 - classified for operator output
        return _exception_result(
            ctx,
            exc,
            failure_summary="Redis connectivity check failed.",
            remediation=(
                "Start the Redis service, verify ONEONE_REDIS_URL and any authentication, "
                "then check the Redis container logs."
            ),
            details={"configured": True},
        )
    details = {"configured": True, "server_version": version}
    return ProbeResult(
        status="healthy",
        summary="Redis connection succeeded." + (f" (version {version})" if version else ""),
        details=details,
    )


def check_storage(ctx: DiagnosticContext) -> ProbeResult:
    settings = ctx.settings
    raw_path = str(settings.knowledge_storage_dir or "").strip()
    if not raw_path:
        return ProbeResult(
            status="failed",
            summary="Knowledge storage directory is not configured.",
            remediation=(
                "Set ONEONE_KNOWLEDGE_STORAGE_DIR to a private writable directory or volume."
            ),
            details={"configured": False},
        )
    path = Path(raw_path).expanduser()
    exists = path.exists()
    is_dir = path.is_dir()
    readable = bool(exists and os.access(path, os.R_OK))
    writable = bool(exists and os.access(path, os.W_OK))
    executable = bool(exists and os.access(path, os.X_OK))
    free_bytes = None
    try:
        if is_dir:
            free_bytes = shutil.disk_usage(path).free
    except OSError:
        free_bytes = None
    details = {
        "path": ctx.redactor.path(path),
        "exists": exists,
        "is_directory": is_dir,
        "readable": readable,
        "writable": writable,
        "executable": executable,
        "free_bytes": free_bytes,
        "minimum_free_bytes": MIN_STORAGE_FREE_BYTES,
    }
    if not is_dir:
        return ProbeResult(
            status="failed",
            summary="Knowledge storage is missing or is not a directory.",
            remediation=(
                "Create the configured directory, or start Compose so the private "
                "knowledge_storage volume is mounted. Checks do not create files."
            ),
            details=details,
        )
    if not (readable and writable and executable):
        return ProbeResult(
            status="failed",
            summary=(
                "Knowledge storage is not readable, writable, and executable by the "
                "service user."
            ),
            remediation="Grant the backend/worker service user access to the private storage root.",
            details=details,
        )
    if free_bytes is not None and free_bytes < MIN_STORAGE_FREE_BYTES:
        return ProbeResult(
            status="failed",
            summary=f"Knowledge storage has only {free_bytes // (1024 * 1024)} MiB free.",
            remediation=(
                "Free space or move the knowledge volume to a larger filesystem before "
                "accepting uploads or indexing work."
            ),
            details=details,
        )
    free_text = (
        f"{free_bytes / (1024 * 1024 * 1024):.1f} GiB free"
        if free_bytes is not None
        else "free space unavailable"
    )
    return ProbeResult(
        status="healthy",
        summary=f"Knowledge storage is accessible ({free_text}).",
        details=details,
    )


def _voice_workers(ctx: DiagnosticContext) -> tuple[list[dict[str, Any]], bool]:
    settings = ctx.settings
    now = time.time()
    heartbeat = max(1, int(settings.voice_worker_heartbeat_seconds))
    stale_after = max(5.0, heartbeat * VOICE_STALE_HEARTBEATS)
    workers: list[dict[str, Any]] = []
    if settings.redis_url:
        client = ctx.redis_factory(settings.redis_url)
        ids = sorted({_decode(item) for item in client.smembers(WORKERS_KEY)})
        truncated = len(ids) > MAX_VOICE_WORKERS_REPORTED
        for worker_id in ids[:MAX_VOICE_WORKERS_REPORTED]:
            key = f"oneone:voice:worker:{worker_id}"
            data = client.hgetall(key)
            decoded = {_decode(name): _decode(value) for name, value in (data or {}).items()}
            display_id = ctx.redactor.redact(worker_id, max_length=80)
            if not decoded:
                workers.append(
                    {
                        "worker_id": display_id,
                        "capacity": 0,
                        "active": 0,
                        "draining": False,
                        "heartbeat_age_seconds": None,
                        "stale": True,
                        "error": "registration record is missing",
                    }
                )
                continue
            last_seen_ms = float(decoded.get("last_seen", 0) or 0)
            age = max(0.0, now - last_seen_ms / 1000) if last_seen_ms > 0 else None
            active = int(client.zcount(f"{key}:sessions", int(now * 1000), "+inf"))
            workers.append(
                {
                    "worker_id": display_id,
                    "capacity": int(decoded.get("capacity", 0) or 0),
                    "active": active,
                    "draining": decoded.get("draining") == "1",
                    "heartbeat_age_seconds": round(age, 2) if age is not None else None,
                    "stale": age is None or age > stale_after,
                }
            )
        return workers, truncated

    return [], False


def check_voice_workers(ctx: DiagnosticContext) -> ProbeResult:
    settings = ctx.settings
    if not settings.voice_worker_enabled:
        return ProbeResult(
            status="unconfigured",
            summary="Voice worker routing is disabled (ONEONE_VOICE_WORKER_ENABLED is false).",
            details={"enabled": False},
        )
    if not settings.redis_url:
        return ProbeResult(
            status="unavailable",
            summary=(
                "Voice worker routing is enabled but the shared Redis registry is not "
                "configured."
            ),
            remediation="Set ONEONE_REDIS_URL; voice workers require the shared registry.",
            details={"enabled": True, "configured": False},
        )
    try:
        workers, truncated = _voice_workers(ctx)
    except Exception as exc:  # noqa: BLE001 - classified for operator output
        return _exception_result(
            ctx,
            exc,
            failure_summary="Voice worker registry could not be read.",
            remediation=(
                "Verify Redis connectivity, then inspect the voice-worker registration "
                "and heartbeat logs."
            ),
            details={"enabled": True, "configured": True},
        )

    heartbeat = max(1, int(settings.voice_worker_heartbeat_seconds))
    stale_after = max(5.0, heartbeat * VOICE_STALE_HEARTBEATS)
    ready = [
        worker
        for worker in workers
        if not worker.get("stale")
        and not worker.get("draining")
        and int(worker.get("active", 0)) < int(worker.get("capacity", 0))
    ]
    draining = sum(1 for worker in workers if worker.get("draining"))
    stale = sum(1 for worker in workers if worker.get("stale"))
    total_capacity = sum(int(worker.get("capacity", 0)) for worker in workers)
    active = sum(int(worker.get("active", 0)) for worker in workers)
    free_capacity = sum(
        max(0, int(worker.get("capacity", 0)) - int(worker.get("active", 0)))
        for worker in ready
    )
    details = {
        "enabled": True,
        "worker_count": len(workers),
        "ready_workers": len(ready),
        "draining_workers": draining,
        "stale_workers": stale,
        "total_capacity": total_capacity,
        "active_sessions": active,
        "free_capacity": free_capacity,
        "stale_after_seconds": stale_after,
        "workers": workers,
        "workers_truncated": truncated,
    }
    if not workers:
        return ProbeResult(
            status="unavailable",
            summary="No voice workers are registered in the shared registry.",
            remediation=(
                "Start the voice-worker services and verify they can reach Redis; "
                "then re-run this check."
            ),
            details=details,
        )
    if ready:
        summary = (
            f"{len(ready)} of {len(workers)} voice worker(s) ready; "
            f"{draining} draining, {stale} stale; "
            f"{free_capacity} free of {total_capacity} slots."
        )
        return ProbeResult(status="healthy", summary=summary, details=details)
    if draining == len(workers):
        return ProbeResult(
            status="failed",
            summary="All registered voice workers are draining; new calls cannot be admitted.",
            remediation=(
                "Wait for active calls to finish, then restart the worker services or add "
                "replacement workers before the drain deadline."
            ),
            details=details,
        )
    if stale == len(workers):
        return ProbeResult(
            status="failed",
            summary=(
                f"All registered voice workers have stale heartbeats "
                f"(threshold {stale_after:g}s)."
            ),
            remediation=(
                "Restart the voice workers and verify their heartbeat logs and Redis "
                "connectivity."
            ),
            details=details,
        )
    if total_capacity > 0 and active >= total_capacity:
        return ProbeResult(
            status="failed",
            summary=f"Voice capacity is exhausted ({active}/{total_capacity} slots active).",
            remediation="Wait for active calls to finish or add/scale voice worker capacity.",
            details=details,
        )
    return ProbeResult(
        status="unavailable",
        summary="No voice worker currently has free admission capacity.",
        remediation="Inspect the worker readiness endpoints and restart any unhealthy workers.",
        details=details,
    )


def check_campaign_dispatch(ctx: DiagnosticContext) -> ProbeResult:
    """Report durable campaign queue, lease and reconciliation health.

    This probe is read-only. It never claims, requeues or dials work; it only
    surfaces jobs that need a recovery pass or explicit operator reconciliation.
    """

    missing = _missing_sqlite_file(ctx)
    if missing is not None:
        return ProbeResult(
            status="unavailable",
            summary=(
                "Campaign dispatch state cannot be read because the SQLite database "
                "file is missing."
            ),
            remediation="Initialize the development database before checking campaign workers.",
            details={"database_available": False, "schema_ready": False},
        )
    now = ctx.now()
    try:
        with _engine_scope(ctx) as engine:
            inspector = inspect(engine)
            if not inspector.has_table(
                "campaign_dispatch_jobs"
            ) or not inspector.has_table("campaign_attempts"):
                return ProbeResult(
                    status="failed",
                    summary="Campaign dispatch tables are missing.",
                    remediation=(
                        "Apply the latest database migrations before enabling campaign "
                        "workers."
                    ),
                    details={"schema_ready": False},
                )
            with Session(engine) as session:
                job_counts = {
                    str(status): int(count)
                    for status, count in session.exec(
                        select(CampaignDispatchJob.status, func.count()).group_by(
                            CampaignDispatchJob.status
                        )
                    ).all()
                }
                attempt_counts = {
                    str(status): int(count)
                    for status, count in session.exec(
                        select(CampaignAttempt.status, func.count()).group_by(
                            CampaignAttempt.status
                        )
                    ).all()
                }
                expired = int(
                    session.exec(
                        select(func.count())
                        .select_from(CampaignDispatchJob)
                        .where(
                            CampaignDispatchJob.status.in_(("claimed", "dialing")),
                            or_(
                                CampaignDispatchJob.lease_expires_at.is_(None),
                                CampaignDispatchJob.lease_expires_at < now,
                            ),
                        )
                    ).one()
                    or 0
                )
                grace = timedelta(
                    seconds=max(1, int(ctx.settings.campaign_dispatch_grace_seconds))
                )
                stalled_queued = int(
                    session.exec(
                        select(func.count())
                        .select_from(CampaignDispatchJob)
                        .where(
                            CampaignDispatchJob.status == "queued",
                            CampaignDispatchJob.eligible_at <= now,
                            CampaignDispatchJob.created_at < now - grace,
                            or_(
                                CampaignDispatchJob.dispatched_at.is_(None),
                                CampaignDispatchJob.dispatched_at < now - grace,
                            ),
                        )
                    ).one()
                    or 0
                )
    except Exception as exc:  # noqa: BLE001 - surfaced as a bounded probe
        return _exception_result(
            ctx,
            exc,
            failure_summary="Could not read campaign dispatch health.",
            remediation=(
                "Verify database connectivity and the campaign dispatch migration, then "
                "rerun diagnostics."
            ),
        )

    details = {
        "jobs": job_counts,
        "attempts": attempt_counts,
        "expired_leases": expired,
        "stalled_queued": stalled_queued,
        "ambiguous_attempts": attempt_counts.get("ambiguous", 0),
        "blocked_jobs": job_counts.get("blocked", 0),
    }
    if expired:
        return ProbeResult(
            status="failed",
            summary=(
                f"{expired} campaign dispatch lease(s) expired; recovery has not "
                "reconciled them."
            ),
            remediation=(
                "Start campaign-recovery or run `python -m app.campaign_recovery`, then "
                "review ambiguous attempts before dialing again."
            ),
            details=details,
        )
    if stalled_queued:
        return ProbeResult(
            status="unavailable",
            summary=(
                f"{stalled_queued} eligible campaign job(s) have not been dispatched; "
                "the campaign worker may be stopped."
            ),
            remediation=(
                "Start campaign-worker, confirm queue depth falls, and check the worker "
                "logs and Redis connectivity."
            ),
            details=details,
        )
    if details["ambiguous_attempts"]:
        return ProbeResult(
            status="unavailable",
            summary=(
                f"{details['ambiguous_attempts']} campaign attempt(s) have an uncertain "
                "carrier outcome and need operator reconciliation."
            ),
            remediation=(
                "Use GET /api/v1/campaigns/{id}/dispatch and reconcile each attempt with "
                "carrier evidence before retrying."
            ),
            details=details,
        )
    if details["blocked_jobs"]:
        return ProbeResult(
            status="unavailable",
            summary=(
                f"{details['blocked_jobs']} campaign job(s) are blocked pending consent, "
                "license, capacity or restore review."
            ),
            remediation=(
                "Review the campaign pause reason, correct the blocking condition, and "
                "explicitly resume the campaign."
            ),
            details=details,
        )
    return ProbeResult(
        status="healthy",
        summary=(
            f"Campaign dispatch is idle or progressing; jobs {job_counts or {}}, "
            f"attempts {attempt_counts or {}}."
        ),
        details=details,
    )


def check_webhook_delivery(ctx: DiagnosticContext) -> ProbeResult:
    """Report durable webhook delivery queue and lease health.

    Read-only: it never claims, delivers, requeues or inspects a payload. It
    surfaces expired leases, a stalled queue and deliveries parked for operator
    review after a restore. No endpoint secret or response body is read.
    """

    missing = _missing_sqlite_file(ctx)
    if missing is not None:
        return ProbeResult(
            status="unavailable",
            summary=(
                "Webhook delivery state cannot be read because the SQLite database "
                "file is missing."
            ),
            remediation="Initialize the development database before checking webhook workers.",
            details={"database_available": False, "schema_ready": False},
        )
    now = ctx.now()
    try:
        with _engine_scope(ctx) as engine:
            inspector = inspect(engine)
            if not inspector.has_table(
                "webhook_delivery_jobs"
            ) or not inspector.has_table("webhook_delivery_attempts"):
                return ProbeResult(
                    status="failed",
                    summary="Webhook delivery tables are missing.",
                    remediation=(
                        "Apply the latest database migrations before enabling webhook "
                        "workers."
                    ),
                    details={"schema_ready": False},
                )
            with Session(engine) as session:
                counts = {
                    str(status): int(count)
                    for status, count in session.exec(
                        select(WebhookDeliveryJob.status, func.count()).group_by(
                            WebhookDeliveryJob.status
                        )
                    ).all()
                }
                expired = int(
                    session.exec(
                        select(func.count())
                        .select_from(WebhookDeliveryJob)
                        .where(
                            WebhookDeliveryJob.status == "running",
                            or_(
                                WebhookDeliveryJob.lease_expires_at.is_(None),
                                WebhookDeliveryJob.lease_expires_at < now,
                            ),
                        )
                    ).one()
                    or 0
                )
                grace = timedelta(
                    seconds=max(1, int(ctx.settings.webhook_delivery_grace_seconds))
                )
                stalled = int(
                    session.exec(
                        select(func.count())
                        .select_from(WebhookDeliveryJob)
                        .where(
                            WebhookDeliveryJob.status == "queued",
                            WebhookDeliveryJob.available_at <= now,
                            WebhookDeliveryJob.updated_at < now - grace,
                        )
                    ).one()
                    or 0
                )
    except Exception as exc:  # noqa: BLE001 - surfaced as a bounded probe
        return _exception_result(
            ctx,
            exc,
            failure_summary="Could not read webhook delivery health.",
            remediation=(
                "Verify database connectivity and the durable webhook migration, then "
                "rerun diagnostics."
            ),
        )

    details = {
        "jobs": counts,
        "expired_leases": expired,
        "stalled_queued": stalled,
        "blocked_for_review": counts.get("blocked", 0),
        "failed_deliveries": counts.get("failed", 0),
    }
    if expired:
        return ProbeResult(
            status="failed",
            summary=(
                f"{expired} webhook delivery lease(s) expired; recovery has not "
                "requeued them."
            ),
            remediation=(
                "Start webhook-recovery or run `python -m app.webhook_recovery`, then "
                "confirm the queue drains."
            ),
            details=details,
        )
    if stalled:
        return ProbeResult(
            status="unavailable",
            summary=(
                f"{stalled} eligible webhook delivery job(s) have not been dispatched; "
                "the webhook worker may be stopped."
            ),
            remediation=(
                "Start webhook-worker, confirm queue depth falls, and check the worker "
                "logs and Redis connectivity."
            ),
            details=details,
        )
    if details["blocked_for_review"]:
        return ProbeResult(
            status="unavailable",
            summary=(
                f"{details['blocked_for_review']} webhook delivery job(s) are parked for "
                "operator review after a restore."
            ),
            remediation=(
                "Review the restored webhook deliveries and explicitly resume the ones "
                "that should be delivered."
            ),
            details=details,
        )
    return ProbeResult(
        status="healthy",
        summary=(
            f"Webhook delivery is idle or progressing; jobs {counts or {}}; no expired "
            "leases."
        ),
        details=details,
    )


def check_recording_storage(ctx: DiagnosticContext) -> ProbeResult:
    """Report private recording storage and durable job health.

    Read-only: it never downloads, deletes or requeues media. It surfaces a
    failing storage backend and backlog that a recovery pass has not cleared.
    """

    settings = ctx.settings
    backend = settings.recording_storage_backend
    details: dict[str, Any] = {"backend": backend, "schema_ready": False}
    if backend == "filesystem":
        # Read-only check: diagnostics never create the recording directory. The
        # storage layer creates it lazily on first capture.
        path = settings.recording_storage_path
        details["path"] = ctx.redactor.path(path)
        if path.exists():
            details["directory_exists"] = True
            if not path.is_dir() or not os.access(path, os.W_OK):
                return ProbeResult(
                    status="failed",
                    summary="Recording storage is not a writable directory.",
                    remediation="Grant the service user write access to the recording directory.",
                    details=details,
                )
        else:
            parent = path.parent
            details["directory_exists"] = False
            details["parent"] = ctx.redactor.path(parent)
            if not parent.is_dir() or not os.access(parent, os.W_OK):
                return ProbeResult(
                    status="failed",
                    summary="Recording storage parent directory is missing or not writable.",
                    remediation=(
                        "Create the private recording directory (or its knowledge_storage "
                        "parent) and grant the service user access."
                    ),
                    details=details,
                )
        details["storage"] = {"backend": "filesystem", "ok": True}
    else:
        try:
            from app.recording_storage import get_recording_storage

            storage = get_recording_storage()
            health = storage.health()
            details["storage"] = {
                key: value
                for key, value in health.items()
                if key in {"backend", "ok", "bucket_reachable", "public_access_blocked"}
            }
            if not health.get("ok"):
                return ProbeResult(
                    status="failed",
                    summary="Recording storage is not writable or not private.",
                    remediation=(
                        "Confirm the S3 bucket exists and blocks all public access."
                    ),
                    details=details,
                )
        except Exception as exc:  # noqa: BLE001 - surfaced as a bounded probe
            return _exception_result(
                ctx,
                exc,
                failure_summary="Recording storage is unreachable.",
                remediation=(
                    "Verify ONEONE_RECORDING_STORAGE_BACKEND and its directory or bucket "
                    "settings, then rerun diagnostics."
                ),
                details=details,
            )

    missing = _missing_sqlite_file(ctx)
    if missing is not None:
        return ProbeResult(
            status="unavailable",
            summary="Recording job state cannot be read because the SQLite database is missing.",
            remediation="Initialize the development database before checking recording jobs.",
            details=details,
        )
    now = ctx.now()
    try:
        with _engine_scope(ctx) as engine:
            inspector = inspect(engine)
            if not inspector.has_table("recording_jobs") or not inspector.has_table(
                "call_recordings"
            ):
                return ProbeResult(
                    status="failed",
                    summary="Recording tables are missing.",
                    remediation=(
                        "Apply the latest database migrations before capturing call "
                        "recordings."
                    ),
                    details=details,
                )
            details["schema_ready"] = True
            with Session(engine) as session:
                job_counts = {
                    str(status): int(count)
                    for status, count in session.exec(
                        select(RecordingJob.status, func.count()).group_by(RecordingJob.status)
                    ).all()
                }
                recording_counts = {
                    str(status): int(count)
                    for status, count in session.exec(
                        select(CallRecording.status, func.count()).group_by(
                            CallRecording.status
                        )
                    ).all()
                }
                expired_leases = int(
                    session.exec(
                        select(func.count())
                        .select_from(RecordingJob)
                        .where(
                            RecordingJob.status == "running",
                            or_(
                                RecordingJob.lease_expires_at.is_(None),
                                RecordingJob.lease_expires_at < now,
                            ),
                        )
                    ).one()
                    or 0
                )
    except Exception as exc:  # noqa: BLE001 - surfaced as a bounded probe
        return _exception_result(
            ctx,
            exc,
            failure_summary="Could not read recording job health.",
            remediation=(
                "Verify database connectivity and the private recordings migration, then "
                "rerun diagnostics."
            ),
            details=details,
        )

    details["jobs"] = job_counts
    details["recordings"] = recording_counts
    details["expired_leases"] = expired_leases
    if expired_leases:
        return ProbeResult(
            status="failed",
            summary=(
                f"{expired_leases} recording job lease(s) expired; recovery has not "
                "reconciled them."
            ),
            remediation=(
                "Run `python -m app.recording_jobs recover` (or start the recording "
                "worker) and confirm the backlog clears."
            ),
            details=details,
        )
    if job_counts.get("queued") and (recording_counts.get("requested") or 0) > 0:
        return ProbeResult(
            status="unavailable",
            summary=(
                f"{job_counts['queued']} recording job(s) are queued and have not been "
                "processed; the recording worker may be stopped."
            ),
            remediation=(
                "Start the recording worker, confirm the queue drains, and check Redis "
                "connectivity and the worker logs."
            ),
            details=details,
        )
    return ProbeResult(
        status="healthy",
        summary=(
            f"Recording storage ({backend}) is ready; jobs {job_counts or {}}, "
            f"recordings {recording_counts or {}}."
        ),
        details=details,
    )


def _as_utc(value: Any) -> datetime | None:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _age_seconds(value: Any, now: datetime) -> float | None:
    parsed = _as_utc(value)
    if parsed is None:
        return None
    return round(max(0.0, (now - parsed).total_seconds()), 2)


def check_knowledge_workers(ctx: DiagnosticContext) -> ProbeResult:
    probe_started = time.monotonic()
    settings = ctx.settings
    if not settings.redis_url:
        return ProbeResult(
            status="unconfigured",
            summary=(
                "Knowledge queue is not configured (ONEONE_REDIS_URL is unset); "
                "durable jobs cannot be dispatched to a worker."
            ),
            details={"queue_configured": False},
        )
    try:
        client = ctx.redis_factory(settings.redis_url)
        queue_depth = int(client.llen(QUEUE_NAME))
    except Exception as exc:  # noqa: BLE001 - classified for operator output
        return _exception_result(
            ctx,
            exc,
            failure_summary="Knowledge queue could not be read.",
            remediation="Verify Redis connectivity before checking knowledge-worker readiness.",
            details={"queue_configured": True},
        )

    ping_state: dict[str, Any] = {}
    ping_thread: threading.Thread | None = None
    if ctx.celery_ping is not None:

        def _ping() -> None:
            try:
                ping_state["reply"] = ctx.celery_ping(
                    min(1.0, max(0.3, ctx.timeout / 2.0))
                )
            except BaseException as exc:  # noqa: BLE001 - reported after the join
                ping_state["error"] = exc

        ping_thread = threading.Thread(
            target=_ping, name="oneone-diag-celery-ping", daemon=True
        )
        ping_thread.start()

    from app.models import KnowledgeJob

    missing = _missing_sqlite_file(ctx)
    if missing is not None:
        return ProbeResult(
            status="unavailable",
            summary=(
                "Knowledge job state cannot be read because the SQLite database file "
                "is missing."
            ),
            remediation="Initialize the development database before checking worker readiness.",
            details={
                "queue_configured": True,
                "queue_depth": queue_depth,
                "database_available": False,
            },
        )
    now = ctx.now()
    try:
        with _engine_scope(ctx) as engine, Session(engine) as session:
            rows = session.exec(
                select(KnowledgeJob.status, func.count()).group_by(KnowledgeJob.status)
            ).all()
            counts = {str(row[0]): int(row[1]) for row in rows}
            oldest = session.exec(
                select(func.min(KnowledgeJob.available_at)).where(
                    KnowledgeJob.status == "queued"
                )
            ).one()
            running_rows = session.exec(
                select(KnowledgeJob)
                .where(KnowledgeJob.status == "running")
                .order_by(KnowledgeJob.lease_expires_at.is_(None).desc())
                .order_by(KnowledgeJob.lease_expires_at.asc())
                .limit(200)
            ).all()
    except Exception as exc:  # noqa: BLE001 - classified for operator output
        return _exception_result(
            ctx,
            exc,
            failure_summary="Knowledge job state could not be read.",
            remediation=(
                "Verify database connectivity and that the schema is at the application "
                "head, then retry."
            ),
            details={"queue_configured": True, "queue_depth": queue_depth},
        )

    queued = counts.get("queued", 0)
    running = counts.get("running", 0)
    completed = counts.get("completed", 0)
    failed = counts.get("failed", 0)
    expired = sum(
        1
        for job in running_rows
        if job.lease_expires_at is None
        or (_as_utc(job.lease_expires_at) is not None and _as_utc(job.lease_expires_at) < now)
    )
    oldest_age = _age_seconds(oldest, now)
    grace = max(1, int(settings.knowledge_dispatch_grace_seconds))

    workers_responding: int | None = None
    liveness = "not_probed"
    if ping_thread is not None:
        liveness = "celery-ping"
        remaining = max(
            0.05, ctx.timeout - (time.monotonic() - probe_started) - 0.05
        )
        ping_thread.join(remaining)
        if ping_thread.is_alive():
            liveness = "celery-ping-timeout"
        elif "error" in ping_state:
            return _exception_result(
                ctx,
                ping_state["error"],
                failure_summary="Knowledge worker liveness probe failed.",
                remediation=(
                    "Check knowledge-worker logs and that the worker can reach Redis and "
                    "the database."
                ),
                details={
                    "queue_configured": True,
                    "queue_depth": queue_depth,
                    "worker_liveness": liveness,
                },
            )
        else:
            reply = ping_state.get("reply")
            workers_responding = len(reply) if isinstance(reply, dict) else 0

    details = {
        "queue_configured": True,
        "queue_name": QUEUE_NAME,
        "queue_depth": queue_depth,
        "queued_jobs": queued,
        "running_jobs": running,
        "completed_jobs": completed,
        "failed_jobs": failed,
        "expired_leases": expired,
        "oldest_queued_age_seconds": oldest_age,
        "dispatch_grace_seconds": grace,
        "availability_signal": "queue-depth-and-job-leases",
        "worker_liveness": liveness,
        "celery_workers_responding": workers_responding,
        "running_jobs_sampled": len(running_rows),
    }
    if expired:
        return ProbeResult(
            status="failed",
            summary=(
                f"{expired} running knowledge job(s) have expired leases; "
                "recovery has not reclaimed them."
            ),
            remediation=(
                "Run the knowledge recovery loop and check knowledge-worker logs; "
                "see docs/operations.md."
            ),
            details=details,
        )
    if queued and oldest_age is not None and oldest_age > max(60, grace * 3):
        return ProbeResult(
            status="failed",
            summary=(
                f"{queued} knowledge job(s) have been queued for up to "
                f"{int(oldest_age)}s without completing dispatch."
            ),
            remediation=(
                "Check that knowledge-worker and knowledge-recovery are running and can "
                "reach Redis and the database."
            ),
            details=details,
        )
    if liveness == "celery-ping-timeout":
        return ProbeResult(
            status="unavailable",
            summary="Knowledge worker liveness ping did not finish within the check budget.",
            remediation=(
                "Re-run with a larger --timeout, and check that knowledge-worker can reach "
                "the Redis broker."
            ),
            details=details,
        )
    if liveness == "celery-ping" and workers_responding == 0:
        return ProbeResult(
            status="unavailable",
            summary="No knowledge worker responded to the Celery liveness ping.",
            remediation=(
                "Start knowledge-worker, then confirm the queue is consumed and jobs move "
                "to running."
            ),
            details=details,
        )
    if (
        liveness != "celery-ping"
        and queue_depth
        and not running
        and queued
        and queue_depth >= queued
    ):
        return ProbeResult(
            status="unavailable",
            summary=(
                f"{queue_depth} knowledge message(s) are queued but no job is running; "
                "the worker may be stopped."
            ),
            remediation=(
                "Start knowledge-worker, then confirm the queue depth falls and jobs move "
                "to running."
            ),
            details=details,
        )
    if workers_responding:
        summary = (
            f"{workers_responding} knowledge worker(s) responding; queue depth "
            f"{queue_depth}; jobs queued {queued}, running {running}, failed {failed}."
        )
    else:
        summary = (
            f"Knowledge queue depth {queue_depth}; jobs queued {queued}, running {running}, "
            f"failed {failed}; no expired leases (worker liveness not directly probed)."
        )
    return ProbeResult(status="healthy", summary=summary, details=details)


def check_external_connectivity(ctx: DiagnosticContext) -> ProbeResult:
    hosts: list[str] = []
    for value in list(ctx.settings.provider_allowed_hosts)[:MAX_EXTERNAL_HOSTS]:
        host = sanitize_hostname(str(value))
        if host and host not in hosts:
            hosts.append(host)
    if not hosts:
        return ProbeResult(
            status="unconfigured",
            summary="No external provider hosts are allowlisted.",
            details={"hosts": []},
        )
    results: list[dict[str, Any]] = []
    failures = 0
    budget = max(0.5, min(ctx.timeout, 5.0))
    deadline = time.monotonic() + budget
    attempted = 0
    for host in hosts:
        if time.monotonic() >= deadline:
            results.append(
                {
                    "host": host,
                    "tcp_443": None,
                    "error": "not attempted: external check budget exhausted",
                }
            )
            continue
        remaining = max(0.2, deadline - time.monotonic())
        attempted += 1
        reachable = False
        error = None
        try:
            connection = socket.create_connection(
                (host, 443), timeout=min(remaining, 2.0)
            )
            connection.close()
            reachable = True
        except OSError as exc:
            failures += 1
            error = ctx.redactor.redact(str(exc), max_length=160)
        results.append({"host": host, "tcp_443": reachable, "error": error})
    details = {
        "hosts": results,
        "probe": "dns-and-tcp-443",
        "paid_or_authenticated_requests": False,
        "hosts_attempted": attempted,
        "budget_seconds": budget,
    }
    if failures:
        return ProbeResult(
            status="unavailable",
            summary=(
                f"{failures} of {len(hosts)} allowlisted provider host(s) were unreachable "
                "over TCP 443."
            ),
            remediation=(
                "Check outbound DNS/firewall/proxy policy. This probe does not authenticate "
                "or prove provider account, quota, or model access."
            ),
            details=details,
        )
    return ProbeResult(
        status="healthy",
        summary=f"All {len(hosts)} allowlisted provider host(s) accepted TCP 443 connections.",
        details=details,
    )


def check_license(ctx: DiagnosticContext) -> ProbeResult:
    """Report local licensing readiness and why new work is admitted or blocked.

    Read-only: it evaluates the installed entitlement locally, never contacts the
    licensing service, and never returns the signed entitlement, activation
    tokens, or key material.
    """

    from app.licensing.admission import admission_decision, evaluate_admission
    from app.licensing.verify import MODE_DEVELOPMENT

    missing_file = _missing_sqlite_file(ctx)
    if missing_file is not None:
        return ProbeResult(
            status="unavailable",
            summary=(
                "The database file does not exist, so license state cannot be evaluated. "
                "Checks do not create database files."
            ),
            remediation=(
                "Start the database or apply migrations, then re-run diagnostics."
            ),
            details={"database_file_missing": True, "admission_allowed": False},
        )

    try:
        with _engine_scope(ctx) as engine:
            if not inspect(engine).has_table("app_license_identity"):
                return ProbeResult(
                    status="unconfigured",
                    summary=(
                        "Licensing tables are not installed; admission enforcement "
                        "cannot be evaluated until migrations are applied."
                    ),
                    remediation=(
                        "Run the migration service (docker compose run --rm migrate) and "
                        "then re-run diagnostics."
                    ),
                    details={"installed": False, "admission_allowed": False},
                )
            with Session(engine) as session:
                decision = evaluate_admission(session, ctx.settings)
    except SQLAlchemyError as exc:
        return _exception_result(
            ctx,
            exc,
            failure_summary="Could not evaluate the local license state.",
            remediation=(
                "Confirm the database is reachable and the licensing migration has been "
                "applied."
            ),
        )
    admission = admission_decision(decision)
    details = {
        "status": decision.status,
        "reason": decision.reason,
        "mode": decision.mode,
        "release_eligible": decision.release_eligible,
        "installation_match": decision.installation_match,
        "clock_anomaly": decision.clock_anomaly,
        "admission_allowed": admission.allowed,
        "expires_at": decision.expires_at.isoformat() if decision.expires_at else None,
    }
    if decision.mode == MODE_DEVELOPMENT:
        return ProbeResult(
            status="unconfigured",
            summary=(
                "Development licensing mode is enabled; licensing is not enforced. "
                "Never enable ONEONE_LICENSE_DEV_MODE in production."
            ),
            details=details,
        )
    if admission.allowed:
        return ProbeResult(
            status="healthy",
            summary="An active, release-eligible license admits new sessions and dials.",
            details=details,
        )
    return ProbeResult(
        status="failed",
        summary=f"New AI sessions and outbound dials are blocked: {decision.message}",
        remediation=(
            "Activate or renew a pass with a deployment administrator "
            "(POST /api/v1/license/activate). Login, data, exports and administration "
            "remain available."
        ),
        details=details,
        error=decision.reason,
    )


def _spec(
    identifier: str,
    component: str,
    title: str,
    probe: Callable[[DiagnosticContext], ProbeResult],
    depends_on: tuple[str, ...] = (),
) -> CheckSpec:
    return CheckSpec(
        id=identifier,
        component=component,
        title=title,
        depends_on=depends_on,
        probe=probe,
    )


def default_checks(*, include_external: bool = False) -> list[CheckSpec]:
    checks = [
        _spec("APP-001", "application", "Application and build identity", check_app_identity),
        _spec(
            "CONFIG-001",
            "configuration",
            "Required service configuration",
            check_required_config,
        ),
        _spec(
            "CONFIG-002",
            "configuration",
            "Ownership timing and capacity relationships",
            check_config_consistency,
            depends_on=("CONFIG-001",),
        ),
        _spec(
            "INTEGRATIONS-001",
            "configuration",
            "Optional integration configuration",
            check_optional_integrations,
        ),
        _spec("DB-001", "database", "Database connectivity", check_database),
        _spec(
            "SCHEMA-001",
            "database",
            "Schema and migration compatibility",
            check_migrations,
            depends_on=("DB-001",),
        ),
        _spec("REDIS-001", "redis", "Redis connectivity", check_redis),
        _spec("STORAGE-001", "storage", "Knowledge storage accessibility", check_storage),
        _spec(
            "LICENSE-001",
            "licensing",
            "License readiness and admission",
            check_license,
            depends_on=("DB-001", "SCHEMA-001"),
        ),
        _spec(
            "VOICE-001",
            "voice",
            "Voice worker readiness and capacity",
            check_voice_workers,
            depends_on=("CONFIG-001", "CONFIG-002", "REDIS-001"),
        ),
        _spec(
            "KNOWLEDGE-001",
            "knowledge",
            "Knowledge worker and queue readiness",
            check_knowledge_workers,
            depends_on=("DB-001", "SCHEMA-001", "REDIS-001"),
        ),
        _spec(
            "CAMPAIGN-001",
            "campaigns",
            "Durable campaign dispatch and reconciliation",
            check_campaign_dispatch,
            depends_on=("DB-001", "SCHEMA-001"),
        ),
        _spec(
            "RECORDING-001",
            "recordings",
            "Private recording storage and job readiness",
            check_recording_storage,
            depends_on=("DB-001", "SCHEMA-001"),
        ),
        _spec(
            "WEBHOOK-001",
            "webhooks",
            "Durable webhook delivery queue and lease readiness",
            check_webhook_delivery,
            depends_on=("DB-001", "SCHEMA-001"),
        ),
    ]
    if include_external:
        checks.append(
            _spec(
                "EXTERNAL-001",
                "external",
                "Allowlisted provider host connectivity",
                check_external_connectivity,
                depends_on=("CONFIG-001",),
            )
        )
    return checks


def load_settings_or_error() -> tuple[Any | None, BaseException | None]:
    """Load settings without letting a validation failure abort diagnostics."""

    try:
        return get_settings(), None
    except Exception as exc:  # noqa: BLE001 - surfaced as a bounded configuration check
        return None, exc
