"""Tests for operator workflows: inspect, verify, retention and safety checks."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tarfile
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text

from app.backup import artifacts as artifacts_module
from app.backup import service
from app.backup.bundle import BundleArtifact, create_bundle
from app.backup.constants import TOOL_NAME
from app.backup.crypto import encrypt_container
from app.backup.errors import (
    ArtifactError,
    AuthenticationError,
    BackupError,
    CompatibilityError,
    IntegrityError,
    RestoreError,
    RetentionError,
)
from app.backup.manifest import build_manifest
from app.backup.service import RestoreOptions, inspect_archive, prune_backups, verify_archive

PASSPHRASE = "correct horse battery staple"
SECRET_KEY = "unit-test-installation-secret-key-value"


def _manifest(
    revision: str,
    created_at: str,
    *,
    installation_id: str | None = None,
    last_observed_at: str | None = None,
) -> dict[str, object]:
    installation: dict[str, object] = {"label": "unit"}
    if installation_id is not None:
        installation["id"] = installation_id
    if last_observed_at is not None:
        installation["identity"] = {"last_observed_at": last_observed_at}
    return build_manifest(
        application_version="0.1.0",
        database={
            "engine": "postgresql",
            "server_version": "16.14",
            "migration_revision": revision,
            "database_name": "oneone",
            "dump_format": "pg_dump-custom",
        },
        configuration={"environment": "test"},
        consistency={
            "active_runtime_sessions": 0,
            "queued_knowledge_jobs": 0,
            "running_knowledge_jobs": 0,
            "queued_knowledge_index_jobs": 0,
            "running_knowledge_index_jobs": 0,
            "in_progress_calls": 0,
            "running_campaigns": 0,
            "captured_at": created_at,
        },
        installation=installation,
        created_at=created_at,
    )


def _make_archive(
    directory: Path,
    *,
    revision: str = "d2f8b0c4e6a3",
    created_at: str = "2026-11-12T00:00:00Z",
    name: str | None = None,
    installation_id: str | None = None,
    last_observed_at: str | None = None,
) -> Path:
    import tarfile

    directory.mkdir(parents=True, exist_ok=True)
    staged = directory / f"stage-{uuid4().hex}"
    staged.mkdir(parents=True, exist_ok=True)
    (staged / "database.dump").write_bytes(b"PGDMP" + b"d" * 128)
    source = staged / "storage-source"
    source.mkdir()
    (source / "hello.txt").write_bytes(b"hello storage")
    tar_path = staged / "tree.tar.gz"
    with tarfile.open(tar_path, "w:gz") as archive:
        archive.add(source / "hello.txt", arcname="hello.txt")
    (staged / "secret").write_bytes(SECRET_KEY.encode())
    (staged / "configuration.json").write_bytes(b"{}")
    bundle = create_bundle(
        staged / "bundle",
        _manifest(
            revision,
            created_at,
            installation_id=installation_id,
            last_observed_at=last_observed_at,
        ),
        [
            BundleArtifact(
                "database",
                "pg_dump_custom",
                staged / "database.dump",
                "database/oneone.dump",
            ),
            BundleArtifact(
                "knowledge-storage",
                "tar_gz_tree",
                staged / "tree.tar.gz",
                "files/knowledge-storage.tar.gz",
                file_count=1,
                uncompressed_size=len(b"hello storage"),
            ),
            BundleArtifact(
                "secrets/application-secret-key",
                "secret_file",
                staged / "secret",
                "secrets/application-secret-key",
                mode="0600",
            ),
            BundleArtifact(
                "configuration",
                "json",
                staged / "configuration.json",
                "configuration/installation.json",
            ),
        ],
    )
    archive = directory / (name or f"archive-{revision}-{created_at.replace(':', '')}.oneone")
    manifest_sha256 = hashlib.sha256(
        json.dumps(
            bundle.manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
    ).hexdigest()
    encrypt_container(
        staged / "bundle",
        archive,
        PASSPHRASE,
        envelope_meta={
            "format_version": 1,
            "container_version": 1,
            "tool": TOOL_NAME,
            "created_at": created_at,
            "application_version": "0.1.0",
            "migration_revision": revision,
            "manifest_sha256": manifest_sha256,
        },
    )
    assert bundle.size > 0
    return archive


def _passphrase_file(tmp_path: Path) -> Path:
    path = tmp_path / "passphrase"
    path.write_text(PASSPHRASE + "\n", encoding="utf-8")
    path.chmod(0o600)
    return path


def test_inspect_public_and_authenticated(tmp_path: Path) -> None:
    archive = _make_archive(tmp_path)
    public = inspect_archive(archive=archive, passphrase_file=None, public_only=True)
    assert public["authenticated"] is False
    assert public["container"]["tool"] == TOOL_NAME
    assert PASSPHRASE not in json.dumps(public)
    assert SECRET_KEY not in json.dumps(public)

    authenticated = inspect_archive(
        archive=archive, passphrase_file=_passphrase_file(tmp_path), public_only=False
    )
    assert authenticated["authenticated"] is True
    assert authenticated["manifest"]["database"]["migration_revision"] == "d2f8b0c4e6a3"
    assert SECRET_KEY not in json.dumps(authenticated)


def test_verify_archive_and_wrong_passphrase(tmp_path: Path) -> None:
    archive = _make_archive(tmp_path)
    result = verify_archive(archive=archive, passphrase_file=_passphrase_file(tmp_path), deep=False)
    assert result["verified"] is True
    assert result["artifacts"]["count"] == 4

    wrong = tmp_path / "wrong-passphrase"
    wrong.write_text("wrong passphrase entirely\n", encoding="utf-8")
    wrong.chmod(0o600)
    with pytest.raises(AuthenticationError):
        verify_archive(archive=archive, passphrase_file=wrong, deep=False)


def test_verify_rejects_tampered_payload(tmp_path: Path) -> None:
    archive = _make_archive(tmp_path)
    data = bytearray(archive.read_bytes())
    data[-5] ^= 0x02
    tampered = tmp_path / "tampered.oneone"
    tampered.write_bytes(bytes(data))
    with pytest.raises(IntegrityError):
        verify_archive(archive=tampered, passphrase_file=_passphrase_file(tmp_path))


def test_retention_keeps_latest_and_unrelated_files(tmp_path: Path) -> None:
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()
    names = []
    for index in range(4):
        created_at = f"2026-11-1{index}T00:00:00Z"
        archive = _make_archive(
            backup_dir,
            created_at=created_at,
            revision="d2f8b0c4e6a3",
            name=f"oneone-backup-2026111{index}T000000Z-{index:08x}.oneone",
        )
        names.append(archive.name)
    unrelated = backup_dir / "operator-notes.txt"
    unrelated.write_text("keep me", encoding="utf-8")
    fake = backup_dir / "oneone-backup-20260101T000000Z-deadbeef.oneone"
    fake.write_text("not a backup", encoding="utf-8")

    result = prune_backups(backup_dir=backup_dir, keep=2)
    remaining = sorted(path.name for path in backup_dir.iterdir())
    assert set(result["deleted"]) == set(names[:2])
    assert unrelated.name in remaining
    assert fake.name in remaining
    assert sorted(result["kept"]) == sorted(names[2:])
    assert len([name for name in remaining if name.startswith("oneone-backup-")]) == 3


def test_retention_is_idempotent_and_validates_counts(tmp_path: Path) -> None:
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()
    _make_archive(backup_dir, name="oneone-backup-20261112T000000Z-aaaaaaaa.oneone")
    first = prune_backups(backup_dir=backup_dir, keep=5)
    assert first["deleted"] == []
    with pytest.raises(RetentionError):
        prune_backups(backup_dir=backup_dir, keep=-1)


def test_prune_keep_zero_removes_owned_archives_only(tmp_path: Path) -> None:
    backup_dir = tmp_path / "backups-zero"
    backup_dir.mkdir()
    first = _make_archive(
        backup_dir, name="oneone-backup-20261110T000000Z-aaaaaaaa.oneone"
    )
    second = _make_archive(
        backup_dir, name="oneone-backup-20261111T000000Z-bbbbbbbb.oneone"
    )
    unrelated = backup_dir / "keep-me.txt"
    unrelated.write_text("unrelated", encoding="utf-8")
    result = prune_backups(backup_dir=backup_dir, keep=0)
    assert sorted(result["deleted"]) == sorted([first.name, second.name])
    assert not first.exists() and not second.exists()
    assert unrelated.read_text(encoding="utf-8") == "unrelated"


def test_passphrase_file_and_database_url_file_validation(tmp_path: Path) -> None:
    with pytest.raises(BackupError):
        service._read_passphrase(tmp_path / "missing", creating=False)
    short = tmp_path / "short"
    short.write_text("short\n", encoding="utf-8")
    with pytest.raises(BackupError):
        service._read_passphrase(short, creating=True)

    url_file = tmp_path / "database-url"
    url_file.write_text("postgresql+psycopg://oneone:secret@db:5432/oneone\n", encoding="utf-8")
    assert service._read_database_url(url_file).startswith("postgresql+psycopg://")
    with pytest.raises(BackupError):
        service._read_database_url(tmp_path / "absent")


def test_insufficient_storage_is_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        artifacts_module.shutil,
        "disk_usage",
        lambda _path: type("Usage", (), {"total": 10, "used": 10, "free": 10})(),
    )
    with pytest.raises(ArtifactError):
        artifacts_module.ensure_free_space(tmp_path, 1024 * 1024)
    monkeypatch.setattr(
        artifacts_module.shutil,
        "disk_usage",
        lambda _path: type("Usage", (), {"total": 10, "used": 1, "free": 100_000_000})(),
    )
    artifacts_module.ensure_free_space(tmp_path, 1024)


def test_restore_rejects_unknown_migration_revision(tmp_path: Path) -> None:
    archive = _make_archive(tmp_path, revision="deadbeefdead")
    database_url_file = tmp_path / "database-url"
    database_url_file.write_text(
        "postgresql+psycopg://oneone:unused@127.0.0.1:1/oneone\n", encoding="utf-8"
    )
    options = RestoreOptions(
        archive=archive,
        storage_dir=tmp_path / "restore-storage",
        secret_key_out=tmp_path / "restore-secrets" / "oneone-secret-key",
        database_url_file=database_url_file,
        passphrase_file=_passphrase_file(tmp_path),
    )
    with pytest.raises(CompatibilityError):
        service.restore_archive(options)
    storage = tmp_path / "restore-storage"
    assert not storage.exists() or not any(storage.iterdir())


def test_restore_rejects_older_revision_without_upgrade(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.backup import service as service_module

    monkeypatch.setattr(
        service_module, "_alembic_head", lambda: ("d2f8b0c4e6a3", {"c1e7a9b3d5f2"})
    )
    archive = _make_archive(tmp_path, revision="c1e7a9b3d5f2")
    database_url_file = tmp_path / "database-url"
    database_url_file.write_text(
        "postgresql+psycopg://oneone:unused@127.0.0.1:1/oneone\n", encoding="utf-8"
    )
    options = RestoreOptions(
        archive=archive,
        storage_dir=tmp_path / "restore-storage",
        secret_key_out=tmp_path / "restore-secrets" / "oneone-secret-key",
        database_url_file=database_url_file,
        passphrase_file=_passphrase_file(tmp_path),
    )
    with pytest.raises(CompatibilityError):
        service.restore_archive(options)


def test_restore_quarantines_and_writes_secret_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive = _make_archive(tmp_path)
    storage = tmp_path / "restored-storage"
    secret_out = tmp_path / "restored-secrets" / "oneone-secret-key"
    database_url_file = tmp_path / "database-url"
    database_url_file.write_text(
        "postgresql+psycopg://oneone:unused@127.0.0.1:1/oneone\n", encoding="utf-8"
    )

    from app.backup import service as service_module

    monkeypatch.setattr(
        service_module, "_alembic_head", lambda: ("d2f8b0c4e6a3", {"d2f8b0c4e6a3"})
    )
    monkeypatch.setattr(service_module, "ensure_fresh_target", lambda _url: None)
    monkeypatch.setattr(
        service_module.database_module, "list_dump", lambda *a, **k: {"entries": 1}
    )
    monkeypatch.setattr(service_module, "restore_database", lambda *a, **k: SimpleRestore())
    monkeypatch.setattr(service_module, "migration_revision", lambda _url: "d2f8b0c4e6a3")
    monkeypatch.setattr(service_module, "quarantine_restored_database", lambda _url: {"calls": 1})
    monkeypatch.setattr(service_module, "grant_runtime_role", lambda *a, **k: None)
    monkeypatch.setattr(service_module, "installation_identity", lambda _url: None)
    monkeypatch.setattr(
        service_module,
        "_verify_restored",
        lambda *a, **k: {
            "counts": {},
            "releases": [],
            "release_count_total": 0,
            "credentials": {"checked": 1, "decrypted": 1, "failed": 0, "by_table": {}},
            "storage": {"file_count": 0, "total_bytes": 0, "sample_checked": 0, "sample_failed": 0},
        },
    )
    options = RestoreOptions(
        archive=archive,
        storage_dir=storage,
        secret_key_out=secret_out,
        database_url_file=database_url_file,
        passphrase_file=_passphrase_file(tmp_path),
    )
    result = service.restore_archive(options)
    assert result["status"] == "ok"
    assert secret_out.read_bytes() == SECRET_KEY.encode()
    assert result["quarantine"] == {"calls": 1}


class SimpleRestore:
    duration_seconds = 0.1


def _database_url_file(tmp_path: Path) -> Path:
    path = tmp_path / "database-url"
    path.write_text(
        "postgresql+psycopg://oneone:unused@127.0.0.1:1/oneone\n", encoding="utf-8"
    )
    return path


def test_restore_rejects_identity_mismatch_before_touching_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.backup import service as service_module

    archive = _make_archive(tmp_path, installation_id="inst_" + "a" * 32)
    monkeypatch.setattr(
        service_module, "_alembic_head", lambda: ("d2f8b0c4e6a3", {"d2f8b0c4e6a3"})
    )
    reached = {"fresh": False}
    monkeypatch.setattr(
        service_module,
        "ensure_fresh_target",
        lambda _url: reached.__setitem__("fresh", True),
    )
    options = RestoreOptions(
        archive=archive,
        storage_dir=tmp_path / "restore-storage",
        secret_key_out=tmp_path / "restore-secrets" / "oneone-secret-key",
        database_url_file=_database_url_file(tmp_path),
        passphrase_file=_passphrase_file(tmp_path),
        expected_installation_id="inst_" + "b" * 32,
    )
    with pytest.raises(CompatibilityError):
        service.restore_archive(options)
    assert reached["fresh"] is False


def test_restore_identity_change_is_explicit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.backup import service as service_module

    archive = _make_archive(tmp_path, installation_id="inst_" + "a" * 32)
    monkeypatch.setattr(
        service_module, "_alembic_head", lambda: ("d2f8b0c4e6a3", {"d2f8b0c4e6a3"})
    )

    def reached(_url: str) -> None:
        raise RuntimeError("reached target validation")

    monkeypatch.setattr(service_module, "ensure_fresh_target", reached)
    options = RestoreOptions(
        archive=archive,
        storage_dir=tmp_path / "restore-storage",
        secret_key_out=tmp_path / "restore-secrets" / "oneone-secret-key",
        database_url_file=_database_url_file(tmp_path),
        passphrase_file=_passphrase_file(tmp_path),
        expected_installation_id="inst_" + "b" * 32,
        allow_identity_change=True,
    )
    with pytest.raises(RuntimeError, match="reached target validation"):
        service.restore_archive(options)


def test_identity_binding_ignores_clock_observation() -> None:
    first = {
        "id": "inst_" + "a" * 32,
        "last_observed_at": "2026-11-12T00:00:00Z",
        "entitlement": {"id": "ent_1"},
    }
    second = dict(first, last_observed_at="2026-11-13T00:00:00Z")
    assert service._identity_binding(first) == ("inst_" + "a" * 32, "ent_1")
    assert service._identity_binding(first) == service._identity_binding(second)
    assert service._identity_binding(None) == (None, None)


def test_installation_section_omits_identity_when_unavailable() -> None:
    assert service._installation_section("label", None) == {"label": "label", "id": None}
    section = service._installation_section(
        "label",
        {
            "id": "inst_" + "a" * 32,
            "last_observed_at": "2026-11-12T00:00:00Z",
            "entitlement": {"id": "ent_1"},
        },
    )
    assert section["id"] == "inst_" + "a" * 32
    assert section["identity"]["last_observed_at"] == "2026-11-12T00:00:00Z"
    assert "id" not in section["identity"]


def test_validate_restored_identity_rules() -> None:
    archived = "inst_" + "a" * 32
    entitlement_id = "ent_" + "c" * 32
    manifest = {
        "installation": {
            "id": archived,
            "identity": {
                "last_observed_at": "2026-11-12T00:00:00Z",
                "entitlement": {"id": entitlement_id},
            },
        }
    }

    preserved = service._validate_restored_identity(
        manifest,
        {
            "id": archived,
            "last_observed_at": "2026-11-12T00:00:00Z",
            "entitlement": {"id": entitlement_id},
        },
        archived_id=archived,
        expected_id=None,
        replaced=False,
    )
    assert preserved["action"] == "preserved"

    with pytest.raises(RestoreError):
        service._validate_restored_identity(
            manifest,
            {"id": "inst_" + "b" * 32},
            archived_id=archived,
            expected_id=None,
            replaced=False,
        )

    with pytest.raises(RestoreError):
        service._validate_restored_identity(
            manifest,
            {
                "id": archived,
                "last_observed_at": "2026-11-01T00:00:00Z",
                "entitlement": {"id": entitlement_id},
            },
            archived_id=archived,
            expected_id=None,
            replaced=False,
        )

    with pytest.raises(RestoreError):
        service._validate_restored_identity(
            manifest,
            {
                "id": archived,
                "last_observed_at": "2026-11-12T00:00:00Z",
                "entitlement": {"id": "ent_" + "d" * 32},
            },
            archived_id=archived,
            expected_id=None,
            replaced=False,
        )

    replaced = service._validate_restored_identity(
        manifest,
        {"id": "inst_" + "b" * 32, "last_observed_at": "2026-11-12T00:00:00Z"},
        archived_id=archived,
        expected_id="inst_" + "b" * 32,
        replaced=True,
    )
    assert replaced["action"] == "replaced"

    with pytest.raises(RestoreError):
        service._validate_restored_identity(
            manifest,
            {"id": "inst_" + "b" * 32, "entitlement": {"id": "ent_1"}},
            archived_id=archived,
            expected_id="inst_" + "b" * 32,
            replaced=True,
        )

    unbound = service._validate_restored_identity(
        {"installation": {"id": None}},
        {"id": archived},
        archived_id=None,
        expected_id=None,
        replaced=False,
    )
    assert unbound["action"] == "unbound"


def test_verify_restored_counts_credentials_without_exposing_them(tmp_path: Path) -> None:
    from app.backup.service import _fernet_for, _verify_restored

    key = "another-installation-secret-key-value"
    fernet, _ = _fernet_for(key)
    token = fernet.encrypt(b"synthetic-provider-key").decode("ascii")

    url = f"sqlite:///{(tmp_path / 'restore.db').as_posix()}"
    engine = create_engine(url)
    with engine.begin() as connection:
        connection.execute(
            text(
                "CREATE TABLE provider_connections "
                "(id TEXT PRIMARY KEY, credentials_encrypted TEXT)"
            )
        )
        connection.execute(
            text(
                "CREATE TABLE integrations (id TEXT PRIMARY KEY, credentials_encrypted TEXT)"
            )
        )
        connection.execute(
            text("CREATE TABLE tools (id TEXT PRIMARY KEY, auth_secret TEXT, headers TEXT)")
        )
        connection.execute(
            text("INSERT INTO provider_connections VALUES ('pc_1', :token)"), {"token": token}
        )
        connection.execute(
            text("INSERT INTO integrations VALUES ('int_1', :token)"), {"token": token}
        )
        connection.execute(
            text("INSERT INTO tools VALUES ('t_1', :secret, '{}')"),
            {"secret": "enc:v1:" + token},
        )
    engine.dispose()

    storage = tmp_path / "restored-storage"
    storage.mkdir()
    manifest = _manifest("d2f8b0c4e6a3", "2026-11-12T00:00:00Z")
    result = _verify_restored(url, key, storage, manifest)
    assert result["credentials"]["checked"] == 3
    assert result["credentials"]["decrypted"] == 3
    assert result["credentials"]["failed"] == 0

    bad_key = "different-installation-secret-key-value"
    failed = _verify_restored(url, bad_key, storage, manifest)
    assert failed["credentials"]["failed"] == 3

    missing_manifest = _manifest("d2f8b0c4e6a3", "2026-11-12T00:00:00Z")
    missing_manifest["verification"] = {
        "counts": {},
        "releases": [],
        "release_count_total": 0,
        "storage": {
            "file_count": 1,
            "total_bytes": 5,
            "sample": [{"path": "absent.txt", "size": 5, "sha256": "0" * 64}],
        },
    }
    with pytest.raises(RestoreError):
        _verify_restored(url, key, storage, missing_manifest)


def test_cli_preflight_returns_not_ready_exit_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.backup import cli

    monkeypatch.setattr(cli, "_backup_dir", lambda _value: tmp_path)
    monkeypatch.setattr(cli, "_storage_dir", lambda _value: tmp_path)
    monkeypatch.setattr(cli, "preflight", lambda **_kwargs: {"status": "ok", "ready": False})
    assert cli.main(["preflight"]) == cli.EXIT_NOT_READY
    monkeypatch.setattr(cli, "preflight", lambda **_kwargs: {"status": "ok", "ready": True})
    assert cli.main(["preflight", "--json"]) == cli.EXIT_OK


def test_archive_name_is_retention_owned_pattern() -> None:
    name = service._archive_name("2026-11-12T05:12:34Z")
    assert re.match(r"^oneone-backup-\d{8}T\d{6}Z-[0-9a-f]{8}\.oneone$", name)


def _write_tar_member(path: Path, member_name: str, payload: bytes = b"pwned") -> Path:
    import io

    with tarfile.open(path, "w:gz") as archive:
        info = tarfile.TarInfo(name=member_name)
        info.size = len(payload)
        archive.addfile(info, io.BytesIO(payload))
    return path


@pytest.mark.parametrize(
    "member_name",
    ["../escape.txt", "/absolute.txt", "nested/../../escape.txt", "..\\windows.txt"],
)
def test_extract_tree_archive_rejects_path_traversal(
    tmp_path: Path, member_name: str
) -> None:
    archive = _write_tar_member(tmp_path / "evil.tar.gz", member_name)
    destination = tmp_path / "dest"
    destination.mkdir()
    with pytest.raises(ArtifactError):
        artifacts_module.extract_tree_archive(archive, destination)
    assert not (tmp_path / "escape.txt").exists()
    assert not (tmp_path / "absolute.txt").exists()
    assert not (tmp_path / "windows.txt").exists()


def test_capture_rejects_symlinks_without_walking_them(tmp_path: Path) -> None:
    source = tmp_path / "storage"
    source.mkdir()
    (source / "real.txt").write_text("data", encoding="utf-8")
    try:
        (source / "loop").symlink_to(source, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symbolic links are not available in this environment")
    with pytest.raises(ArtifactError):
        artifacts_module.create_tree_archive(source, tmp_path / "tree.tar.gz")


def test_passphrase_file_requires_private_mode(tmp_path: Path) -> None:
    if os.name == "nt":
        pytest.skip("POSIX permission bits are not available on Windows")
    from app.backup.service import _read_passphrase

    path = tmp_path / "passphrase"
    path.write_text(PASSPHRASE + "\n", encoding="utf-8")
    path.chmod(0o644)
    with pytest.raises(BackupError):
        _read_passphrase(path, creating=True)
    path.chmod(0o600)
    assert _read_passphrase(path, creating=True) == PASSPHRASE
