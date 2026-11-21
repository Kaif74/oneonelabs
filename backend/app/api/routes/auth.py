from datetime import UTC
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request, Response, status
from sqlmodel import Session, select

from app.api.deps import AdminDep, PrincipalDep, SessionDep
from app.auth import (
    SESSION_COOKIE,
    Principal,
    accept_invitation,
    change_password,
    create_api_key,
    create_auth_session,
    create_invitation,
    create_password_reset,
    create_workspace,
    hash_password,
    memberships_for_user,
    normalize_email,
    reset_password,
    token_hash,
    verify_password,
)
from app.core.config import get_settings
from app.email import EmailDeliveryError, send_email
from app.models import (
    ApiKey,
    AuthSession,
    Invitation,
    User,
    Workspace,
    WorkspaceMember,
    utcnow,
)
from app.schemas import (
    ApiKeyCatalog,
    ApiKeyCreate,
    ApiKeyCreated,
    ApiKeyPresetRead,
    ApiKeyRead,
    ApiKeyScopeRead,
    AuthSessionRead,
    AuthUserRead,
    AuthWorkspaceRead,
    InvitationRead,
    InviteAcceptRequest,
    LoginRequest,
    MemberInviteResult,
    PasswordChangeRequest,
    PasswordForgotRequest,
    PasswordResetRequest,
    RegisterRequest,
    SwitchWorkspaceRequest,
    WorkspaceCreate,
    WorkspaceMemberCreate,
    WorkspaceMemberRead,
    WorkspaceMemberUpdate,
    WorkspaceSettingsRead,
    WorkspaceSettingsUpdate,
)
from app.scopes import (
    DEFAULT_PRESET,
    DEFAULT_TTL_DAYS,
    PRESETS,
    SCOPES,
    validate_scopes,
)
from app.security import limiter_key, login_limiter, validate_password

router = APIRouter(tags=["auth"], prefix="/auth")


def _set_session_cookie(response: Response, token: str) -> None:
    settings = get_settings()
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=settings.session_ttl_days * 24 * 60 * 60,
        httponly=True,
        samesite="lax",
        secure=settings.secure_cookies,
        domain=settings.cookie_domain or None,
        path="/",
    )


def _clear_session_cookie(response: Response) -> None:
    response.delete_cookie(
        SESSION_COOKIE,
        path="/",
        domain=get_settings().cookie_domain or None,
    )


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
    if principal.is_scoped_key:
        # A scoped key sees exactly its own workspace and never a role; its
        # authority is the scope list.
        workspaces = [
            AuthWorkspaceRead(
                id=principal.workspace.id,
                name=principal.workspace.name,
                slug=principal.workspace.slug,
                plan=principal.workspace.plan,
                role="scoped",
            )
        ]
        current_role = "scoped"
    else:
        for workspace, role in pairs:
            if workspace.id == principal.workspace.id:
                current_role = role
                break
    mode = "api_key" if principal.api_key_id is not None else "session"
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
        key_type=principal.key_type,  # type: ignore[arg-type]
        scopes=sorted(principal.scopes),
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


def _invitation_read(invitation: Invitation) -> InvitationRead:
    return InvitationRead(
        id=invitation.id,
        email=invitation.email,
        role=invitation.role,
        expires_at=invitation.expires_at,
        accepted_at=invitation.accepted_at,
        created_at=invitation.created_at,
    )


@router.post("/register", response_model=AuthSessionRead, status_code=status.HTTP_201_CREATED)
def register(
    payload: RegisterRequest, request: Request, response: Response, session: SessionDep
) -> AuthSessionRead:
    key = f"register:{limiter_key(request)}"
    login_limiter.check(key)
    # Count every signup attempt, including successful account creation.
    login_limiter.record_failure(key)
    try:
        validate_password(payload.password)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    email = normalize_email(payload.email)
    if session.exec(select(User).where(User.email == email)).first() is not None:
        raise HTTPException(status_code=409, detail="An account with that email already exists")

    user = User(
        id=f"usr_{uuid4().hex}",
        email=email,
        name=payload.name.strip(),
        password_hash=hash_password(payload.password),
        avatar_color="blue",
    )
    session.add(user)
    session.flush()
    workspace, _ = create_workspace(session, payload.workspace_name, user, commit=False)
    token, record = create_auth_session(session, user, workspace, commit=False)
    session.commit()
    _set_session_cookie(response, token)
    principal = Principal(user=user, workspace=workspace, role="owner", session_id=record.id)
    return _read(session, principal, token)


