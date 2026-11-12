"""OneOne license entitlement contract, version 1.

This module is the single source of truth for the signed entitlement envelope.
It is byte-identical in the separately deployed licensing service and in the
customer application; ``backend/tests/test_license_contract_parity.py`` fails
if the two copies drift.

The envelope is a JWS compact serialization profile (RFC 7515) using EdDSA
(Ed25519, RFC 8037):

    base64url(header) "." base64url(payload) "." base64url(signature)

Only the signing input is fixed by JWS.  The payload is canonical JSON
(sorted keys, no insignificant whitespace, ASCII escapes) so two
implementations produce the same bytes for the same claims.

Security properties:

* Verification never trusts the payload before the signature is checked.
* The header algorithm is pinned to EdDSA; ``none`` and HMAC algorithms are
  rejected.
* The key id in the header must match the ``kid`` claim, so a signature made
  with one key cannot be relabelled as another.
* Key material is supplied by the caller.  This module has no ambient keys,
  filesystem access, or network access.
"""

from __future__ import annotations

import base64
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

FORMAT_VERSION = 1
TOKEN_TYPE = "oneone-entitlement"
HEADER_TYPE = "oneone-entitlement+jws"
ALGORITHM = "EdDSA"
ISSUER = "oneone-licensing"
PASS_DAYS = (7, 30)
REQUIRED_CLAIMS = (
    "v",
    "typ",
    "ent",
    "iid",
    "pass",
    "kid",
    "iat",
    "nbf",
    "exp",
    "days",
    "rel",
    "iss",
)
MAX_COMPACT_LENGTH = 8192
MAX_PUBLIC_KEY_LENGTH = 4096
MAX_ID_LENGTH = 64
MAX_RELEASE_LENGTH = 64
MAX_KEY_ID_LENGTH = 64
_ID_PREFIXES = {
    "ent": "ent_",
    "iid": "inst_",
    "pass": "pass_",
}
_PEM_PRIVATE = "-----BEGIN PRIVATE KEY-----"
_PEM_PUBLIC = "-----BEGIN PUBLIC KEY-----"
_B64URL = re.compile(r"^[A-Za-z0-9_-]+$")


class EntitlementError(ValueError):
    """A malformed, unsupported, or unverifiable entitlement.

    ``reason`` is a stable machine-readable value used by the customer
    application to produce an actionable license decision.  ``message`` is a
    short human-readable explanation that never contains key material.
    """

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason
        self.message = message


@dataclass(frozen=True)
class VerifiedEntitlement:
    """Structurally valid, signature-verified claims."""

    entitlement_id: str
    installation_id: str
    pass_id: str
    key_id: str
    issued_at: datetime
    not_before: datetime
    expires_at: datetime
    days: int
    release: str
    issuer: str
    version: int
    renewed_from: str | None
    raw: str

    def to_claims(self) -> dict[str, Any]:
        """Return the verified claims for diagnostics or local re-signing tests."""
        return {
            "v": self.version,
            "typ": TOKEN_TYPE,
            "ent": self.entitlement_id,
            "iid": self.installation_id,
            "pass": self.pass_id,
            "kid": self.key_id,
            "iat": int(self.issued_at.timestamp()),
            "nbf": int(self.not_before.timestamp()),
            "exp": int(self.expires_at.timestamp()),
            "days": self.days,
            "rel": self.release,
            "iss": self.issuer,
            **({"renewed_from": self.renewed_from} if self.renewed_from else {}),
        }


def b64url_encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def b64url_decode(value: str) -> bytes:
    if not value or not _B64URL.fullmatch(value):
        raise EntitlementError("malformed", "Entitlement segment is not base64url")
    padding = "=" * (-len(value) % 4)
    try:
        return base64.urlsafe_b64decode(value + padding)
    except (ValueError, TypeError) as exc:  # pragma: no cover - defensive
        raise EntitlementError("malformed", "Entitlement segment is not base64url") from exc


