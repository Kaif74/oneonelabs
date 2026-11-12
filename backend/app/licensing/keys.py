"""Load the customer's trusted entitlement verification keys.

Keys come from ``ONEONE_LICENSE_PUBLIC_KEYS_FILE`` (preferred) or the inline
``ONEONE_LICENSE_PUBLIC_KEYS`` JSON object. Loaded keys are cached because they
change only during a planned key rotation. Key material is never logged.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from app.core.config import Settings, get_settings

logger = logging.getLogger("oneone.licensing.keys")

_MAX_CONFIG_BYTES = 64 * 1024
_cache_signature: tuple[str, str, int, int] | None = None
_cached_keys: dict[str, str] = {}


class PublicKeyError(ValueError):
    """The configured public key material is missing, unreadable, or malformed."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def _coerce_key_map(value: Any, *, source: str) -> dict[str, str]:
    if value is None:
        return {}
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return {}
        try:
            value = json.loads(text)
        except ValueError as exc:
            raise PublicKeyError(f"{source} is not valid JSON") from exc
    if not isinstance(value, dict):
        raise PublicKeyError(f"{source} must be a JSON object of key id to public key")
    keys: dict[str, str] = {}
    for kid, public_key in value.items():
        if not isinstance(kid, str) or not kid.strip():
            raise PublicKeyError(f"{source} contains an invalid key id")
        if not isinstance(public_key, str) or not public_key.strip():
            raise PublicKeyError(f"{source} contains an invalid public key")
        if len(public_key) > 4096:
            raise PublicKeyError(f"{source} contains an oversized public key")
        keys[kid.strip()] = public_key.strip()
    return keys


def _parse_keys_file(path: Path) -> dict[str, str]:
    try:
        size = path.stat().st_size
        if size > _MAX_CONFIG_BYTES:
            raise PublicKeyError("License public keys file is too large")
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise PublicKeyError("License public keys file could not be read") from exc
    try:
        payload = json.loads(raw)
    except ValueError as exc:
        raise PublicKeyError("License public keys file is not valid JSON") from exc
    if isinstance(payload, dict) and isinstance(payload.get("keys"), list):
        keys: dict[str, str] = {}
        for entry in payload["keys"]:
            if not isinstance(entry, dict):
                raise PublicKeyError("License public keys file has an invalid key entry")
            kid = entry.get("kid")
            public_key = entry.get("public_key")
            if not isinstance(kid, str) or not kid.strip():
                raise PublicKeyError("License public keys file has an invalid key id")
            if not isinstance(public_key, str) or not public_key.strip():
                raise PublicKeyError("License public keys file has an invalid public key")
            if len(public_key) > 4096:
                raise PublicKeyError("License public keys file has an oversized public key")
            if kid.strip() in keys:
                raise PublicKeyError("License public keys file repeats a key id")
            keys[kid.strip()] = public_key.strip()
        return keys
    return _coerce_key_map(payload, source="License public keys file")


def _configuration_signature(settings: Settings) -> tuple[str, str, int, int]:
    inline = json.dumps(settings.license_public_keys, sort_keys=True, default=str)
    path = (settings.license_public_keys_file or "").strip()
    if not path:
        return (inline, "", 0, 0)
    try:
        stat = Path(path).stat()
        return (inline, path, stat.st_mtime_ns, stat.st_size)
    except OSError:
        return (inline, path, 0, 0)


def _load_public_keys(settings: Settings) -> dict[str, str]:
    path = (settings.license_public_keys_file or "").strip()
    if path:
        keys = _parse_keys_file(Path(path))
    else:
        keys = _coerce_key_map(settings.license_public_keys, source="ONEONE_LICENSE_PUBLIC_KEYS")
    return keys


def load_public_keys(settings: Settings | None = None) -> dict[str, str]:
    """Return the configured ``kid -> public key`` map, loading it once.

    A missing file or empty inline map returns an empty mapping. A malformed
    configuration raises :class:`PublicKeyError`; callers turn that into an
    ``unconfigured`` decision instead of crashing a status request.
    """

    global _cache_signature, _cached_keys

    current = settings or get_settings()
    signature = _configuration_signature(current)
    if signature == _cache_signature:
        return dict(_cached_keys)
    try:
        keys = _load_public_keys(current)
    except PublicKeyError as exc:
        logger.warning("License public key configuration is invalid: %s", exc.message)
        raise
    _cache_signature = signature
    _cached_keys = dict(keys)
    return dict(keys)


def get_public_keys(settings: Settings | None = None) -> dict[str, str]:
    """Alias used by callers that prefer the ``get_`` prefix."""

    return load_public_keys(settings)


def clear_public_key_cache() -> None:
    """Drop cached key material. Tests call this after changing configuration."""

    global _cache_signature, _cached_keys
    _cache_signature = None
    _cached_keys = {}


def clear_key_cache() -> None:
    """Backward-compatible alias for :func:`clear_public_key_cache`."""

    clear_public_key_cache()
