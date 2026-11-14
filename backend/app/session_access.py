"""One-use, transport-bound WebSocket admission tickets, checked before accept."""

import secrets
from datetime import timedelta

from fastapi import HTTPException, Request, WebSocket
from pydantic import BaseModel
from sqlalchemy import delete, update

from app.auth import SESSION_COOKIE, as_utc, resolve_token, token_hash
from app.core.config import get_settings
from app.core.db import TenantSession
from app.limits import acquire_socket, release_socket, shared_limit
from app.models import ConnectionTicket, RuntimeSession, utcnow
from app.session_lifecycle import session_deadline_expired

PROTOCOL = "oneone.runtime.v1"


class TicketRead(BaseModel):
    ticket: str
    expires_in: int = 60
    protocol: str = PROTOCOL


def auth_token(connection: Request | WebSocket) -> str:
    auth = connection.headers.get("authorization", "")
    return (
        auth[7:].strip()
        if auth.lower().startswith("bearer ")
        else connection.cookies.get(SESSION_COOKIE, "")
    )


def issue_ticket(session, principal, request, session_id: str, transport: str) -> TicketRead:
    shared_limit(f"tickets:{principal.workspace.id}:{principal.user.id}", 30, 60)
    session.execute(delete(ConnectionTicket).where(ConnectionTicket.expires_at < utcnow()))
    runtime = session.get(RuntimeSession, session_id)
    if runtime is None:
        raise HTTPException(404, "Runtime session not found")
    if runtime.status != "active":
        raise HTTPException(409, "This session has ended")
    if session_deadline_expired(runtime):
        raise HTTPException(409, "This session has reached its maximum duration")
    token = secrets.token_urlsafe(32)
    session.add(
        ConnectionTicket(
            token_hash=token_hash(token),
            session_id=session_id,
            user_id=principal.user.id,
            auth_hash=token_hash(auth_token(request)),
            transport=transport,
            expires_at=utcnow() + timedelta(seconds=60),
        )
    )
    session.commit()
    return TicketRead(ticket=token)


def authorize_socket(websocket: WebSocket, session_id: str, transport: str) -> str | None:
    # Reject absent origins too: non-browser clients must explicitly send an allowed origin.
    if websocket.headers.get("origin", "").rstrip("/") not in get_settings().cors_origin_list:
        return None
    protocols = websocket.scope.get("subprotocols", [])
    ticket_token = next((p[7:] for p in protocols if p.startswith("ticket.")), "")
    if PROTOCOL not in protocols or not ticket_token:
        return None
    token = auth_token(websocket)
    if not token:
        return None
    with TenantSession(websocket.app.state.engine) as session:
        principal = resolve_token(session, token)
        if principal is None or principal.role == "viewer":
            return None
        session.workspace_id = principal.workspace.id
        runtime = session.get(RuntimeSession, session_id)
        ticket = session.get(ConnectionTicket, token_hash(ticket_token))
        if (
            runtime is None
            or runtime.status != "active"
            or ticket is None
            or ticket.session_id != session_id
            or ticket.transport != transport
            or ticket.user_id != principal.user.id
            or ticket.auth_hash != token_hash(token)
            or ticket.used_at is not None
            or as_utc(ticket.expires_at) <= utcnow()
            or session_deadline_expired(runtime)
        ):
            return None
        if not acquire_socket(session_id, ticket.token_hash):
            return None
        websocket.scope["oneone_socket_lease"] = ticket.token_hash
        result = session.execute(
            update(ConnectionTicket)
            .where(
                ConnectionTicket.token_hash == ticket.token_hash,
                ConnectionTicket.workspace_id == principal.workspace.id,
                ConnectionTicket.used_at.is_(None),
                ConnectionTicket.expires_at > utcnow(),
            )
            .values(used_at=utcnow())
        )
        session.commit()
        if result.rowcount != 1:
            release_socket(session_id, ticket.token_hash)
            return None
        return principal.workspace.id
