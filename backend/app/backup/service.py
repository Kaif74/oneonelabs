"""Operator-facing backup, verification, retention and restore workflows."""

from __future__ import annotations

import getpass
import hashlib
import json
import logging
import os
import re
import shutil
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from sqlalchemy import create_engine, inspect, text

from app.backup import artifacts as artifacts_module
from app.backup import database as database_module
from app.backup.bundle import BundleArtifact, BundleReader, create_bundle
from app.backup.constants import BACKUP_FORMAT_VERSION, TOOL_NAME, TOOL_VERSION
from app.backup.crypto import (
    decrypt_container,
    encrypt_container,
    read_container_header,
    validate_passphrase,
)
from app.backup.database import (
    activity_snapshot,
    dump_database,
    ensure_fresh_target,
    grant_runtime_role,
    installation_identity,
    migration_revision,
    normalize_database_url,
    restore_database,
    rewrite_installation_identity,
    server_info,
    wait_for_idle,
)
from app.backup.errors import (
    BackupError,
    CaptureError,
    CompatibilityError,
    IntegrityError,
    ManifestError,
    RestoreError,
    RetentionError,
)
from app.backup.manifest import build_manifest, summarize_manifest, utc_now
from app.backup.quarantine import quarantine_restored_database

logger = logging.getLogger("oneone.backup")

_NAME_RE = re.compile(r"^oneone-backup-(\d{8}T\d{6}Z)-([0-9a-f]{8})\.oneone$")
_INSTALLATION_RE = re.compile(r"^inst_[0-9a-f]{32}$")
_COUNT_TABLES = (
    "workspaces",
    "users",
    "agents",
    "agent_releases",
    "agent_publications",
    "knowledge_documents",
    "knowledge_chunks",
    "knowledge_indexes",
    "knowledge_index_jobs",
    "knowledge_index_versions",
    "conversations",
    "runtime_sessions",
    "provider_connections",
    "tools",
    "integrations",
)
_CONFIG_FIELDS = (
    "environment",
    "frontend_url",
    "allowed_hosts",
    "cors_origins",
    "cookie_secure",
    "session_ttl_days",
    "invite_ttl_hours",
    "password_reset_ttl_minutes",
    "knowledge_max_upload_bytes",
    "knowledge_fetch_max_bytes",
    "knowledge_fetch_timeout_seconds",
    "knowledge_job_max_attempts",
    "knowledge_job_lease_seconds",
    "knowledge_job_retry_backoff_seconds",
    "knowledge_job_retention_days",
    "knowledge_dispatch_grace_seconds",
    "knowledge_recovery_interval_seconds",
    "runtime_session_max_seconds",
    "embedding_dimensions",
    "embedding_model",
    "llm_model",
    "audio_enabled",
    "audio_sample_rate",
    "voice_workspace_max_sessions",
    "voice_installation_max_sessions",
    "voice_ownership_lease_seconds",
    "voice_worker_heartbeat_seconds",
    "voice_worker_drain_seconds",
    "voice_worker_max_sessions",
    "provider_allowed_hosts",
    "allow_installation_llm",
    "allow_local_audio",
)


@dataclass
class CreateOptions:
    backup_dir: Path
    database_url_file: Path | None = None
    storage_dir: Path | None = None
    output: Path | None = None
    label: str = ""
    allow_in_flight: bool = False
    wait_idle_seconds: int = 0
    retain: int = 7
    pg_dump: str | None = None
    passphrase_file: Path | None = None


@dataclass
class RestoreOptions:
    archive: Path
    storage_dir: Path
    secret_key_out: Path
    database_url_file: Path | None = None
    passphrase_file: Path | None = None
    upgrade_schema: bool = False
    runtime_role: str | None = None
    allow_credential_check_failures: bool = False
    pg_restore: str | None = None
    expected_installation_id: str | None = None
    allow_identity_change: bool = False


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canonical_json(payload: Any) -> bytes:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )


def _read_database_url(database_url_file: Path | None) -> str:
    if database_url_file is not None:
        path = Path(database_url_file).expanduser()
        if not path.is_file():
            raise BackupError("Database URL file does not exist")
        try:
            value = path.read_text(encoding="utf-8").splitlines()[0].strip()
        except (OSError, UnicodeDecodeError, IndexError) as exc:
            raise BackupError("Database URL file could not be read") from exc
        if not value:
            raise BackupError("Database URL file is empty")
        return value
    value = os.environ.get("ONEONE_DATABASE_URL", "").strip()
    if not value:
        raise BackupError(
            "Set ONEONE_DATABASE_URL or pass --database-url-file; URLs are never accepted "
            "as command-line arguments"
        )
    return value


def _read_passphrase(passphrase_file: Path | None, *, creating: bool) -> str:
    if passphrase_file is not None:
        path = Path(passphrase_file).expanduser()
        if not path.is_file():
            raise BackupError("Recovery passphrase file does not exist")
        if not artifacts_module.mode_is_private(path):
            raise BackupError(
                "Recovery passphrase file must not be accessible by group or others "
                "(expected mode 0600)"
            )
        try:
            raw = path.read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise BackupError("Recovery passphrase file could not be read") from exc
        passphrase = raw.splitlines()[0] if raw.splitlines() else ""
        validate_passphrase(passphrase, creating=creating)
        return passphrase
    if not sys.stdin.isatty():
        raise BackupError(
            "A terminal is required to prompt for the recovery passphrase; "
            "use --passphrase-file for non-interactive operation"
        )
    passphrase = getpass.getpass("Recovery passphrase: ")
    validate_passphrase(passphrase, creating=creating)
    if creating:
        confirmation = getpass.getpass("Confirm recovery passphrase: ")
        if confirmation != passphrase:
            raise BackupError("Recovery passphrases did not match")
    return passphrase


