"""OneOne Labs backup container format.

The package implements a small, streaming, versioned backup format:

* :mod:`app.backup.bundle` writes an inner plaintext bundle made of a JSON
  manifest followed by artifact bytes.
* :mod:`app.backup.crypto` wraps that bundle in an age container whose payload
  is encrypted to a fresh X25519 identity and whose identity is stored in an
  age passphrase envelope inside the outer header.

Only non-secret metadata belongs in the outer container header.  The manifest
contains non-secret configuration but never secret values; secret material is
carried as artifact bytes and is only readable after decryption.
"""

from __future__ import annotations

from .bundle import BundleArtifact, BundleReader, BundleResult, create_bundle
from .constants import (
    BACKUP_FORMAT_VERSION,
    BUNDLE_MAGIC,
    CONTAINER_MAGIC,
    CONTAINER_VERSION,
    REQUIRED_ARTIFACTS,
    TOOL_NAME,
    TOOL_VERSION,
)
from .crypto import (
    ContainerInfo,
    decrypt_container,
    encrypt_container,
    read_container_header,
    validate_passphrase,
)
from .errors import (
    AuthenticationError,
    BackupError,
    BundleError,
    CompatibilityError,
    IntegrityError,
    ManifestError,
)
from .manifest import (
    build_manifest,
    read_json,
    summarize_manifest,
    utc_now,
    validate_manifest,
    write_json,
)

__all__ = [
    "BACKUP_FORMAT_VERSION",
    "BUNDLE_MAGIC",
    "CONTAINER_MAGIC",
    "CONTAINER_VERSION",
    "REQUIRED_ARTIFACTS",
    "TOOL_NAME",
    "TOOL_VERSION",
    "AuthenticationError",
    "BackupError",
    "BundleArtifact",
    "BundleError",
    "BundleReader",
    "BundleResult",
    "CompatibilityError",
    "ContainerInfo",
    "IntegrityError",
    "ManifestError",
    "build_manifest",
    "create_bundle",
    "decrypt_container",
    "encrypt_container",
    "read_container_header",
    "read_json",
    "summarize_manifest",
    "utc_now",
    "validate_manifest",
    "validate_passphrase",
    "write_json",
]
