"""Filesystem artifact capture and safe extraction for installation backups.

Artifacts are deliberately not extracted with ``tarfile.extractall``. Every
member is validated and written through a resolved target path so a malformed
or hand-edited archive cannot escape the staging directory. The application
storage backend only writes regular files, so links, devices and FIFOs are
rejected instead of being preserved.
"""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
import stat
import tarfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import BinaryIO

from app.backup.errors import ArtifactError

logger = logging.getLogger("oneone.backup")

_ARCHIVE_FORMAT = tarfile.PAX_FORMAT
_COPY_CHUNK = 1024 * 1024
_MAX_MEMBER_NAME = 1024
_MAX_FILE_COUNT = 1_000_000
_FREE_SPACE_HEADROOM = 16 * 1024 * 1024


@dataclass(frozen=True)
class TreeInfo:
    file_count: int
    total_bytes: int


@dataclass(frozen=True)
class FileDigest:
    path: str
    size: int
    sha256: str


@dataclass(frozen=True)
class StorageInventory:
    file_count: int
    total_bytes: int
    sample: tuple[FileDigest, ...]


def _validate_member_name(name: str) -> str:
    if not name or "\x00" in name or "\\" in name:
        raise ArtifactError("Storage archive contains an invalid member name")
    if any(ord(char) < 0x20 for char in name):
        raise ArtifactError("Storage archive member names must not contain control characters")
    pure = PurePosixPath(name)
    if pure.is_absolute() or any(part in {"", ".", ".."} for part in pure.parts):
        raise ArtifactError("Storage archive member path is unsafe")
    if len(name) > _MAX_MEMBER_NAME:
        raise ArtifactError("Storage archive member path is too long")
    if pure.parts[0].endswith(":"):
        raise ArtifactError("Storage archive member path is unsafe")
    return pure.as_posix()


def _validate_source_name(name: str) -> str:
    if any(ord(char) < 0x20 for char in name):
        raise ArtifactError(
            "Storage contains a filename with control characters; rename it before backup"
        )
    if len(name) > _MAX_MEMBER_NAME:
        raise ArtifactError("Storage contains an excessively long path")
    return name


def _iter_source_files(root: Path) -> Iterator[tuple[Path, str]]:
    root = root.resolve()
    if not root.exists():
        raise ArtifactError(
            "Configured storage path does not exist; mount or create the application "
            "storage directory before capture"
        )
    if not root.is_dir():
        raise ArtifactError("Configured storage path is not a directory")
    # Walk without following links: pathlib.rglob would descend into a symlink
    # loop before the link could be rejected.
    count = 0
    for current, dirs, files in os.walk(root, followlinks=False):
        dirs.sort()
        current_path = Path(current)
        for name in dirs:
            if (current_path / name).is_symlink():
                raise ArtifactError(
                    "Storage contains a symbolic link; refusing to back it up"
                )
        for name in sorted(files):
            path = current_path / name
            relative = path.relative_to(root).as_posix()
            _validate_source_name(relative)
            if path.is_symlink():
                raise ArtifactError(
                    "Storage contains a symbolic link; refusing to back it up"
                )
            if not path.is_file():
                raise ArtifactError(
                    "Storage contains a non-regular file; refusing to back it up"
                )
            count += 1
            if count > _MAX_FILE_COUNT:
                raise ArtifactError("Storage contains too many files for a backup artifact")
            yield path, relative