def _application_version() -> str:
    override = os.environ.get("ONEONE_RELEASE_VERSION", "").strip()
    if override:
        return override
    pyproject = Path(__file__).resolve().parents[2] / "pyproject.toml"
    try:
        import tomllib

        with pyproject.open("rb") as handle:
            data = tomllib.load(handle)
        version = data.get("project", {}).get("version")
        if isinstance(version, str) and version:
            return version
    except (OSError, tomllib.TOMLDecodeError, AttributeError):
        pass
    return TOOL_VERSION


def _installation_configuration() -> dict[str, Any]:
    from app.core.config import get_settings

    settings = get_settings()
    configuration: dict[str, Any] = {}
    for field in _CONFIG_FIELDS:
        configuration[field] = getattr(settings, field, None)
    return configuration


def _validate_label(label: str) -> str:
    if not isinstance(label, str):
        raise CaptureError("Backup label must be text")
    if any(ord(char) < 0x20 for char in label):
        raise CaptureError("Backup label must not contain control characters")
    if len(label) > 120:
        raise CaptureError("Backup label must be at most 120 characters")
    return label


def _secret_key() -> str:
    from app.core.config import get_settings

    secret = get_settings().secret_key
    if not secret or "\x00" in secret:
        raise CaptureError(
            "ONEONE_SECRET_KEY must be configured before creating a backup; it is the "
            "application encryption material stored inside the encrypted payload"
        )
    return secret


def _identity_binding(identity: dict[str, Any] | None) -> tuple[str | None, str | None]:
    """Return the values that must not move while a capture is in progress.

    Clock observation deliberately advances on ordinary status reads, so it is
    not part of the binding. The installation identity and the current
    entitlement identity are.
    """

    record = identity or {}
    entitlement = record.get("entitlement") or {}
    return record.get("id"), entitlement.get("id")


def _installation_section(
    label: str, identity: dict[str, Any] | None
) -> dict[str, Any]:
    """Build the manifest installation section; never includes secrets."""

    section: dict[str, Any] = {"label": label, "id": (identity or {}).get("id")}
    if identity is not None:
        section["identity"] = {
            key: value for key, value in identity.items() if key != "id"
        }
    return section


def _parse_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    candidate = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _database_evidence(database_url: str) -> dict[str, Any]:
    """Capture non-secret database verification evidence used after restore."""

    engine = create_engine(normalize_database_url(database_url), pool_pre_ping=True)
    verification: dict[str, Any] = {
        "counts": {},
        "releases": [],
        "release_count_total": 0,
        "storage_references": 0,
    }
    try:
        inspector = inspect(engine)
        tables = set(inspector.get_table_names())
        with engine.connect() as connection:
            for table in _COUNT_TABLES:
                if table in tables:
                    verification["counts"][table] = int(
                        connection.execute(text(f'SELECT count(*) FROM "{table}"')).scalar() or 0
                    )
            if "agent_releases" in tables:
                columns = {column["name"] for column in inspector.get_columns("agent_releases")}
                if {"id", "agent_id", "digest"} <= columns:
                    rows = connection.execute(
                        text(
                            'SELECT id, agent_id, digest FROM "agent_releases" '
                            "ORDER BY created_at DESC LIMIT 200"
                            if "created_at" in columns
                            else 'SELECT id, agent_id, digest FROM "agent_releases" LIMIT 200'
                        )
                    ).all()
                    verification["releases"] = [
                        {"id": str(row[0]), "agent_id": str(row[1]), "digest": str(row[2])}
                        for row in rows
                    ]
                    verification["release_count_total"] = int(
                        connection.execute(text('SELECT count(*) FROM "agent_releases"')).scalar()
                        or 0
                    )
            credential_counts: dict[str, int] = {}
            for table in ("provider_connections", "integrations"):
                if table in tables and "credentials_encrypted" in {
                    column["name"] for column in inspector.get_columns(table)
                }:
                    credential_counts[table] = int(
                        connection.execute(
                            text(
                                f"SELECT count(*) FROM {table} "
                                "WHERE credentials_encrypted <> ''"
                            )
                        ).scalar()
                        or 0
                    )
            if "tools" in tables and "auth_secret" in {
                column["name"] for column in inspector.get_columns("tools")
            }:
                credential_counts["tools"] = int(
                    connection.execute(
                        text("SELECT count(*) FROM tools WHERE auth_secret LIKE 'enc:v1:%'")
                    ).scalar()
                    or 0
                )
            verification["credentials"] = credential_counts
            if "knowledge_jobs" in tables and {
                "source_path"
            } <= {item["name"] for item in inspector.get_columns("knowledge_jobs")}:
                verification["storage_references"] = int(
                    connection.execute(
                        text(
                            "SELECT count(*) FROM knowledge_jobs "
                            "WHERE source_path IS NOT NULL AND source_path <> ''"
                        )
                    ).scalar()
                    or 0
                )
    except Exception as exc:  # noqa: BLE001
        raise CaptureError(f"Could not capture verification evidence: {exc}") from exc
    finally:
        engine.dispose()
    return verification


