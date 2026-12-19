"""Bounded, streaming workspace data export.

The route in :mod:`app.api.routes.data` used to read every table in full, build
one giant Python dict and hand it to ``JSONResponse``. Peak memory then scaled
with the whole workspace. This module keeps the same download format and
redaction rules but streams stable, keyset-paginated batches from a single
consistent database transaction into a temporary artifact on disk. Callers get
back a small :class:`ExportArtifact` (path, filename, counts, generated_at) that
a Starlette ``FileResponse`` can serve and then clean up.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
from collections.abc import Callable, Generator
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi.encoders import jsonable_encoder
from sqlalchemy import and_, or_
from sqlalchemy.exc import DBAPIError, OperationalError
from sqlmodel import select

from app.core.config import Settings, get_settings
from app.core.db import TenantSession, get_engine
from app.integration_config import public_integration_config
from app.models import (
    Agent,
    AgentTest,
    AgentVersion,
    AgentWorkflow,
    Call,
    CampaignContact,
    ChannelDeployment,
    Conversation,
    EndUser,
    Guardrail,
    Integration,
    Issue,
    KnowledgeDocument,
    OutboundCampaign,
    PhoneNumber,
    Procedure,
    TestRun,
    Tool,
    WebhookEndpoint,
    WorkflowRoutingTest,
    utcnow,
)

EXPORT_SCHEMA_VERSION = "1.0"

# Local copies of the route's constants. The projections below are reproduced
# exactly so the streamed artifact parses identically to the legacy payload.
SENSITIVE_KEY_MARKERS = (
    "secret",
    "token",
    "password",
    "api_key",
    "apikey",
    "credential",
    "private_key",
    "authorization",
)

_ARTIFACT_PREFIX = "oneone-export-"
_ARTIFACT_SUFFIX = ".json"


class ExportError(Exception):
    """Base class for export failures the route can map to an HTTP status."""

    status_code = 500


class ExportUnavailableError(ExportError):
    """The export cannot start or continue on this host right now."""

    status_code = 507


class ExportBusyError(ExportUnavailableError):
    """The process-local export concurrency limit is already saturated."""

    status_code = 429


class ExportTooLargeError(ExportUnavailableError):
    """The artifact grew past ``export_max_bytes`` before finishing."""

    status_code = 507


@dataclass
class ExportArtifact:
    """On-disk JSON artifact plus the metadata the route needs to serve it."""

    path: str
    filename: str
    counts: dict[str, int] = field(default_factory=dict)
    generated_at: datetime | None = None

    def cleanup(self) -> None:
        """Unlink the artifact. Idempotent and safe to run more than once."""

        try:
            os.unlink(self.path)
        except FileNotFoundError:
            pass
        except OSError:
            pass


class ExportGate:
    """Process-local bounded counter, the analogue of a bounded semaphore."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._active = 0

    def acquire(self, limit: int) -> None:
        with self._lock:
            if self._active >= limit:
                raise ExportBusyError(
                    f"export concurrency limit of {limit} reached; retry shortly"
                )
            self._active += 1

    def release(self) -> None:
        with self._lock:
            if self._active > 0:
                self._active -= 1

    @property
    def active(self) -> int:
        with self._lock:
            return self._active


EXPORT_GATE = ExportGate()


# ---------------------------------------------------------------------------
# Projections (kept byte-for-byte compatible with the legacy route).
# ---------------------------------------------------------------------------


def _redact(value: Any) -> Any:
    if isinstance(value, dict):
        redacted: dict[str, Any] = {}
        for key, item in value.items():
            lowered = str(key).lower()
            if item and any(marker in lowered for marker in SENSITIVE_KEY_MARKERS):
                redacted[key] = "••••"
            else:
                redacted[key] = _redact(item)
        return redacted
    if isinstance(value, list):
        return [_redact(item) for item in value]
    return value


def _dump(model: Any, *, exclude: set[str] | None = None) -> dict[str, Any]:
    return model.model_dump(mode="json", exclude=exclude)


def _workflow_routing_test(row: WorkflowRoutingTest) -> dict[str, Any]:
    data = _dump(row)
    expected = data["expected_transitions"]
    if isinstance(expected, dict):
        data["expected_terminal_status"] = expected["expected_terminal_status"]
        data["expected_transitions"] = expected["expected_transitions"]
    return data


def _workspace_metadata(workspace: Any) -> dict[str, Any]:
    return {
        "id": workspace.id,
        "name": workspace.name,
        "slug": workspace.slug,
        "plan": workspace.plan,
        "region": workspace.region,
        "timezone": workspace.timezone,
        "retention_days": workspace.retention_days,
        "logo_url": workspace.logo_url,
        "billing_email": workspace.billing_email,
        "created_at": workspace.created_at,
        "updated_at": workspace.updated_at,
    }