@router.post("/login", response_model=AuthSessionRead)
def login(
    payload: LoginRequest, request: Request, response: Response, session: SessionDep
) -> AuthSessionRead:
    email = normalize_email(payload.email)
    key = limiter_key(request, email)
    login_limiter.check(key)
    user = session.exec(select(User).where(User.email == email)).first()
    if user is None or not verify_password(payload.password, user.password_hash):
        login_limiter.record_failure(key)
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
    token, record = create_auth_session(session, user, workspace)
    login_limiter.reset(key)
    _set_session_cookie(response, token)
    principal = Principal(user=user, workspace=workspace, role=role, session_id=record.id)
    return _read(session, principal, token)


@router.post("/accept-invite", response_model=AuthSessionRead)
def accept_invite(
    payload: InviteAcceptRequest,
    request: Request,
    response: Response,
    session: SessionDep,
) -> AuthSessionRead:
    key = limiter_key(request)
    login_limiter.check(key)
    try:
        user, workspace, membership = accept_invitation(
            session, payload.token, payload.name, payload.password
        )
    except ValueError as exc:
        login_limiter.record_failure(key)
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    login_limiter.reset(key)
    token, record = create_auth_session(session, user, workspace)
    _set_session_cookie(response, token)
    principal = Principal(
        user=user,
        workspace=workspace,
        role=membership.role,
        session_id=record.id,
    )
    return _read(session, principal, token)


@router.post("/logout")
def logout(request: Request, response: Response, session: SessionDep) -> dict[str, bool]:
    token = request.cookies.get(SESSION_COOKIE, "")
    authorization = request.headers.get("authorization", "")
    if authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
    if token:
        record = session.exec(
            select(AuthSession).where(AuthSession.token_hash == token_hash(token))
        ).first()
        if record is not None:
            session.delete(record)
            session.commit()
    _clear_session_cookie(response)
    return {"ok": True}


@router.post("/password")
def update_password(
    payload: PasswordChangeRequest,
    response: Response,
    principal: PrincipalDep,
    session: SessionDep,
) -> dict[str, bool]:
    try:
        change_password(session, principal.user, payload.current_password, payload.new_password)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _clear_session_cookie(response)
    return {"ok": True}


@router.post("/password/forgot", status_code=status.HTTP_202_ACCEPTED)
def forgot_password(
    payload: PasswordForgotRequest,
    request: Request,
    session: SessionDep,
) -> dict[str, bool]:
    settings = get_settings()
    if not settings.email_configured:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Password reset email is not configured. Contact your administrator.",
        )
    email = normalize_email(payload.email)
    key = limiter_key(request, f"reset:{email}")
    login_limiter.check(key)
    user = session.exec(select(User).where(User.email == email)).first()
    if user is None:
        # Do not reveal whether an account exists.
        login_limiter.reset(key)
        return {"ok": True}

    token, _reset = create_password_reset(session, user)
    reset_url = (
        f"{settings.frontend_url.rstrip('/')}/reset-password?token={token}"
        if settings.frontend_url
        else f"/reset-password?token={token}"
    )
    try:
        send_email(
            to=user.email,
            subject="Reset your OneOne password",
            text=(
                "We received a request to reset your OneOne password.\n\n"
                f"Open this link to choose a new password:\n{reset_url}\n\n"
                f"This link expires in {settings.password_reset_ttl_minutes} minutes. "
                "If you did not request a reset, you can ignore this email."
            ),
        )
    except EmailDeliveryError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    login_limiter.reset(key)
    return {"ok": True}


@router.post("/password/reset")
def complete_password_reset(
    payload: PasswordResetRequest,
    request: Request,
    response: Response,
    session: SessionDep,
) -> dict[str, bool]:
    key = limiter_key(request, f"reset:{payload.token[:24]}")
    login_limiter.check(key)
    try:
        reset_password(session, payload.token, payload.new_password)
    except ValueError as exc:
        login_limiter.record_failure(key)
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    login_limiter.reset(key)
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
def create_workspace_route(
    payload: WorkspaceCreate, principal: PrincipalDep, session: SessionDep
) -> AuthWorkspaceRead:
    workspace, _ = create_workspace(session, payload.name, principal.user)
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
        token, record = create_auth_session(session, principal.user, workspace)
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