def _storage_evidence(archive_path: Path) -> dict[str, Any]:
    inventory = artifacts_module.storage_inventory_from_archive(archive_path)
    return {
        "file_count": inventory.file_count,
        "total_bytes": inventory.total_bytes,
        "sample": [
            {"path": item.path, "size": item.size, "sha256": item.sha256}
            for item in inventory.sample
        ],
    }


def _alembic_head() -> tuple[str, set[str]]:
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    ini = Path(__file__).resolve().parents[2] / "alembic.ini"
    if not ini.is_file():
        raise CompatibilityError("Alembic configuration is not available in this installation")
    script = ScriptDirectory.from_config(Config(str(ini)))
    head = script.get_current_head()
    if not head:
        raise CompatibilityError("The installation has no Alembic head revision")
    return head, {revision.revision for revision in script.walk_revisions()}


def _upgrade_schema(database_url: str) -> None:
    from alembic import command
    from alembic.config import Config

    from app.backup.database import redact

    ini = Path(__file__).resolve().parents[2] / "alembic.ini"
    try:
        config = Config(str(ini))
        config.set_main_option("sqlalchemy.url", database_url)
        command.upgrade(config, "head")
    except Exception as exc:  # noqa: BLE001
        raise RestoreError(f"Alembic upgrade failed: {redact(str(exc))}") from exc


def _ensure_backup_dir(path: Path) -> Path:
    return artifacts_module.ensure_private_directory(path)


def _archive_name(created_at: str) -> str:
    compact = created_at.replace("-", "").replace(":", "")
    if compact.endswith("Z"):
        stamp = compact
    else:  # pragma: no cover - manifests always use Z
        stamp = compact
    return f"oneone-backup-{stamp}-{uuid4().hex[:8]}.oneone"


