"""Deterministic tests for the encrypted backup bundle and container format."""

from __future__ import annotations

import json
import struct
from pathlib import Path

import pytest

from app.backup.bundle import BundleArtifact, BundleReader, create_bundle
from app.backup.constants import (
    BUNDLE_MAGIC,
    CONTAINER_MAGIC,
    MAX_MANIFEST_BYTES,
    TOOL_NAME,
)
from app.backup.crypto import (
    decrypt_container,
    encrypt_container,
    read_container_header,
    validate_passphrase,
)
from app.backup.errors import (
    AuthenticationError,
    BackupError,
    BundleError,
    CompatibilityError,
    IntegrityError,
    ManifestError,
)
from app.backup.manifest import build_manifest, summarize_manifest, validate_manifest

PASSPHRASE = "correct horse battery staple"


def _consistency() -> dict[str, object]:
    return {
        "active_runtime_sessions": 0,
        "queued_knowledge_jobs": 0,
        "running_knowledge_jobs": 0,
        "queued_knowledge_index_jobs": 0,
        "running_knowledge_index_jobs": 0,
        "in_progress_calls": 0,
        "running_campaigns": 0,
        "captured_at": "2026-11-12T00:00:00Z",
        "writers_stopped": True,
    }


def _manifest(**overrides: object) -> dict[str, object]:
    values: dict[str, object] = {
        "application_version": "0.1.0",
        "database": {
            "engine": "postgresql",
            "server_version": "16.14",
            "migration_revision": "d2f8b0c4e6a3",
            "database_name": "oneone",
            "dump_format": "pg_dump-custom",
        },
        "configuration": {"environment": "test"},
        "consistency": _consistency(),
        "installation": {"label": "test"},
    }
    values.update(overrides)
    return build_manifest(**values)  # type: ignore[arg-type]


def _staged(tmp_path: Path, name: str, data: bytes) -> Path:
    path = tmp_path / name
    path.write_bytes(data)
    return path


def _artifacts(tmp_path: Path) -> list[BundleArtifact]:
    return [
        BundleArtifact(
            name="database",
            kind="pg_dump_custom",
            source_path=_staged(tmp_path, "database.dump", b"PGDMP" + b"d" * 4096),
            path="database/oneone.dump",
            mode="0600",
        ),
        BundleArtifact(
            name="knowledge-storage",
            kind="tar_gz_tree",
            source_path=_staged(tmp_path, "tree.tar.gz", b"\x1f\x8b" + b"t" * 1024),
            path="files/knowledge-storage.tar.gz",
            mode="0600",
            file_count=3,
            uncompressed_size=777,
        ),
        BundleArtifact(
            name="secrets/application-secret-key",
            kind="secret_file",
            source_path=_staged(tmp_path, "secret-key", b"k" * 48),
            path="secrets/application-secret-key",
            mode="0600",
        ),
        BundleArtifact(
            name="configuration",
            kind="json",
            source_path=_staged(tmp_path, "configuration.json", b'{"environment":"test"}'),
            path="configuration/installation.json",
            mode="0600",
        ),
    ]


def _archive(tmp_path: Path, passphrase: str = PASSPHRASE) -> Path:
    bundle = create_bundle(tmp_path / "bundle", _manifest(), _artifacts(tmp_path))
    archive = tmp_path / "backup.oneone"
    encrypt_container(
        tmp_path / "bundle",
        archive,
        passphrase,
        envelope_meta={
            "format_version": 1,
            "container_version": 1,
            "tool": TOOL_NAME,
            "created_at": bundle.manifest["created_at"],
            "application_version": "0.1.0",
            "migration_revision": "d2f8b0c4e6a3",
            "manifest_sha256": "a" * 64,
        },
    )
    return archive


