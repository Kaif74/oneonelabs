import base64
import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlmodel import Session, select

from app.core.config import get_settings
from app.models import (
    ApiKey,
    AuthSession,
    Invitation,
    PasswordReset,
    User,
    Workspace,
    WorkspaceMember,
    utcnow,
)
from app.security import validate_password

SESSION_COOKIE = "oneone_session"
SESSION_PREFIX = "oneone_sess_"
API_KEY_PREFIX = "oneone_sk_"
INVITE_PREFIX = "oneone_inv_"
RESET_PREFIX = "oneone_rst_"

ROLE_RANK = {"viewer": 1, "member": 2, "admin": 3, "owner": 4}
ROLES = tuple(ROLE_RANK)
_SLUG_STRIP = re.compile(r"[^a-z0-9]+")


@dataclass
class Principal:
    user: User
    workspace: Workspace
    role: str
    session_id: str | None = None
    api_key_id: str | None = None
    key_type: str = "session"
    scopes: frozenset[str] = frozenset()

    @property
    def is_admin(self) -> bool:
        return ROLE_RANK.get(self.role, 0) >= ROLE_RANK["admin"]

    @property
    def is_api_key(self) -> bool:
        return self.api_key_id is not None

    @property
    def is_scoped_key(self) -> bool:
        return self.key_type == "scoped"

    def has_scope(self, scope: str) -> bool:
        return scope in self.scopes


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return "scrypt${}${}".format(
        base64.b64encode(salt).decode("ascii"),
        base64.b64encode(digest).decode("ascii"),
    )


def verify_password(password: str, encoded: str) -> bool:
    try:
        scheme, salt_b64, digest_b64 = encoded.split("$")
        if scheme != "scrypt":
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(digest_b64)
        actual = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def normalize_email(email: str) -> str:
    return email.strip().lower()


def as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def slugify(value: str) -> str:
    slug = _SLUG_STRIP.sub("-", value.lower()).strip("-")
    return slug[:100] or f"workspace-{uuid4().hex}"


def unique_workspace_slug(session: Session, base: str) -> str:
    slug = slugify(base)
    index = 2
    while session.exec(select(Workspace).where(Workspace.slug == slug)).first():
        slug = f"{slugify(base)[: 100 - len(str(index)) - 1]}-{index}"
        index += 1
    return slug


def create_workspace(
    session: Session,
    name: str,
    owner: User,
    *,
    plan: str = "pro",
    commit: bool = True,
) -> tuple[Workspace, WorkspaceMember]:
    workspace = Workspace(
        id=f"ws_{uuid4().hex}",
        name=name.strip()[:120] or "Workspace",
        slug=unique_workspace_slug(session, name),
        plan=plan,
    )
    membership = WorkspaceMember(
        id=f"wsm_{uuid4().hex}",
        workspace_id=workspace.id,
        user_id=owner.id,
        role="owner",
    )
    session.add(workspace)
    session.add(membership)
    if commit:
        session.commit()
    else:
        session.flush()
    session.refresh(workspace)
    session.refresh(membership)
    return workspace, membership


def create_auth_session(
    session: Session,
    user: User,
    workspace: Workspace,
    *,
    ttl_days: int | None = None,
    commit: bool = True,
) -> tuple[str, AuthSession]:
    settings = get_settings()
    token = f"{SESSION_PREFIX}{secrets.token_urlsafe(32)}"
    record = AuthSession(
        id=f"sess_{uuid4().hex}",
        user_id=user.id,
        workspace_id=workspace.id,
        token_hash=token_hash(token),
        expires_at=utcnow()
        + timedelta(days=ttl_days if ttl_days is not None else settings.session_ttl_days),
    )
    session.add(record)
    if commit:
        session.commit()
    else:
        session.flush()
    session.refresh(record)
    return token, record


def resolve_token(session: Session, token: str) -> Principal | None:
    if token.startswith(API_KEY_PREFIX):
        return _resolve_api_key(session, token)
    record = session.exec(
        select(AuthSession).where(AuthSession.token_hash == token_hash(token))
    ).first()
    if record is None or as_utc(record.expires_at) <= utcnow():
        return None
    user = session.get(User, record.user_id)
    workspace = session.get(Workspace, record.workspace_id)
    if user is None or workspace is None:
        return None
    membership = _membership(session, workspace.id, user.id)
    if membership is None:
        return None
    record.last_seen_at = utcnow()
    session.add(record)
    session.commit()
    return Principal(
        user=user,
        workspace=workspace,
        role=membership.role,
        session_id=record.id,
    )