def create_backup(options: CreateOptions) -> dict[str, Any]:
    passphrase = _read_passphrase(options.passphrase_file, creating=True)
    database_url = _read_database_url(options.database_url_file)
    secret_key = _secret_key()
    backup_dir = _ensure_backup_dir(options.backup_dir)
    raw_storage = options.storage_dir or os.environ.get(
        "ONEONE_KNOWLEDGE_STORAGE_DIR", "knowledge-storage"
    )
    storage_dir = Path(raw_storage).expanduser()
    label = _validate_label(options.label)
    retain = max(0, int(options.retain))

    activity = (
        wait_for_idle(database_url, options.wait_idle_seconds)
        if options.wait_idle_seconds
        else activity_snapshot(database_url)
    )
    if (not activity.idle or activity.dispatch_risk) and not options.allow_in_flight:
        raise CaptureError(
            "The installation still has in-flight or dispatch-capable work "
            f"(active runtime sessions={activity.active_runtime_sessions}, "
            f"queued knowledge jobs={activity.queued_knowledge_jobs}, "
            f"running knowledge jobs={activity.running_knowledge_jobs}, "
            f"queued knowledge index builds={activity.queued_knowledge_index_jobs}, "
            f"running knowledge index builds={activity.running_knowledge_index_jobs}, "
            f"in-progress calls={activity.in_progress_calls}, "
            f"running campaigns={activity.running_campaigns}). "
            "Stop writers and let work settle, or pass --allow-in-flight to capture; "
            "restore always quarantines captured in-flight work."
        )

    server = server_info(database_url)
    revision = migration_revision(database_url)
    identity = installation_identity(database_url)
    version = _application_version()
    started = time.monotonic()

    staging = backup_dir / f".oneone-backup-{uuid4().hex}.tmp"
    staging.mkdir(parents=True, mode=0o700)
    bundle_path = staging / "bundle.bundle"
    pending: Path | None = None
    try:
        dump_path = staging / "database.dump"
        dump_info = dump_database(database_url, dump_path, pg_dump=options.pg_dump)
        if migration_revision(database_url) != revision:
            raise CaptureError(
                "The database migration revision changed during capture; stop all writers "
                "and retry the backup"
            )
        # The installation identity and current entitlement are part of the
        # archive's identity binding; refuse a capture that raced a rotation or
        # activation. Ordinary clock observation is excluded on purpose.
        if _identity_binding(installation_identity(database_url)) != _identity_binding(identity):
            raise CaptureError(
                "The installation identity or current entitlement changed during capture; "
                "stop all writers and retry the backup"
            )
        # Capture evidence from the same settled database state as the dump.
        verification = _database_evidence(database_url)

        tree_tar = staging / "knowledge-storage.tar.gz"
        tree = artifacts_module.create_tree_archive(storage_dir, tree_tar)
        if verification.get("storage_references") and tree.file_count == 0:
            raise CaptureError(
                "The database references stored sources but the storage directory "
                "contains no files; check ONEONE_KNOWLEDGE_STORAGE_DIR before backup"
            )
        verification["storage"] = _storage_evidence(tree_tar)
        payload_bytes = dump_info.size_bytes + tree_tar.stat().st_size
        artifacts_module.ensure_free_space(staging, 2 * payload_bytes)
        secret_path = artifacts_module.write_private_file(
            staging / "application-secret-key", secret_key.encode("utf-8")
        )
        configuration_path = staging / "installation.json"
        configuration_path.write_bytes(_canonical_json(_installation_configuration()))
        os.chmod(configuration_path, 0o600)

        consistency = dict(activity.as_dict())
        consistency["captured_at"] = utc_now()
        consistency["writers_stopped"] = activity.idle and not activity.dispatch_risk
        manifest = build_manifest(
            application_version=version,
            database={
                "engine": "postgresql",
                "server_version": server.version,
                "server_version_num": server.version_num,
                "database_name": server.database_name,
                "migration_revision": revision,
                "dump_format": "pg_dump-custom",
                "pg_dump_version": dump_info.pg_dump_version,
            },
            configuration=_installation_configuration(),
            consistency=consistency,
            installation=_installation_section(label, identity),
            verification=verification,
        )
        bundle = create_bundle(
            bundle_path,
            manifest,
            [
                BundleArtifact(
                    name="database",
                    kind="pg_dump_custom",
                    source_path=dump_path,
                    path="database/oneone.dump",
                    mode="0600",
                ),
                BundleArtifact(
                    name="knowledge-storage",
                    kind="tar_gz_tree",
                    source_path=tree_tar,
                    path="files/knowledge-storage.tar.gz",
                    mode="0600",
                    file_count=tree.file_count,
                    uncompressed_size=tree.total_bytes,
                ),
                BundleArtifact(
                    name="secrets/application-secret-key",
                    kind="secret_file",
                    source_path=secret_path,
                    path="secrets/application-secret-key",
                    mode="0600",
                ),
                BundleArtifact(
                    name="configuration",
                    kind="json",
                    source_path=configuration_path,
                    path="configuration/installation.json",
                    mode="0600",
                ),
            ],
        )
        created_at = bundle.manifest["created_at"]
        envelope_meta = {
            "format_version": BACKUP_FORMAT_VERSION,
            "container_version": 1,
            "tool": TOOL_NAME,
            "created_at": created_at,
            "application_version": version,
            "migration_revision": revision,
            "manifest_sha256": _sha256_bytes(_canonical_json(bundle.manifest)),
        }

        if options.output is not None:
            final = Path(options.output).expanduser()
            final.parent.mkdir(parents=True, exist_ok=True)
            if final.exists():
                raise BackupError("Backup output path already exists")
        else:
            final = backup_dir / _archive_name(created_at)
        pending = final.parent / f".{final.name}.{uuid4().hex}.pending"
        encrypt_container(
            bundle_path,
            pending,
            passphrase,
            envelope_meta=envelope_meta,
            created_at=created_at,
        )
        summary = _verify_archive(pending, passphrase, deep=False)
        if _sha256_bytes(_canonical_json(bundle.manifest)) != envelope_meta["manifest_sha256"]:
            raise IntegrityError("Backup manifest changed during encryption")
        os.replace(pending, final)
        os.chmod(final, 0o600)
        pending = None

        retention: dict[str, Any] = {"deleted": [], "kept": [], "skipped": []}
        if retain > 0:
            try:
                retention = prune_backups(backup_dir=backup_dir, keep=retain, _quiet=True)
            except RetentionError as exc:
                logger.warning("Backup retention was not applied: %s", exc)
                retention = {"deleted": [], "kept": [], "skipped": [], "warning": str(exc)}

        return {
            "status": "ok",
            "archive": str(final),
            "archive_size_bytes": final.stat().st_size,
            "archive_sha256": _sha256_file(final),
            "duration_seconds": round(time.monotonic() - started, 3),
            "database": {
                "migration_revision": revision,
                "server_version": server.version,
                "dump_size_bytes": dump_info.size_bytes,
                "dump_seconds": dump_info.duration_seconds,
            },
            "consistency": consistency,
            "installation": {"id": (identity or {}).get("id")},
            "artifacts": summary["artifacts"],
            "verification": {
                "counts": verification["counts"],
                "storage": {
                    "file_count": verification["storage"]["file_count"],
                    "total_bytes": verification["storage"]["total_bytes"],
                },
                "credentials": verification["credentials"],
            },
            "retention": retention,
        }
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)
        if not artifacts_module.remove_tree(staging):
            logger.error("Backup staging was not fully removed; inspect %s", staging)


def _verify_archive(
    archive: Path, passphrase: str, *, deep: bool, pg_restore: str | None = None
) -> dict[str, Any]:
    header = read_container_header(archive)
    temporary = Path(tempfile.mkdtemp(prefix="oneone-verify-"))
    bundle_path = temporary / "bundle.bundle"
    try:
        info = decrypt_container(archive, passphrase, bundle_path)
        with BundleReader(bundle_path) as reader:
            bundle_summary = reader.verify_all()
            manifest = reader.manifest
            envelope = info.envelope
            if envelope["migration_revision"] != manifest["database"]["migration_revision"]:
                raise IntegrityError("Backup recovery envelope and manifest disagree")
            if envelope["application_version"] != manifest["application"]["version"]:
                raise IntegrityError("Backup recovery envelope and manifest disagree")
            if envelope.get("manifest_sha256") != _sha256_bytes(_canonical_json(manifest)):
                raise IntegrityError("Backup manifest failed its authenticated digest check")
            deep_info: dict[str, Any] | None = None
            if deep:
                dump_path = temporary / "database.dump"
                reader.extract_artifact("database", dump_path)
                deep_info = database_module.list_dump(dump_path, pg_restore=pg_restore)
    except IntegrityError:
        raise
    except ManifestError as exc:
        raise IntegrityError(str(exc)) from exc
    finally:
        artifacts_module.remove_tree(temporary)
    return {
        "status": "ok",
        "verified": True,
        "archive": str(archive),
        "archive_size_bytes": Path(archive).stat().st_size,
        "archive_sha256": _sha256_file(Path(archive)),
        "container": {
            "container_version": header["container_version"],
            "format_version": header["format_version"],
            "payload_size_bytes": header["payload_size"],
        },
        "manifest": summarize_manifest(manifest),
        "artifacts": {
            "count": bundle_summary["artifact_count"],
            "total_bytes": bundle_summary["total_bytes"],
        },
        "deep": deep_info,
    }