def _knowledge_metadata(document: KnowledgeDocument) -> dict[str, Any]:
    return {
        "id": document.id,
        "name": document.name,
        "type": document.type,
        "size_bytes": document.size_bytes,
        "chunks_count": document.chunks_count,
        "tokens_count": document.tokens_count,
        "status": document.status,
        "agent_ids": document.agent_ids,
        "created_at": document.created_at,
        "updated_at": document.updated_at,
    }


def _channel_metadata(channel: ChannelDeployment) -> dict[str, Any]:
    return {
        "id": channel.id,
        "kind": channel.kind,
        "name": channel.name,
        "description": channel.description,
        "status": channel.status,
        "agent_id": channel.agent_id,
        "conversations_24h": channel.conversations_24h,
        "first_response_ms": channel.first_response_ms,
        "live_since": channel.live_since,
        "uptime": channel.uptime,
        "error_rate": channel.error_rate,
        "greeting": channel.greeting,
        "allowed_domains": channel.allowed_domains,
        "config": _redact(channel.config),
        "last_event_at": channel.last_event_at,
        "created_at": channel.created_at,
        "updated_at": channel.updated_at,
    }


def _integration_metadata(integration: Integration) -> dict[str, Any]:
    return {
        "id": integration.id,
        "provider": integration.provider,
        "name": integration.name,
        "status": integration.status,
        "config": public_integration_config(integration.config or {}, integration.provider),
        "has_credentials": bool(integration.credentials_encrypted),
        "last_synced_at": integration.last_synced_at,
        "created_at": integration.created_at,
        "updated_at": integration.updated_at,
    }


def _tool_metadata(tool: Tool) -> dict[str, Any]:
    return {
        "id": tool.id,
        "name": tool.name,
        "kind": tool.kind,
        "method": tool.method,
        "endpoint": tool.endpoint,
        "description": tool.description,
        "parameters": _redact(tool.parameters),
        "headers": _redact(tool.headers),
        "auth_type": tool.auth_type,
        "auth_header_name": tool.auth_header_name,
        "auth_username": tool.auth_username,
        "timeout_seconds": tool.timeout_seconds,
        "max_retries": tool.max_retries,
        "status": tool.status,
        "agent_ids": tool.agent_ids,
        "usage_count": tool.usage_count,
        "error_count": tool.error_count,
        "last_called_at": tool.last_called_at,
        "created_at": tool.created_at,
        "updated_at": tool.updated_at,
    }


def _phone_number_metadata(number: PhoneNumber) -> dict[str, Any]:
    return {
        "id": number.id,
        "number": number.number,
        "label": number.label,
        "provider": number.provider,
        "region": number.region,
        "agent_id": number.agent_id,
        "status": number.status,
        "inbound": number.inbound,
        "monthly_cost": number.monthly_cost,
        "sip_uri": number.sip_uri,
        "sip_username": number.sip_username,
        "has_sip_secret": bool(number.sip_secret),
        "recording_enabled": number.recording_enabled,
        "consent_message": number.consent_message,
        "carrier_config": _redact(number.carrier_config),
        "created_at": number.created_at,
        "updated_at": number.updated_at,
    }


def _webhook_endpoint_metadata(endpoint: WebhookEndpoint) -> dict[str, Any]:
    return {
        "id": endpoint.id,
        "url": endpoint.url,
        "description": endpoint.description,
        "events": endpoint.events,
        "status": endpoint.status,
        "has_secret": bool(endpoint.secret),
        "max_retries": endpoint.max_retries,
        "failure_count": endpoint.failure_count,
        "last_delivery_at": endpoint.last_delivery_at,
        "last_error": endpoint.last_error,
        "created_at": endpoint.created_at,
        "updated_at": endpoint.updated_at,
    }


