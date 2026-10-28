import re
import secrets
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request, Response, status
from sqlmodel import Session, select

from app.api.deps import AdminDep, PrincipalDep, SessionDep
from app.auth import (
    SESSION_COOKIE,
    Principal,
    create_api_key,
    create_auth_session,
    hash_password,
    memberships_for_user,
    normalize_email,
    verify_password,
)
from app.core.config import get_settings
from app.models import ApiKey, AuthSession, User, Workspace, WorkspaceMember, utcnow
from app.schemas import (
    ApiKeyCreate,
    ApiKeyCreated,
    ApiKeyRead,
    AuthSessionRead,
    AuthUserRead,
    AuthWorkspaceRead,
    LoginRequest,
    RegisterRequest,
    SwitchWorkspaceRequest,
    WorkspaceCreate,
    WorkspaceMemberCreate,
    WorkspaceMemberRead,
    WorkspaceMemberUpdate,
)

router = APIRouter(tags=["auth"], prefix="/auth")


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug[:100] or f"workspace-{uuid4().hex[:6]}"


def _unique_slug(session: Session, base: str) -> str:
    slug = base
    index = 2
    while session.exec(select(Workspace).where(Workspace.slug == slug)).first():
        slug = f"{base}-{index}"
        index += 1
    return slug


def _set_session_cookie(response: Response, token: str) -> None:
    settings = get_settings()
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=settings.session_ttl_days * 24 * 60 * 60,
        httponly=True,
        samesite="lax",
        secure=settings.environment == "production",
        path="/",
    )


def _clear_session_cookie(response: Response) -> None:
    response.delete_cookie(SESSION_COOKIE, path="/")


def _read(session: Session, principal: Principal, token: str | None = None) -> AuthSessionRead:
    pairs = memberships_for_user(session, principal.user.id)
    workspaces = [
        AuthWorkspaceRead(
            id=workspace.id,
            name=workspace.name,
            slug=workspace.slug,
            plan=workspace.plan,
            role=role,
        )
        for workspace, role in pairs
    ]
    current_role = principal.role
    for workspace, role in pairs:
        if workspace.id == principal.workspace.id:
            current_role = role
            break
    if principal.session_id is not None:
        mode = "session"
    elif principal.api_key_id is not None:
        mode = "api_key"
    else:
        mode = "demo"
    return AuthSessionRead(
        user=AuthUserRead(
            id=principal.user.id,
            email=principal.user.email,
            name=principal.user.name,
            avatar_color=principal.user.avatar_color,
        ),
        workspace=AuthWorkspaceRead(
            id=principal.workspace.id,
            name=principal.workspace.name,
            slug=principal.workspace.slug,
            plan=principal.workspace.plan,
            role=current_role,
        ),
        role=current_role,
        workspaces=workspaces,
        auth_mode=mode,
        token=token,
    )


def _membership(session: Session, workspace_id: str, user_id: str) -> WorkspaceMember | None:
    return session.exec(
        select(WorkspaceMember).where(
            WorkspaceMember.workspace_id == workspace_id,
            WorkspaceMember.user_id == user_id,
        )
    ).first()


def _member_read(session: Session, membership: WorkspaceMember) -> WorkspaceMemberRead:
    user = session.get(User, membership.user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="Member user is missing")
    return WorkspaceMemberRead(
        id=membership.id,
        user_id=membership.user_id,
        name=user.name,
        email=user.email,
        role=membership.role,
        avatar_color=user.avatar_color,
        created_at=membership.created_at,
    )


@router.post("/register", response_model=AuthSessionRead, status_code=status.HTTP_201_CREATED)
def register(
    payload: RegisterRequest, response: Response, session: SessionDep
) -> AuthSessionRead:
    email = normalize_email(payload.email)
    if session.exec(select(User).where(User.email == email)).first() is not None:
        raise HTTPException(status_code=409, detail="An account with that email already exists")

    user = User(
        id=f"usr_{uuid4().hex[:12]}",
        email=email,
        name=payload.name.strip(),
        password_hash=hash_password(payload.password),
        avatar_color="blue",
    )
    workspace = Workspace(
        id=f"ws_{uuid4().hex[:12]}",
        name=payload.workspace_name.strip(),
        slug=_unique_slug(session, _slugify(payload.workspace_name)),
        plan="builder",
    )
    session.add(user)
    session.add(workspace)
    session.commit()
    session.refresh(user)
    session.refresh(workspace)
    session.add(
        WorkspaceMember(
            id=f"wsm_{uuid4().hex[:12]}",
            workspace_id=workspace.id,
            user_id=user.id,
            role="owner",
        )
    )
    session.commit()

    token, record = create_auth_session(
        session,
        user,
        workspace,
        ttl_days=get_settings().session_ttl_days,
    )
    _set_session_cookie(response, token)
    principal = Principal(
        user=user, workspace=workspace, role="owner", session_id=record.id
    )
    return _read(session, principal, token)


