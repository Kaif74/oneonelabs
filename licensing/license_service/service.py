"""Transactional pass issuance, activation, renewal, and revocation."""

from __future__ import annotations

import hashlib
import logging
import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from license_service.config import Settings
from license_service.contract import (
    FORMAT_VERSION,
    ISSUER,
    MAX_ID_LENGTH,
    PASS_DAYS,
    TOKEN_TYPE,
    b64url_encode,
    new_id,
)
from license_service.db import read_session, write_session
from license_service.models import (
    LicenseEntitlement,
    LicenseIdempotency,
    LicenseInstallation,
    LicensePass,
)
from license_service.signing import Keyring, SigningConfigError, SigningKey
from license_service.timeutil import (
    REQUEST_ID_PATTERN,
    ensure_utc,
    format_iso,
    from_epoch_seconds,
    to_epoch_seconds,
    utc_now,
)

logger = logging.getLogger("oneone.licensing.service")

_B64URL = re.compile(r"^[A-Za-z0-9_-]+$")
_INSTALLATION_ID = re.compile(r"^inst_[A-Za-z0-9_-]{1,59}$")
_RELEASE = re.compile(r"^[A-Za-z0-9*._-]{1,64}$")
_OPERATIONS = {"activate", "renew"}
_PASS_STATUSES = {"issued", "activated", "revoked"}
_MAX_REQUEST_ID_LENGTH = 128
_MAX_TOKEN_LENGTH = 512
_MAX_NOTE_LENGTH = 500
_MAX_REASON_LENGTH = 500