def canonical_json(value: Mapping[str, Any]) -> bytes:
    return json.dumps(
        dict(value),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("ascii")


def utc_datetime(epoch_seconds: int) -> datetime:
    return datetime.fromtimestamp(epoch_seconds, tz=UTC)


def epoch_seconds(value: datetime) -> int:
    if value.tzinfo is None:
        raise ValueError("Entitlement timestamps must be timezone-aware")
    return int(value.astimezone(UTC).timestamp())


def new_id(prefix: str) -> str:
    if prefix not in {"ent", "inst", "pass"}:
        raise ValueError("Unsupported identity prefix")
    import secrets

    return f"{_ID_PREFIXES[prefix]}{secrets.token_hex(16)}"


def load_private_key(pem: str) -> Ed25519PrivateKey:
    """Load an unencrypted PKCS#8 Ed25519 private key."""
    if _PEM_PRIVATE not in pem:
        raise EntitlementError("unsupported_key", "Expected a PKCS#8 Ed25519 private key")
    try:
        key = serialization.load_pem_private_key(pem.encode("ascii"), password=None)
    except (TypeError, ValueError) as exc:
        raise EntitlementError("unsupported_key", "Private key could not be loaded") from exc
    if not isinstance(key, Ed25519PrivateKey):
        raise EntitlementError("unsupported_key", "Private key is not Ed25519")
    return key


def load_public_key(value: str) -> Ed25519PublicKey:
    """Load a public key from PKCS#8 PEM or raw base64url Ed25519 bytes."""
    value = value.strip()
    if len(value) > MAX_PUBLIC_KEY_LENGTH:
        raise EntitlementError("unsupported_key", "Public key is too large")
    if value.startswith(_PEM_PUBLIC):
        try:
            key = serialization.load_pem_public_key(value.encode("ascii"))
        except (TypeError, ValueError) as exc:
            raise EntitlementError("unsupported_key", "Public key could not be loaded") from exc
    else:
        raw = b64url_decode(value)
        if len(raw) != 32:
            raise EntitlementError("unsupported_key", "Raw Ed25519 public keys are 32 bytes")
        try:
            key = Ed25519PublicKey.from_public_bytes(raw)
        except ValueError as exc:
            raise EntitlementError("unsupported_key", "Public key is not Ed25519") from exc
    if not isinstance(key, Ed25519PublicKey):
        raise EntitlementError("unsupported_key", "Public key is not Ed25519")
    return key


def public_key_b64(key: Ed25519PublicKey) -> str:
    return b64url_encode(
        key.public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
    )


def _require_string(claims: Mapping[str, Any], name: str, *, max_length: int) -> str:
    value = claims.get(name)
    if not isinstance(value, str) or not value or len(value) > max_length:
        raise EntitlementError("malformed", f"Claim {name} is missing or invalid")
    return value


def _require_int(claims: Mapping[str, Any], name: str) -> int:
    value = claims.get(name)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise EntitlementError("malformed", f"Claim {name} is missing or invalid")
    return value


def sign_entitlement(claims: Mapping[str, Any], private_key: Ed25519PrivateKey, kid: str) -> str:
    """Sign canonical claims.  The caller owns key lifecycle and persistence."""
    if not isinstance(kid, str) or not kid or len(kid) > MAX_KEY_ID_LENGTH:
        raise ValueError("A non-empty key id is required")
    header = {"alg": ALGORITHM, "kid": kid, "typ": HEADER_TYPE}
    payload = dict(claims)
    payload.setdefault("kid", kid)
    if payload["kid"] != kid:
        raise ValueError("Claim kid must match the signing key id")
    header_segment = b64url_encode(canonical_json(header))
    payload_segment = b64url_encode(canonical_json(payload))
    signing_input = f"{header_segment}.{payload_segment}"
    signature = private_key.sign(signing_input.encode("ascii"))
    return f"{signing_input}.{b64url_encode(signature)}"


def decode_unverified(compact: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """Decode the envelope without verifying it.  Never use for decisions."""
    if not isinstance(compact, str) or not compact or len(compact) > MAX_COMPACT_LENGTH:
        raise EntitlementError("malformed", "Entitlement is missing or too large")
    parts = compact.split(".")
    if len(parts) != 3 or not all(parts):
        raise EntitlementError("malformed", "Entitlement is not compact JWS")
    header_bytes = b64url_decode(parts[0])
    payload_bytes = b64url_decode(parts[1])
    if len(header_bytes) > 1024 or len(payload_bytes) > 4096:
        raise EntitlementError("malformed", "Entitlement header or payload is too large")
    try:
        header = json.loads(header_bytes)
        payload = json.loads(payload_bytes)
    except (ValueError, UnicodeDecodeError) as exc:
        raise EntitlementError("malformed", "Entitlement JSON is invalid") from exc
    if not isinstance(header, dict) or not isinstance(payload, dict):
        raise EntitlementError("malformed", "Entitlement JSON must be an object")
    return header, payload


def verify_entitlement(
    compact: str,
    public_keys: Mapping[str, str | Ed25519PublicKey],
) -> VerifiedEntitlement:
    """Verify signature and structure, returning typed claims.

    Time validity, installation match, clock anomalies, and release policy are
    deliberately left to the caller's evaluation function so the same artifact
    can be re-evaluated as time passes.
    """
    header, payload = decode_unverified(compact)

    if header.get("alg") != ALGORITHM:
        raise EntitlementError("unsupported_algorithm", "Entitlement algorithm is not EdDSA")
    if header.get("typ") != HEADER_TYPE:
        raise EntitlementError("unsupported_format", "Entitlement header type is unsupported")
    kid = header.get("kid")
    if not isinstance(kid, str) or not kid or len(kid) > MAX_KEY_ID_LENGTH:
        raise EntitlementError("malformed", "Entitlement key id is missing or invalid")

    version = payload.get("v")
    if isinstance(version, bool) or not isinstance(version, int) or version != FORMAT_VERSION:
        raise EntitlementError("unsupported_version", "Entitlement format is unsupported")
    if payload.get("typ") != TOKEN_TYPE:
        raise EntitlementError("unsupported_format", "Entitlement payload type is unsupported")
    if payload.get("iss") != ISSUER:
        raise EntitlementError("unsupported_format", "Entitlement issuer is unsupported")

    values: dict[str, str] = {}
    for name in ("ent", "iid", "pass"):
        values[name] = _require_string(payload, name, max_length=MAX_ID_LENGTH)
        if not values[name].startswith(_ID_PREFIXES[name]):
            raise EntitlementError("malformed", f"Claim {name} has an invalid prefix")

    payload_kid = _require_string(payload, "kid", max_length=MAX_KEY_ID_LENGTH)
    if payload_kid != kid:
        raise EntitlementError("malformed", "Entitlement key ids disagree")

    issued_at = _require_int(payload, "iat")
    not_before = _require_int(payload, "nbf")
    expires_at = _require_int(payload, "exp")
    days = _require_int(payload, "days")
    if days not in PASS_DAYS:
        raise EntitlementError("unsupported_format", "Entitlement pass duration is unsupported")
    if expires_at <= not_before:
        raise EntitlementError("malformed", "Entitlement expiry precedes activation")
    if not_before > issued_at + 86400:
        raise EntitlementError("malformed", "Entitlement activation is implausibly late")

    release = _require_string(payload, "rel", max_length=MAX_RELEASE_LENGTH)
    renewed_from = payload.get("renewed_from")
    if renewed_from is not None and (
        not isinstance(renewed_from, str)
        or not renewed_from.startswith("ent_")
        or len(renewed_from) > MAX_ID_LENGTH
    ):
        raise EntitlementError("malformed", "Entitlement renewal reference is invalid")

    if kid not in public_keys:
        raise EntitlementError("unknown_key", "Entitlement was signed by an untrusted key")
    supplied = public_keys[kid]
    key = supplied if isinstance(supplied, Ed25519PublicKey) else load_public_key(supplied)

    parts = compact.split(".")
    try:
        key.verify(b64url_decode(parts[2]), ".".join(parts[:2]).encode("ascii"))
    except InvalidSignature as exc:
        raise EntitlementError("bad_signature", "Entitlement signature is invalid") from exc

    return VerifiedEntitlement(
        entitlement_id=values["ent"],
        installation_id=values["iid"],
        pass_id=values["pass"],
        key_id=kid,
        issued_at=utc_datetime(issued_at),
        not_before=utc_datetime(not_before),
        expires_at=utc_datetime(expires_at),
        days=days,
        release=release,
        issuer=ISSUER,
        version=FORMAT_VERSION,
        renewed_from=renewed_from,
        raw=compact,
    )