def _resolve_api_key(session: Session, token: str) -> Principal | None:
    key = session.exec(
        select(ApiKey).where(
            ApiKey.key_hash == token_hash(token),
            ApiKey.revoked_at.is_(None),
        )
    ).first()
    if key is None:
        return None
    if key.expires_at is not None and as_utc(key.expires_at) <= utcnow():
        return None
    workspace = session.get(Workspace, key.workspace_id)
    if workspace is None:
        return None
    key_type = key.key_type or "role"
    # A scoped key carries its own authority (``scopes``) and workspace. A
    # stand-in member is still resolved so audit fields have a stable owner,
    # but its role never grants the scoped key any authority.
    owner = session.exec(
        select(WorkspaceMember)
        .where(
            WorkspaceMember.workspace_id == workspace.id,
            WorkspaceMember.role.in_(["owner", "admin"]),
        )
        .order_by(WorkspaceMember.created_at)
    ).first()
    if owner is None:
        owner = session.exec(
            select(WorkspaceMember)
            .where(WorkspaceMember.workspace_id == workspace.id)
            .order_by(WorkspaceMember.created_at)
        ).first()
    if owner is None:
        return None
    key.last_used_at = utcnow()
    session.add(key)
    session.commit()
    user = session.get(User, owner.user_id)
    if user is None:
        return None
    return Principal(
        user=user,
        workspace=workspace,
        role="scoped" if key_type == "scoped" else key.role,
        api_key_id=key.id,
        key_type=key_type,
        scopes=frozenset(key.scopes or []),
    )


def _membership(session: Session, workspace_id: str, user_id: str) -> WorkspaceMember | None:
    return session.exec(
        select(WorkspaceMember).where(
            WorkspaceMember.workspace_id == workspace_id,
            WorkspaceMember.user_id == user_id,
        )
    ).first()


def memberships_for_user(session: Session, user_id: str) -> list[tuple[Workspace, str]]:
    rows = session.exec(
        select(WorkspaceMember)
        .where(WorkspaceMember.user_id == user_id)
        .order_by(WorkspaceMember.created_at)
    ).all()
    result: list[tuple[Workspace, str]] = []
    for row in rows:
        workspace = session.get(Workspace, row.workspace_id)
        if workspace is not None:
            result.append((workspace, row.role))
    return result


def bootstrap_owner(session: Session) -> User | None:
    """Create the first owner from environment variables when the DB is empty."""
    settings = get_settings()
    if not settings.bootstrap_configured:
        return None
    existing = session.exec(select(User)).first()
    if existing is not None:
        return existing
    validate_password(settings.bootstrap_password)
    email = normalize_email(settings.bootstrap_email)
    workspace = Workspace(
        id=f"ws_{uuid4().hex}",
        name=settings.bootstrap_workspace_name.strip()[:120] or "Workspace",
        slug=unique_workspace_slug(session, settings.bootstrap_workspace_name),
        plan="pro",
    )
    user = User(
        id=f"usr_{uuid4().hex}",
        email=email,
        name=email.split("@")[0].replace(".", " ").title()[:120],
        password_hash=hash_password(settings.bootstrap_password),
        avatar_color="blue",
    )
    session.add(workspace)
    session.add(user)
    session.flush()
    session.refresh(workspace)
    session.refresh(user)
    session.add(
        WorkspaceMember(
            id=f"wsm_{uuid4().hex}",
            workspace_id=workspace.id,
            user_id=user.id,
            role="owner",
        )
    )
    session.commit()
    return user


def create_invitation(
    session: Session,
    workspace_id: str,
    email: str,
    role: str,
    invited_by: str,
) -> tuple[str, Invitation]:
    settings = get_settings()
    token = f"{INVITE_PREFIX}{secrets.token_urlsafe(32)}"
    record = Invitation(
        id=f"inv_{uuid4().hex}",
        workspace_id=workspace_id,
        email=normalize_email(email),
        role=role,
        token_hash=token_hash(token),
        invited_by=invited_by,
        expires_at=utcnow() + timedelta(hours=settings.invite_ttl_hours),
    )
    session.add(record)
    session.commit()
    session.refresh(record)
    return token, record


