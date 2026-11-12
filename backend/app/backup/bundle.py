"""The inner plaintext bundle: manifest first, then artifact bytes.

The bundle is never written to disk unencrypted outside a private staging
directory.  Reading is offset-driven: the manifest's artifact sizes locate each
artifact, and every read is bounded by the declared size and checked against
the declared SHA-256 before the bytes are exposed.
"""

from __future__ import annotations

import hashlib
import json
import os
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO

from app.backup.constants import BUNDLE_MAGIC, MAX_MANIFEST_BYTES
from app.backup.errors import BundleError, IntegrityError, ManifestError
from app.backup.manifest import validate_manifest

_CHUNK = 1024 * 1024
_LENGTH = struct.Struct(">I")


@dataclass(frozen=True)
class BundleArtifact:
    """One staged file to include in the bundle."""

    name: str
    kind: str
    source_path: Path
    path: str
    mode: str | None = None
    file_count: int | None = None
    uncompressed_size: int | None = None


@dataclass(frozen=True)
class BundleResult:
    manifest: dict[str, Any]
    sha256: str
    size: int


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


def _write_all(handle: BinaryIO, data: bytes, hasher: Any) -> None:
    handle.write(data)
    hasher.update(data)


def create_bundle(
    destination: str | Path,
    manifest: dict[str, Any],
    artifacts: list[BundleArtifact],
) -> BundleResult:
    """Write ``manifest`` plus staged artifacts to a new bundle file."""

    target = Path(destination)
    if target.exists():
        raise BundleError("Backup bundle destination already exists")
    if not target.parent.is_dir():
        raise BundleError("Backup bundle destination directory does not exist")
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)

    records: list[dict[str, Any]] = []
    total = 0
    for artifact in artifacts:
        source = Path(artifact.source_path)
        if not source.is_file():
            raise BundleError(f"Artifact {artifact.name!r} has no staged source file")
        digest, size = _sha256_file(source)
        record: dict[str, Any] = {
            "name": artifact.name,
            "kind": artifact.kind,
            "path": artifact.path,
            "size": size,
            "sha256": digest,
        }
        if artifact.mode is not None:
            record["mode"] = artifact.mode
        if artifact.file_count is not None:
            record["file_count"] = artifact.file_count
        if artifact.uncompressed_size is not None:
            record["uncompressed_size"] = artifact.uncompressed_size
        records.append(record)
        total += size

    final_manifest = dict(manifest)
    final_manifest["artifacts"] = records
    try:
        validate_manifest(final_manifest)
    except ManifestError as exc:
        raise BundleError(str(exc)) from exc

    manifest_bytes = json.dumps(
        final_manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    if len(manifest_bytes) > MAX_MANIFEST_BYTES:
        raise BundleError("Backup manifest exceeds the supported size")

    hasher = hashlib.sha256()
    try:
        with target.open("xb") as handle:
            _write_all(handle, BUNDLE_MAGIC, hasher)
            _write_all(handle, _LENGTH.pack(len(manifest_bytes)), hasher)
            _write_all(handle, manifest_bytes, hasher)
            for artifact in artifacts:
                with Path(artifact.source_path).open("rb") as source:
                    while True:
                        chunk = source.read(_CHUNK)
                        if not chunk:
                            break
                        _write_all(handle, chunk, hasher)
            handle.flush()
            os.fsync(handle.fileno())
    except OSError as exc:
        target.unlink(missing_ok=True)
        raise BundleError("Could not write the backup bundle") from exc

    os.chmod(target, 0o600)
    return BundleResult(
        manifest=final_manifest,
        sha256=hasher.hexdigest(),
        size=target.stat().st_size,
    )


class BundleReader:
    """Offset-based, integrity-checked reader for a plaintext bundle."""

    def __init__(self, source: str | Path) -> None:
        self.path = Path(source)
        self._handle: BinaryIO | None = None
        self.manifest: dict[str, Any] = {}
        self.artifacts: list[dict[str, Any]] = []
        self._offsets: dict[str, int] = {}
        self._end = 0
        self._open()

    def _open(self) -> None:
        try:
            handle = self.path.open("rb")
        except OSError as exc:
            raise BundleError("Backup bundle could not be opened") from exc
        self._handle = handle
        start = handle.read(len(BUNDLE_MAGIC))
        if start != BUNDLE_MAGIC:
            handle.close()
            self._handle = None
            raise BundleError("Not an OneOne backup bundle")
        raw_length = handle.read(_LENGTH.size)
        if len(raw_length) != _LENGTH.size:
            handle.close()
            self._handle = None
            raise BundleError("Backup bundle manifest length is missing")
        (length,) = _LENGTH.unpack(raw_length)
        if length == 0 or length > MAX_MANIFEST_BYTES:
            handle.close()
            self._handle = None
            raise BundleError("Backup bundle manifest length is invalid")
        manifest_bytes = handle.read(length)
        if len(manifest_bytes) != length:
            handle.close()
            self._handle = None
            raise BundleError("Backup bundle manifest is truncated")
        try:
            manifest = json.loads(manifest_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            handle.close()
            self._handle = None
            raise BundleError("Backup bundle manifest is malformed") from exc
        try:
            validate_manifest(manifest)
        except ManifestError as exc:
            handle.close()
            self._handle = None
            raise BundleError(str(exc)) from exc
        self.manifest = manifest
        self.artifacts = list(manifest["artifacts"])
        offset = handle.tell()
        for record in self.artifacts:
            self._offsets[record["name"]] = offset
            offset += int(record["size"])
        self._end = offset
        actual = os.fstat(handle.fileno()).st_size
        if actual < self._end:
            handle.close()
            self._handle = None
            raise IntegrityError("Backup bundle is truncated")
        if actual > self._end:
            handle.close()
            self._handle = None
            raise IntegrityError("Backup bundle contains trailing bytes")

    def __enter__(self) -> BundleReader:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def close(self) -> None:
        if self._handle is not None:
            self._handle.close()
            self._handle = None

    def artifact(self, name: str) -> dict[str, Any]:
        for record in self.artifacts:
            if record["name"] == name:
                return record
        raise BundleError(f"Backup bundle has no artifact named {name!r}")

    def iter_artifact(self, name: str):  # type: ignore[no-untyped-def]
        """Yield chunks for one artifact and verify its digest at the end."""

        record = self.artifact(name)
        assert self._handle is not None
        self._handle.seek(self._offsets[name])
        digest = hashlib.sha256()
        remaining = int(record["size"])
        while remaining > 0:
            chunk = self._handle.read(min(_CHUNK, remaining))
            if not chunk:
                raise IntegrityError(f"Artifact {name!r} is truncated")
            remaining -= len(chunk)
            digest.update(chunk)
            yield chunk
        if digest.hexdigest() != record["sha256"]:
            raise IntegrityError(f"Artifact {name!r} failed its integrity check")

    def extract_artifact(self, name: str, destination: str | Path) -> dict[str, Any]:
        record = self.artifact(name)
        target = Path(destination)
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporary = target.with_name(f".{target.name}.oneone-part")
        try:
            with temporary.open("xb") as handle:
                for chunk in self.iter_artifact(name):
                    handle.write(chunk)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(temporary, 0o600)
            os.replace(temporary, target)
        except IntegrityError:
            temporary.unlink(missing_ok=True)
            raise
        except OSError as exc:
            temporary.unlink(missing_ok=True)
            raise BundleError(f"Could not extract artifact {name!r}") from exc
        return record

    def verify_all(self) -> dict[str, Any]:
        total = 0
        for record in self.artifacts:
            count = 0
            for chunk in self.iter_artifact(record["name"]):
                count += len(chunk)
            if count != int(record["size"]):
                raise IntegrityError(f"Artifact {record['name']!r} size mismatch")
            total += count
        if self._handle is not None:
            actual = os.fstat(self._handle.fileno()).st_size
            if actual != self._end:
                raise IntegrityError("Backup bundle size changed during verification")
        return {"artifact_count": len(self.artifacts), "total_bytes": total}
