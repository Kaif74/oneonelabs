"""Workspace-owned Twilio account and verified-number management."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.api.deps import AdminDep, WorkspaceSessionDep
from app.carrier import (
    CarrierAuthenticationError,
    CarrierNumberNotOwnedError,
    CarrierVerificationError,
    TwilioAccountInfo,
    valid_twilio_account_sid,
    verify_twilio_account,
    verify_twilio_number,
)
from app.compliance import normalize_phone
from app.core.config import get_settings
from app.models import (
    CarrierConnection,
    CarrierCredentialEvent,
    CarrierNumber,
    PhoneNumber,
    utcnow,
)
from app.security import decrypt_secret, encrypt_secret

logger = logging.getLogger("oneone.carrier_accounts")

router = APIRouter(prefix="/telephony/carriers", tags=["telephony"])

_ACCOUNT_SID_PATTERN = r"^AC[0-9a-fA-F]{32}$"
_NUMBER_SID_PATTERN = r"^PN[0-9a-fA-F]{32}$"


class TwilioConnectionCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    account_sid: str = Field(pattern=_ACCOUNT_SID_PATTERN, max_length=34)
    auth_token: SecretStr = Field(min_length=8, max_length=512)


class TwilioConnectionUpdate(BaseModel):
    name: str = Field(min_length=1, max_length=120)


class TwilioConnectionRotate(BaseModel):
    auth_token: SecretStr = Field(min_length=8, max_length=512)


class TwilioConnectionRead(BaseModel):
    id: str
    name: str
    provider: str
    account_sid: str
    account_friendly_name: str
    status: str
    has_credentials: bool
    verified_at: datetime | None
    last_error: str
    numbers: int
    created_at: datetime
    updated_at: datetime


class TwilioConnectionList(BaseModel):
    items: list[TwilioConnectionRead]


class TwilioNumberCreate(BaseModel):
    phone_number_id: str = Field(min_length=1, max_length=64)
    number_sid: str | None = Field(default=None, pattern=_NUMBER_SID_PATTERN, max_length=34)


class TwilioNumberRead(BaseModel):
    id: str
    phone_number_id: str
    phone_number: str
    normalized_number: str
    account_sid: str
    number_sid: str
    status: str
    capabilities: dict[str, bool]
    verified_at: datetime | None
    updated_at: datetime


class TwilioNumberList(BaseModel):
    items: list[TwilioNumberRead]
    total: int


class TwilioImportResult(BaseModel):
    connection: TwilioConnectionRead
    imported: int
    updated: int
    skipped: int
    failed: int
    errors: list[str]


class CarrierCredentialEventRead(BaseModel):
    id: str
    connection_id: str
    actor_id: str
    action: str
    detail: str
    created_at: datetime


def _connection_or_404(session: Session, connection_id: str) -> CarrierConnection:
    record = session.get(CarrierConnection, connection_id)
    if record is None or record.provider != "Twilio":
        raise HTTPException(404, "Twilio connection not found")
    return record


def _number_or_404(session: Session, registration_id: str) -> CarrierNumber:
    record = session.get(CarrierNumber, registration_id)
    if record is None:
        raise HTTPException(404, "Twilio number registration not found")
    return record


def _audit(
    session: Session,
    record: CarrierConnection,
    action: str,
    actor_id: str,
    detail: str = "",
) -> None:
    session.add(
        CarrierCredentialEvent(
            id=f"cce_{uuid4().hex}",
            workspace_id=record.workspace_id,
            connection_id=record.id,
            actor_id=actor_id,
            action=action,
            detail=detail[:240],
        )
    )


def _redacted_error(exc: Exception) -> str:
    if isinstance(exc, CarrierAuthenticationError):
        return "Twilio rejected the account credentials"
    if isinstance(exc, CarrierNumberNotOwnedError):
        return "The Twilio account does not own this number"
    if isinstance(exc, CarrierVerificationError):
        return str(exc)[:200]
    logger.warning("Twilio verification failed with an unexpected error type")
    return "Twilio verification failed"


def _read_connection(session: Session, record: CarrierConnection) -> TwilioConnectionRead:
    numbers = session.exec(
        select(CarrierNumber).where(
            CarrierNumber.carrier_connection_id == record.id,
            CarrierNumber.status == "verified",
        )
    ).all()
    return TwilioConnectionRead(
        id=record.id,
        name=record.name,
        provider=record.provider,
        account_sid=record.account_ref,
        account_friendly_name=record.account_friendly_name,
        status=record.status,
        has_credentials=bool(record.credentials_encrypted),
        verified_at=record.verified_at,
        last_error=record.last_error,
        numbers=len(numbers),
        created_at=record.created_at,
        updated_at=record.updated_at,
    )


def _read_number(record: CarrierNumber) -> TwilioNumberRead:
    return TwilioNumberRead(
        id=record.id,
        phone_number_id=record.phone_number_id,
        phone_number=record.normalized_number,
        normalized_number=record.normalized_number,
        account_sid=record.account_sid,
        number_sid=record.number_sid,
        status=record.status,
        capabilities=record.capabilities,
        verified_at=record.verified_at,
        updated_at=record.updated_at,
    )


def _probe_account(record: CarrierConnection, token: str | None = None) -> TwilioAccountInfo:
    if token is None:
        if not record.credentials_encrypted:
            raise CarrierAuthenticationError("Twilio credentials are revoked")
        token = decrypt_secret(record.credentials_encrypted)
    return verify_twilio_account(record.account_ref, token)


def _apply_account_info(record: CarrierConnection, info: TwilioAccountInfo) -> None:
    record.status = "connected"
    record.account_friendly_name = info.friendly_name
    record.verified_at = utcnow()
    record.last_error = ""
    record.updated_at = utcnow()


def _probe_failure(record: CarrierConnection, exc: Exception) -> None:
    record.status = "error"
    record.last_error = _redacted_error(exc)
    record.updated_at = utcnow()


def _find_connection_anywhere(
    session: Session, account_sid: str
) -> CarrierConnection | None:
    """Look across workspaces using the same connection.

    TenantSession scopes ORM selects in memory, so temporarily disabling that
    scope gives a race-safe duplicate check without opening a second database
    session on a shared SQLite test connection.
    """

    workspace_id = getattr(session, "workspace_id", None)
    if hasattr(session, "workspace_id"):
        session.workspace_id = None  # type: ignore[attr-defined]
    try:
        return session.exec(
            select(CarrierConnection).where(
                CarrierConnection.provider == "Twilio",
                CarrierConnection.account_ref == account_sid,
            )
        ).first()
    finally:
        if hasattr(session, "workspace_id"):
            session.workspace_id = workspace_id  # type: ignore[attr-defined]


@router.get("/twilio", response_model=TwilioConnectionList)
def list_twilio_connections(session: WorkspaceSessionDep) -> TwilioConnectionList:
    records = session.exec(
        select(CarrierConnection)
        .where(CarrierConnection.provider == "Twilio")
        .order_by(CarrierConnection.created_at, CarrierConnection.id)
    ).all()
    return TwilioConnectionList(items=[_read_connection(session, row) for row in records])


@router.post("/twilio", response_model=TwilioConnectionRead, status_code=201)
def create_twilio_connection(
    payload: TwilioConnectionCreate,
    session: WorkspaceSessionDep,
    admin: AdminDep,
) -> TwilioConnectionRead:
    account_sid = payload.account_sid.strip().upper()
    if not valid_twilio_account_sid(account_sid):
        raise HTTPException(422, "Twilio account SID is invalid")
    existing = _find_connection_anywhere(session, account_sid)
    if existing is not None:
        if existing.status == "revoked" and existing.workspace_id == getattr(
            session, "workspace_id", None
        ):
            # Reclaim this workspace's own revoked row so the account can be
            # registered again instead of being locked out forever.
            session.delete(existing)
            session.flush()
        else:
            raise HTTPException(409, "This Twilio account is already registered")
    try:
        encrypted = encrypt_secret(payload.auth_token.get_secret_value())
    except RuntimeError as exc:
        raise HTTPException(503, "Credential encryption is not configured") from exc
    record = CarrierConnection(
        id=f"cc_{uuid4().hex}",
        provider="Twilio",
        name=payload.name.strip(),
        account_ref=account_sid,
        credentials_encrypted=encrypted,
        status="untested",
        created_by=admin.user.id,
    )
    session.add(record)
    _audit(session, record, "created", admin.user.id)
    try:
        info = _probe_account(record)
    except (CarrierAuthenticationError, CarrierVerificationError) as exc:
        _probe_failure(record, exc)
        _audit(session, record, "verification_failed", admin.user.id, record.last_error)
    else:
        _apply_account_info(record, info)
        _audit(session, record, "verified", admin.user.id)
    session.add(record)
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(409, "This Twilio account is already registered") from exc
    session.refresh(record)
    return _read_connection(session, record)


@router.patch("/twilio/{connection_id}", response_model=TwilioConnectionRead)
def update_twilio_connection(
    connection_id: str,
    payload: TwilioConnectionUpdate,
    session: WorkspaceSessionDep,
    admin: AdminDep,
) -> TwilioConnectionRead:
    record = _connection_or_404(session, connection_id)
    record.name = payload.name.strip()
    record.updated_at = utcnow()
    _audit(session, record, "renamed", admin.user.id)
    session.add(record)
    session.commit()
    session.refresh(record)
    return _read_connection(session, record)


@router.post("/twilio/{connection_id}/test", response_model=TwilioConnectionRead)
def test_twilio_connection(
    connection_id: str,
    session: WorkspaceSessionDep,
    admin: AdminDep,
) -> TwilioConnectionRead:
    record = _connection_or_404(session, connection_id)
    try:
        info = _probe_account(record)
    except (CarrierAuthenticationError, CarrierVerificationError) as exc:
        _probe_failure(record, exc)
        _audit(session, record, "verification_failed", admin.user.id, record.last_error)
    else:
        _apply_account_info(record, info)
        _audit(session, record, "verified", admin.user.id)
    session.add(record)
    session.commit()
    session.refresh(record)
    return _read_connection(session, record)


@router.post("/twilio/{connection_id}/rotate", response_model=TwilioConnectionRead)
def rotate_twilio_connection(
    connection_id: str,
    payload: TwilioConnectionRotate,
    session: WorkspaceSessionDep,
    admin: AdminDep,
) -> TwilioConnectionRead:
    record = _connection_or_404(session, connection_id)
    if record.status == "revoked":
        raise HTTPException(409, "Create a new Twilio connection after revocation")
    try:
        record.credentials_encrypted = encrypt_secret(
            payload.auth_token.get_secret_value()
        )
    except RuntimeError as exc:
        raise HTTPException(503, "Credential encryption is not configured") from exc
    record.status = "untested"
    record.last_error = ""
    record.updated_at = utcnow()
    _audit(session, record, "rotated", admin.user.id)
    try:
        info = _probe_account(record)
    except (CarrierAuthenticationError, CarrierVerificationError) as exc:
        _probe_failure(record, exc)
        _audit(session, record, "verification_failed", admin.user.id, record.last_error)
    else:
        _apply_account_info(record, info)
        _audit(session, record, "verified", admin.user.id)
    session.add(record)
    session.commit()
    session.refresh(record)
    return _read_connection(session, record)


@router.post("/twilio/{connection_id}/revoke", response_model=TwilioConnectionRead)
def revoke_twilio_connection(
    connection_id: str,
    session: WorkspaceSessionDep,
    admin: AdminDep,
) -> TwilioConnectionRead:
    record = _connection_or_404(session, connection_id)
    record.credentials_encrypted = ""
    record.status = "revoked"
    record.last_error = ""
    record.updated_at = utcnow()
    numbers = session.exec(
        select(CarrierNumber).where(CarrierNumber.carrier_connection_id == record.id)
    ).all()
    for registration in numbers:
        registration.status = "revoked"
        registration.updated_at = utcnow()
        session.add(registration)
    _audit(session, record, "revoked", admin.user.id)
    session.add(record)
    session.commit()
    session.refresh(record)
    return _read_connection(session, record)


@router.get("/twilio/{connection_id}/numbers", response_model=TwilioNumberList)
def list_twilio_numbers(
    connection_id: str, session: WorkspaceSessionDep
) -> TwilioNumberList:
    _connection_or_404(session, connection_id)
    records = session.exec(
        select(CarrierNumber)
        .where(CarrierNumber.carrier_connection_id == connection_id)
        .order_by(CarrierNumber.created_at, CarrierNumber.id)
    ).all()
    return TwilioNumberList(
        items=[_read_number(row) for row in records], total=len(records)
    )


def _verify_and_upsert_number(
    session: Session,
    record: CarrierConnection,
    number: PhoneNumber,
    *,
    number_sid: str | None,
    token: str,
) -> tuple[CarrierNumber, bool]:
    normalized = normalize_phone(number.number)
    if not normalized:
        raise CarrierVerificationError("Phone number is invalid")
    info = verify_twilio_number(
        record.account_ref,
        token,
        number_sid=number_sid,
        phone_number=number.number,
    )
    existing = session.exec(
        select(CarrierNumber).where(
            CarrierNumber.phone_number_id == number.id,
            CarrierNumber.provider == "Twilio",
        )
    ).first()
    conflict = session.exec(
        select(CarrierNumber).where(
            CarrierNumber.provider == "Twilio",
            CarrierNumber.normalized_number == info.normalized_number,
            CarrierNumber.status == "verified",
        )
    ).first()
    if conflict is not None and (existing is None or conflict.id != existing.id):
        raise HTTPException(409, "This phone number is already verified for another record")
    created = existing is None
    registration = existing or CarrierNumber(
        id=f"cn_{uuid4().hex}",
        phone_number_id=number.id,
        carrier_connection_id=record.id,
        provider="Twilio",
        account_sid=record.account_ref,
        number_sid=info.number_sid,
        normalized_number=info.normalized_number,
        status="verified",
        capabilities=info.capabilities,
        verified_at=utcnow(),
    )
    registration.carrier_connection_id = record.id
    registration.account_sid = record.account_ref
    registration.number_sid = info.number_sid
    registration.normalized_number = info.normalized_number
    registration.status = "verified"
    registration.capabilities = info.capabilities
    registration.verified_at = utcnow()
    registration.updated_at = utcnow()
    session.add(registration)
    return registration, created


@router.post(
    "/twilio/{connection_id}/numbers",
    response_model=TwilioNumberRead,
    status_code=201,
)
def register_twilio_number(
    connection_id: str,
    payload: TwilioNumberCreate,
    session: WorkspaceSessionDep,
    admin: AdminDep,
) -> TwilioNumberRead:
    record = _connection_or_404(session, connection_id)
    if record.status == "revoked" or not record.credentials_encrypted:
        raise HTTPException(409, "Rotate Twilio credentials before verifying numbers")
    number = session.get(PhoneNumber, payload.phone_number_id)
    if number is None:
        raise HTTPException(404, "Phone number not found")
    if number.provider != "Twilio":
        raise HTTPException(422, "Only Twilio numbers can be registered to a Twilio account")
    try:
        token = decrypt_secret(record.credentials_encrypted)
        registration, created = _verify_and_upsert_number(
            session, record, number, number_sid=payload.number_sid, token=token
        )
        session.commit()
    except CarrierNumberNotOwnedError as exc:
        session.rollback()
        raise HTTPException(409, "The Twilio account does not own this number") from exc
    except CarrierAuthenticationError as exc:
        session.rollback()
        raise HTTPException(409, "Twilio rejected the account credentials") from exc
    except CarrierVerificationError as exc:
        session.rollback()
        raise HTTPException(502, _redacted_error(exc)) from exc
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(409, "This Twilio number is already registered") from exc
    session.refresh(registration)
    _audit(
        session,
        record,
        "number_verified" if created else "number_reverified",
        admin.user.id,
        f"phone_number_id={number.id}",
    )
    session.commit()
    return _read_number(registration)


@router.post(
    "/twilio/{connection_id}/numbers/{registration_id}/verify",
    response_model=TwilioNumberRead,
)
def verify_registered_number(
    connection_id: str,
    registration_id: str,
    session: WorkspaceSessionDep,
    admin: AdminDep,
) -> TwilioNumberRead:
    record = _connection_or_404(session, connection_id)
    registration = _number_or_404(session, registration_id)
    if registration.carrier_connection_id != record.id:
        raise HTTPException(404, "Twilio number registration not found")
    if record.status == "revoked" or not record.credentials_encrypted:
        raise HTTPException(409, "Twilio credentials are revoked")
    number = session.get(PhoneNumber, registration.phone_number_id)
    if number is None:
        raise HTTPException(409, "The linked phone number no longer exists")
    try:
        token = decrypt_secret(record.credentials_encrypted)
        updated, _ = _verify_and_upsert_number(
            session,
            record,
            number,
            number_sid=registration.number_sid,
            token=token,
        )
        session.commit()
    except CarrierNumberNotOwnedError as exc:
        session.rollback()
        registration = _number_or_404(session, registration_id)
        registration.status = "revoked"
        registration.updated_at = utcnow()
        session.add(registration)
        session.commit()
        raise HTTPException(409, "The Twilio account no longer owns this number") from exc
    except (CarrierAuthenticationError, CarrierVerificationError) as exc:
        session.rollback()
        raise HTTPException(502, _redacted_error(exc)) from exc
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(409, "This Twilio number conflicts with another registration") from exc
    session.refresh(updated)
    _audit(
        session,
        record,
        "number_reverified",
        admin.user.id,
        f"phone_number_id={number.id}",
    )
    session.commit()
    return _read_number(updated)


@router.post(
    "/twilio/{connection_id}/numbers/{registration_id}/revoke",
    response_model=TwilioNumberRead,
)
def revoke_registered_number(
    connection_id: str,
    registration_id: str,
    session: WorkspaceSessionDep,
    admin: AdminDep,
) -> TwilioNumberRead:
    record = _connection_or_404(session, connection_id)
    registration = _number_or_404(session, registration_id)
    if registration.carrier_connection_id != record.id:
        raise HTTPException(404, "Twilio number registration not found")
    registration.status = "revoked"
    registration.updated_at = utcnow()
    _audit(
        session,
        record,
        "number_revoked",
        admin.user.id,
        f"phone_number_id={registration.phone_number_id}",
    )
    session.add(registration)
    session.commit()
    session.refresh(registration)
    return _read_number(registration)


@router.post("/twilio/import-installation", response_model=TwilioImportResult)
def import_installation_twilio(
    session: WorkspaceSessionDep, admin: AdminDep
) -> TwilioImportResult:
    """Controlled migration from installation-level Twilio credentials.

    Only existing Twilio number records in this workspace whose configured
    account SID matches the installation account are considered. Ownership is
    still verified through Twilio; nothing is trusted from the number record.
    """

    settings = get_settings()
    if not settings.allow_installation_twilio or not settings.twilio_configured:
        raise HTTPException(
            409,
            "Installation-level Twilio import is disabled or not configured",
        )
    account_sid = settings.twilio_account_sid.strip().upper()
    if not valid_twilio_account_sid(account_sid):
        raise HTTPException(409, "Installation-level Twilio account SID is invalid")
    try:
        info = verify_twilio_account(account_sid, settings.twilio_auth_token)
    except CarrierAuthenticationError as exc:
        raise HTTPException(409, "Twilio rejected the installation credentials") from exc
    except CarrierVerificationError as exc:
        raise HTTPException(502, _redacted_error(exc)) from exc

    existing = session.exec(
        select(CarrierConnection).where(
            CarrierConnection.provider == "Twilio",
            CarrierConnection.account_ref == account_sid,
        )
    ).first()
    foreign = _find_connection_anywhere(session, account_sid)
    if existing is None and foreign is not None:
        raise HTTPException(409, "This Twilio account is already registered")
    if existing is None:
        existing = CarrierConnection(
            id=f"cc_{uuid4().hex}",
            provider="Twilio",
            name=info.friendly_name or "Imported Twilio account",
            account_ref=account_sid,
            credentials_encrypted=encrypt_secret(settings.twilio_auth_token),
            status="connected",
            account_friendly_name=info.friendly_name,
            verified_at=utcnow(),
            created_by=admin.user.id,
        )
        session.add(existing)
        _audit(session, existing, "imported", admin.user.id)
        session.flush()
    else:
        existing.credentials_encrypted = encrypt_secret(settings.twilio_auth_token)
        _apply_account_info(existing, info)
        _audit(session, existing, "reimported", admin.user.id)
        session.add(existing)
        session.flush()

    numbers = session.exec(
        select(PhoneNumber)
        .where(PhoneNumber.provider == "Twilio")
        .order_by(PhoneNumber.id)
    ).all()
    imported = updated = skipped = failed = 0
    errors: list[str] = []
    for number in numbers:
        configured_account = str(number.carrier_config.get("account_sid", "")).strip()
        if configured_account and configured_account.lower() != account_sid.lower():
            skipped += 1
            continue
        try:
            registration, created = _verify_and_upsert_number(
                session,
                existing,
                number,
                number_sid=None,
                token=settings.twilio_auth_token,
            )
            session.flush()
        except HTTPException as exc:
            session.rollback()
            failed += 1
            errors.append(f"{number.id}: {exc.detail}")
            existing = session.get(CarrierConnection, existing.id)
            if existing is None:
                raise HTTPException(409, "Twilio connection import was rolled back") from exc
            continue
        except CarrierNumberNotOwnedError:
            session.rollback()
            failed += 1
            errors.append(f"{number.id}: the Twilio account does not own this number")
            existing = session.get(CarrierConnection, existing.id)
            if existing is None:
                raise HTTPException(
                    409, "Twilio connection import was rolled back"
                ) from None
            continue
        except CarrierAuthenticationError as exc:
            session.rollback()
            raise HTTPException(409, "Twilio rejected the installation credentials") from exc
        except CarrierVerificationError:
            session.rollback()
            failed += 1
            errors.append(f"{number.id}: Twilio verification failed")
            existing = session.get(CarrierConnection, existing.id)
            if existing is None:
                raise HTTPException(
                    409, "Twilio connection import was rolled back"
                ) from None
            continue
        except IntegrityError:
            session.rollback()
            failed += 1
            errors.append(f"{number.id}: number is already verified elsewhere")
            existing = session.get(CarrierConnection, existing.id)
            if existing is None:
                raise HTTPException(
                    409, "Twilio connection import was rolled back"
                ) from None
            continue
        session.commit()
        if created:
            imported += 1
        else:
            updated += 1

    session.refresh(existing)
    return TwilioImportResult(
        connection=_read_connection(session, existing),
        imported=imported,
        updated=updated,
        skipped=skipped,
        failed=failed,
        errors=errors,
    )


@router.get(
    "/twilio/{connection_id}/events",
    response_model=list[CarrierCredentialEventRead],
)
def list_twilio_events(
    connection_id: str,
    session: WorkspaceSessionDep,
    admin: AdminDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
) -> list[CarrierCredentialEventRead]:
    _connection_or_404(session, connection_id)
    rows = session.exec(
        select(CarrierCredentialEvent)
        .where(CarrierCredentialEvent.connection_id == connection_id)
        .order_by(CarrierCredentialEvent.created_at.desc())
        .limit(limit)
    ).all()
    return [CarrierCredentialEventRead(**row.model_dump()) for row in rows]