@router.get("/workspace", response_model=WorkspaceSettingsRead)
def get_workspace_settings(principal: PrincipalDep, session: SessionDep) -> WorkspaceSettingsRead:
    workspace = principal.workspace
    return WorkspaceSettingsRead(
        id=workspace.id,
        name=workspace.name,
        slug=workspace.slug,
        plan=workspace.plan,
        region=workspace.region,
        timezone=workspace.timezone,
        retention_days=workspace.retention_days,
        logo_url=workspace.logo_url,
        billing_email=workspace.billing_email,
    )


@router.patch("/workspace", response_model=WorkspaceSettingsRead)
def update_workspace_settings(
    payload: WorkspaceSettingsUpdate,
    principal: AdminDep,
    session: SessionDep,
) -> WorkspaceSettingsRead:
    workspace = principal.workspace
    data = payload.model_dump(exclude_unset=True)
    for field, value in data.items():
        setattr(workspace, field, value)
    workspace.updated_at = utcnow()
    session.add(workspace)
    session.commit()
    session.refresh(workspace)
    return WorkspaceSettingsRead(
        id=workspace.id,
        name=workspace.name,
        slug=workspace.slug,
        plan=workspace.plan,
        region=workspace.region,
        timezone=workspace.timezone,
        retention_days=workspace.retention_days,
        logo_url=workspace.logo_url,
        billing_email=workspace.billing_email,
    )


@router.get("/members", response_model=list[WorkspaceMemberRead])
def list_members(principal: PrincipalDep, session: SessionDep) -> list[WorkspaceMemberRead]:
    memberships = session.exec(
        select(WorkspaceMember)
        .where(WorkspaceMember.workspace_id == principal.workspace.id)
        .order_by(WorkspaceMember.created_at)
    ).all()
    return [_member_read(session, membership) for membership in memberships]


@router.get("/invitations", response_model=list[InvitationRead])
def list_invitations(principal: AdminDep, session: SessionDep) -> list[InvitationRead]:
    invitations = session.exec(
        select(Invitation)
        .where(
            Invitation.workspace_id == principal.workspace.id,
            Invitation.accepted_at.is_(None),
        )
        .order_by(Invitation.created_at.desc())
    ).all()
    return [_invitation_read(invitation) for invitation in invitations]


@router.post(
    "/members",
    response_model=MemberInviteResult,
    status_code=status.HTTP_201_CREATED,
)
def add_member(
    payload: WorkspaceMemberCreate,
    principal: AdminDep,
    session: SessionDep,
) -> MemberInviteResult:
    email = normalize_email(payload.email)
    user = session.exec(select(User).where(User.email == email)).first()
    if user is not None:
        existing = _membership(session, principal.workspace.id, user.id)
        if existing is not None:
            raise HTTPException(status_code=409, detail="That user is already a member")
        membership = WorkspaceMember(
            id=f"wsm_{uuid4().hex}",
            workspace_id=principal.workspace.id,
            user_id=user.id,
            role=payload.role,
        )
        session.add(membership)
        session.commit()
        session.refresh(membership)
        return MemberInviteResult(member=_member_read(session, membership))

    pending = session.exec(
        select(Invitation).where(
            Invitation.workspace_id == principal.workspace.id,
            Invitation.email == email,
            Invitation.accepted_at.is_(None),
        )
    ).first()
    if pending is not None:
        raise HTTPException(status_code=409, detail="An invitation is already pending")
    token, invitation = create_invitation(
        session,
        principal.workspace.id,
        email,
        payload.role,
        principal.user.id,
    )
    settings = get_settings()
    invite_url = (
        f"{settings.frontend_url.rstrip('/')}/accept-invite?token={token}"
        if settings.frontend_url
        else f"/accept-invite?token={token}"
    )
    return MemberInviteResult(
        invitation=_invitation_read(invitation),
        invite_url=invite_url,
    )


@router.delete("/invitations/{invitation_id}", status_code=status.HTTP_204_NO_CONTENT)
def cancel_invitation(invitation_id: str, principal: AdminDep, session: SessionDep) -> None:
    invitation = session.get(Invitation, invitation_id)
    if invitation is None or invitation.workspace_id != principal.workspace.id:
        raise HTTPException(status_code=404, detail="Invitation not found")
    session.delete(invitation)
    session.commit()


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
def remove_member(member_id: str, principal: AdminDep, session: SessionDep) -> None:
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
    return [_key_read(key) for key in keys]