def _rewrite_header(archive: Path, mutate) -> Path:
    raw = archive.read_bytes()
    assert raw.startswith(CONTAINER_MAGIC)
    offset = len(CONTAINER_MAGIC)
    (length,) = struct.unpack(">I", raw[offset : offset + 4])
    header = json.loads(raw[offset + 4 : offset + 4 + length].decode("utf-8"))
    mutate(header)
    header_bytes = json.dumps(header, sort_keys=True, separators=(",", ":")).encode("utf-8")
    output = archive.with_name("mutated.oneone")
    payload = raw[offset + 4 + length :]
    output.write_bytes(
        CONTAINER_MAGIC + struct.pack(">I", len(header_bytes)) + header_bytes + payload
    )
    return output


def test_round_trip_verifies_all_artifacts(tmp_path: Path) -> None:
    archive = _archive(tmp_path)
    output = tmp_path / "decrypted.bundle"
    info = decrypt_container(archive, PASSPHRASE, output)
    assert len(info.bundle_sha256) == 64
    with BundleReader(output) as reader:
        summary = reader.verify_all()
        expected = sum(record["size"] for record in reader.artifacts)
        assert summary == {"artifact_count": 4, "total_bytes": expected}
        assert reader.manifest["database"]["migration_revision"] == "d2f8b0c4e6a3"
        assert summarize_manifest(reader.manifest)["artifacts"][0]["name"] == "database"


def test_wrong_passphrase_is_authentication_failure(tmp_path: Path) -> None:
    archive = _archive(tmp_path)
    with pytest.raises(AuthenticationError):
        decrypt_container(archive, "not the right passphrase", tmp_path / "out")


def test_payload_tamper_is_integrity_failure(tmp_path: Path) -> None:
    archive = _archive(tmp_path)
    header = read_container_header(archive)
    data = bytearray(archive.read_bytes())
    data[header["payload_offset"] + 40] ^= 0x01
    tampered = tmp_path / "tampered.oneone"
    tampered.write_bytes(bytes(data))
    with pytest.raises(IntegrityError):
        decrypt_container(tampered, PASSPHRASE, tmp_path / "out")


@pytest.mark.parametrize("cut", [1, 4, 16, 64, 512])
def test_truncation_is_rejected(tmp_path: Path, cut: int) -> None:
    archive = _archive(tmp_path)
    data = archive.read_bytes()
    truncated = tmp_path / f"truncated-{cut}.oneone"
    truncated.write_bytes(data[: max(1, len(data) - cut)])
    with pytest.raises((IntegrityError, CompatibilityError, BackupError)):
        decrypt_container(truncated, PASSPHRASE, tmp_path / "out")


def test_unsupported_container_version(tmp_path: Path) -> None:
    archive = _archive(tmp_path)
    mutated = _rewrite_header(archive, lambda header: header.update({"container_version": 99}))
    with pytest.raises(CompatibilityError):
        read_container_header(mutated)


def test_header_tamper_is_detected_against_authenticated_envelope(tmp_path: Path) -> None:
    archive = _archive(tmp_path)
    mutated = _rewrite_header(
        archive, lambda header: header.update({"created_at": "1999-01-01T00:00:00Z"})
    )
    with pytest.raises(IntegrityError):
        decrypt_container(mutated, PASSPHRASE, tmp_path / "out")


def test_public_header_contains_no_secret_material(tmp_path: Path) -> None:
    archive = _archive(tmp_path)
    header = read_container_header(archive)
    encoded = json.dumps(header)
    assert "correct horse" not in encoded
    assert "application-secret-key" not in encoded
    assert header["tool"] == TOOL_NAME
    assert header["payload_size"] > 0


def test_missing_required_artifact_is_rejected(tmp_path: Path) -> None:
    manifest = _manifest()
    manifest["artifacts"] = [
        {
            "name": "database",
            "kind": "pg_dump_custom",
            "path": "database/oneone.dump",
            "size": 1,
            "sha256": "a" * 64,
        }
    ]
    with pytest.raises(ManifestError):
        validate_manifest(manifest)


def test_unsupported_manifest_format_version(tmp_path: Path) -> None:
    manifest = _manifest()
    manifest["backup_format_version"] = 2
    with pytest.raises(ManifestError):
        validate_manifest(manifest)