def verify_archive(
    *, archive: Path, passphrase_file: Path | None, deep: bool = False
) -> dict[str, Any]:
    passphrase = _read_passphrase(passphrase_file, creating=False)
    return _verify_archive(Path(archive), passphrase, deep=deep)


def inspect_archive(
    *,
    archive: Path,
    passphrase_file: Path | None,
    public_only: bool = False,
) -> dict[str, Any]:
    header = read_container_header(archive)
    public = {
        "archive": str(archive),
        "authenticated": False,
        "container": {
            "container_version": header["container_version"],
            "format_version": header["format_version"],
            "tool": header["tool"],
            "created_at": header["created_at"],
            "application_version": header.get("application_version"),
            "migration_revision": header.get("migration_revision"),
            "payload_size_bytes": header["payload_size"],
        },
    }
    if public_only:
        return public
    passphrase = _read_passphrase(passphrase_file, creating=False)
    temporary = Path(tempfile.mkdtemp(prefix="oneone-inspect-"))
    bundle_path = temporary / "bundle.bundle"
    try:
        decrypt_container(archive, passphrase, bundle_path)
        with BundleReader(bundle_path) as reader:
            summary = summarize_manifest(reader.manifest)
    finally:
        artifacts_module.remove_tree(temporary)
    return {
        "archive": str(archive),
        "authenticated": True,
        "container": public["container"],
        "manifest": summary,
    }


def preflight(
    *,
    backup_dir: Path,
    storage_dir: Path,
    database_url_file: Path | None,
    wait_idle_seconds: int = 0,
    allow_in_flight: bool = False,
) -> dict[str, Any]:
    database_url = _read_database_url(database_url_file)
    server = server_info(database_url)
    revision = migration_revision(database_url)
    activity = (
        wait_for_idle(database_url, wait_idle_seconds)
        if wait_idle_seconds
        else activity_snapshot(database_url)
    )
    inventory = artifacts_module.storage_inventory(storage_dir)
    backup_dir_path = _ensure_backup_dir(backup_dir)
    try:
        free = shutil.disk_usage(backup_dir_path).free
    except OSError:
        free = 0
    ready = (activity.idle and not activity.dispatch_risk) or allow_in_flight
    return {
        "status": "ok",
        "ready": ready,
        "database": {
            "server_version": server.version,
            "migration_revision": revision,
            "database_name": server.database_name,
        },
        "activity": activity.as_dict(),
        "storage": {"file_count": inventory.file_count, "total_bytes": inventory.total_bytes},
        "backup_dir": str(backup_dir_path),
        "backup_dir_free_bytes": free,
    }


def _fernet_for(secret_key: str):
    import base64

    from cryptography.fernet import Fernet, InvalidToken

    digest = hashlib.sha256(secret_key.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest)), InvalidToken


def _decrypt_value(fernet, value: str) -> bool:
    try:
        fernet.decrypt(value.encode("ascii"))
        return True
    except Exception:  # noqa: BLE001 - InvalidToken plus malformed base64
        return False