def create_tree_archive(source_dir: str | Path, destination: str | Path) -> TreeInfo:
    """Create a gzip tar of a storage tree, preserving spaces and Unicode names."""

    source = Path(source_dir).expanduser().resolve()
    target = Path(destination)
    target.parent.mkdir(parents=True, exist_ok=True)
    files = list(_iter_source_files(source))
    if len(files) > _MAX_FILE_COUNT:
        raise ArtifactError("Storage contains too many files for a backup artifact")

    total = 0
    try:
        with tarfile.open(target, mode="w:gz", format=_ARCHIVE_FORMAT) as archive:
            for path, relative in files:
                size = path.stat().st_size
                total += size
                info = archive.gettarinfo(str(path), arcname=relative)
                info.name = relative
                info.uid = 0
                info.gid = 0
                info.uname = ""
                info.gname = ""
                info.mode = 0o600
                with path.open("rb") as handle:
                    archive.addfile(info, handle)
    except OSError as exc:
        target.unlink(missing_ok=True)
        raise ArtifactError("Could not create the storage archive") from exc
    os.chmod(target, 0o600)
    return TreeInfo(file_count=len(files), total_bytes=total)


def _resolved_member(destination: Path, name: str) -> Path:
    safe_name = _validate_member_name(name)
    candidate = (destination / safe_name).resolve()
    if candidate != destination and destination not in candidate.parents:
        raise ArtifactError("Storage archive member path escaped the destination")
    return candidate


def _copy_stream(source: BinaryIO, destination: Path, *, max_bytes: int, written: int) -> int:
    temporary = destination.with_name(f".{destination.name}.oneone-part")
    size = 0
    try:
        destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with temporary.open("xb") as handle:
            while True:
                chunk = source.read(_COPY_CHUNK)
                if not chunk:
                    break
                size += len(chunk)
                written += len(chunk)
                if size > max_bytes:
                    raise ArtifactError("Storage archive exceeded its declared size")
                handle.write(chunk)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, destination)
    except ArtifactError:
        temporary.unlink(missing_ok=True)
        raise
    except OSError as exc:
        temporary.unlink(missing_ok=True)
        raise ArtifactError("Could not restore a storage file") from exc
    return written


def extract_tree_archive(
    archive_path: str | Path,
    destination: str | Path,
    *,
    expected_file_count: int | None = None,
    expected_bytes: int | None = None,
    max_bytes: int | None = None,
) -> TreeInfo:
    """Extract a validated tree archive into an empty destination directory."""

    archive_file = Path(archive_path)
    root = Path(destination)
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    root = root.resolve()
    if any(root.iterdir()):
        raise ArtifactError("Storage restore destination is not empty")

    limit = max_bytes if max_bytes is not None else 1 << 60
    if expected_bytes is not None:
        limit = min(limit, expected_bytes)
    file_count = 0
    total = 0
    try:
        with tarfile.open(archive_file, mode="r:gz") as archive:
            for member in archive:
                name = _validate_member_name(member.name)
                target = _resolved_member(root, name)
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True, mode=0o700)
                    os.chmod(target, 0o700)
                    continue
                if not member.isfile():
                    raise ArtifactError(
                        "Storage archive contains links or special files; refusing to restore"
                    )
                file_count += 1
                if file_count > _MAX_FILE_COUNT:
                    raise ArtifactError("Storage archive contains too many files")
                source = archive.extractfile(member)
                if source is None:
                    raise ArtifactError("Storage archive member has no data")
                total = _copy_stream(source, target, max_bytes=limit, written=total)
                os.chmod(target, 0o600)
                if expected_bytes is not None and total > expected_bytes:
                    raise ArtifactError("Storage archive exceeded its declared size")
    except ArtifactError:
        raise
    except (OSError, tarfile.TarError) as exc:
        raise ArtifactError("Could not extract the storage archive") from exc

    if expected_file_count is not None and file_count != expected_file_count:
        raise ArtifactError("Storage archive file count does not match the manifest")
    if expected_bytes is not None and total != expected_bytes:
        raise ArtifactError("Storage archive byte count does not match the manifest")
    return TreeInfo(file_count=file_count, total_bytes=total)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(_COPY_CHUNK)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def storage_inventory(source_dir: str | Path, *, sample_limit: int = 20) -> StorageInventory:
    """Return counts and a bounded digest sample for post-restore verification."""

    source = Path(source_dir).expanduser().resolve()
    files = list(_iter_source_files(source))
    total = sum(path.stat().st_size for path, _ in files)
    sample_files = sorted(files, key=lambda item: item[1])[: max(0, sample_limit)]
    sample = tuple(
        FileDigest(path=relative, size=path.stat().st_size, sha256=_sha256_file(path))
        for path, relative in sample_files
    )
    return StorageInventory(file_count=len(files), total_bytes=total, sample=sample)


