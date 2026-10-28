from typing import Annotated

from fastapi import Depends, HTTPException, Query, Request, status
from sqlmodel import Session, select

from app.auth import (
    SESSION_COOKIE,
    Principal,
    ensure_demo_identity,
    resolve_token,
)
from app.core.config import get_settings
from app.core.db import TenantSession, get_session
from app.models import WorkspaceMember

SessionDep = Annotated[Session, Depends(get_session)]


def get_principal(request: Request, session: SessionDep) -> Principal:
    token = ""
    authorization = request.headers.get("authorization", "")
    if authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
    if not token:
        token = request.cookies.get(SESSION_COOKIE, "")

    if token:
        principal = resolve_token(session, token)
        if principal is not None:
            return principal
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired session",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if get_settings().auth_required:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
            headers={"WWW-Authenticate": "Bearer"},
        )

    user, workspace = ensure_demo_identity(session)
    membership = session.exec(
        select(WorkspaceMember).where(
            WorkspaceMember.workspace_id == workspace.id,
            WorkspaceMember.user_id == user.id,
        )
    ).first()
    role = membership.role if membership is not None else "owner"
    return Principal(user=user, workspace=workspace, role=role)


PrincipalDep = Annotated[Principal, Depends(get_principal)]


def get_workspace_session(
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
) -> TenantSession:
    if principal.role == "viewer" and request.method not in {"GET", "HEAD", "OPTIONS"}:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Viewer role is read-only",
        )
    if not isinstance(session, TenantSession):
        raise RuntimeError("Workspace routes require a tenant-aware session")
    session.workspace_id = principal.workspace.id
    session.role = principal.role
    return session


WorkspaceSessionDep = Annotated[TenantSession, Depends(get_workspace_session)]


def require_role(minimum: str):
    from app.auth import ROLE_RANK

    def dependency(principal: PrincipalDep) -> Principal:
        if ROLE_RANK.get(principal.role, 0) < ROLE_RANK[minimum]:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Requires {minimum} role",
            )
        return principal

    return dependency


AdminDep = Annotated[Principal, Depends(require_role("admin"))]
OwnerDep = Annotated[Principal, Depends(require_role("owner"))]


def pagination(
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> tuple[int, int]:
    return limit, offset


PaginationDep = Annotated[tuple[int, int], Depends(pagination)]