def _verify_restored(
    database_url: str,
    secret_key: str,
    storage_dir: Path,
    manifest: dict[str, Any],
) -> dict[str, Any]:
    engine = create_engine(normalize_database_url(database_url), pool_pre_ping=True)
    fernet, _invalid = _fernet_for(secret_key)
    result: dict[str, Any] = {
        "counts": {},
        "releases": [],
        "release_count_total": 0,
        "credentials": {"checked": 0, "decrypted": 0, "failed": 0, "by_table": {}},
        "storage": {"file_count": 0, "total_bytes": 0, "sample_checked": 0, "sample_failed": 0},
    }
    try:
        inspector = inspect(engine)
        tables = set(inspector.get_table_names())
        with engine.connect() as connection:
            for table in _COUNT_TABLES:
                if table in tables:
                    result["counts"][table] = int(
                        connection.execute(text(f'SELECT count(*) FROM "{table}"')).scalar() or 0
                    )
            if "agent_releases" in tables:
                columns = {column["name"] for column in inspector.get_columns("agent_releases")}
                if {"id", "agent_id", "digest"} <= columns:
                    rows = connection.execute(
                        text(
                            'SELECT id, agent_id, digest FROM "agent_releases" '
                            "ORDER BY created_at DESC LIMIT 200"
                            if "created_at" in columns
                            else 'SELECT id, agent_id, digest FROM "agent_releases" LIMIT 200'
                        )
                    ).all()
                    result["releases"] = [
                        {"id": str(row[0]), "agent_id": str(row[1]), "digest": str(row[2])}
                        for row in rows
                    ]
                    result["release_count_total"] = int(
                        connection.execute(text('SELECT count(*) FROM "agent_releases"')).scalar()
                        or 0
                    )
            checked = decrypted = failed = 0
            by_table: dict[str, int] = {}
            for table, column in (
                ("provider_connections", "credentials_encrypted"),
                ("integrations", "credentials_encrypted"),
            ):
                if table not in tables:
                    continue
                if column not in {item["name"] for item in inspector.get_columns(table)}:
                    continue
                values = connection.execute(
                    text(f'SELECT "{column}" FROM "{table}" WHERE "{column}" <> \'\'')
                ).all()
                for row in values:
                    checked += 1
                    if _decrypt_value(fernet, str(row[0])):
                        decrypted += 1
                    else:
                        failed += 1
                        by_table[table] = by_table.get(table, 0) + 1
            tool_columns = (
                {item["name"] for item in inspector.get_columns("tools")}
                if "tools" in tables
                else set()
            )
            if {"auth_secret", "headers"} <= tool_columns:
                rows = connection.execute(
                    text("SELECT auth_secret, headers FROM tools")
                ).all()
                for row in rows:
                    secret = str(row[0] or "")
                    if secret.startswith("enc:v1:"):
                        checked += 1
                        if _decrypt_value(fernet, secret[len("enc:v1:") :]):
                            decrypted += 1
                        else:
                            failed += 1
                            by_table["tools"] = by_table.get("tools", 0) + 1
                    headers = row[1]
                    if isinstance(headers, dict):
                        for value in headers.values():
                            if isinstance(value, str) and value.startswith("enc:v1:"):
                                checked += 1
                                if _decrypt_value(fernet, value[len("enc:v1:") :]):
                                    decrypted += 1
                                else:
                                    failed += 1
                                    by_table["tools"] = by_table.get("tools", 0) + 1
            result["credentials"] = {
                "checked": checked,
                "decrypted": decrypted,
                "failed": failed,
                "by_table": by_table,
            }
    except Exception as exc:  # noqa: BLE001
        raise RestoreError(f"Post-restore database verification failed: {exc}") from exc
    finally:
        engine.dispose()

    inventory = artifacts_module.storage_inventory(storage_dir, sample_limit=20)
    result["storage"] = {
        "file_count": inventory.file_count,
        "total_bytes": inventory.total_bytes,
        "sample_checked": 0,
        "sample_failed": 0,
    }
    expected_storage = (manifest.get("verification") or {}).get("storage") or {}
    expected_sample = {item["path"]: item for item in expected_storage.get("sample", [])}
    observed_sample = {item.path: item for item in inventory.sample}
    for path, expected in expected_sample.items():
        observed = observed_sample.get(path)
        if observed is None:
            result["storage"]["sample_failed"] += 1
            continue
        result["storage"]["sample_checked"] += 1
        if expected["sha256"] != observed.sha256:
            result["storage"]["sample_failed"] += 1
    if expected_storage.get("file_count") is not None:
        if int(expected_storage["file_count"]) != inventory.file_count:
            raise RestoreError(
                "Restored storage file count does not match the backup manifest"
            )
    if result["storage"]["sample_failed"]:
        raise RestoreError("Restored storage files failed their integrity sample check")
    return result


def _compare_verification(manifest: dict[str, Any], restored: dict[str, Any]) -> list[str]:
    """Compare restored evidence with the manifest.

    Structural mismatches (a table that vanished) are always fatal. Row-count and
    release-identity drift is fatal only when the backup recorded a fully
    quiesced installation; with ``--allow-in-flight`` it is reported as a warning
    because the capture snapshot is intentionally best-effort.
    """

    expected = manifest.get("verification") or {}
    strict = bool((manifest.get("consistency") or {}).get("writers_stopped", True))
    warnings: list[str] = []

    def mismatch(message: str) -> None:
        if strict:
            raise RestoreError(message)
        warnings.append(message)

    for table, count in (expected.get("counts") or {}).items():
        if table not in restored["counts"]:
            raise RestoreError(f"Restored database is missing the {table} table")
        if restored["counts"][table] != count:
            mismatch(f"Restored row count for {table} does not match the backup manifest")
    expected_total = expected.get("release_count_total")
    if expected_total is not None and restored.get("release_count_total") != expected_total:
        mismatch("Restored published-release count does not match the backup manifest")
    expected_releases = expected.get("releases") or []
    if expected_releases:
        observed = {release["id"]: release for release in restored["releases"]}
        for release in expected_releases:
            current = observed.get(release["id"])
            if current is None or current["digest"] != release["digest"]:
                mismatch("Published release identity does not match the backup manifest")
    return warnings


