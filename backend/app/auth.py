import base64
import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlmodel import Session, select

from app.models import (
    ApiKey,
    AuthSession,
    User,
    Workspace,
    WorkspaceMember,
    utcnow,
)

DEMO_WORKSPACE_ID = "ws_demo"
DEMO_USER_ID = "usr_inni"
DEMO_EMAIL = "inni@oneonelabs.dev"
DEMO_PASSWORD = "oneone-demo"
DEMO_WORKSPACE_NAME = "Inni's workspace"
ACME_WORKSPACE_ID = "ws_acme"
ACME_USER_ID = "usr_maya"
ACME_EMAIL = "maya@acme.com"
VIEWER_USER_ID = "usr_viewer"
VIEWER_EMAIL = "viewer@oneonelabs.dev"

SESSION_COOKIE = "oneone_session"
SESSION_PREFIX = "oneone_sess_"
API_KEY_PREFIX = "oneone_sk_"
SESSION_TTL_DAYS = 30

ROLE_RANK = {"viewer": 1, "member": 2, "admin": 3, "owner": 4}
ROLES = tuple(ROLE_RANK)


@dataclass
class Principal:
    user: User
    workspace: Workspace
    role: str
    session_id: str | None = None
    api_key_id: str | None = None

    @property
    def is_admin(self) -> bool:
        return ROLE_RANK.get(self.role, 0) >= ROLE_RANK["admin"]


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32
    )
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
        actual = hashlib.scrypt(
            password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32
        )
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


def create_auth_session(
    session: Session,
    user: User,
    workspace: Workspace,
    *,
    ttl_days: int = SESSION_TTL_DAYS,
) -> tuple[str, AuthSession]:
    token = f"{SESSION_PREFIX}{secrets.token_urlsafe(32)}"
    record = AuthSession(
        id=f"sess_{uuid4().hex[:16]}",
        user_id=user.id,
        workspace_id=workspace.id,
        token_hash=token_hash(token),
        expires_at=utcnow() + timedelta(days=ttl_days),
    )
    session.add(record)
    session.commit()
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
    workspace = session.get(Workspace, key.workspace_id)
    if workspace is None:
        return None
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
        role=key.role,
        api_key_id=key.id,
    )


def _membership(
    session: Session, workspace_id: str, user_id: str
) -> WorkspaceMember | None:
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


def ensure_demo_identity(session: Session) -> tuple[User, Workspace]:
    workspace = session.get(Workspace, DEMO_WORKSPACE_ID)
    if workspace is None:
        workspace = Workspace(
            id=DEMO_WORKSPACE_ID,
            name=DEMO_WORKSPACE_NAME,
            slug="inni",
            plan="builder",
        )
        session.add(workspace)
    user = session.get(User, DEMO_USER_ID)
    if user is None:
        user = User(
            id=DEMO_USER_ID,
            email=DEMO_EMAIL,
            name="Inni",
            password_hash=hash_password(DEMO_PASSWORD),
            avatar_color="blue",
        )
        session.add(user)
    session.commit()
    session.refresh(workspace)
    session.refresh(user)
    membership = _membership(session, workspace.id, user.id)
    if membership is None:
        session.add(
            WorkspaceMember(
                id=f"wsm_{uuid4().hex[:12]}",
                workspace_id=workspace.id,
                user_id=user.id,
                role="owner",
            )
        )
        session.commit()
    return user, workspace


def seed_auth_data(session: Session) -> None:
    demo_user, demo_workspace = ensure_demo_identity(session)

    acme = session.get(Workspace, ACME_WORKSPACE_ID)
    if acme is None:
        acme = Workspace(
            id=ACME_WORKSPACE_ID,
            name="Acme Support",
            slug="acme-support",
            plan="enterprise",
        )
        session.add(acme)
    maya = session.get(User, ACME_USER_ID)
    if maya is None:
        maya = User(
            id=ACME_USER_ID,
            email=ACME_EMAIL,
            name="Maya Chen",
            password_hash=hash_password(DEMO_PASSWORD),
            avatar_color="green",
        )
        session.add(maya)
    viewer = session.get(User, VIEWER_USER_ID)
    if viewer is None:
        viewer = User(
            id=VIEWER_USER_ID,
            email=VIEWER_EMAIL,
            name="Ravi Patel",
            password_hash=hash_password(DEMO_PASSWORD),
            avatar_color="amber",
        )
        session.add(viewer)
    session.commit()

    for workspace, user, role in (
        (demo_workspace, demo_user, "owner"),
        (acme, maya, "owner"),
        (acme, demo_user, "admin"),
        (demo_workspace, viewer, "viewer"),
    ):
        if _membership(session, workspace.id, user.id) is None:
            session.add(
                WorkspaceMember(
                    id=f"wsm_{uuid4().hex[:12]}",
                    workspace_id=workspace.id,
                    user_id=user.id,
                    role=role,
                )
            )
    session.commit()


def create_api_key(
    session: Session, workspace_id: str, name: str, role: str = "admin"
) -> tuple[str, ApiKey]:
    secret = f"{API_KEY_PREFIX}{secrets.token_urlsafe(24)}"
    record = ApiKey(
        id=f"key_{uuid4().hex[:12]}",
        workspace_id=workspace_id,
        name=name.strip()[:120] or "API key",
        prefix=secret[:16],
        key_hash=token_hash(secret),
        role=role,
    )
    session.add(record)
    session.commit()
    session.refresh(record)
    return secret, record