class ServiceError(Exception):
    """A stable, machine-readable service failure.

    ``message`` never contains tokens, token hashes, request ids, key
    material, or raw request bodies.
    """

    def __init__(self, status_code: int, code: str, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


@dataclass(frozen=True)
class EntitlementResult:
    entitlement: str
    entitlement_id: str
    pass_id: str
    installation_id: str
    days: int
    release: str
    kid: str
    issued_at: datetime
    activated_at: datetime
    expires_at: datetime
    renewed_from: str | None
    replayed: bool

    def to_payload(self) -> dict[str, object]:
        return {
            "entitlement": self.entitlement,
            "entitlement_id": self.entitlement_id,
            "pass_id": self.pass_id,
            "installation_id": self.installation_id,
            "days": self.days,
            "release": self.release,
            "kid": self.kid,
            "issued_at": format_iso(self.issued_at),
            "activated_at": format_iso(self.activated_at),
            "expires_at": format_iso(self.expires_at),
            "renewed_from": self.renewed_from,
            "replayed": self.replayed,
        }


@dataclass(frozen=True)
class IssuedPass:
    pass_id: str
    token: str
    days: int
    release: str
    issued_at: datetime
    note: str | None
    issued_by: str | None

    def to_payload(self) -> dict[str, object]:
        return {
            "pass_id": self.pass_id,
            "token": self.token,
            "days": self.days,
            "release": self.release,
            "issued_at": format_iso(self.issued_at),
            "note": self.note,
            "issued_by": self.issued_by,
        }


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _invalid_token() -> ServiceError:
    return ServiceError(404, "invalid_token", "Activation token was not recognized")


def _installation_mismatch() -> ServiceError:
    return ServiceError(
        409,
        "installation_mismatch",
        "This pass is bound to a different installation",
    )


def _renewal_required() -> ServiceError:
    return ServiceError(
        409,
        "renewal_required",
        "This installation already has a current entitlement; submit the new "
        "pass token to /api/v1/renew instead of activating it",
    )


def _request_id_conflict() -> ServiceError:
    return ServiceError(
        409,
        "request_id_conflict",
        "This request id was already used for a different operation or pass",
    )


def _activation_required() -> ServiceError:
    return ServiceError(
        409,
        "activation_required",
        "This installation has no current entitlement to renew",
    )


def _state_conflict() -> ServiceError:
    return ServiceError(
        409,
        "state_conflict",
        "The stored licensing state is inconsistent; contact the operator",
    )


def validate_request_id(value: str) -> str:
    if not isinstance(value, str) or not REQUEST_ID_PATTERN.fullmatch(value):
        raise ServiceError(
            400,
            "invalid_request_id",
            "request_id must be 8-128 characters of [A-Za-z0-9_-]",
        )
    return value


def validate_installation_id(value: str) -> str:
    if (
        not isinstance(value, str)
        or len(value) > MAX_ID_LENGTH
        or not _INSTALLATION_ID.fullmatch(value)
    ):
        raise ServiceError(
            400,
            "invalid_installation_id",
            "installation_id must match inst_ followed by URL-safe characters",
        )
    return value


def validate_release(value: str, *, default: str) -> str:
    release = (value or default).strip()
    if not _RELEASE.fullmatch(release):
        raise ServiceError(
            422,
            "invalid_release",
            "release must be 1-64 characters of [A-Za-z0-9*._-]",
        )
    return release


class LicenseService:
    """Licensing service operations.

    ``clock`` is injectable for deterministic tests.  Callers may additionally
    pass an explicit ``now`` to each operation.
    """

    def __init__(
        self,
        *,
        settings: Settings,
        keyring: Keyring | None,
        engine=None,
        clock: Callable[[], datetime] | None = None,
    ):
        self.settings = settings
        self.keyring = keyring
        self.engine = engine or _configured_engine(settings)
        self.clock = clock or utc_now

    # ------------------------------------------------------------------
    # Pass issuance and administration
    # ------------------------------------------------------------------
    def issue_pass(
        self,
        days: int,
        *,
        note: str | None = None,
        release: str | None = None,
        issued_by: str | None = None,
        now: datetime | None = None,
    ) -> IssuedPass:
        if isinstance(days, bool) or not isinstance(days, int) or days not in PASS_DAYS:
            raise ServiceError(422, "invalid_days", "days must be 7 or 30")
        if note is not None and (not isinstance(note, str) or len(note) > _MAX_NOTE_LENGTH):
            raise ServiceError(422, "invalid_note", "note must be at most 500 characters")
        if issued_by is not None and (
            not isinstance(issued_by, str) or len(issued_by) > 128
        ):
            raise ServiceError(422, "invalid_issued_by", "issued_by is too long")
        normalized_release = validate_release(release or "", default=self.settings.release)
        issued_at = self._now(now)

        for _ in range(5):
            pass_id = new_id("pass")
            token = self._new_token()
            token_hash = hash_token(token)
            pass_row = LicensePass(
                id=pass_id,
                token_hash=token_hash,
                days=days,
                release=normalized_release,
                note=note,
                status="issued",
                issued_by=issued_by,
                issued_at=issued_at,
            )
            try:
                with write_session(self.engine) as session:
                    session.add(pass_row)
            except IntegrityError:
                continue
            logger.info("pass issued pass_id=%s days=%s", pass_id, days)
            return IssuedPass(
                pass_id=pass_id,
                token=token,
                days=days,
                release=normalized_release,
                issued_at=issued_at,
                note=note,
                issued_by=issued_by,
            )
        raise ServiceError(
            503,
            "token_generation_failed",
            "A unique activation token could not be generated",
        )

    def list_passes(self, *, status: str | None = None, limit: int = 500, offset: int = 0):
        if status is not None and status not in _PASS_STATUSES:
            raise ServiceError(
                422, "invalid_status", "status must be issued, activated, or revoked"
            )
        if limit < 1 or limit > 1000 or offset < 0:
            raise ServiceError(422, "invalid_pagination", "limit or offset is invalid")
        with read_session(self.engine) as session:
            statement = select(LicensePass)
            if status is not None:
                statement = statement.where(LicensePass.status == status)
            statement = statement.order_by(
                LicensePass.issued_at.desc(), LicensePass.id.asc()
            ).offset(offset).limit(limit)
            return list(session.exec(statement).all())

    def get_pass(self, pass_id: str) -> LicensePass | None:
        with read_session(self.engine) as session:
            return session.get(LicensePass, pass_id)

    def get_entitlement_for_pass(self, pass_id: str) -> LicenseEntitlement | None:
        with read_session(self.engine) as session:
            return session.exec(
                select(LicenseEntitlement).where(LicenseEntitlement.pass_id == pass_id)
            ).first()

    def get_entitlement(self, entitlement_id: str) -> LicenseEntitlement | None:
        with read_session(self.engine) as session:
            return session.get(LicenseEntitlement, entitlement_id)

    def revoke_pass(
        self,
        pass_id: str,
        reason: str,
        *,
        now: datetime | None = None,
    ) -> LicensePass:
        if not isinstance(reason, str) or not reason.strip():
            raise ServiceError(422, "invalid_reason", "reason must not be empty")
        if len(reason) > _MAX_REASON_LENGTH:
            raise ServiceError(422, "invalid_reason", "reason is too long")
        revoked_at = self._now(now)
        with write_session(self.engine) as session:
            pass_row = session.get(LicensePass, pass_id, with_for_update=True)
            if pass_row is None:
                raise ServiceError(404, "pass_not_found", "Pass was not found")
            if pass_row.status != "revoked":
                pass_row.status = "revoked"
                pass_row.revoked_at = revoked_at
                pass_row.revoked_reason = reason.strip()
                session.add(pass_row)
            logger.info("pass revoked pass_id=%s", pass_row.id)
            return pass_row

    def get_installation(self, installation_id: str) -> LicenseInstallation | None:
        with read_session(self.engine) as session:
            return session.get(LicenseInstallation, installation_id)

    # ------------------------------------------------------------------
    # Activation
    # ------------------------------------------------------------------
    def activate(
        self,
        token: str,
        installation_id: str,
        request_id: str,
        *,
        now: datetime | None = None,
    ) -> EntitlementResult:
        token = self._validate_token(token)
        installation_id = validate_installation_id(installation_id)
        request_id = validate_request_id(request_id)
        now_value = self._now(now)
        self._require_signing_key()
        token_hash = hash_token(token)

        result = self._with_integrity_retry(
            operation="activate",
            token_hash=token_hash,
            installation_id=installation_id,
            request_id=request_id,
            now=now_value,
        )
        logger.info(
            "activation pass_id=%s installation_id=%s replayed=%s",
            result.pass_id,
            result.installation_id,
            result.replayed,
        )
        return result

    def _activate_once(
        self,
        *,
        token_hash: str,
        installation_id: str,
        request_id: str,
        now: datetime,
    ) -> EntitlementResult:
        with write_session(self.engine, advisory_key=installation_id) as session:
            pass_row = session.exec(
                select(LicensePass)
                .where(LicensePass.token_hash == token_hash)
                .with_for_update()
            ).first()
            if pass_row is None:
                raise _invalid_token()
            if pass_row.status == "revoked" or pass_row.revoked_at is not None:
                raise ServiceError(410, "pass_revoked", "This pass has been revoked")

            if pass_row.installation_id:
                if pass_row.installation_id != installation_id:
                    raise _installation_mismatch()
                return self._load_entitlement_result(
                    session,
                    pass_row.entitlement_id,
                    replayed=True,
                )

            idempotency = session.get(
                LicenseIdempotency, (installation_id, request_id)
            )
            if idempotency is not None:
                if idempotency.operation != "activate" or idempotency.pass_id != pass_row.id:
                    raise _request_id_conflict()
                return self._load_entitlement_result(
                    session,
                    idempotency.entitlement_id,
                    replayed=True,
                )

            installation = session.exec(
                select(LicenseInstallation)
                .where(LicenseInstallation.installation_id == installation_id)
                .with_for_update()
            ).first()
            if installation is not None and installation.current_entitlement_id:
                raise _renewal_required()

            return self._create_activation(
                session,
                pass_row=pass_row,
                installation=installation,
                installation_id=installation_id,
                request_id=request_id,
                now=now,
            )

    def _create_activation(
        self,
        session: Session,
        *,
        pass_row: LicensePass,
        installation: LicenseInstallation | None,
        installation_id: str,
        request_id: str,
        now: datetime,
    ) -> EntitlementResult:
        now_epoch = to_epoch_seconds(now)
        expires_epoch = now_epoch + pass_row.days * 86400
        issued_at = from_epoch_seconds(now_epoch)
        expires_at = from_epoch_seconds(expires_epoch)
        entitlement_id = new_id("ent")
        key = self._signing_key()
        signed = self.keyring_sign(
            {
                "v": FORMAT_VERSION,
                "typ": TOKEN_TYPE,
                "ent": entitlement_id,
                "iid": installation_id,
                "pass": pass_row.id,
                "kid": key.kid,
                "iat": now_epoch,
                "nbf": now_epoch,
                "exp": expires_epoch,
                "days": pass_row.days,
                "rel": pass_row.release,
                "iss": ISSUER,
            }
        )

        entitlement = LicenseEntitlement(
            id=entitlement_id,
            pass_id=pass_row.id,
            installation_id=installation_id,
            previous_entitlement_id=None,
            kid=key.kid,
            signed_entitlement=signed,
            days=pass_row.days,
            release=pass_row.release,
            issued_at=issued_at,
            not_before=issued_at,
            expires_at=expires_at,
            created_at=now,
        )
        session.add(entitlement)

        pass_row.status = "activated"
        pass_row.activated_at = issued_at
        pass_row.expires_at = expires_at
        pass_row.installation_id = installation_id
        pass_row.entitlement_id = entitlement_id
        session.add(pass_row)
        self._upsert_installation(
            session,
            installation=installation,
            installation_id=installation_id,
            entitlement_id=entitlement_id,
            expires_at=expires_at,
            now=now,
        )
        session.add(
            LicenseIdempotency(
                installation_id=installation_id,
                request_id=request_id,
                operation="activate",
                pass_id=pass_row.id,
                entitlement_id=entitlement_id,
                created_at=now,
            )
        )
        return EntitlementResult(
            entitlement=signed,
            entitlement_id=entitlement_id,
            pass_id=pass_row.id,
            installation_id=installation_id,
            days=pass_row.days,
            release=pass_row.release,
            kid=key.kid,
            issued_at=issued_at,
            activated_at=issued_at,
            expires_at=expires_at,
            renewed_from=None,
            replayed=False,
        )

    # ------------------------------------------------------------------
    # Renewal
    # ------------------------------------------------------------------
    def renew(
        self,
        token: str,
        installation_id: str,
        request_id: str,
        *,
        now: datetime | None = None,
    ) -> EntitlementResult:
        token = self._validate_token(token)
        installation_id = validate_installation_id(installation_id)
        request_id = validate_request_id(request_id)
        now_value = self._now(now)
        self._require_signing_key()
        token_hash = hash_token(token)

        result = self._with_integrity_retry(
            operation="renew",
            token_hash=token_hash,
            installation_id=installation_id,
            request_id=request_id,
            now=now_value,
        )
        logger.info(
            "renewal pass_id=%s installation_id=%s replayed=%s",
            result.pass_id,
            result.installation_id,
            result.replayed,
        )
        return result

    def _renew_once(
        self,
        *,
        token_hash: str,
        installation_id: str,
        request_id: str,
        now: datetime,
    ) -> EntitlementResult:
        with write_session(self.engine, advisory_key=installation_id) as session:
            pass_row = session.exec(
                select(LicensePass)
                .where(LicensePass.token_hash == token_hash)
                .with_for_update()
            ).first()
            if pass_row is None:
                raise _invalid_token()
            if pass_row.status == "revoked" or pass_row.revoked_at is not None:
                raise ServiceError(410, "pass_revoked", "This pass has been revoked")

            if pass_row.installation_id:
                if pass_row.installation_id != installation_id:
                    raise _installation_mismatch()
                return self._load_entitlement_result(
                    session,
                    pass_row.entitlement_id,
                    replayed=True,
                )

            idempotency = session.get(
                LicenseIdempotency, (installation_id, request_id)
            )
            if idempotency is not None:
                if idempotency.operation != "renew" or idempotency.pass_id != pass_row.id:
                    raise _request_id_conflict()
                return self._load_entitlement_result(
                    session,
                    idempotency.entitlement_id,
                    replayed=True,
                )

            installation = session.exec(
                select(LicenseInstallation)
                .where(LicenseInstallation.installation_id == installation_id)
                .with_for_update()
            ).first()
            if installation is None or not installation.current_entitlement_id:
                raise _activation_required()
            current = session.get(
                LicenseEntitlement, installation.current_entitlement_id
            )
            if current is None:
                raise _activation_required()

            now_epoch = to_epoch_seconds(now)
            current_expiry = ensure_utc(installation.current_expires_at)
            if current_expiry is None:
                current_expiry = ensure_utc(current.expires_at)
            if current_expiry is None:  # pragma: no cover - defensive
                raise _state_conflict()
            current_expiry_epoch = to_epoch_seconds(current_expiry)
            base_epoch = current_expiry_epoch if current_expiry_epoch > now_epoch else now_epoch
            expires_epoch = base_epoch + pass_row.days * 86400
            issued_at = from_epoch_seconds(now_epoch)
            expires_at = from_epoch_seconds(expires_epoch)
            entitlement_id = new_id("ent")
            previous_entitlement_id = installation.current_entitlement_id
            key = self._signing_key()
            signed = self.keyring_sign(
                {
                    "v": FORMAT_VERSION,
                    "typ": TOKEN_TYPE,
                    "ent": entitlement_id,
                    "iid": installation_id,
                    "pass": pass_row.id,
                    "kid": key.kid,
                    "iat": now_epoch,
                    "nbf": now_epoch,
                    "exp": expires_epoch,
                    "days": pass_row.days,
                    "rel": pass_row.release,
                    "iss": ISSUER,
                    "renewed_from": previous_entitlement_id,
                }
            )

            entitlement = LicenseEntitlement(
                id=entitlement_id,
                pass_id=pass_row.id,
                installation_id=installation_id,
                previous_entitlement_id=previous_entitlement_id,
                kid=key.kid,
                signed_entitlement=signed,
                days=pass_row.days,
                release=pass_row.release,
                issued_at=issued_at,
                not_before=issued_at,
                expires_at=expires_at,
                created_at=now,
            )
            session.add(entitlement)

            pass_row.status = "activated"
            pass_row.activated_at = issued_at
            pass_row.expires_at = expires_at
            pass_row.installation_id = installation_id
            pass_row.entitlement_id = entitlement_id
            session.add(pass_row)
            self._upsert_installation(
                session,
                installation=installation,
                installation_id=installation_id,
                entitlement_id=entitlement_id,
                expires_at=expires_at,
                now=now,
            )
            session.add(
                LicenseIdempotency(
                    installation_id=installation_id,
                    request_id=request_id,
                    operation="renew",
                    pass_id=pass_row.id,
                    entitlement_id=entitlement_id,
                    created_at=now,
                )
            )
            return EntitlementResult(
                entitlement=signed,
                entitlement_id=entitlement_id,
                pass_id=pass_row.id,
                installation_id=installation_id,
                days=pass_row.days,
                release=pass_row.release,
                kid=key.kid,
                issued_at=issued_at,
                activated_at=issued_at,
                expires_at=expires_at,
                renewed_from=previous_entitlement_id,
                replayed=False,
            )

    # ------------------------------------------------------------------
    # Concurrency resolution
    # ------------------------------------------------------------------
    def _with_integrity_retry(
        self,
        *,
        operation: str,
        token_hash: str,
        installation_id: str,
        request_id: str,
        now: datetime,
    ) -> EntitlementResult:
        attempts = 5
        for attempt in range(attempts):
            try:
                if operation == "activate":
                    return self._activate_once(
                        token_hash=token_hash,
                        installation_id=installation_id,
                        request_id=request_id,
                        now=now,
                    )
                return self._renew_once(
                    token_hash=token_hash,
                    installation_id=installation_id,
                    request_id=request_id,
                    now=now,
                )
            except IntegrityError:
                resolved = self._resolve_after_integrity(
                    operation=operation,
                    token_hash=token_hash,
                    installation_id=installation_id,
                    request_id=request_id,
                )
                if resolved is not None:
                    return resolved
                if attempt == attempts - 1:
                    raise ServiceError(
                        409,
                        "concurrent_conflict",
                        "The operation could not be serialized; retry the request",
                    ) from None
        raise ServiceError(  # pragma: no cover - loop always returns or raises
            409,
            "concurrent_conflict",
            "The operation could not be serialized; retry the request",
        )

    def _resolve_after_integrity(
        self,
        *,
        operation: str,
        token_hash: str,
        installation_id: str,
        request_id: str,
    ) -> EntitlementResult | None:
        with read_session(self.engine) as session:
            pass_row = session.exec(
                select(LicensePass).where(LicensePass.token_hash == token_hash)
            ).first()
            if pass_row is None:
                return None
            if pass_row.installation_id:
                if pass_row.installation_id != installation_id:
                    raise _installation_mismatch()
                return self._load_entitlement_result(
                    session,
                    pass_row.entitlement_id,
                    replayed=True,
                )
            idempotency = session.get(LicenseIdempotency, (installation_id, request_id))
            if idempotency is not None:
                if (
                    idempotency.operation != operation
                    or idempotency.pass_id != pass_row.id
                ):
                    raise _request_id_conflict()
                return self._load_entitlement_result(
                    session,
                    idempotency.entitlement_id,
                    replayed=True,
                )
            if operation == "activate":
                installation = session.get(LicenseInstallation, installation_id)
                if installation is not None and installation.current_entitlement_id:
                    raise _renewal_required()
        return None

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _now(self, value: datetime | None) -> datetime:
        candidate = value if value is not None else self.clock()
        normalized = ensure_utc(candidate)
        if normalized is None:
            raise ValueError("A timestamp is required")
        return normalized

    def _new_token(self) -> str:
        return f"{self.settings.pass_token_prefix}{b64url_encode(secrets.token_bytes(32))}"

    def _validate_token(self, token: str) -> str:
        if not isinstance(token, str) or len(token) > _MAX_TOKEN_LENGTH:
            raise _invalid_token()
        prefix = self.settings.pass_token_prefix
        if not token.startswith(prefix):
            raise _invalid_token()
        suffix = token[len(prefix):]
        if len(suffix) != 43 or not _B64URL.fullmatch(suffix):
            raise _invalid_token()
        return token

    def _require_signing_key(self) -> None:
        if self.keyring is None:
            raise ServiceError(
                503,
                "signing_unavailable",
                "The licensing service has no signing key configured",
            )
        try:
            self.keyring.active()
        except SigningConfigError:
            raise ServiceError(
                503,
                "signing_unavailable",
                "The licensing service signing key is unavailable",
            ) from None

    def _signing_key(self) -> SigningKey:
        self._require_signing_key()
        assert self.keyring is not None  # for type checkers
        return self.keyring.active()

    def keyring_sign(self, claims: dict[str, object]) -> str:
        assert self.keyring is not None
        return self.keyring.sign(claims)

    def _load_entitlement_result(
        self,
        session: Session,
        entitlement_id: str | None,
        *,
        replayed: bool,
    ) -> EntitlementResult:
        if not entitlement_id:
            raise _state_conflict()
        entitlement = session.get(LicenseEntitlement, entitlement_id)
        if entitlement is None:
            raise _state_conflict()
        issued_at = ensure_utc(entitlement.issued_at)
        not_before = ensure_utc(entitlement.not_before)
        expires_at = ensure_utc(entitlement.expires_at)
        if issued_at is None or not_before is None or expires_at is None:
            raise _state_conflict()
        return EntitlementResult(
            entitlement=entitlement.signed_entitlement,
            entitlement_id=entitlement.id,
            pass_id=entitlement.pass_id,
            installation_id=entitlement.installation_id,
            days=entitlement.days,
            release=entitlement.release,
            kid=entitlement.kid,
            issued_at=issued_at,
            activated_at=not_before,
            expires_at=expires_at,
            renewed_from=entitlement.previous_entitlement_id,
            replayed=replayed,
        )

    def _upsert_installation(
        self,
        session: Session,
        *,
        installation: LicenseInstallation | None,
        installation_id: str,
        entitlement_id: str,
        expires_at: datetime,
        now: datetime,
    ) -> None:
        if installation is None:
            installation = LicenseInstallation(
                installation_id=installation_id,
                current_entitlement_id=entitlement_id,
                current_expires_at=expires_at,
                created_at=now,
                updated_at=now,
                last_seen_at=now,
            )
        else:
            installation.current_entitlement_id = entitlement_id
            installation.current_expires_at = expires_at
            installation.updated_at = now
            installation.last_seen_at = now
        session.add(installation)


def _configured_engine(settings: Settings):
    from license_service.db import get_engine

    return get_engine(settings.database_url)


__all__ = [
    "EntitlementResult",
    "IssuedPass",
    "LicenseService",
    "ServiceError",
    "hash_token",
    "validate_installation_id",
    "validate_release",
    "validate_request_id",
]
