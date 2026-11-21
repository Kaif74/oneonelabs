from typing import Annotated
from uuid import uuid4

from fastapi import Depends, HTTPException, Query, Request, status
from sqlmodel import Session

from app.auth import (
    SESSION_COOKIE,
    Principal,
    resolve_token,
)
from app.core.db import TenantSession, get_session
from app.models import AutomationEvent
from app.scopes import ANY_KEY, INTERACTIVE_ONLY, classify

SessionDep = Annotated[Session, Depends(get_session)]

_INTERACTIVE_DETAIL = (
    "This operation requires an interactive session. API keys, scoped or legacy, "
    "are not permitted here."
)


def _record_automation(
    session: Session, principal: Principal, method: str, path: str, scope: str
) -> None:
    """Attribute a state-changing developer-key call to the key that made it."""
    if method.upper() in {"GET", "HEAD", "OPTIONS"}:
        return
    session.add(
        AutomationEvent(
            id=f"aue_{uuid4().hex}",
            workspace_id=principal.workspace.id,
            api_key_id=principal.api_key_id or "",
            action=scope,
            target=f"{method.upper()} {path}",
            detail={},
        )
    )
    session.commit()


def _authorize_api_key(request: Request, session: Session, principal: Principal) -> None:
    """Enforce interactive-only and scope rules for API-key principals.

    Legacy (role) keys are only subject to the interactive-only guard, which
    preserves their existing workspace-resource behaviour. Scoped keys are
    additionally default-denied: an operation must be classified and the key
    must hold that scope.
    """
    route = request.scope.get("route")
    path = getattr(route, "path", None)
    if not isinstance(path, str) or not path:
        return
    classification = classify(request.method, path)
    if classification == INTERACTIVE_ONLY:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=_INTERACTIVE_DETAIL)
    if not principal.is_scoped_key:
        return
    if classification == ANY_KEY:
        return
    if classification is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"API key is not permitted to call {request.method.upper()} {path}. "
                "This operation is not part of the scoped Developer API."
            ),
        )
    if classification not in principal.scopes:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Missing required scope: {classification}",
        )
    _record_automation(session, principal, request.method, path, classification)


def get_principal(request: Request, session: SessionDep) -> Principal:
    token = ""
    authorization = request.headers.get("authorization", "")
    if authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
    if not token:
        token = request.cookies.get(SESSION_COOKIE, "")

    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
            headers={"WWW-Authenticate": "Bearer"},
        )

    principal = resolve_token(session, token)
    if principal is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired session",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if principal.is_api_key:
        _authorize_api_key(request, session, principal)
    return principal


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
        if principal.is_scoped_key:
            # A scoped key's authority comes from its scopes, which the route
            # classifier already enforced. Its role stand-in must neither grant
            # nor deny.
            return principal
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
