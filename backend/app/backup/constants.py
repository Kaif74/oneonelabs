"""Constants shared by the backup bundle and container formats."""

from __future__ import annotations

BACKUP_FORMAT_VERSION = 1
CONTAINER_VERSION = 1

#: Outer container prefix.  The remainder is a big-endian uint32 header length,
#: the outer header JSON, and the age X25519 payload.
CONTAINER_MAGIC = b"ONEONE-BACKUP\n"

#: Inner plaintext bundle prefix.  The remainder is a big-endian uint32
#: manifest length, the manifest JSON, and the concatenated artifact bytes.
BUNDLE_MAGIC = b"ONEONE-BUNDLE\n"

TOOL_NAME = "oneone-backup"
TOOL_VERSION = "0.1.0"

#: Artifact names every backup manifest must contain.
REQUIRED_ARTIFACTS = frozenset(
    {
        "database",
        "knowledge-storage",
        "secrets/application-secret-key",
        "configuration",
    }
)

#: Hard upper bound for the manifest inside a bundle (1 MiB).
MAX_MANIFEST_BYTES = 1024 * 1024

#: Hard upper bound for a container's outer header JSON (1 MiB).  The header
#: contains only non-secret metadata and a small passphrase envelope.
MAX_CONTAINER_HEADER_BYTES = 1024 * 1024
