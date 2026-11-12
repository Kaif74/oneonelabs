"""Ed25519 signing keyring loading and generation.

The keyring file is the only source of private key material.  It is loaded
once at startup, validated eagerly, and never logged.  Errors only name the
key id or the structural problem, never key bytes or file contents.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from license_service.contract import (
    MAX_KEY_ID_LENGTH,
    load_private_key,
    public_key_b64,
    sign_entitlement,
)

MAX_KEYRING_BYTES = 1_048_576
_KEY_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


class SigningConfigError(ValueError):
    """The signing keyring is missing or structurally invalid."""


@dataclass(frozen=True)
class SigningKey:
    kid: str
    private_key: Ed25519PrivateKey
    public_key: Ed25519PublicKey

    @property
    def public_key_base64url(self) -> str:
        return public_key_b64(self.public_key)


@dataclass(frozen=True)
class Keyring:
    active_kid: str
    keys: Mapping[str, SigningKey]

    def active(self) -> SigningKey:
        try:
            return self.keys[self.active_kid]
        except KeyError as exc:  # pragma: no cover - validated at load time
            raise SigningConfigError(
                f"Active signing key {self.active_kid!r} is not present in the keyring"
            ) from exc

    def public_keys(self) -> dict[str, str]:
        """Return ``kid -> base64url raw public key`` for verification."""
        return {kid: key.public_key_base64url for kid, key in self.keys.items()}

    def sign(self, claims: Mapping[str, Any]) -> str:
        key = self.active()
        return sign_entitlement(claims, key.private_key, key.kid)


def _validate_key_id(kid: Any) -> str:
    if not isinstance(kid, str) or not _KEY_ID_PATTERN.fullmatch(kid):
        raise SigningConfigError("Keyring key ids must be 1-64 URL-safe characters")
    if len(kid) > MAX_KEY_ID_LENGTH:  # pragma: no cover - covered by the pattern
        raise SigningConfigError("Keyring key id is too long")
    return kid


def _check_file_permissions(path: Path) -> None:
    if os.name == "nt":  # Windows has no POSIX mode bits
        return
    mode = path.stat().st_mode & 0o777
    if mode & 0o077:
        raise SigningConfigError(
            "Signing keyring file must not be accessible by group or others "
            "(expected mode 0600)"
        )


def load_keyring(path: str | Path, active_kid: str = "") -> Keyring:
    """Load and validate a keyring JSON file.

    Expected shape::

        {"active_kid": "lic-2026-01",
         "private_keys": {"lic-2026-01": "-----BEGIN PRIVATE KEY-----..."}}

    ``active_kid`` overrides the file value when non-empty.  The active key
    must exist.  No key material is included in exceptions.
    """
    keyring_path = Path(path).expanduser()
    if not keyring_path.is_file():
        raise SigningConfigError("Signing keyring file does not exist")
    _check_file_permissions(keyring_path)
    try:
        size = keyring_path.stat().st_size
    except OSError as exc:  # pragma: no cover - defensive
        raise SigningConfigError("Signing keyring file is not readable") from exc
    if size <= 0 or size > MAX_KEYRING_BYTES:
        raise SigningConfigError("Signing keyring file has an invalid size")
    try:
        raw = keyring_path.read_text(encoding="utf-8")
        document = json.loads(raw)
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise SigningConfigError("Signing keyring file is not valid JSON") from exc
    if not isinstance(document, dict):
        raise SigningConfigError("Signing keyring must be a JSON object")

    file_active = document.get("active_kid")
    if not isinstance(file_active, str) or not file_active:
        raise SigningConfigError("Signing keyring requires a non-empty active_kid")
    file_active = _validate_key_id(file_active)

    private_keys = document.get("private_keys")
    if not isinstance(private_keys, dict) or not private_keys:
        raise SigningConfigError("Signing keyring requires a non-empty private_keys object")

    loaded: dict[str, SigningKey] = {}
    for raw_kid, pem in private_keys.items():
        kid = _validate_key_id(raw_kid)
        if not isinstance(pem, str) or not pem.strip():
            raise SigningConfigError(f"Signing key {kid!r} has no PEM material")
        try:
            private_key = load_private_key(pem)
        except ValueError as exc:
            raise SigningConfigError(f"Signing key {kid!r} could not be loaded") from exc
        loaded[kid] = SigningKey(
            kid=kid,
            private_key=private_key,
            public_key=private_key.public_key(),
        )

    requested_active = active_kid.strip() if active_kid else file_active
    if requested_active not in loaded:
        raise SigningConfigError(
            f"Active signing key {requested_active!r} is not present in the keyring"
        )
    return Keyring(active_kid=requested_active, keys=loaded)


def generate_keypair(kid: str) -> tuple[str, str, str]:
    """Generate an Ed25519 keypair.

    Returns ``(private_pem, public_key_base64url, public_pem)``.  The caller is
    responsible for writing the private value with restrictive permissions.
    """
    _validate_key_id(kid)
    private_key = Ed25519PrivateKey.generate()
    private_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")
    public_pem = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("ascii")
    return private_pem, public_key_b64(private_key.public_key()), public_pem


def keyring_document(kid: str, private_pem: str) -> dict[str, Any]:
    return {"active_kid": _validate_key_id(kid), "private_keys": {kid: private_pem}}


def public_keys_document(kid: str, public_key: str) -> dict[str, Any]:
    return {"keys": [{"kid": _validate_key_id(kid), "public_key": public_key}]}


def write_keypair_files(
    kid: str,
    out_dir: str | Path,
    *,
    force: bool = False,
) -> tuple[Path, Path, str]:
    """Write ``private-keys.json`` (0600) and ``public-keys.json``.

    Returns the two paths and the base64url public key.  Refuses to overwrite
    existing files unless ``force`` is set.
    """
    directory = Path(out_dir).expanduser()
    directory.mkdir(parents=True, exist_ok=True)
    private_path = directory / "private-keys.json"
    public_path = directory / "public-keys.json"
    if not force and (private_path.exists() or public_path.exists()):
        raise FileExistsError(
            "Keyring files already exist; pass --force to overwrite them"
        )

    private_pem, public_b64, _public_pem = generate_keypair(kid)
    private_document = keyring_document(kid, private_pem)
    public_document = public_keys_document(kid, public_b64)

    private_tmp = private_path.with_suffix(".json.tmp")
    public_tmp = public_path.with_suffix(".json.tmp")
    try:
        private_tmp.write_text(json.dumps(private_document, indent=2) + "\n", encoding="utf-8")
        public_tmp.write_text(json.dumps(public_document, indent=2) + "\n", encoding="utf-8")
        if os.name != "nt":
            private_tmp.chmod(0o600)
            public_tmp.chmod(0o644)
        os.replace(private_tmp, private_path)
        os.replace(public_tmp, public_path)
    finally:
        for leftover in (private_tmp, public_tmp):
            try:
                leftover.unlink()
            except FileNotFoundError:
                pass
    if os.name != "nt":  # pragma: no cover - platform dependent
        private_path.chmod(0o600)
        public_path.chmod(0o644)
    return private_path, public_path, public_b64


__all__ = [
    "Keyring",
    "SigningConfigError",
    "SigningKey",
    "generate_keypair",
    "keyring_document",
    "load_keyring",
    "public_keys_document",
    "write_keypair_files",
]