@router.post("/login", response_model=AuthSessionRead)
def login(
    payload: LoginRequest, response: Response, session: SessionDep
) -> AuthSessionRead:
    email = normalize_email(payload.email)
    user = session.exec(select(User).where(User.email == email)).first()
    if user is None or not verify_password(payload.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
        )
    pairs = memberships_for_user(session, user.id)
    if not pairs:
        raise HTTPException(status_code=403, detail="This account has no workspace membership")
    workspace, role = pairs[0]
    user.last_login_at = utcnow()
    session.add(user)
    session.commit()
    token, record = create_auth_session(
        session,
        user,
        workspace,
        ttl_days=get_settings().session_ttl_days,
    )
    _set_session_cookie(response, token)
    principal = Principal(
        user=user, workspace=workspace, role=role, session_id=record.id
    )
    return _read(session, principal, token)


@router.post("/logout")
def logout(request: Request, response: Response, session: SessionDep) -> dict[str, bool]:
    token = request.cookies.get(SESSION_COOKIE, "")
    authorization = request.headers.get("authorization", "")
    if authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
    if token:
        from app.auth import token_hash

        record = session.exec(
            select(AuthSession).where(AuthSession.token_hash == token_hash(token))
        ).first()
        if record is not None:
            session.delete(record)
            session.commit()
    _clear_session_cookie(response)
    return {"ok": True}


@router.get("/me", response_model=AuthSessionRead)
def me(principal: PrincipalDep, session: SessionDep) -> AuthSessionRead:
    return _read(session, principal)


@router.get("/workspaces", response_model=list[AuthWorkspaceRead])
def list_workspaces(principal: PrincipalDep, session: SessionDep) -> list[AuthWorkspaceRead]:
    return _read(session, principal).workspaces


@router.post(
    "/workspaces",
    response_model=AuthWorkspaceRead,
    status_code=status.HTTP_201_CREATED,
)
def create_workspace(
    payload: WorkspaceCreate, principal: PrincipalDep, session: SessionDep
) -> AuthWorkspaceRead:
    workspace = Workspace(
        id=f"ws_{uuid4().hex[:12]}",
        name=payload.name.strip(),
        slug=_unique_slug(session, _slugify(payload.name)),
        plan="builder",
    )
    session.add(workspace)
    session.commit()
    session.refresh(workspace)
    session.add(
        WorkspaceMember(
            id=f"wsm_{uuid4().hex[:12]}",
            workspace_id=workspace.id,
            user_id=principal.user.id,
            role="owner",
        )
    )
    session.commit()
    return AuthWorkspaceRead(
        id=workspace.id,
        name=workspace.name,
        slug=workspace.slug,
        plan=workspace.plan,
        role="owner",
    )


@router.post("/workspace", response_model=AuthSessionRead)
def switch_workspace(
    payload: SwitchWorkspaceRequest,
    response: Response,
    principal: PrincipalDep,
    session: SessionDep,
) -> AuthSessionRead:
    membership = _membership(session, payload.workspace_id, principal.user.id)
    if membership is None:
        raise HTTPException(status_code=403, detail="You are not a member of that workspace")
    workspace = session.get(Workspace, payload.workspace_id)
    if workspace is None:
        raise HTTPException(status_code=404, detail="Workspace not found")

    token: str | None = None
    session_id = principal.session_id
    if principal.session_id is not None:
        record = session.get(AuthSession, principal.session_id)
        if record is not None:
            record.workspace_id = workspace.id
            record.last_seen_at = utcnow()
            session.add(record)
            session.commit()
    else:
        token, record = create_auth_session(
            session,
            principal.user,
            workspace,
            ttl_days=get_settings().session_ttl_days,
        )
        session_id = record.id
        _set_session_cookie(response, token)

    updated = Principal(
        user=principal.user,
        workspace=workspace,
        role=membership.role,
        session_id=session_id,
        api_key_id=principal.api_key_id,
    )
    return _read(session, updated, token)


@router.get("/members", response_model=list[WorkspaceMemberRead])
def list_members(
    principal: PrincipalDep, session: SessionDep
) -> list[WorkspaceMemberRead]:
    memberships = session.exec(
        select(WorkspaceMember)
        .where(WorkspaceMember.workspace_id == principal.workspace.id)
        .order_by(WorkspaceMember.created_at)
    ).all()
    return [_member_read(session, membership) for membership in memberships]


