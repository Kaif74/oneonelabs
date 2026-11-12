"""Streaming age container used by OneOne backups.

Every cryptographic operation is provided by the maintained age implementation
(``pyrage``).  The complete plaintext bundle is encrypted to a fresh random
X25519 identity with ``age`` X25519 mode.  That identity is wrapped with the
operator's recovery passphrase using age passphrase mode (scrypt +
ChaCha20-Poly1305) inside the authenticated envelope.  This keeps payload
encryption constant-memory while still using the standard age format.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO

import pyrage

from app.backup.constants import (
    BACKUP_FORMAT_VERSION,
    CONTAINER_MAGIC,
    CONTAINER_VERSION,
    MAX_CONTAINER_HEADER_BYTES,
    TOOL_NAME,
)
from app.backup.errors import (
    AuthenticationError,
    BackupError,
    CompatibilityError,
    IntegrityError,
)

_LENGTH = struct.Struct(">I")
_CHUNK = 1024 * 1024
_CIPHER = "age-x25519"
_ENVELOPE_KEYS = (
    "format_version",
    "container_version",
    "tool",
    "created_at",
    "application_version",
    "migration_revision",
    "bundle_sha256",
    "manifest_sha256",
)


@dataclass(frozen=True)
class ContainerInfo:
    header: dict[str, Any]
    envelope: dict[str, Any]

    @property
    def bundle_sha256(self) -> str:
        return str(self.envelope.get("bundle_sha256", ""))


def validate_passphrase(passphrase: str, *, creating: bool) -> None:
    if not isinstance(passphrase, str) or not passphrase.strip():
        raise BackupError("A recovery passphrase is required")
    if "\x00" in passphrase:
        raise BackupError("The recovery passphrase must not contain NUL characters")
    if "\n" in passphrase or "\r" in passphrase:
        raise BackupError("The recovery passphrase must be supplied as a single line")
    if creating and len(passphrase) < 12:
        raise BackupError("Use a recovery passphrase of at least 12 characters")


def _sha256_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(_CHUNK)
            if not chunk:
                break
            size += len(chunk)
            digest.update(chunk)
    return digest.hexdigest(), size


def read_container_header(path: str | Path) -> dict[str, Any]:
    """Read and validate the non-secret outer header without any credential."""

    archive = Path(path)
    try:
        with archive.open("rb") as handle:
            magic = handle.read(len(CONTAINER_MAGIC))
            if magic != CONTAINER_MAGIC:
                raise CompatibilityError("Not an OneOne encrypted backup container")
            raw_length = handle.read(_LENGTH.size)
            if len(raw_length) != _LENGTH.size:
                raise CompatibilityError("Backup container header is truncated")
            (length,) = _LENGTH.unpack(raw_length)
            if length == 0 or length > MAX_CONTAINER_HEADER_BYTES:
                raise CompatibilityError("Backup container header length is invalid")
            raw = handle.read(length)
            if len(raw) != length:
                raise CompatibilityError("Backup container header is truncated")
            payload_offset = handle.tell()
            file_size = os.fstat(handle.fileno()).st_size
    except OSError as exc:
        raise BackupError("Backup container could not be read") from exc
    try:
        header = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CompatibilityError("Backup container header is malformed") from exc
    if not isinstance(header, dict):
        raise CompatibilityError("Backup container header is malformed")
    if header.get("container_version") != CONTAINER_VERSION:
        raise CompatibilityError(
            f"Unsupported backup container version {header.get('container_version')!r}; "
            f"this tooling supports {CONTAINER_VERSION}"
        )
    if header.get("cipher") != _CIPHER:
        raise CompatibilityError("Unsupported backup container cipher")
    if header.get("tool") != TOOL_NAME:
        raise CompatibilityError("Backup container was not created by this tooling")
    if header.get("format_version") != BACKUP_FORMAT_VERSION:
        raise CompatibilityError("Backup container uses an unsupported backup format version")
    if not isinstance(header.get("created_at"), str) or not header["created_at"]:
        raise CompatibilityError("Backup container timestamp is missing")
    for key in ("application_version", "migration_revision"):
        if not isinstance(header.get(key), str) or not header[key]:
            raise CompatibilityError(f"Backup container {key} is missing")
    envelope = header.get("envelope")
    if not isinstance(envelope, str) or not envelope:
        raise CompatibilityError("Backup container recovery envelope is missing")
    if file_size <= payload_offset:
        raise IntegrityError("Backup container has no encrypted payload")
    header["payload_offset"] = payload_offset
    header["archive_size"] = file_size
    header["payload_size"] = file_size - payload_offset
    return header


def _validate_envelope(envelope: Any) -> dict[str, Any]:
    if not isinstance(envelope, dict):
        raise IntegrityError("Backup recovery envelope is malformed")
    for key in _ENVELOPE_KEYS:
        if key not in envelope:
            raise IntegrityError(f"Backup recovery envelope is missing {key}")
    if envelope["format_version"] != BACKUP_FORMAT_VERSION:
        raise CompatibilityError("Backup recovery envelope uses an unsupported format version")
    if envelope["container_version"] != CONTAINER_VERSION:
        raise CompatibilityError("Backup recovery envelope uses an unsupported container version")
    if envelope["tool"] != TOOL_NAME:
        raise IntegrityError("Backup recovery envelope tool marker is invalid")
    if not isinstance(envelope.get("identity"), str) or not envelope["identity"]:
        raise IntegrityError("Backup recovery envelope has no identity")
    digest = envelope.get("bundle_sha256")
    if not isinstance(digest, str) or len(digest) != 64:
        raise IntegrityError("Backup recovery envelope bundle digest is invalid")
    return envelope


def _compare_header(header: dict[str, Any], envelope: dict[str, Any]) -> None:
    for key in (
        "container_version",
        "tool",
        "created_at",
        "format_version",
        "application_version",
        "migration_revision",
    ):
        if header.get(key) != envelope.get(key):
            raise IntegrityError("Backup outer header failed authentication")


def encrypt_container(
    bundle_path: str | Path,
    archive_path: str | Path,
    passphrase: str,
    *,
    envelope_meta: dict[str, Any],
    created_at: str | None = None,
) -> ContainerInfo:
    """Encrypt a plaintext bundle into the outer age container."""

    validate_passphrase(passphrase, creating=True)
    source = Path(bundle_path)
    if not source.is_file():
        raise BackupError("Backup bundle does not exist")
    target = Path(archive_path)
    if target.exists():
        raise BackupError("Backup archive destination already exists")
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)

    bundle_digest, _bundle_size = _sha256_file(source)
    identity = pyrage.x25519.Identity.generate()
    recipient = identity.to_public()
    envelope = dict(envelope_meta)
    envelope["bundle_sha256"] = bundle_digest
    envelope.setdefault("format_version", BACKUP_FORMAT_VERSION)
    envelope.setdefault("container_version", CONTAINER_VERSION)
    envelope.setdefault("tool", TOOL_NAME)
    envelope.setdefault("created_at", created_at or envelope.get("created_at"))
    envelope["identity"] = str(identity)
    _validate_envelope(envelope)
    wrapped = pyrage.passphrase.encrypt(
        json.dumps(envelope, sort_keys=True, separators=(",", ":")).encode("utf-8"),
        passphrase,
    )
    header = {
        "container_version": CONTAINER_VERSION,
        "cipher": _CIPHER,
        "tool": TOOL_NAME,
        "format_version": envelope["format_version"],
        "created_at": envelope["created_at"],
        "application_version": envelope.get("application_version"),
        "migration_revision": envelope.get("migration_revision"),
        "envelope": base64.b64encode(wrapped).decode("ascii"),
    }
    header_bytes = json.dumps(header, sort_keys=True, separators=(",", ":")).encode("utf-8")
    if len(header_bytes) > MAX_CONTAINER_HEADER_BYTES:
        raise BackupError("Backup container header exceeds the supported size")

    try:
        with target.open("xb") as handle:
            handle.write(CONTAINER_MAGIC)
            handle.write(_LENGTH.pack(len(header_bytes)))
            handle.write(header_bytes)
            handle.flush()
            with source.open("rb") as reader:
                pyrage.encrypt_io(reader, handle, [recipient])  # type: ignore[arg-type]
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(target, 0o600)
    except (OSError, pyrage.EncryptError) as exc:
        target.unlink(missing_ok=True)
        raise BackupError("Could not encrypt the backup archive") from exc
    return ContainerInfo(header=header, envelope=envelope)


def decrypt_container(
    archive_path: str | Path,
    passphrase: str,
    destination_bundle: str | Path,
) -> ContainerInfo:
    """Authenticate and stream a container's payload into a plaintext bundle."""

    validate_passphrase(passphrase, creating=False)
    archive = Path(archive_path)
    header = read_container_header(archive)
    try:
        wrapped = base64.b64decode(header["envelope"], validate=True)
    except (ValueError, TypeError) as exc:
        raise IntegrityError("Backup recovery envelope is malformed") from exc
    try:
        envelope_bytes = pyrage.passphrase.decrypt(wrapped, passphrase)
    except pyrage.DecryptError as exc:
        raise AuthenticationError(
            "The recovery passphrase did not authenticate this backup"
        ) from exc
    try:
        envelope = json.loads(envelope_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise IntegrityError("Backup recovery envelope is malformed") from exc
    envelope = _validate_envelope(envelope)
    _compare_header(header, envelope)

    target = Path(destination_bundle)
    if target.exists():
        raise BackupError("Decrypted bundle destination already exists")
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        identity = pyrage.x25519.Identity.from_str(envelope["identity"])
    except (pyrage.IdentityError, ValueError) as exc:
        raise IntegrityError("Backup recovery identity is invalid") from exc

    hasher = hashlib.sha256()
    try:
        with archive.open("rb") as reader:
            reader.seek(int(header["payload_offset"]))
            with target.open("xb") as writer:
                hasher_writer = _HashingWriter(writer, hasher)
                try:
                    pyrage.decrypt_io(reader, hasher_writer, [identity])  # type: ignore[arg-type]
                except (pyrage.DecryptError, OSError) as exc:
                    if isinstance(exc, OSError) and exc.errno is not None:
                        raise BackupError("Could not write the decrypted backup bundle") from exc
                    raise IntegrityError(
                        "The encrypted backup payload failed authentication or was truncated"
                    ) from exc
                writer.flush()
                os.fsync(writer.fileno())
        os.chmod(target, 0o600)
    except (IntegrityError, BackupError):
        target.unlink(missing_ok=True)
        raise
    except OSError as exc:
        target.unlink(missing_ok=True)
        raise BackupError("Could not decrypt the backup archive") from exc

    if hasher.hexdigest() != envelope["bundle_sha256"]:
        target.unlink(missing_ok=True)
        raise IntegrityError("The decrypted backup payload failed its integrity check")
    return ContainerInfo(header=header, envelope=envelope)


class _HashingWriter:
    """Minimal file-like wrapper that hashes bytes as the age reader writes them."""

    def __init__(self, handle: BinaryIO, hasher: Any) -> None:
        self._handle = handle
        self._hasher = hasher

    def write(self, data: bytes) -> int:
        self._hasher.update(data)
        return self._handle.write(data)

    def flush(self) -> None:
        self._handle.flush()