def storage_inventory_from_archive(
    archive_path: str | Path, *, sample_limit: int = 20
) -> StorageInventory:
    """Inventory the captured tar itself, so evidence matches the archived bytes."""

    archive_file = Path(archive_path)
    members: list[tuple[str, int]] = []
    digests: dict[str, str] = {}
    try:
        with tarfile.open(archive_file, mode="r:gz") as archive:
            for member in archive:
                name = _validate_member_name(member.name)
                if member.isdir():
                    continue
                if not member.isfile():
                    raise ArtifactError("Captured storage archive contains links or special files")
                members.append((name, int(member.size)))
            total = sum(size for _name, size in members)
            for name, _size in sorted(members)[: max(0, sample_limit)]:
                extracted = archive.extractfile(name)
                if extracted is None:
                    raise ArtifactError("Captured storage archive member has no data")
                digest = hashlib.sha256()
                while True:
                    chunk = extracted.read(_COPY_CHUNK)
                    if not chunk:
                        break
                    digest.update(chunk)
                digests[name] = digest.hexdigest()
    except ArtifactError:
        raise
    except (OSError, tarfile.TarError) as exc:
        raise ArtifactError("Could not inventory the captured storage archive") from exc
    sample = tuple(
        FileDigest(path=name, size=size, sha256=digests.get(name, ""))
        for name, size in sorted(members)[: max(0, sample_limit)]
    )
    return StorageInventory(file_count=len(members), total_bytes=total, sample=sample)


def ensure_free_space(path: str | Path, required_bytes: int) -> None:
    """Fail before extraction when the target filesystem is too small."""

    target = Path(path).expanduser()
    probe = target
    while not probe.exists():
        if probe.parent == probe:
            break
        probe = probe.parent
    try:
        usage = shutil.disk_usage(probe)
    except OSError as exc:
        raise ArtifactError("Could not determine free space for the restore target") from exc
    needed = max(0, required_bytes) + _FREE_SPACE_HEADROOM
    if usage.free < needed:
        raise ArtifactError(
            f"Insufficient disk space for restore: need about {needed} bytes, "
            f"only {usage.free} bytes are free"
        )


def remove_tree(path: str | Path) -> bool:
    """Remove a staging tree; report whether it is really gone.

    Staging can contain the decrypted database dump and application key, so a
    silently ignored cleanup failure is not acceptable.
    """

    target = Path(path)
    if target.is_symlink():
        target.unlink(missing_ok=True)
        return not target.exists()
    if target.is_dir():
        shutil.rmtree(target, ignore_errors=True)
        if target.exists():
            logger.error("Backup staging path could not be fully removed: %s", target)
            return False
    return True


def ensure_private_directory(path: str | Path) -> Path:
    directory = Path(path).expanduser().resolve()
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not directory.is_dir():
        raise ArtifactError("Backup destination is not a directory")
    try:
        os.chmod(directory, 0o700)
    except OSError:
        pass
    return directory


def write_private_file(destination: str | Path, data: bytes) -> Path:
    target = Path(destination)
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = target.with_name(f".{target.name}.oneone-part")
    try:
        with temporary.open("xb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, target)
    except OSError as exc:
        temporary.unlink(missing_ok=True)
        raise ArtifactError("Could not write a private restore file") from exc
    return target


def mode_is_private(path: str | Path) -> bool:
    """Best-effort check used for passphrase-file diagnostics on POSIX."""

    if os.name == "nt":  # Windows has no POSIX mode bits
        return True
    try:
        mode = stat.S_IMODE(Path(path).stat().st_mode)
    except OSError:
        return False
    return mode & 0o077 == 0
