"""Typed exceptions for the backup format.

All failures raised by this package are subclasses of :class:`BackupError` so
callers can translate them into a single API or CLI error boundary.
"""

from __future__ import annotations


class BackupError(Exception):
    """Base class for every backup-format failure."""


class ManifestError(BackupError):
    """The backup manifest is malformed or inconsistent."""


class BundleError(BackupError):
    """The plaintext bundle structure is invalid."""


class AuthenticationError(BackupError):
    """A passphrase, envelope, or encrypted payload could not be authenticated."""


class IntegrityError(BundleError):
    """A size, digest, or structural check failed."""


class CompatibilityError(BackupError):
    """The container or manifest uses an unsupported format version."""


class ArtifactError(BackupError):
    """Filesystem artifact capture or extraction failed safely."""


class DatabaseToolError(BackupError):
    """pg_dump or pg_restore failed or returned an unusable result."""


class CaptureError(BackupError):
    """The installation could not be captured consistently."""


class RestoreError(BackupError):
    """The target could not be restored safely."""


class RetentionError(BackupError):
    """Local retention could not be applied safely."""