@router.post(
    "/members",
    response_model=WorkspaceMemberRead,
    status_code=status.HTTP_201_CREATED,
)
def add_member(
    payload: WorkspaceMemberCreate,
    principal: AdminDep,
    session: SessionDep,
) -> WorkspaceMemberRead:
    email = normalize_email(payload.email)
    user = session.exec(select(User).where(User.email == email)).first()
    if user is None:
        user = User(
            id=f"usr_{uuid4().hex[:12]}",
            email=email,
            name=payload.name.strip() or email.split("@")[0].title(),
            password_hash=hash_password(secrets.token_urlsafe(16)),
            avatar_color="violet",
        )
        session.add(user)
        session.commit()
        session.refresh(user)
    existing = _membership(session, principal.workspace.id, user.id)
    if existing is not None:
        raise HTTPException(status_code=409, detail="That user is already a member")
    membership = WorkspaceMember(
        id=f"wsm_{uuid4().hex[:12]}",
        workspace_id=principal.workspace.id,
        user_id=user.id,
        role=payload.role,
    )
    session.add(membership)
    session.commit()
    session.refresh(membership)
    return _member_read(session, membership)


@router.patch("/members/{member_id}", response_model=WorkspaceMemberRead)
def update_member(
    member_id: str,
    payload: WorkspaceMemberUpdate,
    principal: AdminDep,
    session: SessionDep,
) -> WorkspaceMemberRead:
    membership = session.get(WorkspaceMember, member_id)
    if membership is None or membership.workspace_id != principal.workspace.id:
        raise HTTPException(status_code=404, detail="Member not found")
    if membership.role == "owner" and payload.role != "owner":
        owners = session.exec(
            select(WorkspaceMember).where(
                WorkspaceMember.workspace_id == principal.workspace.id,
                WorkspaceMember.role == "owner",
            )
        ).all()
        if len(owners) <= 1:
            raise HTTPException(status_code=400, detail="A workspace must keep an owner")
    if payload.role == "owner" and principal.role != "owner":
        raise HTTPException(status_code=403, detail="Only an owner can grant ownership")
    membership.role = payload.role
    session.add(membership)
    session.commit()
    session.refresh(membership)
    return _member_read(session, membership)


@router.delete("/members/{member_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_member(
    member_id: str, principal: AdminDep, session: SessionDep
) -> None:
    membership = session.get(WorkspaceMember, member_id)
    if membership is None or membership.workspace_id != principal.workspace.id:
        raise HTTPException(status_code=404, detail="Member not found")
    if membership.user_id == principal.user.id:
        raise HTTPException(status_code=400, detail="You cannot remove yourself")
    if membership.role == "owner":
        owners = session.exec(
            select(WorkspaceMember).where(
                WorkspaceMember.workspace_id == principal.workspace.id,
                WorkspaceMember.role == "owner",
            )
        ).all()
        if len(owners) <= 1:
            raise HTTPException(status_code=400, detail="A workspace must keep an owner")
    session.delete(membership)
    session.commit()


@router.get("/api-keys", response_model=list[ApiKeyRead])
def list_api_keys(principal: AdminDep, session: SessionDep) -> list[ApiKeyRead]:
    keys = session.exec(
        select(ApiKey)
        .where(ApiKey.workspace_id == principal.workspace.id)
        .order_by(ApiKey.created_at.desc())
    ).all()
    return [
        ApiKeyRead(
            id=key.id,
            name=key.name,
            prefix=key.prefix,
            role=key.role,
            last_used_at=key.last_used_at,
            revoked_at=key.revoked_at,
            created_at=key.created_at,
        )
        for key in keys
    ]


@router.post("/api-keys", response_model=ApiKeyCreated, status_code=status.HTTP_201_CREATED)
def create_key(
    payload: ApiKeyCreate, principal: AdminDep, session: SessionDep
) -> ApiKeyCreated:
    secret, key = create_api_key(
        session, principal.workspace.id, payload.name, payload.role
    )
    return ApiKeyCreated(
        id=key.id,
        name=key.name,
        prefix=key.prefix,
        role=key.role,
        last_used_at=key.last_used_at,
        revoked_at=key.revoked_at,
        created_at=key.created_at,
        secret=secret,
    )


@router.delete("/api-keys/{key_id}", status_code=status.HTTP_204_NO_CONTENT)
def revoke_key(key_id: str, principal: AdminDep, session: SessionDep) -> None:
    key = session.get(ApiKey, key_id)
    if key is None or key.workspace_id != principal.workspace.id:
        raise HTTPException(status_code=404, detail="API key not found")
    key.revoked_at = utcnow()
    session.add(key)
    session.commit()