def test_duplicate_artifact_names_and_path_traversal(tmp_path: Path) -> None:
    manifest = _manifest()
    record = {
        "name": "database",
        "kind": "pg_dump_custom",
        "path": "database/oneone.dump",
        "size": 1,
        "sha256": "a" * 64,
    }
    manifest["artifacts"] = [record, dict(record)]
    with pytest.raises(ManifestError):
        validate_manifest(manifest)
    manifest["artifacts"] = [dict(record, name="configuration", path="../../escape")]
    with pytest.raises(ManifestError):
        validate_manifest(manifest)


def test_bundle_rejects_trailing_bytes_and_hash_mismatch(tmp_path: Path) -> None:
    bundle_path = tmp_path / "bundle"
    create_bundle(bundle_path, _manifest(), _artifacts(tmp_path))

    appended = tmp_path / "appended.bundle"
    appended.write_bytes(bundle_path.read_bytes() + b"extra")
    with pytest.raises(IntegrityError):
        BundleReader(appended)

    data = bytearray(bundle_path.read_bytes())
    data[-1] ^= 0x01
    corrupted = tmp_path / "corrupted.bundle"
    corrupted.write_bytes(bytes(data))
    with BundleReader(corrupted) as reader:
        with pytest.raises(IntegrityError):
            reader.verify_all()


def test_bundle_rejects_non_bundle_and_truncated_manifest(tmp_path: Path) -> None:
    not_bundle = tmp_path / "not-bundle"
    not_bundle.write_bytes(b"nope")
    with pytest.raises(BundleError):
        BundleReader(not_bundle)

    truncated = tmp_path / "truncated.bundle"
    truncated.write_bytes(BUNDLE_MAGIC + struct.pack(">I", MAX_MANIFEST_BYTES + 1))
    with pytest.raises(BundleError):
        BundleReader(truncated)


def test_create_bundle_cleans_up_when_source_is_missing(tmp_path: Path) -> None:
    destination = tmp_path / "never.bundle"
    artifacts = _artifacts(tmp_path)
    artifacts[0] = BundleArtifact(
        name="database",
        kind="pg_dump_custom",
        source_path=tmp_path / "missing.dump",
        path="database/oneone.dump",
    )
    with pytest.raises(BundleError):
        create_bundle(destination, _manifest(), artifacts)
    assert not destination.exists()


def test_unicode_and_space_paths_round_trip(tmp_path: Path) -> None:
    unicode_dir = tmp_path / "backup folder ünïcode"
    unicode_dir.mkdir()
    artifacts = [
        BundleArtifact(
            name="database",
            kind="pg_dump_custom",
            source_path=_staged(tmp_path, "データ.dump", b"PGDMP" + "内容".encode()),
            path="database/oneone.dump",
        ),
        BundleArtifact(
            name="knowledge-storage",
            kind="tar_gz_tree",
            source_path=_staged(tmp_path, "tree file.tar.gz", b"\x1f\x8b" + "файл".encode()),
            path="files/knowledge-storage.tar.gz",
            file_count=1,
            uncompressed_size=8,
        ),
        BundleArtifact(
            name="secrets/application-secret-key",
            kind="secret_file",
            source_path=_staged(tmp_path, "secret key", b"s" * 40),
            path="secrets/application-secret-key",
        ),
        BundleArtifact(
            name="configuration",
            kind="json",
            source_path=_staged(tmp_path, "конфиг.json", b"{}"),
            path="configuration/installation.json",
        ),
    ]
    bundle = unicode_dir / "bundle with spaces"
    create_bundle(bundle, _manifest(), artifacts)
    archive = unicode_dir / "archive ünïcode.oneone"
    encrypt_container(
        bundle,
        archive,
        PASSPHRASE,
        envelope_meta={
            "format_version": 1,
            "container_version": 1,
            "tool": TOOL_NAME,
            "created_at": "2026-11-12T00:00:00Z",
            "application_version": "0.1.0",
            "migration_revision": "d2f8b0c4e6a3",
            "manifest_sha256": "a" * 64,
        },
    )
    output = unicode_dir / "décrypté"
    decrypt_container(archive, PASSPHRASE, output)
    with BundleReader(output) as reader:
        assert reader.verify_all()["artifact_count"] == 4


