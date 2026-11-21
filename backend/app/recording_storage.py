"""Private storage for captured call recordings.

Storage keys are generated on the server and are always scoped to a workspace.
Browser contracts never contain a key, bucket name, carrier credential, or
provider media URL. Two backends implement the same narrow interface:

* ``filesystem`` stores media below a private directory. By default that
  directory lives inside the knowledge storage tree so the existing backup
  archive already captures recordings.
* ``s3`` stores media in a private bucket using the standard AWS credential
  chain (instance role, task role, or local development credentials). No bucket
  key is accepted from configuration or a request.

Range reads exist for browser playback. Callers must authorize the workspace
before asking this module for bytes.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from uuid import uuid4

from app.core.config import get_settings

_SAFE_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_KEY = re.compile(r"^workspaces/([A-Za-z0-9_-]{1,64})/recordings/[A-Za-z0-9_.-]{1,160}$")


class RecordingStorageError(RuntimeError):
    """Captured media could not be stored or read safely."""


class RecordingMissingError(RecordingStorageError):
    """The requested captured media no longer exists."""


@dataclass(frozen=True)
class StoredRecording:
    key: str
    size: int
    sha256: str
    backend: str


class RecordingStorage(Protocol):
    backend: str

    def save(
        self, workspace_id: str, recording_id: str, data: bytes, *, suffix: str = ".mp3"
    ) -> StoredRecording: ...

    def key_for(self, workspace_id: str, recording_id: str, *, suffix: str = ".mp3") -> str: ...

    def read(self, workspace_id: str, key: str) -> bytes: ...

    def iter_range(self, workspace_id: str, key: str, start: int, end: int) -> Iterator[bytes]: ...

    def size(self, workspace_id: str, key: str) -> int: ...

    def delete(self, workspace_id: str, key: str) -> bool: ...

    def exists(self, workspace_id: str, key: str) -> bool: ...

    def health(self) -> dict: ...


def _validate_id(value: str, label: str) -> str:
    candidate = (value or "").strip()
    if not _SAFE_ID.fullmatch(candidate):
        raise RecordingStorageError(f"Invalid {label}")
    return candidate


def recording_key(workspace_id: str, recording_id: str, *, suffix: str = ".mp3") -> str:
    workspace = _validate_id(workspace_id, "workspace id")
    recording = _validate_id(recording_id, "recording id")
    extension = suffix if suffix.startswith(".") else f".{suffix}"
    if not re.fullmatch(r"\.[a-z0-9]{1,8}", extension):
        raise RecordingStorageError("Invalid media suffix")
    return f"workspaces/{workspace}/recordings/{recording}{extension}"


def key_belongs_to_workspace(key: str, workspace_id: str) -> bool:
    match = _KEY.fullmatch((key or "").strip())
    return bool(match and match.group(1) == workspace_id)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class FilesystemRecordingStorage:
    backend = "filesystem"

    def __init__(self, root: Path) -> None:
        self.root = Path(root).expanduser().resolve()

    def _workspace_dir(self, workspace_id: str) -> Path:
        workspace = _validate_id(workspace_id, "workspace id")
        return self.root / "workspaces" / workspace / "recordings"

    def _path(self, workspace_id: str, key: str) -> Path:
        if not key_belongs_to_workspace(key, workspace_id):
            raise RecordingStorageError("Storage key is not scoped to this workspace")
        path = (self.root / key).resolve()
        if self._workspace_dir(workspace_id) not in path.parents:
            raise RecordingStorageError("Storage key escapes the private root")
        return path

    def key_for(self, workspace_id: str, recording_id: str, *, suffix: str = ".mp3") -> str:
        return recording_key(workspace_id, recording_id, suffix=suffix)

    def save(
        self, workspace_id: str, recording_id: str, data: bytes, *, suffix: str = ".mp3"
    ) -> StoredRecording:
        if not isinstance(data, (bytes, bytearray)) or not data:
            raise RecordingStorageError("Recording media is empty")
        key = recording_key(workspace_id, recording_id, suffix=suffix)
        target = self._path(workspace_id, key)
        temporary = target.with_name(f".{target.name}.{uuid4().hex}.tmp")
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            os.chmod(target.parent, 0o700)
            with temporary.open("wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(temporary, 0o600)
            os.replace(temporary, target)
        except OSError as exc:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass  # Durable deletion also removes this recording's partial files.
            raise RecordingStorageError("Recording media could not be written") from exc
        return StoredRecording(key=key, size=len(data), sha256=_sha256(data), backend=self.backend)

    def read(self, workspace_id: str, key: str) -> bytes:
        path = self._path(workspace_id, key)
        try:
            return path.read_bytes()
        except FileNotFoundError as exc:
            raise RecordingMissingError("Recording media is missing") from exc
        except OSError as exc:
            raise RecordingStorageError("Recording media could not be read") from exc

    def iter_range(self, workspace_id: str, key: str, start: int, end: int) -> Iterator[bytes]:
        path = self._path(workspace_id, key)
        if start < 0 or end < start:
            raise RecordingStorageError("Invalid byte range")
        try:
            with path.open("rb") as handle:
                handle.seek(start)
                remaining = end - start + 1
                while remaining > 0:
                    chunk = handle.read(min(64 * 1024, remaining))
                    if not chunk:
                        break
                    remaining -= len(chunk)
                    yield chunk
        except FileNotFoundError as exc:
            raise RecordingMissingError("Recording media is missing") from exc
        except OSError as exc:
            raise RecordingStorageError("Recording media could not be read") from exc

    def size(self, workspace_id: str, key: str) -> int:
        path = self._path(workspace_id, key)
        try:
            return path.stat().st_size
        except FileNotFoundError as exc:
            raise RecordingMissingError("Recording media is missing") from exc
        except OSError as exc:
            raise RecordingStorageError("Recording media could not be read") from exc

    def delete(self, workspace_id: str, key: str) -> bool:
        path = self._path(workspace_id, key)
        removed = False
        try:
            try:
                path.unlink()
                removed = True
            except FileNotFoundError:
                pass
            # A crash before os.replace leaves no final object or DB key. Its
            # partial file still belongs to this deterministic recording target.
            partial_name = re.compile(r"\." + re.escape(path.name) + r"\.[a-f0-9]{32}\.tmp")
            try:
                candidates = list(path.parent.iterdir())
            except FileNotFoundError:
                return removed
            for candidate in candidates:
                if partial_name.fullmatch(candidate.name):
                    candidate.unlink(missing_ok=True)
                    removed = True
            return removed
        except OSError as exc:
            raise RecordingStorageError("Recording media could not be deleted") from exc

    def exists(self, workspace_id: str, key: str) -> bool:
        return self._path(workspace_id, key).is_file()

    def health(self) -> dict:
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            probe = self.root / f".health-{uuid4().hex}"
            probe.write_bytes(b"ok")
            probe.unlink(missing_ok=True)
            free = shutil.disk_usage(self.root).free
            return {
                "backend": self.backend,
                "ok": True,
                "root": str(self.root),
                "free_bytes": int(free),
            }
        except OSError as exc:
            return {
                "backend": self.backend,
                "ok": False,
                "root": str(self.root),
                "error": type(exc).__name__,
            }


class S3RecordingStorage:
    backend = "s3"

    def __init__(
        self,
        bucket: str,
        *,
        prefix: str = "",
        region: str = "",
        endpoint_url: str = "",
        force_path_style: bool = False,
        client=None,
    ) -> None:
        if not bucket.strip():
            raise RecordingStorageError("An S3 recording bucket is required")
        self.bucket = bucket.strip()
        self.prefix = (prefix or "").strip().strip("/")
        self._client = client
        self._region = region.strip()
        self._endpoint_url = endpoint_url.strip()
        self._force_path_style = force_path_style

    @property
    def client(self):
        if self._client is None:
            import boto3
            from botocore.config import Config

            addressing = "path" if self._force_path_style else "auto"
            self._client = boto3.session.Session().client(
                "s3",
                region_name=self._region or None,
                endpoint_url=self._endpoint_url or None,
                config=Config(
                    signature_version="s3v4",
                    s3={"addressing_style": addressing},
                    connect_timeout=10,
                    read_timeout=60,
                    retries={"max_attempts": 2, "mode": "standard"},
                ),
            )
        return self._client

    def key_for(self, workspace_id: str, recording_id: str, *, suffix: str = ".mp3") -> str:
        key = recording_key(workspace_id, recording_id, suffix=suffix)
        return f"{self.prefix}/{key}" if self.prefix else key

    def _validate_key(self, workspace_id: str, key: str) -> str:
        relative = key
        if self.prefix:
            expected = f"{self.prefix}/"
            if not key.startswith(expected):
                raise RecordingStorageError("Storage key is outside the recording prefix")
            relative = key[len(expected) :]
        if not key_belongs_to_workspace(relative, workspace_id):
            raise RecordingStorageError("Storage key is not scoped to this workspace")
        return key

    def save(
        self, workspace_id: str, recording_id: str, data: bytes, *, suffix: str = ".mp3"
    ) -> StoredRecording:
        if not isinstance(data, (bytes, bytearray)) or not data:
            raise RecordingStorageError("Recording media is empty")
        if not self.health().get("ok"):
            raise RecordingStorageError("Private bucket access could not be verified")
        key = self.key_for(workspace_id, recording_id, suffix=suffix)
        try:
            self.client.put_object(
                Bucket=self.bucket,
                Key=key,
                Body=bytes(data),
                ContentType="audio/mpeg" if suffix == ".mp3" else "application/octet-stream",
                ServerSideEncryption="AES256",
            )
        except Exception as exc:  # noqa: BLE001 - normalize provider errors
            raise RecordingStorageError("Recording media could not be written") from exc
        return StoredRecording(key=key, size=len(data), sha256=_sha256(data), backend=self.backend)

    def read(self, workspace_id: str, key: str) -> bytes:
        key = self._validate_key(workspace_id, key)
        try:
            response = self.client.get_object(Bucket=self.bucket, Key=key)
            return response["Body"].read()
        except Exception as exc:  # noqa: BLE001
            code = str(getattr(exc, "response", {}).get("Error", {}).get("Code", ""))
            if code in {"NoSuchKey", "404", "NotFound"}:
                raise RecordingMissingError("Recording media is missing") from exc
            raise RecordingStorageError("Recording media could not be read") from exc

    def iter_range(self, workspace_id: str, key: str, start: int, end: int) -> Iterator[bytes]:
        key = self._validate_key(workspace_id, key)
        if start < 0 or end < start:
            raise RecordingStorageError("Invalid byte range")
        try:
            response = self.client.get_object(
                Bucket=self.bucket, Key=key, Range=f"bytes={start}-{end}"
            )
            body = response["Body"]
            try:
                remaining = end - start + 1
                while remaining > 0:
                    chunk = body.read(min(64 * 1024, remaining))
                    if not chunk:
                        break
                    remaining -= len(chunk)
                    yield chunk
            finally:
                body.close()
        except RecordingStorageError:
            raise
        except Exception as exc:  # noqa: BLE001
            code = str(getattr(exc, "response", {}).get("Error", {}).get("Code", ""))
            if code in {"NoSuchKey", "404", "NotFound"}:
                raise RecordingMissingError("Recording media is missing") from exc
            raise RecordingStorageError("Recording media could not be read") from exc

    def size(self, workspace_id: str, key: str) -> int:
        key = self._validate_key(workspace_id, key)
        try:
            response = self.client.head_object(Bucket=self.bucket, Key=key)
            return int(response.get("ContentLength", 0))
        except Exception as exc:  # noqa: BLE001
            code = str(getattr(exc, "response", {}).get("Error", {}).get("Code", ""))
            if code in {"NoSuchKey", "404", "NotFound"}:
                raise RecordingMissingError("Recording media is missing") from exc
            raise RecordingStorageError("Recording media could not be read") from exc

    def delete(self, workspace_id: str, key: str) -> bool:
        key = self._validate_key(workspace_id, key)
        try:
            self.client.delete_object(Bucket=self.bucket, Key=key)
            return True
        except Exception as exc:  # noqa: BLE001
            raise RecordingStorageError("Recording media could not be deleted") from exc

    def exists(self, workspace_id: str, key: str) -> bool:
        try:
            self.size(workspace_id, key)
            return True
        except RecordingMissingError:
            return False

    def health(self) -> dict:
        result: dict = {"backend": self.backend, "ok": False, "bucket": self.bucket}
        try:
            self.client.head_bucket(Bucket=self.bucket)
            result["bucket_reachable"] = True
        except Exception as exc:  # noqa: BLE001
            result["error"] = type(exc).__name__
            return result
        try:
            block = self.client.get_public_access_block(Bucket=self.bucket)
            configuration = block.get("PublicAccessBlockConfiguration", {})
            private = all(
                bool(configuration.get(name))
                for name in (
                    "BlockPublicAcls",
                    "IgnorePublicAcls",
                    "BlockPublicPolicy",
                    "RestrictPublicBuckets",
                )
            )
            result["public_access_blocked"] = private
            result["ok"] = private
            if not private:
                result["error"] = "Public access block is incomplete"
        except Exception as exc:  # noqa: BLE001 - missing configuration is unsafe
            result["public_access_blocked"] = False
            result["error"] = f"public access block unavailable: {type(exc).__name__}"
        return result


_storage: RecordingStorage | None = None


def get_recording_storage() -> RecordingStorage:
    global _storage
    if _storage is None:
        settings = get_settings()
        if settings.recording_storage_backend == "s3":
            _storage = S3RecordingStorage(
                settings.recording_s3_bucket,
                prefix=settings.recording_s3_prefix,
                region=settings.recording_s3_region,
                endpoint_url=settings.recording_s3_endpoint_url,
                force_path_style=settings.recording_s3_force_path_style,
            )
        else:
            _storage = FilesystemRecordingStorage(settings.recording_storage_path)
    return _storage


def clear_recording_storage_cache() -> None:
    global _storage
    _storage = None
