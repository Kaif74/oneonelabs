"""PostgreSQL capture, integrity and restore primitives.

The tooling uses PostgreSQL's own ``pg_dump``/``pg_restore`` custom format.  It
never renders a password into argv or logs: credentials are decoded from the
configured URL and supplied to the child process through a temporary
``PGPASSFILE``.  Every function discovers tables and revisions from the
database instead of hard-coding the current model set.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, make_url

from app.backup.errors import (
    BackupError,
    CompatibilityError,
    DatabaseToolError,
    RestoreError,
)

_SUPPORTED_DRIVERS = {"postgresql+psycopg"}
_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")
_SYSTEM_SCHEMAS = ("pg_catalog", "information_schema", "pg_toast")
_MAX_ERROR_CHARS = 2000
logger = logging.getLogger("oneone.backup")


@dataclass(frozen=True)
class ConnectionInfo:
    host: str | None
    port: int | None
    username: str | None
    database: str
    password: str | None = field(repr=False, default=None)
    sslmode: str | None = None
    socket_host: bool = False

    def __repr__(self) -> str:  # pragma: no cover - defensive redaction
        return (
            f"ConnectionInfo(host={self.host!r}, port={self.port!r}, "
            f"username={self.username!r}, password='***', database={self.database!r})"
        )


@dataclass(frozen=True)
class ServerInfo:
    version: str
    version_num: int
    database_name: str
    current_user: str
    encoding: str


@dataclass(frozen=True)
class ActivitySnapshot:
    active_runtime_sessions: int
    queued_knowledge_jobs: int
    running_knowledge_jobs: int
    queued_knowledge_index_jobs: int
    running_knowledge_index_jobs: int
    active_campaign_jobs: int
    in_progress_calls: int
    running_campaigns: int
    active_recording_jobs: int = 0
    active_webhook_deliveries: int = 0

    @property
    def idle(self) -> bool:
        return (
            self.active_runtime_sessions == 0
            and self.queued_knowledge_jobs == 0
            and self.running_knowledge_jobs == 0
            and self.queued_knowledge_index_jobs == 0
            and self.running_knowledge_index_jobs == 0
            and self.active_campaign_jobs == 0
            and self.active_recording_jobs == 0
            and self.active_webhook_deliveries == 0
        )

    @property
    def dispatch_risk(self) -> bool:
        return bool(
            self.in_progress_calls
            or self.running_campaigns
            or self.queued_knowledge_jobs
            or self.running_knowledge_jobs
            or self.queued_knowledge_index_jobs
            or self.running_knowledge_index_jobs
            or self.active_campaign_jobs
            or self.active_recording_jobs
            or self.active_webhook_deliveries
        )

    def as_dict(self) -> dict[str, int | bool]:
        return {
            "active_runtime_sessions": self.active_runtime_sessions,
            "queued_knowledge_jobs": self.queued_knowledge_jobs,
            "running_knowledge_jobs": self.running_knowledge_jobs,
            "queued_knowledge_index_jobs": self.queued_knowledge_index_jobs,
            "running_knowledge_index_jobs": self.running_knowledge_index_jobs,
            "active_campaign_jobs": self.active_campaign_jobs,
            "active_recording_jobs": self.active_recording_jobs,
            "active_webhook_deliveries": self.active_webhook_deliveries,
            "in_progress_calls": self.in_progress_calls,
            "running_campaigns": self.running_campaigns,
            "idle": self.idle,
            "dispatch_risk": self.dispatch_risk,
        }


@dataclass(frozen=True)
class DumpInfo:
    size_bytes: int
    sha256: str
    pg_dump_version: str
    server_version: str
    database_name: str
    duration_seconds: float


@dataclass(frozen=True)
class RestoreInfo:
    duration_seconds: float
    revision: str


def redact(value: str) -> str:
    """Best-effort removal of URL credentials from diagnostic text."""

    if not value:
        return value
    return re.sub(r"(?i)(://[^:/@\s]+):[^@\s]+@", r"\1:***@", value)


def normalize_database_url(database_url: str) -> str:
    """Map plain ``postgresql://`` URLs to the psycopg 3 driver.

    SQLAlchemy would otherwise select psycopg2, which the released image does
    not ship.
    """

    for prefix in ("postgresql://", "postgres://"):
        if database_url.startswith(prefix):
            return "postgresql+psycopg://" + database_url[len(prefix) :]
    return database_url


def parse_postgres_url(database_url: str) -> ConnectionInfo:
    try:
        url: URL = make_url(normalize_database_url(database_url))
    except Exception as exc:  # noqa: BLE001 - SQLAlchemy raises several types
        raise CompatibilityError("Database URL could not be parsed") from exc
    if url.drivername not in _SUPPORTED_DRIVERS:
        raise CompatibilityError(
            "Backup tooling requires a PostgreSQL database URL "
            "(postgresql+psycopg://...); SQLite and other engines are unsupported"
        )
    if not url.database:
        raise CompatibilityError("Database URL must include a database name")
    host = url.host
    socket_host = bool(host and host.startswith("/"))
    query = dict(url.query)
    sslmode = str(query.get("sslmode")) if query.get("sslmode") else None
    return ConnectionInfo(
        host=host,
        port=url.port,
        username=url.username,
        password=url.password,
        database=url.database,
        sslmode=sslmode,
        socket_host=socket_host,
    )


def _engine(database_url: str):
    return create_engine(normalize_database_url(database_url), pool_pre_ping=True)


def server_info(database_url: str) -> ServerInfo:
    engine = _engine(database_url)
    try:
        with engine.connect() as connection:
            row = connection.execute(
                text(
                    "SELECT current_database(), current_user, "
                    "current_setting('server_version'), "
                    "current_setting('server_version_num')::int, "
                    "(SELECT pg_encoding_to_char(encoding) FROM pg_database "
                    " WHERE datname = current_database())"
                )
            ).one()
    except Exception as exc:  # noqa: BLE001
        raise DatabaseToolError(f"Could not read PostgreSQL server information: {exc}") from exc
    finally:
        engine.dispose()
    return ServerInfo(
        version=str(row[2]),
        version_num=int(row[3]),
        database_name=str(row[0]),
        current_user=str(row[1]),
        encoding=str(row[4]),
    )


def migration_revision(database_url: str) -> str:
    engine = _engine(database_url)
    try:
        with engine.connect() as connection:
            present = connection.execute(
                text("SELECT to_regclass('public.alembic_version')")
            ).scalar()
            if present is None:
                raise CompatibilityError(
                    "Database has no Alembic revision; apply migrations before backup"
                )
            rows = connection.execute(text("SELECT version_num FROM alembic_version")).all()
    except CompatibilityError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise DatabaseToolError(f"Could not read the database migration revision: {exc}") from exc
    finally:
        engine.dispose()
    if len(rows) != 1:
        raise CompatibilityError("Database Alembic revision table is not in a single-head state")
    return str(rows[0][0])


def _column_exists(connection, table: str, column: str) -> bool:
    return bool(
        connection.execute(
            text(
                "SELECT 1 FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = :table AND column_name = :column"
            ),
            {"table": table, "column": column},
        ).scalar()
    )


def _table_exists(connection, table: str) -> bool:
    return bool(connection.execute(
        text("SELECT to_regclass(:qualified)"), {"qualified": f"public.{table}"}
    ).scalar())


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        resolved = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
        return resolved.astimezone(UTC).isoformat().replace("+00:00", "Z")
    return str(value)


def installation_identity(database_url: str) -> dict[str, Any] | None:
    """Read the customer installation identity and clock/entitlement metadata.

    Returns ``None`` when the licensing tables or the singleton row do not
    exist, so archives captured from installations that predate licensing remain
    compatible. Only non-secret metadata is returned; the signed entitlement
    stays in the database dump and no signing material is ever read.
    """

    engine = _engine(database_url)
    try:
        with engine.connect() as connection:
            if not _table_exists(connection, "app_license_identity"):
                return None
            columns = {
                row[0]
                for row in connection.execute(
                    text(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema = 'public' AND table_name = 'app_license_identity'"
                    )
                ).all()
            }
            wanted = [
                column
                for column in (
                    "installation_id",
                    "current_entitlement_id",
                    "last_observed_at",
                    "clock_anomaly_at",
                    "rotated_at",
                    "previous_installation_id",
                )
                if column in columns
            ]
            if "installation_id" not in wanted:
                return None
            row = connection.execute(
                text(
                    "SELECT "
                    + ", ".join(wanted)
                    + " FROM app_license_identity WHERE id = 'installation'"
                )
            ).first()
            if row is None:
                return None
            record = dict(zip(wanted, row, strict=True))
            identity: dict[str, Any] = {
                "id": record.get("installation_id"),
                "last_observed_at": _iso(record.get("last_observed_at")),
                "clock_anomaly_at": _iso(record.get("clock_anomaly_at")),
                "rotated_at": _iso(record.get("rotated_at")),
                "previous_installation_id": record.get("previous_installation_id"),
            }
            entitlement_id = record.get("current_entitlement_id")
            entitlement: dict[str, Any] | None = None
            if entitlement_id and _table_exists(connection, "app_license_entitlements"):
                entitlement_columns = {
                    item[0]
                    for item in connection.execute(
                        text(
                            "SELECT column_name FROM information_schema.columns "
                            "WHERE table_schema = 'public' "
                            "AND table_name = 'app_license_entitlements'"
                        )
                    ).all()
                }
                selected = [
                    column
                    for column in ("id", "installation_id", "days", "release", "expires_at")
                    if column in entitlement_columns
                ]
                entitlement_row = connection.execute(
                    text(
                        "SELECT "
                        + ", ".join(selected)
                        + " FROM app_license_entitlements WHERE id = :id"
                    ),
                    {"id": entitlement_id},
                ).first()
                if entitlement_row is not None:
                    entitlement = {}
                    for column, value in zip(selected, entitlement_row, strict=True):
                        entitlement[column] = (
                            _iso(value) if column.endswith("_at") else value
                        )
            identity["entitlement"] = entitlement
    except Exception as exc:  # noqa: BLE001
        raise DatabaseToolError(
            f"Could not read the installation license identity: {exc}"
        ) from exc
    finally:
        engine.dispose()
    return identity


def rewrite_installation_identity(
    database_url: str,
    *,
    installation_id: str,
    previous_installation_id: str | None,
    now: datetime | None = None,
) -> int:
    """Point the installation at a new identity during a replacement restore.

    The monotonic clock observation (``last_observed_at``/``clock_anomaly_at``)
    is deliberately preserved and the entitlement pointer is cleared, so a
    restore or identity change can never reset an expired pass or silently
    extend access. Callers must validate the target identity first.
    """

    timestamp = now or datetime.now(UTC)
    engine = _engine(database_url)
    try:
        with engine.begin() as connection:
            if not _table_exists(connection, "app_license_identity"):
                raise DatabaseToolError(
                    "The installation identity table is missing; cannot replace the identity"
                )
            result = connection.execute(
                text(
                    "UPDATE app_license_identity SET installation_id = :new_id, "
                    "previous_installation_id = :previous_id, "
                    "current_entitlement_id = NULL, rotated_at = :now, updated_at = :now "
                    "WHERE id = 'installation'"
                ),
                {
                    "new_id": installation_id,
                    "previous_id": previous_installation_id,
                    "now": timestamp,
                },
            )
            return int(result.rowcount or 0)
    except DatabaseToolError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise DatabaseToolError(
            f"Could not rewrite the installation license identity: {exc}"
        ) from exc
    finally:
        engine.dispose()


def activity_snapshot(database_url: str) -> ActivitySnapshot:
    counts = {
        "active_runtime_sessions": 0,
        "queued_knowledge_jobs": 0,
        "running_knowledge_jobs": 0,
        "queued_knowledge_index_jobs": 0,
        "running_knowledge_index_jobs": 0,
        "active_campaign_jobs": 0,
        "active_recording_jobs": 0,
        "active_webhook_deliveries": 0,
        "in_progress_calls": 0,
        "running_campaigns": 0,
    }
    engine = _engine(database_url)
    try:
        with engine.connect() as connection:
            if _table_exists(connection, "runtime_sessions") and _column_exists(
                connection, "runtime_sessions", "status"
            ):
                counts["active_runtime_sessions"] = int(
                    connection.execute(
                        text("SELECT count(*) FROM runtime_sessions WHERE status = 'active'")
                    ).scalar()
                    or 0
                )
            if _table_exists(connection, "knowledge_jobs") and _column_exists(
                connection, "knowledge_jobs", "status"
            ):
                counts["queued_knowledge_jobs"] = int(
                    connection.execute(
                        text("SELECT count(*) FROM knowledge_jobs WHERE status = :status"),
                        {"status": "queued"},
                    ).scalar()
                    or 0
                )
                counts["running_knowledge_jobs"] = int(
                    connection.execute(
                        text("SELECT count(*) FROM knowledge_jobs WHERE status = :status"),
                        {"status": "running"},
                    ).scalar()
                    or 0
                )
            # Index-build jobs are a separate durable lifecycle from document
            # jobs. A queued or running build is a dispatch-capable writer that
            # must quiesce before a consistent capture, exactly like a document
            # job.
            if _table_exists(connection, "knowledge_index_jobs") and _column_exists(
                connection, "knowledge_index_jobs", "status"
            ):
                counts["queued_knowledge_index_jobs"] = int(
                    connection.execute(
                        text(
                            "SELECT count(*) FROM knowledge_index_jobs "
                            "WHERE status = :status"
                        ),
                        {"status": "queued"},
                    ).scalar()
                    or 0
                )
                counts["running_knowledge_index_jobs"] = int(
                    connection.execute(
                        text(
                            "SELECT count(*) FROM knowledge_index_jobs "
                            "WHERE status = :status"
                        ),
                        {"status": "running"},
                    ).scalar()
                    or 0
                )
            # Campaign dispatch jobs are durable writers: a queued or in-flight
            # job can still create a call, attempt row or carrier request after
            # the dump starts. They must quiesce for a consistent capture.
            if _table_exists(connection, "campaign_dispatch_jobs") and _column_exists(
                connection, "campaign_dispatch_jobs", "status"
            ):
                counts["active_campaign_jobs"] = int(
                    connection.execute(
                        text(
                            "SELECT count(*) FROM campaign_dispatch_jobs "
                            "WHERE status IN "
                            "('queued','claimed','dialing','accepted','ambiguous')"
                        )
                    ).scalar()
                    or 0
                )
            if _table_exists(connection, "recording_jobs") and _column_exists(
                connection, "recording_jobs", "status"
            ):
                counts["active_recording_jobs"] = int(
                    connection.execute(
                        text(
                            "SELECT count(*) FROM recording_jobs "
                            "WHERE status IN ('queued','running')"
                        )
                    ).scalar()
                    or 0
                )
            # Webhook delivery jobs are durable writers too: a queued or running
            # delivery can still POST to a customer receiver after the dump
            # starts, so it must quiesce for a consistent capture.
            if _table_exists(connection, "webhook_delivery_jobs") and _column_exists(
                connection, "webhook_delivery_jobs", "status"
            ):
                counts["active_webhook_deliveries"] = int(
                    connection.execute(
                        text(
                            "SELECT count(*) FROM webhook_delivery_jobs "
                            "WHERE status IN ('queued','running')"
                        )
                    ).scalar()
                    or 0
                )
            if _table_exists(connection, "calls") and _column_exists(
                connection, "calls", "status"
            ):
                counts["in_progress_calls"] = int(
                    connection.execute(
                        text("SELECT count(*) FROM calls WHERE status = 'in_progress'")
                    ).scalar()
                    or 0
                )
            if _table_exists(connection, "outbound_campaigns") and _column_exists(
                connection, "outbound_campaigns", "status"
            ):
                counts["running_campaigns"] = int(
                    connection.execute(
                        text("SELECT count(*) FROM outbound_campaigns WHERE status = 'running'")
                    ).scalar()
                    or 0
                )
    except Exception as exc:  # noqa: BLE001
        raise DatabaseToolError(f"Could not read database write activity: {exc}") from exc
    finally:
        engine.dispose()
    return ActivitySnapshot(**counts)


def wait_for_idle(
    database_url: str, timeout_seconds: int, *, poll_seconds: float = 2.0
) -> ActivitySnapshot:
    deadline = time.monotonic() + max(0, timeout_seconds)
    snapshot = activity_snapshot(database_url)
    while not snapshot.idle and time.monotonic() < deadline:
        time.sleep(max(0.05, min(poll_seconds, 5.0)))
        snapshot = activity_snapshot(database_url)
    return snapshot


def _pg_binary(name: str, explicit: str | None, env_name: str) -> str:
    candidate = explicit or os.environ.get(env_name) or shutil.which(name)
    if not candidate:
        raise DatabaseToolError(
            f"{name} was not found. Install the PostgreSQL client tools or set {env_name}."
        )
    return candidate


def _version_line(binary: str) -> str:
    try:
        completed = subprocess.run(
            [binary, "--version"], capture_output=True, text=True, timeout=30, check=False
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise DatabaseToolError(f"Could not run {Path(binary).name}") from exc
    if completed.returncode != 0:
        raise DatabaseToolError(f"{Path(binary).name} --version failed")
    return completed.stdout.strip() or completed.stderr.strip()


def _major(version_text: str) -> int:
    match = re.search(r"(\d+)", version_text)
    if not match:
        raise DatabaseToolError("PostgreSQL client version could not be parsed")
    return int(match.group(1))


def _pgpass_entry(info: ConnectionInfo) -> str | None:
    if not info.password:
        return None
    host = info.host or "localhost"
    port = str(info.port) if info.port else "*"
    database = info.database
    user = info.username or "*"

    def escape(value: str) -> str:
        return value.replace("\\", "\\\\").replace(":", "\\:")

    return ":".join(escape(part) for part in (host, port, database, user, info.password)) + "\n"


class _PgEnvironment:
    """Temporary PGPASSFILE directory that cleans itself up."""

    def __init__(self, info: ConnectionInfo) -> None:
        self._directory: str | None = None
        self.path: Path | None = None
        entry = _pgpass_entry(info)
        if entry is not None:
            self._directory = tempfile.mkdtemp(prefix="oneone-pg-")
            os.chmod(self._directory, 0o700)
            self.path = Path(self._directory) / "pgpass"
            self.path.write_text(entry, encoding="utf-8")
            os.chmod(self.path, 0o600)

    def env(self, info: ConnectionInfo) -> dict[str, str]:
        env = os.environ.copy()
        for key in ("PGPASSWORD", "PGSERVICE", "PGSERVICEFILE"):
            env.pop(key, None)
        env["PGCONNECT_TIMEOUT"] = "15"
        env.setdefault("PGCLIENTENCODING", "UTF8")
        if self.path is not None:
            env["PGPASSFILE"] = str(self.path)
        if info.host:
            env["PGHOST"] = info.host
        if info.port:
            env["PGPORT"] = str(info.port)
        if info.username:
            env["PGUSER"] = info.username
        if info.sslmode:
            env["PGSSLMODE"] = info.sslmode
        return env

    def close(self) -> None:
        if self._directory:
            directory = Path(self._directory)
            shutil.rmtree(directory, ignore_errors=True)
            if directory.exists():
                logger.error("PostgreSQL credential file could not be removed: %s", directory)
            self._directory = None
            self.path = None


def _sanitize_error(raw: str, *secrets: str | None) -> str:
    text_value = redact(raw or "")
    for secret in secrets:
        if secret:
            text_value = text_value.replace(secret, "***")
    text_value = text_value.strip()
    if len(text_value) > _MAX_ERROR_CHARS:
        text_value = text_value[:_MAX_ERROR_CHARS] + "..."
    return text_value


def _connection_args(info: ConnectionInfo) -> list[str]:
    args = [f"--dbname={info.database}"]
    if info.host:
        args.append(f"--host={info.host}")
    if info.port:
        args.append(f"--port={info.port}")
    if info.username:
        args.append(f"--username={info.username}")
    return args


def _sha256_file(path: Path) -> tuple[str, int]:
    import hashlib

    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            size += len(chunk)
            digest.update(chunk)
    return digest.hexdigest(), size


def dump_database(
    database_url: str,
    destination: str | Path,
    *,
    timeout_seconds: int = 1800,
    pg_dump: str | None = None,
) -> DumpInfo:
    info = parse_postgres_url(database_url)
    server = server_info(database_url)
    binary = _pg_binary("pg_dump", pg_dump, "ONEONE_PG_DUMP")
    version_line = _version_line(binary)
    client_major = _major(version_line)
    server_major = server.version_num // 10000
    if client_major != server_major:
        raise CompatibilityError(
            f"pg_dump {client_major} does not match PostgreSQL server {server_major}. "
            "Install the matching PostgreSQL client major (the released image ships "
            "client 16 for the Compose PostgreSQL 16 database)."
        )

    target = Path(destination)
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if target.exists():
        raise DatabaseToolError("Database dump destination already exists")
    partial = target.with_name(f".{target.name}.oneone-part")
    environment = _PgEnvironment(info)
    started = time.monotonic()
    try:
        args = [
            binary,
            "--format=custom",
            "--compress=6",
            "--no-owner",
            "--no-privileges",
            "--lock-wait-timeout=30s",
            *_connection_args(info),
            f"--file={partial}",
        ]
        completed = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
            env=environment.env(info),
        )
        if completed.returncode != 0:
            raise DatabaseToolError(
                "pg_dump failed: "
                + _sanitize_error(completed.stderr, info.password)
            )
        if not partial.is_file() or partial.stat().st_size == 0:
            raise DatabaseToolError("pg_dump produced no output")
        os.replace(partial, target)
        os.chmod(target, 0o600)
    except subprocess.TimeoutExpired as exc:
        partial.unlink(missing_ok=True)
        raise DatabaseToolError("pg_dump exceeded its time limit") from exc
    except DatabaseToolError:
        partial.unlink(missing_ok=True)
        raise
    except OSError as exc:
        partial.unlink(missing_ok=True)
        raise DatabaseToolError("Could not write the database dump") from exc
    finally:
        environment.close()
    digest, size = _sha256_file(target)
    return DumpInfo(
        size_bytes=size,
        sha256=digest,
        pg_dump_version=version_line,
        server_version=server.version,
        database_name=server.database_name,
        duration_seconds=round(time.monotonic() - started, 3),
    )


def list_dump(dump_path: str | Path, *, pg_restore: str | None = None) -> dict[str, Any]:
    path = Path(dump_path)
    if not path.is_file():
        raise DatabaseToolError("Database dump file is missing")
    with path.open("rb") as handle:
        if handle.read(5) != b"PGDMP":
            raise DatabaseToolError("Database dump is not a PostgreSQL custom-format archive")
    binary = _pg_binary("pg_restore", pg_restore, "ONEONE_PG_RESTORE")
    version_line = _version_line(binary)
    try:
        completed = subprocess.run(
            [binary, "--list", str(path)],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise DatabaseToolError("pg_restore --list exceeded its time limit") from exc
    if completed.returncode != 0:
        raise DatabaseToolError(
            "pg_restore --list failed: " + _sanitize_error(completed.stderr)
        )
    entries = [line for line in completed.stdout.splitlines() if line.strip()]
    return {
        "entries": len(entries),
        "pg_restore_version": version_line,
        "size_bytes": path.stat().st_size,
    }


def ensure_fresh_target(database_url: str) -> None:
    engine = _engine(database_url)
    try:
        with engine.connect() as connection:
            count = int(
                connection.execute(
                    text(
                        "SELECT count(*) FROM pg_class c "
                        "JOIN pg_namespace n ON n.oid = c.relnamespace "
                        "WHERE n.nspname NOT IN ('pg_catalog', 'information_schema', 'pg_toast') "
                        "AND c.relkind IN ('r', 'p', 'v', 'm', 'S', 'f')"
                    )
                ).scalar()
                or 0
            )
    except Exception as exc:  # noqa: BLE001
        raise DatabaseToolError(f"Could not inspect the restore target: {exc}") from exc
    finally:
        engine.dispose()
    if count:
        raise RestoreError(
            "Target database is not empty. Restore only into a freshly created database; "
            "the existing database was not modified."
        )


def restore_database(
    database_url: str,
    dump_path: str | Path,
    *,
    expected_revision: str,
    timeout_seconds: int = 3600,
    pg_restore: str | None = None,
) -> RestoreInfo:
    info = parse_postgres_url(database_url)
    list_dump(dump_path, pg_restore=pg_restore)
    ensure_fresh_target(database_url)
    binary = _pg_binary("pg_restore", pg_restore, "ONEONE_PG_RESTORE")
    server_version_num = server_info(database_url).version_num
    if _major(_version_line(binary)) != server_version_num // 10000:
        raise CompatibilityError(
            "pg_restore major version does not match the target PostgreSQL server; "
            "install the matching client tools"
        )
    environment = _PgEnvironment(info)
    started = time.monotonic()
    try:
        args = [
            binary,
            "--no-owner",
            "--no-privileges",
            "--single-transaction",
            "--exit-on-error",
            *_connection_args(info),
            str(dump_path),
        ]
        completed = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
            env=environment.env(info),
        )
        if completed.returncode != 0:
            raise DatabaseToolError(
                "pg_restore failed: " + _sanitize_error(completed.stderr, info.password)
            )
    except subprocess.TimeoutExpired as exc:
        raise DatabaseToolError("pg_restore exceeded its time limit") from exc
    finally:
        environment.close()
    restored = migration_revision(database_url)
    if restored != expected_revision:
        raise RestoreError(
            "The database was restored but its migration revision "
            f"({restored}) does not match the backup manifest ({expected_revision}). "
            "Do not start the application; drop and recreate the target database."
        )
    return RestoreInfo(
        duration_seconds=round(time.monotonic() - started, 3),
        revision=restored,
    )


def grant_runtime_role(database_url: str, role: str) -> None:
    if not _IDENTIFIER_RE.match(role):
        raise BackupError("Runtime role name is not a safe PostgreSQL identifier")
    engine = _engine(database_url)
    preparer = engine.dialect.identifier_preparer
    quoted_database = preparer.quote(engine.url.database)
    quoted_role = preparer.quote(role)
    statements = [
        f"GRANT CONNECT ON DATABASE {quoted_database} TO {quoted_role}",
        f"GRANT USAGE ON SCHEMA public TO {quoted_role}",
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {quoted_role}",
        f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {quoted_role}",
        f"ALTER DEFAULT PRIVILEGES IN SCHEMA public "
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {quoted_role}",
        f"ALTER DEFAULT PRIVILEGES IN SCHEMA public "
        f"GRANT USAGE, SELECT ON SEQUENCES TO {quoted_role}",
    ]
    try:
        with engine.begin() as connection:
            for statement in statements:
                connection.exec_driver_sql(statement)
    except Exception as exc:  # noqa: BLE001
        raise BackupError(f"Could not grant runtime-role access: {exc}") from exc
    finally:
        engine.dispose()