def _key_read(key: ApiKey) -> ApiKeyRead:
    return ApiKeyRead(
        id=key.id,
        name=key.name,
        prefix=key.prefix,
        role=key.role,
        key_type="scoped" if key.key_type == "scoped" else "role",
        scopes=list(key.scopes or []),
        expires_at=key.expires_at,
        last_used_at=key.last_used_at,
        revoked_at=key.revoked_at,
        created_at=key.created_at,
    )


@router.get("/api-keys/catalog", response_model=ApiKeyCatalog)
def api_key_catalog(principal: AdminDep) -> ApiKeyCatalog:
    default_scopes = set(PRESETS[DEFAULT_PRESET].scopes)
    return ApiKeyCatalog(
        default_preset=DEFAULT_PRESET,
        presets=[
            ApiKeyPresetRead(
                id=preset.id,
                name=preset.name,
                description=preset.description,
                scopes=list(preset.scopes),
                ttl_days=preset.ttl_days,
            )
            for preset in PRESETS.values()
        ],
        scopes=[
            ApiKeyScopeRead(
                name=info.name,
                description=info.description,
                group=info.group,
                in_preset=info.name in default_scopes,
            )
            for info in SCOPES.values()
        ],
    )


def _key_create_options(payload: ApiKeyCreate) -> dict[str, object]:
    legacy_request = (
        "role" in payload.model_fields_set and "key_type" not in payload.model_fields_set
    )
    if payload.key_type == "role" or legacy_request:
        return {"role": payload.role, "scopes": None, "ttl_days": None}
    if payload.scopes is not None:
        scopes = validate_scopes(payload.scopes)
        base_ttl = DEFAULT_TTL_DAYS
    else:
        preset = PRESETS.get(payload.preset or DEFAULT_PRESET)
        if preset is None:
            raise ValueError(f"Unknown preset: {payload.preset}")
        scopes = list(preset.scopes)
        base_ttl = preset.ttl_days or DEFAULT_TTL_DAYS
    if not scopes:
        raise ValueError("A scoped key needs at least one scope")
    ttl_days = payload.expires_in_days if payload.expires_in_days is not None else base_ttl
    return {"role": "scoped", "scopes": scopes, "ttl_days": ttl_days}


@router.post("/api-keys", response_model=ApiKeyCreated, status_code=status.HTTP_201_CREATED)
def create_key(payload: ApiKeyCreate, principal: AdminDep, session: SessionDep) -> ApiKeyCreated:
    try:
        options = _key_create_options(payload)
        secret, record = create_api_key(
            session,
            principal.workspace.id,
            payload.name,
            options["role"],  # type: ignore[arg-type]
            scopes=options["scopes"],  # type: ignore[arg-type]
            ttl_days=options["ttl_days"],  # type: ignore[arg-type]
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ApiKeyCreated(**_key_read(record).model_dump(), secret=secret)


@router.post(
    "/api-keys/{key_id}/rotate",
    response_model=ApiKeyCreated,
    status_code=status.HTTP_201_CREATED,
)
def rotate_key(key_id: str, principal: AdminDep, session: SessionDep) -> ApiKeyCreated:
    """Create a replacement key without revoking the original.

    Verify the replacement against the API, then revoke the original with
    ``DELETE /auth/api-keys/{key_id}``. This keeps rotation a create -> verify
    -> revoke sequence so a coding agent is never locked out mid-flight.
    """
    key = session.get(ApiKey, key_id)
    if key is None or key.workspace_id != principal.workspace.id:
        raise HTTPException(status_code=404, detail="API key not found")
    if key.revoked_at is not None:
        raise HTTPException(status_code=409, detail="This key is already revoked")
    ttl_days = None
    if key.expires_at is not None:
        created = key.created_at
        if created.tzinfo is None:
            created = created.replace(tzinfo=UTC)
        expires = key.expires_at
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=UTC)
        ttl_days = max(1, round((expires - created).total_seconds() / 86400))
    scopes = None if key.key_type != "scoped" else list(key.scopes or [])
    secret, record = create_api_key(
        session,
        principal.workspace.id,
        key.name,
        key.role,
        scopes=scopes,
        ttl_days=ttl_days,
    )
    return ApiKeyCreated(**_key_read(record).model_dump(), secret=secret)


@router.delete("/api-keys/{key_id}", status_code=status.HTTP_204_NO_CONTENT)
def revoke_key(key_id: str, principal: AdminDep, session: SessionDep) -> None:
    key = session.get(ApiKey, key_id)
    if key is None or key.workspace_id != principal.workspace.id:
        raise HTTPException(status_code=404, detail="API key not found")
    key.revoked_at = utcnow()
    session.add(key)
    session.commit()