def _validate_restored_identity(
    manifest: dict[str, Any],
    restored_identity: dict[str, Any] | None,
    *,
    archived_id: str | None,
    expected_id: str | None,
    replaced: bool,
) -> dict[str, Any]:
    """Verify restored installation/license identity and clock consistency.

    A same-identity recovery must keep the archived identity and never move the
    monotonic clock observation backwards. A replacement must adopt the expected
    identity and must not retain the previous entitlement pointer, so a restore
    or identity change cannot reset an expired pass or extend access.
    """

    restored_id = (restored_identity or {}).get("id")
    if archived_id is None:
        return {
            "source_id": None,
            "expected_id": expected_id,
            "restored_id": restored_id,
            "action": "unbound",
        }

    expected_restored = expected_id if replaced else archived_id
    if restored_id != expected_restored:
        raise RestoreError(
            "The restored installation identity "
            f"({restored_id or 'none'}) does not match the expected identity "
            f"({expected_restored}); drop and recreate the target and retry"
        )

    archived_clock = (
        (manifest.get("installation") or {}).get("identity") or {}
    ).get("last_observed_at")
    if not replaced and archived_clock is not None:
        before = _parse_timestamp(archived_clock)
        after = _parse_timestamp((restored_identity or {}).get("last_observed_at"))
        if before is not None and (after is None or after < before):
            raise RestoreError(
                "The restored license clock observation moved backwards; refusing to "
                "risk extending an expired pass. Restore from a consistent archive."
            )

    archived_entitlement = (
        (manifest.get("installation") or {}).get("identity") or {}
    ).get("entitlement") or {}
    if not replaced and archived_entitlement.get("id") is not None:
        restored_entitlement = (restored_identity or {}).get("entitlement") or {}
        if restored_entitlement.get("id") != archived_entitlement["id"]:
            raise RestoreError(
                "The restored current entitlement does not match the backup manifest; "
                "drop and recreate the target and retry"
            )

    if replaced and (restored_identity or {}).get("entitlement") is not None:
        raise RestoreError(
            "A replacement restore retained the previous entitlement pointer; drop "
            "and recreate the target and retry"
        )

    return {
        "source_id": archived_id,
        "expected_id": expected_id,
        "restored_id": restored_id,
        "action": "replaced" if replaced else "preserved",
    }


def _install_staged_storage(stage: Path, target: Path) -> None:
    """Move an extracted staging tree into the target directory.

    A Compose named volume or bind mount already exists as a directory even
    when empty, and a mount point cannot be replaced with ``os.replace``.
    Move the staging children into the empty target instead.
    """

    if not stage.is_dir():
        raise RestoreError("Restore staging storage disappeared before installation")
    target.mkdir(parents=True, exist_ok=True)
    for child in stage.iterdir():
        destination = target / child.name
        if destination.exists():
            raise RestoreError(
                "Restore storage directory is not empty; use a fresh installation"
            )
        os.replace(child, destination)
    stage.rmdir()
    try:
        os.chmod(target, 0o700)
    except OSError:
        pass