def _valid_artifacts() -> list[dict[str, object]]:
    names = [
        ("database", "pg_dump_custom", "database/oneone.dump"),
        ("knowledge-storage", "tar_gz_tree", "files/knowledge-storage.tar.gz"),
        ("secrets/application-secret-key", "secret_file", "secrets/application-secret-key"),
        ("configuration", "json", "configuration/installation.json"),
    ]
    return [
        {"name": name, "kind": kind, "path": path, "size": 1, "sha256": "a" * 64}
        for name, kind, path in names
    ]


def test_manifest_records_and_summarizes_installation_identity() -> None:
    manifest = _manifest(
        installation={
            "label": "site-a",
            "id": "inst_" + "a" * 32,
            "identity": {
                "last_observed_at": "2026-11-12T00:00:00Z",
                "clock_anomaly_at": None,
                "rotated_at": None,
                "previous_installation_id": None,
                "entitlement": {
                    "id": "ent_" + "b" * 32,
                    "installation_id": "inst_" + "a" * 32,
                    "days": 7,
                    "release": "oneone-1",
                    "expires_at": "2026-11-19T00:00:00Z",
                },
            },
        }
    )
    manifest["artifacts"] = _valid_artifacts()
    validate_manifest(manifest)
    summary = summarize_manifest(manifest)
    assert summary["installation"]["id"] == "inst_" + "a" * 32
    assert summary["installation"]["identity"]["entitlement"]["days"] == 7
    # The manifest never carries a signed entitlement or any key material.
    assert "signed_entitlement" not in json.dumps(manifest)


def test_manifest_accepts_legacy_consistency_without_index_counts() -> None:
    legacy = _consistency()
    legacy.pop("queued_knowledge_index_jobs")
    legacy.pop("running_knowledge_index_jobs")
    manifest = _manifest(consistency=legacy)
    manifest["artifacts"] = _valid_artifacts()
    validate_manifest(manifest)


def test_manifest_rejects_malformed_installation_identity() -> None:
    manifest = _manifest(installation={"label": "x", "id": "inst_bad", "identity": []})
    manifest["artifacts"] = _valid_artifacts()
    with pytest.raises(ManifestError):
        validate_manifest(manifest)
    bad_count = _consistency()
    bad_count["running_knowledge_index_jobs"] = -1
    bad = _manifest(consistency=bad_count)
    bad["artifacts"] = _valid_artifacts()
    with pytest.raises(ManifestError):
        validate_manifest(bad)


def test_passphrase_policy() -> None:
    with pytest.raises(BackupError):
        validate_passphrase("", creating=True)
    with pytest.raises(BackupError):
        validate_passphrase("short", creating=True)
    with pytest.raises(BackupError):
        validate_passphrase("line\nbreak passphrase", creating=True)
    validate_passphrase("long enough passphrase", creating=True)
    validate_passphrase("x", creating=False)


def test_multi_megabyte_payload_round_trip(tmp_path: Path) -> None:
    payload = b"z" * (2 * 1024 * 1024)
    artifacts = _artifacts(tmp_path)
    artifacts[0] = BundleArtifact(
        name="database",
        kind="pg_dump_custom",
        source_path=_staged(tmp_path, "large.dump", b"PGDMP" + payload),
        path="database/oneone.dump",
    )
    bundle = create_bundle(tmp_path / "large.bundle", _manifest(), artifacts)
    assert bundle.size > len(payload)
    archive = tmp_path / "large.oneone"
    encrypt_container(
        bundle_path=tmp_path / "large.bundle",
        archive_path=archive,
        passphrase=PASSPHRASE,
        envelope_meta={
            "format_version": 1,
            "container_version": 1,
            "tool": TOOL_NAME,
            "created_at": bundle.manifest["created_at"],
            "application_version": "0.1.0",
            "migration_revision": "d2f8b0c4e6a3",
            "manifest_sha256": "a" * 64,
        },
    )
    output = tmp_path / "large.out"
    decrypt_container(archive, PASSPHRASE, output)
    with BundleReader(output) as reader:
        assert reader.verify_all()["total_bytes"] > len(payload)