# (payload key, model, keyset sort columns, per-row projection)
_SECTIONS: tuple[tuple[str, Any, tuple[str, ...], Callable[[Any], Any]], ...] = (
    ("agents", Agent, ("created_at",), _dump),
    ("conversations", Conversation, ("started_at",), _dump),
    ("end_users", EndUser, ("created_at",), _dump),
    ("campaigns", OutboundCampaign, ("created_at",), _dump),
    ("campaign_contacts", CampaignContact, ("campaign_id", "phone"), _dump),
    ("calls", Call, ("started_at",), _dump),
    ("knowledge_documents", KnowledgeDocument, ("created_at",), _knowledge_metadata),
    ("channels", ChannelDeployment, ("created_at",), _channel_metadata),
    ("integrations", Integration, ("created_at",), _integration_metadata),
    ("guardrails", Guardrail, ("created_at",), _dump),
    ("procedures", Procedure, ("created_at",), _dump),
    ("workflow", AgentWorkflow, ("created_at",), _dump),
    ("workflow_routing_tests", WorkflowRoutingTest, ("created_at",), _workflow_routing_test),
    ("tools", Tool, ("created_at",), _tool_metadata),
    ("tests", AgentTest, ("created_at",), _dump),
    ("test_runs", TestRun, ("created_at",), _dump),
    ("versions", AgentVersion, ("created_at",), _dump),
    ("issues", Issue, ("created_at",), _dump),
    ("phone_numbers", PhoneNumber, ("created_at",), _phone_number_metadata),
    ("webhook_endpoints", WebhookEndpoint, ("created_at",), _webhook_endpoint_metadata),
)


# ---------------------------------------------------------------------------
# Batching
# ---------------------------------------------------------------------------


def _keyset_predicate(columns: list[Any], values: list[Any]) -> Any:
    """Lexicographic ``(c1, c2, ...) > (v1, v2, ...)`` without NULL sort keys."""

    clauses = []
    for index, column in enumerate(columns):
        parts = [columns[position] == values[position] for position in range(index)]
        parts.append(column > values[index])
        clauses.append(and_(*parts))
    return or_(*clauses)


def _iter_batches(
    session: Any,
    model: Any,
    sort_columns: tuple[str, ...],
    batch_size: int,
) -> Generator[list[Any], None, None]:
    """Yield at most ``batch_size`` rows per round using keyset pagination.

    Ordering is the section's sort columns followed by the primary key ``id`` as
    a deterministic tie-breaker, so the same snapshot always streams in the same
    order.
    """

    columns = [getattr(model, name) for name in sort_columns]
    primary_key = model.id
    last: list[Any] | None = None
    while True:
        statement = select(model)
        if last is not None:
            statement = statement.where(_keyset_predicate([*columns, primary_key], last))
        statement = statement.order_by(*columns, primary_key).limit(batch_size)
        rows = session.exec(statement).all()
        if not rows:
            return
        yield rows
        if len(rows) < batch_size:
            return
        tail = rows[-1]
        last = [getattr(tail, name) for name in sort_columns] + [tail.id]


# ---------------------------------------------------------------------------
# Artifact directory helpers
# ---------------------------------------------------------------------------


def _export_directory(settings: Settings) -> Path:
    configured = settings.export_dir.strip()
    if configured:
        return Path(configured).expanduser()
    return Path(tempfile.gettempdir()) / "oneone-exports"


def _free_disk_bytes(path: str | Path) -> int:
    probe = Path(path)
    while not probe.exists():
        if probe.parent == probe:
            break
        probe = probe.parent
    return shutil.disk_usage(probe).free


def cleanup_stale_exports(
    *, older_than_seconds: int | None = None, now: datetime | None = None
) -> int:
    """Remove leftover artifacts older than the TTL. Returns how many were gone."""

    settings = get_settings()
    directory = _export_directory(settings)
    if not directory.is_dir():
        return 0
    ttl = (
        settings.export_artifact_ttl_seconds
        if older_than_seconds is None
        else older_than_seconds
    )
    reference = now or utcnow()
    cutoff = reference.timestamp() - max(0, ttl)
    removed = 0
    for candidate in directory.glob(f"{_ARTIFACT_PREFIX}*{_ARTIFACT_SUFFIX}"):
        try:
            if candidate.stat().st_mtime <= cutoff:
                candidate.unlink()
                removed += 1
        except FileNotFoundError:
            continue
        except OSError:
            continue
    return removed


# ---------------------------------------------------------------------------
# Streaming writer
# ---------------------------------------------------------------------------


def _json_bytes(value: Any) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def _write(handle: Any, data: bytes) -> None:
    handle.write(data)


class _ArtifactWriter:
    """Track bytes as they are written and abort past ``export_max_bytes``."""

    def __init__(self, handle: Any, max_bytes: int) -> None:
        self._handle = handle
        self._max_bytes = max_bytes
        self.bytes_written = 0
        self._first_member = True

    def raw(self, data: bytes) -> None:
        self.bytes_written += len(data)
        if self._max_bytes and self.bytes_written > self._max_bytes:
            raise ExportTooLargeError(
                f"export artifact exceeds the {self._max_bytes} byte limit"
            )
        _write(self._handle, data)

    def text(self, value: str) -> None:
        self.raw(value.encode("utf-8"))

    def key(self, name: str) -> None:
        if not self._first_member:
            self.raw(b",")
        self._first_member = False
        self.raw(b'"' + name.encode("utf-8") + b'":')