def restore_archive(options: RestoreOptions) -> dict[str, Any]:
    passphrase = _read_passphrase(options.passphrase_file, creating=False)
    database_url = _read_database_url(options.database_url_file)
    archive = Path(options.archive)
    storage_dir = Path(options.storage_dir).expanduser()
    secret_key_out = Path(options.secret_key_out).expanduser()

    if storage_dir.exists() and any(storage_dir.iterdir()):
        raise RestoreError("Restore storage directory is not empty; use a fresh installation")
    if secret_key_out.exists():
        raise RestoreError("Secret-key output path already exists; refusing to overwrite")

    head, known_revisions = _alembic_head()
    restore_root = storage_dir.parent / f".oneone-restore-{uuid4().hex}.tmp"
    restore_root.mkdir(parents=True, exist_ok=True, mode=0o700)
    storage_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    storage_stage = storage_dir / f".oneone-restore-staging-{uuid4().hex}"
    storage_stage.mkdir(mode=0o700)
    secret_stage = restore_root / "application-secret-key"
    bundle_path = restore_root / "bundle.bundle"
    identity_warnings: list[str] = []
    replace_identity = False
    archived_id: str | None = None
    expected_id = options.expected_installation_id
    if expected_id is not None and not _INSTALLATION_RE.match(expected_id):
        raise CompatibilityError(
            "--expected-installation-id must look like inst_ followed by 32 hex characters"
        )
    started = time.monotonic()
    try:
        decrypt_container(archive, passphrase, bundle_path)
        with BundleReader(bundle_path) as reader:
            manifest = reader.manifest
            revision = manifest["database"]["migration_revision"]
            if revision == head:
                upgrade_needed = False
            elif revision in known_revisions and options.upgrade_schema:
                upgrade_needed = True
            elif revision in known_revisions:
                raise CompatibilityError(
                    f"The backup was captured at migration revision {revision}; this "
                    f"installation is at {head}. Pass --upgrade-schema to restore and "
                    "then apply migrations."
                )
            else:
                raise CompatibilityError(
                    f"The backup migration revision {revision} is not known to this "
                    "installation; restore with matching application tooling"
                )

            # Identity binding is validated before anything destructive runs. An
            # archive with no identity predates the licensing slice and is
            # restored through the documented compatibility path.
            archived_id = (manifest.get("installation") or {}).get("id")
            if archived_id is None:
                if expected_id is not None:
                    identity_warnings.append(
                        "The archive predates installation identity metadata; the "
                        "expected identity was not applied. Rotate or activate after "
                        "restore if this target needs a distinct identity."
                    )
            elif expected_id is not None and expected_id != archived_id:
                if not options.allow_identity_change:
                    raise CompatibilityError(
                        f"The archive belongs to installation {archived_id}, but this "
                        f"target expects {expected_id}. Pass --allow-identity-change to "
                        "restore it as a replacement installation."
                    )
                replace_identity = True

            ensure_fresh_target(database_url)
            knowledge_artifact = reader.artifact("knowledge-storage")
            artifacts_module.ensure_free_space(
                storage_dir, int(knowledge_artifact.get("uncompressed_size") or 0)
            )

            dump_path = restore_root / "database.dump"
            reader.extract_artifact("database", dump_path)
            database_module.list_dump(dump_path, pg_restore=options.pg_restore)

            tree_tar = restore_root / "knowledge-storage.tar.gz"
            reader.extract_artifact("knowledge-storage", tree_tar)
            tree = artifacts_module.extract_tree_archive(
                tree_tar,
                storage_stage,
                expected_file_count=knowledge_artifact.get("file_count"),
                expected_bytes=knowledge_artifact.get("uncompressed_size"),
            )

            reader.extract_artifact("secrets/application-secret-key", secret_stage)
            secret_bytes = secret_stage.read_bytes()
            if not secret_bytes or b"\x00" in secret_bytes:
                raise RestoreError("Restored application encryption key is unusable")
            try:
                secret_key = secret_bytes.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise RestoreError("Restored application encryption key is not valid text") from exc

            _ = reader.extract_artifact("configuration", restore_root / "installation.json")

            restore_info = restore_database(
                database_url,
                dump_path,
                expected_revision=revision,
                pg_restore=options.pg_restore,
            )
            if upgrade_needed:
                _upgrade_schema(database_url)
                if migration_revision(database_url) != head:
                    raise RestoreError("Schema upgrade did not reach the expected head revision")
            quarantine_counts = quarantine_restored_database(database_url)
            if replace_identity and archived_id is not None and expected_id is not None:
                rewritten = rewrite_installation_identity(
                    database_url,
                    installation_id=expected_id,
                    previous_installation_id=archived_id,
                )
                if rewritten != 1:
                    raise RestoreError(
                        "The restored installation identity could not be replaced; drop "
                        "and recreate the target and retry"
                    )
            if options.runtime_role:
                grant_runtime_role(database_url, options.runtime_role)

            _install_staged_storage(storage_stage, storage_dir)
            artifacts_module.write_private_file(secret_key_out, secret_bytes)

        restored = _verify_restored(database_url, secret_key, storage_dir, manifest)
        verification_warnings = _compare_verification(manifest, restored)
        identity_report = _validate_restored_identity(
            manifest,
            installation_identity(database_url),
            archived_id=archived_id,
            expected_id=expected_id,
            replaced=replace_identity,
        )
        if restored["credentials"]["failed"] and not options.allow_credential_check_failures:
            raise RestoreError(
                "The installation was restored but some stored credentials could not be "
                f"decrypted (checked={restored['credentials']['checked']}, "
                f"failed={restored['credentials']['failed']}). Verify that the application "
                "uses the restored ONEONE_SECRET_KEY; then drop and recreate the target "
                "database and storage and retry."
            )
        return {
            "status": "ok",
            "archive": str(archive),
            "database": {
                "restored_revision": revision,
                "schema_upgraded": upgrade_needed,
                "final_revision": migration_revision(database_url),
                "restore_seconds": restore_info.duration_seconds,
            },
            "quarantine": quarantine_counts,
            "installation": identity_report,
            "identity_warnings": identity_warnings,
            "storage": {
                "path": str(storage_dir),
                "file_count": tree.file_count,
                "total_bytes": tree.total_bytes,
            },
            "secret_key_out": str(secret_key_out),
            "credentials": restored["credentials"],
            "verification": {
                "counts": restored["counts"],
                "release_count_total": restored["release_count_total"],
                "storage": restored["storage"],
            },
            "verification_warnings": verification_warnings,
            "duration_seconds": round(time.monotonic() - started, 3),
        }
    finally:
        if not artifacts_module.remove_tree(storage_stage):
            logger.error("Restore staging was not fully removed; inspect %s", storage_stage)
        if not artifacts_module.remove_tree(restore_root):
            logger.error("Restore staging was not fully removed; inspect %s", restore_root)


def prune_backups(*, backup_dir: Path, keep: int, _quiet: bool = False) -> dict[str, Any]:
    directory = Path(backup_dir).expanduser()
    if not directory.is_dir():
        raise RetentionError("Backup directory does not exist")
    keep = int(keep)
    if keep < 0:
        raise RetentionError("Retention count must not be negative")
    owned: list[tuple[datetime, Path]] = []
    skipped: list[dict[str, str]] = []
    for entry in sorted(directory.iterdir(), key=lambda item: item.name):
        if not entry.is_file() or entry.is_symlink():
            continue
        match = _NAME_RE.match(entry.name)
        if not match:
            continue
        try:
            created_at = datetime.strptime(match.group(1), "%Y%m%dT%H%M%SZ")
        except ValueError:
            skipped.append({"name": entry.name, "reason": "unparseable timestamp"})
            continue
        try:
            read_container_header(entry)
        except BackupError as exc:
            skipped.append({"name": entry.name, "reason": str(exc)})
            continue
        owned.append((created_at, entry))
    owned.sort(key=lambda item: (item[0], item[1].name), reverse=True)
    deleted: list[str] = []
    kept: list[str] = []
    for index, (_created_at, entry) in enumerate(owned):
        if keep and index < keep:
            kept.append(entry.name)
            continue
        try:
            entry.unlink()
            deleted.append(entry.name)
        except OSError as exc:
            skipped.append({"name": entry.name, "reason": str(exc)})
    if not _quiet:
        logger.info(
            "Backup retention kept=%s deleted=%s skipped=%s",
            len(kept),
            len(deleted),
            len(skipped),
        )
    return {"status": "ok", "deleted": deleted, "kept": kept, "skipped": skipped}
