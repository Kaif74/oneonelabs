"""Build, validate and safely summarize the backup manifest.

The manifest is the authoritative, authenticated description of a backup.  It
never contains secret values; the application encryption key travels as a
separate artifact inside the encrypted bundle.  Unknown top-level keys are
preserved so newer tooling can add metadata while older readers still validate
the version they understand.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

from app.backup.constants import (
    BACKUP_FORMAT_VERSION,
    MAX_MANIFEST_BYTES,
    REQUIRED_ARTIFACTS,
    TOOL_NAME,
    TOOL_VERSION,
)
from app.backup.errors import ManifestError

_ARTIFACT_KINDS = frozenset(
    {"pg_dump_custom", "tar_gz_tree", "secret_file", "json", "extra"}
)
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._/-]{0,120}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_MAX_ARTIFACTS = 100


def utc_now() -> str:
    """Return a second-precision UTC timestamp in ``...Z`` form."""

    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _timestamp(value: Any) -> str:
    if not isinstance(value, str) or not value:
        raise ManifestError("Manifest timestamps must be non-empty strings")
    candidate = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError as exc:
        raise ManifestError("Manifest timestamp is not a valid ISO-8601 value") from exc
    if parsed.tzinfo is None:
        raise ManifestError("Manifest timestamps must include a timezone")
    return value


def _non_negative_int(value: Any, field: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ManifestError(f"Manifest field {field} must be a non-negative integer")
    return value


def _text(value: Any, field: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str) or (not allow_empty and not value):
        raise ManifestError(f"Manifest field {field} must be a string")
    if any(ord(char) < 0x20 for char in value):
        raise ManifestError(f"Manifest field {field} must not contain control characters")
    return value


def _safe_bundle_path(value: Any) -> str:
    path = _text(value, "artifact.path")
    if "\\" in path:
        raise ManifestError("Artifact paths must use forward slashes")
    pure = PurePosixPath(path)
    if pure.is_absolute() or any(part in {"", ".", ".."} for part in pure.parts):
        raise ManifestError("Artifact path is unsafe")
    if len(path) > 300:
        raise ManifestError("Artifact path is too long")
    return pure.as_posix()


def validate_manifest(manifest: Any) -> dict[str, Any]:
    """Validate a manifest and return it unchanged on success."""

    if not isinstance(manifest, dict):
        raise ManifestError("Manifest must be a JSON object")
    if manifest.get("schema") != "oneone.backup.manifest":
        raise ManifestError("Manifest schema marker is missing or unsupported")
    version = manifest.get("backup_format_version")
    if version != BACKUP_FORMAT_VERSION:
        raise ManifestError(
            f"Unsupported backup format version {version!r}; "
            f"this tooling supports {BACKUP_FORMAT_VERSION}"
        )
    _timestamp(manifest.get("created_at"))

    tool = manifest.get("tool")
    if not isinstance(tool, dict) or tool.get("name") != TOOL_NAME:
        raise ManifestError("Manifest tool marker is missing or unsupported")
    _text(tool.get("version"), "tool.version")

    application = manifest.get("application")
    if not isinstance(application, dict):
        raise ManifestError("Manifest application section is missing")
    _text(application.get("version"), "application.version")

    database = manifest.get("database")
    if not isinstance(database, dict):
        raise ManifestError("Manifest database section is missing")
    if database.get("engine") != "postgresql":
        raise ManifestError("Only PostgreSQL database backups are supported")
    _text(database.get("migration_revision"), "database.migration_revision")
    _text(database.get("database_name"), "database.database_name")
    _text(database.get("dump_format"), "database.dump_format")
    if database.get("dump_format") != "pg_dump-custom":
        raise ManifestError("Unsupported database dump format")

    consistency = manifest.get("consistency")
    if not isinstance(consistency, dict):
        raise ManifestError("Manifest consistency section is missing")
    for key in (
        "active_runtime_sessions",
        "queued_knowledge_jobs",
        "running_knowledge_jobs",
        "in_progress_calls",
        "running_campaigns",
    ):
        _non_negative_int(consistency.get(key), f"consistency.{key}")
    # Index-build counts were added after the first format. Older archives do
    # not carry them, so they are validated only when present and default to
    # zero elsewhere.
    for key in (
        "queued_knowledge_index_jobs",
        "running_knowledge_index_jobs",
        "active_campaign_jobs",
        "active_recording_jobs",
        "active_webhook_deliveries",
    ):
        if consistency.get(key) is not None:
            _non_negative_int(consistency.get(key), f"consistency.{key}")

    configuration = manifest.get("configuration")
    if not isinstance(configuration, dict):
        raise ManifestError("Manifest configuration section is missing")

    installation = manifest.get("installation", {})
    if not isinstance(installation, dict):
        raise ManifestError("Manifest installation section must be an object")
    if installation.get("id") is not None:
        _text(installation.get("id"), "installation.id")
    if installation.get("label") is not None:
        _text(installation.get("label"), "installation.label", allow_empty=True)
    identity = installation.get("identity")
    if identity is not None:
        if not isinstance(identity, dict):
            raise ManifestError("Manifest installation.identity must be an object")
        for key in ("last_observed_at", "clock_anomaly_at", "rotated_at"):
            if identity.get(key) is not None:
                _text(identity.get(key), f"installation.identity.{key}")
        if identity.get("previous_installation_id") is not None:
            _text(
                identity.get("previous_installation_id"),
                "installation.identity.previous_installation_id",
            )
        entitlement = identity.get("entitlement")
        if entitlement is not None:
            if not isinstance(entitlement, dict):
                raise ManifestError("Manifest installation.identity.entitlement must be an object")
            if entitlement.get("id") is not None:
                _text(entitlement.get("id"), "installation.identity.entitlement.id")
            if entitlement.get("expires_at") is not None:
                _text(
                    entitlement.get("expires_at"),
                    "installation.identity.entitlement.expires_at",
                )

    verification = manifest.get("verification")
    if verification is not None and not isinstance(verification, dict):
        raise ManifestError("Manifest verification section must be an object")

    artifacts = manifest.get("artifacts")
    if not isinstance(artifacts, list) or not artifacts:
        raise ManifestError("Manifest must list at least one artifact")
    if len(artifacts) > _MAX_ARTIFACTS:
        raise ManifestError("Manifest lists too many artifacts")
    seen: set[str] = set()
    for record in artifacts:
        if not isinstance(record, dict):
            raise ManifestError("Manifest artifact entries must be objects")
        name = _text(record.get("name"), "artifact.name")
        if not _NAME_RE.match(name):
            raise ManifestError(f"Artifact name {name!r} is not allowed")
        if name in seen:
            raise ManifestError(f"Artifact name {name!r} is duplicated")
        seen.add(name)
        kind = _text(record.get("kind"), "artifact.kind")
        if kind not in _ARTIFACT_KINDS:
            raise ManifestError(f"Unsupported artifact kind {kind!r}")
        _safe_bundle_path(record.get("path"))
        _non_negative_int(record.get("size"), "artifact.size")
        digest = _text(record.get("sha256"), "artifact.sha256")
        if not _SHA256_RE.match(digest):
            raise ManifestError("Artifact sha256 must be lowercase hexadecimal")
        if record.get("mode") is not None:
            mode = record.get("mode")
            if not isinstance(mode, str) or not re.match(r"^0[0-7]{3}$", mode):
                raise ManifestError("Artifact mode must be an octal string such as 0600")
        for optional_int in ("file_count", "uncompressed_size"):
            if record.get(optional_int) is not None:
                _non_negative_int(record.get(optional_int), f"artifact.{optional_int}")
    missing = REQUIRED_ARTIFACTS - seen
    if missing:
        raise ManifestError(
            "Manifest is missing required artifacts: " + ", ".join(sorted(missing))
        )
    return manifest


def build_manifest(
    *,
    application_version: str,
    database: dict[str, Any],
    configuration: dict[str, Any],
    consistency: dict[str, Any],
    installation: dict[str, Any] | None = None,
    verification: dict[str, Any] | None = None,
    created_at: str | None = None,
) -> dict[str, Any]:
    """Assemble a manifest skeleton; ``create_bundle`` appends artifacts."""

    manifest: dict[str, Any] = {
        "schema": "oneone.backup.manifest",
        "backup_format_version": BACKUP_FORMAT_VERSION,
        "created_at": created_at or utc_now(),
        "tool": {"name": TOOL_NAME, "version": TOOL_VERSION},
        "application": {"version": _text(application_version, "application.version")},
        "database": dict(database),
        "installation": dict(installation or {}),
        "consistency": dict(consistency),
        "configuration": dict(configuration),
        "artifacts": [],
    }
    if verification is not None:
        manifest["verification"] = dict(verification)
    return manifest


def summarize_manifest(manifest: dict[str, Any]) -> dict[str, Any]:
    """Return a safe, non-secret summary suitable for logs and ``inspect``."""

    database = manifest.get("database", {})
    consistency = manifest.get("consistency", {})
    installation = manifest.get("installation", {})
    verification = manifest.get("verification", {}) or {}
    summary: dict[str, Any] = {
        "backup_format_version": manifest.get("backup_format_version"),
        "created_at": manifest.get("created_at"),
        "tool": manifest.get("tool", {}),
        "application_version": (manifest.get("application") or {}).get("version"),
        "installation": {
            "label": installation.get("label"),
            "id": installation.get("id"),
            "identity": installation.get("identity"),
        },
        "database": {
            "engine": database.get("engine"),
            "server_version": database.get("server_version"),
            "migration_revision": database.get("migration_revision"),
            "dump_format": database.get("dump_format"),
        },
        "consistency": {
            key: consistency.get(key)
            for key in (
                "active_runtime_sessions",
                "queued_knowledge_jobs",
                "running_knowledge_jobs",
                "queued_knowledge_index_jobs",
                "running_knowledge_index_jobs",
                "active_campaign_jobs",
                "in_progress_calls",
                "running_campaigns",
                "captured_at",
            )
        },
        "artifacts": [
            {
                "name": record.get("name"),
                "kind": record.get("kind"),
                "size": record.get("size"),
                "sha256": record.get("sha256"),
                "file_count": record.get("file_count"),
                "uncompressed_size": record.get("uncompressed_size"),
            }
            for record in manifest.get("artifacts", [])
        ],
    }
    if verification:
        summary["verification"] = {
            "counts": verification.get("counts", {}),
            "release_count": len(verification.get("releases", []) or []),
            "storage": {
                "file_count": (verification.get("storage") or {}).get("file_count"),
                "total_bytes": (verification.get("storage") or {}).get("total_bytes"),
            },
        }
    return summary


def write_json(path: str | Path, payload: Any) -> None:
    data = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )
    Path(path).write_bytes(data)


def read_json(path: str | Path) -> Any:
    raw = Path(path).read_bytes()
    if len(raw) > MAX_MANIFEST_BYTES:
        raise ManifestError("JSON document exceeds the supported size")
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ManifestError("JSON document is malformed") from exc
