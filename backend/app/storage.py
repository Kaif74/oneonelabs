"""Private storage for uploaded knowledge source material.

The API persists bytes before acknowledging a submission; workers read them by
an opaque server-generated key. Keys are always scoped to a workspace and are
never accepted from a queue message or request. This local slice uses a private
filesystem directory behind an interface so an object store can replace it later.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Protocol
from uuid import uuid4

from app.core.config import get_settings


class StorageError(RuntimeError):
    """Source material could not be stored or read safely."""


class SourceMissingError(StorageError):
    """The requested source material no longer exists."""


class KnowledgeStorage(Protocol):
    def save(self, workspace_id: str, data: bytes, *, suffix: str = "") -> str: ...

    def read(self, workspace_id: str, key: str) -> bytes: ...

    def delete(self, workspace_id: str, key: str) -> None: ...

    def exists(self, workspace_id: str, key: str) -> bool: ...


def _safe_suffix(suffix: str) -> str:
    value = suffix.lower()
    if not value:
        return ""
    if not value.startswith(".") or not value[1:].isalnum() or len(value) > 16:
        raise StorageError("Invalid source file suffix")
    return value


def _safe_workspace(workspace_id: str) -> str:
    if (
        not workspace_id
        or workspace_id in {".", ".."}
        or "/" in workspace_id
        or "\\" in workspace_id
        or "\x00" in workspace_id
    ):
        raise StorageError("Invalid workspace storage scope")
    return workspace_id


class FilesystemKnowledgeStorage:
    """Store sources under a private root with one directory per workspace."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).expanduser().resolve()

    def _workspace_dir(self, workspace_id: str) -> Path:
        workspace = _safe_workspace(workspace_id)
        directory = (self.root / workspace).resolve()
        if directory != self.root / workspace or self.root not in directory.parents:
            raise StorageError("Storage path escaped the configured root")
        return directory

    def _path(self, workspace_id: str, key: str) -> Path:
        workspace = _safe_workspace(workspace_id)
        if not key or "\x00" in key:
            raise StorageError("Invalid storage key")
        candidate = Path(key)
        if candidate.is_absolute() or ".." in candidate.parts:
            raise StorageError("Invalid storage key")
        if not key.startswith(f"{workspace}/"):
            raise StorageError("Storage key is outside the workspace")
        path = (self.root / candidate).resolve()
        directory = self._workspace_dir(workspace_id)
        if directory not in path.parents:
            raise StorageError("Storage path escaped the workspace")
        return path

    def save(self, workspace_id: str, data: bytes, *, suffix: str = "") -> str:
        directory = self._workspace_dir(workspace_id)
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        safe_suffix = _safe_suffix(suffix)
        key = f"{workspace_id}/{uuid4().hex}{safe_suffix}"
        destination = self._path(workspace_id, key)
        temporary = destination.with_name(f".{destination.name}.tmp")
        try:
            with temporary.open("xb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(temporary, 0o600)
            os.replace(temporary, destination)
        except OSError as exc:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
            raise StorageError("Could not persist source material") from exc
        return key

    def read(self, workspace_id: str, key: str) -> bytes:
        path = self._path(workspace_id, key)
        try:
            return path.read_bytes()
        except FileNotFoundError as exc:
            raise SourceMissingError("Source material is no longer available") from exc
        except OSError as exc:
            raise StorageError("Could not read source material") from exc

    def delete(self, workspace_id: str, key: str) -> None:
        path = self._path(workspace_id, key)
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            raise StorageError("Could not remove source material") from exc

    def exists(self, workspace_id: str, key: str) -> bool:
        return self._path(workspace_id, key).is_file()


_storage: FilesystemKnowledgeStorage | None = None
_storage_root: str | None = None


def get_storage() -> FilesystemKnowledgeStorage:
    global _storage, _storage_root
    root = get_settings().knowledge_storage_dir
    if _storage is None or _storage_root != root:
        _storage = FilesystemKnowledgeStorage(root)
        _storage_root = root
    return _storage


def clear_storage_cache() -> None:
    """Drop the cached backend; used by tests that change the storage root."""

    global _storage, _storage_root
    _storage = None
    _storage_root = None