def accept_invitation(
    session: Session, token: str, name: str, password: str
) -> tuple[User, Workspace, WorkspaceMember]:
    record = session.exec(
        select(Invitation).where(Invitation.token_hash == token_hash(token))
    ).first()
    if record is None or record.accepted_at is not None or as_utc(record.expires_at) <= utcnow():
        raise ValueError("This invitation is invalid or has expired")
    existing = session.exec(select(User).where(User.email == record.email)).first()
    if existing is not None:
        raise ValueError("An account with this email already exists. Sign in instead.")
    validate_password(password)
    user = User(
        id=f"usr_{uuid4().hex}",
        email=record.email,
        name=name.strip()[:120] or record.email.split("@")[0].title(),
        password_hash=hash_password(password),
        avatar_color="violet",
    )
    workspace = session.get(Workspace, record.workspace_id)
    if workspace is None:
        raise ValueError("This invitation is no longer valid")
    membership = WorkspaceMember(
        id=f"wsm_{uuid4().hex}",
        workspace_id=workspace.id,
        user_id=user.id,
        role=record.role,
    )
    record.accepted_at = utcnow()
    session.add(user)
    session.add(membership)
    session.add(record)
    session.commit()
    session.refresh(user)
    session.refresh(membership)
    return user, workspace, membership


def create_password_reset(session: Session, user: User) -> tuple[str, PasswordReset]:
    settings = get_settings()
    token = f"{RESET_PREFIX}{secrets.token_urlsafe(32)}"
    # Only one reset link may be live per account.
    existing = session.exec(
        select(PasswordReset).where(
            PasswordReset.user_id == user.id,
            PasswordReset.used_at.is_(None),
        )
    ).all()
    for record in existing:
        session.delete(record)
    reset = PasswordReset(
        id=f"rst_{uuid4().hex}",
        user_id=user.id,
        token_hash=token_hash(token),
        expires_at=utcnow() + timedelta(minutes=settings.password_reset_ttl_minutes),
    )
    session.add(reset)
    session.commit()
    session.refresh(reset)
    return token, reset


def reset_password(session: Session, token: str, new_password: str) -> User:
    record = session.exec(
        select(PasswordReset).where(PasswordReset.token_hash == token_hash(token))
    ).first()
    if record is None or record.used_at is not None or as_utc(record.expires_at) <= utcnow():
        raise ValueError("This password reset link is invalid or has expired")
    user = session.get(User, record.user_id)
    if user is None:
        raise ValueError("This password reset link is no longer valid")
    validate_password(new_password)
    user.password_hash = hash_password(new_password)
    user.updated_at = utcnow()
    record.used_at = utcnow()
    session.add(user)
    session.add(record)
    # A password reset signs out every existing session for the account.
    sessions = session.exec(select(AuthSession).where(AuthSession.user_id == user.id)).all()
    for auth_session in sessions:
        session.delete(auth_session)
    session.commit()
    session.refresh(user)
    return user


def change_password(session: Session, user: User, current: str, new: str) -> None:
    if not verify_password(current, user.password_hash):
        raise ValueError("Current password is incorrect")
    validate_password(new)
    user.password_hash = hash_password(new)
    user.updated_at = utcnow()
    session.add(user)
    # Revoke every other session after a credential change.
    sessions = session.exec(select(AuthSession).where(AuthSession.user_id == user.id)).all()
    for record in sessions:
        session.delete(record)
    session.commit()


def create_api_key(
    session: Session,
    workspace_id: str,
    name: str,
    role: str = "admin",
    *,
    scopes: list[str] | None = None,
    ttl_days: int | None = None,
) -> tuple[str, ApiKey]:
    """Create a developer API key.

    ``scopes=None`` creates a legacy role-based key. Passing a scope list (even
    an empty one) creates a scoped key whose authority comes from the scopes and
    whose workspace is this key's own.
    """
    key_type = "role" if scopes is None else "scoped"
    if key_type == "role" and role not in ROLES:
        raise ValueError("Unknown role")
    scope_list = [scope for scope in (scopes or [])]
    if key_type == "scoped" and not scope_list:
        raise ValueError("A scoped key needs at least one scope")
    secret = f"{API_KEY_PREFIX}{secrets.token_urlsafe(24)}"
    record = ApiKey(
        id=f"key_{uuid4().hex}",
        workspace_id=workspace_id,
        name=name.strip()[:120] or "API key",
        prefix=secret[:16],
        key_hash=token_hash(secret),
        role="scoped" if key_type == "scoped" else role,
        key_type=key_type,
        scopes=scope_list,
        expires_at=(
            utcnow() + timedelta(days=ttl_days)
            if key_type == "scoped" and ttl_days is not None
            else None
        ),
    )
    session.add(record)
    session.commit()
    session.refresh(record)
    return secret, record
