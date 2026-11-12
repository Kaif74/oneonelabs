"""Short-lived, signed voice-worker assignment proofs."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError


class VoiceAuthError(ValueError):
    pass


class AssignmentClaims(BaseModel):
    model_config = ConfigDict(extra="forbid")

    v: int = 1
    jti: str = Field(min_length=8, max_length=128)
    worker_id: str = Field(min_length=1, max_length=200)
    session_id: str = Field(min_length=1, max_length=64)
    workspace_id: str = Field(min_length=1, max_length=64)
    generation: int = Field(ge=1)
    issued_at: int
    expires_at: int


def _b64encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _b64decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    try:
        return base64.urlsafe_b64decode(value + padding)
    except (ValueError, TypeError) as exc:
        raise VoiceAuthError("Malformed assignment proof") from exc


def _signature(secret: str, body: str) -> str:
    digest = hmac.new(secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest()
    return _b64encode(digest)


def sign_assignment(
    secret: str,
    *,
    worker_id: str,
    session_id: str,
    workspace_id: str,
    generation: int,
    ttl_seconds: int = 30,
    jti: str | None = None,
) -> str:
    if not secret:
        raise VoiceAuthError("Voice worker secret is not configured")
    now = int(time.time())
    claims = AssignmentClaims(
        jti=jti or secrets.token_urlsafe(18),
        worker_id=worker_id,
        session_id=session_id,
        workspace_id=workspace_id,
        generation=generation,
        issued_at=now,
        expires_at=now + max(1, ttl_seconds),
    )
    payload = claims.model_dump(mode="json")
    body = _b64encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    return f"{body}.{_signature(secret, body)}"


def verify_assignment(
    secret: str,
    token: str,
    *,
    worker_id: str | None = None,
    now: int | None = None,
) -> AssignmentClaims:
    if not secret:
        raise VoiceAuthError("Voice worker secret is not configured")
    if not token or token.count(".") != 1:
        raise VoiceAuthError("Malformed assignment proof")
    body, signature = token.split(".", 1)
    try:
        expected = _signature(secret, body)
    except UnicodeError as exc:
        raise VoiceAuthError("Malformed assignment proof") from exc
    try:
        signature_bytes = signature.encode("utf-8")
    except UnicodeError as exc:
        raise VoiceAuthError("Malformed assignment proof") from exc
    if not hmac.compare_digest(signature_bytes, expected.encode("utf-8")):
        raise VoiceAuthError("Invalid assignment proof")
    try:
        claims = AssignmentClaims.model_validate_json(_b64decode(body))
    except (ValidationError, ValueError) as exc:
        raise VoiceAuthError("Invalid assignment claims") from exc
    current = int(time.time()) if now is None else now
    if claims.v != 1:
        raise VoiceAuthError("Unsupported assignment version")
    if claims.expires_at <= current:
        raise VoiceAuthError("Assignment proof expired")
    if claims.issued_at > current + 5:
        raise VoiceAuthError("Assignment proof is not valid yet")
    if worker_id is not None and claims.worker_id != worker_id:
        raise VoiceAuthError("Assignment proof is for another worker")
    return claims


def claims_summary(claims: AssignmentClaims) -> dict[str, Any]:
    """Safe fields for diagnostics; never includes the proof or secret."""
    return {
        "worker_id": claims.worker_id,
        "session_id": claims.session_id,
        "workspace_id": claims.workspace_id,
        "generation": claims.generation,
        "jti": claims.jti,
    }
