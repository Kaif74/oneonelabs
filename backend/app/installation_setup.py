"""First-owner installation setup codes and the durable administrator binding.

A host operator runs :mod:`app.installation_cli` after migrations to issue a
one-time code for an existing account. The code is bound to that account's
immutable ``users.id`` and only its SHA-256 digest is stored. Claiming the code
consumes it and writes the singleton installation-administrator row in one
transaction, so concurrent submissions produce exactly one success.

Setup codes are deliberately independent of workspace roles. The claim does
confirm that the account owns the workspace it selects, but the persisted
authority is deployment-wide, matching license state and the installation
identity.
"""

from __future__ import annotations

import hashlib
import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.auth import normalize_email
from app.core.config import Settings, get_settings
from app.models import (
    AuthSession,
    InstallationAdministrator,
    InstallationSetupCode,
    User,
    Workspace,
    WorkspaceMember,
)

SETUP_CODE_PREFIX = "oneone_setup_"
ADMINISTRATOR_ROW_KEY = "installation"


class SetupError(Exception):
    """Stable setup failure carrying an HTTP status and machine code."""

    def __init__(self, code: str, message: str, status_code: int = 400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _now_or_default(now: datetime | None) -> datetime:
    return _as_utc(now) or datetime.now(UTC)


def hash_setup_code(code: str) -> str:
    return hashlib.sha256(code.strip().encode("utf-8")).hexdigest()


def get_installation_administrator(
    session: Session,
) -> InstallationAdministrator | None:
    return session.get(InstallationAdministrator, ADMINISTRATOR_ROW_KEY)


def get_pending_setup_code(
    session: Session,
    user_id: str,
    *,
    now: datetime | None = None,
) -> InstallationSetupCode | None:
    """Return the current unconsumed, unexpired code metadata for an account."""

    current = _now_or_default(now)
    return session.exec(
        select(InstallationSetupCode)
        .where(
            InstallationSetupCode.user_id == user_id,
            InstallationSetupCode.consumed_at.is_(None),
            InstallationSetupCode.expires_at > current,
        )
        .order_by(InstallationSetupCode.created_at.desc())
    ).first()


def owned_workspaces(session: Session, user_id: str) -> list[tuple[Workspace, str]]:
    """Return workspaces the account owns, for the setup page selector."""

    rows = session.exec(
        select(WorkspaceMember, Workspace)
        .join(Workspace, WorkspaceMember.workspace_id == Workspace.id)
        .where(
            WorkspaceMember.user_id == user_id,
            WorkspaceMember.role == "owner",
        )
        .order_by(WorkspaceMember.created_at)
    ).all()
    return [(workspace, membership.role) for membership, workspace in rows]


def issue_setup_code(
    session: Session,
    *,
    email: str,
    ttl_minutes: int | None = None,
    now: datetime | None = None,
    settings: Settings | None = None,
) -> tuple[str, InstallationSetupCode]:
    """Issue a replacement setup code, invalidating the outstanding one.

    The plaintext code is returned exactly once. Callers must not log it or put
    it in an API response.
    """

    current_settings = settings or get_settings()
    issued_at = _now_or_default(now)
    # Lock the account even when it has no pending code. PostgreSQL's NO KEY
    # UPDATE lock allows the foreign-key checks of a simultaneous claim.
    user_id = session.exec(
        select(User.id).where(User.email == normalize_email(email)).with_for_update(key_share=True)
    ).first()
    if user_id is None:
        raise SetupError(
            "user_not_found",
            "No account exists with that email address. Register or sign in first.",
            404,
        )

    ttl = (
        ttl_minutes
        if ttl_minutes is not None
        else current_settings.installation_setup_code_ttl_minutes
    )
    if ttl < 1:
        raise SetupError("invalid_ttl", "The setup code lifetime must be positive", 422)

    # On SQLite this write serializes issuers before either inserts its replacement.
    session.execute(
        delete(InstallationSetupCode).where(
            InstallationSetupCode.user_id == user_id,
            InstallationSetupCode.consumed_at.is_(None),
        )
    )

    token = f"{SETUP_CODE_PREFIX}{secrets.token_urlsafe(32)}"
    record = InstallationSetupCode(
        id=f"setup_{secrets.token_hex(16)}",
        user_id=user_id,
        code_hash=hash_setup_code(token),
        expires_at=issued_at + timedelta(minutes=ttl),
        created_at=issued_at,
    )
    session.add(record)
    session.flush()
    # A subsequent issuance can delete this row as soon as we commit.
    session.expunge(record)
    session.commit()
    return token, record


def claim_setup_code(
    session: Session,
    *,
    code: str,
    user_id: str,
    workspace_id: str,
    auth_session_id: str | None = None,
    now: datetime | None = None,
) -> InstallationAdministrator:
    """Consume a setup code and persist the installation administrator.

    The code row is consumed with a conditional ``UPDATE`` so exactly one
    concurrent claim can succeed. The administrator insert and the consumption
    commit together; any failure rolls both back.
    """

    claimed_at = _now_or_default(now)
    normalized = code.strip()
    if not normalized.startswith(SETUP_CODE_PREFIX) or len(normalized) < 32:
        raise SetupError("invalid_code", "The setup code is not valid", 400)

    membership = session.exec(
        select(WorkspaceMember).where(
            WorkspaceMember.workspace_id == workspace_id,
            WorkspaceMember.user_id == user_id,
        )
    ).first()
    if membership is None or membership.role != "owner":
        raise SetupError(
            "workspace_not_owned",
            "The selected workspace must be owned by this account",
            403,
        )

    record = session.exec(
        select(InstallationSetupCode).where(
            InstallationSetupCode.code_hash == hash_setup_code(normalized)
        )
    ).first()
    # A wrong-account code is indistinguishable from an unknown code so the
    # endpoint does not confirm that a code exists for another account.
    if record is None or record.user_id != user_id:
        raise SetupError(
            "invalid_code",
            "The setup code is not valid for this account",
            403,
        )
    if record.consumed_at is not None:
        raise SetupError("code_used", "This setup code has already been used", 409)
    if (_as_utc(record.expires_at) or claimed_at) <= claimed_at:
        raise SetupError("code_expired", "This setup code has expired", 410)

    existing = get_installation_administrator(session)
    if existing is not None:
        raise SetupError(
            "already_configured",
            "An installation administrator is already configured",
            409,
        )

    consumed = session.execute(
        update(InstallationSetupCode)
        .where(
            InstallationSetupCode.id == record.id,
            InstallationSetupCode.consumed_at.is_(None),
            InstallationSetupCode.expires_at > claimed_at,
        )
        .values(consumed_at=claimed_at)
        .execution_options(synchronize_session=False)
    )
    if consumed.rowcount != 1:
        session.rollback()
        raise SetupError("code_used", "This setup code has already been used", 409)

    if auth_session_id is not None:
        switched = session.execute(
            update(AuthSession)
            .where(
                AuthSession.id == auth_session_id,
                AuthSession.user_id == user_id,
                AuthSession.expires_at > claimed_at,
            )
            .values(workspace_id=workspace_id, last_seen_at=claimed_at)
            .execution_options(synchronize_session=False)
        )
        if switched.rowcount != 1:
            session.rollback()
            raise SetupError("session_expired", "Sign in again before claiming setup", 401)

    administrator = InstallationAdministrator(
        id=ADMINISTRATOR_ROW_KEY,
        user_id=user_id,
        setup_code_id=record.id,
        claimed_at=claimed_at,
        created_at=claimed_at,
        updated_at=claimed_at,
    )
    session.add(administrator)
    try:
        session.commit()
    except IntegrityError:
        # A concurrent claim inserted the singleton first. Roll back so the
        # code consumption above is not left behind.
        session.rollback()
        raise SetupError(
            "already_configured",
            "An installation administrator is already configured",
            409,
        ) from None
    session.refresh(administrator)
    return administrator


def clear_installation_administrator(
    session: Session,
    *,
    invalidate_codes: bool = True,
) -> tuple[bool, int]:
    """Unbind the installation administrator for host-assisted recovery.

    This is the trusted-host recovery path: the operator removes the durable
    binding (and, by default, any outstanding setup codes) and then issues a
    fresh code for the recovered account. Returns ``(binding_removed,
    codes_invalidated)``.
    """

    administrator = get_installation_administrator(session)
    removed = administrator is not None
    if administrator is not None:
        session.delete(administrator)

    invalidated = 0
    if invalidate_codes:
        outstanding = session.exec(
            select(InstallationSetupCode).where(
                InstallationSetupCode.consumed_at.is_(None)
            )
        ).all()
        for row in outstanding:
            session.delete(row)
        invalidated = len(outstanding)

    session.commit()
    return removed, invalidated


__all__ = [
    "ADMINISTRATOR_ROW_KEY",
    "SETUP_CODE_PREFIX",
    "SetupError",
    "claim_setup_code",
    "clear_installation_administrator",
    "get_installation_administrator",
    "get_pending_setup_code",
    "hash_setup_code",
    "issue_setup_code",
    "owned_workspaces",
]