def _stream_export(
    session: Any,
    workspace: Any,
    writer: _ArtifactWriter,
    now: datetime,
    batch_size: int,
) -> dict[str, int]:
    counts: dict[str, int] = {}
    writer.text("{")
    writer.key("schema_version")
    writer.raw(_json_bytes(EXPORT_SCHEMA_VERSION))
    writer.key("generated_at")
    writer.raw(_json_bytes(jsonable_encoder(now)))
    writer.key("workspace_id")
    writer.raw(_json_bytes(workspace.id))
    writer.key("workspace")
    writer.raw(_json_bytes(jsonable_encoder(_workspace_metadata(workspace))))

    for key, model, sort_columns, projection in _SECTIONS:
        writer.key(key)
        writer.raw(b"[")
        first_row = True
        total = 0
        for batch in _iter_batches(session, model, sort_columns, batch_size):
            for row in batch:
                if not first_row:
                    writer.raw(b",")
                first_row = False
                writer.raw(_json_bytes(jsonable_encoder(projection(row))))
                total += 1
        counts[key] = total
        writer.raw(b"]")

    writer.key("counts")
    writer.raw(_json_bytes(counts))
    writer.text("}")
    return counts


# ---------------------------------------------------------------------------
# Transaction snapshot
# ---------------------------------------------------------------------------


def _prepare_consistent_snapshot(session: Any) -> None:
    """Start one read transaction so counts and records agree.

    PostgreSQL needs ``REPEATABLE READ`` requested before its first read. SQLite
    already snapshots once a transaction is open, but pysqlite does not begin one
    for plain ``SELECT``; a guarded ``BEGIN`` closes that gap.
    """

    dialect = session.get_bind().dialect.name
    if dialect == "postgresql":
        try:
            session.connection().exec_driver_sql(
                "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"
            )
        except DBAPIError:
            # A previous read already opened a transaction; restart it so the
            # isolation level can be requested before the export reads.
            session.rollback()
            session.connection().exec_driver_sql(
                "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"
            )
    elif dialect == "sqlite":
        try:
            session.connection().exec_driver_sql("BEGIN")
        except OperationalError:
            # Already inside a transaction, which already holds the snapshot.
            pass


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def build_export_artifact(
    *,
    workspace: Any,
    engine: Any = None,
    session: Any = None,
    now: datetime | None = None,
) -> ExportArtifact:
    """Stream a tenant archive to a temp file and return its metadata.

    Reads happen as bounded keyset batches inside one transaction. The whole
    payload is never materialized in memory; only the artifact path is returned.
    On any error the partial file is removed and the error re-raised.
    """

    settings = get_settings()
    generated_at = now or utcnow()
    batch_size = settings.export_batch_size

    cleanup_stale_exports(now=generated_at)

    directory = _export_directory(settings)
    directory.mkdir(parents=True, exist_ok=True)
    if _free_disk_bytes(directory) < settings.export_min_free_bytes:
        raise ExportUnavailableError(
            "Not enough free disk space to start a workspace export"
        )

    EXPORT_GATE.acquire(settings.export_concurrency_limit)

    owns_session = False
    artifact_path: str | None = None
    try:
        if session is None:
            bound_engine = engine if engine is not None else get_engine()
            session = TenantSession(bound_engine, workspace_id=workspace.id)
            owns_session = True

        handle = tempfile.NamedTemporaryFile(
            delete=False,
            dir=directory,
            prefix=_ARTIFACT_PREFIX,
            suffix=_ARTIFACT_SUFFIX,
        )
        artifact_path = handle.name
        try:
            _prepare_consistent_snapshot(session)
            writer = _ArtifactWriter(handle, settings.export_max_bytes)
            counts = _stream_export(session, workspace, writer, generated_at, batch_size)
            handle.flush()
            os.fsync(handle.fileno())
        finally:
            handle.close()

        return ExportArtifact(
            path=artifact_path,
            filename=f"{workspace.slug}-data-export.json",
            counts=counts,
            generated_at=generated_at,
        )
    except BaseException:  # noqa: B036 - cleanup must run for interrupts too
        if artifact_path is not None:
            try:
                os.unlink(artifact_path)
            except FileNotFoundError:
                pass
        raise
    finally:
        try:
            if owns_session:
                session.close()
            elif session is not None:
                # End the caller's snapshot transaction so the connection is not
                # held for the duration of the download. The caller still owns
                # the Session object itself.
                session.rollback()
        except Exception:
            pass
        EXPORT_GATE.release()
